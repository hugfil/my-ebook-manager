import json

from builders import make_epub, make_mobi, make_pdf

from ebook_manager import categories as cats
from ebook_manager import db
from ebook_manager.metadata import extract
from ebook_manager.online import look_up, run_lookup
from ebook_manager.scanner import scan


def category_of(conn, filename):
    return conn.execute(
        "SELECT bc.category, bc.source FROM files f LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "WHERE f.filename = ?",
        (filename,),
    ).fetchone()


# ---------------------------------------------------------------- extraction


def test_subjects_are_extracted(tmp_path):
    assert extract(make_epub(tmp_path / "a.epub", subjects=["Computers / Programming / Java", "Fiction"])).subjects == [
        "Computers / Programming / Java", "Fiction"]
    assert extract(make_pdf(tmp_path / "b.pdf", title="X", keywords="java; spring, jvm")).subjects == ["java", "spring", "jvm"]
    assert extract(make_mobi(tmp_path / "c.mobi", subjects=["Music"])).subjects == ["Music"]


# ---------------------------------------------------------------- rules


def rules():
    return [cats.Rule(cats.norm_text(k).strip(), c) for c, kws in cats.DEFAULT_RULES.items() for k in kws]


def test_most_specific_rule_wins():
    assert cats.match_rules("Programming in Java", rules()).category == "Development/Java"
    assert cats.match_rules("COMPUTERS / Programming Languages / C#", rules()).category == "Development/.NET"
    assert cats.match_rules("Science-Fiction & Fantasy", rules()).category == "Literature/Science Fiction"
    assert cats.match_rules("Science fiction", rules()).category == "Literature/Science Fiction"
    assert cats.match_rules("FICTION / Fantasy / Epic", rules()).category == "Literature/Fantasy"
    assert cats.best_match(["Fiction", "Science fiction"], rules())[0].category == "Literature/Science Fiction"


def test_keywords_match_whole_words_only():
    assert cats.match_rules("Javanese cooking", rules()).category == "Cooking"  # not Java
    assert cats.match_rules("Untitled", rules()) is None


# ---------------------------------------------------------------- auto-categorize on scan


