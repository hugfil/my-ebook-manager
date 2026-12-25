import json

import pytest
from builders import make_epub
from test_server import call, server  # noqa: F401  (fixture)

from shelfwise import db, titles
from shelfwise.cli import main
from shelfwise.scanner import scan
from shelfwise.titles import fix, is_number

JAVA = {"title": "Effective Java", "authors": ["Joshua Bloch"]}


@pytest.mark.parametrize("title, authors, online, kind, sure, new", [
    ("Sanet.st.Reason - March 2024", None, None, "site", True, ("Reason - March 2024", None)),
    ("sanet.st-The Gulf War", "Unknown", None, "site", True, ("The Gulf War", None)),
    ("[Sanet.st] The Gulf War", None, None, "site", True, ("The Gulf War", None)),
    ("The Gulf War - sanet.st", None, None, "site", True, ("The Gulf War", None)),
    ("The Gulf War (sanet.st)", None, None, "site", True, ("The Gulf War", None)),
    ("the-gulf-war-sanet.st", None, None, "site", True, ("The gulf war", None)),
    ("sanet_st_the_gulf_war", None, None, "site", True, ("The gulf war", None)),
    ("Sanet.st_The Gulf War by sanet.st", None, None, "site", True, ("The Gulf War", None)),
    ("Python Basics by Ann One", None, None, "author", False, ("Python Basics", "Ann One")),
    ("Python Basics by Ann One", None, {"title": "Python Basics", "authors": ["Ann One"]}, "author", True,
     ("Python Basics", "Ann One")),
    ("Joshua Bloch", "Effective Java", JAVA, "swapped", True, ("Effective Java", "Joshua Bloch")),
    ("José Saramago", "ensaio sobre a cegueira", None, "swapped", False, ("ensaio sobre a cegueira", "José Saramago")),
    ("advanced-mysql-8", None, {"title": "Advanced MySQL 8", "authors": ["E V"]}, "dashes", True, ("Advanced MySQL 8", None)),
    ("learn_rust_now", "Ann One", None, "dashes", True, ("Learn rust now", "Ann One")),
])
def test_what_is_proposed(title, authors, online, kind, sure, new):
    p = fix(title, authors, online)
    assert (p["kind"], p["sure"], (p["new_title"], p["new_authors"])) == (kind, sure, new)


@pytest.mark.parametrize("title, authors, online", [
    ("Effective Java", "Joshua Bloch", None), ("Effective Java", "Joshua Bloch", JAVA),
    ("Os Maias", "Eça de Queirós", None), ("Steve Jobs", "Isaacson", None), ("Stand by Me", None, None),
    ("Node.js in Action", "Mike Cantelon", None), ("Catch-22", None, None), ("978-972-20-1234-5", None, None),
    ("2023-10-04", None, None), ("A Guide to Archive.info", None, None), ("Reason", "Unknown", None), (None, None, None),
])
def test_good_titles_are_left_alone(title, authors, online):
    assert fix(title, authors, online) is None


FOUND = {"title": "Python Basics", "authors": ["Ann One"]}


@pytest.mark.parametrize("title, number", [
    ("978-3-031-42767-1", True), ("1009385887", True), ("B0BVKNFFC6", True), ("B07X51MX76Vol 2", True),
    ("9783031427671 (2nd ed)", True), ("1984", False), ("Catch-22", False), ("2001: A Space Odyssey", False),
    ("1009385887 Python Basics", False), ("Reason 2023", False), ("", False), (None, False),
])
def test_what_is_only_a_number(title, number):
    assert is_number(title) is number


@pytest.mark.parametrize("title, authors, asked, sure, new_authors", [
    ("sanet.st 1009385887", None, "isbn:9781009385886", True, "Ann One"),
    ("sanet st 3030161331", "Unknown", "isbn:9783030161330", True, "Ann One"),
    ("softarchive.is 1618117343", "Ann One", "isbn:9781618117342", True, "Ann One"),
    ("978-3-031-42767-1", None, "isbn:9783031427671", True, "Ann One"),
    ("978-3-031-42767-1", "Bob Two", "isbn:9783031427671", False, "Bob Two"),
    ("978-3-031-42767-1", None, "isbn:9781009385886", False, "Ann One"),  # the file holds another ISBN
    ("B0BVKNFFC6", None, "isbn:9783031427671", True, "Ann One"),
])
def test_a_number_gets_the_title_found_online(title, authors, asked, sure, new_authors):
    p = fix(title, authors, FOUND, asked)
    assert p == {"kind": "number", "sure": sure, "new_title": "Python Basics", "new_authors": new_authors}


