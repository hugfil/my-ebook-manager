"""Repeated files inside the library folder: find them, and set aside the ones the
user does not want.

A library should hold one file per book, but it can end up with more: files put
there by hand or by an older version of the app, or two versions (EPUB and PDF)
copied before choosing between them. :func:`find_repeats` lists

* **identical files**: the same content (SHA-256) under two names or folders;
* **versions of one book**, matched as in :mod:`shelfwise.duplicates`, unless the
  user already chose to keep them all.

Nothing is decided here: the user picks the files to keep. The others are *set
aside*: moved to ``.shelfwise/removed`` inside the library, as a run that undo
puts back. Before that every file of the group is read again, so a file is never
set aside because of a copy that is damaged or gone. Only :func:`purge`, a
separate step, deletes them.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable

from . import db
from .duplicates import Content, DuplicateGroup, find_duplicates, suggest
from .metadata import DEFAULT_EXTENSIONS
from .organize import (
    _NUMBERED_RE,
    META_DIR,
    CatalogSync,
    OrganizeError,
    _hash_file,
    _remove_empty_dirs,
    _under,
    library_id,
    templates,
    with_suffix_number,
)

REMOVED_DIR = f"{META_DIR}/removed"
_KEPT = "library_repeats_kept"  # setting: {library id: [keys of groups to leave as they are]}
_EXTENSIONS = {"." + e.lower().lstrip(".") for e in DEFAULT_EXTENSIONS}
_hashes: dict[tuple[str, int, int], str] = {}  # (path, size, mtime) -> sha, while the app runs

Progress = Callable[[str, str], None]


def _abs(root: Path, rel: str) -> Path:
    return root / Path(*rel.split("/"))


def _open_library(dest: str) -> tuple[Path, str]:
    if not dest:
        raise OrganizeError("there is no library folder yet: copy books to one first")
    root = Path(dest)
    lib = library_id(root)
    if not lib:
        raise OrganizeError(f"the library folder {dest} cannot be reached now: connect its drive")
    return root, lib


def library_file(dest: str, rel: str) -> Path:
    """The full path of an ebook in the library; refuses anything else."""
    root, _ = _open_library(dest)
    path = _abs(root, rel)
    parts = Path(rel).parts
    if (not parts or Path(rel).is_absolute() or ".." in parts or parts[0] == META_DIR
            or path.suffix.lower() not in _EXTENSIONS or not _under(path, root)):
        raise OrganizeError(f"not an ebook in the library: {rel}")
    if not path.is_file():
        raise OrganizeError(f"{rel} is not in the library any more")
    return path


def _hash(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _hashes:
        _hashes[key] = _hash_file(path)
    return _hashes[key]


def _ebooks(root: Path) -> dict[str, os.stat_result]:
    """The ebooks in the library now, by path inside it."""
    out = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            path = Path(folder) / name
            if name.startswith("._") or path.suffix.lower() not in _EXTENSIONS:
                continue
            try:
                out[path.relative_to(root).as_posix()] = path.stat()
            except OSError:
                continue
    return out


def _known_contents(conn: sqlite3.Connection, root: Path, lib: str) -> dict[str, tuple[int, float | None, str]]:
    """What the catalog says about files in the library: casefolded path -> size, mtime, sha."""
    known: dict[str, tuple[int, float | None, str]] = {}
    here = root.resolve()
    for vid, mount, _ in CatalogSync(conn).places:
        try:
            prefix = here.relative_to(mount).as_posix()
        except ValueError:
            continue
        prefix = "" if prefix == "." else prefix + "/"
        for r in conn.execute("SELECT rel_path, size, mtime, sha256 FROM files WHERE volume_id = ? AND missing = 0", (vid,)):
            if r["rel_path"].casefold().startswith(prefix.casefold()):
                known[r["rel_path"][len(prefix):].casefold()] = (r["size"], r["mtime"], r["sha256"])
    for r in conn.execute("SELECT rel_path, size, sha256 FROM library_copies WHERE library = ?", (lib,)):
        known.setdefault(r["rel_path"].casefold(), (r["size"], None, r["sha256"]))
    return known


def _kept_keys(conn: sqlite3.Connection) -> dict[str, list[str]]:
    try:
        kept = json.loads(db.get_setting(conn, _KEPT) or "{}")
    except ValueError:
        kept = {}
    return kept if isinstance(kept, dict) else {}


def find_repeats(conn: sqlite3.Connection, dest: str, progress: Progress | None = None) -> dict:
    """The books that are in the library folder more than once. Changes nothing.

    A file is read only when the catalog does not say what it is and its size is
    that of another book, so checking a large library is quick.
    """
    progress = progress or (lambda e, i: None)
    if not dest:
        return {"dest": "", "reachable": False, "groups": [], "files": 0, "unknown": 0, "aside": _aside(conn, None, None)}
    root, lib = Path(dest), library_id(Path(dest))
    if not lib:
        return {"dest": dest, "reachable": False, "groups": [], "files": 0, "unknown": 0, "aside": _aside(conn, None, None)}
    files = _ebooks(root)
    known = _known_contents(conn, root, lib)
    in_catalog = {r[0]: r[1] for r in conn.execute("SELECT DISTINCT sha256, size FROM files")}
    catalog_sizes = set(in_catalog.values())
    sizes = Counter(st.st_size for st in files.values())
    paths: dict[str, list[str]] = defaultdict(list)  # sha -> its files in the library
    unknown = 0
    for rel, st in files.items():
        size, mtime, sha = known.get(rel.casefold(), (-1, None, None))
        if size != st.st_size or (mtime is not None and abs(mtime - st.st_mtime) > 2):
            sha = None
            if sizes[st.st_size] > 1 or st.st_size in catalog_sizes:
                progress("checked", rel)
                try:
                    sha = _hash(_abs(root, rel))
                except OSError:
                    pass
        if sha not in in_catalog:
            unknown += 1
        if sha:
            paths[sha].append(rel)

    recorded = {r["sha256"]: r["rel_path"] for r in conn.execute(
        "SELECT sha256, rel_path FROM library_copies WHERE library = ?", (lib,))}
    kept_keys = set(_kept_keys(conn).get(lib, []))
    groups, grouped = [], set()
    for g in find_duplicates(conn, include=set(paths)):
        here = [c for c in g.contents if c.sha256 in paths]
        if here:
            grouped.update(c.sha256 for c in here)
            groups.append(_group(here, paths, files, recorded, kept_keys))
    decisions = db.decisions(conn)
    for sha, rels in paths.items():
        if sha not in grouped and len(rels) > 1:  # in the catalog only once, or not at all
            rows = conn.execute("SELECT * FROM files WHERE sha256 = ? ORDER BY missing, id", (sha,)).fetchall()
            groups.append(_group([Content(sha, rows, decisions.get(sha))], paths, files, recorded, kept_keys))
    groups = sorted((g for g in groups if g), key=lambda g: g["title"].casefold())
    return {"dest": dest, "reachable": True, "groups": groups, "files": len(files), "unknown": unknown,
            "aside": _aside(conn, root, lib)}


def _group(contents: list[Content], paths: dict[str, list[str]], files: dict[str, os.stat_result],
           recorded: dict[str, str], kept_keys: set[str]) -> dict | None:
    """One book for the page; None when it is there once, or as often as the user wants."""
    entries = sorted((c.sha256, rel) for c in contents for rel in paths[c.sha256])
    if len(entries) < 2:
        return None
    key = hashlib.sha256("\n".join(f"{s} {r}" for s, r in entries).encode("utf-8")).hexdigest()[:16]
    repeated = len(entries) > len(contents)
    if key not in kept_keys and not repeated and all(c.decision == "keep" for c in contents):
        return None  # "Keep all" in Duplicates

    def best_path(sha: str) -> str:
        """Of identical files: the one Shelfwise put there, then one without a "(2)"."""
        mine = recorded.get(sha, "").casefold()
        return min(paths[sha], key=lambda p: (p.casefold() != mine, bool(_NUMBERED_RE.search(p)), len(p), p))

    pick = suggest(DuplicateGroup(contents))
    wanted = [c.sha256 for c in contents if c.decision == "keep"]
    why = ["the version you kept in Duplicates"] if wanted else []
    if not wanted and len(contents) == 1:
        wanted = [contents[0].sha256]
    elif not wanted and pick:
        wanted, why = [pick[0]], pick[1]
    if repeated and any(recorded.get(s) == best_path(s) and len(paths[s]) > 1 for s in wanted):
        why = [*why, "the file Shelfwise put there itself"]
    suggested = {best_path(sha) for sha in wanted}
    main = next((c for c in contents if c.sha256 in wanted), contents[0])
    best = main.best if main.files else None
    order = {c.sha256: i for i, c in enumerate(contents)}
    entries.sort(key=lambda e: (e[1] not in suggested, order[e[0]], e[1].casefold()))
    return {
        "key": key,
        "sha256": main.sha256,
        "title": (best["title"] if best else None) or Path(best_path(main.sha256)).stem,
        "authors": (best["authors"] if best else None) or "",
        "versions": len(contents),
        "repeated": repeated,
        "kept": key in kept_keys,
        "why": why if suggested else [],
        "files": [{"path": rel, "sha256": sha, "size": files[rel].st_size, "mtime": files[rel].st_mtime,
                   "format": Path(rel).suffix.lstrip(".").lower(), "version": order[sha] + 1,
                   "suggested": rel in suggested} for sha, rel in entries],
    }


def keep_all(conn: sqlite3.Connection, dest: str, key: str, shas: list[str], again: bool = False) -> None:
    """Leave a group as it is, or (``again``) list it to decide once more.

    With several versions this is also the choice "Keep all" of Duplicates."""
    _, lib = _open_library(dest)
    if not key or not shas:
        raise OrganizeError("no book given")
    kept = _kept_keys(conn)
    keys = [k for k in kept.get(lib, []) if k != key]
    kept[lib] = keys if again else keys + [key]
    db.set_setting(conn, _KEPT, json.dumps(kept))
    shas = sorted(set(shas))
    if len(shas) > 1:
        if again:
            db.clear_decisions(conn, shas)
        else:
            db.set_decisions(conn, shas, [])


# ------------------------------------------------------------------ setting aside


def set_aside(conn: sqlite3.Connection, dest: str, choices: list[dict], progress: Progress | None = None) -> dict:
    """Move the files the user did not keep to ``.shelfwise/removed``, as one run.

    Each choice is ``{"keep": [file...], "remove": [file...]}`` for one book, a file
    being ``{"path", "sha256"}`` as :func:`find_repeats` gave them. A book with a
    file that is gone or has other content by now is left as it is. A version that
    leaves the library is marked *discard*, so the next copy does not bring it back.
    """
    progress = progress or (lambda e, i: None)
    root, lib = _open_library(dest)
    sync = CatalogSync(conn)
    counts = {"dest": str(root), "run_id": None, "removed": 0, "bytes": 0, "books": 0, "failed": 0, "errors": []}
    for choice in choices:
        try:
            keep, remove = ([(str(f["path"]), str(f["sha256"])) for f in choice[k]] for k in ("keep", "remove"))
        except (KeyError, TypeError):
            raise OrganizeError("the choice cannot be read; check the library again")
        if not remove:
            continue
        name = remove[0][0]
        try:
            if not keep:
                raise OrganizeError("choose at least one file to keep")
            found: dict[str, Path] = {}
            for rel, sha in keep + remove:
                path = library_file(dest, rel)
                if any(os.path.samefile(path, p) for p in found.values()):
                    raise OrganizeError(f"{rel} is in the choice twice")
                progress("checked", rel)
                if _hash_file(path) != sha:
                    raise OrganizeError(f"{rel} changed since the library was checked: check again")
                found[rel] = path
            if counts["run_id"] is None:
                counts["run_id"] = _new_run(conn, root, lib)
            kept_at = {sha: rel for rel, sha in reversed(keep)}
            leaving = {sha for _, sha in remove} - set(kept_at)
            before = db.decisions(conn)
            for rel, sha in remove:
                counts["bytes"] += _move_aside(conn, root, lib, counts["run_id"], rel, sha, kept_at.get(sha),
                                               before.get(sha), sync)
                if sha in leaving:
                    db.set_decisions(conn, sorted(kept_at), [sha])
                counts["removed"] += 1
                progress("set aside", rel)
            counts["books"] += 1
        except (OSError, OrganizeError) as exc:
            counts["failed"] += 1
            counts["errors"].append((name, str(getattr(exc, "strerror", None) or exc)))
    if counts["run_id"] is not None:
        if counts["removed"]:
            conn.execute("UPDATE organize_runs SET finished_at = ?, failed = ? WHERE id = ?",
                         (db.now_iso(), counts["failed"], counts["run_id"]))
        else:
            conn.execute("DELETE FROM organize_runs WHERE id = ?", (counts["run_id"],))
            counts["run_id"] = None
        conn.commit()
    return counts


def _new_run(conn: sqlite3.Connection, root: Path, lib: str) -> int:
    # the templates are those of the run before: this one names nothing
    last = conn.execute("SELECT folder_template, name_template, name_style FROM organize_runs "
                        "WHERE library = ? ORDER BY id DESC LIMIT 1", (lib,)).fetchone()
    layout = tuple(last) if last else (*templates(conn), None)
    run_id = conn.execute(
        "INSERT INTO organize_runs (library, dest, folder_template, name_template, name_style, started_at) "
        "VALUES (?, ?, ?, ?, ?, ?)", (lib, str(root), *layout, db.now_iso())).lastrowid
    conn.commit()
    return run_id


def _move_aside(conn: sqlite3.Connection, root: Path, lib: str, run_id: int, rel: str, sha: str,
                kept_at: str | None, old_decision: str | None, sync: CatalogSync) -> int:
    src = _abs(root, rel)
    # only the file's name, so the path stays short enough for Windows
    base = f"{REMOVED_DIR}/{run_id}/{src.name}"
    n, dst_rel = 1, base
    while _abs(root, dst_rel).exists():
        n += 1
        dst_rel = with_suffix_number(base, n)
    dst = _abs(root, dst_rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    rec = conn.execute("SELECT * FROM library_copies WHERE library = ? AND sha256 = ?", (lib, sha)).fetchone()
    ours = rec is not None and rec["rel_path"].casefold() == rel.casefold()
    # logged first, so a file is never moved without a trace
    log_id = conn.execute(
        "INSERT INTO library_removed (run_id, sha256, size, src, dst, copied_at, discarded, old_decision) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, sha, size, rel, dst_rel, rec["copied_at"] if ours else None, kept_at is None, old_decision)).lastrowid
    conn.commit()
    try:
        os.replace(src, dst)
    except OSError:
        conn.execute("DELETE FROM library_removed WHERE id = ?", (log_id,))
        conn.commit()
        _remove_empty_dirs(dst.parent, root / META_DIR)
        raise
    if ours and kept_at is not None:  # the identical file that stays is the library's copy now
        conn.execute("UPDATE library_copies SET rel_path = ? WHERE library = ? AND sha256 = ?", (kept_at, lib, sha))
    elif ours:
        conn.execute("DELETE FROM library_copies WHERE library = ? AND sha256 = ?", (lib, sha))
    sync.set_aside(src, sha)
    conn.commit()
    _remove_empty_dirs(src.parent, root)
    return size


def put_back(conn: sqlite3.Connection, root: Path, lib: str, run_id: int, sync: CatalogSync,
             counts: dict, notes: list, progress: Progress) -> None:
    """The part of undoing a run that returns the files it set aside."""
    for r in conn.execute("SELECT * FROM library_removed WHERE run_id = ? AND restored_at IS NULL ORDER BY id DESC",
                          (run_id,)).fetchall():
        now, old = _abs(root, r["dst"]), _abs(root, r["src"])
        problem = ("deleted for good" if r["purged_at"] else "not in the set-aside folder any more" if not now.is_file()
                   else "cannot be put back: a file is there" if old.exists() else None)
        if problem:
            counts["skipped"] += 1
            notes.append((r["src"], problem))
            continue
        old.parent.mkdir(parents=True, exist_ok=True)
        os.replace(now, old)
        _remove_empty_dirs(now.parent, root / META_DIR)
        if r["copied_at"]:
            conn.execute(
                "INSERT INTO library_copies (library, sha256, rel_path, size, copied_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(library, sha256) DO UPDATE SET rel_path = excluded.rel_path",
                (lib, r["sha256"], r["src"], r["size"], r["copied_at"]))
        if r["discarded"] and db.decisions(conn).get(r["sha256"]) == "discard":
            if r["old_decision"]:
                conn.execute("UPDATE decisions SET decision = ? WHERE sha256 = ?", (r["old_decision"], r["sha256"]))
            else:
                conn.execute("DELETE FROM decisions WHERE sha256 = ?", (r["sha256"],))
        sync.put_back(old, r["sha256"])
        conn.execute("UPDATE library_removed SET restored_at = ? WHERE id = ?", (db.now_iso(), r["id"]))
        conn.commit()
        counts["restored"] += 1
        progress("restored", r["src"])


_ASIDE = ("SELECT x.* FROM library_removed x JOIN organize_runs r ON r.id = x.run_id "
          "WHERE r.library = ? AND x.restored_at IS NULL AND x.purged_at IS NULL ORDER BY x.id")


def _aside(conn: sqlite3.Connection, root: Path | None, lib: str | None) -> dict:
    rows = [r for r in conn.execute(_ASIDE, (lib,)) if _abs(root, r["dst"]).is_file()] if root else []
    return {"count": len(rows), "bytes": sum(r["size"] for r in rows),
            "folder": str(_abs(root, REMOVED_DIR)) if root else ""}


def purge(conn: sqlite3.Connection, dest: str, progress: Progress | None = None) -> dict:
    """Delete for good the files that were set aside in this library, and nothing else."""
    progress = progress or (lambda e, i: None)
    root, lib = _open_library(dest)
    sync = CatalogSync(conn)
    out = {"deleted": 0, "bytes": 0, "failed": 0, "errors": []}
    for r in conn.execute(_ASIDE, (lib,)).fetchall():
        path = _abs(root, r["dst"])
        try:
            if path.is_file():
                path.unlink()
                out["deleted"] += 1
                out["bytes"] += r["size"]
        except OSError as exc:
            out["failed"] += 1
            out["errors"].append((r["src"], exc.strerror or str(exc)))
            continue
        _remove_empty_dirs(path.parent, root / META_DIR)
        sync.forget(_abs(root, r["src"]))
        conn.execute("UPDATE library_removed SET purged_at = ? WHERE id = ?", (db.now_iso(), r["id"]))
        conn.commit()
        progress("deleted", r["src"])
    return out