def test_scan_suggests_categories_from_each_source(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Some Book", subjects=["FICTION / Fantasy / Epic"])
    make_epub(lib / "Programacao" / "Java" / "b.epub", title="Untitled Notes")
    make_epub(lib / "misc" / "c.epub", title="Learning Python, 5th Edition")
    make_epub(lib / "misc" / "d.epub", title="Untitled")
    scan(conn, lib, name="Disk")
    assert tuple(category_of(conn, "a.epub")) == ("Literature/Fantasy", "embedded")
    assert tuple(category_of(conn, "b.epub")) == ("Development/Java", "folder")
    assert tuple(category_of(conn, "c.epub")) == ("Development/Python", "keyword")
    assert category_of(conn, "d.epub")["category"] is None


def test_generic_folders_are_ignored(conn, tmp_path):
    make_epub(tmp_path / "lib" / "ebooks" / "pdf" / "x.epub", title="Untitled")
    scan(conn, tmp_path / "lib", name="Disk")
    assert category_of(conn, "x.epub")["category"] is None


def test_manual_category_always_wins(conn, tmp_path):
    make_epub(tmp_path / "lib" / "a.epub", title="Learning Python")
    scan(conn, tmp_path / "lib", name="Disk")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    cats.set_manual(conn, [sha], "Education/Courses")
    cats.categorize(conn, recompute=True)
    make_epub(tmp_path / "lib" / "a.epub", title="Learning Python 2", body="changed")
    scan(conn, tmp_path / "lib", name="Disk")
    sha2 = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    cats.set_manual(conn, [sha2], "Education/Courses")
    scan(conn, tmp_path / "lib", name="Disk")
    assert tuple(category_of(conn, "a.epub")) == ("Education/Courses", "manual")
    assert "Education" in [c["path"] for c in cats.list_categories(conn)]
    cats.clear_manual(conn, [sha2])
    assert tuple(category_of(conn, "a.epub")) == ("Development/Python", "keyword")


def test_rename_and_remove_category(conn, tmp_path):
    make_epub(tmp_path / "lib" / "a.epub", title="Effective Java")
    scan(conn, tmp_path / "lib", name="Disk")
    cats.rename_category(conn, "Development", "Programming")
    assert category_of(conn, "a.epub")["category"] == "Programming/Java"
    paths = [c["path"] for c in cats.list_categories(conn)]
    assert "Programming/Java" in paths and "Development/Java" not in paths
    assert cats.match_rules("java", cats.load_rules(conn)).category == "Programming/Java"
    assert cats.remove_category(conn, "Programming") == 1
    assert category_of(conn, "a.epub")["category"] is None


def test_custom_rule(conn, tmp_path):
    make_epub(tmp_path / "lib" / "a.epub", title="Zettelkasten Method")
    scan(conn, tmp_path / "lib", name="Disk")
    assert category_of(conn, "a.epub")["category"] is None
    cats.add_rule(conn, "Zettelkasten", "Self-Help/Note taking")
    cats.categorize(conn)
    assert category_of(conn, "a.epub")["category"] == "Self-Help/Note taking"


def test_old_catalog_is_migrated_and_refreshed(tmp_path):
    """A v2 catalog without the new columns gets them, and a rescan reads subjects."""
    import sqlite3

    dbp = tmp_path / "old.sqlite"
    make_epub(tmp_path / "lib" / "a.epub", title="Untitled", subjects=["Poetry"])
    conn = db.connect(dbp)
    scan(conn, tmp_path / "lib", name="Disk")
    conn.close()
    raw = sqlite3.connect(dbp)  # make it look like a version-2 catalog
    raw.executescript(
        "DROP TABLE book_categories; UPDATE files SET subjects = NULL, meta_version = 0; PRAGMA user_version = 2;"
    )
    raw.close()
    conn = db.connect(dbp)
    res = scan(conn, tmp_path / "lib", name="Disk")
    assert res.unchanged == 1 and res.updated == 0
    assert tuple(category_of(conn, "a.epub")) == ("Literature/Poetry", "embedded")
    conn.close()


# ---------------------------------------------------------------- online lookup


def fake_fetch(responses, calls):
    def fetch(url):
        calls.append(url)
        for key, value in responses.items():
            if key in url:
                return value
        return {}
    return fetch


def test_lookup_by_isbn_sends_only_the_isbn(conn, tmp_path):
    make_epub(tmp_path / "lib" / "secret-folder" / "x.epub", title="Untitled", isbn="9780306406157", authors=["Someone Private"])
    scan(conn, tmp_path / "lib", name="Disk")
    calls = []
    ol = {"ISBN:9780306406157": {"title": "Head First Java", "subjects": [{"name": "Java (Computer program language)"}],
                                  "publishers": [{"name": "O'Reilly"}], "publish_date": "2005", "number_of_pages": 688}}
    c = run_lookup(conn, fetch=fake_fetch({"openlibrary.org/api/books": ol}, calls), delay=0)
    assert c["found"] == 1
    assert len(calls) == 1 and "9780306406157" in calls[0]
    assert all("secret" not in u and "Private" not in u and "x.epub" not in u for u in calls)
    assert tuple(category_of(conn, "x.epub")) == ("Development/Java", "online")
    row = conn.execute("SELECT publisher, pages FROM files").fetchone()
    assert row["publisher"] == "Pub"  # value from the file is kept
    assert row["pages"] == 688  # empty field filled
    # cached: nothing to do the second time
    calls.clear()
    assert run_lookup(conn, fetch=fake_fetch({}, calls), delay=0)["total"] == 0
    assert calls == []


def test_lookup_by_title_rejects_a_different_book(tmp_path):
    calls = []
    search = {"docs": [{"title": "A Totally Different Book", "subject": ["Cooking"]}]}
    q, provider, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({"search.json": search}, calls))
    assert data is None
    assert any("title=Dune" in u for u in calls)


def test_lookup_falls_back_to_google_books(tmp_path):
    calls = []
    g = {"items": [{"volumeInfo": {"title": "Dune", "categories": ["Fiction"], "publishedDate": "1965-08-01", "pageCount": 412}}]}
    q, provider, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({"googleapis.com": g}, calls))
    assert provider == "googlebooks" and data["subjects"] == ["Fiction"] and data["year"] == 1965


def test_lookup_network_errors_are_not_cached(conn, tmp_path):
    from ebook_manager.online import LookupError_

    make_epub(tmp_path / "lib" / "x.epub", title="Dune", authors=["Frank Herbert"])
    scan(conn, tmp_path / "lib", name="Disk")

    def broken(url):
        raise LookupError_("offline")

    c = run_lookup(conn, fetch=broken, delay=0)
    assert c["errors"] == 1
    assert run_lookup(conn, fetch=fake_fetch({}, []), delay=0)["total"] == 1  # retried next time


def test_default_rules_are_english_only_and_old_portuguese_ones_are_removed(tmp_path):
    from ebook_manager.categories import DEFAULT_RULES, RETIRED_DEFAULT_RULES

    defaults = {k for kws in DEFAULT_RULES.values() for k in kws}
    assert not defaults & {k for k, _ in RETIRED_DEFAULT_RULES}

    path = tmp_path / "old.sqlite"
    conn = db.connect(path)
    # a catalog seeded by the first version, plus a Portuguese rule the user added
    conn.execute("INSERT INTO category_rules (keyword, category, priority) VALUES ('poesia', 'Literature/Poetry', 0)")
    conn.execute("INSERT INTO category_rules (keyword, category, priority) VALUES ('romance policial', 'Literature/Mystery & Thriller', 5)")
    db.set_setting(conn, "default_rules_version", "1")
    conn.close()

    conn = db.connect(path)
    keywords = {r[0] for r in conn.execute("SELECT keyword FROM category_rules")}
    assert "poesia" not in keywords
    assert "romance policial" in keywords  # user rules are kept
    assert "poetry" in keywords
