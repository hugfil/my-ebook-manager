"""National library catalogs used by the online lookup: Portugal and France.

PORBASE (National Library of Portugal and other Portuguese libraries) finds a book
by its ISBN. The BnF (National Library of France) also finds it by title and author,
in the language it was first written in too: a French translation names the original.
Both are free, need no key and answer in the same format, UNIMARC in XML.

Libraries describe the topic of a book mostly with a classification number: UDC in
Portugal, Dewey in France. The numbers are turned into words here, so that the
keyword rules can suggest a category from them.
"""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET

from .metadata import parse_year

PORBASE = "urn.porbase.org"
BNF = "catalogue.bnf.fr"
HOSTS = (PORBASE, BNF)
NS = "{info:lc/xmlns/marcxchange-v2}"

# number -> words; the longest number that starts the book's own wins
_UDC = {
    "004": "Computing", "004.056": "Computer security", "004.42": "Programming", "004.43": "Programming languages",
    "004.45": "Operating systems", "004.65": "Databases", "004.7": "Computer networking",
    "004.8": "Artificial intelligence", "087.5": "Juvenile", "1": "Philosophy", "159.9": "Psychology",
    "2": "Religion", "316": "Sociology", "32": "Politics", "33": "Economics", "37": "Education",
    "51": "Mathematics", "519.2": "Probability and statistics", "52": "Astronomy", "53": "Physics", "54": "Chemistry",
    "57": "Biology", "58": "Biology: plants", "59": "Biology: animals", "61": "Medicine", "641": "Cooking",
    "65": "Business", "658": "Management", "681.3": "Computing", "72": "Architecture", "741.5": "Comics",
    "74": "Drawing", "75": "Painting", "77": "Photography", "78": "Music", "80": "Literature",
    "81": "Linguas", "82": "Literature", "86": "Literature", "91": "Travel", "910": "Travel", "911": "",
    "929": "Biography", "93": "History", "94": "History",
}
_DEWEY = {
    "004": "Computing", "004.6": "Computer networking", "005": "Programming", "005.43": "Operating systems",
    "005.7": "Databases", "005.8": "Computer security", "006": "Computing", "006.3": "Artificial intelligence",
    "1": "Philosophy", "15": "Psychology", "158": "Self help", "2": "Religion", "30": "Sociology", "32": "Politics",
    "33": "Economics", "37": "Education", "4": "Linguas", "51": "Mathematics", "519": "Probability and statistics",
    "52": "Astronomy", "53": "Physics", "54": "Chemistry", "57": "Biology", "58": "Biology: plants",
    "59": "Biology: animals", "61": "Medicine", "641": "Cooking", "65": "Business", "658": "Management",
    "72": "Architecture", "74": "Drawing", "741.5": "Comics", "75": "Painting", "77": "Photography", "78": "Music",
    "8": "Literature", "91": "Travel", "911": "", "912": "", "92": "Biography", "93": "History", "94": "History",
    "95": "History", "96": "History", "97": "History", "98": "History", "99": "History",
}
# French topics, for the books that have no number ("Roman portugais -- XXe siècle")
_FRENCH = [(re.compile(p, re.I), words) for p, words in (
    (r"^romans?\b|: romans?\b|^nouvelles\b", "Fiction"), (r"^po[eé]sie|^po[eè]mes", "Poetry"),
    (r"^th[eé][aâ]tre", "Drama"), (r"bandes? dessin[eé]es?", "Comics"), (r"science-fiction", "Science fiction"),
    (r"romans? polici", "Crime fiction"), (r"jeunesse", "Juvenile"), (r"^(auto)?biographies?\b", "Biography"),
    (r"^histoire\b|\bhistoire$", "History"), (r"^politique|^d[eé]mocratie", "Politics"),
    (r"et soci[eé]t[eé]|^sociologie", "Sociology"), (r"^cuisine", "Cooking"), (r"^cosmologie|^astronomie", "Astronomy"),
    (r"^math[eé]matiques", "Mathematics"), (r"^religion|^christianisme|^islam", "Religion"),
    (r"^musique", "Music"), (r"^photographie", "Photography"), (r"apprentissage automatique", "Machine learning"),
    (r"langage de programmation", "Programming"), (r"^bases de donn[eé]es", "Databases"),
)]
_FORMS = {"1": "Poetry", "2": "Drama", "3": "Fiction"}


def _longest(number: str, table: dict[str, str]) -> str:
    return next((table[number[:n]] for n in range(len(number), 0, -1) if number[:n] in table), "")


def udc_words(number: str) -> str:
    """'821.134.3-31"20"' -> 'Fiction', '004.43' -> 'Programming languages'."""
    number = number.strip()
    # literature: 821... and the older 82, 860, 869.0, with the form after a hyphen
    if m := re.match(r"8[26][\d.]*(?:\([^)]*\))?-(\d)", number):
        return _FORMS.get(m.group(1), "Literature")
    m = re.match(r"\d[\d.]*", number)
    return _longest(m.group().rstrip("."), _UDC) if m else ""


def dewey_words(number: str) -> str:
    """'869.34' -> 'Fiction', '005.133' -> 'Programming'."""
    m = re.match(r"\d{3}(?:\.\d+)?", number.strip())
    if not m:
        return ""
    # literature: the form is the digit after the language (823, 843, 869.3)
    if form := re.match(r"(?:8[1-8]|869\.)([1-3])", m.group()):
        return _FORMS[form.group(1)]
    return _longest(m.group(), _DEWEY)


