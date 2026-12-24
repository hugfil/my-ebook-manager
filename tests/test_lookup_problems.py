import json

from builders import make_epub
from test_server import call, server  # noqa: F401  (fixture)

from shelfwise.online import LookupError_, problems, run_lookup
from shelfwise.scanner import scan


def _offline(url):
    raise LookupError_("openlibrary.org: no answer")


def _shelf(tmp_path, conn, *books):
    for n, (title, author) in enumerate(books):
        make_epub(tmp_path / "Books" / f"{n}.epub", title=title, authors=(author,))
    scan(conn, tmp_path / "Books", "Disk")


def test_failed_lookups_are_listed_with_the_reason(tmp_path, conn):
    _shelf(tmp_path, conn, ("Zen Gardens", "Ann One"), ("apple Trees", "Bob Two"))
    assert problems(conn) == {"failed": [], "changed": []}  # never asked about: not a problem
    run_lookup(conn, fetch=_offline, delay=0, google_key="")
    failed = problems(conn)["failed"]
    assert [i["title"] for i in failed] == ["apple Trees", "Zen Gardens"]
    assert all("no answer" in i["reason"] for i in failed)


def test_not_found_is_listed_only_after_the_title_changes(tmp_path, conn):
    _shelf(tmp_path, conn, ("Cooking for 20", "Ann One"))
    run_lookup(conn, fetch=lambda url: {} if "openlibrary" in url else "", delay=0, google_key="")
    status = conn.execute("SELECT status FROM online_lookups").fetchone()["status"]
    assert status == "not_found" and problems(conn) == {"failed": [], "changed": []}
    conn.execute("UPDATE files SET title = 'Cooking for 2'")
    changed = problems(conn)["changed"]
    assert [(i["title"], i["reason"]) for i in changed] == [("Cooking for 2", "Asked about: Cooking for 20, by one")]


def test_a_title_asked_with_the_name_of_a_site_is_listed(tmp_path, conn):
    """Lookups made before the site name was left out can be asked again."""
    _shelf(tmp_path, conn, ("sanet.st-The Gulf War", "Ann One"))
    sha = conn.execute("SELECT sha256 FROM files").fetchone()["sha256"]
    conn.execute("INSERT INTO online_lookups (sha256, query, status, fetched_at) VALUES (?, ?, 'not_found', '2026-12-01')",
                 (sha, "title:sanet.st-The Gulf War author:one"))
    assert len(problems(conn)["changed"]) == 1


def test_problems_on_the_page(server):  # noqa: F811
    base, app, _ = server
    file = call(base, "/api/files")[1]["items"][0]
    with app.connect() as conn:
        sha = conn.execute("SELECT sha256 FROM files WHERE id = ?", (file["id"],)).fetchone()["sha256"]
        conn.execute("UPDATE files SET title = 'A Title' WHERE sha256 = ?", (sha,))
        conn.execute("INSERT OR REPLACE INTO online_lookups (sha256, query, status, data, fetched_at) "
                     "VALUES (?, '', 'error', ?, '2026-12-01')", (sha, json.dumps({"error": "timed out"})))
        conn.commit()
    assert call(base, "/api/categories")[1]["lookup"]["problems"] == {"failed": 1, "changed": 0}
    d = call(base, "/api/lookup/problems")[1]
    assert d["changed"] == [] and d["failed"][0]["reason"] == "timed out"
