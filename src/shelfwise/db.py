"""SQLite catalog: one portable file that accumulates every scan."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Iterable

SCHEMA_VERSION = 8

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
    authors       TEXT,                      -- ' & ' separated (normalize.join_authors)
    isbn          TEXT,                      -- normalised ISBN-13 when one was found
    publisher     TEXT,
    year          INTEGER,
    language      TEXT,
    pages         INTEGER,
    subjects      TEXT,                      -- '; ' separated genres/keywords from the file
    meta_version  INTEGER NOT NULL DEFAULT 0, -- metadata.META_VERSION used to extract
    meta_source   TEXT,                      -- 'embedded', 'filename', 'mixed', 'manual' or NULL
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

-- Pairs of contents (by hash) the user said ARE the same book. A pair is never here
-- and in not_duplicates: the last choice wins.
CREATE TABLE IF NOT EXISTS same_books (
    sha_a         TEXT NOT NULL,
    sha_b         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (sha_a, sha_b),
    CHECK (sha_a < sha_b)
);

-- Category tree, e.g. "Development/Java". Editable; seeded with defaults once.
CREATE TABLE IF NOT EXISTS categories (
    path          TEXT PRIMARY KEY
);

-- Keyword rules: a keyword found in subjects, folders, title or publisher
-- suggests a category. Editable; seeded with defaults once.
CREATE TABLE IF NOT EXISTS category_rules (
    id            INTEGER PRIMARY KEY,
    keyword       TEXT NOT NULL,
    category      TEXT NOT NULL,
    priority      INTEGER NOT NULL DEFAULT 0, -- weight: -1 generic, 0 normal, 1 specific
    unless        TEXT,                      -- '; ' separated words that cancel the rule
    UNIQUE (keyword, category)
);

-- Category of each content (by hash, so identical copies share it).
CREATE TABLE IF NOT EXISTS book_categories (
    sha256        TEXT PRIMARY KEY,
    category      TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('manual', 'embedded', 'online', 'folder', 'keyword')),
    detail        TEXT,
    review        INTEGER NOT NULL DEFAULT 0, -- 1: automatic guess waiting for the user to confirm
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_book_categories_category ON book_categories(category);

-- Suggestions the user rejected for a content; never suggested again.
CREATE TABLE IF NOT EXISTS category_rejections (
    sha256        TEXT NOT NULL,
    category      TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (sha256, category)
);

-- Cached answers of online lookups (only ISBN or title+author is sent).
CREATE TABLE IF NOT EXISTS online_lookups (
    sha256        TEXT PRIMARY KEY,
    query         TEXT NOT NULL,
    provider      TEXT,
    status        TEXT NOT NULL,             -- 'found' | 'not_found' | 'error'
    data          TEXT,                      -- JSON: subjects, publisher, year, pages, language
    fetched_at    TEXT NOT NULL
);

-- Title/author typed by the user for a content (by hash). They win over what
-- the file says and are applied again after every rescan. NULL = not edited.
CREATE TABLE IF NOT EXISTS book_edits (
    sha256        TEXT PRIMARY KEY,
    title         TEXT,
    authors       TEXT,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key           TEXT PRIMARY KEY,
    value         TEXT
);

-- The user's choice for each version (content) inside a duplicate group.
CREATE TABLE IF NOT EXISTS decisions (
    sha256        TEXT PRIMARY KEY,
    decision      TEXT NOT NULL CHECK (decision IN ('keep', 'discard')),
    decided_at    TEXT NOT NULL
);

-- Consolidated library folders (identified by the id in their .shelfwise/library.json):
-- which content was copied where, and a log of every run so it can be undone.
CREATE TABLE IF NOT EXISTS library_copies (
    library       TEXT NOT NULL,             -- id from the library's marker file
    sha256        TEXT NOT NULL,
    rel_path      TEXT NOT NULL,             -- inside the library, '/' separated
    size          INTEGER NOT NULL,
    copied_at     TEXT NOT NULL,
    PRIMARY KEY (library, sha256)
);
CREATE TABLE IF NOT EXISTS organize_runs (
    id            INTEGER PRIMARY KEY,
    library       TEXT NOT NULL,
    dest          TEXT NOT NULL,
    folder_template TEXT NOT NULL,
    name_template TEXT NOT NULL,
    name_style    TEXT,                      -- JSON of the naming style; NULL = as written
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    copied        INTEGER DEFAULT 0,
    renamed       INTEGER DEFAULT 0,
    failed        INTEGER DEFAULT 0,
    undone_at     TEXT
);
CREATE TABLE IF NOT EXISTS organize_log (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES organize_runs(id) ON DELETE CASCADE,
    action        TEXT NOT NULL CHECK (action IN ('copy', 'rename', 'adopt')),
    sha256        TEXT NOT NULL,
    src           TEXT,                      -- copy: 'drive:/path'; rename: old path in the library
    dst           TEXT NOT NULL,             -- path in the library
    done_at       TEXT NOT NULL
);
-- Repeated files of a library that the user set aside (repeats.py): moved to its
-- .shelfwise/removed folder in a run, so they can be put back.
CREATE TABLE IF NOT EXISTS library_removed (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES organize_runs(id) ON DELETE CASCADE,
    sha256        TEXT NOT NULL,
    size          INTEGER NOT NULL,
    src           TEXT NOT NULL,             -- where it was in the library
    dst           TEXT NOT NULL,             -- where it is now, in .shelfwise/removed
    copied_at     TEXT,                      -- from library_copies when that pointed to it, else NULL
    discarded     INTEGER NOT NULL DEFAULT 0, -- 1: a version marked 'discard' by this choice...
    old_decision  TEXT,                      -- ...which had this decision before
    restored_at   TEXT,
    purged_at     TEXT                       -- deleted for good
);
"""


