import shutil

import pytest
from builders import make_epub

from shelfwise import db
from shelfwise.organize import OrganizeError, build_plan, history, run_plan, undo_run
from shelfwise.repeats import find_repeats, keep_all, library_file, purge, set_aside
from shelfwise.scanner import scan


@pytest.fixture
def dest(conn, tmp_path):
    """A library with Dune in two versions, and Neuromancer also under an old name."""
    make_epub(tmp_path / "a" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "a" / "dune2.epub", title="Dune", authors=["Frank Herbert"], body="another edition")
    make_epub(tmp_path / "a" / "neuro.epub", title="Neuromancer", authors=["William Gibson"])
    make_epub(tmp_path / "a" / "solaris.epub", title="Solaris", authors=["Stanislaw Lem"])
    scan(conn, tmp_path / "a", name="A")
    dest = tmp_path / "library"
    run_plan(conn, build_plan(conn, dest))
    (dest / "Old").mkdir()
    shutil.copy(_file(dest, "Neuromancer"), dest / "Old" / "neuro.epub")
    return dest


def _file(dest, word):
    return next(p for p in sorted((dest / "Uncategorized").iterdir()) if word in p.name)


def _files(dest):
    return sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.epub"))


def _group(conn, dest, title):
    return next(g for g in find_repeats(conn, str(dest))["groups"] if g["title"] == title)


def _choice(group, *keep):
    return {"keep": [f for f in group["files"] if f["path"] in keep],
            "remove": [f for f in group["files"] if f["path"] not in keep]}


def test_finds_identical_files_and_versions_and_changes_nothing(conn, dest):
    before = _files(dest)
    res = find_repeats(conn, str(dest))
    assert [(g["title"], g["versions"], g["repeated"]) for g in res["groups"]] == [
        ("Dune", 2, False), ("Neuromancer", 1, True)]
    neuro = res["groups"][1]
    assert [(f["path"], f["suggested"]) for f in neuro["files"]] == [
        ("Uncategorized/William Gibson - Neuromancer (2010).epub", True), ("Old/neuro.epub", False)]
    assert res["files"] == 5 and res["unknown"] == 0 and res["aside"]["count"] == 0
    assert _files(dest) == before


def test_versions_you_chose_to_keep_are_not_repeats(conn, dest):
    db.set_decisions(conn, [f["sha256"] for f in _group(conn, dest, "Dune")["files"]], [])
    assert [g["title"] for g in find_repeats(conn, str(dest))["groups"]] == ["Neuromancer"]


def test_set_aside_identical_file_undo_and_purge(conn, dest):
    ours, old = "Uncategorized/William Gibson - Neuromancer (2010).epub", "Old/neuro.epub"
    sha = _group(conn, dest, "Neuromancer")["sha256"]

    def recorded():
        return conn.execute("SELECT rel_path FROM library_copies WHERE sha256 = ?", (sha,)).fetchone()[0]

    # keeping the file Shelfwise does not know makes it the library's copy
    res = set_aside(conn, str(dest), [_choice(_group(conn, dest, "Neuromancer"), old)])
    assert res["removed"] == 1 and not res["errors"] and recorded() == old
    assert not (dest / ours).exists() and (dest / old).exists()
    assert (dest / ".shelfwise/removed" / str(res["run_id"]) / ours.rpartition("/")[2]).is_file()
    assert db.decisions(conn) == {}
    after = find_repeats(conn, str(dest))
    assert [g["title"] for g in after["groups"]] == ["Dune"] and after["aside"]["count"] == 1
    assert history(conn, dest)[0]["set_aside"] == 1

    assert undo_run(conn, dest)["restored"] == 1
    assert recorded() == ours and (dest / ours).exists() and (dest / old).exists()
    assert not (dest / ".shelfwise/removed").exists()

    set_aside(conn, str(dest), [_choice(_group(conn, dest, "Neuromancer"), ours)])
    assert not (dest / "Old").exists()  # an empty folder is not left behind
    assert purge(conn, str(dest))["deleted"] == 1
    assert not (dest / ".shelfwise/removed").exists() and len(_files(dest)) == 4
    assert history(conn, dest)[0]["purged"]
    assert undo_run(conn, dest)["removed"] == 4  # nothing left to undo there: the copy before it is next


