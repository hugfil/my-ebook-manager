"""Rename and consolidate: copy one chosen copy of every book into one library
folder (e.g. on an external disk), named and organized by templates.

* **Templates** build each book's folder (``{category}/{author}``) and file name
  (``{author} - {title}[ ({year})]``). Text in ``[...]`` is dropped when a field
  inside it is empty. Names are cleaned so they are valid on Windows, macOS and
  Linux, and two books that would get the same name get `` (2)``, `` (3)``...
* **The plan** is a preview of what a run would do: which copy is used for each
  book, where it goes and why some books are skipped. Nothing is written.
* **A run** copies each book (one copy per content; versions marked *discard*
  are left out), checks the SHA-256 of the source and of the copy against the
  catalog, and records it. It is resumable: books already in the library are
  not copied again, and a changed template renames them inside the library.
  Every copy and rename goes to a log so a run can be undone.
* **The report** lists the files elsewhere that are now safe to delete because
  the library holds a verified copy (or the version you kept). Nothing outside
  the library is ever moved, renamed or deleted.

The library folder gets a small ``.ebookmgr/library.json`` marker with an id, so
it is recognised even when the disk comes back under another drive letter.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import string
import sys
import unicodedata
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import db
from .normalize import split_authors
from .volume import volume_id

DEFAULT_FOLDER_TEMPLATE = "{category}"
DEFAULT_NAME_TEMPLATE = "{author} - {title}[ ({year})]"
FIELDS = {
    "author": "first author, e.g. José Saramago",
    "author_sort": "first author, surname first, e.g. Saramago, José",
    "surname": "first author's surname, e.g. Saramago",
    "authors": "up to three authors, e.g. Kernighan, Ritchie",
    "title": "full title (a colon becomes ' - ')",
    "short_title": "title without its subtitle",
    "year": "publication year",
    "publisher": "publisher",
    "isbn": "ISBN-13",
    "language": "language code, e.g. en",
    "format": "file format, e.g. epub",
    "category": "category; in the folder template each level is a folder",
    "category_top": "first level of the category, e.g. Literature",
    "category_last": "last level of the category, e.g. Science Fiction",
}
UNKNOWN_AUTHOR = "Unknown Author"
UNCATEGORIZED = "Uncategorized"
META_DIR = ".ebookmgr"
MAX_FOLDER = 80    # characters per folder name
MAX_STEM = 120     # characters of a file name, without the extension
MAX_REL = 200      # whole path inside the library (Windows paths stop at 260)
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}
_TOKEN_RE = re.compile(r"\{([a-z_]+)\}")
_SEP = "\x00"  # stands for a folder separator inside a category value



class OrganizeError(Exception):
    pass


# ------------------------------------------------------------------ templates


def templates(conn: sqlite3.Connection) -> tuple[str, str]:
    return (
        db.get_setting(conn, "folder_template") or DEFAULT_FOLDER_TEMPLATE,
        db.get_setting(conn, "name_template") or DEFAULT_NAME_TEMPLATE,
    )


def save_templates(conn: sqlite3.Connection, folder: str | None, name: str | None) -> tuple[str, str]:
    cur_folder, cur_name = templates(conn)
    folder = cur_folder if folder is None else folder.strip()
    name = cur_name if name is None else name.strip()
    validate_template(folder, folder=True)
    validate_template(name, folder=False)
    db.set_setting(conn, "folder_template", folder)
    db.set_setting(conn, "name_template", name)
    return folder, name


def validate_template(tpl: str, folder: bool) -> None:
    unknown = sorted({m for m in _TOKEN_RE.findall(tpl) if m not in FIELDS})
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join('{' + u + '}' for u in unknown)}; "
                         f"available: {', '.join('{' + f + '}' for f in FIELDS)}")
    if tpl.count("[") != tpl.count("]") or re.search(r"\[[^\]]*\[", tpl):
        raise ValueError("optional parts [...] must be closed and cannot be nested")
    stray = re.sub(r"\{[a-z_]+\}", "", tpl)
    if "{" in stray or "}" in stray:
        raise ValueError("write fields as {name}, e.g. {author}")
    if not folder:
        if not tpl.strip():
            raise ValueError("the file name template cannot be empty")
        if "/" in tpl or "\\" in tpl:
            raise ValueError("the file name template cannot contain folders; use the folder template")
        if not _TOKEN_RE.search(tpl):
            raise ValueError("the file name template needs at least one field, e.g. {title}")


def _author_parts(name: str) -> tuple[str, str]:
    """(first names, surname) from 'José Saramago' or 'Saramago, José'."""
    name = " ".join(name.split())
    if "," in name:
        last, _, first = name.partition(",")
        return first.strip(), last.strip()
    words = name.split(" ")
    if len(words) == 1:
        return "", words[0]
    return " ".join(words[:-1]), words[-1]


def book_fields(row, category: str | None) -> dict[str, str]:
    """Template values for a book (a files row plus its category)."""
    authors = split_authors(row["authors"])
    if authors:
        first, last = _author_parts(authors[0])
        author = f"{first} {last}".strip()
        author_sort = f"{last}, {first}" if first else last
    else:
        author, author_sort, last = UNKNOWN_AUTHOR, UNKNOWN_AUTHOR, UNKNOWN_AUTHOR
    names = [" ".join(_author_parts(a)[1:]) or a for a in authors]
    authors_txt = ", ".join(names[:3]) + (" et al." if len(names) > 3 else "") if names else UNKNOWN_AUTHOR
    title = (row["title"] or "").strip() or Path(row["filename"]).stem
    short = re.split(r"\s*[:;]\s+|\s+-\s+", title, maxsplit=1)[0].strip() or title
    cat = category or UNCATEGORIZED
    levels = [p for p in cat.split("/") if p.strip()]
    return {
        "author": author,
        "author_sort": author_sort,
        "surname": last,
        "authors": authors_txt,
        "title": title,
        "short_title": short,
        "year": str(row["year"]) if row["year"] else "",
        "publisher": row["publisher"] or "",
        "isbn": row["isbn"] or "",
        "language": row["language"] or "",
        "format": (row["ext"] or "").lstrip(".").lower() or row["format"],
        "category": cat,
        "category_top": levels[0] if levels else UNCATEGORIZED,
        "category_last": levels[-1] if levels else UNCATEGORIZED,
    }


def render(tpl: str, values: dict[str, str], folder: bool) -> str:
    """Fill a template. In a folder template, '/' (and a category's levels) make folders."""

    def value(name: str) -> str:
        v = values.get(name, "")
        if folder and name == "category":
            return _SEP.join(p.replace("\\", "-") for p in v.split("/"))
        return v.replace("/", "-").replace("\\", "-")

    def fill(part: str) -> str:
        return _TOKEN_RE.sub(lambda m: value(m.group(1)), part)

    out = []
    for i, part in enumerate(re.split(r"\[([^\]]*)\]", tpl)):
        if i % 2 == 1:  # optional part: only when all its fields have a value
            if all(values.get(n) for n in _TOKEN_RE.findall(part)):
                out.append(fill(part))
        else:
            out.append(fill(part))
    return "".join(out)


def clean_component(s: str, max_len: int) -> str:
    """One folder or file name that is valid on Windows, macOS and Linux."""
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"\s*:\s*", " - ", s)              # "Dune: Messiah" -> "Dune - Messiah"
    s = s.replace('"', "'").replace("|", "-")
    s = re.sub(r"[<>?*\x00-\x1f\x7f]", "", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"(\s-)+\s*$", "", s)              # dangling " -" from an empty field
    s = re.sub(r"^\s*(-\s)+", "", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", "", s)         # "()" left by an empty field
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > max_len:
        cut = s[:max_len]
        space = cut.rfind(" ")
        s = (cut[:space] if space > max_len * 0.6 else cut).rstrip(" .-,;")
    if not s:
        s = "_"
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def target_path(folder_tpl: str, name_tpl: str, values: dict[str, str]) -> str:
    """Relative library path ('/' separated) for one book, before conflicts."""
    folder = render(folder_tpl, values, folder=True).replace("\\", "/").replace(_SEP, "/")
    parts = [clean_component(p, MAX_FOLDER) for p in folder.split("/") if p.strip(" .")]
    ext = "." + values["format"] if values["format"] else ""
    room = MAX_REL - sum(len(p) + 1 for p in parts) - len(ext) - 4  # 4: room for " (9)"
    stem = clean_component(render(name_tpl, values, folder=False), max(20, min(MAX_STEM, room)))
    return "/".join(parts + [stem + ext])


def with_suffix_number(rel: str, n: int) -> str:
    head, _, name = rel.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    name = f"{stem} ({n})" + (f".{ext}" if dot else "")
    return f"{head}/{name}" if head else name


# ------------------------------------------------------------------ where things are


def volume_mounts(conn: sqlite3.Connection) -> dict[int, Path | None]:
    """Current mount of every scanned volume, or None when it is not connected.

    The last mount is used when it exists and (if the volume id is known) still
    holds the same volume; on Windows other drive letters are tried by serial.
    """
    out: dict[int, Path | None] = {}
    letters: dict[str, Path] | None = None
    for v in conn.execute("SELECT id, volume_uuid, last_mount FROM volumes"):
        mount = Path(v["last_mount"]) if v["last_mount"] else None
        ok = bool(mount and mount.is_dir())
        if ok and v["volume_uuid"]:
            current = volume_id(mount)
            ok = current is None or current == v["volume_uuid"]
        if not ok and v["volume_uuid"] and sys.platform == "win32":
            if letters is None:
                letters = {}
                for d in string.ascii_uppercase:
                    root = Path(f"{d}:\\")
                    if root.exists():
                        serial = volume_id(root)
                        if serial:
                            letters[serial] = root
            mount = letters.get(v["volume_uuid"])
            ok = mount is not None
        out[v["id"]] = mount if ok else None
    return out


def _abs(mounts: dict[int, Path | None], row) -> Path | None:
    mount = mounts.get(row["volume_id"])
    return mount / Path(*row["rel_path"].split("/")) if mount else None


def library_id(dest: Path) -> str | None:
    marker = dest / META_DIR / "library.json"
    try:
        return json.loads(marker.read_text(encoding="utf-8"))["id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _create_library(dest: Path) -> str:
    lid = library_id(dest)
    if lid:
        return lid
    lid = uuid.uuid4().hex
    (dest / META_DIR).mkdir(parents=True, exist_ok=True)
    (dest / META_DIR / "library.json").write_text(
        json.dumps({"id": lid, "created_at": db.now_iso(), "tool": "ebook-manager"}, indent=2),
        encoding="utf-8",
    )
    return lid


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# ------------------------------------------------------------------ plan


@dataclass
class PlanItem:
    sha256: str
    size: int
    title: str
    authors: str
    category: str
    target: str                     # path in the library
    action: str                     # copy | present | rename | adopt | unavailable
    source_id: int | None = None    # catalog file id of the copy that will be read
    source: str | None = None       # 'drive:/path'
    source_path: str | None = None  # absolute path now, when connected
    current: str | None = None      # rename: current path in the library
    notes: list[str] = field(default_factory=list)
    undecided: bool = False
    review: bool = False

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "sha256", "size", "title", "authors", "category", "target", "action", "source_id",
            "source", "source_path", "current", "notes", "undecided", "review")}


