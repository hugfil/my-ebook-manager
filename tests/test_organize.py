import csv
from pathlib import Path

import pytest
from builders import make_epub

from shelfwise import categories as cats
from shelfwise import bookinfo, db
from shelfwise.duplicates import keep_versions
from shelfwise.organize import (
    NameStyle,
    OrganizeError,
    book_fields,
    build_plan,
    clean_component,
    deletable,
    history,
    library_id,
    library_updates,
    preview_names,
    render,
    run_plan,
    save_templates,
    target_path,
    undo_run,
    update_library,
    validate_template,
)
from shelfwise.scanner import scan


def _row(**kw):
    base = {"title": "Dune", "authors": "Frank Herbert", "year": 1965, "publisher": "Chilton",
            "isbn": None, "language": "en", "ext": ".epub", "format": "epub", "filename": "x.epub"}
    base.update(kw)
    return base


def test_fields_and_optional_parts():
    v = book_fields(_row(authors="Saramago, José; Someone Else"), "Literature/Novels")
    assert v["author"] == "José Saramago"
    assert v["author_sort"] == "Saramago, José"
    assert v["authors"] == "Saramago, Else"
    assert v["category_top"] == "Literature" and v["category_last"] == "Novels"
    tpl = "{author} - {title}[ ({year})]"
    assert render(tpl, v, folder=False) == "José Saramago - Dune (1965)"
    v["year"] = ""
    assert render(tpl, v, folder=False) == "José Saramago - Dune"


def test_all_authors_fields():
    v = book_fields(_row(title="The C Language", authors="Kernighan, Brian; Dennis Ritchie"), None)
    assert v["author"] == "Brian Kernighan"
    assert v["all_authors"] == "Brian Kernighan & Dennis Ritchie"
    assert v["all_authors_sort"] == "Kernighan, Brian & Ritchie, Dennis"
    assert target_path("", "{title} - {all_authors}", v) == "The C Language - Brian Kernighan & Dennis Ritchie.epub"
    style = NameStyle(case="lower", spaces="-", separator="_", strip_accents=True)
    assert target_path("", "{all_authors} - {title}", v, style) == "brian-kernighan-dennis-ritchie_the-c-language.epub"
    one = book_fields(_row(), None)
    assert one["all_authors"] == one["author"] == "Frank Herbert"
    many = book_fields(_row(authors="A One; B Two; C Three; D Four"), None)
    assert many["all_authors"] == "A One & B Two & C Three et al." and many["authors"] == "One, Two, Three et al."
    assert book_fields(_row(authors=None), None)["all_authors"] == "Unknown Author"
    # a title with "&" keeps it, also in a style without spaces
    assert render("{title}", {"title": "R & D"}, folder=False, style=NameStyle(spaces="-")) == "R-&-D"


def test_a_name_with_e_is_one_author_in_file_names():
    v = book_fields(_row(authors="Rui Costa e Silva"), None)
    assert v["author"] == v["all_authors"] == "Rui Costa e Silva"
    assert v["author_sort"] == "Silva, Rui Costa e"


def test_missing_metadata_defaults():
    v = book_fields(_row(title=None, authors=None, filename="some scan.pdf", ext=".pdf"), None)
    assert v["author"] == "Unknown Author" and v["title"] == "some scan"
    assert target_path("{category}", "{author} - {title}", v) == "Uncategorized/Unknown Author - some scan.pdf"


def test_category_levels_become_folders_but_slashes_in_titles_do_not():
    v = book_fields(_row(title="AC/DC: The Story"), "Music/Rock")
    assert target_path("{category}/{author}", "{title}", v) == "Music/Rock/Frank Herbert/AC-DC - The Story.epub"


def test_windows_safe_names():
    assert clean_component('What? "Why" <now>*', 50) == "What 'Why' now"
    assert clean_component("con", 50) == "_con"
    assert clean_component("Title. ", 50) == "Title"
    assert clean_component("Author - ", 50) == "Author"
    long = clean_component("word " * 60, 40)
    assert len(long) <= 40 and not long.endswith(" ")


