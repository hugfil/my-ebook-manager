import os

import pytest
from builders import make_epub, make_pdf

from shelfwise.scanner import ScanError, scan


def rows(conn):
    return {r["filename"]: r for r in conn.execute("SELECT * FROM files")}


def test_first_scan_records_files_and_metadata(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Alpha", authors=["Ann Author"])
    make_pdf(lib / "sub" / "b.pdf", title="Beta", author="Bob")
    (lib / "notes.txt").write_text("ignored")
    (lib / ".hidden").mkdir()
    make_epub(lib / ".hidden" / "c.epub")

    res = scan(conn, lib, name="Disk A")
    assert (res.added, res.unchanged, res.missing) == (2, 0, 0)
    r = rows(conn)
    assert set(r) == {"a.epub", "b.pdf"}
    assert r["a.epub"]["title"] == "Alpha"
    assert r["b.pdf"]["rel_path"].endswith("lib/sub/b.pdf")
    assert len(r["a.epub"]["sha256"]) == 64


def test_rescan_is_incremental(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Alpha")
    make_epub(lib / "b.epub", title="Beta")
    scan(conn, lib, name="Disk A")

    # unchanged
    res = scan(conn, lib, name="Disk A")
    assert (res.added, res.updated, res.unchanged) == (0, 0, 2)

    # modified content
    make_epub(lib / "a.epub", title="Alpha 2nd edition", body="changed")
    os.utime(lib / "a.epub", (1_700_000_000, 1_700_000_000))
    res = scan(conn, lib, name="Disk A")
    assert res.updated == 1
    assert rows(conn)["a.epub"]["title"] == "Alpha 2nd edition"


def test_move_is_detected_and_history_kept(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Alpha")
    scan(conn, lib, name="Disk A")
    old = rows(conn)["a.epub"]

    (lib / "fiction").mkdir()
    (lib / "a.epub").rename(lib / "fiction" / "renamed.epub")
    res = scan(conn, lib, name="Disk A")
    assert (res.moved, res.added, res.missing) == (1, 0, 0)
    new = rows(conn)["renamed.epub"]
    assert new["id"] == old["id"]
    assert new["first_seen"] == old["first_seen"]
    assert new["rel_path"].endswith("lib/fiction/renamed.epub")


def test_deleted_file_is_flagged_missing_then_recovered(conn, tmp_path):
    lib = tmp_path / "lib"
    p = make_epub(lib / "a.epub", title="Alpha")
    scan(conn, lib, name="Disk A")
    data = p.read_bytes()
    p.unlink()
    res = scan(conn, lib, name="Disk A")
    assert res.missing == 1
    assert rows(conn)["a.epub"]["missing"] == 1

    p.write_bytes(data)
    res = scan(conn, lib, name="Disk A")
    assert res.updated == 1
    assert rows(conn)["a.epub"]["missing"] == 0


def test_subfolder_scan_does_not_mark_rest_missing(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "fiction" / "a.epub")
    make_epub(lib / "tech" / "b.epub", title="Other")
    scan(conn, lib, name="Disk A")
    res = scan(conn, lib / "fiction", name="Disk A")
    assert (res.unchanged, res.missing) == (1, 0)
    assert all(r["missing"] == 0 for r in rows(conn).values())


def test_two_volumes_accumulate(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Alpha")
    make_epub(tmp_path / "usb" / "a copy.epub", title="Alpha")
    scan(conn, tmp_path / "laptop", name="Laptop")
    scan(conn, tmp_path / "usb", name="USB stick")
    vols = [r["name"] for r in conn.execute("SELECT name FROM volumes ORDER BY name")]
    assert vols == ["Laptop", "USB stick"]
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2


def test_name_required_for_unknown_disk(conn, tmp_path, monkeypatch):
    monkeypatch.setattr("shelfwise.scanner.volume_id", lambda m: None)
    (tmp_path / "lib").mkdir()
    with pytest.raises(ScanError):
        scan(conn, tmp_path / "lib")


def test_disk_recognised_by_id_without_name(conn, tmp_path, monkeypatch):
    monkeypatch.setattr("shelfwise.scanner.volume_id", lambda m: "UUID-1")
    make_epub(tmp_path / "lib" / "a.epub")
    scan(conn, tmp_path / "lib", name="Disk A")
    res = scan(conn, tmp_path / "lib")
    assert res.volume == "Disk A"


def test_name_reused_for_other_disk_is_refused(conn, tmp_path, monkeypatch):
    (tmp_path / "lib").mkdir()
    monkeypatch.setattr("shelfwise.scanner.volume_id", lambda m: "UUID-1")
    scan(conn, tmp_path / "lib", name="Disk A")
    monkeypatch.setattr("shelfwise.scanner.volume_id", lambda m: "UUID-2")
    with pytest.raises(ScanError):
        scan(conn, tmp_path / "lib", name="Disk A")


def test_changed_file_keeps_the_category_and_title_set_by_hand(conn, tmp_path):
    from shelfwise import bookinfo
    from shelfwise import categories as cats

    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Alpha", authors=["Ann Author"])
    make_epub(lib / "b.epub", title="Beta", authors=["Bob"])
    scan(conn, lib, name="D")
    sha_a, sha_b = rows(conn)["a.epub"]["sha256"], rows(conn)["b.epub"]["sha256"]
    cats.set_manual(conn, [sha_a, sha_b], "Mine")
    bookinfo.set_info(conn, [sha_a], title="Alpha, my title")

    # a.epub changed in place; b.epub moved to another folder and changed
    make_epub(lib / "a.epub", title="Alpha", authors=["Ann Author"], body="edited by a reader")
    (lib / "b.epub").unlink()
    make_epub(lib / "sub" / "b.epub", title="Beta", authors=["Bob"], body="changed too")
    scan(conn, lib, name="D")
    r = rows(conn)
    new_a = r["a.epub"]
    [new_b] = [x for x in conn.execute("SELECT * FROM files WHERE filename = 'b.epub' AND missing = 0")]
    assert new_a["sha256"] != sha_a and new_b["sha256"] != sha_b
    cat = {x[0]: x[1] for x in conn.execute("SELECT sha256, category FROM book_categories")}
    assert cat[new_a["sha256"]] == "Mine" and cat[new_b["sha256"]] == "Mine"
    assert new_a["title"] == "Alpha, my title"


def test_changed_file_does_not_take_settings_from_a_content_still_elsewhere(conn, tmp_path):
    from shelfwise import categories as cats

    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Alpha", authors=["Ann Author"])
    make_epub(lib / "copy" / "a.epub", title="Alpha", authors=["Ann Author"])
    scan(conn, lib, name="D")
    sha = rows(conn)["a.epub"]["sha256"]
    cats.set_manual(conn, [sha], "Mine")
    make_epub(lib / "a.epub", title="Something else", authors=["Other"], body="new")
    scan(conn, lib, name="D")
    changed = conn.execute("SELECT sha256 FROM files WHERE sha256 != ?", (sha,)).fetchone()[0]
    assert conn.execute("SELECT category FROM book_categories WHERE sha256 = ? AND source = 'manual'",
                        (changed,)).fetchone() is None