@dataclass
class Plan:
    dest: str
    library: str | None
    folder_template: str
    name_template: str
    items: list[PlanItem]
    skipped_discarded: int = 0
    skipped_undecided: int = 0
    free_bytes: int | None = None
    extras: list[str] = field(default_factory=list)  # in the library but no longer wanted

    def count(self, action: str) -> int:
        return sum(1 for i in self.items if i.action == action)

    @property
    def bytes_to_copy(self) -> int:
        return sum(i.size for i in self.items if i.action in ("copy", "adopt"))

    def summary(self) -> dict:
        return {
            "dest": self.dest,
            "library": self.library,
            "folder_template": self.folder_template,
            "name_template": self.name_template,
            "books": len(self.items),
            "copy": self.count("copy"),
            "adopt": self.count("adopt"),
            "rename": self.count("rename"),
            "present": self.count("present"),
            "unavailable": self.count("unavailable"),
            "renamed_for_conflict": sum(1 for i in self.items if any("same name" in n for n in i.notes)),
            "undecided": sum(1 for i in self.items if i.undecided),
            "review": sum(1 for i in self.items if i.review),
            "skipped_discarded": self.skipped_discarded,
            "skipped_undecided": self.skipped_undecided,
            "extras": len(self.extras),
            "bytes_to_copy": self.bytes_to_copy,
            "free_bytes": self.free_bytes,
            "enough_space": self.free_bytes is None or self.free_bytes > self.bytes_to_copy,
        }