def default_db_path() -> Path:
    env = os.environ.get("SHELFWISE_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".shelfwise" / "catalog.sqlite"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    db_path = Path(path) if path else default_db_path()
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _backup_before_upgrade(conn, db_path)
    _add_missing_columns(conn)
    conn.executescript(SCHEMA)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Catalog {db_path} was created by a newer version (schema {version})."
        )
    if version < SCHEMA_VERSION:  # new tables/columns are created above
        if 0 < version < 8:
            _join_authors(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    if get_setting(conn, "categories_seeded") is None:
        from .categories import seed_defaults

        seed_defaults(conn)
        set_setting(conn, "categories_seeded", now_iso())
    from .categories import upgrade_defaults

    upgrade_defaults(conn)
    return conn


def _backup_before_upgrade(conn: sqlite3.Connection, db_path: Path) -> Path | None:
    """Copy the catalog aside before a newer version changes its format.

    The copy (``catalog.backup-schema5.sqlite``...) is made once per old
    format, so going back to an older version of the app is always possible.
    """
    if str(db_path) == ":memory:":
        return None
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if not 0 < version < SCHEMA_VERSION:
        return None
    backup = db_path.with_name(f"{db_path.stem}.backup-schema{version}{db_path.suffix}")
    if backup.exists():
        return None
    dest = sqlite3.connect(str(backup))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return backup


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Columns added after schema v1 (CREATE TABLE IF NOT EXISTS does not add them)."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
    ).fetchone()
    if not exists:
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(files)")}
    if "subjects" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN subjects TEXT")
    if "meta_version" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN meta_version INTEGER NOT NULL DEFAULT 0")
    for table, col, decl in (
        ("book_categories", "review", "INTEGER NOT NULL DEFAULT 0"),
        ("category_rules", "unless", "TEXT"),
        ("organize_runs", "name_style", "TEXT"),
    ):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if cols and col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _join_authors(conn: sqlite3.Connection) -> None:
    """Before schema 8 several authors were kept as "A; B", or as the file had them."""
    from .normalize import join_authors

    conn.create_function("join_authors", 1, join_authors, deterministic=True)
    for table in ("files", "book_edits"):
        conn.execute(f"UPDATE {table} SET authors = join_authors(authors) WHERE authors IS NOT join_authors(authors)")


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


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