def test_template_validation():
    with pytest.raises(ValueError, match="unknown field"):
        validate_template("{autor}", folder=False)
    with pytest.raises(ValueError, match="folders"):
        validate_template("{author}/{title}", folder=False)
    with pytest.raises(ValueError):
        validate_template("{title}[ ({year})", folder=False)
    validate_template("{category}/{author_sort}", folder=True)
    validate_template("", folder=True)  # everything in the library root


@pytest.fixture
def lib(tmp_path, conn):
    src_a, src_b = tmp_path / "a", tmp_path / "b"
    make_epub(src_a / "dune.epub", title="Dune", authors=["Frank Herbert"], year="1965")
    make_epub(src_b / "copy of dune.epub", title="Dune", authors=["Frank Herbert"], year="1965")
    make_epub(src_b / "dune-v2.epub", title="Dune", authors=["Frank Herbert"], year="1965", body="other")
    make_epub(src_a / "neuromancer.epub", title="Neuromancer", authors=["William Gibson"], year="1984")
    scan(conn, src_a, name="A")
    scan(conn, src_b, name="B")
    return tmp_path


def _sha(conn, name):
    return conn.execute("SELECT sha256 FROM files WHERE filename = ?", (name,)).fetchone()[0]


def test_plan_preview_writes_nothing(conn, lib):
    dest = lib / "library"
    plan = build_plan(conn, dest)
    assert not dest.exists()
    s = plan.summary()
    assert s["books"] == 3 and s["copy"] == 3 and s["undecided"] == 2
    targets = sorted(i.target for i in plan.items)
    # two different versions of Dune: the second one is numbered
    assert any(t.endswith("Frank Herbert - Dune (1965) (2).epub") for t in targets)
    plan = build_plan(conn, dest, skip_undecided=True)
    assert plan.summary()["books"] == 1 and plan.skipped_undecided == 2


