"""Optional online lookup of book data, run only when the user asks for it.

Only the ISBN, or the title and first author, is sent. The services are asked one
after the other, until one knows the subject of the book: Open Library, the national
library catalogs of Portugal (PORBASE, by ISBN only) and France (BnF) and, only when
the user has set a Google API key, Google Books. Google gives anonymous requests no
quota, so without a key it is not asked at all. File names, paths and file contents
never leave the computer.
Answers are cached in the catalog, so a book is looked up once.

What comes back is used to suggest a category (subjects/genres) and to fill
metadata that is missing locally (publisher, year, pages, language). Data read
from the files themselves is never overwritten.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterable

from rapidfuzz import fuzz

from . import __version__
from . import library_catalogs as libs
from .categories import categorize
from .db import now_iso
from .metadata import parse_year
from .normalize import author_surname, find_isbns, looks_like_names, normalize_author, normalize_title

USER_AGENT = f"shelfwise/{__version__} (personal ebook catalog)"
TIMEOUT = 15
SLOW = {libs.PORBASE: 30}  # it often takes 5 to 10 seconds
REST = 180.0  # seconds without asking a service that failed 3 times in a row

Fetch = Callable[[str], dict | str]  # JSON, or the text of the library catalogs (XML)


class LookupError_(Exception):
    others_answered = False  # one service failed, but the connection works


class SourceUnavailable(LookupError_):
    """The service answered but refuses us (quota, rate limit, bad key): skip it for this run."""

    def __init__(self, host: str, code: int | None, message: str | None = None):
        super().__init__(message or f"{host} refused the request (HTTP {code})")
        self.host = host
        self.code = code


OPEN_LIBRARY = "openlibrary.org"
GOOGLE_BOOKS = "www.googleapis.com"
# asked in this order; the name is what the pages show
NAMES = {"openlibrary": "Open Library", "porbase": "PORBASE", "bnf": "BnF", "googlebooks": "Google Books"}
PORTUGUESE_ISBN = ("978972", "978989")  # asked to PORBASE first; other ISBNs, last
SOURCE_HOSTS = {"openlibrary": OPEN_LIBRARY, "porbase": libs.PORBASE, "bnf": libs.BNF, "googlebooks": GOOGLE_BOOKS}
GOOGLE_KEY_SETTING = "google_api_key"


def google_api_key(conn: sqlite3.Connection | None = None) -> str | None:
    """The user's Google API key: environment variable first, then the catalog setting."""
    key = os.environ.get("SHELFWISE_GOOGLE_API_KEY", "").strip()
    if not key and conn is not None:
        from .db import get_setting

        key = (get_setting(conn, GOOGLE_KEY_SETTING) or "").strip()
    return key or None


def google_key_source(conn: sqlite3.Connection) -> str | None:
    """'env', 'settings' or None: where the Google key comes from (the key itself is never shown)."""
    from .db import get_setting

    if os.environ.get("SHELFWISE_GOOGLE_API_KEY", "").strip():
        return "env"
    return "settings" if (get_setting(conn, GOOGLE_KEY_SETTING) or "").strip() else None


def set_google_api_key(conn: sqlite3.Connection, key: str | None) -> None:
    from .db import set_setting

    key = (key or "").strip()
    if any(c.isspace() for c in key) or len(key) > 200:
        raise ValueError("that does not look like an API key")
    set_setting(conn, GOOGLE_KEY_SETTING, key)