def _free_space(dest: Path) -> int | None:
    p = dest
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def build_plan(
    conn: sqlite3.Connection,
    dest: str | os.PathLike,
    folder_template: str | None = None,
    name_template: str | None = None,
    skip_undecided: bool = False,
) -> Plan:
    """What a run would do. Reads the catalog and looks at the disks; writes nothing."""
    from .duplicates import find_duplicates

    dest = Path(dest).expanduser()
    if dest.exists() and not dest.is_dir():
        raise OrganizeError(f"not a folder: {dest}")
    saved_folder, saved_name = templates(conn)
    folder_tpl = saved_folder if folder_template is None else folder_template
    name_tpl = saved_name if name_template is None else name_template
    validate_template(folder_tpl, folder=True)
    validate_template(name_tpl, folder=False)
    dest_abs = dest.resolve() if dest.exists() else dest.absolute()

    mounts = volume_mounts(conn)
    rows: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT f.*, v.name AS volume FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.missing = 0 ORDER BY f.id"
    ):
        rows[r["sha256"]].append(r)
    decisions = db.decisions(conn)
    cats = {r["sha256"]: (r["category"], r["review"]) for r in conn.execute(
        "SELECT sha256, category, review FROM book_categories")}
    undecided = {c.sha256 for g in find_duplicates(conn) if g.status == "pending" for c in g.contents}

    lib = library_id(dest_abs) if dest_abs.is_dir() else None
    recorded: dict[str, sqlite3.Row] = {}
    if lib:
        recorded = {r["sha256"]: r for r in conn.execute(
            "SELECT * FROM library_copies WHERE library = ?", (lib,))}

    plan = Plan(str(dest_abs), lib, folder_tpl, name_tpl, [], free_bytes=_free_space(dest_abs))
    wanted: list[tuple[PlanItem, str]] = []  # item, base target
    for sha, copies in rows.items():
        if decisions.get(sha) == "discard":
            plan.skipped_discarded += 1
            continue
        if sha in undecided and skip_undecided:
            plan.skipped_undecided += 1
            continue
        meta = sorted(copies, key=lambda r: (r["meta_source"] != "embedded", r["id"]))[0]
        category, review = cats.get(sha, (None, 0))
        values = book_fields(meta, category)
        base = target_path(folder_tpl, name_tpl, values)
        # read from a connected copy outside the library, with the expected size
        source = None
        for r in sorted(copies, key=lambda r: (r["meta_source"] != "embedded", r["id"])):
            p = _abs(mounts, r)
            if p is None or _under(p, dest_abs):
                continue
            try:
                if p.stat().st_size == r["size"]:
                    source = (r, p)
                    break
            except OSError:
                continue
        r = source[0] if source else meta
        item = PlanItem(
            sha256=sha, size=meta["size"], title=values["title"],
            authors=meta["authors"] or "", category=category or "",
            target=base, action="copy", source_id=r["id"], source=f"{r['volume']}:/{r['rel_path']}",
            source_path=str(source[1]) if source else None,
            undecided=sha in undecided, review=bool(review),
        )
        wanted.append((item, base))

    # Names are given out in a stable order; books already in the library at
    # their name keep it, so a re-run never shuffles the (2), (3) suffixes.
    taken: dict[str, str] = {}  # casefolded path -> sha

    def is_ours(rel: str, sha: str) -> bool:
        rec = recorded.get(sha)
        return bool(rec) and rec["rel_path"].casefold() == rel.casefold()

    in_plan = {item.sha256 for item, _ in wanted}
    recorded_at = {rec["rel_path"].casefold(): other for other, rec in recorded.items()}

    def free_on_disk(rel: str, sha: str) -> bool:
        p = dest_abs / Path(*rel.split("/"))
        if not p.exists():
            return True
        # ours already, or one of our copies that this run renames away
        return recorded_at.get(rel.casefold()) in in_plan

    order = sorted(wanted, key=lambda x: (not is_ours(x[1], x[0].sha256), x[1].casefold(), x[0].sha256))
    for item, base in order:
        n, rel = 1, base
        while True:
            key = rel.casefold()
            if key not in taken:
                p = dest_abs / Path(*rel.split("/"))
                if free_on_disk(rel, item.sha256):
                    break
                # a file we did not record: the same book (adopt) or another file
                try:
                    same_size = p.is_file() and p.stat().st_size == item.size
                except OSError:
                    same_size = False
                if same_size and item.sha256 not in recorded:
                    item.action = "adopt"
                    break
            n += 1
            rel = with_suffix_number(base, n)
        if n > 1:
            item.notes.append("another file has the same name: numbered")
        taken[rel.casefold()] = item.sha256
        item.target = rel
        rec = recorded.get(item.sha256)
        if item.action == "adopt":
            item.notes.append("a file of the same size is already there: it is checked and kept if identical")
        elif rec:
            cur = dest_abs / Path(*rec["rel_path"].split("/"))
            try:
                there = cur.stat().st_size == rec["size"]
            except OSError:
                there = False
            if there and rec["rel_path"] == rel:
                item.action = "present"
            elif there:
                item.action, item.current = "rename", rec["rel_path"]
            else:
                item.notes.append("was copied before but is no longer in the library")
        if item.action == "copy" and not item.source_path:
            item.action = "unavailable"
            item.notes.append("no copy is reachable now: connect its drive")
        plan.items.append(item)
    for sha, rec in recorded.items():
        if sha not in in_plan and (dest_abs / Path(*rec["rel_path"].split("/"))).is_file():
            plan.extras.append(rec["rel_path"])
    plan.extras.sort(key=str.casefold)
    plan.items.sort(key=lambda i: i.target.casefold())
    return plan


