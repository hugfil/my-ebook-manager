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
    assert ["openlibrary" in calls[0], libs.PORBASE in calls[1], libs.BNF in calls[2]] == [True] * 3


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
    assert "3 times in a row" in sources.unavailable[libs.BNF]  # not waited for again in this run
    # found nowhere, but one did not answer: not "not found"
    with pytest.raises(LookupError_, match="timed out"):
        look_up(None, "Emma", None, fetcher({libs.BNF: down}, []))
    with pytest.raises(LookupError_, match="unexpected answer"):
        look_up(None, "Emma", None, fetcher({libs.BNF: "<html><p>Maintenance</html>"}, []))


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
    fetch = fetcher({libs.BNF: SourceUnavailable(libs.BNF, 429)}, [])
    assert look_up(None, "Emma", None, fetch, sources)[2] is None
    assert not sources.use("bnf") and sources.use("openlibrary")
