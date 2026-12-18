"""Starting the app from a shortcut: stop/replace a running UI, keep data safe across versions."""

import json
import socket
import sqlite3
import threading
import time
import urllib.request

import pytest

from ebook_manager import __version__, db, launcher, server


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_serve(dbp, port):
    t = threading.Thread(target=server.serve, args=(dbp,), kwargs={"port": port, "open_browser": False}, daemon=True)
    t.start()
    for _ in range(50):
        if server.running_instance("127.0.0.1", port, timeout=0.2):
            return t
        time.sleep(0.1)
    raise AssertionError("server did not start")


def test_quit_from_the_page_stops_the_server_and_removes_its_state(tmp_path):
    dbp = str(tmp_path / "c.sqlite")
    port = free_port()
    t = start_serve(dbp, port)
    state = json.loads(server.state_file(dbp).read_text())
    assert state["port"] == port and state["version"] == __version__

    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "X-Token": "wrong"})
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(req, timeout=3)  # needs the page's token
    assert server.running_instance("127.0.0.1", port)

    assert server.stop_running(dbp, port=port) is True
    t.join(5)
    assert not t.is_alive()
    assert server.running_instance("127.0.0.1", port) is None
    assert not server.state_file(dbp).exists()


def test_quit_waits_for_a_running_job(tmp_path):
    httpd, app = server.make_server(str(tmp_path / "c.sqlite"), port=0)
    try:
        app.on_quit = lambda: None
        app.job.state = {"running": True, "label": "scan of X"}
        with pytest.raises(server.ApiError) as exc:
            app.post("/api/quit", {})
        assert exc.value.status == 409
        assert app.post("/api/quit", {"force": True}) == {"stopping": True}
    finally:
        httpd.server_close()


def test_stop_running_without_state_file_does_nothing(tmp_path):
    assert server.stop_running(str(tmp_path / "c.sqlite"), port=free_port()) is False


def test_launcher_opens_the_browser_on_a_running_ui_of_this_version(tmp_path, monkeypatch):
    dbp = str(tmp_path / "c.sqlite")
    monkeypatch.setenv("EBOOKMGR_DB", dbp)
    port = free_port()
    monkeypatch.setattr(launcher, "PORT", port)
    t = start_serve(dbp, port)
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    assert launcher.main() == 0
    assert opened == [f"http://127.0.0.1:{port}/"]
    assert server.running_instance("127.0.0.1", port)  # left running
    server.stop_running(dbp, port=port)
    t.join(5)


def test_launcher_replaces_an_older_running_ui(tmp_path, monkeypatch):
    dbp = str(tmp_path / "c.sqlite")
    monkeypatch.setenv("EBOOKMGR_DB", dbp)
    port = free_port()
    monkeypatch.setattr(launcher, "PORT", port)
    old = start_serve(dbp, port)
    real = server.running_instance
    monkeypatch.setattr(server, "running_instance",
                        lambda h, p, timeout=1.0: "0.1.0" if real(h, p, timeout) else None)
    started = []
    monkeypatch.setattr(server, "serve", lambda *a, **k: started.append(k) or 0)
    assert launcher.main() == 0
    old.join(5)
    assert not old.is_alive()          # the old one was asked to stop
    assert started and started[0]["port"] == port


def test_catalog_is_backed_up_before_a_format_upgrade(tmp_path):
    path = tmp_path / "catalog.sqlite"
    conn = db.connect(path)
    conn.execute("INSERT INTO settings (key, value) VALUES ('x', 'kept')")
    conn.commit()
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION - 1}")  # as an older version left it
    conn.close()

    db.connect(path).close()
    backup = tmp_path / f"catalog.backup-schema{db.SCHEMA_VERSION - 1}.sqlite"
    assert backup.exists()
    b = sqlite3.connect(backup)
    assert b.execute("SELECT value FROM settings WHERE key = 'x'").fetchone()[0] == "kept"
    assert b.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION - 1
    b.close()
    c = db.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    c.close()
    db.connect(path).close()  # same format now: no new backup
    assert len(list(tmp_path.glob("catalog.backup-*"))) == 1


def test_new_catalog_is_not_backed_up(tmp_path):
    db.connect(tmp_path / "catalog.sqlite").close()
    assert not list(tmp_path.glob("*.backup-*"))
