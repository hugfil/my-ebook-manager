"""Reading lists: named selections of books. ``phone.py`` shows them on phones and tablets.

Lists are kept in their own small file (``lists.json`` next to the catalog), so
making, changing or deleting a list never writes to the catalog. Their books are
read with the catalog opened READ-ONLY, and the ebook files are never touched.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
from pathlib import Path
from urllib.parse import quote

from . import db
from .volume import file_path, volume_mounts

MAX_NAME = 80


class ListError(ValueError):
    pass


def lists_file(db_path: str | os.PathLike | None) -> Path:
    return Path(db_path or db.default_db_path()).expanduser().parent / "lists.json"


def read_only(db_path: str | os.PathLike | None) -> sqlite3.Connection:
    """Open the catalog so that nothing can be written to it."""
    path = Path(db_path or db.default_db_path()).expanduser().resolve()
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


# ------------------------------------------------------------------ storage


class ListStore:
    """Named lists of books (by content hash, so they survive rescans and moves)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.lock = threading.Lock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ListError(f"cannot read {self.path}: {exc}")
        return [x for x in data.get("lists", []) if isinstance(x, dict) and x.get("id")]

    def _save(self, lists: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "lists": lists}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def replace_all(self, data: bytes) -> None:
        """The whole file from a backup (backup.py, which checks it)."""
        with self.lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, self.path)

    def all(self) -> list[dict]:
        with self.lock:
            return sorted(self._load(), key=lambda x: x["name"].lower())

    def get(self, list_id: str) -> dict:
        for x in self.all():
            if x["id"] == list_id:
                return x
        raise ListError("no list with that id")

    def _change(self, fn):
        with self.lock:
            lists = self._load()
            result = fn(lists)
            self._save(lists)
            return result

    @staticmethod
    def _clean_name(name: str, lists: list[dict], skip: str | None = None) -> str:
        name = " ".join((name or "").split())
        if not name:
            raise ListError("give the list a name")
        if len(name) > MAX_NAME:
            raise ListError(f"the name is too long (at most {MAX_NAME} characters)")
        if any(x["name"].lower() == name.lower() and x["id"] != skip for x in lists):
            raise ListError(f"there is already a list called {name}")
        return name

    def create(self, name: str, shas: list[str] = ()) -> dict:
        def run(lists):
            now = db.now_iso()
            item = {"id": secrets.token_hex(4), "name": self._clean_name(name, lists),
                    "created_at": now, "updated_at": now, "shas": sorted(set(shas))}
            lists.append(item)
            return item
        return self._change(run)

    def _edit(self, list_id: str, fn) -> dict:
        def run(lists):
            for x in lists:
                if x["id"] == list_id:
                    fn(x, lists)
                    x["updated_at"] = db.now_iso()
                    return x
            raise ListError("no list with that id")
        return self._change(run)

    def rename(self, list_id: str, name: str) -> dict:
        return self._edit(list_id, lambda x, lists: x.update(name=self._clean_name(name, lists, skip=list_id)))

    def add(self, list_id: str, shas: list[str]) -> dict:
        return self._edit(list_id, lambda x, _: x.update(shas=sorted(set(x["shas"]) | set(shas))))

    def remove(self, list_id: str, shas: list[str]) -> dict:
        return self._edit(list_id, lambda x, _: x.update(shas=sorted(set(x["shas"]) - set(shas))))

    def show_on_phone(self, list_id: str, on: bool) -> dict:
        """Whether phones and tablets show this list. They show every list unless told otherwise."""
        return self._edit(list_id, lambda x, _: x.update(on_phone=bool(on)))

    def on_phone(self) -> list[dict]:
        return [x for x in self.all() if x.get("on_phone", True)]

    def replace_shas(self, mapping: dict[str, str]) -> int:
        """A book's file changed (new hash): keep it in the lists it was in."""
        if not mapping:
            return 0

        def run(lists):
            n = 0
            for x in lists:
                if any(sha in mapping for sha in x["shas"]):
                    x["shas"] = sorted({mapping.get(sha, sha) for sha in x["shas"]})
                    n += 1
            return n
        return self._change(run)

    def delete(self, list_id: str) -> bool:
        def run(lists):
            n = len(lists)
            lists[:] = [x for x in lists if x["id"] != list_id]
            return len(lists) < n
        return self._change(run)


