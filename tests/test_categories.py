import json

from builders import make_epub, make_mobi, make_pdf

from shelfwise import categories as cats
from shelfwise import db
from shelfwise.metadata import extract
from shelfwise.online import Sources, SourceUnavailable, google_api_key, look_up, run_lookup
from shelfwise.scanner import scan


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
    assert cats.match_rules("Ficção científica", rules()).category == "Literature/Science Fiction"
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
    q, provider, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({"googleapis.com": g}, calls), Sources("k"))
    assert provider == "googlebooks" and data["subjects"] == ["Fiction"] and data["year"] == 1965
    assert "key=k" in calls[-1]


def test_google_books_is_not_asked_without_a_key(monkeypatch):
    monkeypatch.delenv("SHELFWISE_GOOGLE_API_KEY", raising=False)
    calls = []
    q, provider, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({}, calls))
    assert data is None and calls and all("googleapis" not in u for u in calls)


def refusing(host_part, code, responses=None):
    calls = []
    ok = fake_fetch(responses or {}, calls)

    def fetch(url):
        if host_part in url:
            calls.append(url)
            raise SourceUnavailable(host_part, code)
        return ok(url)
    return fetch, calls


def test_a_refusing_source_is_skipped_for_the_rest_of_the_run(conn, tmp_path):
    for name in ("Dune", "Emma", "Ulysses"):
        make_epub(tmp_path / "lib" / f"{name}.epub", title=name, authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    fetch, calls = refusing("googleapis.com", 429)
    c = run_lookup(conn, fetch=fetch, delay=0, google_key="k")
    assert c["errors"] == 0 and c["not_found"] == 3 and "stopped" not in c
    assert len([u for u in calls if "googleapis" in u]) == 1  # asked once, then skipped
    assert c["skipped"] and "429" in c["skipped"][0]


def test_lookup_stops_when_every_source_refuses(conn, tmp_path):
    for name in ("Dune", "Emma"):
        make_epub(tmp_path / "lib" / f"{name}.epub", title=name, authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    fetch, calls = refusing("", 429)
    c = run_lookup(conn, fetch=fetch, delay=0, google_key="")
    assert c["looked_up"] == 0 and "429" in c["stopped"]
    assert conn.execute("SELECT COUNT(*) FROM online_lookups").fetchone()[0] == 0  # nothing cached
    assert run_lookup(conn, fetch=fake_fetch({}, []), delay=0, google_key="")["total"] == 2


def test_google_key_from_settings(conn, monkeypatch):
    monkeypatch.delenv("SHELFWISE_GOOGLE_API_KEY", raising=False)
    assert google_api_key(conn) is None
    db.set_setting(conn, "google_api_key", " abc ")
    assert google_api_key(conn) == "abc"
    monkeypatch.setenv("SHELFWISE_GOOGLE_API_KEY", "env")
    assert google_api_key(conn) == "env"


def test_lookup_network_errors_are_not_cached(conn, tmp_path):
    from shelfwise.online import LookupError_

    make_epub(tmp_path / "lib" / "x.epub", title="Dune", authors=["Frank Herbert"])
    scan(conn, tmp_path / "lib", name="Disk")

    def broken(url):
        raise LookupError_("offline")

    c = run_lookup(conn, fetch=broken, delay=0)
    assert c["errors"] == 1
    assert c["last_error"] == "offline"  # the reason is shown, not just a count
    assert run_lookup(conn, fetch=fake_fetch({}, []), delay=0)["total"] == 1  # retried next time


def test_http_refusals_mark_the_source_unavailable(monkeypatch):
    import urllib.error
    import urllib.request

    import pytest

    from shelfwise import online

    def raiser(code):
        def urlopen(req, timeout=None, context=None):
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return urlopen

    monkeypatch.setattr(urllib.request, "urlopen", raiser(429))
    with pytest.raises(online.SourceUnavailable):
        online.http_get("https://www.googleapis.com/books/v1/volumes?q=x")
    monkeypatch.setattr(urllib.request, "urlopen", raiser(400))
    with pytest.raises(online.SourceUnavailable):
        online.http_get("https://www.googleapis.com/books/v1/volumes?q=x")
    with pytest.raises(online.LookupError_) as exc:
        online.http_get("https://openlibrary.org/search.json?q=x")
    assert not isinstance(exc.value, online.SourceUnavailable)
    monkeypatch.setattr(urllib.request, "urlopen", raiser(500))
    with pytest.raises(online.LookupError_) as exc:
        online.http_get("https://openlibrary.org/search.json?q=x")
    assert not isinstance(exc.value, online.SourceUnavailable)


# ---------------------------------------------------------------- weights, exceptions, review


def test_specific_terms_beat_generic_ones():
    r = rules_weighted()
    assert cats.match_rules("The Claude Bible", r).category == "Development/Data Science & AI"
    assert cats.match_rules("The Bible", r).category == "Religion & Spirituality"
    assert cats.match_rules("Python Programming Bible", r).category == "Development/Python"
    assert cats.match_rules("Programming in Java", r).category == "Development/Java"


def test_exceptions_cancel_a_rule():
    r = rules_weighted()
    assert cats.match_rules("Claude Monet: Painter of Light", r) is None
    assert cats.match_rules("Monty Python and the Holy Grail", r) is None


def rules_weighted():
    return [cats.Rule(kw, cat, w, cats._split_unless(u)) for kw, cat, w, u in cats._default_rule_rows()]


def test_generic_or_title_only_guesses_wait_for_review(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="The Claude Bible", authors=["Ann Writer"])
    make_epub(lib / "b.epub", title="The Bible", authors=["Various"])
    make_epub(lib / "c.epub", title="Short Stories of the Sea")
    scan(conn, lib, name="Disk")
    review = {r[0]: r[1] for r in conn.execute(
        "SELECT f.filename, bc.review FROM files f JOIN book_categories bc ON bc.sha256 = f.sha256")}
    assert tuple(category_of(conn, "a.epub")) == ("Development/Data Science & AI", "keyword")
    assert review["a.epub"] == 0  # "claude" is specific: applied directly
    assert review["b.epub"] == 1  # "bible" is generic
    assert review["c.epub"] == 1  # an ordinary title keyword is a guess
    queue = cats.review_queue(conn)
    assert queue["total"] == 2 and {i["filename"] for i in queue["items"]} == {"b.epub", "c.epub"}


def test_accept_and_reject_suggestions(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "b.epub", title="The Bible")
    make_epub(lib / "c.epub", title="Short Stories of the Sea")
    scan(conn, lib, name="Disk")
    sha = {r[0]: r[1] for r in conn.execute("SELECT filename, sha256 FROM files")}
    assert cats.accept_suggestions(conn, [sha["b.epub"]]) == 1
    assert tuple(category_of(conn, "b.epub")) == ("Religion & Spirituality", "manual")
    cats.categorize(conn, recompute=True)
    assert category_of(conn, "b.epub")["source"] == "manual"  # accepted = never changed
    before = category_of(conn, "c.epub")["category"]
    assert cats.reject_suggestions(conn, [sha["c.epub"]]) == 1
    assert category_of(conn, "c.epub")["category"] != before
    cats.categorize(conn, recompute=True)
    assert category_of(conn, "c.epub")["category"] != before  # never suggested again
    assert cats.review_queue(conn)["total"] == (1 if category_of(conn, "c.epub")["category"] else 0)


def test_wrong_online_match_is_ignored(conn, tmp_path):
    make_epub(tmp_path / "lib" / "x.epub", title="Claude Bible", authors=["Ann Writer"])
    scan(conn, tmp_path / "lib", name="Disk")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    # cached answer from an older version that matched the wrong book
    conn.execute(
        "INSERT INTO online_lookups (sha256, query, provider, status, data, fetched_at) VALUES (?, ?, ?, 'found', ?, 'x')",
        (sha, "title:Claude Bible author:writer", "openlibrary",
         json.dumps({"title": "The Bible", "authors": [], "subjects": ["Bible", "Religion"]})),
    )
    cats.categorize(conn, recompute=True)
    assert tuple(category_of(conn, "x.epub")) == ("Development/Data Science & AI", "keyword")


def test_online_title_search_needs_title_and_author(tmp_path):
    calls = []
    search = {"docs": [{"title": "The Bible", "subject": ["Bible"]},
                       {"title": "Dune", "author_name": ["Someone Else"], "subject": ["Cooking"]}]}
    _, _, data = look_up(None, "Claude Bible", "Ann Writer", fake_fetch({"search.json": search}, calls))
    assert data is None
    _, _, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({"search.json": search}, calls))
    assert data is None
    search = {"docs": [{"title": "Dune", "author_name": ["Frank Herbert"], "subject": ["Science fiction"]}]}
    _, _, data = look_up(None, "Dune", "Frank Herbert", fake_fetch({"search.json": search}, calls))
    assert data["title"] == "Dune"


def test_rule_weight_and_exceptions_are_editable(conn):
    cats.add_rule(conn, "Bible", "Religion & Spirituality", priority=-1, unless="claude, python")
    rule = next(r for r in cats.list_rules(conn) if r["keyword"] == "bible" and r["category"] == "Religion & Spirituality")
    assert rule["priority"] == -1 and rule["unless"] == "claude; python"
    import pytest
    with pytest.raises(ValueError):
        cats.add_rule(conn, "x", "Y", priority=5)


def test_old_catalog_gets_weights_and_is_recategorized(tmp_path):
    path = tmp_path / "c.sqlite"
    conn = db.connect(path)
    make_epub(tmp_path / "lib" / "x.epub", title="The Claude Bible")
    scan(conn, tmp_path / "lib", name="Disk")
    # look like the previous version: no weights, no AI keywords, wrong category
    conn.execute("UPDATE category_rules SET priority = 0, unless = NULL")
    conn.execute("DELETE FROM category_rules WHERE keyword = 'claude'")
    conn.execute("UPDATE book_categories SET category = 'Religion & Spirituality', review = 0")
    db.set_setting(conn, "default_rules_version", "1")
    conn.close()
    conn = db.connect(path)
    assert tuple(category_of(conn, "x.epub")) == ("Development/Data Science & AI", "keyword")
    assert conn.execute("SELECT priority FROM category_rules WHERE keyword = 'bible'").fetchone()[0] == -1
    conn.close()


def test_lookup_again_choices(conn, tmp_path):
    from shelfwise.online import candidates, pending_counts

    for name in ("Dune", "Emma", "Ulysses"):
        make_epub(tmp_path / "lib" / f"{name}.epub", title=name, authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    search = {"docs": [{"title": "Dune", "author_name": ["Someone"], "subject": ["Science fiction"]}]}
    run_lookup(conn, scope="all", fetch=fake_fetch({"search.json": search}, []), delay=0)
    status = {r[0]: r[1] for r in conn.execute(
        "SELECT f.title, ol.status FROM files f JOIN online_lookups ol ON ol.sha256 = f.sha256")}
    assert status == {"Dune": "found", "Emma": "not_found", "Ulysses": "not_found"}
    assert candidates(conn, "all") == []
    assert {r["title"] for r in candidates(conn, "all", again="not_found")} == {"Emma", "Ulysses"}
    assert len(candidates(conn, "all", again="all")) == 3
    assert pending_counts(conn)["all"] == {"none": 0, "not_found": 2, "all": 3}
    dune = conn.execute("SELECT sha256 FROM files WHERE title = 'Dune'").fetchone()[0]
    calls = []
    c = run_lookup(conn, shas=[dune], fetch=fake_fetch({"search.json": search}, calls), delay=0)
    assert c["looked_up"] == 1 and c["found"] == 1 and len(calls) == 1  # asked again although found
    import pytest
    with pytest.raises(ValueError):
        candidates(conn, again="bogus")


def test_title_variants_drop_extras_online_catalogs_lack():
    from shelfwise.online import title_variants

    assert title_variants("Dune (Dune Chronicles, Book 1)") == ["Dune (Dune Chronicles, Book 1)", "Dune"]
    assert title_variants("Dune: Deluxe Edition") == ["Dune: Deluxe Edition", "Dune"]
    assert title_variants("The Hobbit [retail]") == ["The Hobbit [retail]", "The Hobbit"]
    assert title_variants("Os Maias - Edição Livros do Brasil") == ["Os Maias - Edição Livros do Brasil", "Os Maias"]
    assert title_variants("Dune") == ["Dune"]


def test_title_search_retries_without_the_extras():
    calls = []
    hit = {"docs": [{"title": "Dune", "author_name": ["Frank Herbert"], "subject": ["Science fiction"],
                     "language": ["eng", "pol"]}]}

    def fetch(url):
        calls.append(url)
        return hit if "title=Dune&" in url else {"docs": []}

    _, provider, data = look_up(None, "Dune (Dune Chronicles, Book 1)", "Frank Herbert", fetch)
    assert provider == "openlibrary" and data["title"] == "Dune"
    assert len(calls) == 2
    assert data["language"] is None  # several edition languages: none is trusted


def test_https_uses_the_operating_system_certificate_check():
    import ssl

    from shelfwise import online

    ctx = online.ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert type(ctx).__module__.startswith("truststore")


def test_a_refused_certificate_explains_what_may_be_intercepting(monkeypatch):
    import ssl
    import urllib.error
    import urllib.request

    import pytest

    from shelfwise import online

    def refuse(req, timeout=None, context=None):
        raise urllib.error.URLError(ssl.SSLCertVerificationError("untrusted root"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(online.SourceUnavailable, match="internet provider") as err:
        online.http_get("https://openlibrary.org/search.json?q=x")
    assert "https://openlibrary.org" in str(err.value)


def test_intercepted_open_library_is_skipped_for_google_books(conn, tmp_path):
    from shelfwise.online import SourceUnavailable

    for name in ("Dune", "Emma"):
        make_epub(tmp_path / "lib" / f"{name}.epub", title=name, authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    calls = []

    def fetch(url):
        calls.append(url)
        if "openlibrary.org" in url:
            raise SourceUnavailable("openlibrary.org", None, "openlibrary.org: not the site's own certificate")
        if "googleapis" not in url:
            return {}
        return {"items": [{"volumeInfo": {"title": "Dune", "authors": ["Someone"], "categories": ["Fiction"]}}]}

    c = run_lookup(conn, fetch=fetch, delay=0, google_key="k")
    assert c["found"] == 1 and c["not_found"] == 1 and c["errors"] == 0 and "stopped" not in c
    assert len([u for u in calls if "openlibrary" in u]) == 1  # asked once, then skipped
    assert "certificate" in c["skipped"][0]

    c = run_lookup(conn, fetch=refusing("", 403)[0], delay=0, google_key="", again="all")
    assert c["looked_up"] == 0 and "Google API key" in c["stopped"]
