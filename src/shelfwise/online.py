"""Optional online lookup of book data, run only when the user asks for it.

Only the ISBN, or the title and first author when there is no ISBN, is sent to
Open Library (openlibrary.org) and, only when the user has set a Google API key
and Open Library finds nothing, Google Books (googleapis.com). Google gives
anonymous requests no quota, so without a key it is not asked at all. File names, paths and file contents never leave the computer.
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
from .categories import categorize
from .db import now_iso
from .metadata import parse_year
from .normalize import author_surname, normalize_author, normalize_title, split_authors

USER_AGENT = f"shelfwise/{__version__} (personal ebook catalog)"
TIMEOUT = 15

Fetch = Callable[[str], dict]


class LookupError_(Exception):
    pass


class SourceUnavailable(LookupError_):
    """The service answered but refuses us (quota, rate limit, bad key): skip it for this run."""

    def __init__(self, host: str, code: int | None, message: str | None = None):
        super().__init__(message or f"{host} refused the request (HTTP {code})")
        self.host = host
        self.code = code


OPEN_LIBRARY = "openlibrary.org"
GOOGLE_BOOKS = "www.googleapis.com"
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


def http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl_context()) as resp:
            return json.loads(resp.read().decode("utf-8"))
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
    if title_score(title, data.get("title")) < TITLE_THRESHOLD:
        return None
    agree = authors_agree(authors, data.get("authors"))
    if agree is False:
        return None
    return "title_author" if agree else "title"


class Sources:
    """Which services to ask during one run; a service that refuses us is dropped."""

    def __init__(self, google_key: str | None = None):
        self.google_key = google_key
        self.unavailable: dict[str, str] = {}  # host -> reason

    def use_google(self) -> bool:
        return bool(self.google_key) and GOOGLE_BOOKS not in self.unavailable

    def use_openlibrary(self) -> bool:
        return OPEN_LIBRARY not in self.unavailable

    def any_left(self) -> bool:
        return self.use_openlibrary() or self.use_google()


def look_up(
    isbn: str | None,
    title: str | None,
    authors: str | None,
    fetch: Fetch = http_get_json,
    sources: Sources | None = None,
) -> tuple[str, str | None, dict | None]:
    """Return (query, provider, data).

    Raises LookupError_ on network problems, and SourceUnavailable when every
    service still in use refused the request (the book was not really looked up).
    """
    sources = sources or Sources()

    def ask(host: str, call):
        try:
            return call()
        except SourceUnavailable as exc:
            sources.unavailable[host] = str(exc)
            if not sources.any_left():
                raise
            return None

    def ol(call):
        return ask(OPEN_LIBRARY, call) if sources.use_openlibrary() else None

    def google(query: str, want_title: str | None, author: str | None = None):
        if not sources.use_google():
            return None
        return ask(GOOGLE_BOOKS, lambda: google_books(query, want_title, fetch, sources.google_key, author))

    if isbn:
        query = f"isbn:{isbn}"
        data = ol(lambda: openlibrary_isbn(isbn, fetch))
        if data and data["subjects"]:
            return query, "openlibrary", data
        g = google(f"isbn:{isbn}", None)
        if g:
            return query, "googlebooks", _merge(data, g)
        if data:
            return query, "openlibrary", data
    if title:
        surname = author_surname(authors)
        query = f"title:{title}" + (f" author:{surname}" if surname else "")
        data = ol(lambda: openlibrary_search(title, surname or None, fetch))
        if data and data["subjects"]:
            return query, "openlibrary", data
        q = f'intitle:"{title_variants(title)[-1]}"' + (f" inauthor:{surname}" if surname else "")
        g = google(q, title, surname or None)
        if g:
            return query, "googlebooks", _merge(data, g)
        return query, ("openlibrary" if data else None), data
    return "", None, None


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
    fetch: Fetch = http_get_json,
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
                "Google Books can be used instead: add a Google API key (Categories tab, Look up online, Google Books; or `shelfwise google-key`).")
            break
        except LookupError_ as exc:
            query, provider, data, status = "", None, {"error": str(exc)}, "error"
            counts["errors"] += 1
            counts["last_error"] = str(exc)
            errors_in_a_row += 1
        conn.execute(
            "INSERT INTO online_lookups (sha256, query, provider, status, data, fetched_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET query = excluded.query, provider = excluded.provider, "
            "status = excluded.status, data = excluded.data, fetched_at = excluded.fetched_at",
            (r["sha256"], query, provider, status, json.dumps(data, ensure_ascii=False) if data else None, now_iso()),
        )
        counts["looked_up"] += 1
        if status == "found":
            counts["found"] += 1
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
    counts["sources"] = ["Open Library"] + (["Google Books"] if sources.google_key else [])
    if sources.unavailable:
        counts["skipped"] = list(sources.unavailable.values())
    return counts