def summary(item: dict) -> dict:
    return {"id": item["id"], "name": item["name"], "books": len(item["shas"]), "on_phone": item.get("on_phone", True),
            "created_at": item["created_at"], "updated_at": item["updated_at"]}


# ------------------------------------------------------------------ books


def _library(conn: sqlite3.Connection, shas: list[str]) -> tuple[dict[str, Path], bool]:
    """Where these contents are in the library folder copied to last, and whether it can be read
    now. When its drive is not connected, where they were."""
    from .organize import library_id, remembered_dest

    dest = remembered_dest(conn)
    if not dest:
        return {}, False
    root = Path(dest)
    here = library_id(root)
    lib = here or db.get_setting(conn, "library_dest_id")
    out: dict[str, Path] = {}
    for i in range(0, len(shas), 500):
        part = shas[i:i + 500]
        for r in conn.execute("SELECT sha256, rel_path FROM library_copies WHERE library = ? AND sha256 IN "
                              f"({','.join('?' * len(part))})", (lib, *part)):
            path = root / Path(*r["rel_path"].split("/"))
            if not here or path.is_file():
                out[r["sha256"]] = path
    return out, here is not None


def books(conn: sqlite3.Connection, shas: list[str]) -> tuple[list[dict], int]:
    """One entry per content, with every place it is stored. Returns (books, not found)."""
    out: list[dict] = []
    shas = list(dict.fromkeys(shas))
    found: set[str] = set()
    mounts = volume_mounts(conn)
    library, connected = _library(conn, shas)
    for i in range(0, len(shas), 500):
        part = shas[i:i + 500]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
            f"LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.sha256 IN ({marks}) "
            "ORDER BY f.sha256, f.missing, (f.meta_source = 'embedded') DESC, f.id",
            part,
        ).fetchall()
        by_sha: dict[str, list] = {}
        for r in rows:
            by_sha.setdefault(r["sha256"], []).append(r)
        for sha, rs in by_sha.items():
            found.add(sha)
            b = rs[0]
            where = [{"drive": r["volume"], "path": r["rel_path"], "missing": bool(r["missing"])} for r in rs]
            available = (connected and sha in library) or any(_reachable(r, mounts) for r in rs)
            out.append({
                "sha256": sha,
                "title": b["title"] or Path(b["filename"]).stem,
                "authors": b["authors"] or "",
                "year": b["year"],
                "format": b["format"],
                "size": b["size"],
                "pages": b["pages"],
                "publisher": b["publisher"] or "",
                "isbn": b["isbn"] or "",
                "language": b["language"] or "",
                "category": b["category"] or "",
                "where": where,
                "library": str(library[sha]) if sha in library else None,
                "available": available,
            })
    out.sort(key=lambda b: (b["title"].lower(), b["authors"].lower()))
    return out, len(set(shas) - found)


def _path(r: sqlite3.Row, mounts: dict) -> Path | None:
    return None if r["missing"] else file_path(mounts, r)


def _reachable(r: sqlite3.Row, mounts: dict) -> bool:
    p = _path(r, mounts)
    return p is not None and p.is_file()


MIME = {
    "epub": "application/epub+zip", "pdf": "application/pdf", "mobi": "application/x-mobipocket-ebook",
    "azw3": "application/vnd.amazon.ebook", "azw": "application/vnd.amazon.ebook", "fb2": "application/x-fictionbook+xml",
    "djvu": "image/vnd.djvu", "cbz": "application/vnd.comicbook+zip", "cbr": "application/vnd.comicbook-rar",
}


def ebook_file(conn: sqlite3.Connection, sha: str) -> tuple[Path, str, str] | None:
    """A copy of this content that can be read now: (path, file name, MIME type)."""
    rows = conn.execute(
        "SELECT f.rel_path, f.filename, f.format, f.size, f.missing, f.volume_id FROM files f "
        "WHERE f.sha256 = ? ORDER BY f.missing, f.id", (sha,)
    ).fetchall()
    copy = _library(conn, [sha])[0].get(sha) if rows else None
    if copy and copy.is_file():  # the one to keep, with its good name
        return copy, copy.name, MIME.get(rows[0]["format"], "application/octet-stream")
    mounts = volume_mounts(conn)
    for r in rows:
        p = _path(r, mounts)
        if p is not None and p.is_file() and p.stat().st_size == r["size"]:
            return p, r["filename"], MIME.get(r["format"], "application/octet-stream")
    return None


def content_disposition(filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename).strip() or "ebook"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return s[:60] or "list"
