"""Titles worth correcting: a number (ISBN) instead of a title, a site's name in front, the author inside the title,
title and author exchanged, or a name written with dashes.

Nothing changes by itself. ``find_fixes`` proposes, the user chooses, and
``apply_fixes`` keeps the choice as a title set by hand (``book_edits``), so it
stays after rescans and can be taken back in the book's details. Books whose
title the user already set are never proposed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import PurePath
from typing import Iterable

from . import bookinfo
from .metadata import junk_author
from .normalize import find_isbns, join_authors, looks_like_names, normalize_title
from .online import TITLE_THRESHOLD, authors_agree, readings, strip_site, title_score

# in the order they are shown
KINDS = ("number", "site", "author", "swapped", "dashes")

_DASHED_RE = re.compile(r"[^\W_]+(?:[-_]+[^\W_]+){2,}")  # one "word" with two or more dashes

# an ISBN, an Amazon code ("B0BVKNFFC6") or any long number
_NUMBER_RE = re.compile(r"B0[A-Z0-9]{8}|[\dX](?:[\s-]?[\dX]){7,}", re.I)
_BESIDE_NUMBER = {"isbn", "vol", "volume", "ed", "edition", "pdf", "epub", "ebook", "st", "nd", "rd", "th"}


def is_number(title: str | None) -> bool:
    """The title says nothing but a number or a code (years and names such as "1984" are titles)."""
    rest, found = _NUMBER_RE.subn(" ", title or "")
    return found > 0 and not set(re.findall(r"[^\W\d_]{2,}", rest.casefold())) - _BESIDE_NUMBER


def fix(title: str | None, authors: str | None, online: dict | None = None, asked: str | None = None) -> dict | None:
    """The corrected title and authors of one book, or None when there is nothing to correct.

    ``online`` is the stored answer of the online lookup, if any: when its title and
    author match the corrected reading, it confirms it. ``asked`` is what that lookup
    asked about. ``sure`` is False for a guess that nothing confirms.
    """
    authors = None if junk_author(authors) else authors
    new_title, new_authors = strip_site(title), strip_site(authors) or None
    kind, sure = ("site", True) if (new_title, new_authors) != ((title or "").strip(), authors) else (None, True)

    if is_number(new_title):
        return _named_online(new_title, new_authors, online, asked)

    options = readings(new_title, new_authors)
    if not options:
        return None
    if not new_authors and options[0] != (new_title, new_authors):  # "Title by Ann One"
        new_title, new_authors = options[0]
        kind, sure = "author", _same_book(options[0], online)
    elif len(options) > 1:
        # Two capitalised words can be a title as well as a name ("Effective Java").
        exchanged = _same_book(options[1], online) and not _same_book(options[0], online)
        # A single word there is more likely a surname than a title.
        if exchanged or (not online and " " in new_authors and not looks_like_names(new_authors)):
            new_title, new_authors = options[1]
            kind, sure = "swapped", exchanged
    if _DASHED_RE.fullmatch(new_title) and len(re.findall(r"[^\W\d_]{2,}", new_title)) > 1:  # not a date or an ISBN
        words = re.sub(r"[-_]+", " ", new_title)
        words = words[0].upper() + words[1:]
        found = (online or {}).get("title")
        if found and normalize_title(found) == normalize_title(words):
            words = found  # the same words, with their capitals
        new_title, kind = words, kind or "dashes"
    if not kind or not new_title:
        return None
    return {"kind": kind, "sure": sure, "new_title": new_title, "new_authors": join_authors(new_authors)}


def _named_online(name: str, authors: str | None, online: dict | None, asked: str | None) -> dict | None:
    """The title found by ISBN, for a book that only has a number as title, or no title.

    Without one there is nothing to propose: a number kept as the corrected title
    would count as set by hand, and a title found later would not be proposed.
    """
    found = ((online or {}).get("title") or "").strip()
    if not found or is_number(found) or not (asked or "").startswith("isbn:"):
        return None
    isbns = find_isbns(name)
    names = online.get("authors") or []
    sure = ((not isbns or asked.removeprefix("isbn:") in isbns)  # the file may hold the ISBN of another book
            and authors_agree(authors, names) is not False)
    return {"kind": "number", "sure": sure, "new_title": found, "new_authors": join_authors(authors or names)}


def _same_book(reading: tuple[str, str | None], online: dict | None) -> bool:
    """The online answer has this title and this author, read exactly this way round."""
    if not online or not online.get("title"):
        return False
    title, authors = reading
    return (title_score(title, online["title"]) >= TITLE_THRESHOLD
            and authors_agree(authors, online.get("authors")) is True)


def _proposals(conn: sqlite3.Connection) -> dict[str, dict]:
    """sha256 -> proposal, for every content that can be corrected."""
    edits = bookinfo.edits(conn)
    online = {r[0]: (json.loads(r[1] or "{}"), r[2]) for r in conn.execute(
        "SELECT sha256, data, query FROM online_lookups WHERE status = 'found'")}
    out: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT sha256, title, authors, filename FROM files WHERE missing = 0 "
        "ORDER BY meta_source = 'embedded' DESC, id"
    ):
        sha, edit = r["sha256"], edits.get(r["sha256"])
        if sha in out or (edit and edit["title"]):
            continue
        title, answer = r["title"], online.get(sha, (None, None))
        if title:
            p = fix(title, r["authors"], *answer)
        else:  # a number inside the file is not taken as its title: the pages show the file name
            title = PurePath(r["filename"]).stem
            p = _named_online(title, None if junk_author(r["authors"]) else r["authors"], *answer)
        if p and edit and p["kind"] == "number":  # an author set by hand stays
            p["new_authors"] = r["authors"]
        if p is None or (edit and p["new_authors"] != r["authors"]):
            continue
        out[sha] = {"title": title, "authors": r["authors"], "filename": r["filename"], **p}
    return out


def find_fixes(conn: sqlite3.Connection) -> list[dict]:
    """What could be corrected, one entry per title (its files together), by kind and title."""
    rows: dict[tuple, dict] = {}
    for sha, p in _proposals(conn).items():
        key = (p["kind"], p["title"], p["authors"], p["new_title"], p["new_authors"], p["sure"])
        rows.setdefault(key, {**p, "shas": []})["shas"].append(sha)
    return sorted(rows.values(), key=lambda p: (KINDS.index(p["kind"]), not p["sure"], p["new_title"].casefold()))


def apply_fixes(conn: sqlite3.Connection, shas: Iterable[str], typed: dict[str, dict] | None = None) -> int:
    """Correct these contents as proposed; one that has no proposal any more is left alone.

    ``typed`` has the title and authors the user wrote instead of those proposed:
    {sha256: {"title", "authors"}}. An empty author leaves the present one.
    """
    found = _proposals(conn)
    values = {}
    for sha in set(shas) & found.keys():
        p = found[sha]
        if typed and sha in typed:
            values[sha] = typed[sha]
            continue
        values[sha] = {"title": p["new_title"]}
        if p["new_authors"] and p["new_authors"] != p["authors"]:
            values[sha]["authors"] = p["new_authors"]
    return bookinfo.set_many(conn, values)


def keep_titles(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """The title is right as it is: keep it as if set by hand, so it is not proposed again."""
    found = _proposals(conn)
    return bookinfo.set_many(conn, {sha: {"title": found[sha]["title"]} for sha in set(shas) & found.keys()})
