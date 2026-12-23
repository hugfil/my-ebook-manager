"""Take back the last change made to the titles, authors or categories of some books.

Before a change, ``snapshot`` copies what the catalog says about those books;
``restore`` puts it back. Files on disk are not involved.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

# everything an edit can change, by content
TABLES = ("book_edits", "book_categories", "category_rejections")
_CHUNK = 500


def _chunks(shas: list[str]):
    for i in range(0, len(shas), _CHUNK):
        part = shas[i:i + _CHUNK]
        yield part, ",".join("?" * len(part))


def snapshot(conn: sqlite3.Connection, shas: Iterable[str]) -> dict:
    shas = sorted(set(shas))
    snap: dict = {"shas": shas, "files": [], **{t: [] for t in TABLES}}
    for part, marks in _chunks(shas):
        snap["files"] += [tuple(r) for r in conn.execute(
            f"SELECT title, authors, meta_source, meta_version, id, sha256 FROM files WHERE sha256 IN ({marks})", part)]
        for table in TABLES:
            snap[table] += [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE sha256 IN ({marks})", part)]
    return snap


def restore(conn: sqlite3.Connection, snap: dict) -> int:
    """Returns the number of contents put back."""
    with conn:
        for table in TABLES:
            for part, marks in _chunks(snap["shas"]):
                conn.execute(f"DELETE FROM {table} WHERE sha256 IN ({marks})", part)
            for row in snap[table]:
                conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             tuple(row.values()))
        conn.executemany("UPDATE files SET title = ?, authors = ?, meta_source = ?, meta_version = ? "
                         "WHERE id = ? AND sha256 = ?", snap["files"])
    return len(snap["shas"])
