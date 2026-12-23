"""Titles and authors set by hand.

They are stored per content (hash) in ``book_edits`` and copied onto every
file row with that content, so the Library, duplicates, categories, online
lookup and consolidation all use them. A rescan reads the file again and then
puts the manual values back, so they always win.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from . import db
from .metadata import clean, extract, guess_from_name, junk_author
from .normalize import AUTHOR_SEP, join_authors
from .volume import file_path, volume_mounts

UNSET = object()


def edits(conn: sqlite3.Connection, shas: Iterable[str] | None = None) -> dict[str, dict]:
    rows = conn.execute("SELECT sha256, title, authors FROM book_edits").fetchall()
    wanted = set(shas) if shas is not None else None
    return {r[0]: {"title": r[1], "authors": r[2]} for r in rows if wanted is None or r[0] in wanted}


def apply_edits(conn: sqlite3.Connection, shas: Iterable[str] | None = None) -> int:
    """Copy manual values onto the file rows (all contents when shas is None)."""
    n = 0
    for sha, e in edits(conn, shas).items():
        n += conn.execute(
            "UPDATE files SET title = COALESCE(?, title), authors = COALESCE(?, authors), "
            "meta_source = 'manual' WHERE sha256 = ?",
            (e["title"], e["authors"], sha),
        ).rowcount
    return n


def set_info(conn: sqlite3.Connection, shas: Iterable[str], title=UNSET, authors=UNSET) -> int:
    """Set the title and/or authors of these contents by hand.

    A field left out (UNSET) is not touched; an empty value forgets the manual
    value of that field, so the file's own metadata is used again.
    Returns the number of contents changed.
    """
    shas = sorted(set(shas))
    if title is UNSET and authors is UNSET:
        raise ValueError("give a title or an author")
    forget: dict[str, list[str]] = {}
    now = db.now_iso()
    for sha in shas:
        row = conn.execute("SELECT title, authors FROM book_edits WHERE sha256 = ?", (sha,)).fetchone()
        new_title = row["title"] if row else None
        new_authors = row["authors"] if row else None
        if title is not UNSET:
            if clean(title) is None and new_title is not None:
                forget.setdefault(sha, []).append("title")
            new_title = clean(title)
        if authors is not UNSET:
            if join_authors(clean(authors)) is None and new_authors is not None:
                forget.setdefault(sha, []).append("authors")
            new_authors = join_authors(clean(authors))
        if new_title is None and new_authors is None:
            conn.execute("DELETE FROM book_edits WHERE sha256 = ?", (sha,))
        else:
            conn.execute(
                "INSERT INTO book_edits (sha256, title, authors, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(sha256) DO UPDATE SET title = excluded.title, authors = excluded.authors, "
                "updated_at = excluded.updated_at",
                (sha, new_title, new_authors, now),
            )
    for sha in forget:
        _reread(conn, sha)
    apply_edits(conn, shas)
    _recategorize(conn, shas)
    conn.commit()
    return len(shas)


def set_many(conn: sqlite3.Connection, values: dict[str, dict]) -> int:
    """Set by hand a different title and/or authors for each content: {sha256: {"title", "authors"}}.

    A field that is not given, or is empty, is left as it is.
    """
    now = db.now_iso()
    for sha, v in values.items():
        conn.execute(
            "INSERT INTO book_edits (sha256, title, authors, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET title = COALESCE(excluded.title, title), "
            "authors = COALESCE(excluded.authors, authors), updated_at = excluded.updated_at",
            (sha, clean(v.get("title")), join_authors(clean(v.get("authors"))), now),
        )
    apply_edits(conn, values)
    _recategorize(conn, list(values))
    conn.commit()
    return len(values)


def reset(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """Forget manual title and author: back to what the file (or its name) says."""
    shas = sorted(set(shas))
    for sha in shas:
        if conn.execute("DELETE FROM book_edits WHERE sha256 = ?", (sha,)).rowcount:
            _reread(conn, sha)
    _recategorize(conn, shas)
    conn.commit()
    return len(shas)


def filename_guess(rel_path: str) -> dict:
    """Title and author as the file (or folder) name suggests them."""
    g = guess_from_name(Path(*rel_path.split("/")))
    return {"title": g.get("title"), "authors": g.get("authors")}


def use_filename(conn: sqlite3.Connection, shas: Iterable[str]) -> dict:
    """Take each book's title (and author, when the name has one) from its file name.

    Each book uses its own name. When the name gives no author, the current
    author is kept unless it is a placeholder such as "Unknown".
    Returns {"changed": n, "skipped": n} (skipped: no usable title in the name).
    """
    changed = skipped = 0
    for sha in sorted(set(shas)):
        row = conn.execute(
            "SELECT rel_path, authors FROM files WHERE sha256 = ? ORDER BY missing, id LIMIT 1", (sha,)
        ).fetchone()
        guess = filename_guess(row["rel_path"]) if row else {}
        if not guess.get("title"):
            skipped += 1
            continue
        if guess.get("authors"):
            set_info(conn, [sha], title=guess["title"], authors=guess["authors"])
        else:
            set_info(conn, [sha], title=guess["title"])
            current = join_authors(row["authors"]) or ""
            names = join_authors([a for a in current.split(AUTHOR_SEP) if not junk_author(a)])
            if names != (row["authors"] or None):
                conn.execute("UPDATE files SET authors = ? WHERE sha256 = ?", (names, sha))
                conn.commit()
        changed += 1
    return {"changed": changed, "skipped": skipped}


def _reread(conn: sqlite3.Connection, sha: str) -> None:
    """Read title/author from a copy that can be reached now; otherwise on the next scan."""
    rows = conn.execute(
        "SELECT id, volume_id, rel_path FROM files WHERE sha256 = ? AND missing = 0 ORDER BY id", (sha,)
    ).fetchall()
    mounts = volume_mounts(conn)
    for r in rows:
        path = file_path(mounts, r)
        if path is not None and path.is_file():
            meta = extract(path)
            conn.execute(
                "UPDATE files SET title = ?, authors = ?, meta_source = ? WHERE sha256 = ?",
                (meta.title, join_authors(meta.authors), meta.source, sha),
            )
            return
    # No copy reachable now: use the file name meanwhile, and read the file at the next scan.
    for r in conn.execute("SELECT id, rel_path FROM files WHERE sha256 = ?", (sha,)).fetchall():
        g = filename_guess(r["rel_path"])
        conn.execute(
            "UPDATE files SET title = ?, authors = ?, meta_source = ?, meta_version = 0 WHERE id = ?",
            (g["title"], join_authors(g["authors"]), "filename" if g["title"] else None, r["id"]),
        )


def _recategorize(conn: sqlite3.Connection, shas: list[str]) -> None:
    from .categories import categorize

    if shas:
        categorize(conn, shas=shas)
