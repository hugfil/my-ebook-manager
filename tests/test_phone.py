import json
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from builders import make_epub
from test_lists import digest, server  # noqa: F401 (fixture)
from test_server import call

from shelfwise import db, phone
from shelfwise import lists as rl
from shelfwise.organize import build_plan, remember_dest, run_plan
from shelfwise.scanner import scan


@pytest.fixture(autouse=True)
def home(monkeypatch):
    monkeypatch.setattr(phone, "lan_addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(phone, "lan_name", lambda: "my-pc.local")


def get(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def data_of(page: bytes) -> dict:
    return json.loads(page.decode().split('id="data">')[1].split("</script>")[0])


def make_list(base, app, name="Phone", **what):
    return call(base, "/api/lists/create", {"name": name, **(what or {"filter": {}})}, token=app.token)[1]


def turn_on(base, app) -> str:
    status, st = call(base, "/api/phone/start", {}, token=app.token)
    assert status == 200 and st["running"], st
    return st["url"]


def test_saved_page_holds_everything_and_is_escaped(server):  # noqa: F811
    base, app, _ = server
    l = make_list(base, app, "Mine <3")
    status, page, headers = get(f"{base}/export/list/{l['id']}.html")
    assert status == 200 and headers["Content-Disposition"] == 'attachment; filename="mine-3.html"'
    text = page.decode()
    assert "<title>Mine &lt;3</title>" in text
    assert "</script><b>" not in text and "\\u003c/script\\u003e" in text and "&lt;/script&gt;&lt;b&gt;" in text
    assert "http://" not in text and "https://" not in text and "{{" not in text
    data = data_of(page)
    assert {b["title"] for b in data["books"]} == {"Dune", "</script><b>Évora & Co</b>"} and data["live"] is False
    plain = text.split('<div id="plain">')[1].split('<div id="app"')[0]
    assert "Dune" in plain and "Frank Herbert" in plain  # readable where scripts do not run
    assert call(base, "/export/list/nope.html")[0] == 404


def test_one_file_with_the_lists_shown_on_devices(server):  # noqa: F811
    base, app, _ = server
    a, b = make_list(base, app, "A"), make_list(base, app, "B")
    call(base, "/api/lists/phone", {"id": b["id"], "on": False}, token=app.token)
    status, page, headers = get(f"{base}/export/lists.html")
    assert status == 200 and 'filename="Shelfwise.html"' in headers["Content-Disposition"]
    assert [x["id"] for x in data_of(page)["lists"]] == [a["id"]]


def test_saved_page_has_covers_and_descriptions(tmp_path, monkeypatch):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (320, 480), "navy").save(out, "JPEG")
    monkeypatch.setattr(phone.covers, "cover", lambda *a, **k: out.getvalue())
    monkeypatch.setattr(phone, "about", lambda *a: "Spice & sand")
    dbp = tmp_path / "c.sqlite"
    conn = db.connect(dbp)
    make_epub(tmp_path / "a" / "dune.epub", title="Dune")
    scan(conn, tmp_path / "a", name="A")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    conn.close()
    lists = [{"id": x, "name": x, "shas": [sha]} for x in ("one", "two")]
    text = phone.saved_page(dbp, lists).decode()
    assert text.count("data:image/jpeg;base64,") == 1  # a book in two lists carries its cover once
    assert text.count('<span class="cv pic c0">') == 2 and "Spice &amp; sand" in text


def test_address_stays_the_same_until_a_new_one_is_made(server):  # noqa: F811
    base, app, dbp = server
    l = make_list(base, app)
    assert call(base, "/api/phone/start", {})[0] == 403  # the token is required
    assert call(base, "/api/phone")[1]["on"] is False
    url = turn_on(base, app)
    assert get(url)[0] == 200
    app.phone.close()  # Shelfwise quits...
    with pytest.raises(OSError):
        urllib.request.urlopen(url, timeout=2)
    again = phone.PhoneShare(dbp, app.lists)  # ...and opens again
    again.resume()
    try:
        assert again.status()["url"] == url and l["id"] in get(url)[1].decode()
    finally:
        again.close()
    assert turn_on(base, app) == url
    _, st = call(base, "/api/phone/new-address", {}, token=app.token)
    assert st["running"] and st["url"] != url and get(st["url"])[0] == 200
    assert get(url)[0] == 404 if st["url"].split("/s/")[0] == url.split("/s/")[0] else True
    _, st = call(base, "/api/phone/stop", {}, token=app.token)
    assert not st["on"] and not st["running"]
    off = phone.PhoneShare(dbp, app.lists)
    off.resume()
    assert off.httpd is None  # it stays off


def test_port_taken_by_another_program_is_explained(server, monkeypatch):  # noqa: F811
    base, app, _ = server
    url = turn_on(base, app)
    port = int(url.split(":")[2].split("/")[0])
    app.phone.close()
    other = socket.socket()
    if sys.platform != "win32":
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    other.bind(("0.0.0.0", port))
    other.listen()
    try:
        _, st = call(base, "/api/phone/start", {}, token=app.token)
        assert st["on"] and not st["running"] and str(port) in st["error"]
        monkeypatch.setattr(phone, "RETRY", 0.1)
        app.phone.resume()  # keeps trying: Windows may hold the port for a while after a restart
        other.close()
        for _ in range(50):
            if app.phone.status()["running"]:
                break
            time.sleep(0.1)
        assert app.phone.status()["url"] == url and app.phone.error is None
        app.phone.close()
        other = socket.create_server(("0.0.0.0", port))
        _, st = call(base, "/api/phone/new-address", {}, token=app.token)
        assert st["running"] and st["error"] is None and f":{port}/" not in st["url"]
    finally:
        other.close()


def test_devices_read_only_the_lists_shown(server, tmp_path):  # noqa: F811
    base, app, dbp = server
    _, files = call(base, "/api/files?q=dune")
    _, others = call(base, "/api/files?q=script")
    dune, x = files["items"][0], others["items"][0]
    a = make_list(base, app, "Dune", file_ids=[dune["id"]])
    b = make_list(base, app, "Private", file_ids=[x["id"]])
    call(base, "/api/lists/phone", {"id": b["id"], "on": False}, token=app.token)
    url = turn_on(base, app)
    before = digest(dbp)
    status, page, headers = get(url)
    assert status == 200 and "Private" not in page.decode() and "connect-src 'self' http://my-pc.local" in headers["Content-Security-Policy"]
    data = data_of(page)
    assert [l["id"] for l in data["lists"]] == [a["id"]] and [b["sha256"] for b in data["books"]] == [dune["sha256"]]
    assert data["named"].startswith("http://my-pc.local:") and data["named"].endswith(url.split("/s/")[1])
    assert json.loads(get(url + "data.json")[1])["lists"] == data["lists"]
    original = tmp_path / "a" / "dune.epub"
    kept, mtime = original.read_bytes(), original.stat().st_mtime
    status, body, headers = get(f"{url}f/{dune['sha256']}")
    assert status == 200 and body == kept and headers["Content-Type"] == "application/epub+zip"
    assert headers["Content-Disposition"].startswith('attachment; filename="dune.epub"')
    assert json.loads(get(f"{url}i/{dune['sha256']}.json")[1]) == {"about": ""}
    assert get(f"{url}c/{dune['sha256']}.jpg")[0] == 404  # this one has no cover
    for kind in ("f/%s", "i/%s.json", "c/%s.jpg"):
        assert get(url + kind % x["sha256"])[0] == 404  # only in the list that is not shown
    assert get(url + "icon.png")[1][:4] == b"\x89PNG" and get(url + "ping")[2]["Access-Control-Allow-Origin"] == "*"
    assert get(url + "Shelfwise.html")[0] == 200
    root = url.split("/s/")[0]
    for bad in ("/", "/s/guess/", "/s/", "/api/summary", "/s/" + app.phone.secret + "/../phone.json", "/s/" + app.phone.secret + "/x.css"):
        assert call(root, bad)[0] == 404
    assert call(root, "/s/" + app.phone.secret + "/", body={})[0] == 405
    assert original.read_bytes() == kept and original.stat().st_mtime == mtime
    assert digest(dbp) == before


def test_ebook_comes_from_the_library_when_the_original_is_gone(tmp_path):
    dbp = tmp_path / "c.sqlite"
    conn = db.connect(dbp)
    src = make_epub(tmp_path / "a" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    scan(conn, tmp_path / "a", name="A")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    plan = build_plan(conn, tmp_path / "library")
    run_plan(conn, plan)
    remember_dest(conn, plan)
    content = Path(src).read_bytes()
    lists = [{"id": "x", "name": "x", "shas": [sha]}]
    [shown] = phone.collect(dbp, lists)["books"]  # the original is there, and the library is what counts
    assert shown["available"] and [w["drive"] for w in shown["where"]] == ["Library folder"]
    assert Path(shown["where"][0]["path"]).is_relative_to(tmp_path / "library")
    assert rl.ebook_file(conn, sha)[0].is_relative_to(tmp_path / "library")
    Path(src).unlink()
    [book], _ = rl.books(conn, [sha])
    assert book["available"] and Path(book["library"]).read_bytes() == content
    path, name, ctype = rl.ebook_file(conn, sha)
    assert path.read_bytes() == content and name.endswith(".epub") and ctype == "application/epub+zip"
    (tmp_path / "library").rename(tmp_path / "away")  # its drive is not connected
    [shown] = phone.collect(dbp, lists)["books"]
    assert not shown["available"] and shown["where"][0]["path"].endswith(".epub") and rl.ebook_file(conn, sha) is None
    conn.close()


def test_description_is_kept_for_when_the_drive_is_away(tmp_path, monkeypatch):
    from shelfwise import metadata

    dbp = tmp_path / "c.sqlite"
    conn = db.connect(dbp)
    src = make_epub(tmp_path / "a" / "dune.epub", title="Dune")
    scan(conn, tmp_path / "a", name="A")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    conn.close()
    monkeypatch.setattr(metadata, "extract", lambda p: metadata.BookMeta(description="<p>Spice &amp; <i>sand</i>.</p><p>Worms, if x < 3.</p>"))
    assert phone.about(dbp, sha) == "Spice & sand.\n\nWorms, if x < 3."
    Path(src).unlink()
    assert phone.about(dbp, sha).startswith("Spice")
    assert phone.about(dbp, "0" * 64) == ""


def test_windows_lets_the_same_port_be_used_again_soon(server, monkeypatch):  # noqa: F811
    """Windows refuses exclusive use of the port for minutes after a device was connected."""
    from shelfwise.server import LocalHTTPServer

    base, app, _ = server
    url = turn_on(base, app)
    app.phone.close()

    def refused(self):
        raise OSError("in use")

    monkeypatch.setattr(LocalHTTPServer, "server_bind", refused)
    monkeypatch.setattr(phone, "WINDOWS", True)
    app.phone.resume()
    assert app.phone.status()["url"] == url and get(url)[0] == 200


@pytest.mark.skipif(sys.platform != "win32", reason="how Windows treats ports")
def test_windows_reopens_after_a_device_was_connected(server):  # noqa: F811
    base, app, dbp = server
    url = turn_on(base, app)
    assert get(url)[0] == 200
    app.phone.close()
    again = phone.PhoneShare(dbp, app.lists)
    again.resume()
    try:
        assert again.status()["running"] and get(url)[0] == 200
        third = phone.PhoneShare(dbp, app.lists)
        third.start()
        assert third.httpd is None  # never beside a program that is listening
    finally:
        again.close()
