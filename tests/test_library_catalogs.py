"""PORBASE and BnF in the online lookup. The records are shortened from real answers."""

import pytest
from builders import make_epub

from shelfwise import db, online
from shelfwise import library_catalogs as libs
from shelfwise.online import LookupError_, Sources, SourceUnavailable, look_up, run_lookup
from shelfwise.scanner import scan


def record(*fields):
    """fields: (tag, "a", value, "b", value...)"""
    out = ""
    for tag, *subs in fields:
        inner = "".join(f'<m:subfield code="{c}">{v}</m:subfield>' for c, v in zip(subs[::2], subs[1::2]))
        out += f'<m:datafield tag="{tag}" ind1=" " ind2=" ">{inner}</m:datafield>'
    return f"<m:record>{out}</m:record>"


def answer(*records):
    return f'<?xml version="1.0" encoding="UTF-8"?><x xmlns:m="info:lc/xmlns/marcxchange-v2">{"".join(records)}</x>'


SAFFRON = record(
    ("010", "a", "978-972-20-3083-0"), ("101", "a", "por", "c", "eng"), ("105", "a", "y   z   000ay"),
    ("200", "a", "&#x98;A &#x9c;cozinha açafrão", "e", "romance", "f", "Yasmin Crowther"),
    ("210", "a", "Lisboa", "c", "Dom Quixote", "d", "2008"), ("215", "a", "260, [3] p."),
    ("675", "a", '821.111-31"20"'), ("700", "a", "Crowther", "b", "Yasmin"),
    ("702", "a", "Caldas", "b", "Miguel Castro", "4", "730"))
BLINDNESS = record(
    ("101", "a", "fre", "c", "por"), ("200", "a", "L'aveuglement", "e", "roman"),
    ("210", "a", "Paris", "c", "Éd. du Seuil", "d", "1997"), ("215", "a", "302 p."),
    ("454", "t", "Ensaio sobre a cegueira"), ("676", "a", "869.34 (oeuvre)"),
    ("700", "a", "Saramago", "b", "José", "4", "070"))
MISSING = '<?xml version="1.0"?><urn-response><error>Registo inexistente</error></urn-response>'


def fetcher(answers, calls):
    def fetch(url):
        calls.append(url)
        for part, value in answers.items():
            if part in url:
                if isinstance(value, Exception):
                    raise value
                return value
        return {}
    return fetch


def test_a_portuguese_isbn_is_asked_to_porbase_first():
    calls = []
    query, provider, data = look_up("9789722030830", "x", None, fetcher({libs.PORBASE: answer(SAFFRON)}, calls))
    assert provider == "porbase" and len(calls) == 1 and calls[0].endswith("id=9789722030830")
    assert data == {"title": "A cozinha açafrão", "authors": ["Yasmin Crowther"], "subjects": ["Fiction"],
                    "publisher": "Dom Quixote", "year": 2008, "pages": 260, "language": "por"}


def test_other_isbns_go_on_until_one_knows():
    calls = []
    fetch = fetcher({libs.PORBASE: MISSING, libs.BNF: answer(BLINDNESS)}, calls)
    _, provider, data = look_up("9782020289528", None, None, fetch)
    assert provider == "bnf" and data["publisher"] == "Éd. du Seuil"
    assert ["openlibrary" in u for u in calls] == [True, False] and libs.BNF in calls[1]
    assert look_up("9780520266780", None, None, fetcher({libs.PORBASE: answer(SAFFRON)}, []))[1] == "porbase"  # the last one


def test_a_book_is_found_by_its_original_title(tmp_path):
    conn = db.connect(tmp_path / "c.sqlite")
    make_epub(tmp_path / "lib" / "x.epub", title="Ensaio sobre a Cegueira", authors=["José Saramago"])
    scan(conn, tmp_path / "lib", name="Disk")
    conn.execute("UPDATE files SET publisher = NULL, language = NULL, year = NULL, isbn = NULL, subjects = NULL")
    calls = []
    other = record(("200", "a", "Ensaio sobre a cegueira"), ("700", "a", "Somebody", "b", "Else"), ("676", "a", "641.5"))
    c = run_lookup(conn, fetch=fetcher({libs.BNF: answer(other, BLINDNESS)}, calls), delay=0, google_key="")
    assert c["found"] == 1 and c["sources"] == ["Open Library", "PORBASE", "BnF"]
    assert tuple(conn.execute("SELECT category, source FROM book_categories").fetchone()) == ("Literature/Fiction", "online")
    # the French edition's own data is not this book's
    assert tuple(conn.execute("SELECT publisher, year, language FROM files").fetchone()) == (None, None, None)
    assert all(libs.PORBASE not in u for u in calls)  # it only knows ISBNs
    conn.close()