def test_a_version_set_aside_is_not_copied_again(conn, dest):
    group = _group(conn, dest, "Dune")
    keep, gone = group["files"]
    set_aside(conn, str(dest), [_choice(group, keep["path"])])
    assert db.decisions(conn) == {keep["sha256"]: "keep", gone["sha256"]: "discard"}
    plan = build_plan(conn, dest)
    assert plan.count("copy") == 0 and plan.count("present") + plan.count("rename") == 3 and plan.skipped_discarded == 1
    undo_run(conn, dest)
    assert gone["sha256"] not in db.decisions(conn)
    assert build_plan(conn, dest).count("present") == 4


def test_nothing_is_set_aside_when_a_file_changed_or_is_gone(conn, dest):
    group = _group(conn, dest, "Neuromancer")
    keep = group["files"][0]["path"]
    data = bytearray((dest / keep).read_bytes())
    data[len(data) // 2] ^= 255  # same size, damaged
    (dest / keep).write_bytes(data)
    before = _files(dest)
    res = set_aside(conn, str(dest), [_choice(group, keep)])
    assert res["removed"] == 0 and "changed" in res["errors"][0][1]
    (dest / keep).unlink()
    res = set_aside(conn, str(dest), [_choice(group, keep)])
    assert res["removed"] == 0 and "not in the library any more" in res["errors"][0][1]
    res = set_aside(conn, str(dest), [_choice(group)])
    assert "at least one" in res["errors"][0][1]
    same = {"keep": group["files"][1:], "remove": group["files"][1:]}
    assert set_aside(conn, str(dest), [same])["removed"] == 0
    assert _files(dest) == [f for f in before if f != keep]
    assert len(history(conn, dest)) == 1  # no empty runs


def test_keep_all_and_decide_again(conn, dest):
    for title in ("Neuromancer", "Dune"):
        g = _group(conn, dest, title)
        shas = [f["sha256"] for f in g["files"]]
        keep_all(conn, str(dest), g["key"], shas)
        assert _group(conn, dest, title)["kept"]
        assert db.decisions(conn) == ({s: "keep" for s in shas} if title == "Dune" else {})
        keep_all(conn, str(dest), g["key"], shas, again=True)
        assert not _group(conn, dest, title)["kept"]
        assert db.decisions(conn) == {}


def test_only_ebooks_inside_the_library_are_accepted(conn, dest, tmp_path):
    for bad in ("../a/dune.epub", ".shelfwise/library.json", ".shelfwise/removed/1/x.epub", "", str(tmp_path / "a/dune.epub")):
        with pytest.raises(OrganizeError, match="not an ebook"):
            library_file(str(dest), bad)
    assert not find_repeats(conn, str(tmp_path / "gone"))["reachable"]
    assert not find_repeats(conn, "")["reachable"]


def test_a_library_inside_a_scanned_drive(conn, dest, tmp_path):
    scan(conn, tmp_path, name="All")
    rows = "SELECT COUNT(*) FROM files WHERE missing = 0 AND rel_path LIKE '%Old/neuro.epub'"
    assert conn.execute(rows).fetchone()[0] == 1
    group = _group(conn, dest, "Neuromancer")
    set_aside(conn, str(dest), [_choice(group, group["files"][0]["path"])])
    assert conn.execute(rows).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM files WHERE missing = 1").fetchone()[0] == 0
    undo_run(conn, dest)
    assert conn.execute(rows).fetchone()[0] == 1


def test_books_whose_originals_are_gone_are_still_matched(conn, dest, tmp_path):
    shutil.rmtree(tmp_path / "a")
    (tmp_path / "a").mkdir()
    scan(conn, tmp_path / "a", name="A")
    assert [g["title"] for g in find_repeats(conn, str(dest))["groups"]] == ["Dune", "Neuromancer"]
