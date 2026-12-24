import json
import sqlite3
import threading
import time
import zipfile
from datetime import datetime, timedelta

import pytest
from builders import make_epub
from test_server import call, server  # noqa: F401 (fixture)

from shelfwise import backup, bookinfo, db
from shelfwise.cli import main
from shelfwise.lists import ListStore, lists_file
from shelfwise.phone import PhoneShare
from shelfwise.scanner import scan

SHA = "ab" * 32


@pytest.fixture(autouse=True)
def no_real_drives(monkeypatch):
    """The computer that runs the tests may have a drive with real backups."""
    monkeypatch.setattr(backup, "drive_roots", lambda *args, **kwargs: [])


@pytest.fixture
def here(tmp_path):
    """A computer with a scanned drive, a corrected title, a list, a cover and a phone address."""
    dbp = tmp_path / "pc1" / "catalog.sqlite"
    conn = db.connect(dbp)
    make_epub(tmp_path / "books" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    scan(conn, tmp_path / "books", name="Disk")
    sha = conn.execute("SELECT sha256 FROM files").fetchone()[0]
    bookinfo.set_info(conn, [sha], title="Dune Messiah")
    ListStore(lists_file(dbp)).create("Holidays", [sha])
    cover = dbp.parent / "covers" / "v1" / "ab" / f"{SHA}.jpg"
    cover.parent.mkdir(parents=True)
    cover.write_bytes(b"jpeg")
    (dbp.parent / "phone.json").write_text(json.dumps({"on": True, "port": 8790, "secret": "s" * 16}))
    PhoneShare(dbp, ListStore(lists_file(dbp))).add_device("Tablet")
    yield conn, dbp
    conn.close()


def title(conn):
    return conn.execute("SELECT title FROM files").fetchone()[0]


def test_backup_goes_to_another_computer(here, tmp_path):
    conn, dbp = here
    made = backup.make(conn, dbp, tmp_path / "usb")
    [found] = backup.find(tmp_path / "usb")
    assert found["file"] == made["file"] and not found["newer"]
    assert (found["files"], found["drives"], found["lists"]) == (1, 1, 1)

    other = tmp_path / "pc2" / "catalog.sqlite"
    conn2 = db.connect(other)
    result = backup.restore(conn2, other, made["file"])
    assert result["files"] == 1 and result["before"] is None  # it had nothing to lose
    assert title(conn2) == "Dune Messiah"
    assert [x["name"] for x in ListStore(lists_file(other)).all()] == ["Holidays"]
    assert (other.parent / "covers" / "v1" / "ab" / f"{SHA}.jpg").read_bytes() == b"jpeg"
    phone = json.loads((other.parent / "phone.json").read_text())
    assert phone["secret"] == "s" * 16 and phone["on"] is False  # not on the network before asked to
    share = PhoneShare(other, ListStore(lists_file(other)))
    assert share.devices() == PhoneShare(dbp, ListStore(lists_file(dbp))).devices() and share.devices()[1]["name"] == "Tablet"
    assert backup.default_folder(conn2) == str(tmp_path / "usb")
    assert sorted(p.name for p in other.parent.iterdir()) == ["catalog.sqlite", "covers", "devices.json", "lists.json", "phone.json"]
    conn2.close()


def test_restore_can_be_taken_back(here, tmp_path):
    conn, dbp = here
    made = backup.make(conn, dbp, tmp_path / "usb", with_covers=False)
    assert not any("covers" in n for n in zipfile.ZipFile(made["file"]).namelist())
    db.set_setting(conn, backup.SETTING, str(tmp_path / "mine"))
    bookinfo.set_info(conn, [conn.execute("SELECT sha256 FROM files").fetchone()[0]], title="Later")
    store = ListStore(lists_file(dbp))
    store.create("New")
    reader = db.connect(dbp)  # another page is open meanwhile
    before = backup.restore(conn, dbp, made["file"])["before"]
    assert title(reader) == "Dune Messiah" and len(store.all()) == 1
    assert json.loads((dbp.parent / "phone.json").read_text())["on"] is True  # this computer's own
    backup.restore(conn, dbp, before)
    assert title(reader) == "Later" and len(store.all()) == 2
    # looking in before-restore does not make it the folder for new backups
    assert backup.default_folder(conn) == str(tmp_path / "usb")
    reader.close()


def rewrite(src, dst, **changes):
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst, "w") as b:
        for n in a.namelist():
            if n not in changes:
                b.writestr(n, a.read(n))
        for n, data in changes.items():
            if data is not None:
                b.writestr(n, data)
    return dst