@pytest.mark.parametrize("number, words", [
    ('821.134.3-31"19"', "Fiction"), ("821.134.3(81)-1", "Poetry"), ("869.0-31", "Fiction"), ("82-2", "Drama"),
    ("821.134.3-94", "Literature"), ("004.43", "Programming languages"), ("004.8", "Artificial intelligence"),
    ("159.9", "Psychology"), ("28", "Religion"), ("94(469)", "History"), ("911.3", ""), ("(048)", ""), ("", ""),
])
def test_udc(number, words):
    assert libs.udc_words(number) == words


@pytest.mark.parametrize("number, words", [
    ("869.34 (oeuvre)", "Fiction"), ("823.914", "Fiction"), ("843", "Fiction"), ("841.8", "Poetry"),
    ("005.133", "Programming"), ("006.31", "Artificial intelligence"), ("158.1", "Self help"), ("153.42", "Psychology"),
    ("944", "History"), ("B", ""), ("", ""),
])
def test_dewey(number, words):
    assert libs.dewey_words(number) == words


def test_topics_without_a_number():
    def subjects(*fields):
        return libs.records(answer(record(*fields)))[0].subjects()
    assert subjects(("606", "a", "Roman portugais", "y", "XIXe siècle"))[0] == "Fiction"
    assert subjects(("606", "a", "Cosmologie")) == ["Astronomy", "Cosmologie"]
    assert subjects(("105", "a", "||||z   00|a|")) == ["Fiction"]  # coded: a novel
    assert subjects(("105", "a", "||||z   00|y|")) == []


def test_a_service_with_problems_does_not_hide_the_others():
    down = LookupError_("catalogue.bnf.fr: timed out")
    google = {"items": [{"volumeInfo": {"title": "Emma", "categories": ["Fiction"]}}]}
    sources = Sources("k")
    fetch = fetcher({libs.BNF: down, "googleapis": google}, [])
    for _ in range(3):
        assert look_up(None, "Emma", None, fetch, sources)[1] == "googlebooks"
    assert "timed out" in sources.rests("bnf") and not sources.unavailable
    # not waited for again so soon, but the book is not marked as not found
    calls = []
    with pytest.raises(LookupError_, match="was not asked about this book: .*timed out") as err:
        look_up(None, "Ulysses", None, fetcher({libs.BNF: down}, calls), sources)
    assert err.value.others_answered and all(libs.BNF not in u for u in calls)
    sources.resting[libs.BNF] = (0.0, "")  # some minutes later
    assert look_up(None, "Ensaio sobre a cegueira", "José Saramago",
                   fetcher({libs.BNF: answer(BLINDNESS)}, []), sources)[1] == "bnf"
    # found nowhere, but one did not answer: not "not found"
    with pytest.raises(LookupError_, match="timed out"):
        look_up(None, "Emma", None, fetcher({libs.BNF: down}, []))
    with pytest.raises(LookupError_, match="unexpected answer"):
        look_up(None, "Emma", None, fetcher({libs.BNF: "<html><p>Maintenance</html>"}, []))


