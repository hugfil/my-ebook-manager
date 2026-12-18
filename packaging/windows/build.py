"""Build the Windows installer: dist/EbookManager-Setup-<version>.exe

Needs Windows, Python with `pip install . pyinstaller`, and Inno Setup 6
(`iscc` on PATH, or in its default folder). GitHub Actions runs this for every
release (see .github/workflows/release.yml), so you normally never run it.

    python packaging/windows/build.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def version() -> str:
    text = (ROOT / "src" / "ebook_manager" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


def write_version_info(v: str) -> None:
    nums = [int(x) for x in re.findall(r"\d+", v)[:3]] + [0] * 4
    t = tuple(nums[:4])
    (HERE / "version_info.txt").write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('CompanyName', 'Ebook Manager'),
    StringStruct('FileDescription', 'Ebook Manager'),
    StringStruct('FileVersion', '{v}'),
    StringStruct('ProductName', 'Ebook Manager'),
    StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
""", encoding="utf-8")


def iscc() -> str:
    found = shutil.which("iscc")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        for sub in ("Inno Setup 6", r"Programs\Inno Setup 6"):
            p = Path(base or "") / sub / "ISCC.exe"
            if base and p.exists():
                return str(p)
    sys.exit("Inno Setup 6 (ISCC.exe) not found: install it from https://jrsoftware.org/isdl.php")


def main() -> int:
    v = version()
    write_version_info(v)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(ROOT / "build" / "pyinstaller"), "--workpath", str(ROOT / "build" / "work"),
                    str(HERE / "ebook_manager.spec")], check=True, cwd=ROOT)
    subprocess.run([iscc(), f"/DAppVersion={v}", f"/DSourceDir={ROOT / 'build' / 'pyinstaller' / 'EbookManager'}",
                    f"/O{ROOT / 'dist'}", str(HERE / "installer.iss")], check=True, cwd=ROOT)
    print(f"Built dist/EbookManager-Setup-{v}.exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