def test_run_copies_verifies_and_is_resumable(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    dest = lib / "library"
    plan = build_plan(conn, dest)
    assert plan.skipped_discarded == 1 and plan.summary()["copy"] == 2
    res = run_plan(conn, plan)
    assert res["copied"] == 2 and res["failed"] == 0
    files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.epub"))
    assert files == ["Uncategorized/Frank Herbert - Dune (1965).epub",
                     "Uncategorized/William Gibson - Neuromancer (1984).epub"]
    assert library_id(dest)
    # originals untouched
    assert (lib / "a" / "dune.epub").exists() and (lib / "b" / "dune-v2.epub").exists()
    # second run: nothing to copy
    again = build_plan(conn, dest)
    assert again.summary()["present"] == 2 and again.summary()["copy"] == 0
    # report: the copy of Dune on B and the discarded version can go; the originals copied too
    rep = deletable(conn, dest)
    reasons = {Path(f["rel_path"]).name: f["reason"] for f in rep["files"]}
    assert set(reasons) == {"dune.epub", "copy of dune.epub", "dune-v2.epub", "neuromancer.epub"}
    assert "discarded" in reasons["dune-v2.epub"]
    report_file = Path(res["report_file"])
    with open(report_file, encoding="utf-8-sig") as fh:
        assert len(list(csv.DictReader(fh))) == 4


def test_template_change_renames_inside_library_and_undo(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    cats.set_manual(conn, [_sha(conn, "neuromancer.epub")], "Literature/Science Fiction")
    dest = lib / "library"
    run_plan(conn, build_plan(conn, dest))
    assert (dest / "Literature/Science Fiction/William Gibson - Neuromancer (1984).epub").exists()
    save_templates(conn, "{category_top}/{author_sort}", "{title}")
    plan = build_plan(conn, dest)
    assert plan.summary()["rename"] == 2 and plan.summary()["copy"] == 0
    res = run_plan(conn, plan)
    assert res["renamed"] == 2
    assert (dest / "Literature/Gibson, William/Neuromancer.epub").exists()
    assert not (dest / "Literature/Science Fiction").exists()  # empty folders are removed
    # undo the rename, then the copy
    assert undo_run(conn, dest)["restored"] == 2
    assert (dest / "Literature/Science Fiction/William Gibson - Neuromancer (1984).epub").exists()
    assert undo_run(conn, dest)["removed"] == 2
    assert list(dest.rglob("*.epub")) == []
    assert all(r["undone_at"] for r in history(conn, dest))
    with pytest.raises(OrganizeError, match="nothing to undo"):
        undo_run(conn, dest)


def test_existing_files_are_never_overwritten(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    dest = lib / "library"
    other = dest / "Uncategorized" / "Frank Herbert - Dune (1965).epub"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"something else")
    identical = dest / "Uncategorized" / "William Gibson - Neuromancer (1984).epub"
    identical.write_bytes((lib / "a" / "neuromancer.epub").read_bytes())
    plan = build_plan(conn, dest)
    by_title = {i.title: i for i in plan.items}
    assert by_title["Dune"].target.endswith("Dune (1965) (2).epub")
    assert by_title["Neuromancer"].action == "adopt"
    res = run_plan(conn, plan)
    assert res["copied"] == 1 and res["adopted"] == 1
    assert other.read_bytes() == b"something else"


def test_unavailable_when_drive_disconnected(conn, lib):
    # no id either, or Windows would find the drive again under another letter
    conn.execute("UPDATE volumes SET last_mount = ?, volume_uuid = NULL", (str(lib / "gone"),))
    plan = build_plan(conn, lib / "library")
    assert plan.summary()["unavailable"] == 3
    res = run_plan(conn, plan)
    assert res["unavailable"] == 3 and res["copied"] == 0


def test_unavailable_says_why(conn, lib):
    (lib / "a" / "neuromancer.epub").rename(lib / "a" / "moved.epub")
    with open(lib / "a" / "dune.epub", "ab") as f:
        f.write(b"more")
    plan = build_plan(conn, lib / "library", reread=False)
    neuro = next(i for i in plan.items if i.title == "Neuromancer")
    assert neuro.action == "unavailable" and "was not found" in neuro.notes[-1]
    conn.execute("UPDATE volumes SET last_mount = ?, volume_uuid = NULL WHERE name = 'B'", (str(lib / "gone"),))
    plan = build_plan(conn, lib / "library", reread=False)
    dune = next(i for i in plan.items if i.sha256 == _sha(conn, "dune.epub"))
    assert dune.action == "unavailable"
    assert any("changed since the last scan" in n for n in dune.notes)
    assert any("drive 'B' is not connected" in n for n in dune.notes)


def test_changed_source_is_not_copied(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    plan = build_plan(conn, lib / "library")
    src = next(i for i in plan.items if i.title == "Neuromancer").source_path
    data = bytearray(Path(src).read_bytes())
    data[-1] ^= 1  # same size, different content
    Path(src).write_bytes(bytes(data))
    res = run_plan(conn, plan)
    assert res["failed"] == 1 and "changed since it was scanned" in res["errors"][0][1]
    assert not list((lib / "library").rglob("*.part"))


def test_preview_names(conn, lib):
    rows = preview_names(conn, "{category}", "{author_sort} - {title}", limit=2)
    assert len(rows) == 2 and rows[0]["new"].startswith("Uncategorized/")


# ------------------------------------------------------------------ naming style and presets

from shelfwise import organize as org  # noqa: E402

LOWER = org.NameStyle(case="lower", spaces="-", separator="_", strip_accents=True)


def _values(**kw):
    return book_fields(_row(**kw), None)


def test_style_example_from_hugo():
    v = _values(title="O Livro", authors="Rui Sousa", year=None)
    assert target_path("", "{author} - {title}", v, LOWER) == "rui-sousa_o-livro.epub"


def test_style_accents_punctuation_and_empty_fields():
    v = _values(title="Os Maias: Episódios da Vida Romântica", authors="Eça de Queirós", year=1888)
    assert target_path("", "{author} - {title}[ - {year}]", v, LOWER) == \
        "eca-de-queiros_os-maias-episodios-da-vida-romantica_1888.epub"
    # an empty field outside [...] leaves no dangling separator
    assert target_path("", "{author} - {publisher}", _values(publisher=None), LOWER) == "frank-herbert.epub"
    assert target_path("", "{author}, {title}", _values(), org.NameStyle(separator=" - ")) == "Frank Herbert - Dune.epub"
    assert target_path("", "{title}", _values(), org.NameStyle(case="upper")) == "DUNE.epub"  # extension kept
    assert target_path("", "{author} - {title}", _values(), org.NameStyle(spaces="")) == "FrankHerbert-Dune.epub"
    assert org.strip_accents("Ærø Łódź ßç") == "AEro Lodz ssc"


def test_style_applies_to_folders_only_when_asked():
    v = book_fields(_row(), "Literature/Science Fiction")
    assert target_path("{category}", "{title}", v, LOWER) == "Literature/Science Fiction/dune.epub"
    both = org.NameStyle(case="lower", spaces="-", folders=True)
    assert target_path("{category}/{author_sort}", "{title}", v, both) == "literature/science-fiction/herbert-frank/dune.epub"


def test_style_validation():
    with pytest.raises(ValueError, match="not valid in file names"):
        org.NameStyle.from_dict({"spaces": "/"})
    with pytest.raises(ValueError, match="at most 3"):
        org.NameStyle.from_dict({"separator": "____"})
    with pytest.raises(ValueError, match="case"):
        org.NameStyle.from_dict({"case": "title"})
    assert org.NameStyle.from_dict(None) == org.PLAIN and org.PLAIN.describe() == "as written"


def test_saved_style_drives_plan_and_renames_library(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    dest = lib / "library"
    run_plan(conn, build_plan(conn, dest))
    org.save_name_style(conn, LOWER)
    assert org.name_style(conn) == LOWER
    plan = build_plan(conn, dest)
    assert plan.summary()["rename"] == 2 and "lowercase" in plan.summary()["style"]
    run_plan(conn, plan)
    assert (dest / "Uncategorized/frank-herbert_dune-(1965).epub").exists()
    assert history(conn, dest)[0]["style"].startswith("lowercase")
    assert undo_run(conn, dest)["restored"] == 2
    assert (dest / "Uncategorized/Frank Herbert - Dune (1965).epub").exists()
    ex = preview_names(conn, "", "{title}", style=org.PLAIN)
    assert all(not e["new"].islower() for e in ex)


def test_presets_save_apply_delete(conn):
    names = [p["name"] for p in org.presets(conn)]
    assert "Lowercase: author-name_book-title" in names
    org.save_preset(conn, "  My   style ", "{author_sort}", "{title}", LOWER)
    mine = [p for p in org.presets(conn) if not p["builtin"]]
    assert mine == [{"name": "My style", "folder": "{author_sort}", "name_template": "{title}",
                     "style": LOWER.as_dict(), "builtin": False}]
    org.save_preset(conn, "my STYLE", "", "{author} - {title}")  # same name: replaced
    assert [p["name_template"] for p in org.presets(conn) if not p["builtin"]] == ["{author} - {title}"]
    with pytest.raises(ValueError, match="built-in"):
        org.save_preset(conn, "lowercase: author-name_book-title", "", "{title}")
    with pytest.raises(ValueError, match="unknown field"):
        org.save_preset(conn, "Bad", "", "{autor}")
    org.apply_preset(conn, "Lowercase: author-name_book-title")
    assert org.templates(conn) == ("{category}", "{author} - {title}") and org.name_style(conn) == LOWER
    assert org.delete_preset(conn, "My style") and not org.delete_preset(conn, "My style")
    with pytest.raises(ValueError):
        org.delete_preset(conn, "Lowercase: author-name_book-title")


def test_empty_folder_template_means_library_root(conn):
    save_templates(conn, "", "{title}")
    assert org.templates(conn) == ("", "{title}")


def test_consolidate_a_part_at_a_time(conn, tmp_path):
    for i, (t, a) in enumerate([("Dune", "Frank Herbert"), ("Neuromancer", "William Gibson"), ("Os Maias", "Eça de Queirós")]):
        make_epub(tmp_path / "src" / f"b{i}.epub", title=t, authors=[a], body=str(i))
    scan(conn, tmp_path / "src", name="Disk")
    shas = {r["title"]: r["sha256"] for r in conn.execute("SELECT title, sha256 FROM files")}
    lib = tmp_path / "lib"
    plan = build_plan(conn, lib, only={shas["Dune"]}, scope="list 'x'")
    assert [i.title for i in plan.items] == ["Dune"] and plan.summary()["scope"] == "list 'x'"
    run_plan(conn, plan)
    assert len(list(lib.rglob("*.epub"))) == 1
    # another part: the first one is not touched and not reported as unwanted
    plan = build_plan(conn, lib, only={shas["Neuromancer"]})
    assert [i.title for i in plan.items] == ["Neuromancer"] and plan.extras == []
    run_plan(conn, plan)
    full = build_plan(conn, lib)
    assert {i.title: i.action for i in full.items} == {"Dune": "present", "Neuromancer": "present", "Os Maias": "copy"}


def test_long_title_is_shortened_but_author_kept():
    from shelfwise.organize import MAX_STEM, NameStyle

    long = ("The Extraordinarily Long and Detailed History of Everything That Ever Happened in the Kingdom "
            "of Portugal and Its Many Overseas Territories: Volume One, The Beginnings")
    v = book_fields(_row(title=long, authors="José Saramago", year=2001), None)
    for tpl, end in (("{title} - {author}", " - José Saramago"), ("{short_title} - {author}[ ({year})]", " - José Saramago (2001)")):
        stem = target_path("", tpl, v).rsplit(".", 1)[0]
        assert stem.endswith(end) and len(stem) <= MAX_STEM and stem.startswith("The Extraordinarily Long")
    style = NameStyle.from_dict({"case": "lower", "spaces": "-", "separator": "_", "strip_accents": True})
    stem = target_path("", "{title} - {author}", v, style).rsplit(".", 1)[0]
    assert stem.endswith("_jose-saramago") and len(stem) <= MAX_STEM
    assert target_path("", "{title} - {author}", book_fields(_row(), None)) == "Dune - Frank Herbert.epub"


def test_an_unrecorded_copy_under_an_old_name_is_moved_not_copied_again(conn, lib):
    """A book copied earlier under another title/category, which the catalog does
    not know about (e.g. a new catalog), is moved to its new name: one copy only."""
    keep_versions(conn, [_sha(conn, "dune.epub")])
    sha = _sha(conn, "neuromancer.epub")
    cats.set_manual(conn, [sha], "Development")
    dest = lib / "library"
    run_plan(conn, build_plan(conn, dest))
    old = dest / "Development/William Gibson - Neuromancer (1984).epub"
    assert old.exists()
    conn.execute("DELETE FROM library_copies")  # the catalog forgot the copies
    conn.commit()
    cats.set_manual(conn, [sha], "Development/Java")
    plan = build_plan(conn, dest, only={sha})
    item = plan.items[0]
    assert item.action == "adopt" and item.current == "Development/William Gibson - Neuromancer (1984).epub"
    res = run_plan(conn, plan)
    assert res["renamed"] == 1 and res["copied"] == 0
    assert not old.exists()
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*Neuromancer*")) == [
        "Development/Java/William Gibson - Neuromancer (1984).epub"]
    assert build_plan(conn, dest, only={sha}).items[0].action == "present"


def test_a_different_file_of_the_same_size_is_not_moved(conn, lib):
    sha = _sha(conn, "neuromancer.epub")
    dest = lib / "library"
    dest.mkdir()
    size = conn.execute("SELECT size FROM files WHERE sha256 = ?", (sha,)).fetchone()[0]
    (dest / "other.epub").write_bytes(b"x" * size)
    plan = build_plan(conn, dest, only={sha})
    assert plan.items[0].action == "adopt"
    res = run_plan(conn, plan)
    assert res["copied"] == 1 and (dest / "other.epub").exists()


def test_library_inside_a_scanned_drive_stays_in_step_with_the_catalog(conn, tmp_path):
    """Hugo's case: the library is on the scanned disk. A new category moves the
    library copy; the catalog must follow without a rescan, and keep the category."""
    drive = tmp_path / "F"
    make_epub(drive / "Ebooks" / "fab.epub", title="A Fabulous Failure", authors=["Ann Smith"])
    scan(conn, drive, name="WD")
    save_templates(conn, "{category}", "{author} - {title}")
    dest = drive / "Library"
    sha = _sha(conn, "fab.epub")
    cats.set_manual(conn, [sha], "Old")
    assert run_plan(conn, build_plan(conn, dest))["copied"] == 1
    # the copy is in the catalog at once (it landed in a scanned folder)
    rel = {r["rel_path"].split("F/", 1)[1] for r in conn.execute("SELECT rel_path FROM files WHERE missing = 0")}
    assert rel == {"Ebooks/fab.epub", "Library/Old/Ann Smith - A Fabulous Failure.epub"}

    cats.set_manual(conn, [sha], "New category")
    res = run_plan(conn, build_plan(conn, dest))
    assert (res["renamed"], res["failed"]) == (1, 0)
    rel = {r["rel_path"].split("F/", 1)[1] for r in conn.execute("SELECT rel_path FROM files WHERE missing = 0")}
    assert rel == {"Ebooks/fab.epub", "Library/New category/Ann Smith - A Fabulous Failure.epub"}
    # nothing for a rescan to fix, and the category is kept
    res = scan(conn, drive, name="WD")
    assert (res.added, res.moved, res.missing, res.updated) == (0, 0, 0, 0)
    assert conn.execute("SELECT category FROM book_categories WHERE sha256 = ?", (sha,)).fetchone()[0] == "New category"
    # undo puts the catalog back too
    undo_run(conn, dest)
    rel = {r["rel_path"].split("F/", 1)[1] for r in conn.execute("SELECT rel_path FROM files WHERE missing = 0")}
    assert rel == {"Ebooks/fab.epub", "Library/Old/Ann Smith - A Fabulous Failure.epub"}
    undo_run(conn, dest)
    rel = {r["rel_path"].split("F/", 1)[1] for r in conn.execute("SELECT rel_path FROM files WHERE missing = 0")}
    assert rel == {"Ebooks/fab.epub"}


def test_a_library_outside_scanned_folders_adds_nothing_to_the_catalog(conn, lib):
    n = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    run_plan(conn, build_plan(conn, lib / "library"))
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == n


def test_copy_reads_from_another_library_when_the_drive_copy_is_gone(conn, lib):
    first = lib / "library1"
    run_plan(conn, build_plan(conn, first))
    (lib / "a" / "neuromancer.epub").unlink()  # deleted after it was copied; no rescan
    plan = build_plan(conn, lib / "library2")
    [item] = [i for i in plan.items if i.title == "Neuromancer"]
    assert item.action == "copy" and str(first) in item.source_path
    assert any("other library" in n for n in item.notes)
    res = run_plan(conn, plan)
    assert res["failed"] == 0 and res["unavailable"] == 0


def test_a_file_changed_by_another_program_is_read_again_not_blocked(conn, tmp_path):
    """Hugo's case: Calibre opened the EPUB and wrote 42 bytes into it. Copy to
    library read it again by itself, kept the category and title, and copied it."""
    from shelfwise import bookinfo

    drive = tmp_path / "E"
    book = make_epub(drive / "Ebooks" / "goto10.epub", title="Goto 10", authors=["Steven Goodwin"])
    scan(conn, drive / "Ebooks", name="WD")
    sha = _sha(conn, "goto10.epub")
    cats.set_manual(conn, [sha], "Computing/History")
    bookinfo.set_info(conn, [sha], title="Goto 10 (my title)")
    with open(book, "ab") as fh:
        fh.write(b"\0" * 42)  # a reader wrote into it

    plan = build_plan(conn, drive / "Library", only={sha}, scope="selection")
    [item] = plan.items
    new_sha = plan.refreshed[sha]
    assert item.action == "copy" and item.sha256 == new_sha and item.category == "Computing/History"
    assert item.title == "Goto 10 (my title)" and plan.summary()["refreshed"] == 1
    res = run_plan(conn, plan)
    assert (res["copied"], res["failed"], res["unavailable"]) == (1, 0, 0)
    assert scan(conn, drive / "Ebooks", name="WD").updated == 0  # nothing left for a scan to fix


def test_a_book_already_in_the_library_is_not_copied_twice_after_it_changed(conn, tmp_path):
    drive = tmp_path / "E"
    book = make_epub(drive / "Ebooks" / "goto10.epub", title="Goto 10", authors=["Steven Goodwin"])
    scan(conn, drive / "Ebooks", name="WD")
    dest = drive / "Library"
    assert run_plan(conn, build_plan(conn, dest))["copied"] == 1
    with open(book, "ab") as fh:
        fh.write(b"\0" * 42)  # read in Calibre after it was copied
    plan = build_plan(conn, dest)
    assert [i.action for i in plan.items] == ["present"] and plan.refreshed
    assert len(list(dest.rglob("*.epub"))) == 1


def test_scope_books_and_preview_targets(conn, lib, tmp_path):
    dest = tmp_path / "wizard-lib"
    plain = org.PLAIN
    books = org.scope_books(conn, dest)
    assert books and {b["state"] for b in books} == {"copy"}
    before = org.preview_targets(books, "{category}", "{title}", plain)
    assert before["copying"] == len(books) == sum(f["books"] for f in before["folders"])

    first = books[0]
    org.save_templates(conn, "{category}", "{title}")
    org.run_plan(conn, org.build_plan(conn, dest, only={first["sha256"]}))
    now = {b["sha256"]: b for b in org.scope_books(conn, dest)}
    assert now[first["sha256"]]["state"] == "there"
    same = org.preview_targets(list(now.values()), "{category}", "{title}", plain)
    assert (same["staying"], same["renaming"]) == (1, 0)
    other = org.preview_targets(list(now.values()), "", "{title} x", plain)
    assert (other["staying"], other["renaming"]) == (0, 1)
    assert [f["current"] for f in other["files"] if f["rename"]] == [now[first["sha256"]]["library_path"]]

    # deleted from the library by hand: it is copied again
    (dest / now[first["sha256"]]["library_path"]).unlink()
    assert org.scope_books(conn, dest, {first["sha256"]})[0]["state"] == "copy"


def test_library_folders(tmp_path):
    root = tmp_path / "L"
    assert org.library_folders(root)["exists"] is False
    (root / ".shelfwise").mkdir(parents=True)
    (root / "Dev" / "Python").mkdir(parents=True)
    (root / "Dev" / "Python" / "a.epub").write_bytes(b"x")
    (root / "Dev" / "Python" / "cover.jpg").write_bytes(b"x")
    d = org.library_folders(root)
    assert d["reachable"] and not d["truncated"]
    assert {f["path"]: f["books"] for f in d["folders"]} == {"": 0, "Dev": 0, "Dev/Python": 1}
    assert org.library_folders(root, limit=1)["truncated"]


def _in_library(dest):
    return sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.epub"))


@pytest.fixture
def filled(conn, lib):
    keep_versions(conn, [_sha(conn, "dune.epub")])
    run_plan(conn, build_plan(conn, lib / "library"))
    return lib / "library"


def test_update_moves_the_library_copy_after_an_edit_and_can_be_undone(conn, filled):
    sha = _sha(conn, "neuromancer.epub")
    before = _in_library(filled)
    assert library_updates(conn).items == []
    cats.set_manual(conn, [sha], "Novels")
    bookinfo.set_info(conn, [sha], authors="W. Gibson")
    [(item, _)] = library_updates(conn, [sha]).items
    assert (item.current, item.target) == ("Uncategorized/William Gibson - Neuromancer (1984).epub",
                                           "Novels/W. Gibson - Neuromancer (1984).epub")
    res = update_library(conn, [sha])
    assert (res["renamed"], res["failed"]) == (1, 0)
    assert _in_library(filled) == ["Novels/W. Gibson - Neuromancer (1984).epub",
                                   "Uncategorized/Frank Herbert - Dune (1965).epub"]
    assert library_updates(conn).items == []
    assert build_plan(conn, filled).summary()["present"] == 2  # the wizard agrees: nothing left to do
    assert update_library(conn, [sha])["renamed"] == 0
    assert undo_run(conn, filled)["restored"] == 1
    assert _in_library(filled) == before
    assert len(library_updates(conn).items) == 1  # the edit itself stays, so it is offered again


def test_update_never_adds_books_and_ignores_edits_that_do_not_show(conn, filled):
    neuro, other = _sha(conn, "neuromancer.epub"), _sha(conn, "dune-v2.epub")
    bookinfo.set_info(conn, [neuro], authors="William Gibson; Someone Else")  # the name has the first author only
    cats.set_manual(conn, [other], "Novels")  # discarded, so not in the library
    assert library_updates(conn, [neuro, other]).items == []
    before = _in_library(filled)
    assert update_library(conn, [neuro, other])["renamed"] == 0
    assert _in_library(filled) == before and len(history(conn, filled)) == 1


def test_update_keeps_the_templates_the_copy_was_made_with(conn, filled):
    sha = _sha(conn, "neuromancer.epub")
    save_templates(conn, "", "{title}")  # chosen, but no copy made with it yet
    assert library_updates(conn).items == []
    cats.set_manual(conn, [sha], "Novels")
    update_library(conn, [sha])
    assert "Novels/William Gibson - Neuromancer (1984).epub" in _in_library(filled)


def test_update_numbers_a_taken_name_and_swaps_names(conn, filled):
    dune, neuro = _sha(conn, "dune.epub"), _sha(conn, "neuromancer.epub")
    contents = {p.name: p.read_bytes() for p in filled.rglob("*.epub")}
    bookinfo.set_info(conn, [dune], title="Neuromancer", authors="William Gibson")
    conn.execute("UPDATE files SET year = 1984 WHERE sha256 = ?", (dune,))
    update_library(conn, [dune])
    assert _in_library(filled) == ["Uncategorized/William Gibson - Neuromancer (1984) (2).epub",
                                   "Uncategorized/William Gibson - Neuromancer (1984).epub"]
    assert library_updates(conn).items == []  # the number is not a difference
    undo_run(conn, filled)
    bookinfo.set_info(conn, [neuro], title="Dune", authors="Frank Herbert")
    conn.execute("UPDATE files SET year = 1965 WHERE sha256 = ?", (neuro,))
    assert update_library(conn, [dune, neuro])["renamed"] == 2
    folder = filled / "Uncategorized"
    assert (folder / "Frank Herbert - Dune (1965).epub").read_bytes() == contents["William Gibson - Neuromancer (1984).epub"]
    assert (folder / "William Gibson - Neuromancer (1984).epub").read_bytes() == contents["Frank Herbert - Dune (1965).epub"]


def test_update_when_the_library_is_not_connected_or_the_copy_is_gone(conn, filled):
    sha = _sha(conn, "neuromancer.epub")
    cats.set_manual(conn, [sha], "Novels")
    away = filled.with_name("unplugged")
    filled.rename(away)
    todo = library_updates(conn, [sha])
    assert not todo.reachable and len(todo.items) == 1
    with pytest.raises(OrganizeError, match="connect its drive"):
        update_library(conn, [sha])
    assert not filled.exists()  # nothing is created in its place
    away.rename(filled)
    (filled / "Uncategorized/William Gibson - Neuromancer (1984).epub").unlink()
    assert library_updates(conn, [sha]).items == []


def test_update_works_when_the_original_is_gone_or_was_changed(conn, filled, lib):
    sha = _sha(conn, "neuromancer.epub")
    make_epub(lib / "a" / "neuromancer.epub", title="Neuromancer", authors=["William Gibson"], year="1984",
              body="annotated by another program")
    scan(conn, lib / "a", name="A")
    new = _sha(conn, "neuromancer.epub")
    assert new != sha
    cats.set_manual(conn, [new], "Novels")
    assert update_library(conn, [new])["renamed"] == 1
    (lib / "a" / "neuromancer.epub").unlink()
    scan(conn, lib / "a", name="A")
    cats.set_manual(conn, [new], "Classics")
    assert update_library(conn, [new])["renamed"] == 1
    assert "Classics/William Gibson - Neuromancer (1984).epub" in _in_library(filled)


def test_update_follows_the_first_or_all_authors_choice_in_use(conn, filled):
    sha = _sha(conn, "neuromancer.epub")
    bookinfo.set_info(conn, [sha], authors="William Gibson; Someone Else")
    assert library_updates(conn).items == []  # copied with the first author, which is still the choice
    save_templates(conn, "", "{title} - {all_authors}")
    assert update_library(conn, [sha])["renamed"] == 1  # the rest of the name stays as it was copied
    assert "Uncategorized/William Gibson & Someone Else - Neuromancer (1984).epub" in _in_library(filled)
    assert library_updates(conn).items == []
    save_templates(conn, "", "{title}")  # no author in it: no choice to follow
    assert library_updates(conn).items == []
    save_templates(conn, "", "{author_sort} - {title}")
    [(item, _)] = library_updates(conn).items
    assert item.target == "Uncategorized/William Gibson - Neuromancer (1984).epub"