def test_a_number_without_a_title_found_is_not_proposed():
    """Correcting it to the bare number would hide a title found later."""
    assert fix("sanet.st B0BVKNFFC6", None) is None and fix("sanet.st 1009385887", None) is None
    assert fix("sanet.st 1009385887", None, {"title": "9781009385886"}, "isbn:9781009385886") is None
    assert fix("sanet.st B0BVKNFFC6", None, FOUND, "title:B0BVKNFFC6") is None


def test_number_corrected_in_the_catalog(conn, tmp_path):
    from shelfwise import bookinfo

    for n, title in enumerate(("sanet.st 1009385887", "978-3-031-42767-1", "sanet.st 3111027767", "978-3-031-44143-1")):
        make_epub(tmp_path / "a" / f"{n}.epub", title=title, authors=["Unknown"])
    scan(conn, tmp_path / "a", name="A")
    sha = {r["filename"][0]: r["sha256"] for r in conn.execute("SELECT filename, sha256 FROM files")}
    for n, isbn in (("0", "9781009385886"), ("1", "9783031427671")):
        conn.execute("INSERT INTO online_lookups (sha256, query, status, data, fetched_at) VALUES (?, ?, 'found', ?, 'x')",
                     (sha[n], f"isbn:{isbn}", json.dumps(FOUND)))
    assert _titles(conn)["1"][0] is None  # a bare number in the file is not taken as its title
    bookinfo.set_info(conn, [sha["1"]], authors="Mine")
    assert {p["shas"][0] for p in titles.find_fixes(conn)} == {sha["0"], sha["1"]}
    assert titles.apply_fixes(conn, sha.values()) == 2
    assert _titles(conn)["0"] == ("Python Basics", "Ann One") and _titles(conn)["1"] == ("Python Basics", "Mine")
    assert _titles(conn)["2"][0] == "sanet.st 3111027767" and _titles(conn)["3"][0] is None  # nothing found for them
    assert titles.find_fixes(conn) == []


def _library(conn, tmp_path):
    a = tmp_path / "a"
    make_epub(a / "1.epub", title="sanet.st-The Gulf War", authors=["Ann One"])
    make_epub(a / "2.epub", title="Joshua Bloch", authors=["Effective Java"])
    make_epub(a / "3.epub", title="learn-rust-now", authors=["Ann One"])
    make_epub(a / "4.epub", title="Dune", authors=["Frank Herbert"])
    scan(conn, a, name="A")
    sha = {r["filename"][0]: r["sha256"] for r in conn.execute("SELECT filename, sha256 FROM files")}
    conn.execute("INSERT INTO online_lookups (sha256, query, status, data, fetched_at) VALUES (?, 'title:x', 'found', ?, 'x')",
                 (sha["2"], json.dumps(JAVA)))
    conn.commit()
    return a, sha


def _titles(conn):
    return {r["filename"][0]: (r["title"], r["authors"]) for r in conn.execute("SELECT filename, title, authors FROM files")}


def test_fix_only_what_is_chosen_and_keep_the_rest(conn, tmp_path):
    folder, sha = _library(conn, tmp_path)
    assert [p["kind"] for p in titles.find_fixes(conn)] == ["site", "swapped", "dashes"]
    assert titles.apply_fixes(conn, [sha["1"], sha["2"], sha["4"]]) == 2  # nothing to correct in 4
    assert titles.keep_titles(conn, [sha["3"]]) == 1
    want = {"1": ("The Gulf War", "Ann One"), "2": ("Effective Java", "Joshua Bloch"),
            "3": ("learn-rust-now", "Ann One"), "4": ("Dune", "Frank Herbert")}
    assert _titles(conn) == want and titles.find_fixes(conn) == []
    conn.execute("UPDATE files SET meta_version = 0")  # the next scan reads every file again
    conn.commit()
    scan(conn, folder, name="A")
    assert _titles(conn) == want and titles.find_fixes(conn) == []


def test_another_title_written_by_hand(server):  # noqa: F811
    base, app, dbp = server
    conn = db.connect(dbp)
    sha = [r[0] for r in conn.execute("SELECT DISTINCT sha256 FROM files ORDER BY id")]
    conn.execute("UPDATE files SET title = 'sanet.st course python', authors = 'Ann One'")
    conn.commit()
    fix_them = lambda typed: call(base, "/api/titles/fix", {"shas": sha, "typed": typed}, token=app.token)  # noqa: E731
    assert fix_them([{"shas": sha[:1], "title": " "}])[0] == 400
    status, r = fix_them([{"shas": sha[:1], "title": "A Course in Python", "authors": "Bob Two; Eve Six"},
                          {"shas": ["another book"], "title": "Not this one"}])
    now = {r["sha256"]: (r["title"], r["authors"]) for r in conn.execute("SELECT sha256, title, authors FROM files")}
    assert status == 200 and now[sha[0]] == ("A Course in Python", "Bob Two & Eve Six")
    assert all(now[s] == ("course python", "Ann One") for s in sha[1:]) and "another book" not in now
    assert call(base, "/api/undo", {"id": r["undo"]}, token=app.token)[0] == 200
    assert {r[0] for r in conn.execute("SELECT title FROM files")} == {"sanet.st course python"}
    conn.close()


