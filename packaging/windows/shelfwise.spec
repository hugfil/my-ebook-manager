# PyInstaller spec: one folder with two programs that share the same files.
#   "ShelfwiseApp.exe"  no console; starts the UI and opens the browser
#   shelfwise.exe         the command line
# Build:  pyinstaller --noconfirm packaging/windows/shelfwise.spec
from pathlib import Path

HERE = Path(SPECPATH)
ROOT = HERE.parent.parent
SRC = ROOT / "src"
ICON = str(HERE / "icon.ico")
datas = [(str(SRC / "shelfwise" / "web"), "shelfwise/web")]
excludes = ["tkinter", "unittest", "pydoc_data", "test", "numpy"]


def analysis(script):
    return Analysis([str(HERE / script)], pathex=[str(SRC)], datas=datas, excludes=excludes,
                    hiddenimports=["shelfwise.launcher", "shelfwise.cli", "truststore",
                                   "pypdfium2", "PIL.JpegImagePlugin", "PIL.PngImagePlugin",
                                   "PIL.GifImagePlugin", "PIL.WebPImagePlugin", "PIL.BmpImagePlugin"])


app = analysis("app_entry.py")
cli = analysis("cli_entry.py")

app_exe = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="ShelfwiseApp",
              console=False, icon=ICON, version=str(HERE / "version_info.txt"))
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="shelfwise",
              console=True, icon=ICON, version=str(HERE / "version_info.txt"))

COLLECT(app_exe, app.binaries, app.datas, cli_exe, cli.binaries, cli.datas, name="Shelfwise")