def test_one_slow_service_does_not_end_the_run(conn, tmp_path):
    for i in range(8):
        make_epub(tmp_path / "lib" / f"{i}.epub", title=f"Book number {i}", authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    c = run_lookup(conn, fetch=fetcher({libs.BNF: LookupError_("timed out")}, []), delay=0, google_key="")
    assert c["errors"] == 8 and "stopped" not in c  # Open Library answered: the connection works
    assert run_lookup(conn, fetch=fetcher({}, []), delay=0, google_key="")["not_found"] == 8  # asked again by default


def test_only_the_library_catalogs_answer_in_xml(monkeypatch):
    class Resp:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(online.urllib.request, "urlopen", lambda *a, **k: Resp(b'{"a": 1}'))
    assert online.http_get("https://openlibrary.org/x") == {"a": 1}
    assert online.http_get(f"https://{libs.BNF}/x") == '{"a": 1}'


def test_a_refusing_library_is_left_out():
    sources = Sources()
    fetch = fetcher({libs.BNF: SourceUnavailable(libs.BNF, 403)}, [])
    assert look_up(None, "Emma", None, fetch, sources)[2] is None
    assert not sources.use("bnf") and sources.use("openlibrary")


def test_books_after_the_daily_limit_are_not_marked_as_not_found(conn, tmp_path):
    for t in ("Dune", "Emma", "Ulysses", "Orlando", "Hamlet", "Candide", "Faust"):
        make_epub(tmp_path / "lib" / f"{t}.epub", title=t, authors=["Someone"])
    scan(conn, tmp_path / "lib", name="Disk")
    calls = []
    fetch = fetcher({"googleapis": SourceUnavailable("www.googleapis.com", 429)}, calls)
    c = run_lookup(conn, fetch=fetch, delay=0, google_key="k")
    assert (c["errors"], c["not_found"]) == (7, 0) and "tomorrow" in c["later"] and "stopped" not in c
    assert len([u for u in calls if "googleapis" in u]) == 1
    google = {"items": [{"volumeInfo": {"title": "Emma", "authors": ["Someone"], "categories": ["Fiction"]}}]}
    c = run_lookup(conn, fetch=fetcher({"googleapis": google}, []), delay=0, google_key="k")  # the next day
    assert (c["total"], c["found"], c["not_found"]) == (7, 1, 6)


def test_titles_as_they_come_from_files():
    from shelfwise.online import readings

    assert readings("site.st Python Automation", None) == [("Python Automation", None)]
    assert readings("www.site.com - Dune", "Frank Herbert") == [("Dune", "Frank Herbert")]
    assert readings("Software Design by Hassan Gomaa", None) == [("Software Design", "Hassan Gomaa")]
    for same in ("ASP.NET Core in Action", "Salesforce.com For Dummies", "Socket.io Cookbook", "Learning by Doing", "Dr. Strange"):
        assert readings(same, None) == [(same, None)]
    assert readings("Cesário Verde", "Cânticos do Realismo")[1] == ("Cânticos do Realismo", "Cesário Verde")


def test_an_isbn_in_the_title_is_used():
    calls = []
    query, provider, _ = look_up(None, "site.st 0387986839", None, fetcher({libs.BNF: answer(BLINDNESS)}, calls))
    assert query == "isbn:9780387986838" and provider == "bnf"
    assert all("site.st" not in u for u in calls)


def test_title_and_author_exchanged_need_both_to_match():
    swapped = ("José Saramago", "Ensaio sobre a Cegueira")
    fetch = fetcher({libs.BNF: answer(BLINDNESS)}, [])
    query, provider, data = look_up(None, *swapped, fetch)
    assert provider == "bnf" and online.match_quality(*swapped, query, data) == "title_author"
    data = {**data, "authors": []}
    assert online.match_quality(*swapped, query, data) is None


def test_a_match_by_title_only_fills_nothing_in(conn, tmp_path):
    make_epub(tmp_path / "lib" / "x.epub", title="Reason - March 2024", authors=[])
    make_epub(tmp_path / "lib" / "y.epub", title="Emma", authors=["Jane Austen"])
    scan(conn, tmp_path / "lib", name="Disk")
    conn.execute("UPDATE files SET publisher = NULL, isbn = NULL, authors = CASE title WHEN 'Emma' THEN authors END")
    answers = [{"title": t, "authors": [a], "publisher": "P", "categories": ["Philosophy"]}
               for t, a in (("Reason", "Another One"), ("Emma", "Jane Austen"))]
    google = {"items": [{"volumeInfo": v} for v in answers]}
    c = run_lookup(conn, fetch=fetcher({"googleapis": google}, []), delay=0, google_key="k")
    assert c["found"] == 2
    assert dict(conn.execute("SELECT title, publisher FROM files").fetchall()) == {"Reason - March 2024": None, "Emma": "P"}
    assert conn.execute("SELECT review FROM book_categories b JOIN files f USING (sha256) "
                        "WHERE f.title LIKE 'Reason%'").fetchone()[0] == 1  # the category waits for a yes
