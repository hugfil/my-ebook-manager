"""Local web UI: a small HTTP server on 127.0.0.1 serving a single page and a JSON API.

Standard library only. The server listens on this computer by default, checks the
Host header (against DNS rebinding) and requires a per-run token on every request
that changes something, so other web pages open in the browser cannot drive it.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
import os
import re
import secrets
import socket
import sqlite3
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, backup, bookinfo, calibre, covers, db
from . import categories as cats
from . import lists as rl
from . import phone
from . import organize as org
from . import repeats, titles, undo
from .duplicates import KINDS, DuplicateGroup, find_duplicates, group_of, join_books, keep_versions, separate, suggest
from .online import google_key_source, match_quality, problems, run_lookup, set_google_api_key
from .scanner import SCAN_CALIBRE, ScanError, includes_calibre, scan
from .volume import file_path, volume_mounts

WEB_DIR = Path(__file__).parent / "web"
# Bump together with API_LEVEL in web/app.js whenever the page needs new API data,
# so a page served by an old, still-running server can ask for a restart.
API_LEVEL = 26
STATIC = {
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
SORTS = {
    "title": "COALESCE(f.title, f.filename) COLLATE NOCASE",
    "authors": "COALESCE(f.authors, '~') COLLATE NOCASE",
    "format": "f.format",
    "size": "f.size",
    "year": "f.year",
    "volume": "v.name COLLATE NOCASE",
    "category": "COALESCE(bc.category, '~') COLLATE NOCASE",
    "path": "f.rel_path COLLATE NOCASE",
}

MAX_POST_BYTES = 16 * 1024 * 1024  # the UI sends small JSON bodies


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ data helpers


def file_dict(r: sqlite3.Row, mounts: dict | None = None) -> dict:
    """A file for the page; with ``mounts`` (volume_mounts) also its full path now."""
    keys = r.keys()
    d = {
        k: r[k]
        for k in (
            "id", "volume", "rel_path", "filename", "format", "size", "pages", "title",
            "authors", "isbn", "publisher", "year", "language", "meta_source", "missing",
            "sha256", "subjects", "category", "category_source", "category_detail", "category_review",
        )
        if k in keys
    }
    if mounts is not None:
        d["full_path"] = full_path(r, mounts)
    return d


def full_path(r: sqlite3.Row, mounts: dict) -> str | None:
    """None when the drive is not connected: under its old letter there may be another disk."""
    p = file_path(mounts, r)
    return str(p) if p else None


def group_dict(g) -> dict:
    pick = suggest(g)
    return {
        "suggested": pick[0] if pick else None,
        "suggested_why": pick[1] if pick else [],
        "key": g.key,
        "title": g.title,
        "status": g.status,
        "reasons": [k for k in KINDS if k in g.reasons],
        "fuzzy_score": g.score,
        "same_folder_formats": g.same_folder_formats,
        "versions": [
            {
                "sha256": c.sha256,
                "decision": c.decision,
                "best": file_dict(c.best),
                "files": [
                    {"id": f["id"], "volume": f["volume"], "rel_path": f["rel_path"]}
                    for f in c.files
                ],
            }
            for c in g.contents
        ],
    }


def summary(conn: sqlite3.Connection) -> dict:
    vols = [
        dict(r)
        for r in conn.execute(
            "SELECT v.id, v.name, v.volume_uuid, v.last_mount, v.last_scan_at, "
            "COUNT(f.id) AS files, COALESCE(SUM(CASE WHEN f.missing = 0 THEN f.size END), 0) AS bytes, "
            "COALESCE(SUM(f.missing), 0) AS missing "
            "FROM volumes v LEFT JOIN files f ON f.volume_id = v.id GROUP BY v.id ORDER BY v.name"
        )
    ]
    mounts = volume_mounts(conn)
    for v in vols:
        mount = mounts[v["id"]]
        v["online"] = mount is not None
        if mount:
            v["last_mount"] = str(mount)
        v["roots"] = [
            {"root": r["root"], "folder": str(mount / Path(*r["root"].split("/"))) if mount else None}
            for r in conn.execute(
                "SELECT root, MAX(started_at) s FROM scans WHERE volume_id = ? GROUP BY root ORDER BY root",
                (v["id"],),
            )
        ]
    tot = conn.execute(
        "SELECT COUNT(*) n, COUNT(DISTINCT sha256) u, COALESCE(SUM(size), 0) b "
        "FROM files WHERE missing = 0"
    ).fetchone()
    formats = [
        dict(r)
        for r in conn.execute(
            "SELECT format, COUNT(*) n FROM files WHERE missing = 0 GROUP BY format ORDER BY n DESC"
        )
    ]
    groups = find_duplicates(conn)
    pending = sum(1 for g in groups if g.status == "pending")
    # a "book" is a distinct content, except that the versions of one duplicate group count once
    books = tot["u"] - sum(len(g.contents) - 1 for g in groups)
    in_library = conn.execute(
        "SELECT COUNT(DISTINCT lc.sha256) FROM library_copies lc "
        "WHERE EXISTS (SELECT 1 FROM files f WHERE f.sha256 = lc.sha256 AND f.missing = 0)"
    ).fetchone()[0]
    return {
        "version": __version__,
        "api_level": API_LEVEL,
        "volumes": vols,
        "files": tot["n"],
        "distinct": tot["u"],
        "bytes": tot["b"],
        "formats": formats,
        "dupe_groups": len(groups),
        "dupe_pending": pending,
        "dupe_identical": sum(1 for g in groups if g.status == "identical"),
        "books": books,
        "in_library": in_library,
    }


def file_filter(q: dict) -> tuple[str, list]:
    """FROM/WHERE part of the Library query for these filters, and its parameters."""
    where = ["f.missing = ?"]
    params: list = [1 if q.get("missing") == "1" else 0]
    if q.get("volume"):
        where.append("v.name = ?")
        params.append(q["volume"])
    if q.get("format"):
        where.append("f.format = ?")
        params.append(q["format"])
    if q.get("copied") in ("1", "0"):  # already copied to a library folder by Consolidate, or not
        where.append(("" if q["copied"] == "1" else "NOT ") +
                     "EXISTS (SELECT 1 FROM library_copies lc WHERE lc.sha256 = f.sha256)")
    if q.get("category") == "__none__":
        where.append("bc.category IS NULL")
    elif q.get("category") == "__review__":
        where.append("bc.review = 1")
    elif q.get("category"):
        where.append("(bc.category = ? OR bc.category LIKE ? ESCAPE '\\')")
        params += [q["category"], cats._like_prefix(q["category"])]
    if q.get("q"):
        like = f"%{q['q']}%"
        where.append("(f.title LIKE ? OR f.authors LIKE ? OR f.filename LIKE ? OR f.isbn = ? OR f.publisher LIKE ?)")
        params += [like, like, like, q["q"].replace("-", ""), like]
    sql_where = " AND ".join(where)
    base = (
        "FROM files f JOIN volumes v ON v.id = f.volume_id "
        f"LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE {sql_where}"
    )
    return base, params


def list_files(conn: sqlite3.Connection, q: dict) -> dict:
    base, params = file_filter(q)
    order = SORTS.get(q.get("sort", "title"), SORTS["title"])
    direction = "DESC" if q.get("dir") == "desc" else "ASC"
    limit = max(1, min(int(q.get("limit", 100)), 1000))
    offset = max(0, int(q.get("offset", 0)))
    total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source, "
        f"bc.detail AS category_detail, bc.review AS category_review, "
        f"(SELECT COUNT(*) FROM files g WHERE g.sha256 = f.sha256 AND g.missing = 0) AS copies, "
        f"(SELECT MAX(lc.copied_at) FROM library_copies lc WHERE lc.sha256 = f.sha256) AS in_library "
        f"{base} ORDER BY {order} {direction}, f.id LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    items = []
    mounts = volume_mounts(conn)
    for r in rows:
        d = file_dict(r, mounts)
        d["copies"] = r["copies"]
        d["in_library"] = r["in_library"]
        items.append(d)
    return {"total": total, "offset": offset, "limit": limit, "items": items}


BOOK_SORTS = {
    "title": lambda d: (d["title"] or d["filename"] or "").casefold(),
    "authors": lambda d: (d["authors"] or "").casefold() or None,
    "format": lambda d: d["formats"][0] if d["formats"] else None,
    "size": lambda d: d["size"],
    "year": lambda d: str(d["year"]) if d["year"] else None,
    "volume": lambda d: d["volumes"][0].casefold() if d["volumes"] else None,
    "category": lambda d: (d["category"] or "").casefold() or None,
}


def book_groups(conn: sqlite3.Connection) -> tuple[dict[str, str], dict[str, DuplicateGroup]]:
    """Book key of every content that has other versions, and the groups by key.

    A book is one duplicate group with several versions, or one content on its own
    (byte-identical copies are one content already)."""
    key_of: dict[str, str] = {}
    by_key: dict[str, DuplicateGroup] = {}
    for g in find_duplicates(conn):
        if len(g.contents) > 1:
            by_key[g.key] = g
            for c in g.contents:
                key_of[c.sha256] = g.key
    return key_of, by_key


def list_books(conn: sqlite3.Connection, q: dict) -> dict:
    """The Library with one row per book: the versions of a duplicate group count once.

    The filters work on files, as in list_files; a book is shown when any of its files
    matches. Its row shows the version you kept, else the suggested one."""
    base, params = file_filter(q)
    rows = conn.execute(
        f"SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source, "
        f"bc.detail AS category_detail, bc.review AS category_review, "
        f"(SELECT MAX(lc.copied_at) FROM library_copies lc WHERE lc.sha256 = f.sha256) AS in_library "
        f"{base} ORDER BY f.id",
        params,
    ).fetchall()
    key_of, by_key = book_groups(conn)
    mounts = volume_mounts(conn)
    books: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        books.setdefault(key_of.get(r["sha256"], r["sha256"][:16]), []).append(r)
    items = []
    for key, rs in books.items():
        pick = None
        g = by_key.get(key)
        if g:
            want = [c.sha256 for c in g.contents if c.decision == "keep"]
            if not want:
                s = suggest(g)
                want = [s[0]] if s else []
            pick = next((r for sha in want for r in rs if r["sha256"] == sha), None)
        if pick is None:
            pick = sorted(rs, key=lambda r: (r["meta_source"] != "embedded", r["id"]))[0]
        d = file_dict(pick, mounts)
        d.update(
            key=key,
            formats=sorted({r["format"] for r in rs}),
            files=len(rs),
            versions=len({r["sha256"] for r in rs}),
            volumes=sorted({r["volume"] for r in rs}, key=str.casefold),
            in_library=max((r["in_library"] for r in rs if r["in_library"]), default=None),
            file_ids=[r["id"] for r in rs],
        )
        items.append(d)
    get = BOOK_SORTS.get(q.get("sort", "title"), BOOK_SORTS["title"])
    known = [d for d in items if get(d) is not None]
    known.sort(key=lambda d: (get(d), BOOK_SORTS["title"](d)), reverse=q.get("dir") == "desc")
    items = known + sorted((d for d in items if get(d) is None), key=BOOK_SORTS["title"])
    limit = max(1, min(int(q.get("limit", 100)), 1000))
    offset = max(0, int(q.get("offset", 0)))
    return {"total": len(items), "files": len(rows), "offset": offset, "limit": limit,
            "items": items[offset:offset + limit]}


def file_detail(conn: sqlite3.Connection, file_id: int) -> dict:
    r = conn.execute(
        "SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source, "
        "bc.detail AS category_detail, bc.review AS category_review, ol.status AS online_status, "
        "ol.provider AS online_provider, ol.query AS online_query, ol.data AS online_data FROM files f JOIN volumes v ON v.id = f.volume_id "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "LEFT JOIN online_lookups ol ON ol.sha256 = f.sha256 WHERE f.id = ?",
        (file_id,),
    ).fetchone()
    if not r:
        raise ApiError(404, "file not found")
    d = {k: r[k] for k in r.keys() if k not in ("online_data", "online_query")}
    d["online_subjects"] = []
    if r["online_status"] == "error":
        d["online_error"] = json.loads(r["online_data"] or "{}").get("error")
    if r["online_status"] == "found":
        data = json.loads(r["online_data"] or "{}")
        d["online_subjects"] = data.get("subjects", [])
        d["online_match"] = {
            "title": data.get("title"),
            "authors": data.get("authors") or [],
            "match": match_quality(r["title"], r["authors"], r["online_query"], data),
        }
    d["full_path"] = full_path(r, volume_mounts(conn))
    d["edited"] = bookinfo.edits(conn, [r["sha256"]]).get(r["sha256"])
    d["rejected"] = [c[0] for c in conn.execute(
        "SELECT category FROM category_rejections WHERE sha256 = ? ORDER BY category", (r["sha256"],))]
    d["filename_guess"] = bookinfo.filename_guess(r["rel_path"])
    d["copies"] = [
        {"id": c["id"], "volume": c["volume"], "rel_path": c["rel_path"]}
        for c in conn.execute(
            "SELECT f.id, v.name AS volume, f.rel_path FROM files f JOIN volumes v ON v.id = f.volume_id "
            "WHERE f.sha256 = ? AND f.id != ? AND f.missing = 0",
            (r["sha256"], r["id"]),
        )
    ]
    # the other versions of this book (files with different content in its duplicate group)
    key_of, by_key = book_groups(conn)
    g = by_key.get(key_of.get(r["sha256"], ""))
    d["decision"] = None
    d["versions"] = []
    if g:
        for c in g.contents:
            if c.sha256 == r["sha256"]:
                d["decision"] = c.decision
                continue
            d["versions"].append({
                "sha256": c.sha256, "format": c.best["format"], "decision": c.decision,
                "title": c.best["title"] or c.best["filename"], "size": c.best["size"],
                "files": [{"id": f["id"], "volume": f["volume"], "rel_path": f["rel_path"]} for f in c.files],
            })
    d["library_update"] = org.library_updates(
        conn, [r["sha256"], *(v["sha256"] for v in d["versions"])]).as_dict()
    return d


def _with_library(conn: sqlite3.Connection, shas: list[str], result: dict) -> dict:
    """The answer to an edit, plus the books whose copy in the library still has the old name or folder."""
    todo = org.library_updates(conn, shas)
    result["library_update"] = {**todo.as_dict(limit=0), "shas": [i.sha256 for i, _ in todo.items], "edited": shas}
    return result


def category_summary(conn: sqlite3.Connection) -> dict:
    by_source = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT bc.source, COUNT(DISTINCT bc.sha256) FROM book_categories bc "
            "JOIN files f ON f.sha256 = bc.sha256 AND f.missing = 0 GROUP BY bc.source"
        )
    }
    books = conn.execute("SELECT COUNT(DISTINCT sha256) FROM files WHERE missing = 0").fetchone()[0]
    from .online import pending_counts

    looked = conn.execute(
        "SELECT status, COUNT(*) FROM online_lookups GROUP BY status"
    ).fetchall()
    return {
        "categories": cats.list_categories(conn),
        "books": books,
        "uncategorized": books - sum(by_source.values()),
        "by_source": by_source,
        "review": conn.execute(
            "SELECT COUNT(DISTINCT bc.sha256) FROM book_categories bc "
            "JOIN files f ON f.sha256 = bc.sha256 AND f.missing = 0 WHERE bc.review = 1"
        ).fetchone()[0],
        "lookup": {
            "done": {r[0]: r[1] for r in looked},
            "pending": pending_counts(conn),
            "problems": {k: len(v) for k, v in problems(conn).items()},
            "google_key": google_key_source(conn),
        },
    }


def browse(path: str | None) -> dict:
    """List sub-folders so a folder to scan can be picked from the page."""
    roots: list[str] = []
    if sys.platform == "win32":
        roots = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    else:
        roots = ["/", str(Path.home())]
        for base in ("/Volumes", "/media", "/mnt", f"/media/{os.environ.get('USER', '')}", f"/run/media/{os.environ.get('USER', '')}"):
            if os.path.isdir(base):
                roots += [str(p) for p in sorted(Path(base).iterdir()) if p.is_dir()]
    if not path:
        return {"path": None, "parent": None, "dirs": [], "roots": list(dict.fromkeys(roots))}
    p = Path(path).expanduser()
    if not p.is_dir():
        raise ApiError(400, f"not a folder: {path}")
    p = p.resolve()
    try:
        dirs = sorted(
            (c.name for c in p.iterdir() if c.is_dir() and not c.name.startswith((".", "$"))),
            key=str.lower,
        )
    except OSError as exc:
        raise ApiError(400, f"cannot read {p}: {exc.strerror or exc}")
    parent = str(p.parent) if p.parent != p else None
    return {"path": str(p), "parent": parent, "dirs": dirs, "roots": list(dict.fromkeys(roots))}


def open_path(path: str, reveal: bool) -> None:
    if not os.path.exists(path):
        raise ApiError(404, "file is not reachable now (is the disk connected?)")
    if sys.platform == "win32":
        if reveal:
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path] if reveal else ["open", path])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent) if reveal else path])


# ------------------------------------------------------------------ scan jobs


@contextmanager
def db_connection(db_path: str | None):
    conn = db.connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


class JobStopped(Exception):
    """Raised inside a job when the user asked it to stop."""


STOPPED = {  # jobs that do all or nothing
    "backup": "no backup was made.",
    "restore": "nothing was replaced. Your catalog and lists are as they were.",
}


class Jobs:
    """One background job at a time (scan, auto-categorize, online lookup) with
    progress the page can poll. A job can be stopped between two files/books:
    what was saved so far is kept, and running it again finishes the work."""

    def __init__(self, db_path: str | None):
        self.db_path = db_path
        self.lock = threading.Lock()
        self.state: dict = {"running": False}
        self.changes = 0  # jobs started that can change titles, authors or categories
        self.stop_requested = threading.Event()
        self.done = threading.Event()
        self.done.set()

    def start(self, kind: str, label: str, fn, auto: bool = False) -> dict:
        """``auto``: nobody asked for it, so it gives way to a job somebody asks for."""
        with self.lock:
            gives_way = self.state.get("running") and self.state.get("auto") and not auto
            if gives_way:
                self.state["gave_way"] = True
        if gives_way:
            self.stop()
        with self.lock:
            if self.state.get("running"):
                raise ApiError(409, f"please wait: {self.state.get('label')} is still running")
            self.state = {
                "running": True, "kind": kind, "label": label, "auto": auto, "processed": 0,
                "counts": {}, "recent": [], "result": None, "error": None,
            }
            self.changes += kind in ("scan", "categorize", "lookup", "restore")
            self.stop_requested.clear()
            self.done.clear()
        threading.Thread(target=self._run, args=(fn,), daemon=True).start()
        return self.status()

    def status(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def stop(self, wait: float = 15.0) -> bool:
        """Ask the running job to stop and wait for it. True when nothing runs any more."""
        if self.done.is_set():
            return True
        with self.lock:
            if self.state.get("running"):
                self.state["stopping"] = True
        self.stop_requested.set()
        return self.done.wait(wait)

    def _progress(self, event: str, item: str) -> None:
        if self.stop_requested.is_set():
            raise JobStopped()
        with self.lock:
            self.state["processed"] += 1
            self.state["counts"][event] = self.state["counts"].get(event, 0) + 1
            if event != "unchanged":
                self.state["recent"] = (self.state["recent"] + [[event, item]])[-12:]

    def _run(self, fn) -> None:
        conn = db.connect(self.db_path)
        try:
            result = fn(conn, self._progress)
            with self.lock:
                self.state.update(running=False, result=result)
        except JobStopped:
            with self.lock:
                self.state.update(running=False, stopped=True, error=STOPPED.get(
                    self.state["kind"], "stopped before the end. What was done so far is kept; run it again to finish."))
        except (ScanError, org.OrganizeError, backup.BackupError) as exc:
            with self.lock:
                self.state.update(running=False, error=str(exc))
        except Exception as exc:  # report, never kill the server
            with self.lock:
                self.state.update(running=False, error=f"{type(exc).__name__}: {exc}")
        finally:
            conn.close()  # anything not yet saved is rolled back
            self.done.set()


class AutoBackup:
    """Makes a backup when it is time for one and its folder is there, while the app is open."""

    LOOK = 60.0  # seconds between looks: a disk may be connected at any time

    def __init__(self, db_path: str | None, job: Jobs):
        self.db_path = db_path
        self.job = job
        self.error: str | None = None
        self.wait_until = 0.0
        self.closed = threading.Event()

    def begin(self, first: float = 20.0) -> None:
        """Look from now on, leaving the page time to open first."""
        def run():
            wait = first
            while not self.closed.wait(wait):
                try:
                    self.look()
                except Exception as exc:  # never end the thread: say it on Home and try later
                    self._failed(exc)
                wait = self.LOOK
        threading.Thread(target=run, daemon=True).start()

    def close(self) -> None:
        self.closed.set()

    def retry(self) -> None:
        self.error, self.wait_until = None, 0.0

    def _failed(self, exc: Exception) -> None:
        self.error, self.wait_until = str(exc), time.monotonic() + 3600

    def status(self) -> dict:
        with db_connection(self.db_path) as conn:
            return {**backup.status(conn), "error": self.error}

    def look(self) -> bool:
        """Start a backup if one is due. True when it was started."""
        if time.monotonic() < self.wait_until or self.job.status().get("running") or not self.status()["ready"]:
            return False
        try:
            self.job.start("backup", "automatic backup", self._save, auto=True)
        except ApiError:
            return False  # another job started just now
        return True

    def _save(self, conn, progress) -> dict:
        try:
            made = backup.save_auto(conn, self.db_path, progress)
        except JobStopped:
            if not self.job.status().get("gave_way"):  # the user pressed Stop: not again today
                self.wait_until = time.monotonic() + 86400
            raise
        except Exception as exc:
            self._failed(exc)
            raise
        self.retry()
        return made


def _scan_job(folder: str, name: str | None):
    def run(conn, progress):
        res = scan(conn, folder, name=name or None, progress=progress)
        return {
            "volume": res.volume, "root": res.root, "added": res.added,
            "updated": res.updated, "moved": res.moved, "missing": res.missing,
            "unchanged": res.unchanged, "errors": res.errors[:50], "calibre": res.calibre,
        }
    return run


# ------------------------------------------------------------------ HTTP


class App:
    def __init__(self, db_path: str | None, allowed_hosts: set[str]):
        self.db_path = db_path
        self.token = secrets.token_urlsafe(24)
        self.allowed_hosts = allowed_hosts
        self.job = Jobs(db_path)
        self.last_edit: tuple[str, dict, int] | None = None  # what "Undo" takes back: (id, snapshot, job.changes)
        self.auto = AutoBackup(db_path, self.job)
        self.on_quit = None  # set by serve(): stops the server
        self.lists = rl.ListStore(rl.lists_file(db_path))
        self.phone = phone.PhoneShare(db_path, self.lists)

    def connect(self):
        return db_connection(self.db_path)

    # GET routes
    def get(self, path: str, q: dict):
        with self.connect() as conn:
            if path == "/api/summary":
                return {**summary(conn), "catalog": str(Path(self.db_path) if self.db_path else db.default_db_path())}
            if path == "/api/files":
                return list_files(conn, q)
            if path == "/api/books":
                return list_books(conn, q)
            if path.startswith("/api/files/"):
                return file_detail(conn, _int(path.rsplit("/", 1)[1]))
            if path == "/api/dupes":
                kinds = tuple(k for k in q.get("kinds", "").split(",") if k in KINDS)
                kinds = (*kinds, "joined") if kinds else KINDS  # what the user joined has no switch
                groups = find_duplicates(
                    conn,
                    kinds=kinds,
                    fuzzy_threshold=float(q.get("threshold", 88)),
                    volume=q.get("volume") or None,
                    status=q.get("status") if q.get("status") in ("pending", "decided", "identical") else None,
                )
                return {"groups": [group_dict(g) for g in groups]}
        if path == "/api/categories":
            with self.connect() as conn:
                return category_summary(conn)
        if path == "/api/rules":
            with self.connect() as conn:
                return {"rules": cats.list_rules(conn)}
        if path == "/api/lookup/problems":
            with self.connect() as conn:
                return problems(conn)
        if path == "/api/titles/fixes":
            with self.connect() as conn:
                return {"items": titles.find_fixes(conn)}
        if path == "/api/review":
            with self.connect() as conn:
                return cats.review_queue(conn)
        if path in ("/api/scan", "/api/job"):
            return self.job.status()
        if path.startswith(("/api/organize", "/api/consolidate")):
            with self.connect() as conn:
                return self._organize_get(conn, path, q)
        if path == "/api/browse":
            return browse(q.get("path"))
        if path == "/api/backup":
            with self.connect() as conn:
                folder = (q.get("folder") or "").strip() or backup.default_folder(conn)
            return {"folder": folder, "reachable": bool(folder) and os.path.isdir(folder),
                    "same_disk": bool(folder) and backup.same_disk(folder, self.db_path),
                    "backups": backup.find(folder) if folder else [], "auto": self.auto.status(),
                    "before": backup.find(backup.data_folder(self.db_path) / backup.BEFORE)}
        if path == "/api/backup/auto":
            return self.auto.status()
        if path == "/api/calibre":
            with self.connect() as conn:
                return {"folder": calibre.default_folder(conn), "library": org.remembered_dest(conn),
                        "exported": (Path(calibre.default_folder(conn)) / calibre.MARKER).is_file(),
                        "scan_calibre": includes_calibre(conn)}
        if path == "/api/calibre/books":
            with self.connect() as conn:
                books = calibre.choices(conn)
            try:
                lists = self.lists.all()
            except rl.ListError:
                lists = []  # the lists file cannot be read: the books are still there to choose
            here = set().union(*(b["contents"] for b in books))
            for b in books:
                contents = set(b.pop("contents"))
                b["lists"] = [x["id"] for x in lists if contents.intersection(x["shas"])]
            return {"books": books, "lists": [
                {"id": x["id"], "name": x["name"], "partial": not here.issuperset(x["shas"])} for x in lists]}
        if path == "/api/lists" or path.startswith("/api/lists/"):
            return self._lists_get(path)
        if path == "/api/phone":
            try:
                return self.phone.status()
            except rl.ListError as exc:
                raise ApiError(500, str(exc))
        raise ApiError(404, "not found")

    # ---------------------------------------------------------------- reading lists
    # Lists live in their own file; the catalog is only ever opened read-only here.

    def _list_books(self, item: dict) -> tuple[list[dict], int]:
        conn = rl.read_only(self.db_path)
        try:
            return rl.books(conn, item["shas"])
        finally:
            conn.close()

    def _lists_get(self, path: str):
        try:
            if path == "/api/lists":
                return {"lists": [rl.summary(x) for x in self.lists.all()], "phone": self.phone.status()}
            item = self.lists.get(path.rsplit("/", 1)[1])
        except rl.ListError as exc:
            raise ApiError(404, str(exc))
        books, gone = self._list_books(item)
        return {**rl.summary(item), "items": books, "not_in_catalog": gone}

    def export_list(self, list_id: str) -> tuple[bytes, str]:
        try:
            item = self.lists.get(list_id)
        except rl.ListError as exc:
            raise ApiError(404, str(exc))
        return phone.saved_page(self.db_path, [item], item["name"]), f"{rl.slug(item['name'])}.html"

    def export_shelf(self, device_id: str) -> tuple[bytes, str]:
        try:
            device = self.phone.device(device_id)
        except rl.ListError as exc:
            raise ApiError(404, str(exc))
        return self.phone.saved(device), "Shelfwise.html"

    def _list_shas(self, body: dict) -> list[str]:
        """Books chosen in the Library: ticked files, or everything matching the filters."""
        if isinstance(body.get("filter"), dict):
            base, params = file_filter({k: str(v) for k, v in body["filter"].items()})
            conn = rl.read_only(self.db_path)
            try:
                shas = [r[0] for r in conn.execute(f"SELECT DISTINCT f.sha256 {base}", params)]
            finally:
                conn.close()
            if not shas:
                raise ApiError(400, "no books match the filters")
            return shas
        with self.connect() as conn:
            return _shas(conn, body)

    def _phone_post(self, path: str, body: dict):
        device_id = str(body.get("id") or "")
        added = None
        try:
            if path == "/api/phone/stop":
                self.phone.turn_off()
            elif path == "/api/phone/start":
                self.phone.start()
            elif path == "/api/phone/new-address":  # of one device, or of all of them (also another port)
                if device_id:
                    self.phone.new_secret(device_id)
                else:
                    self.phone.start(fresh=True)
            elif path == "/api/phone/device/add":
                added = self.phone.add_device(str(body.get("name") or ""))["id"]
            elif path == "/api/phone/device/remove":
                self.phone.remove_device(device_id)
            elif path == "/api/phone/device":
                chosen = body.get("lists")
                self.phone.change_device(
                    device_id, name=str(body["name"] or "") if "name" in body else None,
                    lists={str(k): bool(v) for k, v in chosen.items()} if isinstance(chosen, dict) else None,
                    new=bool(body["new"]) if "new" in body else None)
            else:
                raise ApiError(404, "not found")
            return {**self.phone.status(), **({"added": added} if added else {})}
        except rl.ListError as exc:
            raise ApiError(400, str(exc))
        except OSError as exc:
            raise ApiError(500, f"cannot save the setting: {exc}")

    def _lists_post(self, path: str, body: dict):
        list_id = str(body.get("id") or "")
        try:
            if path == "/api/lists/create":
                shas = self._list_shas(body) if body.get("file_ids") or isinstance(body.get("filter"), dict) else []
                item = self.lists.create(body.get("name") or "", shas)
            elif path == "/api/lists/add":
                item = self.lists.add(list_id, self._list_shas(body))
            elif path == "/api/lists/remove":
                item = self.lists.remove(list_id, [str(x) for x in body.get("shas", [])])
            elif path == "/api/lists/rename":
                item = self.lists.rename(list_id, body.get("name") or "")
            elif path == "/api/lists/delete":
                if not self.lists.delete(list_id):
                    raise ApiError(404, "no list with that id")
                return {"deleted": True}
            else:
                raise ApiError(404, "not found")
        except rl.ListError as exc:
            raise ApiError(400, str(exc))
        return rl.summary(item)

    def _organize_get(self, conn: sqlite3.Connection, path: str, q: dict):
        if path == "/api/organize":
            folder, name = org.templates(conn)
            return {
                "folder_template": folder, "name_template": name,
                "defaults": {"folder_template": org.DEFAULT_FOLDER_TEMPLATE, "name_template": org.DEFAULT_NAME_TEMPLATE},
                "fields": org.FIELDS, "all_authors": org.ALL_AUTHORS, "dest": org.remembered_dest(conn),
                "style": org.name_style(conn).as_dict(), "plain_style": org.PLAIN.as_dict(),
                "presets": org.presets(conn),
            }
        if path == "/api/organize/preview":
            try:
                style = org.NameStyle.from_dict(json.loads(q["style"])) if q.get("style") else None
                only, scope = self._scope(json.loads(q["scope"])) if q.get("scope") else (None, None)
                return {"examples": org.preview_names(conn, q.get("folder", ""), q.get("name", ""),
                                                      limit=min(_int(q.get("limit", 8)), 50), style=style, only=only),
                        "scope": scope, "books": len(only) if only is not None else None}
            except (ValueError, TypeError, AttributeError) as exc:
                raise ApiError(400, str(exc))
        dest = (q.get("dest") or "").strip()
        if not dest:
            raise ApiError(400, "choose the library folder")
        dest = org.reachable_dest(conn, dest)
        if path == "/api/organize/folders":
            return org.library_folders(dest)
        if path == "/api/consolidate/report":
            rep = org.deletable(conn, dest)
            rep["history"] = org.history(conn, dest)
            return rep
        raise ApiError(404, "not found")

    def _scope(self, scope) -> tuple[set[str] | None, str | None]:
        """Which books a consolidation covers: everything, a list, a category, a drive or a selection."""
        if not isinstance(scope, dict) or scope.get("kind") in (None, "", "all"):
            return None, None
        kind, value = scope.get("kind"), str(scope.get("value") or "")
        with self.connect() as conn:
            if kind == "list":
                try:
                    item = self.lists.get(value)
                except rl.ListError as exc:
                    raise ApiError(400, str(exc))
                return set(item["shas"]), f"list “{item['name']}”"
            if kind == "category":
                if value == "__none__":
                    rows = conn.execute("SELECT DISTINCT sha256 FROM files WHERE missing = 0 AND sha256 NOT IN "
                                        "(SELECT sha256 FROM book_categories)")
                    return {r[0] for r in rows}, "uncategorized books"
                rows = conn.execute("SELECT sha256 FROM book_categories WHERE category = ? OR category LIKE ? ESCAPE '\\'",
                                    (value, cats._like_prefix(value)))
                return {r[0] for r in rows}, f"category “{value}”"
            if kind == "drive":
                rows = conn.execute("SELECT DISTINCT f.sha256 FROM files f JOIN volumes v ON v.id = f.volume_id "
                                    "WHERE v.name = ? AND f.missing = 0", (value,))
                return {r[0] for r in rows}, f"drive “{value}”"
            if kind == "selection":
                shas = set(_shas(conn, {"file_ids": scope.get("file_ids") or []}))
                return shas, "your selection"
        raise ApiError(400, "unknown choice of books to copy")

    def _keep_in_lists(self, plan) -> None:
        try:
            self.lists.replace_shas(plan.refreshed)
        except rl.ListError:
            pass  # the lists file cannot be read: leave it as it is

    def _organize_post(self, path: str, body: dict):
        if path == "/api/organize/templates":
            with self.connect() as conn:
                try:
                    style = org.NameStyle.from_dict(body["style"]) if body.get("style") is not None else None
                    folder, name = org.save_templates(conn, body.get("folder"), body.get("name"))
                    style = org.save_name_style(conn, style) if style else org.name_style(conn)
                except (ValueError, TypeError, AttributeError) as exc:
                    raise ApiError(400, str(exc))
            return {"folder_template": folder, "name_template": name, "style": style.as_dict()}
        if path in ("/api/organize/presets", "/api/organize/presets/delete"):
            with self.connect() as conn:
                try:
                    if path.endswith("/delete"):
                        if not org.delete_preset(conn, body.get("name") or ""):
                            raise ApiError(404, "no preset of yours with that name")
                    else:
                        org.save_preset(conn, body.get("name") or "", body.get("folder") or "",
                                        body.get("name_template") or "", body.get("style"))
                except (ValueError, TypeError, AttributeError) as exc:
                    raise ApiError(400, str(exc))
                return {"presets": org.presets(conn)}
        dest = (body.get("dest") or "").strip()
        if not dest:
            raise ApiError(400, "choose the library folder (e.g. a folder on the external disk)")
        with self.connect() as conn:
            dest = org.reachable_dest(conn, dest)
        skip = bool(body.get("skip_undecided"))
        only, scope = self._scope(body.get("scope"))
        if path in ("/api/organize/books", "/api/organize/names"):
            with self.connect() as conn:
                books = org.scope_books(conn, dest, only, skip)
                if path.endswith("/names"):
                    try:
                        style = org.NameStyle.from_dict(body["style"]) if body.get("style") else org.name_style(conn)
                        return org.preview_targets(books, str(body.get("folder") or ""), str(body.get("name") or ""), style)
                    except (ValueError, TypeError, AttributeError) as exc:
                        raise ApiError(400, str(exc))
            limit = max(0, _int(body.get("limit", 300)))
            states = [b["state"] for b in books]
            return {
                "total": len(books), "bytes": sum(b["size"] for b in books if b["state"] == "copy"),
                "states": {s: states.count(s) for s in ("copy", "there", "discarded", "undecided")},
                "books": [{k: v for k, v in b.items() if k != "row"} for b in books[:limit]],
            }
        if path == "/api/organize/plan":
            with self.connect() as conn:
                try:
                    plan = org.build_plan(conn, dest, skip_undecided=skip, only=only, scope=scope)
                except (org.OrganizeError, ValueError) as exc:
                    raise ApiError(400, str(exc))
                org.remember_dest(conn, plan)
            self._keep_in_lists(plan)
            return {"summary": plan.summary(), "items": [i.as_dict() for i in plan.items],
                    "extras": plan.extras[:200]}
        if path == "/api/consolidate":
            def run(conn, progress):
                plan = org.build_plan(conn, dest, skip_undecided=skip, only=only, scope=scope)
                self._keep_in_lists(plan)
                return org.run_plan(conn, plan, progress=progress)
            return self.job.start("consolidate", f"copy {scope or 'all books'} to {dest}", run)
        if path == "/api/consolidate/undo":
            run_id = _int(body["run_id"]) if body.get("run_id") is not None else None
            return self.job.start("undo", f"undo of run {run_id or 'latest'}",
                                  lambda conn, progress: org.undo_run(conn, dest, run_id, progress=progress))
        raise ApiError(404, "not found")

    def _repeats_post(self, path: str, body: dict):
        """Repeated files in the library folder copied to last."""
        with self.connect() as conn:
            dest = org.remembered_dest(conn)
        if path == "/api/repeats/find":
            self.job.start("repeats", "check for repeated files in the library",
                           lambda conn, progress: repeats.find_repeats(conn, dest, progress=progress))
        elif path == "/api/repeats/set-aside":
            choices = body.get("groups")
            if not isinstance(choices, list) or not choices:
                raise ApiError(400, "choose the files to keep")
            self.job.start("aside", "setting repeated files aside",
                           lambda conn, progress: repeats.set_aside(conn, dest, choices, progress=progress))
        elif path == "/api/repeats/purge":
            self.job.start("purge", "deleting the files set aside",
                           lambda conn, progress: repeats.purge(conn, dest, progress=progress))
        elif path == "/api/repeats/keep-all":
            with self.connect() as conn:
                try:
                    repeats.keep_all(conn, dest, str(body.get("key") or ""), [str(s) for s in body.get("shas", [])],
                                     again=bool(body.get("again")))
                except org.OrganizeError as exc:
                    raise ApiError(400, str(exc))
            return {"ok": True}
        else:
            raise ApiError(404, "not found")
        self.job.done.wait(3)  # usually done at once: the page then needs no second look
        return self.job.status()

    def _undoable(self, conn: sqlite3.Connection, shas: list[str], name: str, edit, tables=undo.TABLES) -> dict:
        """Make an edit that "Undo" can take back; the answer has its id in ``undo``."""
        snap = undo.snapshot(conn, shas, tables)
        self.last_edit = None
        result = {name: edit()}
        job = self.job.status()
        if not job.get("running") or job.get("auto"):  # a scan or lookup may be changing the same books
            self.last_edit = (secrets.token_hex(8), snap, self.job.changes)
            result["undo"] = self.last_edit[0]
        return _with_library(conn, shas, result)

    def _undo(self, conn: sqlite3.Connection, body: dict) -> dict:
        last = self.last_edit
        if last is None or last[0] != body.get("id") or last[2] != self.job.changes:
            raise ApiError(409, "this can no longer be undone: something else was changed since")
        self.last_edit = None
        return _with_library(conn, last[1]["shas"], {"restored": undo.restore(conn, last[1])})

    def _edit_categories(self, conn: sqlite3.Connection, path: str, body: dict):
        if path == "/api/category/set":
            shas = _book_shas(conn, body)
            return self._undoable(conn, shas, "books", lambda: cats.set_manual(conn, shas, body.get("category") or ""))
        if path == "/api/category/clear":
            shas = _book_shas(conn, body)
            return self._undoable(conn, shas, "cleared", lambda: cats.clear_manual(conn, shas))
        if path.startswith("/api/categories/"):
            self.last_edit = None  # the categories an undo would bring back may not exist any more
        if path == "/api/categories/add":
            return {"path": cats.add_category(conn, body.get("path") or "")}
        if path == "/api/categories/rename":
            old = body.get("old") or ""
            shas = cats.books_in(conn, old)
            return _with_library(conn, shas, {"moved": cats.rename_category(conn, old, body.get("new") or "")})
        if path == "/api/categories/remove":
            old = body.get("path") or ""
            shas = cats.books_in(conn, old)
            return _with_library(conn, shas, {"uncategorized": cats.remove_category(conn, old)})
        if path == "/api/review/accept":
            shas = _shas(conn, body)
            return self._undoable(conn, shas, "accepted", lambda: cats.accept_suggestions(conn, shas))
        if path == "/api/review/reject":
            shas = _shas(conn, body)
            return self._undoable(conn, shas, "rejected", lambda: cats.reject_suggestions(conn, shas))
        if path == "/api/review/allow":
            shas = _book_shas(conn, body)
            return self._undoable(conn, shas, "allowed", lambda: cats.allow_rejected(conn, shas))
        if path == "/api/rules/add":
            cats.add_rule(conn, body.get("keyword") or "", body.get("category") or "",
                          _int(body.get("priority", 0)), body.get("unless"))
            return {"ok": True}
        if path == "/api/rules/remove":
            return {"removed": cats.remove_rule(conn, _int(body.get("id")))}
        if path == "/api/rules/reset":
            cats.reset_rules(conn)
            return {"ok": True}
        raise ApiError(404, "not found")

    # POST routes
    def post(self, path: str, body: dict):
        if path == "/api/quit":
            if self.on_quit is None:
                raise ApiError(400, "this server cannot be stopped from the page")
            job = self.job.status()
            if job.get("running"):
                if not body.get("force") and not job.get("auto"):
                    raise ApiError(409, f"please wait: {self.job.status().get('label')} is still running")
                self.job.stop()  # stop the scan (or other job) cleanly before quitting
            self.phone.close()
            threading.Timer(0.3, self.on_quit).start()  # answer first, then stop
            return {"stopping": True}
        if path == "/api/job/stop":
            stopped = self.job.stop(wait=float(body.get("wait", 15)))
            return {**self.job.status(), "stopped_now": stopped}
        if path == "/api/scan":
            folder = (body.get("folder") or "").strip()
            if not folder:
                raise ApiError(400, "choose a folder to scan")
            name = (body.get("name") or "").strip() or None
            return self.job.start("scan", f"scan of {folder}", _scan_job(folder, name))
        if path == "/api/backup":
            folder = str(body.get("folder") or "").strip()
            if not folder:
                raise ApiError(400, "choose a folder for the backup")

            return self.job.start("backup", "backup", lambda conn, progress: backup.save(
                conn, self.db_path, folder, bool(body.get("covers", True)), progress))
        if path == "/api/backup/auto":
            try:
                with self.connect() as conn:
                    backup.set_every(conn, str(body.get("every") or ""), str(body.get("folder") or "").strip())
            except backup.BackupError as exc:
                raise ApiError(400, str(exc))
            self.auto.retry()
            return self.auto.status()
        if path == "/api/backup/restore":
            file = str(body.get("file") or "").strip()
            if not file:
                raise ApiError(400, "choose a backup to restore")
            return self.job.start("restore", "restore of a backup", lambda conn, progress: backup.restore(
                conn, self.db_path, file, self.lists, progress))
        if path == "/api/open":
            if body.get("library_path"):
                with self.connect() as conn:
                    try:
                        target = repeats.library_file(org.remembered_dest(conn), str(body["library_path"]))
                    except org.OrganizeError as exc:
                        raise ApiError(404, str(exc))
                open_path(str(target), reveal=bool(body.get("reveal")))
                return {"ok": True}
            with self.connect() as conn:
                if body.get("sha"):  # any of the identical files, wherever one can be read now
                    ids = [r[0] for r in conn.execute(
                        "SELECT id FROM files WHERE sha256 = ? AND missing = 0 ORDER BY id", (str(body["sha"]),))]
                    if not ids:
                        raise ApiError(404, "the file was not found in the last scan")
                    found = [file_detail(conn, i) for i in ids]
                    d = next((x for x in found if x["full_path"] and os.path.exists(x["full_path"])), found[0])
                else:
                    d = file_detail(conn, _int(body.get("id")))
            if not d["full_path"]:
                raise ApiError(404, f"the drive \"{d['volume']}\" is not connected")
            open_path(d["full_path"], reveal=bool(body.get("reveal")))
            return {"ok": True}
        if path == "/api/categorize":
            recompute = bool(body.get("recompute"))
            return self.job.start("categorize", "auto-categorize",
                                  lambda conn, progress: cats.categorize(conn, recompute=recompute))
        if path == "/api/lookup":
            scope = "all" if body.get("scope") == "all" else "uncategorized"
            again = "all" if body.get("refresh") else body.get("again") or "none"
            if again not in ("none", "not_found", "all"):
                raise ApiError(400, "invalid choice of books to look up again")
            shas = None
            if body.get("file_ids") or body.get("shas"):
                with self.connect() as conn:
                    shas = _shas(conn, body)
            label = f"online lookup of {len(shas)} book(s)" if shas is not None else "online lookup"
            return self.job.start("lookup", label, lambda conn, progress: run_lookup(
                conn, scope=scope, again=again, shas=shas, progress=progress))
        if path == "/api/library/update":
            with self.connect() as conn:
                shas = _book_shas(conn, body)
            self.job.start("update", f"update of {len(shas)} library cop{'y' if len(shas) == 1 else 'ies'}",
                           lambda conn, progress: org.update_library(conn, shas, progress=progress))
            self.job.done.wait(3)  # a few renames are done at once: the page then needs no second look
            return self.job.status()
        if path == "/api/calibre/export":
            folder = str(body.get("folder") or "").strip()
            if not folder:
                raise ApiError(400, "choose a folder for the export")
            picked = {str(x) for x in body.get("picked") or []}
            if not picked:
                raise ApiError(400, "choose the books to export")
            return self.job.start("calibre", "export for Calibre", lambda conn, progress: calibre.export(
                conn, folder, picked, progress=progress))
        if path == "/api/calibre/settings":
            with self.connect() as conn:
                db.set_setting(conn, SCAN_CALIBRE, "1" if body.get("scan_calibre") else "0")
            return {"ok": True}
        if path in ("/api/calibre/open", "/api/calibre/clear"):
            if self.job.status().get("running"):
                raise ApiError(409, f"please wait: {self.job.status().get('label')} is still running")
            with self.connect() as conn:
                folder = calibre.default_folder(conn)
            try:
                if path.endswith("clear"):
                    return calibre.clear(folder)
            except org.OrganizeError as exc:
                raise ApiError(400, str(exc))
            open_path(folder, reveal=False)
            return {"ok": True}
        if path.startswith("/api/repeats/"):
            return self._repeats_post(path, body)
        if path.startswith(("/api/organize/", "/api/consolidate")):
            return self._organize_post(path, body)
        if path in ("/api/volumes/rename", "/api/volumes/remove"):
            if self.job.status().get("running"):
                raise ApiError(409, f"please wait: {self.job.status().get('label')} is still running")
            with self.connect() as conn:
                try:
                    if path.endswith("rename"):
                        return {"name": db.rename_volume(conn, body.get("name") or "", body.get("new_name") or "")}
                    return db.remove_volume(conn, body.get("name") or "")
                except ValueError as exc:
                    raise ApiError(400, str(exc))
        if path == "/api/files/forget-missing":
            if self.job.status().get("running"):  # a scan may be about to find them again
                raise ApiError(409, f"please wait: {self.job.status().get('label')} is still running")
            with self.connect() as conn:
                if isinstance(body.get("filter"), dict):  # everything the Library shows
                    base, params = file_filter({**{k: str(v) for k, v in body["filter"].items()}, "missing": "1"})
                    ids = [r[0] for r in conn.execute(f"SELECT f.id {base}", params)]
                else:
                    ids = [_int(i) for i in body.get("file_ids", [])]
                if not ids:
                    raise ApiError(400, "no missing files to remove")
                return {"removed": db.forget_missing(conn, ids)}
        if path.startswith("/api/lists/"):
            return self._lists_post(path, body)
        if path in ("/api/book/info", "/api/book/use-filename", "/api/book/reset",
                    "/api/titles/fix", "/api/titles/keep", "/api/undo"):
            if self.job.status().get("running"):
                raise ApiError(409, f"please wait: {self.job.status().get('label')} is still running")
            with self.connect() as conn:
                if path == "/api/undo":
                    return self._undo(conn, body)
                shas = _shas(conn, body)
                if path == "/api/titles/fix":
                    typed = _typed(body)
                    return self._undoable(conn, shas, "changed", lambda: titles.apply_fixes(conn, shas, typed))
                if path == "/api/titles/keep":
                    return self._undoable(conn, shas, "kept", lambda: titles.keep_titles(conn, shas))
                self.last_edit = None
                if path.endswith("use-filename"):
                    return _with_library(conn, shas, bookinfo.use_filename(conn, shas))
                if path.endswith("reset"):
                    shas = _book_shas(conn, body, shas)
                    return _with_library(conn, shas, {"changed": bookinfo.reset(conn, shas)})
                fields = {k: str(body[k] or "") for k in ("title", "authors") if k in body}
                if not fields:
                    raise ApiError(400, "give a title or an author")
                if len(shas) > 1 and "title" in fields and fields["title"].strip():
                    raise ApiError(400, "one title cannot be given to several books; use their file names instead")
                shas = _book_shas(conn, body, shas)
                return self._undoable(conn, shas, "changed", lambda: bookinfo.set_info(conn, shas, **fields))
        if path in ("/api/join", "/api/separate"):
            with self.connect() as conn:
                shas = _shas(conn, body)
                try:
                    if path == "/api/join":
                        return self._undoable(conn, shas, "joined", lambda: join_books(conn, shas), undo.MATCHES)
                    return self._undoable(conn, group_of(conn, shas), "together", lambda: separate(conn, shas), undo.MATCHES)
                except ValueError as exc:
                    raise ApiError(400, str(exc))
        if path.startswith("/api/phone/"):
            return self._phone_post(path, body)
        if path == "/api/settings/google-key":
            with self.connect() as conn:
                try:
                    set_google_api_key(conn, body.get("key"))
                except ValueError as exc:
                    raise ApiError(400, str(exc))
                return {"google_key": google_key_source(conn)}
        if path.startswith(("/api/categories/", "/api/rules/", "/api/category/", "/api/review/")):
            with self.connect() as conn:
                try:
                    return self._edit_categories(conn, path, body)
                except ValueError as exc:
                    raise ApiError(400, str(exc))
        shas = [str(s) for s in body.get("shas", [])]
        if not shas:
            raise ApiError(400, "no versions given")
        with self.connect() as conn:
            if path == "/api/not-dupes":
                def apart() -> int:
                    db.clear_decisions(conn, shas)
                    return db.add_not_duplicates(conn, shas)
                return self._undoable(conn, shas, "pairs", apart, undo.MATCHES)
            self.last_edit = None  # undoing an earlier join would bring back the old choices
            if path == "/api/keep":
                groups = keep_versions(conn, shas)
                return {"groups": len(groups)}
            if path == "/api/undecide":
                return {"cleared": db.clear_decisions(conn, shas)}
        raise ApiError(404, "not found")


def _shas(conn: sqlite3.Connection, body: dict) -> list[str]:
    shas = [str(x) for x in body.get("shas", [])]
    ids = [_int(i) for i in body.get("file_ids", [])]
    if ids:
        marks = ",".join("?" * len(ids))
        shas += [r[0] for r in conn.execute(f"SELECT sha256 FROM files WHERE id IN ({marks})", ids)]
    if not shas:
        raise ApiError(400, "no books selected")
    return sorted(set(shas))


def _typed(body: dict) -> dict[str, dict]:
    """The titles and authors written by hand in "Clean up titles", by content."""
    out = {}
    for t in body.get("typed") or []:
        if not isinstance(t, dict) or not str(t.get("title") or "").strip():
            raise ApiError(400, "a title is missing")
        for sha in t.get("shas") or []:
            out[str(sha)] = {"title": str(t["title"]), "authors": str(t.get("authors") or "")}
    return out


def _book_shas(conn: sqlite3.Connection, body: dict, shas: list[str] | None = None) -> list[str]:
    """The contents an edit applies to.

    With ``whole_book`` (the book panel), every version of the book is included:
    the Library shows one row per book, so a title or category set there is the
    book's. Changing only the version that was open split the book in two (the
    other version kept the old title or no category, and could become the row
    shown after the next scan), and the same edit had to be made twice.
    """
    shas = _shas(conn, body) if shas is None else shas
    if not body.get("whole_book"):
        return shas
    key_of, by_key = book_groups(conn)
    out = set(shas)
    for sha in shas:
        g = by_key.get(key_of.get(sha, ""))
        if g:
            out.update(c.sha256 for c in g.contents)
    return sorted(out)


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ApiError(400, "invalid id")


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"shelfwise/{__version__}"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, status: int, body: bytes, ctype: str, filename: str | None = None,
                  cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return (self.headers.get("Host") or "").lower() in app.allowed_hosts

        def do_GET(self):
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden host", "text/plain")
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
                html = html.replace("{{TOKEN}}", app.token).replace("{{VERSION}}", __version__)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if url.path in STATIC:
                name, ctype = STATIC[url.path]
                return self._send(200, (WEB_DIR / name).read_bytes(), ctype)
            if url.path.startswith("/cover/"):
                return self._cover(url.path[len("/cover/"):])
            if export := re.fullmatch(r"/export/(list|device)/(\w+)\.html", url.path):
                try:
                    page, filename = (app.export_list if export[1] == "list" else app.export_shelf)(export[2])
                except ApiError as exc:
                    return self._send(exc.status, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
                except (rl.ListError, sqlite3.Error, OSError) as exc:
                    return self._send(500, f"cannot make the page: {exc}".encode("utf-8"), "text/plain; charset=utf-8")
                return self._send(200, page, "text/html; charset=utf-8", filename)
            if url.path.startswith("/api/"):
                q = {k: v[-1] for k, v in parse_qs(url.query).items()}
                return self._handle(lambda: app.get(url.path, q))
            self._send(404, b"not found", "text/plain")

        def _cover(self, sha: str) -> None:
            """A cover as JPEG, or 204 when there is none (now): the page keeps its placeholder."""
            try:
                data = covers.cover(app.db_path, sha)
            except (covers.NotNow, sqlite3.Error):
                data = None
            if data is None:
                return self._send(HTTPStatus.NO_CONTENT, b"", "image/jpeg")
            # the address is the content's hash, so the browser may keep it
            self._send(200, data, "image/jpeg", cache="private, max-age=604800")

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            # read the body first, even of a request that is refused: closing a
            # connection with unread data makes Windows abort it (WinError 10053)
            # and the browser never sees the answer
            raw = self.rfile.read(length) if 0 < length <= MAX_POST_BYTES else b""
            if length > MAX_POST_BYTES:
                self.close_connection = True
                return self._json(413, {"error": "request too large"})
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden host", "text/plain")
            if not secrets.compare_digest(self.headers.get("X-Token", ""), app.token):
                return self._json(403, {"error": "missing or invalid token; reload the page"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "invalid JSON"})
            self._handle(lambda: app.post(urlparse(self.path).path, body))

        def _handle(self, fn) -> None:
            try:
                self._json(200, fn())
            except ApiError as exc:
                self._json(exc.status, {"error": str(exc)})
            except Exception as exc:
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    return Handler


class LocalHTTPServer(ThreadingHTTPServer):
    """HTTP server that never shares its port with another process.

    http.server sets SO_REUSEADDR, which on Windows lets a second server bind a
    port that is already in use, so the browser can end up talking to an old
    server. On Windows we ask for exclusive use instead; elsewhere SO_REUSEADDR
    only allows reusing ports in TIME_WAIT and is kept for quick restarts.
    """

    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class AlreadyRunning(Exception):
    def __init__(self, url: str, version: str | None):
        super().__init__(url)
        self.url = url
        self.version = version


def running_instance(host: str, port: int, timeout: float = 1.0) -> str | None:
    """Return the version of an Shelfwise UI already answering on this port."""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "localhost") else host
    url = f"http://{probe_host}:{port}/api/summary"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    try:
        with opener.open(url, timeout=timeout) as resp:
            server = resp.headers.get("Server", "")
    except urllib.error.HTTPError as exc:
        server = exc.headers.get("Server", "") if exc.headers else ""
    except (OSError, ValueError):
        return None
    if server.startswith("shelfwise/"):
        return server.split("/", 1)[1].split()[0]
    return None


def make_server(db_path: str | None, host: str = "127.0.0.1", port: int = 8765) -> tuple[ThreadingHTTPServer, App]:
    if port:
        version = running_instance(host, port)
        if version is not None:
            raise AlreadyRunning(f"http://127.0.0.1:{port}/", version)
    httpd = None
    for p in [port] + list(range(port + 1, port + 20)) if port else [0]:
        try:
            httpd = LocalHTTPServer((host, p), None)  # handler set below
            break
        except OSError:
            continue  # used by another program: try the next port
    if httpd is None:
        raise OSError(f"no free port from {port} to {port + 19}")
    real_port = httpd.server_address[1]
    hosts = {f"{h}:{real_port}" for h in ("127.0.0.1", "localhost", "[::1]", host)}
    app = App(db_path, hosts)
    httpd.RequestHandlerClass = make_handler(app)
    return httpd, app


def state_file(db_path: str | None) -> Path:
    """Where a running UI writes its port and token, so a new launch can stop it."""
    return Path(db_path or db.default_db_path()).expanduser().parent / "ui-server.json"


def stop_running(db_path: str | None, host: str = "127.0.0.1", port: int = 8765, wait: float = 10.0) -> bool:
    """Ask the UI that is running on this port to stop (e.g. an older version after an update).

    Returns True once the port no longer answers. Servers from before this
    feature cannot be asked and keep running (False).
    """

    try:
        info = json.loads(state_file(db_path).read_text(encoding="utf-8"))
        if int(info["port"]) != port:
            return False
        token = str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/quit", data=b'{"force": false}', method="POST",
        headers={"Content-Type": "application/json", "X-Token": token, "Host": f"127.0.0.1:{port}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(req, timeout=3).close()
    except (OSError, ValueError):
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if running_instance(host, port, timeout=0.5) is None:
            return True
        time.sleep(0.2)
    return False


def _write_state(db_path: str | None, port: int, token: str) -> Path | None:
    path = state_file(db_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"port": port, "token": token, "pid": os.getpid(), "version": __version__}),
                        encoding="utf-8")
        return path
    except OSError:
        return None


def serve(db_path: str | None, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    try:
        httpd, app = make_server(db_path, host, port)
    except AlreadyRunning as exc:
        current = exc.version == __version__
        print(f"Shelfwise is already running at {exc.url} (version {exc.version}).", file=sys.stderr)
        if current:
            print("Open that address in your browser, or stop the other server (Ctrl+C in its window) first.", file=sys.stderr)
        else:
            print(f"That server is an older version (this one is {__version__}). Stop it (Ctrl+C in its window) "
                  "and run `shelfwise ui` again.", file=sys.stderr)
        print("To run a second one anyway, pick another port: shelfwise ui --port 8800", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{httpd.server_address[1]}/" if host in ("127.0.0.1", "0.0.0.0", "localhost") else f"http://{host}:{httpd.server_address[1]}/"
    print(f"Shelfwise UI running at {url}")
    print(f"Catalog: {db_path or db.default_db_path()}")
    print("Press Ctrl+C to stop.")
    app.on_quit = httpd.shutdown
    state = _write_state(db_path, httpd.server_address[1], app.token)
    try:
        app.phone.resume()
    except (OSError, rl.ListError) as exc:  # the lists on phones are not worth stopping for
        print(f"Phones and tablets cannot connect: {exc}", file=sys.stderr)
    app.auto.begin()
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
        print("Stopped from the page.")
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        app.auto.close()
        app.phone.close()
        httpd.server_close()
        if state is not None:
            try:
                if json.loads(state.read_text(encoding="utf-8")).get("pid") == os.getpid():
                    state.unlink()
            except (OSError, ValueError):
                pass
    return 0