_SSL_CONTEXT: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    """Check HTTPS certificates with the operating system's own verifier.

    Python's default check only sees the root certificates already on disk. On
    Windows that list is often incomplete (Windows fetches missing roots only when
    its own verifier asks), so every request could fail in the installed app.
    truststore hands the check to Windows/macOS/Linux, like a browser.
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        try:
            import truststore

            _SSL_CONTEXT = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:  # not installed or not supported here: Python's own check
            _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def http_get(url: str) -> dict | str:
    xml = urllib.parse.urlparse(url).netloc in libs.HOSTS
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "application/xml" if xml else "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SLOW.get(req.host, TIMEOUT), context=ssl_context()) as resp:
            text = resp.read().decode("utf-8")
            return text if xml else json.loads(text)
    except urllib.error.HTTPError as exc:
        host = urllib.parse.urlparse(url).netloc
        if exc.code == 404:
            return {}
        # 429/403: rate limit or quota; 401, or 400 from Google: missing or invalid key
        if exc.code in (401, 403, 429) or (exc.code == 400 and host == GOOGLE_BOOKS):
            raise SourceUnavailable(host, exc.code) from exc
        raise LookupError_(f"HTTP {exc.code} from {urllib.parse.urlparse(url).netloc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        host = urllib.parse.urlparse(url).netloc
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLCertVerificationError):
            # the same will happen for every book: skip this service for the run
            raise SourceUnavailable(
                host, None,
                f"{host}: the certificate that answered is not the site's own, so the connection "
                "was refused. Something between this computer and the site is answering in its "
                "place: a block by the internet provider or router, or an antivirus or proxy "
                f"that inspects HTTPS. Try opening https://{host} in a browser. ({reason})"
            ) from exc
        raise LookupError_(f"{host}: {reason}") from exc


# ------------------------------------------------------------------ providers


def _clean_subjects(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    for v in values:
        v = " ".join(str(v).split())
        if v and v not in out and len(v) <= 150:
            out.append(v)
    return out[:40]


def openlibrary_isbn(isbn: str, fetch: Fetch) -> dict | None:
    url = "https://openlibrary.org/api/books?" + urllib.parse.urlencode(
        {"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"}
    )
    data = fetch(url).get(f"ISBN:{isbn}")
    if not data:
        return None
    return {
        "title": data.get("title"),
        "authors": [a.get("name") for a in data.get("authors", []) if a.get("name")],
        "subjects": _clean_subjects(s.get("name", "") for s in data.get("subjects", [])),
        "publisher": next((p.get("name") for p in data.get("publishers", []) if p.get("name")), None),
        "year": parse_year(data.get("publish_date")),
        "pages": data.get("number_of_pages"),
        "language": None,
    }


_EDITION_RE = re.compile(
    r"\b(\d+(st|nd|rd|th)|first|second|third|revised|updated|expanded|deluxe|illustrated|"
    r"anniversary|special|collector'?s|annotated|unabridged)\s+edition\b|\bedi[cç][aã]o\b.*$",
    re.I,
)


def title_variants(title: str) -> list[str]:
    """Ways to search for a title, best first: as it is, then without the extras that
    online catalogs rarely have ("(Book 1)", "[retail]", "Deluxe Edition"), then only
    the main title (before ':' or ' - ')."""
    out: list[str] = []

    def add(t: str) -> None:
        t = " ".join(t.split()).strip(" -:;,.")
        if t and t.lower() not in (o.lower() for o in out):
            out.append(t)

    add(title)
    clean = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]", " ", title)
    clean = _EDITION_RE.sub(" ", clean)
    add(clean)
    add(_main_title(clean))
    return out


def _openlibrary_language(doc: dict) -> str | None:
    # a work lists the languages of all its editions in no particular order: only
    # trust it when there is just one
    langs = doc.get("language") or []
    return langs[0] if len(langs) == 1 else None


def openlibrary_search(title: str, author: str | None, fetch: Fetch) -> dict | None:
    fields = "title,author_name,subject,first_publish_year,publisher,number_of_pages_median,language"
    doc = None
    for variant in title_variants(title):
        params = {"title": variant, "limit": 5, "fields": fields}
        if author:
            params["author"] = author
        docs = fetch("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", [])
        doc = _best_match(title, author, docs, lambda d: d.get("title"), lambda d: d.get("author_name"))
        if doc:
            break
    if not doc:
        return None
    return {
        "title": doc.get("title"),
        "authors": doc.get("author_name", [])[:5],
        "subjects": _clean_subjects(doc.get("subject", [])),
        "publisher": (doc.get("publisher") or [None])[0],
        "year": doc.get("first_publish_year"),
        "pages": doc.get("number_of_pages_median"),
        "language": _openlibrary_language(doc),
    }


def bnf_search(title: str, author: str | None, fetch: Fetch) -> dict | None:
    for variant in title_variants(title):
        books = libs.bnf_search(variant, author, fetch)
        # among several editions and adaptations: surely by this author, then with a subject
        books.sort(key=lambda b: (not authors_agree(author, b["authors"]), not b["subjects"]))
        if match := _best_match(title, author, books, lambda b: b["title"], lambda b: b["authors"]):
            return match
    return None


def google_books(query: str, title: str | None, fetch: Fetch, key: str, author: str | None = None) -> dict | None:
    params = {"q": query, "maxResults": 5, "printType": "books", "key": key}
    items = fetch("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params)).get("items", [])
    infos = [i.get("volumeInfo", {}) for i in items]
    info = (_best_match(title, author, infos, lambda v: v.get("title"), lambda v: v.get("authors"))
            if title else (infos[0] if infos else None))
    if not info:
        return None
    return {
        "title": info.get("title"),
        "authors": info.get("authors", []),
        "subjects": _clean_subjects(info.get("categories", [])),
        "publisher": info.get("publisher"),
        "year": parse_year(info.get("publishedDate")),
        "pages": info.get("pageCount"),
        "language": info.get("language"),
    }


TITLE_THRESHOLD = 90
AUTHOR_THRESHOLD = 85


def _main_title(title: str) -> str:
    return re.split(r"\s*[:\u2013\u2014]\s*|\s+-\s+", title, maxsplit=1)[0]


def title_score(a: str | None, b: str | None) -> float:
    """How alike two titles are, 0-100.

    Word order is ignored but every word counts, so "Claude Bible" is not "The
    Bible". A subtitle present on only one side is tolerated by also comparing
    the main titles (the part before ':' or ' - ').
    """
    if not a or not b:
        return 0.0
    full = fuzz.token_sort_ratio(normalize_title(a), normalize_title(b))
    main = fuzz.token_sort_ratio(normalize_title(_main_title(a)), normalize_title(_main_title(b)))
    return max(full, main)


def authors_agree(local: str | None, remote: Iterable[str] | None) -> bool | None:
    """True/False when both sides name authors, None when one side has none."""
    surname = author_surname(local)
    remote = [r for r in (remote or []) if r]
    if not surname or not remote:
        return None
    for name in remote:
        words = normalize_author(name).split()
        if words and (fuzz.ratio(surname, words[-1]) >= AUTHOR_THRESHOLD or surname in words):
            return True
    return False


def _best_match(title: str, author: str | None, items: list, get_title, get_authors) -> dict | None:
    """The result that really is this book: same title, and same author when both name one."""
    best, best_score = None, 0.0
    for item in items:
        if authors_agree(author, get_authors(item)) is False:
            continue
        score = title_score(title, get_title(item))
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= TITLE_THRESHOLD else None


# a site that put its name before the title ("site.st Title", "[site.st] Title",
# "www.site.com - Title") or, for those known to do it, after it
_KNOWN_SITE = r"www\.[\w-]+\.[a-z]{2,4}|sanet[ ._-]st|softarchive\.is"
_SITE_RE = re.compile(rf"^\W*(?:{_KNOWN_SITE}|[a-z0-9-]{{3,}}\.(?:st|info|ws|cc))(?![a-z0-9])[\])}}\s._-]*(?=[^\W_])", re.I)
_SITE_AFTER_RE = re.compile(rf"(?:[\s._-]+by)?[\[({{\s._-]+(?:{_KNOWN_SITE})\W*$", re.I)


def strip_site(text: str | None) -> str:
    """The text without the name of a site in front of it, or after it."""
    return _SITE_AFTER_RE.sub("", _SITE_RE.sub("", text or "")).strip()


def readings(title: str | None, authors: str | None) -> list[tuple[str, str | None]]:
    """What the title and author of a book may really be, best first.

    Titles that come from file names often carry the name of a site, or the author
    ("Title by Ann One"), and some files have the title and the author exchanged.
    """
    title, authors = strip_site(title), strip_site(authors) or None
    if not title:
        return []
    if not authors and (m := re.fullmatch(r"(.+\S)\s+by\s+(.+)", title, re.I)) and looks_like_names(m.group(2)):
        return [(m.group(1), m.group(2))]
    out = [(title, authors)]
    if authors and looks_like_names(title):
        out.append((authors, title))
    return out


def title_query(title: str, authors: str | None) -> str:
    """What is remembered as asked, for a book looked up by title."""
    surname = author_surname(authors)
    return f"title:{title}" + (f" author:{surname}" if surname else "")


def match_quality(title: str | None, authors: str | None, query: str | None, data: dict | None) -> str | None:
    """How sure we are that an online answer is this book.

    'isbn'          looked up by ISBN
    'title_author'  title and author both match
    'title'         title matches, but there is no author to compare
    None            not the same book (the answer is ignored)
    """
    if not data:
        return None
    if (query or "").startswith("isbn:"):
        return "isbn"
    if not data.get("title"):
        return "title"  # nothing to compare: keep it, but only as a suggestion to review
    best = None
    for i, (t, a) in enumerate(readings(title, authors)):
        if title_score(t, data.get("title")) < TITLE_THRESHOLD:
            continue
        agree = authors_agree(a, data.get("authors"))
        if agree:
            return "title_author"
        if agree is None and i == 0:  # another reading is a guess: it needs the author too
            best = "title"
    return best


class Sources:
    """Which services to ask during one run; a service that refuses us is dropped."""

    def __init__(self, google_key: str | None = None):
        self.google_key = google_key
        self.unavailable: dict[str, str] = {}  # host -> reason
        self.used_up: set[str] = set()  # hosts that answered 429: they may know a book another day
        self.failures: dict[str, int] = {}  # host -> errors in a row
        self.resting: dict[str, tuple[float, str]] = {}  # host -> (until when, reason)

    def names(self) -> list[str]:
        """The services of this run, in the order they are asked."""
        return [s for s in NAMES if s != "googlebooks" or self.google_key]

    def use(self, name: str) -> bool:
        return name in self.names() and SOURCE_HOSTS[name] not in self.unavailable and not self.rests(name)

    def rests(self, name: str) -> str | None:
        """The problem of a service that is left alone for some minutes, or that answers no more today."""
        if SOURCE_HOSTS[name] in self.used_up:
            return "no more requests allowed for now (HTTP 429)"
        until, reason = self.resting.get(SOURCE_HOSTS[name], (0.0, ""))
        return reason if time.monotonic() < until else None

    def failed(self, name: str, reason: str) -> None:
        """Leave a service that keeps failing alone for a while, when another one answers."""
        host = SOURCE_HOSTS[name]
        self.failures[host] = self.failures.get(host, 0) + 1
        others = any(self.use(s) and self.failures.get(SOURCE_HOSTS[s]) == 0 for s in self.names() if s != name)
        if self.failures[host] >= 3 and others:
            self.resting[host] = (time.monotonic() + REST, reason)


def look_up(
    isbn: str | None,
    title: str | None,
    authors: str | None,
    fetch: Fetch = http_get,
    sources: Sources | None = None,
) -> tuple[str, str | None, dict | None]:
    """Return (query, provider, data).

    Raises LookupError_ when the book was not found and a service had a network problem, and SourceUnavailable when every
    service that could find this book refused the request (it was not really looked up).
    """
    sources = sources or Sources()
    failed: LookupError_ | None = None
    answered = False

    def ask(name: str, call) -> dict | None:
        nonlocal failed, answered
        host = SOURCE_HOSTS[name]
        try:
            data = call()
        except SourceUnavailable as exc:
            sources.unavailable[host] = str(exc)
            if exc.code == 429:
                sources.used_up.add(host)
                failed = failed or exc
            if len(sources.unavailable) == len(sources.names()):
                raise
            return None
        except (LookupError_, ValueError) as exc:  # the others may still know the book
            failed = exc if isinstance(exc, LookupError_) else LookupError_(f"{host}: {exc}")
            sources.failed(name, str(failed))
            return None
        sources.failures[host] = 0
        answered = True
        return data

    def first_that_knows(calls: dict) -> tuple[str | None, dict | None]:
        """Ask one service after the other until the subject is known, joining what they say."""
        nonlocal failed
        provider, data = None, None
        for name, call in calls.items():
            if not sources.use(name):
                if name in sources.names() and (reason := sources.rests(name)):  # it may know the book
                    text = f"{NAMES[name]} was not asked about this book: {reason}"
                    failed = failed or (SourceUnavailable(SOURCE_HOSTS[name], 429, text) if SOURCE_HOSTS[name] in sources.used_up
                                        else LookupError_(text))
                continue
            answer = ask(name, call)
            if answer:
                if provider is None or answer["subjects"]:
                    provider = name
                data = _merge(data, answer)
                if data["subjects"]:
                    break
        return provider, data

    query = ""
    if not isbn:  # some files are named by it
        isbn = next(iter(find_isbns(title or "")), None)
    if isbn:
        query = f"isbn:{isbn}"
        calls = {
            "openlibrary": lambda: openlibrary_isbn(isbn, fetch),
            "porbase": lambda: libs.porbase_isbn(isbn, fetch),
            "bnf": lambda: libs.bnf_isbn(isbn, fetch),
            "googlebooks": lambda: google_books(query, None, fetch, sources.google_key),
        }
        if isbn.startswith(PORTUGUESE_ISBN):
            calls = {"porbase": calls.pop("porbase"), **calls}
        else:  # it has few foreign books, and is slow
            calls["porbase"] = calls.pop("porbase")
        provider, data = first_that_knows(calls)
        if data:
            return query, provider, data
    for i, (title, authors) in enumerate(readings(title, authors)):
        surname = author_surname(authors) or None
        query = title_query(title, authors)
        q = f'intitle:"{title_variants(title)[-1]}"' + (f" inauthor:{surname}" if surname else "")
        provider, data = first_that_knows({
            "openlibrary": lambda: openlibrary_search(title, surname, fetch),
            "bnf": lambda: bnf_search(title, surname, fetch),
            "googlebooks": lambda: google_books(q, title, fetch, sources.google_key, surname),
        })
        if data and (i == 0 or authors_agree(authors, data["authors"])):
            return query, provider, data
    if query and not answered and (failed is None or isinstance(failed, SourceUnavailable)):
        # nobody was asked, or all refused; those still in use do not find books this way (PORBASE has no titles)
        raise SourceUnavailable("; ".join(sources.unavailable), None, "; ".join(sources.unavailable.values()))
    if failed:  # not "not found": a service that did not answer might have known it
        problem = LookupError_(str(failed))
        problem.others_answered = answered
        raise problem
    return query, None, None


# matches good enough to fill in the empty fields of a book
SURE = ("isbn", "title_author")


def _merge(first: dict | None, second: dict) -> dict:
    if not first:
        return second
    out = dict(first)
    for k, v in second.items():
        if k == "subjects":
            out[k] = _clean_subjects(list(first.get(k, [])) + list(v))
        elif not out.get(k):
            out[k] = v
    return out


# ------------------------------------------------------------------ catalog


AGAIN = ("none", "not_found", "all")


def candidates(
    conn: sqlite3.Connection,
    scope: str = "uncategorized",
    refresh: bool = False,
    again: str = "none",
    shas: Iterable[str] | None = None,
) -> list[sqlite3.Row]:
    """One row per content to look up.

    scope: 'uncategorized' (no category yet, a weak keyword/folder guess, or one to review)
           or 'all' (every book).
    again: which books already looked up are asked again: 'none' (only books
           never looked up, or whose lookup failed), 'not_found' (also those
           not found) or 'all' (everything; `refresh=True` is the same).
    shas:  only these contents, always asked again (scope and again are ignored).
    """
    if refresh:
        again = "all"
    if again not in AGAIN:
        raise ValueError(f"again must be one of {', '.join(AGAIN)}")
    sql = (
        "SELECT f.sha256, f.isbn, f.title, f.authors FROM files f "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "LEFT JOIN online_lookups ol ON ol.sha256 = f.sha256 "
        "WHERE f.missing = 0 AND (f.isbn IS NOT NULL OR f.title IS NOT NULL)"
    )
    params: list = []
    if shas is not None:
        wanted = sorted(set(shas))
        if not wanted:
            return []
        sql += f" AND f.sha256 IN ({','.join('?' * len(wanted))})"
        params += wanted
    else:
        if scope == "uncategorized":
            sql += " AND (bc.source IS NULL OR bc.source IN ('keyword', 'folder') OR bc.review = 1)"
        if again == "none":
            sql += " AND (ol.status IS NULL OR ol.status = 'error')"
        elif again == "not_found":
            sql += " AND (ol.status IS NULL OR ol.status IN ('error', 'not_found'))"
    sql += " ORDER BY f.isbn IS NULL, f.meta_source = 'embedded' DESC, f.id"
    seen: set[str] = set()
    out = []
    for r in conn.execute(sql, params):
        if r["sha256"] not in seen:
            seen.add(r["sha256"])
            out.append(r)
    return out


def problems(conn: sqlite3.Connection) -> dict:
    """Books worth asking about again, with the reason: {"failed": [...], "changed": [...]}.

    failed:  the last lookup ended in an error, so it is not known whether they exist there
    changed: not found, but with another title or author than the book has now
    """
    out: dict[str, list] = {"failed": [], "changed": []}
    seen: set[str] = set()
    for r in conn.execute(
        "SELECT f.id, f.sha256, f.title, f.authors, f.filename, ol.status, ol.query, ol.data "
        "FROM online_lookups ol JOIN files f ON f.sha256 = ol.sha256 AND f.missing = 0 "
        "WHERE ol.status IN ('error', 'not_found') AND (f.isbn IS NOT NULL OR f.title IS NOT NULL) "
        "ORDER BY f.isbn IS NULL, f.meta_source = 'embedded' DESC, f.id"  # the same copy the lookup asks about
    ):
        if r["sha256"] in seen:
            continue
        seen.add(r["sha256"])
        item = {"id": r["id"], "title": r["title"] or r["filename"], "authors": r["authors"]}
        if r["status"] == "error":
            reason = json.loads(r["data"] or "{}").get("error") or "no reason was given"
            out["failed"].append({**item, "reason": reason[:300]})
            continue
        asked = [title_query(t, a) for t, a in readings(r["title"], r["authors"])]
        if asked and (r["query"] or "").startswith("title:") and r["query"] != asked[-1]:  # the last one asked is kept
            what = r["query"].removeprefix("title:").replace(" author:", ", by ")
            out["changed"].append({**item, "reason": f"Asked about: {what}"})
    for items in out.values():
        items.sort(key=lambda i: i["title"].casefold())
    return out


def pending_counts(conn: sqlite3.Connection) -> dict:
    """How many books each choice of the UI would look up: {scope: {again: n}}."""
    return {scope: {again: len(candidates(conn, scope, again=again)) for again in AGAIN}
            for scope in ("uncategorized", "all")}


def apply_metadata(conn: sqlite3.Connection, sha: str, data: dict) -> int:
    """Fill fields that are empty locally. Returns the number of files changed."""
    n = 0
    for field in ("publisher", "year", "pages", "language"):
        value = data.get(field)
        if value:
            n += conn.execute(
                f"UPDATE files SET {field} = ? WHERE sha256 = ? AND {field} IS NULL", (value, sha)
            ).rowcount
    return n


def run_lookup(
    conn: sqlite3.Connection,
    scope: str = "uncategorized",
    refresh: bool = False,
    limit: int | None = None,
    fetch: Fetch = http_get,
    delay: float = 0.4,
    progress: Callable[[str, str], None] | None = None,
    google_key: str | None = None,
    again: str = "none",
    shas: Iterable[str] | None = None,
) -> dict:
    sources = Sources(google_key if google_key is not None else google_api_key(conn))
    rows = candidates(conn, scope, refresh, again, shas)
    if limit:
        rows = rows[:limit]
    counts = {"looked_up": 0, "found": 0, "not_found": 0, "errors": 0, "filled": 0, "total": len(rows)}
    errors_in_a_row = 0
    for i, r in enumerate(rows):
        label = r["title"] or r["isbn"] or r["sha256"][:12]
        try:
            query, provider, data = look_up(r["isbn"], r["title"], r["authors"], fetch, sources)
            status = "found" if data else "not_found"
            errors_in_a_row = 0
        except SourceUnavailable:
            # nothing left to ask: leave this book (and the rest) for a later run
            counts["stopped"] = "; ".join(sources.unavailable.values()).rstrip(".") + ". " + (
                "Try again later." if sources.google_key else
                "Google Books can be used instead: add a Google API key (Settings, Online lookup; or `shelfwise google-key`).")
            break
        except LookupError_ as exc:
            query, provider, data, status = "", None, {"error": str(exc)}, "error"
            counts["errors"] += 1
            counts["last_error"] = str(exc)
            errors_in_a_row = 0 if exc.others_answered else errors_in_a_row + 1
        conn.execute(
            "INSERT INTO online_lookups (sha256, query, provider, status, data, fetched_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET query = excluded.query, provider = excluded.provider, "
            "status = excluded.status, data = excluded.data, fetched_at = excluded.fetched_at",
            (r["sha256"], query, provider, status, json.dumps(data, ensure_ascii=False) if data else None, now_iso()),
        )
        counts["looked_up"] += 1
        if status == "found":
            counts["found"] += 1
            if match_quality(r["title"], r["authors"], query, data) in SURE:  # "title": it may be another book
                counts["filled"] += apply_metadata(conn, r["sha256"], data)
            categorize(conn, shas=[r["sha256"]])
        elif status == "not_found":
            counts["not_found"] += 1
        conn.commit()
        if progress:
            progress(status, label + (f" ({data['error']})" if status == "error" else ""))
        if errors_in_a_row >= 5:
            counts["stopped"] = f"5 errors in a row ({counts['last_error']}): is the internet connection working?"
            break
        if delay and i + 1 < len(rows):
            time.sleep(delay)  # be polite to the free APIs
    if GOOGLE_BOOKS in sources.used_up:
        counts["later"] = ("Google Books allows no more requests today. The books it might know were not marked "
                           "as not found: look up again tomorrow to ask about them.")
    counts["sources"] = [NAMES[n] for n in sources.names()]
    if sources.unavailable:
        counts["skipped"] = list(sources.unavailable.values())
    return counts
