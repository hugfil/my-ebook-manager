import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest
from builders import make_epub

from shelfwise import db
from shelfwise.scanner import scan
from shelfwise.server import make_server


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
    assert call(base, "/theme.js")[0] == 200
    assert call(base, "/icon.svg")[0] == 200


def test_summary_and_files(server):
    base, _, _ = server
    _, s = call(base, "/api/summary")
    assert s["files"] == 2 and s["dupe_pending"] == 1
    assert s["books"] == 1 and s["dupe_identical"] == 0 and s["in_library"] == 0
    assert {v["name"] for v in s["volumes"]} == {"A", "B"}
    _, files = call(base, "/api/files?q=dune&sort=size&dir=desc")
    assert files["total"] == 2
    _, detail = call(base, f"/api/files/{files['items'][0]['id']}")
    assert detail["title"] == "Dune" and len(detail["sha256"]) == 64


def test_keep_and_undecide_flow(server):
    base, app, _ = server
    _, d = call(base, "/api/dupes?status=pending")
    [g] = d["groups"]
    assert "suggested" in g and isinstance(g["suggested_why"], list)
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


def test_controls_share_one_look():
    """Corner sizes come from the shape tokens in app.css, and lists to choose from are
    <select> or combo(), never the browser's own <datalist>."""
    import re
    from pathlib import Path

    from shelfwise import server

    web = Path(server.__file__).parent / "web"
    css = (web / "app.css").read_text(encoding="utf-8")
    for value in re.findall(r"border-radius:\s*([^;}]+)", css):
        assert all(p in ("0", "50%") or p.startswith("var(--r") for p in value.split()), value
    assert "datalist" not in (web / "index.html").read_text(encoding="utf-8")
    assert "datalist" not in (web / "app.js").read_text(encoding="utf-8")


