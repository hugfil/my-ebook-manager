"""Take back the last change made to the titles, authors or categories of some books, or to
which files count as one book.

Before a change, ``snapshot`` copies what the catalog says about those books;
``restore`` puts it back. Files on disk are not involved.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

# everything an edit can change, by content
TABLES = ("book_edits", "book_categories", "category_rejections")
# what joining and separating books can change; the last two hold pairs of contents
MATCHES = ("decisions", "not_duplicates", "same_books")
_PAIRS = ("not_duplicates", "same_books")
_CHUNK = 500


def _chunks(shas: list[str]):
    for i in range(0, len(shas), _CHUNK):
        part = shas[i:i + _CHUNK]
        yield part, ",".join("?" * len(part))


def _where(table: str, marks: str) -> str:
    return f"sha_a IN ({marks}) OR sha_b IN ({marks})" if table in _PAIRS else f"sha256 IN ({marks})"


def snapshot(conn: sqlite3.Connection, shas: Iterable[str], tables: tuple[str, ...] = TABLES) -> dict:
    shas = sorted(set(shas))
    snap: dict = {"shas": shas, "files": [], "tables": {t: [] for t in tables}}
    for part, marks in _chunks(shas):
        snap["files"] += [tuple(r) for r in conn.execute(
            f"SELECT title, authors, meta_source, meta_version, id, sha256 FROM files WHERE sha256 IN ({marks})", part)]
        for table, rows in snap["tables"].items():
            values = part * 2 if table in _PAIRS else part
            rows += [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE {_where(table, marks)}", values)]
    return snap


def restore(conn: sqlite3.Connection, snap: dict) -> int:
    """Returns the number of contents put back."""
    with conn:
        for table, rows in snap["tables"].items():
            for part, marks in _chunks(snap["shas"]):
                conn.execute(f"DELETE FROM {table} WHERE {_where(table, marks)}", part * 2 if table in _PAIRS else part)
            for row in rows:  # a pair whose two sides were read in different chunks is there twice
                conn.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             tuple(row.values()))
        conn.executemany("UPDATE files SET title = ?, authors = ?, meta_source = ?, meta_version = ? "
                         "WHERE id = ? AND sha256 = ?", snap["files"])
    return len(snap["shas"])