def test_bad_backups_change_nothing(here, tmp_path):
    conn, dbp = here
    good = backup.make(conn, dbp, tmp_path / "usb")["file"]
    info = backup.read_manifest(good)
    newer = json.dumps({**info, "schema": db.SCHEMA_VERSION + 1, "version": "9.0"})
    raw = bytearray(zipfile.ZipFile(good).read("catalog.sqlite"))
    raw[4096:] = b"x" * (len(raw) - 4096)
    (tmp_path / "other.zip").write_bytes(b"not a zip")
    cases = [
        (rewrite(good, tmp_path / "1.zip", **{backup.MANIFEST: newer}), "newer Shelfwise"),
        (rewrite(good, tmp_path / "2.zip", **{"catalog.sqlite": bytes(raw)}), "damaged"),
        (rewrite(good, tmp_path / "3.zip", **{"lists.json": b"[]"}), "damaged"),
        (rewrite(good, tmp_path / "4.zip", **{"catalog.sqlite": None}), "damaged"),
        (rewrite(good, tmp_path / "5.zip", **{backup.MANIFEST: None}), "not a Shelfwise backup"),
        (tmp_path / "other.zip", "not a Shelfwise backup"),
        (tmp_path / "gone.zip", "cannot read"),
    ]
    for file, message in cases:
        with pytest.raises(backup.BackupError, match=message):
            backup.restore(conn, dbp, file)
    assert title(conn) == "Dune Messiah" and len(ListStore(lists_file(dbp)).all()) == 1
    assert not (dbp.parent / backup.BEFORE).exists()
    assert {b["name"]: b["newer"] for b in backup.find(tmp_path)} == {
        "1.zip": True, "2.zip": False, "3.zip": False, "4.zip": False}


def test_restore_writes_only_in_its_own_folders(here, tmp_path):
    conn, dbp = here
    good = backup.make(conn, dbp, tmp_path / "usb")["file"]
    bad = rewrite(good, tmp_path / "bad.zip", **{
        "../evil.txt": b"x", f"covers/v1/ab/../../../../{SHA}.jpg": b"x", "ui-server.json": b"x"})
    backup.restore(conn, dbp, bad)
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / f"{SHA}.jpg").exists()
    assert not (dbp.parent / "ui-server.json").exists()


def test_backup_of_an_older_version_is_upgraded(here, tmp_path):
    conn, dbp = here
    good = backup.make(conn, dbp, tmp_path / "usb")["file"]
    old = tmp_path / "old.sqlite"
    old.write_bytes(zipfile.ZipFile(good).read("catalog.sqlite"))
    c = sqlite3.connect(old)
    c.executescript("DROP TABLE library_removed; UPDATE files SET authors = 'A One; B Two'; PRAGMA user_version = 7;")
    c.close()
    info = {**backup.read_manifest(good), "schema": 7, "version": "0.15.0"}
    file = rewrite(good, tmp_path / "old.zip", **{backup.MANIFEST: json.dumps(info), "catalog.sqlite": old.read_bytes()})
    backup.restore(conn, dbp, file)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT authors FROM files").fetchone()[0] == "A One & B Two"
    assert conn.execute("SELECT COUNT(*) FROM library_removed").fetchone()[0] == 0


def test_a_failed_or_stopped_backup_leaves_nothing(here, tmp_path):
    conn, dbp = here

    class Stop(Exception):
        pass

    def stop(*_):
        raise Stop

    with pytest.raises(Stop):
        backup.make(conn, dbp, tmp_path / "usb", progress=stop)
    assert list((tmp_path / "usb").iterdir()) == []
    (tmp_path / "file").write_text("")
    with pytest.raises(backup.BackupError, match="cannot write"):
        backup.make(conn, dbp, tmp_path / "file" / "x")
    with pytest.raises(backup.BackupError, match="full path"):
        backup.make(conn, dbp, "somewhere")


def finished(base):
    for _ in range(100):
        st = call(base, "/api/job")[1]
        if not st["running"]:
            return st
        time.sleep(0.05)
    raise AssertionError("still running")


def test_from_the_page(server, tmp_path):  # noqa: F811
    base, app, dbp = server
    folder = str(tmp_path / "usb")
    assert call(base, "/api/backup")[1]["folder"] == ""
    assert call(base, "/api/backup", {"folder": ""}, token=app.token)[0] == 400
    call(base, "/api/backup", {"folder": folder}, token=app.token)
    assert finished(base)["result"]["files"] == 2
    listed = call(base, "/api/backup")[1]
    assert listed["folder"] == folder and listed["reachable"] and listed["same_disk"] and listed["before"] == []
    call(base, "/api/volumes/remove", {"name": "B"}, token=app.token)
    call(base, "/api/lists/create", {"name": "Later"}, token=app.token)
    call(base, "/api/backup/restore", {"file": listed["backups"][0]["file"]}, token=app.token)
    st = finished(base)
    assert st["error"] is None and st["result"]["before"]
    assert call(base, "/api/summary")[1]["files"] == 2
    assert call(base, "/api/lists")[1]["lists"] == []
    assert len(call(base, "/api/backup")[1]["before"]) == 1
    call(base, "/api/backup/restore", {"file": str(tmp_path / "no.zip")}, token=app.token)
    assert "cannot read" in finished(base)["error"]


