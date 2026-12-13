"""Optional online lookup of book data, run only when the user asks for it.

Only the ISBN, or the title and first author when there is no ISBN, is sent to
Open Library (openlibrary.org) and, when that finds nothing, Google Books
(googleapis.com). File names, paths and file contents never leave the computer.
Answers are cached in the catalog, so a book is looked up once.

What comes back is used to suggest a category (subjects/genres) and to fill
metadata that is missing locally (publisher, year, pages, language). Data read
from the files themselves is never overwritten.
"""

from __future__ import annotations

import json
import os
import sqlite3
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
from .normalize import author_surname, normalize_title

USER_AGENT = f"ebook-manager/{__version__} (personal ebook catalog)"
TIMEOUT = 15

Fetch = Callable[[str], dict]


class LookupError_(Exception):
    pass


def http_get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise LookupError_(f"HTTP {exc.code} from {urllib.parse.urlparse(url).netloc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise LookupError_(f"{urllib.parse.urlparse(url).netloc}: {getattr(exc, 'reason', exc)}") from exc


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


def openlibrary_search(title: str, author: str | None, fetch: Fetch) -> dict | None:
    params = {"title": title, "limit": 5,
              "fields": "title,author_name,subject,first_publish_year,publisher,number_of_pages_median,language"}
    if author:
        params["author"] = author
    docs = fetch("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)).get("docs", [])
    doc = _best_title_match(title, docs, lambda d: d.get("title"))
    if not doc:
        return None
    return {
        "title": doc.get("title"),
        "authors": doc.get("author_name", [])[:5],
        "subjects": _clean_subjects(doc.get("subject", [])),
        "publisher": (doc.get("publisher") or [None])[0],
        "year": doc.get("first_publish_year"),
        "pages": doc.get("number_of_pages_median"),
        "language": (doc.get("language") or [None])[0],
    }


def google_books(query: str, title: str | None, fetch: Fetch) -> dict | None:
    params = {"q": query, "maxResults": 5, "printType": "books"}
    key = os.environ.get("EBOOKMGR_GOOGLE_API_KEY")
    if key:
        params["key"] = key
    items = fetch("https://www.googleapis.com/books/v1/volumes?" + urllib.parse.urlencode(params)).get("items", [])
    infos = [i.get("volumeInfo", {}) for i in items]
    info = _best_title_match(title, infos, lambda v: v.get("title")) if title else (infos[0] if infos else None)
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


def _best_title_match(title: str, items: list, get_title) -> dict | None:
    """The result whose title really is this book (avoids attaching a wrong book)."""
    want = normalize_title(title)
    best, best_score = None, 0.0
    for item in items:
        score = fuzz.token_set_ratio(want, normalize_title(get_title(item) or ""))
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= 85 else None


def look_up(isbn: str | None, title: str | None, authors: str | None, fetch: Fetch = http_get_json) -> tuple[str, str | None, dict | None]:
    """Return (query, provider, data). Raises LookupError_ on network problems."""
    if isbn:
        query = f"isbn:{isbn}"
        data = openlibrary_isbn(isbn, fetch)
        if data and data["subjects"]:
            return query, "openlibrary", data
        g = google_books(f"isbn:{isbn}", None, fetch)
        if g:
            return query, "googlebooks", _merge(data, g)
        if data:
            return query, "openlibrary", data
    if title:
        surname = author_surname(authors)
        query = f"title:{title}" + (f" author:{surname}" if surname else "")
        data = openlibrary_search(title, surname or None, fetch)
        if data and data["subjects"]:
            return query, "openlibrary", data
        q = f'intitle:"{title}"' + (f" inauthor:{surname}" if surname else "")
        g = google_books(q, title, fetch)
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


def candidates(conn: sqlite3.Connection, scope: str = "uncategorized", refresh: bool = False) -> list[sqlite3.Row]:
    """One row per content to look up.

    scope: 'uncategorized' (no category yet, or only a weak keyword/folder guess)
           or 'all' (every book not looked up yet).
    """
    sql = (
        "SELECT f.sha256, f.isbn, f.title, f.authors FROM files f "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "LEFT JOIN online_lookups ol ON ol.sha256 = f.sha256 "
        "WHERE f.missing = 0 AND (f.isbn IS NOT NULL OR f.title IS NOT NULL)"
    )
    if scope == "uncategorized":
        sql += " AND (bc.source IS NULL OR bc.source IN ('keyword', 'folder'))"
    if not refresh:
        sql += " AND (ol.status IS NULL OR ol.status = 'error')"
    sql += " ORDER BY f.isbn IS NULL, f.meta_source = 'embedded' DESC, f.id"
    seen: set[str] = set()
    out = []
    for r in conn.execute(sql):
        if r["sha256"] not in seen:
            seen.add(r["sha256"])
            out.append(r)
    return out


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
) -> dict:
    rows = candidates(conn, scope, refresh)
    if limit:
        rows = rows[:limit]
    counts = {"looked_up": 0, "found": 0, "not_found": 0, "errors": 0, "filled": 0, "total": len(rows)}
    errors_in_a_row = 0
    for i, r in enumerate(rows):
        label = r["title"] or r["isbn"] or r["sha256"][:12]
        try:
            query, provider, data = look_up(r["isbn"], r["title"], r["authors"], fetch)
            status = "found" if data else "not_found"
            errors_in_a_row = 0
        except LookupError_ as exc:
            query, provider, data, status = "", None, {"error": str(exc)}, "error"
            counts["errors"] += 1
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
            progress(status, label)
        if errors_in_a_row >= 5:
            counts["stopped"] = "5 errors in a row: is the internet connection working?"
            break
        if delay and i + 1 < len(rows):
            time.sleep(delay)  # be polite to the free APIs
    return counts
