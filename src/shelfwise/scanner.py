"""Scan a folder (or a whole disk) and record every ebook in the catalog.

Rescanning is incremental:
  * files whose path, size and mtime are unchanged are not re-read;
  * changed files are re-hashed and their metadata re-extracted;
  * a file that disappeared from one path and appeared at another with the same
    hash is recorded as moved (its history is kept);
  * files no longer found are flagged ``missing`` (never deleted from the catalog).

Only the scanned subtree is reconciled, so scanning ``D:/Books/Fiction`` never
marks files elsewhere on ``D:`` as missing.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import db
from .metadata import DEFAULT_EXTENSIONS, FORMATS, META_VERSION, extract
from .normalize import join_authors
from .volume import calibre_library, mount_point, relative_to_mount, volume_id

CALIBRE_EXPORT = "shelfwise-calibre.jsonl"  # marks a folder made by shelfwise.calibre
SCAN_CALIBRE = "scan_calibre"  # setting: "1" when scans read Calibre libraries too
SKIP_DIRS = {
    "$RECYCLE.BIN",
    "System Volume Information",
    ".Trashes",
    ".Spotlight-V100",
    ".fseventsd",
    ".Trash",
    "lost+found",
    "__MACOSX",
}

COMMIT_EVERY = 100


class ScanError(Exception):
    pass


@dataclass
class ScanResult:
    volume: str
    root: str
    added: int = 0
    updated: int = 0
    moved: int = 0
    missing: int = 0
    unchanged: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)
    calibre: list[str] = field(default_factory=list)  # Calibre libraries that were left out


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def includes_calibre(conn: sqlite3.Connection) -> bool:
    """Whether scans read Calibre libraries too. By default they do not: Calibre converts and
    changes its copies, which would turn up as more versions of books you already have."""
    return db.get_setting(conn, SCAN_CALIBRE) == "1"


def iter_ebooks(root: Path, extensions: Iterable[str], left_out: list[Path] | None = None) -> Iterable[Path]:
    """The ebooks in ``root``. With ``left_out``, Calibre libraries are not entered but added to that list."""
    exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in extensions}
    for dirpath, dirnames, filenames in os.walk(root, onerror=None):
        if CALIBRE_EXPORT in filenames:  # copies for Calibre, soon deleted: not part of the collection
            dirnames[:] = []
            continue
        if left_out is not None and "metadata.db" in filenames:
            left_out.append(Path(dirpath))
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith("._"):  # macOS resource-fork companions
                continue
            if os.path.splitext(name)[1].lower() in exts:
                yield Path(dirpath) / name


def carry_over(conn: sqlite3.Connection, replaced: Iterable[tuple[str, str]]) -> int:
    """Keep what you set for a book when its file's content changed.

    Categories, titles and authors set by hand are stored per content (hash).
    When a file is changed (its hash too), they would stay with the old hash
    and the book would show up with no category. Its copies in libraries move
    too, so Copy to library does not add a second copy of the book. They move to the new content
    when no other file has the old content any more and the new content has
    none of its own.
    """
    n = 0
    for old_sha, new_sha in replaced:
        if old_sha == new_sha:
            continue
        if conn.execute("SELECT 1 FROM files WHERE sha256 = ? AND missing = 0 LIMIT 1", (old_sha,)).fetchone():
            continue  # another copy still has the old content: it keeps its settings
        cat = conn.execute("SELECT * FROM book_categories WHERE sha256 = ? AND source = 'manual'", (old_sha,)).fetchone()
        if cat and not conn.execute(
                "SELECT 1 FROM book_categories WHERE sha256 = ? AND source = 'manual'", (new_sha,)).fetchone():
            conn.execute(
                "INSERT INTO book_categories (sha256, category, source, detail, review, updated_at) "
                "VALUES (?, ?, 'manual', NULL, 0, ?) ON CONFLICT(sha256) DO UPDATE SET category = excluded.category, "
                "source = 'manual', detail = NULL, review = 0, updated_at = excluded.updated_at",
                (new_sha, cat["category"], db.now_iso()))
            n += 1
        edit = conn.execute("SELECT * FROM book_edits WHERE sha256 = ?", (old_sha,)).fetchone()
        if edit and not conn.execute("SELECT 1 FROM book_edits WHERE sha256 = ?", (new_sha,)).fetchone():
            conn.execute("INSERT INTO book_edits (sha256, title, authors, updated_at) VALUES (?, ?, ?, ?)",
                         (new_sha, edit["title"], edit["authors"], db.now_iso()))
            n += 1
        # a copy already in a library stays that book's copy, instead of a second one "(2)" next to it
        n += conn.execute(
            "UPDATE library_copies SET sha256 = ? WHERE sha256 = ? AND library NOT IN "
            "(SELECT library FROM library_copies WHERE sha256 = ?)", (new_sha, old_sha, new_sha)).rowcount
        decision = conn.execute("SELECT * FROM decisions WHERE sha256 = ?", (old_sha,)).fetchone()
        if decision and not conn.execute("SELECT 1 FROM decisions WHERE sha256 = ?", (new_sha,)).fetchone():
            cols = [k for k in decision.keys()]
            vals = [new_sha if k == "sha256" else decision[k] for k in cols]
            conn.execute(f"INSERT INTO decisions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
            n += 1
    return n


def reread_file(conn: sqlite3.Connection, file_id: int, path: Path, pdf_text_pages: int = 3) -> tuple[str, str] | None:
    """Read one catalogued file again, as a scan would, when it changed on disk.

    Another program (e.g. Calibre opening an EPUB) can write into a book, so its
    size and hash no longer match the catalog. The file is hashed and its
    metadata read again; what you set for the book (category, title, author,
    keep/discard) moves to the new content (see ``carry_over``).
    Returns (old sha, new sha), or None when the file cannot be read.
    """
    old = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
    if old is None:
        return None
    try:
        st = path.stat()
        digest = sha256_file(path)
    except OSError:
        return None
    meta = extract(path, pdf_text_pages=pdf_text_pages)
    conn.execute(
        "UPDATE files SET size = ?, mtime = ?, sha256 = ?, title = ?, authors = ?, isbn = ?, publisher = ?, "
        "year = ?, language = ?, pages = ?, subjects = ?, meta_version = ?, meta_source = ?, meta_error = ?, "
        "last_seen = ?, missing = 0 WHERE id = ?",
        (st.st_size, st.st_mtime, digest, meta.title, join_authors(meta.authors), meta.isbn, meta.publisher,
         meta.year, meta.language, meta.pages, "; ".join(meta.subjects) or None, META_VERSION, meta.source,
         meta.error, db.now_iso(), file_id),
    )
    carry_over(conn, [(old["sha256"], digest)])
    from .bookinfo import apply_edits
    from .categories import categorize

    apply_edits(conn, shas=[digest])
    categorize(conn, shas=[digest])
    conn.commit()
    return old["sha256"], digest


def resolve_volume(
    conn: sqlite3.Connection, name: str | None, vid: str | None, mount: Path
) -> sqlite3.Row:
    if name:
        vol = db.get_volume(conn, name)
        if vol is None:
            return db.create_volume(conn, name, vid, str(mount))
        if vol["volume_uuid"] and vid and vol["volume_uuid"] != vid:
            raise ScanError(
                f'Volume "{name}" was recorded with id {vol["volume_uuid"]}, but this disk '
                f"has id {vid}. Use a different --name if this is another disk."
            )
        return vol
    if vid:
        matches = db.get_volume_by_uuid(conn, vid)
        if len(matches) == 1:
            return matches[0]
    raise ScanError(
        "This disk is not in the catalog yet (or cannot be identified). "
        'Give it a name with --name "My external disk".'
    )


def scan(
    conn: sqlite3.Connection,
    folder: str | os.PathLike,
    name: str | None = None,
    extensions: Iterable[str] = DEFAULT_EXTENSIONS,
    pdf_text_pages: int = 3,
    progress: Callable[[str, str], None] | None = None,
) -> ScanResult:
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise ScanError(f"Not a folder: {root}")
    left_out: list[Path] | None = None if includes_calibre(conn) else []
    if left_out is not None and calibre_library(root):
        raise ScanError(f"{calibre_library(root)} is a Calibre library, which scans leave out. "
                        "To add its books to the catalog, change that on the Calibre page.")
    mount = mount_point(root)
    rel_root = relative_to_mount(root, mount)
    vid = volume_id(mount)
    vol = resolve_volume(conn, name, vid, mount)
    vol_id = vol["id"]
    conn.execute(
        "UPDATE volumes SET last_mount = ?, volume_uuid = COALESCE(volume_uuid, ?) WHERE id = ?",
        (str(mount), vid, vol_id),
    )

    started = db.now_iso()
    scan_id = conn.execute(
        "INSERT INTO scans (volume_id, root, started_at) VALUES (?, ?, ?)",
        (vol_id, rel_root, started),
    ).lastrowid
    conn.commit()

    prefix = rel_root + "/" if rel_root else ""
    existing = {
        r["rel_path"]: r
        for r in conn.execute(
            "SELECT id, rel_path, size, mtime, sha256, missing, meta_version FROM files "
            "WHERE volume_id = ? AND (? = '' OR substr(rel_path, 1, ?) = ?)",
            (vol_id, prefix, len(prefix), prefix),
        )
    }
    result = ScanResult(volume=vol["name"], root=rel_root or "/")
    seen: set[str] = set()
    added_ids: dict[str, list[int]] = {}  # sha256 -> new row ids, for move detection
    touched: set[str] = set()  # contents whose metadata was (re)read: recategorise them
    replaced: list[tuple[str, str]] = []  # (old sha, new sha): a file whose content changed
    pending = 0

    def note(event: str, rel: str) -> None:
        if progress:
            progress(event, rel)

    for path in iter_ebooks(root, extensions, left_out):
        rel = relative_to_mount(path, mount)
        seen.add(rel)
        try:
            st = path.stat()
            old = existing.get(rel)
            now = db.now_iso()
            same = old and old["size"] == st.st_size and old["mtime"] == st.st_mtime and not old["missing"]
            if same and old["meta_version"] >= META_VERSION:
                conn.execute("UPDATE files SET last_seen = ? WHERE id = ?", (now, old["id"]))
                result.unchanged += 1
                note("unchanged", rel)
            elif same:
                # Content unchanged, but a newer extractor reads more: refresh metadata only.
                meta = extract(path, pdf_text_pages=pdf_text_pages)
                conn.execute(
                    "UPDATE files SET title = ?, authors = ?, isbn = ?, publisher = ?, year = ?, "
                    "language = ?, pages = ?, subjects = ?, meta_source = ?, meta_error = ?, "
                    "meta_version = ?, last_seen = ? WHERE id = ?",
                    (meta.title, join_authors(meta.authors), meta.isbn, meta.publisher,
                     meta.year, meta.language, meta.pages, "; ".join(meta.subjects) or None,
                     meta.source, meta.error, META_VERSION, now, old["id"]),
                )
                touched.add(old["sha256"])
                result.unchanged += 1
                note("refreshed", rel)
            else:
                digest = sha256_file(path)
                meta = extract(path, pdf_text_pages=pdf_text_pages)
                touched.add(digest)
                values = dict(
                    filename=path.name,
                    ext=path.suffix.lower(),
                    format=FORMATS.get(path.suffix.lower(), path.suffix.lower().lstrip(".")),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    ctime=getattr(st, "st_birthtime", st.st_ctime),
                    sha256=digest,
                    title=meta.title,
                    authors=join_authors(meta.authors),
                    isbn=meta.isbn,
                    publisher=meta.publisher,
                    year=meta.year,
                    language=meta.language,
                    pages=meta.pages,
                    subjects="; ".join(meta.subjects) or None,
                    meta_version=META_VERSION,
                    meta_source=meta.source,
                    meta_error=meta.error,
                    last_seen=now,
                )
                if old:
                    if old["sha256"] != digest:
                        replaced.append((old["sha256"], digest))
                    sets = ", ".join(f"{k} = :{k}" for k in values)
                    conn.execute(
                        f"UPDATE files SET {sets}, missing = 0 WHERE id = :id",
                        {**values, "id": old["id"]},
                    )
                    result.updated += 1
                    note("updated", rel)
                else:
                    values.update(volume_id=vol_id, rel_path=rel, first_seen=now)
                    cols = ", ".join(values)
                    marks = ", ".join(f":{k}" for k in values)
                    new_id = conn.execute(
                        f"INSERT INTO files ({cols}) VALUES ({marks})", values
                    ).lastrowid
                    added_ids.setdefault(digest, []).append(new_id)
                    result.added += 1
                    note("added", rel)
        except OSError as exc:
            result.errors.append((rel, f"{type(exc).__name__}: {exc}"))
            note("error", rel)
        pending += 1
        if pending >= COMMIT_EVERY:
            conn.commit()
            pending = 0

    result.calibre = [str(p) for p in left_out or []]

    # Reconcile files that vanished from their old path.
    vanished: list[sqlite3.Row] = []
    for rel, old in existing.items():
        if rel in seen or old["missing"]:
            continue
        new_rows = added_ids.get(old["sha256"])
        if new_rows:
            # Same content showed up at a new path: it was moved or renamed.
            new_id = new_rows.pop(0)
            new = conn.execute("SELECT * FROM files WHERE id = ?", (new_id,)).fetchone()
            conn.execute("DELETE FROM files WHERE id = ?", (new_id,))
            conn.execute(
                "UPDATE files SET rel_path = ?, filename = ?, mtime = ?, last_seen = ?, missing = 0 "
                "WHERE id = ?",
                (new["rel_path"], new["filename"], new["mtime"], new["last_seen"], old["id"]),
            )
            result.added -= 1
            result.moved += 1
            note("moved", new["rel_path"])
        else:
            conn.execute("UPDATE files SET missing = 1 WHERE id = ?", (old["id"],))
            result.missing += 1
            vanished.append(old)
            note("missing", rel)

    # A file that was moved or renamed AND changed (e.g. a reader or Calibre
    # wrote into it) is new content: pair it with the file of the same name
    # that vanished, so what you set for the book is not lost.
    new_by_name: dict[str, list[str]] = {}
    for sha, ids in added_ids.items():
        for new_id in ids:
            row = conn.execute("SELECT filename FROM files WHERE id = ?", (new_id,)).fetchone()
            if row:
                new_by_name.setdefault(row["filename"].casefold(), []).append(sha)
    for old in vanished:
        name = old["rel_path"].rsplit("/", 1)[-1].casefold()
        candidates = new_by_name.get(name, [])
        if len(candidates) == 1 and candidates[0] != old["sha256"]:
            replaced.append((old["sha256"], candidates[0]))
    carry_over(conn, replaced)

    # Titles and authors set by hand win over what the files say.
    from .bookinfo import apply_edits
    from .categories import categorize

    if touched:
        apply_edits(conn, shas=touched)

    # Suggest categories for new or changed contents (never overrides manual ones).
    if touched:
        categorize(conn, shas=touched)

    finished = db.now_iso()
    conn.execute(
        "UPDATE scans SET finished_at = ?, added = ?, updated = ?, moved = ?, missing = ?, "
        "unchanged = ?, errors = ? WHERE id = ?",
        (
            finished,
            result.added,
            result.updated,
            result.moved,
            result.missing,
            result.unchanged,
            len(result.errors),
            scan_id,
        ),
    )
    conn.execute("UPDATE volumes SET last_scan_at = ? WHERE id = ?", (finished, vol_id))
    conn.commit()
    return result