# ------------------------------------------------------------------ UNIMARC


def _clean(text: str | None) -> str:
    # \x98 and \x9c surround an article that is skipped when sorting ("A cozinha...")
    text = re.sub(r"[\x80-\x9f\u200b]", "", text or "")
    text = re.sub(r"^\?(\w{1,3} ?['’]?)\?(?=\w)", r"\1", text)  # the same marks, lost in some records
    return " ".join(text.split()).strip(" /:;,")


class Record:
    def __init__(self, element: ET.Element):
        self.coded = next((s.text or "" for f in element.iter(f"{NS}datafield") if f.get("tag") == "105"
                           for s in f.iter(f"{NS}subfield")), "")
        self.fields = [(f.get("tag"), [(s.get("code"), _clean(s.text)) for s in f.iter(f"{NS}subfield")])
                       for f in element.iter(f"{NS}datafield")]

    def all(self, tag: str, code: str) -> list[str]:
        return [v for t, subs in self.fields if t == tag for c, v in subs if c == code and v]

    def first(self, tag: str, code: str) -> str | None:
        return next(iter(self.all(tag, code)), None)

    def people(self) -> list[str]:
        """Authors, without translators, editors... (those have another function code, or field 702)."""
        out = []
        for tag, subs in self.fields:
            if tag in ("700", "701"):
                d = dict(reversed(subs))  # the first of each code
                if d.get("a") and d.get("4", "070") == "070":
                    out.append(" ".join(x for x in (d.get("b"), d["a"]) if x))
        return out

    def titles(self) -> list[str]:
        """The title of this edition, and the original one of a translation."""
        own = self.first("200", "a")
        with_subtitle = [f"{own}: {e}" for e in self.all("200", "e")[:1]] if own else []
        return [t for t in [own, *with_subtitle, *self.all("454", "t"), *self.all("500", "a")] if t]

    def subjects(self) -> list[str]:
        words = [udc_words(n) for n in self.all("675", "a")] + [dewey_words(n) for n in self.all("676", "a")]
        topics = [" ".join(v for c, v in subs if c in "axyz") for t, subs in self.fields if t in ("606", "608", "610")]
        words += [english for t in topics for pattern, english in _FRENCH if pattern.search(t)]
        if not any(words):  # field 105 has one letter for the kind of literature
            words.append({"a": "Fiction", "f": "Fiction", "b": "Drama", "g": "Poetry"}.get(self.coded[11:12], ""))
        return list(dict.fromkeys(w for w in words + topics if w))

    def data(self) -> dict:
        pages = [int(n) for n in re.findall(r"(\d+)(?:, \[\d+\])? ?p\b", self.first("215", "a") or "")]
        own, subtitle = self.first("200", "a"), self.first("200", "e")
        # a subtitle that only says what kind of book it is ("romance") is not part of the title
        title = f"{own}: {subtitle}" if own and subtitle and " " in subtitle else own
        return {
            "title": title, "authors": self.people(), "subjects": self.subjects(),
            "publisher": self.first("210", "c") or self.first("214", "c"),
            "year": parse_year(self.first("210", "d") or self.first("214", "d")),
            "pages": pages[-1] if pages else None,
            "language": self.first("101", "a"),
        }


def records(answer: str | dict | None) -> list[Record]:
    """The books in an answer. Raises ValueError when it is not XML."""
    if not answer:
        return []
    if not isinstance(answer, str) or "<!DOCTYPE" in answer or "<!ENTITY" in answer:
        raise ValueError("unexpected answer")
    try:
        return [Record(r) for r in ET.fromstring(answer).iter(f"{NS}record")]
    except ET.ParseError as exc:
        raise ValueError(f"unexpected answer ({exc})") from exc


# ------------------------------------------------------------------ requests


def porbase_isbn(isbn: str, fetch) -> dict | None:
    found = records(fetch(f"https://{PORBASE}/isbn/unimarc/marcxchange?" + urllib.parse.urlencode({"id": isbn})))
    return found[0].data() if found else None


def _bnf(query: str, limit: int, fetch) -> list[Record]:
    return records(fetch(f"https://{BNF}/api/SRU?" + urllib.parse.urlencode({
        "version": "1.2", "operation": "searchRetrieve", "maximumRecords": limit, "query": query})))


def bnf_isbn(isbn: str, fetch) -> dict | None:
    found = _bnf(f'bib.fuzzyIsbn any "{isbn}"', 1, fetch)
    return found[0].data() if found else None


def bnf_search(title: str, author: str | None, fetch) -> list[dict]:
    """Books with this title or original title: one entry for each title a record has.

    Only the topic and the authors are given: the publisher, year, pages and language
    are those of a French edition, not of the user's book.
    """
    words = " ".join(re.findall(r"\w+", title))
    if not words:
        return []
    query = f'bib.title all "{words}"' + (f' and bib.author all "{author}"' if author else "")
    out = []
    for r in _bnf(query, 10, fetch):
        d = {"authors": r.people(), "subjects": r.subjects(), "publisher": None, "year": None, "pages": None, "language": None}
        out += [{"title": t, **d} for t in r.titles()]
    return out
