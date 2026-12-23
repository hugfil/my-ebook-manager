"""Find the mount point of a folder and, when possible, a stable id for its volume.

The id lets the catalog recognise the same external disk even when it comes back
under a different drive letter or mount path. Everything here is best effort.

``volume_mounts`` is the one place that says where each drive is now. Code that
needs a file's path asks it, instead of using the mount stored at the last scan:
the drive may have another letter since then, or another disk may have its old one.
"""

from __future__ import annotations

import os
import plistlib
import sqlite3
import string
import subprocess
import sys
import time
from pathlib import Path


SEM_FAILCRITICALERRORS = 1
DRIVE_REMOTE = 4
ID_CACHE_SECONDS = 5.0


def calibre_library(path: str | os.PathLike) -> Path | None:
    """The Calibre library that ``path`` is, or lies in. Calibre keeps ``metadata.db`` at its top,
    and expects nobody else to add, rename or delete files in it."""
    p = Path(path)
    return next((f for f in (p, *p.parents) if (f / "metadata.db").is_file()), None)


def mount_point(path: Path) -> Path:
    path = path.resolve()
    if sys.platform == "win32":
        return Path(path.anchor)  # "D:\\" or "\\\\server\\share\\"
    p = path
    while not os.path.ismount(p) and p != p.parent:
        p = p.parent
    return p


def relative_to_mount(path: Path, mount: Path) -> str:
    """Path relative to the volume root, always with '/' separators ('' for the root)."""
    rel = path.resolve().relative_to(mount)
    return rel.as_posix() if str(rel) != "." else ""


def volume_id(mount: Path) -> str | None:
    try:
        if sys.platform == "win32":
            return _windows_serial(mount)
        if sys.platform == "darwin":
            return _macos_uuid(mount)
        return _linux_uuid(mount)
    except Exception:
        return None


def _windows_serial(mount: Path) -> str | None:
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    serial = ctypes.c_uint32()
    previous = ctypes.c_uint32()
    # no "There is no disk in the drive" dialog for an empty card reader
    kernel32.SetThreadErrorMode(SEM_FAILCRITICALERRORS, ctypes.byref(previous))
    try:
        ok = kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(str(mount)), None, 0, ctypes.byref(serial), None, None, None, 0
        )
    finally:
        kernel32.SetThreadErrorMode(previous.value, None)
    return f"{serial.value:08X}" if ok else None


def _macos_uuid(mount: Path) -> str | None:
    out = subprocess.run(
        ["diskutil", "info", "-plist", str(mount)], capture_output=True, timeout=10
    )
    if out.returncode != 0:
        return None
    info = plistlib.loads(out.stdout)
    return info.get("VolumeUUID") or info.get("DiskUUID")


def _linux_uuid(mount: Path) -> str | None:
    device = None
    with open("/proc/self/mountinfo", encoding="utf-8") as fh:
        for line in fh:
            fields = line.split()
            mnt = fields[4].replace("\\040", " ")
            if mnt == str(mount):
                sep = fields.index("-")
                device = fields[sep + 2]
    if not device or not device.startswith("/dev/"):
        return None
    real = os.path.realpath(device)
    by_uuid = Path("/dev/disk/by-uuid")
    if by_uuid.is_dir():
        for link in by_uuid.iterdir():
            if os.path.realpath(link) == real:
                return link.name
    return None


# ------------------------------------------------------------------ where the drives are now


def drive_roots(network: bool = False) -> list[Path]:
    """The drive letters in use on Windows; empty on other systems.

    Mapped network drives are left out unless asked for: one whose server is off
    can take many seconds to answer.
    """
    if sys.platform != "win32":
        return []
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mask = kernel32.GetLogicalDrives()
    roots = [f"{c}:\\" for i, c in enumerate(string.ascii_uppercase) if mask >> i & 1]
    return [Path(r) for r in roots
            if network or kernel32.GetDriveTypeW(ctypes.c_wchar_p(r)) != DRIVE_REMOTE]


_ids: dict[str, tuple[float, str | None]] = {}  # mount -> (when it was read, volume id)


def _known_id(mount: Path, fresh: bool) -> str | None:
    """volume_id, remembered for a few seconds unless ``fresh``: the pages ask often."""
    now = time.monotonic()
    hit = _ids.get(str(mount))
    if hit and not fresh and now - hit[0] < ID_CACHE_SECONDS:
        return hit[1]
    vid = volume_id(mount)
    _ids[str(mount)] = (now, vid)
    return vid


def volume_mounts(conn: sqlite3.Connection, fresh: bool = False) -> dict[int, Path | None]:
    """Current mount of every scanned volume, or None when it is not connected.

    The last mount is used when it exists and (if the volume id is known) still
    holds the same volume; on Windows the other drive letters are tried by serial.
    With ``fresh`` (before copying) nothing remembered is used and mapped network
    drives are tried too. Only reads the catalog, so a read-only one will do.
    """
    out: dict[int, Path | None] = {}
    by_id: dict[str, Path] | None = None
    for v in conn.execute("SELECT id, volume_uuid, last_mount FROM volumes").fetchall():
        mount = Path(v["last_mount"]) if v["last_mount"] else None
        ok = bool(mount and mount.is_dir())
        if ok and v["volume_uuid"]:
            current = _known_id(mount, fresh)
            ok = current is None or current == v["volume_uuid"]
        if not ok and v["volume_uuid"]:
            if by_id is None:
                by_id = {}
                for root in drive_roots(network=fresh):
                    found = _known_id(root, fresh)
                    if found:
                        by_id.setdefault(found, root)
            mount = by_id.get(v["volume_uuid"])
            ok = mount is not None
        out[v["id"]] = mount if ok else None
    return out


def file_path(mounts: dict[int, Path | None], row) -> Path | None:
    """Where a catalog file (with ``volume_id`` and ``rel_path``) is now; None when its drive is not connected."""
    mount = mounts.get(row["volume_id"])
    return mount / Path(*row["rel_path"].split("/")) if mount else None
