import hashlib
import json
import threading
from pathlib import Path

import pytest
from builders import make_epub
from test_server import call

from shelfwise import db
from shelfwise import lists as rl
from shelfwise.scanner import scan
from shelfwise.server import make_server


@pytest.fixture
def server(tmp_path):
    dbp = str(tmp_path / "c.sqlite")
    conn = db.connect(dbp)
    make_epub(tmp_path / "a" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "a" / "x.epub", title="</script><b>Évora & Co</b>", authors=["Zé Ninguém"])
    make_epub(tmp_path / "b" / "dune.epub", title="Dune", authors=["Frank Herbert"])  # same file, 2nd drive
    scan(conn, tmp_path / "a", name="A")
    scan(conn, tmp_path / "b", name="B")
    conn.close()
    httpd, app = make_server(dbp, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app, dbp
    app.phone.close()
    httpd.shutdown()
    httpd.server_close()


def digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_store_names_and_membership(tmp_path):
    store = rl.ListStore(tmp_path / "lists.json")
    a = store.create("  To   read ", ["s2", "s1", "s1"])
    assert a["name"] == "To read" and a["shas"] == ["s1", "s2"]
    with pytest.raises(rl.ListError):
        store.create("to READ")
    with pytest.raises(rl.ListError):
        store.create("   ")
    b = store.create("Other")
    with pytest.raises(rl.ListError):
        store.rename(b["id"], "To read")
    assert store.add(a["id"], ["s3"])["shas"] == ["s1", "s2", "s3"]
    assert store.remove(a["id"], ["s1"])["shas"] == ["s2", "s3"]
    assert [x["name"] for x in rl.ListStore(tmp_path / "lists.json").all()] == ["Other", "To read"]
    assert store.delete(b["id"]) and not store.delete(b["id"])


def test_lists_api_never_writes_the_catalog(server):
    base, app, dbp = server
    before = digest(dbp)
    _, files = call(base, "/api/files?sort=title")
    ids = [f["id"] for f in files["items"]]
    status, l = call(base, "/api/lists/create", {"name": "Phone", "file_ids": ids}, token=app.token)
    assert status == 200 and l["books"] == 2  # two copies of Dune count once
    _, d = call(base, f"/api/lists/{l['id']}")
    dune = next(b for b in d["items"] if b["title"] == "Dune")
    assert sorted(w["drive"] for w in dune["where"]) == ["A", "B"]
    call(base, "/api/lists/remove", {"id": l["id"], "shas": [dune["sha256"]]}, token=app.token)
    assert call(base, f"/api/lists/{l['id']}")[1]["books"] == 1
    status, f = call(base, "/api/lists/create", {"name": "Dunes", "filter": {"q": "dune"}}, token=app.token)
    assert status == 200 and f["books"] == 1
    assert call(base, "/api/lists/create", {"name": "None", "filter": {"q": "zzz"}}, token=app.token)[0] == 400
    assert call(base, "/api/lists/rename", {"id": l["id"], "name": "Dunes"}, token=app.token)[0] == 400
    assert call(base, "/api/lists/create", {"name": "x"})[0] == 403  # token still required
    assert call(base, "/api/lists/delete", {"id": f["id"]}, token=app.token)[0] == 200
    assert [x["name"] for x in call(base, "/api/lists")[1]["lists"]] == ["Phone"]
    assert digest(dbp) == before
    assert (Path(dbp).parent / "lists.json").exists()


def test_read_only_connection_refuses_writes(server):
    _, _, dbp = server
    conn = rl.read_only(dbp)
    with pytest.raises(Exception):
        conn.execute("DELETE FROM files")
    conn.close()


def test_lists_follow_a_book_whose_file_changed(tmp_path):
    store = rl.ListStore(tmp_path / "lists.json")
    item = store.create("To read", ["aaa", "bbb"])
    assert store.replace_shas({"aaa": "ccc"}) == 1
    assert store.get(item["id"])["shas"] == ["bbb", "ccc"]
