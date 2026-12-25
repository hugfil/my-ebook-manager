"""Backup of what Shelfwise knows, in one file, and its return here or on another computer.

A backup is a zip with a copy of the catalog, the lists, the phones and tablets
with their addresses, and (when asked) the covers. The ebooks are never in it: they
stay on their drives.

Restoring replaces the catalog and the lists. What was here before is first saved
in ``before-restore`` beside the catalog, as a backup like any other, so that a
restore can be taken back.

Automatic backups are made while the app is open, in the folder chosen for the
backups, and only when that folder is there. The newest ``KEEP`` of them are kept;
those the user made are never deleted.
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
from datetime import datetime, timedelta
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
COVERS = "backup_covers"  # whether the last backup made from the page had the covers
EVERY = "backup_every"
LAST = "backup_last"  # when the last one was made in the folder for backups
INTERVALS = {"off": None, "day": timedelta(days=1), "week": timedelta(days=7)}
KEEP = 5
# the only other files a backup may hold; the same check keeps a restore inside the data folder
DEVICES = ("phone.json", "devices.json")  # the phones and tablets that show the lists (phone.py)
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


def make(conn: sqlite3.Connection, db_path, folder: str | os.PathLike, with_covers: bool = True, progress=None,
         auto: bool = False) -> dict:
    """Write a new backup file in ``folder``. Earlier ones are left alone."""
    folder = Path(folder).expanduser()
    if not folder.is_absolute():
        raise BackupError("give the full path of the folder for the backups")
    data = data_folder(db_path)
    now = datetime.now()
    name = f"Shelfwise {now:%Y-%m-%d %H%M%S}" + (" auto" if auto else "")
    target = folder / f"{name}.zip"
    n = 1
    while target.exists():
        n += 1
        target = folder / f"{name} ({n}).zip"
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
                        computer=socket.gethostname(), covers=with_covers, lists=_count_lists(lists), auto=auto)
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(MANIFEST, json.dumps(info, indent=1))
                z.write(snapshot, "catalog.sqlite")
                z.writestr("lists.json", lists)
                for name in DEVICES:
                    if (data / name).is_file():
                        z.write(data / name, name)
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


# ------------------------------------------------------------------ by itself


def save(conn: sqlite3.Connection, db_path, folder: str, with_covers: bool = True, progress=None) -> dict:
    """A backup asked for by the user. Its folder and choice of covers are used by the automatic ones."""
    db.set_setting(conn, SETTING, folder)
    db.set_setting(conn, COVERS, "1" if with_covers else "0")
    made = make(conn, db_path, folder, with_covers, progress)
    db.set_setting(conn, LAST, made["created_at"])
    return made


def save_auto(conn: sqlite3.Connection, db_path, progress=None) -> dict:
    folder = default_folder(conn)
    made = make(conn, db_path, folder, db.get_setting(conn, COVERS) != "0", progress, auto=True)
    db.set_setting(conn, LAST, made["created_at"])
    mine = [b for b in find(folder) if b["auto"] and b["computer"] == socket.gethostname()]
    for old in mine[KEEP:]:
        try:
            Path(old["file"]).unlink()
        except OSError:
            pass  # in use, or read-only: tried again after the next one
    return made


def every(conn: sqlite3.Connection) -> str:
    chosen = db.get_setting(conn, EVERY)
    return chosen if chosen in INTERVALS else "week"


def set_every(conn: sqlite3.Connection, choice: str, folder: str = "") -> None:
    if choice not in INTERVALS:
        raise BackupError(f"choose one of: {', '.join(INTERVALS)}")
    if choice != "off" and folder and folder != db.get_setting(conn, SETTING):
        path = Path(folder).expanduser()
        if not path.is_absolute():
            raise BackupError("give the full path of the folder for the backups")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackupError(f"cannot use {folder}: {exc.strerror or exc}") from exc
        db.set_setting(conn, SETTING, str(path))
    db.set_setting(conn, EVERY, choice)


def _is_due(choice: str, last: str | None) -> bool:
    if not INTERVALS[choice]:
        return False
    try:
        passed = datetime.fromisoformat(db.now_iso()) - datetime.fromisoformat(last or "")
    except (TypeError, ValueError):
        return True
    return passed >= INTERVALS[choice] or passed < timedelta(0)  # or the clock was wrong


def status(conn: sqlite3.Connection) -> dict:
    """How the automatic backups stand. ``due``: it is time for one. ``ready``: it can be made now."""
    choice, saved, last = every(conn), db.get_setting(conn, SETTING), db.get_setting(conn, LAST)
    folder = default_folder(conn) if saved else ""
    due, reachable = _is_due(choice, last), False
    if due and folder:  # only then: looking all the time would keep an external disk awake
        reachable = os.path.isdir(folder)
        now = db.now_iso()
        here = [str(b["created_at"]) for b in find(folder) if b["computer"] == socket.gethostname()]
        found = max((d for d in here if d <= now), default="")
        if found > (last or ""):  # made by the command, or before this date was remembered
            last = found
            db.set_setting(conn, LAST, last)
            due = _is_due(choice, last)
    return {"every": choice, "folder": folder, "last": last, "due": due, "ready": due and reachable, "keep": KEEP}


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
            out.append({**{k: info.get(k) for k in ("created_at", "version", "computer", "files", "drives", "lists", "covers", "auto")},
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
                for key in (EVERY, LAST):  # this computer's own
                    if (value := db.get_setting(conn, key)) is not None:
                        db.set_setting(new, key, value)
                conn.commit()
                new.backup(conn)
            store.replace_all(lists)
            if not any((data / name).exists() for name in DEVICES):
                # the same devices and addresses again, but they connect only after it is turned on here
                if "devices.json" in z.namelist():
                    (data / "devices.json").write_bytes(z.read("devices.json"))
                if "phone.json" in z.namelist():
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
