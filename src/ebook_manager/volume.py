"""Find the mount point of a folder and, when possible, a stable id for its volume.

The id lets the catalog recognise the same external disk even when it comes back
under a different drive letter or mount path. Everything here is best effort.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path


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

    serial = ctypes.c_uint32()
    ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
        ctypes.c_wchar_p(str(mount)), None, 0, ctypes.byref(serial), None, None, None, 0
    )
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
