import json
import threading
import urllib.error
import urllib.request

import pytest
from builders import make_epub

from ebook_manager import db
from ebook_manager.scanner import scan
from ebook_manager.server import make_server


@pytest.fixture
def server(tmp_path):
    dbp = str(tmp_path / "c.sqlite")
    conn = db.connect(dbp)
    make_epub(tmp_path / "a" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "b" / "dune2.epub", title="Dune", authors=["Frank Herbert"], body="v2")
    scan(conn, tmp_path / "a", name="A")
    scan(conn, tmp_path / "b", name="B")
    conn.close()
    httpd, app = make_server(dbp, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, app, dbp
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None, token=None, host=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Token", token)
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_page_and_assets_served_with_token(server):
    base, app, _ = server
    status, html = call(base, "/")
    assert status == 200 and app.token.encode() in html
    assert call(base, "/app.js")[0] == 200
    assert call(base, "/app.css")[0] == 200


def test_summary_and_files(server):
    base, _, _ = server
    _, s = call(base, "/api/summary")
    assert s["files"] == 2 and s["dupe_pending"] == 1
    assert {v["name"] for v in s["volumes"]} == {"A", "B"}
    _, files = call(base, "/api/files?q=dune&sort=size&dir=desc")
    assert files["total"] == 2
    _, detail = call(base, f"/api/files/{files['items'][0]['id']}")
    assert detail["title"] == "Dune" and len(detail["sha256"]) == 64


def test_keep_and_undecide_flow(server):
    base, app, _ = server
    _, d = call(base, "/api/dupes?status=pending")
    [g] = d["groups"]
    keep = g["versions"][0]["sha256"]
    status, _ = call(base, "/api/keep", {"shas": [keep]}, token=app.token)
    assert status == 200
    assert call(base, "/api/dupes?status=pending")[1]["groups"] == []
    [g] = call(base, "/api/dupes?status=decided")[1]["groups"]
    assert sorted(v["decision"] for v in g["versions"]) == ["discard", "keep"]
    call(base, "/api/undecide", {"shas": [v["sha256"] for v in g["versions"]]}, token=app.token)
    assert len(call(base, "/api/dupes?status=pending")[1]["groups"]) == 1


def test_not_duplicates(server):
    base, app, _ = server
    [g] = call(base, "/api/dupes")[1]["groups"]
    call(base, "/api/not-dupes", {"shas": [v["sha256"] for v in g["versions"]]}, token=app.token)
    assert call(base, "/api/dupes")[1]["groups"] == []


def test_post_requires_token(server):
    base, _, _ = server
    status, _ = call(base, "/api/keep", {"shas": ["x"]})
    assert status == 403
    status, _ = call(base, "/api/keep", {"shas": ["x"]}, token="wrong")
    assert status == 403


def test_foreign_host_header_refused(server):
    base, _, _ = server
    assert call(base, "/api/summary", host="evil.example:80")[0] == 403


def test_scan_from_ui(server, tmp_path):
    base, app, _ = server
    make_epub(tmp_path / "c" / "x.epub", title="New")
    status, st = call(base, "/api/scan", {"folder": str(tmp_path / "c"), "name": "C"}, token=app.token)
    assert status == 200
    import time
    for _ in range(50):
        st = call(base, "/api/scan")[1]
        if not st["running"]:
            break
        time.sleep(0.1)
    assert st["result"]["added"] == 1 and st["error"] is None


def test_browse(server, tmp_path):
    base, _, _ = server
    _, d = call(base, "/api/browse?path=" + urllib.request.quote(str(tmp_path)))
    assert {"a", "b"} <= set(d["dirs"])


def test_api_level_matches_page():
    import re
    from pathlib import Path

    from ebook_manager import server

    js = (Path(server.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
    assert int(re.search(r"const API_LEVEL = (\d+);", js).group(1)) == server.API_LEVEL
