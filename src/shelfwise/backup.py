"""Backup of what Shelfwise knows, in one file, and its return here or on another computer.

A backup is a zip with a copy of the catalog, the lists, the address of the phones'
page and (when asked) the covers. The ebooks are never in it: they stay on their drives.

Restoring replaces the catalog and the lists. What was here before is first saved
in ``before-restore`` beside the catalog, as a backup like any other, so that a
restore can be taken back.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import __version__, db
from .lists import ListError, ListStore, lists_file
from .organize import remembered_dest
from .volume import drive_roots, mount_point

FORMAT = 1
MANIFEST = "shelfwise-backup.json"
FOLDER_NAME = "Shelfwise backups"
SETTING = "backup_folder"
BEFORE = "before-restore"
# the only other files a backup may hold; the same check keeps a restore inside the data folder
_KEPT = re.compile(r"(?:covers|about)/v\d+/[0-9a-f]{2}/[0-9a-f]{64}\.(?:jpg|none|txt)")


class BackupError(Exception):
    pass


def data_folder(db_path: str | os.PathLike | None) -> Path:
    return lists_file(db_path).parent


def default_folder(conn: sqlite3.Connection) -> str:
    """The folder used last, else one beside the library folder, else one found on a connected drive."""
    if saved := db.get_setting(conn, SETTING):
        path = Path(saved)
        if path.anchor and not os.path.isdir(path.anchor):  # its drive may have another letter now
            for root in drive_roots():
                if (root / path.relative_to(path.anchor)).is_dir():
                    return str(root / path.relative_to(path.anchor))
        return saved
    if library := remembered_dest(conn):
        return str(Path(library).parent / FOLDER_NAME)
    return next((str(r / FOLDER_NAME) for r in drive_roots() if (r / FOLDER_NAME).is_dir()), "")


def same_disk(folder: str, db_path: str | os.PathLike | None) -> bool:
    """Whether a failure of one disk would take both the data and its backups."""
    try:
        return mount_point(Path(folder)) == mount_point(data_folder(db_path))
    except OSError:
        return False


# ------------------------------------------------------------------ making one


def make(conn: sqlite3.Connection, db_path, folder: str | os.PathLike, with_covers: bool = True, progress=None) -> dict:
    """Write a new backup file in ``folder``. Earlier ones are left alone."""
    folder = Path(folder).expanduser()
    if not folder.is_absolute():
        raise BackupError("give the full path of the folder for the backups")
    data = data_folder(db_path)
    now = datetime.now()
    target = folder / f"Shelfwise {now:%Y-%m-%d %H%M%S}.zip"
    n = 1
    while target.exists():
        n += 1
        target = folder / f"Shelfwise {now:%Y-%m-%d %H%M%S} ({n}).zip"
    part = target.with_name(target.name + ".part")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="backup-", dir=data, ignore_cleanup_errors=True) as tmp:
            snapshot = Path(tmp) / "catalog.sqlite"
            with closing(sqlite3.connect(str(snapshot))) as copy:
                conn.backup(copy)  # complete, also while the app is being used
                info = _describe(copy)
            try:
                lists = lists_file(db_path).read_bytes()
            except FileNotFoundError:
                lists = b'{"version": 1, "lists": []}'
            info.update(format=FORMAT, version=__version__, schema=db.SCHEMA_VERSION, created_at=db.now_iso(),
                        computer=socket.gethostname(), covers=with_covers, lists=_count_lists(lists))
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(MANIFEST, json.dumps(info, indent=1))
                z.write(snapshot, "catalog.sqlite")
                z.writestr("lists.json", lists)
                if (data / "phone.json").is_file():
                    z.write(data / "phone.json", "phone.json")
                for path in _kept_files(data) if with_covers else ():
                    try:
                        z.write(path, path.relative_to(data).as_posix(), zipfile.ZIP_STORED)
                    except FileNotFoundError:
                        continue  # the covers folder may be deleted at any time
                    if progress:
                        progress("saved", path.name)
        with zipfile.ZipFile(part) as z:  # read it all back: the disk may be failing
            if bad := z.testzip():
                raise BackupError(f"the backup could not be read back correctly ({bad}); try another disk")
        os.replace(part, target)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(f"cannot write the backup in {folder}: {getattr(exc, 'strerror', None) or exc}") from exc
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
    return {"file": str(target), "size": target.stat().st_size, **info}


def _describe(conn: sqlite3.Connection) -> dict:
    return {"files": conn.execute("SELECT COUNT(*) FROM files WHERE missing = 0").fetchone()[0],
            "drives": conn.execute("SELECT COUNT(*) FROM volumes").fetchone()[0]}


def _count_lists(data: bytes) -> int:
    try:
        return len(json.loads(data)["lists"])
    except (ValueError, KeyError, TypeError):
        return 0


def _kept_files(data: Path):
    for top in ("covers", "about"):
        for path in sorted((data / top).glob("v*/*/*")):
            if _KEPT.fullmatch(path.relative_to(data).as_posix()):
                yield path


# ------------------------------------------------------------------ finding them


def read_manifest(path: str | os.PathLike) -> dict:
    try:
        with zipfile.ZipFile(path) as z:
            info = json.loads(z.read(MANIFEST))
            if not isinstance(info, dict) or not isinstance(info.get("format"), int) or not isinstance(info.get("schema"), int):
                raise KeyError(MANIFEST)
    except OSError as exc:
        raise BackupError(f"cannot read {path}: {exc.strerror or exc}") from exc
    except (KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise BackupError(f"{Path(path).name} is not a Shelfwise backup, or it is damaged") from exc
    return info


def _newer(info: dict) -> bool:
    return info["format"] > FORMAT or info["schema"] > db.SCHEMA_VERSION


def find(folder: str | os.PathLike) -> list[dict]:
    """The backups in a folder, newest first."""
    out = []
    try:
        paths = [p for p in Path(folder).expanduser().iterdir() if p.suffix.lower() == ".zip"]
    except OSError:
        return []
    for path in paths:
        try:
            info = read_manifest(path)
            out.append({**{k: info.get(k) for k in ("created_at", "version", "computer", "files", "drives", "lists", "covers")},
                        "file": str(path), "name": path.name, "size": path.stat().st_size, "newer": _newer(info)})
        except (BackupError, OSError):
            continue  # some other zip
    return sorted(out, key=lambda b: str(b["created_at"]), reverse=True)


# ------------------------------------------------------------------ restoring


def restore(conn: sqlite3.Connection, db_path, file: str | os.PathLike, store: ListStore | None = None, progress=None) -> dict:
    """Replace the catalog and the lists with those of a backup.

    ``conn`` is the catalog in use. It is written through SQLite in one
    transaction, so other connections may stay open, and a failure in the middle
    leaves it as it was. Everything that can fail or be stopped is done before.
    """
    file = Path(file).expanduser().absolute()
    data = data_folder(db_path)
    store = store or ListStore(lists_file(db_path))
    info = read_manifest(file)
    if _newer(info):
        raise BackupError(f"this backup was made by a newer Shelfwise ({info.get('version')}). Update Shelfwise on this computer first")
    try:
        with zipfile.ZipFile(file) as z, \
                tempfile.TemporaryDirectory(prefix="restore-", dir=data, ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / "catalog.sqlite"
            with z.open("catalog.sqlite") as src, open(copy, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            lists = z.read("lists.json")
            if not isinstance(json.loads(lists).get("lists"), list):
                raise ValueError("lists")
            with closing(sqlite3.connect(str(copy))) as check:
                if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("damaged catalog")
            _restore_kept(z, data, progress)
            with closing(db.connect(copy)) as new:  # also brings an older format up to date
                counts = _describe(new)
                before = None
                if _has_data(conn, store):
                    before = make(conn, db_path, data / BEFORE, with_covers=False)["file"]
                # the folder of backups is where this one was found, not where it was on the other computer
                mine = db.get_setting(conn, SETTING) if file.parent == (data / BEFORE).absolute() else str(file.parent)
                if mine:
                    db.set_setting(new, SETTING, mine)
                conn.commit()
                new.backup(conn)
            store.replace_all(lists)
            if "phone.json" in z.namelist() and not (data / "phone.json").exists():
                # the same address again, but devices connect only after it is turned on here
                phone = {**json.loads(z.read("phone.json")), "on": False}
                (data / "phone.json").write_text(json.dumps(phone), encoding="utf-8")
    except OSError as exc:
        raise BackupError(f"cannot restore {file.name}: {exc.strerror or exc}") from exc
    except (KeyError, ValueError, TypeError, AttributeError, zipfile.BadZipFile, sqlite3.DatabaseError) as exc:
        raise BackupError(f"{file.name} is damaged and cannot be restored ({exc})") from exc
    return {"created_at": info.get("created_at"), "before": before, "lists": _count_lists(lists), **counts}


def _has_data(conn: sqlite3.Connection, store: ListStore) -> bool:
    if conn.execute("SELECT EXISTS (SELECT 1 FROM volumes)").fetchone()[0]:
        return True
    try:
        return bool(store.all())
    except ListError:
        return True  # there is something, even if it cannot be read


def _restore_kept(z: zipfile.ZipFile, data: Path, progress) -> None:
    """Covers and descriptions belong to a content, so those already here are the same ones."""
    for name in z.namelist():
        if not _KEPT.fullmatch(name):
            continue
        target = data / name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".restore.part")
            tmp.write_bytes(z.read(name))
            os.replace(tmp, target)
        if progress:
            progress("restored", target.name)
