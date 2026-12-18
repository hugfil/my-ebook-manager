"""Start the graphical interface from a shortcut (no terminal window).

Used by the Windows installer's "Ebook Manager" shortcut and by the
``ebookmgr-app`` command. It:

* opens the browser on the UI that is already running, when it is this version;
* asks an older running version (e.g. after an update) to stop, then starts;
* otherwise starts the UI and opens the browser.

The program files and your data are kept apart: the catalog lives in
``~/.ebook-manager`` (or ``EBOOKMGR_DB``), never next to the program, so
installing a new version or uninstalling does not touch it.
"""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

from . import __version__, db

PORT = 8765


def _log_to_file() -> None:
    """Without a console (pythonw, the packaged app) send output to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = Path(db.default_db_path()).expanduser().parent / "ui.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists() and log.stat().st_size > 1_000_000:
            log.replace(log.with_suffix(".log.old"))
        fh = open(log, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stdout = sys.stdout or fh
    sys.stderr = sys.stderr or fh


def _message(text: str) -> None:
    """Tell the user something even without a console."""
    print(text, file=sys.stderr)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "Ebook Manager", 0x40)  # MB_ICONINFORMATION
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    from .server import running_instance, serve, stop_running

    _log_to_file()
    url = f"http://127.0.0.1:{PORT}/"
    version = running_instance("127.0.0.1", PORT)
    if version == __version__:
        webbrowser.open(url)
        return 0
    if version is not None and not stop_running(None, port=PORT):
        _message(
            f"An older Ebook Manager (version {version}) is still running.\n\n"
            "Close its window (or press Ctrl+C in it) and open Ebook Manager again."
        )
        webbrowser.open(url)
        return 1
    return serve(None, port=PORT, open_browser=True)


if __name__ == "__main__":
    raise SystemExit(main())
