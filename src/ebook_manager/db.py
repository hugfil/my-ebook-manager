"""SQLite catalog: one portable file that accumulates every scan."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS volumes (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,      -- user-chosen label, e.g. "WD Passport 2TB"
    volume_uuid   TEXT,                      -- filesystem id/serial when it can be read
    last_mount    TEXT,                      -- where the volume was mounted at the last scan
    created_at    TEXT NOT NULL,
    last_scan_at  TEXT
);

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY,
    volume_id     INTEGER NOT NULL REFERENCES volumes(id) ON DELETE CASCADE,
    rel_path      TEXT NOT NULL,             -- path relative to the volume root, '/' separated
    filename      TEXT NOT NULL,
    ext           TEXT NOT NULL,
    format        TEXT NOT NULL,
    size          INTEGER NOT NULL,
    mtime         REAL NOT NULL,
    ctime         REAL,
    sha256        TEXT NOT NULL,
    title         TEXT,
    authors       TEXT,                      -- '; ' separated
    isbn          TEXT,                      -- normalised ISBN-13 when one was found
    publisher     TEXT,
    year          INTEGER,
    language      TEXT,
    pages         INTEGER,
    meta_source   TEXT,                      -- 'embedded', 'filename' or NULL
    meta_error    TEXT,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    missing       INTEGER NOT NULL DEFAULT 0, -- 1 when a later scan no longer found it
    UNIQUE (volume_id, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
CREATE INDEX IF NOT EXISTS idx_files_isbn ON files(isbn);

CREATE TABLE IF NOT EXISTS scans (
    id            INTEGER PRIMARY KEY,
    volume_id     INTEGER NOT NULL REFERENCES volumes(id) ON DELETE CASCADE,
    root          TEXT NOT NULL,             -- scanned folder, relative to the volume root
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    added         INTEGER DEFAULT 0,
    updated       INTEGER DEFAULT 0,
    moved         INTEGER DEFAULT 0,
    missing       INTEGER DEFAULT 0,
    unchanged     INTEGER DEFAULT 0,
    errors        INTEGER DEFAULT 0
);

-- Pairs of contents (by hash) the user said are NOT the same book.
CREATE TABLE IF NOT EXISTS not_duplicates (
    sha_a         TEXT NOT NULL,
    sha_b         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (sha_a, sha_b),
    CHECK (sha_a < sha_b)
);

-- The user's choice for each version (content) inside a duplicate group.
CREATE TABLE IF NOT EXISTS decisions (
    sha256        TEXT PRIMARY KEY,
    decision      TEXT NOT NULL CHECK (decision IN ('keep', 'discard')),
    decided_at    TEXT NOT NULL
);
"""


def default_db_path() -> Path:
    env = os.environ.get("EBOOKMGR_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".ebook-manager" / "catalog.sqlite"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    db_path = Path(path) if path else default_db_path()
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Catalog {db_path} was created by a newer version (schema {version})."
        )
    if version < SCHEMA_VERSION:  # new tables are created above; nothing to migrate yet
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return conn


def get_volume(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM volumes WHERE name = ?", (name,)).fetchone()


def get_volume_by_uuid(conn: sqlite3.Connection, volume_uuid: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM volumes WHERE volume_uuid = ?", (volume_uuid,)
    ).fetchall()


def create_volume(
    conn: sqlite3.Connection, name: str, volume_uuid: str | None, mount: str | None
) -> sqlite3.Row:
    conn.execute(
        "INSERT INTO volumes (name, volume_uuid, last_mount, created_at) VALUES (?, ?, ?, ?)",
        (name, volume_uuid, mount, now_iso()),
    )
    conn.commit()
    return get_volume(conn, name)


def add_not_duplicates(conn: sqlite3.Connection, shas: list[str]) -> int:
    """Record that every pair among these contents is distinct. Returns pairs added."""
    shas = sorted(set(shas))
    added = 0
    for i, a in enumerate(shas):
        for b in shas[i + 1 :]:
            cur = conn.execute(
                "INSERT OR IGNORE INTO not_duplicates (sha_a, sha_b, created_at) VALUES (?, ?, ?)",
                (a, b, now_iso()),
            )
            added += cur.rowcount
    conn.commit()
    return added


def not_duplicate_pairs(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return {(r[0], r[1]) for r in conn.execute("SELECT sha_a, sha_b FROM not_duplicates")}


def set_decisions(conn: sqlite3.Connection, keep: list[str], discard: list[str]) -> None:
    now = now_iso()
    for sha, decision in [(s, "keep") for s in keep] + [(s, "discard") for s in discard]:
        conn.execute(
            "INSERT INTO decisions (sha256, decision, decided_at) VALUES (?, ?, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET decision = excluded.decision, decided_at = excluded.decided_at",
            (sha, decision, now),
        )
    conn.commit()


def clear_decisions(conn: sqlite3.Connection, shas: list[str]) -> int:
    n = 0
    for sha in shas:
        n += conn.execute("DELETE FROM decisions WHERE sha256 = ?", (sha,)).rowcount
    conn.commit()
    return n


def remove_not_duplicates(conn: sqlite3.Connection, shas: list[str]) -> int:
    shas = sorted(set(shas))
    n = 0
    for i, a in enumerate(shas):
        for b in shas[i + 1 :]:
            n += conn.execute(
                "DELETE FROM not_duplicates WHERE sha_a = ? AND sha_b = ?", (a, b)
            ).rowcount
    conn.commit()
    return n


def decisions(conn: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT sha256, decision FROM decisions")}