def test_command_line(here, tmp_path, capsys):
    conn, dbp = here
    conn.close()
    assert main(["--db", str(dbp), "backup", str(tmp_path / "usb")]) == 0
    [b] = backup.find(tmp_path / "usb")
    other = str(tmp_path / "pc2" / "c.sqlite")
    assert main(["--db", other, "restore", b["file"], "--yes"]) == 0
    assert "Restored: 1 files" in capsys.readouterr().out
    assert main(["--db", other, "restore", str(dbp), "--yes"]) == 1


# ------------------------------------------------------------------ by itself


def set_last(conn, days):
    then = datetime.fromisoformat(db.now_iso()) - timedelta(days=days)
    db.set_setting(conn, backup.LAST, then.isoformat())


def test_when_an_automatic_backup_is_due(here, tmp_path):
    conn, dbp = here
    usb = tmp_path / "usb"
    first = backup.status(conn)
    assert first["every"] == "week" and first["due"] and not first["ready"] and first["folder"] == ""
    backup.save(conn, dbp, str(usb), with_covers=False)
    assert not backup.status(conn)["due"]
    [mine] = usb.iterdir()
    mine.unlink()
    set_last(conn, 6)
    assert not backup.status(conn)["due"]
    backup.set_every(conn, "day")
    assert backup.status(conn)["ready"]
    usb.rename(tmp_path / "unplugged")
    away = backup.status(conn)
    assert away["due"] and not away["ready"]
    backup.set_every(conn, "off")
    assert not backup.status(conn)["due"]
    with pytest.raises(backup.BackupError):
        backup.set_every(conn, "sometimes")


def test_a_backup_made_before_dates_were_remembered_counts(here, tmp_path):
    conn, dbp = here
    backup.make(conn, dbp, tmp_path / "usb")  # as v0.20.0 and the command do
    db.set_setting(conn, backup.SETTING, str(tmp_path / "usb"))
    st = backup.status(conn)
    assert st["last"] and not st["due"]


def test_old_automatic_backups_go_but_never_the_others(here, tmp_path, monkeypatch):
    conn, dbp = here
    usb = tmp_path / "usb"
    monkeypatch.setattr(backup, "KEEP", 2)
    own = backup.save(conn, dbp, str(usb), with_covers=False)["file"]
    monkeypatch.setattr(backup.socket, "gethostname", lambda: "other-pc")
    other = backup.make(conn, dbp, usb, auto=True)["file"]
    monkeypatch.setattr(backup.socket, "gethostname", lambda: "this-pc")
    days = iter(range(10, 20))
    monkeypatch.setattr(backup.db, "now_iso", lambda: f"2027-01-{next(days)}T10:00:00+00:00")
    made = [backup.save_auto(conn, dbp)["file"] for _ in range(4)]
    assert {str(p) for p in usb.iterdir()} == {own, other, *made[2:]}
    assert not any(n.startswith("covers/") for n in zipfile.ZipFile(made[3]).namelist())  # the user's choice


def test_the_app_makes_it_and_gives_way(server, tmp_path, monkeypatch):  # noqa: F811
    base, app, dbp = server
    tok = app.token
    usb = tmp_path / "usb"
    assert app.auto.look() is False  # no folder chosen: nothing is written anywhere
    st, auto = call(base, "/api/backup/auto", {"every": "day", "folder": str(usb)}, token=tok)
    assert st == 200 and auto["ready"]

    slow = threading.Event()
    real = backup.make

    def make(conn, db_path, folder, with_covers=True, progress=None, auto=False):
        while slow.is_set():
            progress("saved", "x")
            time.sleep(0.01)
        return real(conn, db_path, folder, with_covers, progress, auto)
    monkeypatch.setattr(backup, "make", make)
    slow.set()
    assert app.auto.look() is True
    st, _ = call(base, "/api/scan", {"folder": str(tmp_path / "a"), "name": "A"}, token=tok)
    assert st == 200 and app.job.done.wait(10)
    assert app.job.status()["kind"] == "scan" and app.job.status()["result"]

    assert app.auto.look() is True  # it was only put off
    call(base, "/api/job/stop", {}, token=tok)
    assert app.auto.look() is False  # stopped by the user: not again today
    slow.clear()
    app.auto.retry()
    assert app.auto.look() is True and app.job.done.wait(10)
    [b] = call(base, "/api/backup")[1]["backups"]
    assert b["auto"] and app.auto.look() is False


def test_a_failed_automatic_backup_is_said_and_not_repeated_at_once(server, tmp_path, monkeypatch):  # noqa: F811
    base, app, dbp = server
    call(base, "/api/backup/auto", {"every": "week", "folder": str(tmp_path / "usb")}, token=app.token)

    def full(*args, **kwargs):
        raise backup.BackupError("no space left")
    monkeypatch.setattr(backup, "make", full)
    assert app.auto.look() is True and app.job.done.wait(10)
    assert app.auto.look() is False
    auto = call(base, "/api/backup/auto")[1]
    assert auto["due"] and "no space" in auto["error"]