def test_titles_and_authors_set_by_hand_are_respected(conn, tmp_path):
    from shelfwise import bookinfo

    _, sha = _library(conn, tmp_path)
    bookinfo.set_info(conn, [sha["1"]], title="sanet.st-Mine")
    bookinfo.set_info(conn, [sha["2"]], authors="Someone Else")
    bookinfo.set_info(conn, [sha["3"]], authors="Bob Two")
    assert [p["shas"] for p in titles.find_fixes(conn)] == [[sha["3"]]]  # only the title changes there
    titles.apply_fixes(conn, sha.values())
    assert _titles(conn)["3"] == ("Learn rust now", "Bob Two")


def test_cli_leaves_guesses(conn, tmp_path, capsys):
    make_epub(tmp_path / "a" / "1.epub", title="sanet.st-The Gulf War", authors=["Ann One"])
    make_epub(tmp_path / "a" / "2.epub", title="Ann One", authors=["the gulf war"])
    scan(conn, tmp_path / "a", name="A")
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    assert main(["--db", path, "book", "clean-titles"]) == 0
    assert "Nothing was changed" in capsys.readouterr().out and _titles(conn)["1"][0].startswith("sanet")
    assert main(["--db", path, "book", "clean-titles", "--apply"]) == 0
    assert _titles(conn) == {"1": ("The Gulf War", "Ann One"), "2": ("Ann One", "the gulf war")}


def test_undo_from_the_page(server):  # noqa: F811
    base, app, dbp = server
    conn = db.connect(dbp)
    post = lambda url, **body: call(base, url, body, token=app.token)  # noqa: E731
    sha = [r[0] for r in conn.execute("SELECT sha256 FROM files ORDER BY id")]
    conn.executemany("INSERT OR REPLACE INTO book_categories (sha256, category, source, review, updated_at) "
                     "VALUES (?, 'Cooking', 'keyword', 1, 'x')", [(s,) for s in sha])
    conn.execute("UPDATE files SET title = 'sanet.st-Dune'")
    conn.commit()

    def state():
        return ([tuple(r) for r in conn.execute("SELECT sha256, category, source, review FROM book_categories ORDER BY 1")],
                [r[0] for r in conn.execute("SELECT category FROM category_rejections")],
                [tuple(r) for r in conn.execute("SELECT title, authors, meta_source FROM files ORDER BY id")],
                conn.execute("SELECT COUNT(*) FROM book_edits").fetchone()[0])

    before = state()
    for path, body in (("/api/review/accept", {}), ("/api/review/reject", {}), ("/api/titles/fix", {}), ("/api/titles/keep", {}),
                       ("/api/category/set", {"category": "Travel"}), ("/api/book/info", {"authors": "Ann One"})):
        status, r = post(path, shas=sha, **body)
        assert status == 200 and state() != before, path
        status, back = post("/api/undo", id=r["undo"])
        assert status == 200 and back["restored"] == 2 and state() == before, path
        assert post("/api/undo", id=r["undo"])[0] == 409  # only once

    # only the last change, and not after a scan or a change to the categories themselves
    first = post("/api/review/accept", shas=sha[:1])[1]["undo"]
    second = post("/api/review/accept", shas=sha[1:])[1]["undo"]
    assert post("/api/undo", id=first)[0] == 409
    assert post("/api/categorize")[0] == 200
    app.job.done.wait(10)
    assert post("/api/undo", id=second)[0] == 409
    third = post("/api/category/set", shas=sha, category="Travel")[1]["undo"]
    assert post("/api/categories/remove", path="Travel")[0] == 200
    assert post("/api/undo", id=third)[0] == 409
    conn.close()


def test_rejected_category_can_be_allowed_again(server):  # noqa: F811
    base, app, dbp = server
    conn = db.connect(dbp)
    row = conn.execute("SELECT id, sha256 FROM files ORDER BY id LIMIT 1").fetchone()
    conn.execute("INSERT OR REPLACE INTO book_categories (sha256, category, source, review, updated_at) "
                 "VALUES (?, 'Cooking', 'keyword', 1, 'x')", (row["sha256"],))
    conn.commit()
    assert call(base, "/api/review/reject", {"shas": [row["sha256"]]}, token=app.token)[1]["rejected"] == 1
    assert call(base, f"/api/files/{row['id']}")[1]["rejected"] == ["Cooking"]
    assert call(base, "/api/review/allow", {"shas": [row["sha256"]], "whole_book": True}, token=app.token)[1]["allowed"] == 1
    assert call(base, f"/api/files/{row['id']}")[1]["rejected"] == []
    conn.close()
