"""Export for Calibre: a folder of books that Calibre adds with the right details.

Calibre keeps its own library. When it adds a book it copies the file and reads the
details *inside* it, so a title, author or category set in Shelfwise would be lost.
What does win is a ``metadata.opf`` beside the book, the same file Calibre writes when
it saves books to disk. So :func:`export` makes a folder with one sub-folder per book of the
library folder::

    Dune - Frank Herbert/
        Dune - Frank Herbert.epub      copies, checked by SHA-256
        Dune - Frank Herbert.pdf
        metadata.opf                   title, authors, category as a tag, ISBN...
        cover.jpg

which Calibre reads with *Add books > Add from folders and sub-folders*. After that
the folder is not needed any more: :func:`clear` deletes what the export wrote, and
nothing else. The ebooks are only read, and Calibre's own library is never touched.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from xml.sax.saxutils import escape, quoteattr

from . import covers, db
from .duplicates import find_duplicates, suggest
from .metadata import FORMATS, BookMeta, extract
from .normalize import join_authors, normalize_title, split_authors
from .organize import (
    UNKNOWN_AUTHOR,
    OrganizeError,
    _copy_verified,
    _free_space,
    _under,
    clean_component,
    library_id,
    remembered_dest,
    with_suffix_number,
)
from .scanner import CALIBRE_EXPORT
from .volume import calibre_library, file_path, volume_mounts

MARKER = CALIBRE_EXPORT  # lists the files of an export; scans skip a folder that has it
SETTING = "calibre_folder"
COVER_BOX = (1200, 1800)
MAX_NAME = 70  # of a book's folder and files: Windows paths stop at 260 characters
WITH_EXTRAS = ("epub", "mobi", "azw", "azw3", "fb2")  # formats that can hold a description or a series

Progress = Callable[[str, str], None]


def default_folder(conn: sqlite3.Connection) -> str:
    return db.get_setting(conn, SETTING) or str(Path.home() / "Shelfwise for Calibre")


def library_files(conn: sqlite3.Connection, sha: str | None = None) -> dict[str, tuple[Path, str]]:
    """What is in the library folder copied to last, now: content -> its file and when it was
    copied. Copies deleted there since do not count; empty when the folder cannot be read. With ``sha``, just that one."""
    root = Path(remembered_dest(conn) or ".")
    lib = library_id(root)
    if not lib:
        return {}
    files = {r["sha256"]: (root / Path(*r["rel_path"].split("/")), r["copied_at"]) for r in conn.execute(
        "SELECT sha256, rel_path, copied_at FROM library_copies WHERE library = ? AND (? IS NULL OR sha256 = ?)", (lib, sha, sha))}
    return {s: x for s, x in files.items() if x[0].is_file()}


# ------------------------------------------------------------------ which files make a book


@dataclass
class Record:
    """One book for Calibre."""

    rows: list            # its files, one per format, the best first (rows of the catalog)
    undecided: bool       # it has other versions in the library, still to choose between
    contents: set[str]    # every version of the book, also those that are not in the library

    @property
    def id(self) -> str:
        return self.rows[0]["sha256"]


def _records(conn: sqlite3.Connection, library: dict[str, tuple[Path, str]]) -> list[Record]:
    """The books of the library folder.

    A record of Calibre holds one file per format, so a second version in the same
    format becomes a record of its own. So do versions that were only matched by a
    similar title and not decided yet: they may be different books.
    """
    rows: dict = {}
    for r in conn.execute(
        "SELECT f.*, bc.category FROM files f LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "ORDER BY f.missing, f.meta_source IS NOT 'embedded', f.id"
    ):
        rows.setdefault(r["sha256"], r)
    decisions = db.decisions(conn)
    joined = db.same_book_pairs(conn)
    out: list[Record] = []
    grouped: set[str] = set()
    for g in find_duplicates(conn, include=library.keys() & rows.keys()):
        everywhere = [c.sha256 for c in g.contents]
        here = [s for s in everywhere if s in library]
        if len(everywhere) < 2 or not here:
            continue
        grouped.update(here)
        # a version discarded after it was copied still counts while it is the only one there
        versions = [s for s in here if decisions.get(s) != "discard"] or here
        pick = suggest(g)
        first = pick[0] if pick else None
        versions.sort(key=lambda s: (decisions.get(s) != "keep", s != first, everywhere.index(s)))
        pending = g.status == "pending"
        for book in _same_title([rows[s] for s in everywhere], joined) if pending else [everywhere]:
            files: list[dict] = []
            for sha in versions:
                if sha not in book:
                    continue
                ext = rows[sha]["ext"].lower()
                record = next((x for x in files if ext not in x), None)
                if record is None:
                    files.append(record := {})
                record[ext] = rows[sha]
            out += [Record(list(x.values()), pending and len(versions) > 1, set(book)) for x in files]
    for sha in library.keys() - grouped:
        out.append(Record([rows[sha] if sha in rows else _read_file(conn, sha, library[sha][0])], False, {sha}))
    out.sort(key=lambda b: (_title(b.rows).casefold(), b.id))
    return out


_read: dict[tuple[str, str], BookMeta] = {}  # (sha, path) -> details, while the app runs


def _read_file(conn: sqlite3.Connection, sha: str, path: Path) -> dict:
    """The details of a library file whose original is no longer in the catalog (its drive or
    record was removed): from the file, with the title, authors and category you set."""
    key = (sha, str(path))
    if key not in _read:
        _read[key] = extract(path, pdf_text_pages=0)
    meta = _read[key]
    edit = conn.execute("SELECT title, authors FROM book_edits WHERE sha256 = ?", (sha,)).fetchone()
    cat = conn.execute("SELECT category FROM book_categories WHERE sha256 = ?", (sha,)).fetchone()
    ext = path.suffix.lower()
    return {"sha256": sha, "filename": path.name, "ext": ext, "format": FORMATS.get(ext, ext.lstrip(".")),
            "size": path.stat().st_size, "title": (edit and edit["title"]) or meta.title,
            "authors": (edit and edit["authors"]) or join_authors(meta.authors), "isbn": meta.isbn,
            "publisher": meta.publisher, "year": meta.year, "language": meta.language,
            "category": cat["category"] if cat else None}


def choices(conn: sqlite3.Connection) -> list[dict]:
    """The books of the library folder, for the page to choose from.

    ``id`` is what :func:`export` takes in ``picked``; ``contents`` are the versions of the
    book, to tell whether a reading list has it."""
    def first(rows, name):
        return next((r[name] for r in rows if r[name]), None) or ""

    library = library_files(conn)
    return [{"id": b.id, "title": _title(b.rows), "authors": first(b.rows, "authors"),
             "category": first(b.rows, "category"), "formats": [r["format"] for r in b.rows],
             "size": sum(r["size"] for r in b.rows), "undecided": b.undecided, "contents": sorted(b.contents),
             "copied_at": max(library[r["sha256"]][1] for r in b.rows)}
            for b in _records(conn, library)]


def _same_title(rows: list, joined: set[tuple[str, str]]) -> list[list[str]]:
    """The contents split into those with the same title or ISBN, or joined by the user:
    not just a similar title."""
    out: list[tuple[set, list[str]]] = []
    for r in rows:
        keys = {normalize_title(r["title"]), r["isbn"]} - {None, ""}
        shas = [r["sha256"]]
        for x in [x for x in out if x[0] & keys or any(tuple(sorted((s, r["sha256"]))) in joined for s in x[1])]:
            keys |= x[0]
            shas = x[1] + shas
            out.remove(x)
        out.append((keys, shas))
    return [shas for _, shas in out]


def _source(conn: sqlite3.Connection, row, library: dict[str, tuple[Path, str]], mounts: dict) -> Path | None:
    """Where a content can be read: the library file or, if another program changed that one,
    an original on a connected drive."""
    paths = [library[row["sha256"]][0]]
    paths += [file_path(mounts, r) for r in conn.execute(
        "SELECT * FROM files WHERE sha256 = ? AND missing = 0 ORDER BY id", (row["sha256"],))]
    for p in paths:
        try:
            if p and p.stat().st_size == row["size"]:
                return p
        except OSError:
            continue
    return None


# ------------------------------------------------------------------ metadata.opf


def category_tag(category: str | None) -> str | None:
    """``Development/Java`` -> ``Development.Java``, which Calibre can show as a tree.

    A dot means a level and a comma separates tags there, so neither stays in a name."""
    levels = [" ".join(p.replace(",", " ").strip(" .").replace(".", "-").split()) for p in (category or "").split("/")]
    return ".".join(x for x in levels if x) or None


def opf(rows: list, extra: BookMeta, cover: bool) -> str:
    """What Calibre should know about a book: the first version's details, with its gaps
    filled from the others. The identifier with the scheme "calibre" is required: without
    it Calibre goes by the details inside the ebook."""
    def first(name: str):
        return next((r[name] for r in rows if r[name]), None)

    dc: list[tuple[str, str, str]] = [
        ("identifier", ' opf:scheme="calibre" id="book_id"', str(uuid.uuid5(uuid.NAMESPACE_OID, rows[0]["sha256"]))),
        ("title", "", _title(rows)),
    ]
    dc += [("creator", ' opf:role="aut"', a) for a in split_authors(first("authors")) or [UNKNOWN_AUTHOR]]
    if first("isbn"):
        dc.append(("identifier", ' opf:scheme="ISBN"', first("isbn")))
    if category_tag(first("category")):
        dc.append(("subject", "", category_tag(first("category"))))
    if first("publisher"):
        dc.append(("publisher", "", first("publisher")))
    if first("year"):  # mid-month, so no time zone moves it into the year before
        dc.append(("date", "", f"{first('year'):04d}-01-15T12:00:00+00:00"))
    if first("language"):
        dc.append(("language", "", first("language")))
    if extra.description:
        dc.append(("description", "", extra.description))
    lines = [f"    <dc:{tag}{attrs}>{escape(_xml(text))}</dc:{tag}>" for tag, attrs, text in dc]
    if extra.series:
        lines.append(f'    <meta name="calibre:series" content={quoteattr(_xml(extra.series))}/>')
        lines.append(f'    <meta name="calibre:series_index" content="{extra.series_index or 1:g}"/>')
    guide = '  <guide><reference type="cover" title="Cover" href="cover.jpg"/></guide>\n' if cover else ""
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="book_id">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
            + "\n".join(lines) + "\n  </metadata>\n" + guide + "</package>\n")


def _xml(text: str) -> str:
    """Without the characters XML does not allow."""
    return "".join(c for c in text if c in "\t\n\r" or " " <= c <= "\ud7ff" or "\ue000" <= c <= "\ufffd" or c > "\uffff")


def _title(rows: list) -> str:
    return next((r["title"] for r in rows if r["title"]), None) or Path(rows[0]["filename"]).stem


def _extras(paths: list[Path]) -> BookMeta:
    """Description and series, which the catalog does not keep, from the files themselves."""
    out = BookMeta()
    for p in paths:
        if FORMATS.get(p.suffix.lower()) in WITH_EXTRAS:
            meta = extract(p)
            out.description = out.description or meta.description
            if meta.series and not out.series:
                out.series, out.series_index = meta.series, meta.series_index
    return out


def _cover(paths: list[Path]) -> bytes | None:
    for p in paths:
        try:
            data = covers.make_cover(p, COVER_BOX)
        except OSError:
            continue
        if data:
            return data
    return None


# ------------------------------------------------------------------ the folder


def _check_folder(conn: sqlite3.Connection, folder: str | os.PathLike) -> Path:
    if not str(folder).strip():
        raise OrganizeError("choose a folder for the export")
    root = Path(folder).expanduser().absolute()
    if root.exists() and not root.is_dir():
        raise OrganizeError(f"not a folder: {root}")
    if calibre_library(root):
        raise OrganizeError(f"{calibre_library(root)} is a Calibre library, which only Calibre may change: choose another folder")
    dest = remembered_dest(conn)
    if dest and _under(root, Path(dest)):
        raise OrganizeError("choose a folder outside your library folder: the export is only needed until Calibre has the books")
    if root.is_dir() and not (root / MARKER).is_file() and any(root.iterdir()):
        raise OrganizeError(f"{root} has other files: choose a new or empty folder")
    return root


def export(conn: sqlite3.Connection, folder: str | os.PathLike, picked: set[str] | None = None,
           progress: Progress | None = None) -> dict:
    """Prepare ``folder`` for Calibre with books of the library folder: those ``picked`` (ids of
    :func:`choices`), or all. An earlier export in the same folder is replaced.
    """
    progress = progress or (lambda e, i: None)
    root = _check_folder(conn, folder)
    library = library_files(conn)
    if not library:
        raise OrganizeError("the library folder has no books, or cannot be read now: connect its drive")
    records = [b for b in _records(conn, library) if picked is None or b.id in picked]
    if not records:
        raise OrganizeError("there are no books to export")
    books, undecided = [b.rows for b in records], sum(b.undecided for b in records)
    mounts = volume_mounts(conn, fresh=True)
    todo, unavailable = [], []
    for rows in books:
        found = [(r, p) for r in rows if (p := _source(conn, r, library, mounts))]
        if found:
            todo.append((rows, found))
        if len(found) < len(rows):
            unavailable.append(_title(rows))
    if not todo:
        raise OrganizeError("the files of these books changed in the library folder, and their originals are not connected")
    if (root / MARKER).is_file():
        clear(root)
    need = sum(r["size"] for _, found in todo for r, _ in found)
    free = _free_space(root)
    if free is not None and free <= need:
        raise OrganizeError(f"not enough free space in {root}: {need} bytes to copy, {free} free")
    root.mkdir(parents=True, exist_ok=True)
    db.set_setting(conn, SETTING, str(root))
    out = {"folder": str(root), "books": 0, "files": 0, "bytes": 0, "undecided": undecided,
           "unavailable": len(unavailable), "unavailable_titles": unavailable[:20], "failed": 0, "errors": []}
    taken: set[str] = set()
    with open(root / MARKER, "a", encoding="utf-8") as manifest:
        def note(path: Path, size: int) -> Path:
            # listed before it is written, so a stopped export can be cleared too
            manifest.write(json.dumps([path.relative_to(root).as_posix(), size]) + "\n")
            manifest.flush()
            return path

        for rows, found in todo:
            title = _title(rows)
            author = (split_authors(next((r["authors"] for r in rows if r["authors"]), None)) or [UNKNOWN_AUTHOR])[0]
            base = clean_component(f"{title[:MAX_NAME]} - {author}", MAX_NAME)
            name, n = base, 1
            while name.casefold() in taken or ((root / name).exists() and any((root / name).iterdir())):
                n += 1
                name = with_suffix_number(base + ".", n).rstrip(".")
            taken.add(name.casefold())
            book = root / name
            try:
                book.mkdir(exist_ok=True)
                for r, src in found:
                    dst = note(book / (name + r["ext"].lower()), r["size"])
                    _copy_verified(src, dst, r["sha256"])
                paths = [p for _, p in found]
                cover = _cover(paths)
                if cover:
                    note(book / "cover.jpg", len(cover)).write_bytes(cover)
                data = opf(rows, _extras(paths), bool(cover)).encode("utf-8")
                note(book / "metadata.opf", len(data)).write_bytes(data)
            except (OSError, OrganizeError) as exc:
                # half a book would be added with the wrong details
                for r, _ in found:
                    (book / (name + r["ext"].lower())).unlink(missing_ok=True)
                (book / "cover.jpg").unlink(missing_ok=True)
                (book / "metadata.opf").unlink(missing_ok=True)
                if book.is_dir() and not any(book.iterdir()):
                    book.rmdir()
                out["failed"] += 1
                out["errors"].append((title, str(getattr(exc, "strerror", None) or exc)))
                progress("error", title)
                continue
            out["books"] += 1
            out["files"] += len(found)
            out["bytes"] += sum(r["size"] for r, _ in found)
            progress("exported", title)
    out["errors"] = out["errors"][:50]
    return out


def clear(folder: str | os.PathLike) -> dict:
    """Delete the files an export wrote in ``folder``, and the folder when that empties it.

    Only files listed by the export and still of the same size: anything else stays."""
    root = Path(folder).expanduser().absolute()
    marker = root / MARKER
    if not marker.is_file():
        raise OrganizeError(f"{root} is not a folder exported for Calibre")
    out = {"folder": str(root), "deleted": 0, "kept": 0}
    sizes: dict[str, int] = {}
    for line in marker.read_text(encoding="utf-8").splitlines():
        try:
            rel, size = json.loads(line)
            parts = Path(rel).parts
        except (ValueError, TypeError):
            continue  # cut short when the export was interrupted
        if len(parts) != 2 or Path(rel).is_absolute() or ".." in parts or not _under(root / rel, root):
            continue
        sizes[rel] = size
    for rel, size in sizes.items():
        path = root / rel
        try:
            path.with_name(path.name + ".part").unlink(missing_ok=True)  # a copy that was interrupted
            if path.is_file():
                if path.stat().st_size == size:
                    path.unlink()
                    out["deleted"] += 1
                else:
                    out["kept"] += 1
        except OSError:  # open in another program
            out["kept"] += 1
    for f in {(root / rel).parent for rel in sizes}:
        if f.is_dir() and not any(f.iterdir()):
            f.rmdir()
    if [p.name for p in root.iterdir()] == [MARKER]:
        marker.unlink()
        root.rmdir()
    return out