def test_help_covers_every_page():
    """Every page of the sidebar has a help topic ("Help for this page" opens it), and the
    glossary is in alphabetical order without repeated terms."""
    import re
    from pathlib import Path

    from shelfwise import server

    html = (Path(server.__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
    pages = set(re.findall(r'class="tab" data-view="(\w+)"', html)) - {"help"}
    topics = re.findall(r'<article class="panel topic" id="help-\w+" data-page="(\w+)"', html)
    assert len(pages) == 9 and sorted(topics) == sorted(pages)
    glossary = html.split('id="help-glossary"')[1].split("</article>")[0]
    terms = [t.casefold() for t in re.findall(r"<dt>(.+?)</dt>", glossary)]
    assert len(terms) > 20 and terms == sorted(set(terms))


def test_books_sorted_by_author(server):
    """The covers view offers this order; the list has no column for it."""
    base, _, _ = server
    for way, reverse in (("asc", False), ("desc", True)):
        _, d = call(base, f"/api/books?sort=authors&dir={way}")
        who = [b["authors"].casefold() for b in d["items"] if b["authors"]]
        assert who and who == sorted(who, reverse=reverse)


def test_api_level_matches_page():
    import re
    from pathlib import Path

    from shelfwise import server

    js = (Path(server.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
    assert int(re.search(r"const API_LEVEL = (\d+);", js).group(1)) == server.API_LEVEL


def test_second_server_on_same_port_is_refused(server, tmp_path, capsys):
    from shelfwise import server as srv

    base, _, dbp = server
    port = int(base.rsplit(":", 1)[1])
    assert srv.running_instance("127.0.0.1", port) is not None
    with pytest.raises(srv.AlreadyRunning):
        srv.make_server(dbp, port=port)
    assert srv.serve(dbp, port=port, open_browser=False) == 1
    err = capsys.readouterr().err
    assert "already running" in err and str(port) in err


def test_port_used_by_another_program_moves_to_next(tmp_path):
    import socket

    from shelfwise import server as srv

    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen()
    port = other.getsockname()[1]
    try:
        assert srv.running_instance("127.0.0.1", port, timeout=0.5) is None
        httpd, _ = srv.make_server(str(tmp_path / "c.sqlite"), port=port)
        try:
            assert httpd.server_address[1] != port
        finally:
            httpd.server_close()
    finally:
        other.close()


def test_server_does_not_share_its_port(tmp_path):
    """A second bind to a port in use must fail (Windows SO_REUSEADDR pitfall)."""
    import socket

    from shelfwise import server as srv

    first, _ = srv.make_server(str(tmp_path / "c.sqlite"), port=0)
    try:
        with pytest.raises(OSError):
            srv.LocalHTTPServer(("127.0.0.1", first.server_address[1]), None)
    finally:
        first.server_close()


def test_category_endpoints(server):
    base, app, _ = server
    _, files = call(base, "/api/files?q=dune")
    ids = [f["id"] for f in files["items"]]
    status, _ = call(base, "/api/category/set", {"file_ids": ids, "category": "Literature/Science Fiction"}, token=app.token)
    assert status == 200
    _, files = call(base, "/api/files?category=Literature")  # includes sub-categories
    assert files["total"] == 2 and files["items"][0]["category_source"] == "manual"
    _, summary = call(base, "/api/categories")
    assert summary["uncategorized"] == 0 and summary["by_source"]["manual"] == 2
    assert call(base, "/api/category/set", {"file_ids": ids, "category": ""}, token=app.token)[0] == 400
    call(base, "/api/category/clear", {"file_ids": ids}, token=app.token)
    assert call(base, "/api/files?category=__none__")[1]["total"] == 2
    call(base, "/api/rules/add", {"keyword": "dune", "category": "Literature/Science Fiction"}, token=app.token)
    assert any(r["keyword"] == "dune" for r in call(base, "/api/rules")[1]["rules"])
    status, st = call(base, "/api/categorize", {}, token=app.token)
    import time
    for _ in range(50):
        st = call(base, "/api/job")[1]
        if not st["running"]:
            break
        time.sleep(0.1)
    assert st["kind"] == "categorize" and st["result"]["keyword"] == 2


def test_google_key_setting_is_saved_but_never_returned(server, monkeypatch):
    monkeypatch.delenv("SHELFWISE_GOOGLE_API_KEY", raising=False)
    base, app, _ = server
    assert call(base, "/api/categories")[1]["lookup"]["google_key"] is None
    status, res = call(base, "/api/settings/google-key", {"key": "AIza-secret"}, token=app.token)
    assert status == 200 and res == {"google_key": "settings"}
    _, summary = call(base, "/api/categories")
    assert summary["lookup"]["google_key"] == "settings" and "AIza-secret" not in json.dumps(summary)
    assert call(base, "/api/settings/google-key", {"key": "bad key"}, token=app.token)[0] == 400
    call(base, "/api/settings/google-key", {"key": ""}, token=app.token)
    assert call(base, "/api/categories")[1]["lookup"]["google_key"] is None


def test_review_endpoints(server):
    base, app, _ = server
    call(base, "/api/rules/add", {"keyword": "dune", "category": "Literature/Science Fiction", "priority": -1,
                                   "unless": "messiah"}, token=app.token)
    rule = next(r for r in call(base, "/api/rules")[1]["rules"] if r["keyword"] == "dune")
    assert rule["priority"] == -1 and rule["unless"] == "messiah"
    assert call(base, "/api/rules/add", {"keyword": "x", "category": "Y", "priority": 7}, token=app.token)[0] == 400
    call(base, "/api/categorize", {"recompute": True}, token=app.token)
    import time
    for _ in range(50):
        if not call(base, "/api/job")[1]["running"]:
            break
        time.sleep(0.1)
    _, queue = call(base, "/api/review")
    dune = [i for i in queue["items"] if i["category"] == "Literature/Science Fiction"]
    assert dune and call(base, "/api/categories")[1]["review"] == queue["total"]
    assert call(base, "/api/files?category=__review__")[1]["total"] >= len(dune)
    status, res = call(base, "/api/review/accept", {"shas": [dune[0]["sha256"]]}, token=app.token)
    assert status == 200 and res["accepted"] == 1
    _, detail = call(base, f"/api/files/{dune[0]['id']}")
    assert detail["category_source"] == "manual" and not detail["category_review"]
    if len(dune) > 1:
        assert call(base, "/api/review/reject", {"shas": [dune[1]["sha256"]]}, token=app.token)[1]["rejected"] == 1


def test_show_in_folder_by_content(server, monkeypatch):
    """Clean up titles knows the content, not one file: a copy that can be read now is shown."""
    from shelfwise import server as srv

    base, app, _ = server
    opened = []
    monkeypatch.setattr(srv, "open_path", lambda path, reveal: opened.append((path, reveal)))
    with app.connect() as conn:
        row = dict(conn.execute("SELECT * FROM files ORDER BY id LIMIT 1").fetchone())
        real = srv.file_detail(conn, row["id"])["full_path"]
        row.pop("id")
        conn.execute("UPDATE files SET rel_path = 'gone/away.epub' WHERE rel_path = ?", (row["rel_path"],))
        conn.execute(f"INSERT INTO files ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        conn.commit()
    assert call(base, "/api/open", {"sha": row["sha256"], "reveal": True}, token=app.token)[0] == 200
    assert opened == [(real, True)]
    assert call(base, "/api/open", {"sha": "nothing", "reveal": True}, token=app.token)[0] == 404


def test_lookup_choices_in_summary(server):
    base, app, _ = server
    pending = call(base, "/api/categories")[1]["lookup"]["pending"]
    assert set(pending) == {"uncategorized", "all"} and set(pending["all"]) == {"none", "not_found", "all"}
    assert call(base, "/api/lookup", {"again": "bogus"}, token=app.token)[0] == 400


def _wait_job(base):
    import time
    for _ in range(100):
        _, st = call(base, "/api/job")
        if not st["running"]:
            return st
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_consolidate_flow(server, tmp_path):
    base, app, _ = server
    _, d = call(base, "/api/organize")
    assert d["name_template"] and "author" in d["fields"]
    status, _ = call(base, "/api/organize/preview?folder=&name=%7Bautor%7D")
    assert status == 400
    _, ex = call(base, "/api/organize/preview?folder=%7Bcategory%7D&name=%7Btitle%7D")
    assert ex["examples"][0]["new"] == "Uncategorized/Dune.epub"
    dest = str(tmp_path / "lib")
    assert call(base, "/api/organize/plan", {"dest": dest})[0] == 403  # token required
    _, plan = call(base, "/api/organize/plan", {"dest": dest}, token=app.token)
    assert plan["summary"]["copy"] == 2 and plan["summary"]["undecided"] == 2
    _, plan = call(base, "/api/organize/plan", {"dest": dest, "skip_undecided": True}, token=app.token)
    assert plan["summary"]["books"] == 0
    call(base, "/api/consolidate", {"dest": dest}, token=app.token)
    st = _wait_job(base)
    assert st["error"] is None and st["result"]["copied"] == 2
    _, rep = call(base, "/api/consolidate/report?dest=" + urllib.request.quote(dest))
    assert rep["count"] == 2 and len(rep["history"]) == 1
    call(base, "/api/consolidate/undo", {"dest": dest}, token=app.token)
    st = _wait_job(base)
    assert st["result"]["removed"] == 2


def test_naming_style_and_presets_endpoints(server):
    base, app, _ = server
    _, d = call(base, "/api/organize")
    assert d["style"] == d["plain_style"] and any(p["builtin"] for p in d["presets"])
    style = json.dumps({"case": "lower", "spaces": "-", "separator": "_", "strip_accents": True})
    q = urllib.parse.urlencode({"folder": "", "name": "{author} - {title}", "style": style})
    _, ex = call(base, "/api/organize/preview?" + q)
    assert ex["examples"][0]["new"] == "frank-herbert_dune.epub"
    bad = urllib.parse.urlencode({"folder": "", "name": "{title}", "style": json.dumps({"spaces": "?"})})
    assert call(base, "/api/organize/preview?" + bad)[0] == 400
    _, saved = call(base, "/api/organize/templates", {"folder": "", "name": "{title}", "style": json.loads(style)}, token=app.token)
    assert saved["style"]["case"] == "lower"
    _, r = call(base, "/api/organize/presets", {"name": "Mine", "folder": "", "name_template": "{title}",
                                                "style": json.loads(style)}, token=app.token)
    assert [p["name"] for p in r["presets"] if not p["builtin"]] == ["Mine"]
    _, r = call(base, "/api/organize/presets/delete", {"name": "Mine"}, token=app.token)
    assert not [p for p in r["presets"] if not p["builtin"]]
    assert call(base, "/api/organize/presets/delete", {"name": "Mine"}, token=app.token)[0] == 404


def test_rename_and_remove_drive(server):
    base, app, _ = server
    assert call(base, "/api/volumes/rename", {"name": "A", "new_name": "Arquivo"})[0] == 403
    status, r = call(base, "/api/volumes/rename", {"name": "A", "new_name": "Arquivo"}, token=app.token)
    assert status == 200 and r["name"] == "Arquivo"
    assert call(base, "/api/volumes/rename", {"name": "B", "new_name": "arquivo"}, token=app.token)[0] == 400
    status, r = call(base, "/api/volumes/remove", {"name": "B"}, token=app.token)
    assert status == 200 and r["files"] == 1 and r["backup"]
    _, s = call(base, "/api/summary")
    assert [v["name"] for v in s["volumes"]] == ["Arquivo"] and s["files"] == 1


def _slow_job(conn, progress):
    import time

    for i in range(10_000):
        progress("added", f"file{i}")
        time.sleep(0.01)
    return {"done": True}


def test_stop_a_running_job(server):
    base, app, _ = server
    app.job.start("scan", "scan of X", _slow_job)
    status, st = call(base, "/api/job/stop", {}, token=app.token)
    assert status == 200 and st["stopped_now"] and not st["running"] and st["stopped"]
    assert "kept" in st["error"]
    assert app.job.start("scan", "again", lambda conn, progress: {"ok": 1})["running"]  # a new job can start


def test_quit_stops_the_running_scan(server):
    base, app, _ = server
    quit_called = threading.Event()
    app.on_quit = quit_called.set
    app.job.start("scan", "scan of X", _slow_job)
    assert call(base, "/api/quit", {}, token=app.token)[0] == 409  # asks first
    status, r = call(base, "/api/quit", {"force": True}, token=app.token)
    assert status == 200 and r["stopping"]
    assert not app.job.status()["running"]
    assert quit_called.wait(2)


def test_stopped_scan_keeps_what_was_saved(tmp_path):
    from shelfwise import scanner
    from shelfwise.server import Jobs, _scan_job

    for i in range(30):
        make_epub(tmp_path / "books" / f"b{i}.epub", title=f"Book {i}", authors=["A"], body=str(i))
    dbp = str(tmp_path / "c.sqlite")
    db.connect(dbp).close()
    jobs = Jobs(dbp)
    orig = scanner.COMMIT_EVERY
    scanner.COMMIT_EVERY = 5
    try:
        seen = []

        def fn(conn, progress):
            def p(event, item):
                seen.append(item)
                if len(seen) == 12:
                    jobs.stop_requested.set()
                progress(event, item)
            return _scan_job(str(tmp_path / "books"), "Disk")(conn, p)

        jobs.start("scan", "scan", fn)
        assert jobs.done.wait(10)
    finally:
        scanner.COMMIT_EVERY = orig
    assert jobs.status()["stopped"]
    conn = db.connect(dbp)
    n = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    assert n == 10 and conn.execute("SELECT COUNT(*) FROM files WHERE missing = 1").fetchone()[0] == 0
    conn.close()
    conn = db.connect(dbp)
    scan(conn, tmp_path / "books", name="Disk")  # scanning again finishes the work
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 30


def test_consolidate_only_a_drive_or_selection(server, tmp_path):
    base, app, _ = server
    dest = str(tmp_path / "lib")
    _, p = call(base, "/api/organize/plan", {"dest": dest, "scope": {"kind": "drive", "value": "B"}}, token=app.token)
    assert p["summary"]["books"] == 1 and p["summary"]["scope"] == "drive “B”"
    _, p = call(base, "/api/organize/plan", {"dest": dest}, token=app.token)
    assert p["summary"]["books"] == 2 and p["summary"]["scope"] is None
    _, files = call(base, "/api/files?volume=A")
    _, p = call(base, "/api/organize/plan", {"dest": dest, "scope": {"kind": "selection", "file_ids": [files["items"][0]["id"]]}}, token=app.token)
    assert p["summary"]["books"] == 1
    assert call(base, "/api/organize/plan", {"dest": dest, "scope": {"kind": "list", "value": "nope"}}, token=app.token)[0] == 400


def test_name_preview_shows_the_chosen_books(server):
    import json as _json
    base, app, _ = server
    _, files = call(base, "/api/files?volume=B")
    scope = urllib.parse.quote(_json.dumps({"kind": "selection", "file_ids": [files["items"][0]["id"]]}))
    _, d = call(base, f"/api/organize/preview?folder=&name=%7Btitle%7D&limit=50&scope={scope}")
    assert d["books"] == 1 and d["scope"] == "your selection"
    assert [e["current"].split(":")[0] for e in d["examples"]] == ["B"]
    _, d = call(base, "/api/organize/preview?folder=&name=%7Btitle%7D")
    assert d["scope"] is None and len(d["examples"]) == 2


def test_library_marks_books_already_copied(server, tmp_path):
    from shelfwise import organize as org
    base, app, dbp = server
    _, files = call(base, "/api/files?volume=A")
    sha = files["items"][0]["sha256"]
    conn = db.connect(dbp)
    org.run_plan(conn, org.build_plan(conn, tmp_path / "lib", only={sha}))
    conn.close()
    _, all_ = call(base, "/api/files")
    assert {f["volume"]: bool(f["in_library"]) for f in all_["items"]} == {"A": True, "B": False}
    assert [f["volume"] for f in call(base, "/api/files?copied=1")[1]["items"]] == ["A"]
    assert [f["volume"] for f in call(base, "/api/files?copied=0")[1]["items"]] == ["B"]


def test_book_info_endpoints(server):
    base, app, _ = server
    status, files = call(base, "/api/files")
    fid = files["items"][0]["id"]
    status, d = call(base, f"/api/files/{fid}")
    assert d["edited"] is None and d["filename_guess"]["title"]
    status, _ = call(base, "/api/book/info", {"file_ids": [fid], "title": "Dune Messiah"}, token=app.token)
    assert status == 200
    status, d = call(base, f"/api/files/{fid}")
    assert (d["title"], d["meta_source"], d["edited"]["title"]) == ("Dune Messiah", "manual", "Dune Messiah")
    ids = [f["id"] for f in files["items"]]
    status, _ = call(base, "/api/book/info", {"file_ids": ids, "title": "Same"}, token=app.token)
    assert status == 400  # one title for several books is refused
    status, r = call(base, "/api/book/info", {"file_ids": ids, "authors": "F. Herbert"}, token=app.token)
    assert r["changed"] == 2
    status, r = call(base, "/api/book/use-filename", {"file_ids": ids}, token=app.token)
    assert (r["changed"], r["skipped"]) == (2, 0)
    status, _ = call(base, "/api/book/reset", {"file_ids": ids}, token=app.token)
    status, d = call(base, f"/api/files/{fid}")
    assert (d["title"], d["edited"]) == ("Dune", None)


def test_books_one_row_per_book(server, tmp_path):
    base, _, dbp = server
    conn = db.connect(dbp)
    make_epub(tmp_path / "a" / "emma.epub", title="Emma", authors=["Jane Austen"])
    scan(conn, tmp_path / "a", name="A")
    conn.close()
    _, d = call(base, "/api/books?sort=title")
    assert d["total"] == 2 and d["files"] == 3
    dune, emma = d["items"]
    assert (dune["title"], emma["title"]) == ("Dune", "Emma")
    assert dune["versions"] == 2 and len(dune["file_ids"]) == 2 and dune["formats"] == ["epub"]
    assert emma["versions"] == 1 and len(emma["file_ids"]) == 1
    assert [b["title"] for b in call(base, "/api/books?sort=title&dir=desc")[1]["items"]] == ["Emma", "Dune"]
    assert [b["title"] for b in call(base, "/api/books?q=emma")[1]["items"]] == ["Emma"]


def test_file_detail_lists_the_other_versions(server):
    base, _, _ = server
    _, files = call(base, "/api/files?sort=title")
    _, detail = call(base, f"/api/files/{files['items'][0]['id']}")
    assert detail["decision"] is None
    [other] = detail["versions"]
    assert other["sha256"] != detail["sha256"] and other["format"] == "epub"
    assert other["files"][0]["volume"] in {"A", "B"}


def test_summary_names_the_catalog_file(server):
    base, _, dbp = server
    _, s = call(base, "/api/summary")
    assert s["catalog"].endswith("c.sqlite")


def test_books_show_the_kept_version(server):
    base, app, _ = server
    [dune] = call(base, "/api/books")[1]["items"]
    for fid in dune["file_ids"]:
        sha = call(base, f"/api/files/{fid}")[1]["sha256"]
        call(base, "/api/keep", {"shas": [sha]}, token=app.token)
        [book] = call(base, "/api/books")[1]["items"]
        assert book["id"] == fid and book["versions"] == 2


def test_edits_from_the_book_panel_apply_to_every_version(server):
    """Setting a category or title on a book changed only the version that was
    open: the book split, and the same edit had to be made twice."""
    base, app, dbp = server
    [dune] = call(base, "/api/books")[1]["items"]
    assert dune["versions"] == 2
    fid = dune["file_ids"][0]
    sha = call(base, f"/api/files/{fid}")[1]["sha256"]
    status, r = call(base, "/api/category/set", {"shas": [sha], "whole_book": True, "category": "New one"},
                     token=app.token)
    assert status == 200 and r["books"] == 2
    status, _ = call(base, "/api/book/info", {"shas": [sha], "whole_book": True, "title": "Dune (my edition)"},
                     token=app.token)
    [book] = call(base, "/api/books")[1]["items"]
    assert book["versions"] == 2 and book["title"] == "Dune (my edition)" and book["category"] == "New one"
    conn = db.connect(dbp)
    assert {r[0] for r in conn.execute("SELECT category FROM book_categories")} == {"New one"}
    assert conn.execute("SELECT COUNT(*) FROM book_edits").fetchone()[0] == 2
    conn.close()
    # without whole_book only that content changes, as before
    call(base, "/api/category/set", {"shas": [sha], "category": "Only one"}, token=app.token)
    conn = db.connect(dbp)
    assert sorted(r[0] for r in conn.execute("SELECT category FROM book_categories")) == ["New one", "Only one"]
    conn.close()


def test_forget_missing_files(server, tmp_path):
    base, app, dbp = server
    gone, kept = (call(base, f"/api/files?volume={v}")[1]["items"][0] for v in "AB")
    call(base, "/api/category/set", {"shas": [gone["sha256"]], "category": "Fiction"}, token=app.token)
    book = tmp_path / "a" / "dune.epub"
    content = book.read_bytes()
    book.unlink()
    conn = db.connect(dbp)
    scan(conn, tmp_path / "a", name="A")
    forget = "/api/files/forget-missing"
    assert call(base, forget, {"file_ids": []}, token=app.token)[0] == 400
    # a file that is still there is never removed, even when asked for
    assert call(base, forget, {"file_ids": [gone["id"], kept["id"]]}, token=app.token) == (200, {"removed": 1})
    assert call(base, "/api/files?missing=1")[1]["total"] == 0
    assert [f["id"] for f in call(base, "/api/files")[1]["items"]] == [kept["id"]]
    # the file comes back: so does the category set by hand
    book.write_bytes(content)
    scan(conn, tmp_path / "a", name="A")
    [back] = call(base, "/api/files?volume=A")[1]["items"]
    assert back["category"] == "Fiction" and back["category_source"] == "manual"


def test_forget_every_missing_file_shown(server, tmp_path):
    base, app, dbp = server
    (tmp_path / "a" / "dune.epub").unlink()
    (tmp_path / "b" / "dune2.epub").unlink()
    conn = db.connect(dbp)
    for name in "AB":
        make_epub(tmp_path / name.lower() / "other.epub", title="Other", body=name)
        scan(conn, tmp_path / name.lower(), name=name)
    # the filters apply, and "missing" is implied: files that are there stay
    forget = "/api/files/forget-missing"
    assert call(base, forget, {"filter": {"volume": "A"}}, token=app.token) == (200, {"removed": 1})
    assert [f["volume"] for f in call(base, "/api/files?missing=1")[1]["items"]] == ["B"]
    assert call(base, "/api/files")[1]["total"] == 2


def test_copy_wizard_lists_books_and_folders(server, tmp_path):
    base, app, _ = server
    dest = str(tmp_path / "lib")
    _, files = call(base, "/api/files?volume=B")
    fid = files["items"][0]["id"]
    body = {"dest": dest, "scope": {"kind": "selection", "file_ids": [fid]}}
    assert call(base, "/api/organize/books", body)[0] == 403  # token required
    _, d = call(base, "/api/organize/books", body, token=app.token)
    assert d["total"] == 1 and d["states"]["copy"] == 1 and d["books"][0]["file_ids"] == [fid]
    _, all_ = call(base, "/api/organize/books", {"dest": dest, "skip_undecided": True}, token=app.token)
    assert all_["states"]["undecided"] == 2 and all_["bytes"] == 0
    names = {**body, "folder": "Sci-Fi", "name": "{title}"}
    _, n = call(base, "/api/organize/names", names, token=app.token)
    assert n["folders"] == [{"path": "Sci-Fi", "books": 1}] and n["files"][0]["new"] == "Sci-Fi/Dune.epub"
    assert call(base, "/api/organize/names", {**names, "name": "{autor}"}, token=app.token)[0] == 400

    call(base, "/api/consolidate", body, token=app.token)
    assert _wait_job(base)["result"]["copied"] == 1
    _, d = call(base, "/api/organize/books", body, token=app.token)
    assert d["states"]["there"] == 1 and d["books"][0]["state"] == "there"
    _, f = call(base, "/api/organize/folders?dest=" + urllib.parse.quote(dest))
    assert f["exists"] and sum(x["books"] for x in f["folders"]) == 1


def test_edits_offer_to_update_the_library_copies(server, tmp_path):
    base, app, _ = server
    post = lambda path, body: call(base, path, body, token=app.token)[1]
    [dune] = call(base, "/api/books")[1]["items"]
    fid, dest = dune["file_ids"][0], tmp_path / "lib"
    assert post("/api/category/set", {"file_ids": [fid], "category": "Old"})["library_update"]["count"] == 0
    post("/api/category/set", {"file_ids": dune["file_ids"], "category": "Old"})
    post("/api/consolidate", {"dest": str(dest)})
    _wait_job(base)
    # an edit in the panel covers both versions, and so does the offer
    u = post("/api/category/set", {"shas": [dune["sha256"]], "whole_book": True, "category": "New"})["library_update"]
    assert u["count"] == 2 and u["reachable"] and sorted(u["shas"]) == sorted(u["edited"])
    d = call(base, f"/api/files/{fid}")[1]["library_update"]
    assert d["count"] == 2 and all(i["from"].startswith("Old/") and i["to"].startswith("New/") for i in d["items"])
    st = post("/api/library/update", {"shas": u["shas"]})
    assert st["kind"] == "update" and not st["running"] and st["result"]["renamed"] == 2
    assert len(list((dest / "New").glob("*.epub"))) == 2 and not (dest / "Old").exists()
    assert call(base, f"/api/files/{fid}")[1]["library_update"]["count"] == 0
    # renaming and removing a category count too
    assert post("/api/categories/rename", {"old": "New", "new": "Newer"})["library_update"]["count"] == 2
    assert post("/api/categories/remove", {"path": "Newer"})["library_update"]["count"] == 2
    assert call(base, "/api/library/update", {"shas": u["shas"]})[0] == 403  # token required


def test_repeated_files_in_the_library(server, tmp_path):
    base, app, _ = server
    _, st = call(base, "/api/repeats/find", {}, token=app.token)
    assert st["result"]["dest"] == "" and not st["result"]["reachable"]
    dest = tmp_path / "lib"
    call(base, "/api/organize/plan", {"dest": str(dest)}, token=app.token)
    call(base, "/api/consolidate", {"dest": str(dest)}, token=app.token)
    _wait_job(base)
    call(base, "/api/repeats/find", {}, token=app.token)
    [group] = _wait_job(base)["result"]["groups"]
    assert group["title"] == "Dune" and group["versions"] == 2
    assert call(base, "/api/repeats/set-aside", {"groups": []}, token=app.token)[0] == 400
    assert call(base, "/api/repeats/set-aside", {"groups": [{}]})[0] == 403  # token required
    keep, gone = group["files"]
    call(base, "/api/repeats/set-aside", {"groups": [{"keep": [keep], "remove": [gone]}]}, token=app.token)
    assert _wait_job(base)["result"]["removed"] == 1
    assert not (dest / gone["path"]).exists()
    assert call(base, "/api/open", {"library_path": "../c.sqlite"}, token=app.token)[0] == 404
    call(base, "/api/repeats/purge", {}, token=app.token)
    assert _wait_job(base)["result"]["deleted"] == 1


def test_export_for_calibre(server, tmp_path):
    base, app, _ = server
    c = call(base, "/api/calibre")[1]
    assert c["library"] == "" and c["folder"] and c["scan_calibre"] is False
    assert call(base, "/api/calibre/books")[1]["books"] == []  # nothing in a library yet
    lib, out = tmp_path / "lib", tmp_path / "for calibre"
    one = call(base, "/api/files")[1]["items"][0]["id"]
    call(base, "/api/organize/plan", {"dest": str(lib)}, token=app.token)
    call(base, "/api/consolidate", {"dest": str(lib)}, token=app.token)
    assert app.job.done.wait(10)
    call(base, "/api/organize/plan", {"dest": str(lib)}, token=app.token)
    made = call(base, "/api/lists/create", {"name": "To read", "file_ids": [one]}, token=app.token)[1]
    d = call(base, "/api/calibre/books")[1]
    assert [(b["title"], b["formats"], b["undecided"], b["lists"]) for b in d["books"]] == [("Dune", ["epub"], True, [made["id"]])] * 2
    assert d["lists"] == [{"id": made["id"], "name": "To read", "partial": False}]
    for bad in ({"folder": "", "picked": [d["books"][0]["id"]]}, {"folder": str(out), "picked": []}):
        assert call(base, "/api/calibre/export", bad, token=app.token)[0] == 400
    call(base, "/api/calibre/export", {"folder": str(out), "picked": [d["books"][0]["id"]]}, token=app.token)
    assert app.job.done.wait(10) and call(base, "/api/job")[1]["result"]["files"] == 1
    c = call(base, "/api/calibre")[1]
    assert c["exported"] and c["folder"] == str(out)
    status, r = call(base, "/api/calibre/clear", {}, token=app.token)
    assert status == 200 and r["deleted"] == 2 and not out.exists()
    assert call(base, "/api/calibre/clear", {}, token=app.token)[0] == 400
    call(base, "/api/calibre/settings", {"scan_calibre": True}, token=app.token)
    assert call(base, "/api/calibre")[1]["scan_calibre"] is True


def test_calibre_options_are_only_on_their_page():
    import re
    from pathlib import Path

    from shelfwise import server

    html = (Path(server.__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    views = html.split('<section class="view" id="view-')[1:]
    assert [v.split('"')[0] for v in views if "Calibre" in v] == ["calibre", "help"]


def test_join_separate_and_undo(server):
    base, app, _ = server

    def post(path, **body):
        return call(base, path, body, token=app.token)

    [g] = call(base, "/api/dupes")[1]["groups"]
    shas = [v["sha256"] for v in g["versions"]]
    post("/api/keep", shas=shas[:1])
    _, r = post("/api/not-dupes", shas=shas)
    assert call(base, "/api/dupes")[1]["groups"] == []
    assert post("/api/undo", id=r["undo"])[0] == 200  # the decision comes back too
    [g] = call(base, "/api/dupes")[1]["groups"]
    assert g["status"] == "decided"
    post("/api/not-dupes", shas=shas)
    ids = [f["id"] for f in call(base, "/api/files")[1]["items"]]
    status, r = post("/api/join", file_ids=ids)
    assert status == 200 and r["joined"] == 2
    [g] = call(base, "/api/dupes?kinds=isbn")[1]["groups"]  # shown whatever kinds are on
    assert g["reasons"] == ["joined"]
    post("/api/undo", id=r["undo"])
    assert call(base, "/api/dupes")[1]["groups"] == []
    assert post("/api/join", file_ids=ids[:1])[0] == 400
    _, r = post("/api/join", file_ids=ids)
    post("/api/keep", shas=shas[:1])
    assert post("/api/undo", id=r["undo"])[0] == 409  # it would lose the choice made since
    status, r = post("/api/separate", shas=shas[:1])
    assert status == 200 and r["together"] == 1
    assert call(base, "/api/dupes")[1]["groups"] == []
