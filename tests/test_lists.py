import hashlib
import json
import threading
import urllib.request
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
    app.stop_share()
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


def test_export_is_self_contained_and_escaped(server):
    base, app, _ = server
    _, files = call(base, "/api/files")
    _, l = call(base, "/api/lists/create", {"name": "Mine <3", "file_ids": [f["id"] for f in files["items"]]}, token=app.token)
    with urllib.request.urlopen(f"{base}/export/list/{l['id']}.html") as r:
        assert r.headers["Content-Disposition"] == 'attachment; filename="mine-3.html"'
        page = r.read().decode()
    assert "<title>Mine &lt;3</title>" in page
    assert "</script><b>" not in page and "\\u003c/script\\u003e" in page
    assert "http" not in page.split("<body>")[1].replace("location.protocol.startsWith(\"http\")", "")
    data = json.loads(page.split('id="data">')[1].split("</script>")[0])
    assert {b["title"] for b in data["books"]} == {"Dune", "</script><b>Évora & Co</b>"}
    assert call(base, "/export/list/nope.html")[0] == 404


def test_share_on_home_network(server, monkeypatch):
    base, app, dbp = server
    monkeypatch.setattr(rl, "lan_addresses", lambda: ["127.0.0.1"])
    _, l = call(base, "/api/lists/create", {"name": "Phone", "filter": {}}, token=app.token)
    assert call(base, "/api/share/start", {"id": l["id"]})[0] == 403
    status, st = call(base, "/api/share/start", {"id": l["id"]}, token=app.token)
    assert status == 200 and st["running"] and st["qr"].startswith("data:image/svg+xml")
    assert st["url"].endswith(f"/{l['id']}.html") and 0 < st["expires_in"] <= 1800
    before = digest(dbp)
    with urllib.request.urlopen(st["url"]) as r:
        assert "Évora" in r.read().decode() and "attachment" not in (r.headers["Content-Disposition"] or "")
    with urllib.request.urlopen(st["url"] + "?download=1") as r:
        assert r.headers["Content-Disposition"] == 'attachment; filename="phone.html"'
    with urllib.request.urlopen(st["url"].rsplit("/", 1)[0] + "/") as r:
        assert "Phone" in r.read().decode()
    root = st["url"].split("/s/")[0]
    for bad in ("/", "/s/guess/" + l["id"] + ".html", "/api/summary", "/s/" + app.share.secret + "/x.css"):
        assert call(root, bad)[0] == 404
    assert call(root, "/s/" + app.share.secret + "/", body={})[0] == 405
    assert call(base, "/api/share")[1]["running"]
    assert digest(dbp) == before
    call(base, "/api/share/stop", {}, token=app.token)
    assert call(base, "/api/share")[1] == {"running": False}


def test_read_only_connection_refuses_writes(server):
    _, _, dbp = server
    conn = rl.read_only(dbp)
    with pytest.raises(Exception):
        conn.execute("DELETE FROM files")
    conn.close()


def test_phone_can_download_the_ebooks_of_the_list(server, tmp_path, monkeypatch):
    base, app, dbp = server
    monkeypatch.setattr(rl, "lan_addresses", lambda: ["127.0.0.1"])
    _, files = call(base, "/api/files?q=dune")
    _, l = call(base, "/api/lists/create", {"name": "Dune", "file_ids": [files["items"][0]["id"]]}, token=app.token)
    _, st = call(base, "/api/share/start", {"id": l["id"]}, token=app.token)
    with urllib.request.urlopen(st["url"]) as r:
        page = r.read().decode()
    data = json.loads(page.split('id="data">')[1].split("</script>")[0])
    [book] = data["books"]
    assert data["list"] == l["id"] and book["available"]
    folder = st["url"].rsplit("/", 1)[0]
    original = tmp_path / "a" / "dune.epub"
    before, mtime = original.read_bytes(), original.stat().st_mtime
    with urllib.request.urlopen(f"{folder}/f/{l['id']}/{book['sha256']}") as r:
        assert r.read() == before
        assert r.headers["Content-Type"] == "application/epub+zip"
        assert r.headers["Content-Disposition"].startswith('attachment; filename="dune.epub"')
    assert original.read_bytes() == before and original.stat().st_mtime == mtime
    _, other = call(base, "/api/files?q=script")
    root = st["url"].split("/s/")[0]
    secret = app.share.secret
    x_sha = other["items"][0]["sha256"]
    assert call(root, f"/s/{secret}/f/{l['id']}/{x_sha}")[0] == 404  # not in this list
    assert call(root, f"/s/{secret}/f/nolist/{book['sha256']}")[0] == 404
    assert call(root, f"/s/wrong/f/{l['id']}/{book['sha256']}")[0] == 404
    for copy in (tmp_path / "a" / "dune.epub", tmp_path / "b" / "dune.epub"):
        copy.rename(copy.with_suffix(".bak"))  # drive "disconnected"
    assert call(root, f"/s/{secret}/f/{l['id']}/{book['sha256']}")[0] == 404
    with urllib.request.urlopen(st["url"]) as r:
        assert '"available":false' in r.read().decode()


def test_downloaded_page_has_no_ebook_links(server):
    base, app, _ = server
    _, l = call(base, "/api/lists/create", {"name": "All", "filter": {}}, token=app.token)
    with urllib.request.urlopen(f"{base}/export/list/{l['id']}.html") as r:
        assert '"list":null' in r.read().decode()


def test_lists_follow_a_book_whose_file_changed(tmp_path):
    store = rl.ListStore(tmp_path / "lists.json")
    item = store.create("To read", ["aaa", "bbb"])
    assert store.replace_shas({"aaa": "ccc"}) == 1
    assert store.get(item["id"])["shas"] == ["bbb", "ccc"]
