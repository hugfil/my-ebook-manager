# PyInstaller spec: one folder with two programs that share the same files.
#   "Ebook Manager.exe"  no console; starts the UI and opens the browser
#   ebookmgr.exe         the command line
# Build:  pyinstaller --noconfirm packaging/windows/ebook_manager.spec
from pathlib import Path

HERE = Path(SPECPATH)
ROOT = HERE.parent.parent
SRC = ROOT / "src"
ICON = str(HERE / "icon.ico")
datas = [(str(SRC / "ebook_manager" / "web"), "ebook_manager/web")]
excludes = ["tkinter", "unittest", "pydoc_data", "test", "numpy"]


def analysis(script):
    return Analysis([str(HERE / script)], pathex=[str(SRC)], datas=datas, excludes=excludes,
                    hiddenimports=["ebook_manager.launcher", "ebook_manager.cli"])


app = analysis("app_entry.py")
cli = analysis("cli_entry.py")

app_exe = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="Ebook Manager",
              console=False, icon=ICON, version=str(HERE / "version_info.txt"))
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="ebookmgr",
              console=True, icon=ICON, version=str(HERE / "version_info.txt"))

COLLECT(app_exe, app.binaries, app.datas, cli_exe, cli.binaries, cli.datas, name="EbookManager")
