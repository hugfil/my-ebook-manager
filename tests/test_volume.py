"""Drives that come back under another letter (folders stand in for the letters)."""

import shutil
import sys
from pathlib import Path

import pytest
from builders import make_epub

from shelfwise import bookinfo, db, lists, volume
from shelfwise import organize as org
from shelfwise import server as srv
from shelfwise.cli import main
from shelfwise.scanner import scan


@pytest.fixture
def letters(tmp_path, monkeypatch):
    """E: holds the external disk (serial DISK1); ``ids`` says which disk each letter holds."""
    e, f = tmp_path / "E", tmp_path / "F"
    make_epub(e / "Books" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    ids = {e: "DISK1"}
    calls = []

    def fake_id(mount):
        calls.append(mount)
        return ids.get(Path(mount))

    monkeypatch.setattr(volume, "volume_id", fake_id)
    monkeypatch.setattr(volume, "_ids", {})
    for mod in (volume, org):
        monkeypatch.setattr(mod, "drive_roots", lambda network=False: [p for p in (e, f) if p.is_dir()])
    monkeypatch.setattr("shelfwise.scanner.volume_id", fake_id)
    monkeypatch.setattr("shelfwise.scanner.mount_point", lambda p: next(m for m in (e, f) if m in (p, *p.parents)))

    def change_letter(other_disk_on_e=False):
        shutil.move(str(e), str(f))
        ids.clear()
        ids[f] = "DISK1"
        if other_disk_on_e:
            e.mkdir()
            ids[e] = "DISK2"
        volume._ids.clear()

    change_letter.e, change_letter.f, change_letter.ids, change_letter.calls = e, f, ids, calls
    return change_letter


@pytest.mark.parametrize("other_disk", [False, True])
def test_new_letter_is_used_everywhere_without_a_scan(conn, letters, other_disk, tmp_path, capsys):
    scan(conn, letters.e / "Books", name="Ext")
    row = conn.execute("SELECT * FROM files").fetchone()
    letters(other_disk_on_e=other_disk)
    now = letters.f / "Books" / "dune.epub"

    [v] = srv.summary(conn)["volumes"]
    assert v["online"] and v["last_mount"] == str(letters.f)
    assert v["roots"] == [{"root": "Books", "folder": str(letters.f / "Books")}]
    assert srv.list_files(conn, {})["items"][0]["full_path"] == str(now)
    assert srv.list_books(conn, {})["items"][0]["full_path"] == str(now)
    assert srv.file_detail(conn, row["id"])["full_path"] == str(now)
    assert lists.books(conn, [row["sha256"]])[0][0]["available"]
    assert lists.ebook_file(conn, row["sha256"])[0] == now
    bookinfo.set_info(conn, [row["sha256"]], title="Mine")
    bookinfo.reset(conn, [row["sha256"]])
    assert conn.execute("SELECT title, meta_source FROM files").fetchone()[:] == ("Dune", "embedded")
    # looking does not write to the catalog: the next scan records the letter
    assert conn.execute("SELECT last_mount FROM volumes").fetchone()[0] == str(letters.e)

    conn.commit()
    assert main(["--db", str(tmp_path / "catalog.sqlite"), "volumes"]) == 0
    assert f"connected at {letters.f}" in capsys.readouterr().out
    assert main(["--db", str(tmp_path / "catalog.sqlite"), "show", str(row["id"])]) == 0
    assert str(now) in capsys.readouterr().out


def test_another_disk_under_the_old_letter_is_not_the_drive(conn, letters):
    scan(conn, letters.e / "Books", name="Ext")
    letters.ids[letters.e] = "DISK2"
    volume._ids.clear()
    [v] = srv.summary(conn)["volumes"]
    assert not v["online"] and v["roots"] == [{"root": "Books", "folder": None}]
    assert srv.list_files(conn, {})["items"][0]["full_path"] is None


def test_ids_are_remembered_for_the_pages_but_not_for_copying(conn, letters):
    scan(conn, letters.e / "Books", name="Ext")
    letters.calls.clear()
    volume.volume_mounts(conn)
    volume.volume_mounts(conn)
    assert len(letters.calls) == 1
    volume.volume_mounts(conn, fresh=True)
    assert len(letters.calls) == 2


@pytest.fixture
def library(conn, letters, monkeypatch):
    """A library in <E>/Library, known to the catalog as /Library (what "E:\\Library" is without its drive)."""
    scan(conn, letters.e / "Books", name="Ext")
    plan = org.build_plan(conn, letters.e / "Library")
    org.run_plan(conn, plan)
    conn.execute("UPDATE organize_runs SET dest = '/Library'")
    db.set_setting(conn, "library_dest", "/Library")
    return org.library_id(letters.e / "Library")


def test_remembered_library_follows_its_drive(conn, letters, library):
    letters()
    assert org.remembered_dest(conn) == str(letters.f / "Library")
    plan = org.build_plan(conn, org.remembered_dest(conn))
    assert [i.action for i in plan.items] == ["present"]
    org.remember_dest(conn, plan)
    assert db.get_setting(conn, "library_dest_id") == library
    assert org._other_libraries(conn, "another", letters.f / "Elsewhere") == {library: letters.f / "Library"}


def test_library_with_another_id_is_not_used(conn, letters, library):
    letters()
    marker = letters.f / "Library" / ".shelfwise" / "library.json"
    marker.write_text('{"id": "somebody else"}', encoding="utf-8")
    assert org.remembered_dest(conn) == "/Library"


def test_given_folder_is_replaced_only_when_its_drive_is_gone(conn, letters, library, monkeypatch):
    letters()
    assert org.reachable_dest(conn, "/Library") == "/Library"
    assert org.reachable_dest(conn, "Library") == "Library"
    isdir, anchor = org.os.path.isdir, Path("/Library").anchor
    monkeypatch.setattr(org.os.path, "isdir", lambda p: p != anchor and isdir(p))
    assert org.reachable_dest(conn, "/Library") == str(letters.f / "Library")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive letters")
def test_windows_letters_and_serials():
    system = Path(Path(sys.executable).anchor)
    assert system in volume.drive_roots()
    assert volume.volume_id(system)
    assert volume.volume_id(Path("\\\\?\\nothing-here\\")) is None