def rename_volume(conn: sqlite3.Connection, old: str, new: str) -> str:
    """Give a drive another name. Its files, scans and decisions stay as they are."""
    new = " ".join((new or "").split())
    vol = get_volume(conn, old)
    if vol is None:
        raise ValueError(f"no drive called {old!r}")
    if not new:
        raise ValueError("give the drive a name")
    other = conn.execute("SELECT name FROM volumes WHERE name = ? COLLATE NOCASE AND id != ?", (new, vol["id"])).fetchone()
    if other:
        raise ValueError(f"there is already a drive called {other[0]!r}")
    conn.execute("UPDATE volumes SET name = ? WHERE id = ?", (new, vol["id"]))
    conn.commit()
    return new


def catalog_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


def remove_volume(conn: sqlite3.Connection, name: str) -> dict:
    """Forget a drive and the records of its files (the files themselves are not touched).

    A copy of the catalog is saved first (catalog.before-remove-<time>.sqlite).
    Categories, duplicate decisions and lists are kept: they belong to the
    content of a book, not to a drive, and come back if the book is scanned again.
    """
    vol = get_volume(conn, name)
    if vol is None:
        raise ValueError(f"no drive called {name!r}")
    files = conn.execute("SELECT COUNT(*) FROM files WHERE volume_id = ?", (vol["id"],)).fetchone()[0]
    backup = None
    path = catalog_path(conn)
    if path is not None:
        backup = path.with_name(f"{path.stem}.before-remove-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
        dest = sqlite3.connect(str(backup))
        try:
            conn.backup(dest)
        finally:
            dest.close()
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DELETE FROM files WHERE volume_id = ?", (vol["id"],))
    conn.execute("DELETE FROM scans WHERE volume_id = ?", (vol["id"],))
    conn.execute("DELETE FROM volumes WHERE id = ?", (vol["id"],))
    conn.commit()
    return {"name": vol["name"], "files": files, "backup": str(backup) if backup else None}


def forget_missing(conn: sqlite3.Connection, ids: list[int]) -> int:
    """Forget the records of files the last scan did not find. Returns how many.

    Only records flagged ``missing`` are removed, whatever ids are given, and no file
    is touched. Categories, titles, decisions and lists belong to the content of a
    book, so they are kept and apply again if a scan finds the file later.
    """
    n = 0
    for file_id in set(ids):
        n += conn.execute("DELETE FROM files WHERE id = ? AND missing = 1", (file_id,)).rowcount
    conn.commit()
    return n


def _pairs(shas: Iterable[str]) -> list[tuple[str, str]]:
    return list(combinations(sorted(set(shas)), 2))


def _set_pairs(conn: sqlite3.Connection, pairs: Iterable[tuple[str, str]], table: str, other: str) -> int:
    added = 0
    for a, b in pairs:
        a, b = sorted((a, b))
        conn.execute(f"DELETE FROM {other} WHERE sha_a = ? AND sha_b = ?", (a, b))
        added += conn.execute(
            f"INSERT OR IGNORE INTO {table} (sha_a, sha_b, created_at) VALUES (?, ?, ?)", (a, b, now_iso())
        ).rowcount
    conn.commit()
    return added


def set_different(conn: sqlite3.Connection, pairs: Iterable[tuple[str, str]]) -> int:
    """Record that the contents of each pair are different books. Returns pairs added."""
    return _set_pairs(conn, pairs, "not_duplicates", "same_books")


def add_not_duplicates(conn: sqlite3.Connection, shas: list[str]) -> int:
    """Record that every pair among these contents is distinct. Returns pairs added."""
    return set_different(conn, _pairs(shas))


def add_same_book(conn: sqlite3.Connection, shas: list[str]) -> int:
    """Record that these contents are one book, whatever was said before. Returns pairs added."""
    return _set_pairs(conn, _pairs(shas), "same_books", "not_duplicates")


def same_book_pairs(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return {(r[0], r[1]) for r in conn.execute("SELECT sha_a, sha_b FROM same_books")}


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