# ------------------------------------------------------------------ run


def _hash_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def _copy_verified(src: Path, dst: Path, expected: str) -> None:
    """Copy src to dst through a temporary file, checking both hashes."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while block := fi.read(1024 * 1024):
                h.update(block)
                fo.write(block)
            fo.flush()
            os.fsync(fo.fileno())
        if h.hexdigest() != expected:
            raise OrganizeError("the source changed since it was scanned (rescan its drive)")
        if _hash_file(tmp) != expected:
            raise OrganizeError("the copy does not match the original (disk error?)")
        try:
            shutil.copystat(src, tmp)
        except OSError:
            pass
        if dst.exists():
            raise OrganizeError("a file appeared at the destination meanwhile")
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()


def _record(conn, lib: str, run_id: int, action: str, item: PlanItem, src: str | None) -> None:
    now = db.now_iso()
    conn.execute(
        "INSERT INTO library_copies (library, sha256, rel_path, size, copied_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(library, sha256) DO UPDATE SET rel_path = excluded.rel_path, size = excluded.size, "
        "copied_at = excluded.copied_at",
        (lib, item.sha256, item.target, item.size, now),
    )
    conn.execute(
        "INSERT INTO organize_log (run_id, action, sha256, src, dst, done_at) VALUES (?, ?, ?, ?, ?, ?)",
        (run_id, action, item.sha256, src, item.target, now),
    )
    conn.commit()


def run_plan(
    conn: sqlite3.Connection,
    plan: Plan,
    progress: Callable[[str, str], None] | None = None,
) -> dict:
    """Carry out a plan: renames inside the library first, then copies."""
    progress = progress or (lambda e, i: None)
    dest = Path(plan.dest)
    if not plan.summary()["enough_space"]:
        raise OrganizeError(
            f"not enough free space in {dest}: {plan.bytes_to_copy} bytes to copy, {plan.free_bytes} free")
    dest.mkdir(parents=True, exist_ok=True)
    lib = _create_library(dest)
    if plan.library and plan.library != lib:
        raise OrganizeError("the library folder changed since the preview; preview again")
    cur = conn.execute(
        "INSERT INTO organize_runs (library, dest, folder_template, name_template, started_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (lib, str(dest), plan.folder_template, plan.name_template, db.now_iso()),
    )
    run_id = cur.lastrowid
    conn.commit()
    counts = {"copied": 0, "renamed": 0, "adopted": 0, "present": 0, "unavailable": 0, "failed": 0}
    errors: list[tuple[str, str]] = []

    def abs_(rel: str) -> Path:
        return dest / Path(*rel.split("/"))

    # 1. renames, in two steps so that two books can swap names
    renames = [i for i in plan.items if i.action == "rename"]
    staged: list[tuple[PlanItem, Path]] = []
    for item in renames:
        tmp = abs_(item.current).with_name(abs_(item.current).name + f".renaming-{run_id}")
        try:
            os.replace(abs_(item.current), tmp)
            staged.append((item, tmp))
        except OSError as exc:
            counts["failed"] += 1
            errors.append((item.current, f"cannot rename: {exc.strerror or exc}"))
    for item, tmp in staged:
        dst = abs_(item.target)
        try:
            if dst.exists():
                raise OrganizeError("a file with the new name already exists")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dst)
            _remove_empty_dirs(abs_(item.current).parent, dest)
            _record(conn, lib, run_id, "rename", item, item.current)
            counts["renamed"] += 1
            progress("renamed", item.target)
        except (OSError, OrganizeError) as exc:
            os.replace(tmp, abs_(item.current))
            counts["failed"] += 1
            errors.append((item.current, f"cannot rename: {getattr(exc, 'strerror', None) or exc}"))
            progress("error", item.current)

    # 2. copies (and files already there that may be the same book)
    taken = {i.target.casefold() for i in plan.items}
    for item in plan.items:
        if item.action in ("present", "rename"):
            if item.action == "present":
                counts["present"] += 1
                progress("present", item.target)
            continue
        if item.action == "unavailable":
            counts["unavailable"] += 1
            progress("unavailable", item.title)
            continue
        try:
            if item.action == "adopt":
                if _hash_file(abs_(item.target)) == item.sha256:
                    _record(conn, lib, run_id, "adopt", item, None)
                    counts["adopted"] += 1
                    progress("adopted", item.target)
                    continue
                n, base = 2, item.target
                while (abs_(with_suffix_number(base, n)).exists()
                       or with_suffix_number(base, n).casefold() in taken):
                    n += 1
                item.target = with_suffix_number(base, n)
                taken.add(item.target.casefold())
            src = Path(item.source_path)
            if abs_(item.target).exists():
                raise OrganizeError("a file with this name appeared in the library meanwhile")
            _copy_verified(src, abs_(item.target), item.sha256)
            _record(conn, lib, run_id, "copy", item, item.source)
            counts["copied"] += 1
            progress("copied", item.target)
        except (OSError, OrganizeError) as exc:
            counts["failed"] += 1
            errors.append((item.source or item.target, str(getattr(exc, "strerror", None) or exc)))
            progress("error", item.source or item.target)

    conn.execute(
        "UPDATE organize_runs SET finished_at = ?, copied = ?, renamed = ?, failed = ? WHERE id = ?",
        (db.now_iso(), counts["copied"] + counts["adopted"], counts["renamed"], counts["failed"], run_id),
    )
    conn.commit()
    report = deletable(conn, dest)
    report_file = write_report(report, dest)
    return {
        "run_id": run_id, "dest": str(dest), **counts, "errors": errors[:100],
        "deletable": report["count"], "deletable_bytes": report["bytes"],
        "report_file": str(report_file),
    }


def _remove_empty_dirs(folder: Path, root: Path) -> None:
    root = root.resolve()
    folder = folder.resolve()
    while folder != root and _under(folder, root):
        try:
            folder.rmdir()  # only succeeds when empty
        except OSError:
            return
        folder = folder.parent


# ------------------------------------------------------------------ history and undo


def history(conn: sqlite3.Connection, dest: str | os.PathLike) -> list[dict]:
    lib = library_id(Path(dest).expanduser())
    if not lib:
        return []
    return [dict(r) for r in conn.execute(
        "SELECT * FROM organize_runs WHERE library = ? ORDER BY id DESC", (lib,))]


def undo_run(
    conn: sqlite3.Connection,
    dest: str | os.PathLike,
    run_id: int | None = None,
    progress: Callable[[str, str], None] | None = None,
) -> dict:
    """Undo a run (the latest one by default): delete the copies it made, after
    checking they are still the same file, and put renamed books back.

    Only files inside the library are touched."""
    progress = progress or (lambda e, i: None)
    dest = Path(dest).expanduser()
    lib = library_id(dest)
    if not lib:
        raise OrganizeError(f"{dest} is not a library made by Ebook Manager")
    if run_id is None:
        row = conn.execute(
            "SELECT id FROM organize_runs WHERE library = ? AND undone_at IS NULL ORDER BY id DESC LIMIT 1",
            (lib,)).fetchone()
        if not row:
            raise OrganizeError("nothing to undo")
        run_id = row["id"]
    run = conn.execute("SELECT * FROM organize_runs WHERE id = ? AND library = ?", (run_id, lib)).fetchone()
    if not run:
        raise OrganizeError(f"run {run_id} is not a run of this library")
    if run["undone_at"]:
        raise OrganizeError(f"run {run_id} was already undone")
    later = conn.execute(
        "SELECT COUNT(*) FROM organize_runs WHERE library = ? AND id > ? AND undone_at IS NULL",
        (lib, run_id)).fetchone()[0]
    if later:
        raise OrganizeError("undo the later runs first (newest first)")

    counts = {"removed": 0, "restored": 0, "kept": 0, "skipped": 0}
    notes: list[tuple[str, str]] = []
    entries = conn.execute(
        "SELECT * FROM organize_log WHERE run_id = ? ORDER BY id DESC", (run_id,)).fetchall()
    for e in entries:
        p = dest / Path(*e["dst"].split("/"))
        rec = conn.execute("SELECT * FROM library_copies WHERE library = ? AND sha256 = ?",
                           (lib, e["sha256"])).fetchone()
        if e["action"] == "adopt":  # the file was already there: just forget it
            conn.execute("DELETE FROM library_copies WHERE library = ? AND sha256 = ?", (lib, e["sha256"]))
            counts["kept"] += 1
            continue
        if not p.is_file():
            counts["skipped"] += 1
            notes.append((e["dst"], "not in the library any more"))
            continue
        if e["action"] == "copy":
            if _hash_file(p) != e["sha256"]:
                counts["skipped"] += 1
                notes.append((e["dst"], "changed since it was copied: left in place"))
                continue
            p.unlink()
            _remove_empty_dirs(p.parent, dest)
            if rec and rec["rel_path"] == e["dst"]:
                conn.execute("DELETE FROM library_copies WHERE library = ? AND sha256 = ?", (lib, e["sha256"]))
            counts["removed"] += 1
            progress("removed", e["dst"])
        else:  # rename: put it back
            old = dest / Path(*e["src"].split("/"))
            if old.exists():
                counts["skipped"] += 1
                notes.append((e["dst"], f"cannot go back to {e['src']}: a file is there"))
                continue
            old.parent.mkdir(parents=True, exist_ok=True)
            os.replace(p, old)
            _remove_empty_dirs(p.parent, dest)
            conn.execute("UPDATE library_copies SET rel_path = ? WHERE library = ? AND sha256 = ?",
                         (e["src"], lib, e["sha256"]))
            counts["restored"] += 1
            progress("restored", e["src"])
    conn.execute("UPDATE organize_runs SET undone_at = ? WHERE id = ?", (db.now_iso(), run_id))
    conn.commit()
    return {"run_id": run_id, **counts, "notes": notes[:100]}


# ------------------------------------------------------------------ report


def deletable(conn: sqlite3.Connection, dest: str | os.PathLike) -> dict:
    """Files outside the library that could be deleted: the library holds an
    identical copy, or the version you kept of that book. Never deletes."""
    from .duplicates import find_duplicates

    dest = Path(dest).expanduser()
    lib = library_id(dest)
    out = {"dest": str(dest), "library": lib, "count": 0, "bytes": 0, "files": [], "not_in_library": 0}
    if not lib:
        return out
    in_lib: dict[str, str] = {}
    for r in conn.execute("SELECT * FROM library_copies WHERE library = ?", (lib,)):
        p = dest / Path(*r["rel_path"].split("/"))
        try:
            if p.stat().st_size == r["size"]:
                in_lib[r["sha256"]] = r["rel_path"]
        except OSError:
            pass
    kept_for: dict[str, list[str]] = {}
    decisions = db.decisions(conn)
    for g in find_duplicates(conn):
        kept = [c.sha256 for c in g.contents if c.sha256 in in_lib and decisions.get(c.sha256) == "keep"]
        for c in g.contents:
            if decisions.get(c.sha256) == "discard" and kept:
                kept_for[c.sha256] = kept
    mounts = volume_mounts(conn)
    files = []
    outside: set[str] = set()
    for r in conn.execute(
        "SELECT f.*, v.name AS volume FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.missing = 0 ORDER BY v.name, f.rel_path"
    ):
        p = _abs(mounts, r)
        if p is not None and _under(p, dest):
            continue  # the library itself
        outside.add(r["sha256"])
        if r["sha256"] in in_lib:
            reason, lib_file = "identical copy in the library", in_lib[r["sha256"]]
        elif r["sha256"] in kept_for:
            reason, lib_file = "version you discarded; the kept version is in the library", in_lib[kept_for[r["sha256"]][0]]
        else:
            continue
        files.append({
            "id": r["id"], "volume": r["volume"], "rel_path": r["rel_path"],
            "full_path": str(p) if p else None, "connected": p is not None,
            "size": r["size"], "title": r["title"] or r["filename"],
            "reason": reason, "library_file": lib_file,
        })
    out["files"] = files
    out["count"] = len(files)
    out["bytes"] = sum(f["size"] for f in files)
    out["not_in_library"] = sum(
        1 for sha in outside if sha not in in_lib and sha not in kept_for and decisions.get(sha) != "discard")
    return out


REPORT_COLUMNS = ("drive", "path", "full_path", "size", "title", "reason", "library_file")


def write_report(report: dict, dest: Path, path: Path | None = None) -> Path:
    if path is None:
        stamp = db.now_iso().replace(":", "").replace("-", "")[:15]
        path = dest / META_DIR / f"deletable-{stamp}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:  # BOM: Excel reads accents right
        w = csv.writer(fh)
        w.writerow(REPORT_COLUMNS)
        for f in report["files"]:
            w.writerow([f["volume"], f["rel_path"], f["full_path"] or "", f["size"], f["title"],
                        f["reason"], f["library_file"]])
    return path


def preview_names(conn: sqlite3.Connection, folder_tpl: str, name_tpl: str, limit: int = 8) -> list[dict]:
    """A few books with their current name and the one the templates give them."""
    validate_template(folder_tpl, folder=True)
    validate_template(name_tpl, folder=False)
    rows = conn.execute(
        "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.missing = 0 "
        "GROUP BY f.sha256 ORDER BY (f.meta_source = 'embedded') DESC, (f.year IS NOT NULL) DESC, "
        "(bc.category IS NOT NULL) DESC, f.id LIMIT ?", (limit,)
    ).fetchall()
    return [{
        "current": f"{r['volume']}:/{r['rel_path']}",
        "new": target_path(folder_tpl, name_tpl, book_fields(r, r["category"])),
    } for r in rows]
