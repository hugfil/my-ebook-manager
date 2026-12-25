import io
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

import pytest
from builders import make_epub, make_fb2, make_mobi, make_pdf
from PIL import Image

from shelfwise import calibre, db
from shelfwise.bookinfo import set_info
from shelfwise.categories import set_manual
from shelfwise.cli import main
from shelfwise.organize import OrganizeError, build_plan, deletable, remember_dest, run_plan
from shelfwise.scanner import SCAN_CALIBRE, ScanError, scan

DC = "{http://purl.org/dc/elements/1.1/}"


def rich_epub(path, **kw):
    """An EPUB with a cover, a description and a series."""
    make_epub(path, **kw)
    img = io.BytesIO()
    Image.new("RGB", (900, 1400), "teal").save(img, "JPEG")
    with zipfile.ZipFile(path) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    text = files["OEBPS/content.opf"].decode()
    text = text.replace("</metadata>", "<dc:description>&lt;p&gt;Sand &amp;amp; spice&lt;/p&gt;</dc:description>"
                        '<meta name="calibre:series" content="Dune &amp; co"/><meta name="calibre:series_index" content="2"/>'
                        '<meta name="cover" content="img"/></metadata>')
    text = text.replace("<manifest>", '<manifest><item id="img" href="c.jpg" media-type="image/jpeg"/>')
    files["OEBPS/content.opf"] = text.encode()
    files["OEBPS/c.jpg"] = img.getvalue()
    with zipfile.ZipFile(path, "w") as zf:
        for n, data in files.items():
            zf.writestr(n, data)
    return path


def sha(conn, name):
    return conn.execute("SELECT sha256 FROM files WHERE filename = ?", (name,)).fetchone()[0]


@pytest.fixture
def books(conn, tmp_path):
    a = tmp_path / "a"
    rich_epub(a / "dune.epub", title="dune_v2", authors=["fherbert"], isbn="9780306406157")
    make_pdf(a / "dune.pdf", title="Dune", author="Frank Herbert")
    make_epub(a / "clean.epub", title="Clean Code", authors=["Robert Martin"])
    scan(conn, a, name="A")
    for n in ("dune.epub", "dune.pdf"):
        set_info(conn, [sha(conn, n)], title="Dune: Messiah", authors="Frank Herbert & Rui Costa e Silva")
        set_manual(conn, [sha(conn, n)], "Development/.NET, old")
    return a


def copy_to_library(conn, dest, only=None):
    run_plan(conn, build_plan(conn, dest, only=only))
    remember_dest(conn, build_plan(conn, dest))


@pytest.fixture
def library(conn, books, tmp_path):
    copy_to_library(conn, tmp_path / "lib")
    return tmp_path / "lib"


def details(folder):
    root = ET.parse(folder / "metadata.opf").getroot()
    return {tag: [e.text for e in root.iter(DC + tag)] for tag in ("title", "creator", "subject", "description")}


def test_export_puts_the_formats_and_your_details_together(conn, books, library, tmp_path):
    out = tmp_path / "out"
    res = calibre.export(conn, out)
    assert (res["books"], res["files"], res["failed"], res["undecided"]) == (2, 3, 0, 1)
    dune = out / "Dune - Messiah - Frank Herbert"
    assert sorted(p.name for p in dune.iterdir()) == [
        "Dune - Messiah - Frank Herbert.epub", "Dune - Messiah - Frank Herbert.pdf", "cover.jpg", "metadata.opf"]
    assert (dune / f"{dune.name}.epub").read_bytes() == (books / "dune.epub").read_bytes()
    assert details(dune) == {"title": ["Dune: Messiah"], "creator": ["Frank Herbert", "Rui Costa e Silva"],
                             "subject": ["Development.NET old"], "description": ["<p>Sand &amp; spice</p>"]}
    text = (dune / "metadata.opf").read_text(encoding="utf-8")
    assert 'opf:scheme="calibre"' in text and 'content="Dune &amp; co"' in text and "9780306406157" in text
    assert Image.open(dune / "cover.jpg").size == (900, 1400)


def test_second_version_in_a_format_and_unsure_matches_stay_apart(conn, tmp_path):
    make_epub(tmp_path / "a/1.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "a/2.epub", title="Dune", authors=["Frank Herbert"], body="v2")
    make_epub(tmp_path / "a/3.epub", title="The Art of Programming 1", authors=["Donald Knuth"])
    make_pdf(tmp_path / "a/4.pdf", title="The Art of Programming 2", author="Donald Knuth")
    scan(conn, tmp_path / "a", name="A")
    copy_to_library(conn, tmp_path / "lib")
    res = calibre.export(conn, tmp_path / "out")
    assert (res["books"], res["files"], res["failed"]) == (4, 4, 0)
    assert (tmp_path / "out/Dune - Frank Herbert (2)/Dune - Frank Herbert (2).epub").is_file()


def test_only_what_is_in_the_library_is_listed(conn, books, tmp_path):
    lib, epub, pdf = tmp_path / "lib", sha(conn, "dune.epub"), sha(conn, "dune.pdf")
    with pytest.raises(OrganizeError, match="library folder"):
        calibre.export(conn, tmp_path / "out")
    copy_to_library(conn, lib, {epub, sha(conn, "clean.epub")})
    make_epub(books / "dune2.epub", title="Dune: Messiah", authors=["Frank Herbert"], body="second edition")
    scan(conn, books, name="A")

    def listed():
        return [(b["title"], b["formats"], b["undecided"]) for b in calibre.choices(conn)]

    # neither the PDF nor the second edition is in the library
    both = [("Clean Code", ["epub"], False), ("Dune: Messiah", ["epub"], False)]
    assert listed() == both
    assert pdf in calibre.choices(conn)[1]["contents"]  # a list with the PDF has this book
    assert calibre.export(conn, tmp_path / "out")["files"] == 2
    assert calibre.export(conn, tmp_path / "out", {epub})["files"] == 1
    db.set_decisions(conn, [pdf], [epub])  # decided after the copy: the EPUB is still what is there
    assert listed() == both
    next(lib.rglob("Robert*.epub")).unlink()
    assert listed() == both[1:]


def test_books_whose_originals_left_the_catalog_keep_your_details(conn, library, tmp_path):
    from shelfwise.covers import cover

    before = calibre.choices(conn)
    dune = next(b["id"] for b in before if b["title"].startswith("Dune"))
    db.remove_volume(conn, "A")
    after = {(b["title"], b["authors"], b["category"]) for b in calibre.choices(conn)}
    assert after == {(b["title"], b["authors"], b["category"]) for b in before}
    assert cover(tmp_path / "catalog.sqlite", dune)
    assert calibre.export(conn, tmp_path / "out")["files"] == 3


def test_clear_deletes_only_what_the_export_wrote(conn, books, library, tmp_path):
    out = tmp_path / "out"
    calibre.export(conn, out)
    mine = out / "Clean Code - Robert Martin" / "notes.txt"
    mine.write_text("mine")
    changed = out / "Dune - Messiah - Frank Herbert" / "metadata.opf"
    changed.write_text("edited")
    res = calibre.clear(out)
    assert res["kept"] == 1 and mine.is_file() and changed.is_file()
    mine.unlink(), changed.unlink()
    calibre.export(conn, out)  # its folders are still there, empty: used again
    calibre.export(conn, out)  # replaces the one before
    assert calibre.clear(out)["kept"] == 0
    assert not out.exists()
    with pytest.raises(OrganizeError, match="not a folder exported"):
        calibre.clear(books)
    assert (books / "dune.epub").is_file()


def test_the_list_of_an_export_cannot_reach_other_files(conn, books, library, tmp_path):
    out = tmp_path / "out"
    calibre.export(conn, out)
    victim = books / "dune.epub"
    with open(out / calibre.MARKER, "a") as fh:
        fh.write(f'["../a/dune.epub", {victim.stat().st_size}]\n["{victim}", {victim.stat().st_size}]\n["cut sh')
    calibre.clear(out)
    assert victim.is_file()


def test_folders_that_are_refused(conn, books, tmp_path):
    (tmp_path / "cal").mkdir()
    (tmp_path / "cal/metadata.db").write_bytes(b"")
    for folder, why in ((books, "other files"), (tmp_path / "cal/x", "Calibre library"), ("", "choose a folder")):
        with pytest.raises(OrganizeError, match=why):
            calibre.export(conn, folder)
    with pytest.raises(OrganizeError, match="Calibre library"):
        build_plan(conn, tmp_path / "cal" / "Books")
    copy_to_library(conn, tmp_path / "lib")
    with pytest.raises(OrganizeError, match="outside your library"):
        calibre.export(conn, tmp_path / "lib" / "x")
    shutil.rmtree(books)  # the originals are not needed
    assert calibre.export(conn, tmp_path / "out")["files"] == 3


def test_an_export_that_stops_leaves_no_half_book_and_can_be_cleared(conn, books, library, tmp_path):
    out = tmp_path / "out"

    def stop(event, item):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        calibre.export(conn, out, progress=stop)
    calibre.clear(out)
    assert not out.exists()
    clean = next(library.rglob("Robert*.epub"))
    data = bytearray(clean.read_bytes())
    data[50] ^= 255  # same size, other content
    clean.write_bytes(data)
    res = calibre.export(conn, out)
    assert res["failed"] == 1 and res["books"] == 1 and not (out / "Clean Code - Robert Martin").exists()


def test_scans_skip_an_export(conn, books, library, tmp_path):
    calibre.export(conn, tmp_path / "all" / "out")
    make_epub(tmp_path / "all" / "x.epub", title="X")
    assert scan(conn, tmp_path / "all", name="B").added == 1


def test_books_of_a_calibre_library_are_not_offered_for_deletion(conn, books, tmp_path):
    book = tmp_path / "cal/Robert Martin/Clean Code (7)/Clean Code - Robert Martin.epub"
    book.parent.mkdir(parents=True)
    shutil.copy(books / "clean.epub", book)
    (tmp_path / "cal/metadata.db").write_bytes(b"")
    res = scan(conn, tmp_path, name="All")
    assert res.calibre == [str(tmp_path / "cal")] and "(7)" not in str([tuple(r) for r in conn.execute("SELECT rel_path FROM files")])
    with pytest.raises(ScanError, match="Calibre library"):
        scan(conn, book.parent, name="Calibre")
    db.remove_volume(conn, "All")
    db.set_setting(conn, SCAN_CALIBRE, "1")
    scan(conn, tmp_path / "cal", name="Calibre")
    run_plan(conn, build_plan(conn, tmp_path / "lib"))
    rep = deletable(conn, tmp_path / "lib")
    assert rep["in_calibre"] == 1 and rep["count"] == 3
    assert not any("(7)" in f["rel_path"] for f in rep["files"])
    (tmp_path / "cal/metadata.db").unlink()  # a folder that only looks like it
    assert deletable(conn, tmp_path / "lib")["in_calibre"] == 0


def test_description_and_series_of_other_formats(tmp_path):
    from shelfwise.metadata import extract

    fb2 = make_fb2(tmp_path / "x.fb2")
    fb2.write_text(fb2.read_text(encoding="utf-8").replace(
        "<lang>pt</lang>", '<annotation><p>Um</p><p>dois</p></annotation><lang>pt</lang><sequence name="S" number="3"/>'), encoding="utf-8")
    meta = extract(fb2)
    assert (meta.description, meta.series, meta.series_index) == ("Um dois", "S", 3)
    assert extract(make_mobi(tmp_path / "x.mobi")).description is None


def test_cli(conn, books, library, tmp_path, capsys):
    dbp = str(tmp_path / "catalog.sqlite")
    assert main(["--db", dbp, "calibre", "export", str(tmp_path / "out"), "--category", "Development/.NET, old"]) == 0
    assert "1 book(s), 2 file(s)" in capsys.readouterr().out
    assert main(["--db", dbp, "calibre", "clear", str(tmp_path / "out")]) == 0
    assert main(["--db", dbp, "calibre", "clear", str(books)]) == 1


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("calibredb"), reason="needs Calibre")
def test_calibre_itself_reads_the_export(conn, books, library, tmp_path):
    import json

    calibre.export(conn, tmp_path / "out")
    run = ["calibredb", "--with-library", str(tmp_path / "cal")]
    subprocess.run([*run, "add", "-r", "-1", str(tmp_path / "out")], check=True, capture_output=True)
    out = subprocess.run([*run, "list", "--for-machine", "-f", "all"], check=True, capture_output=True, text=True).stdout
    dune = next(b for b in json.loads(out) if b["title"].startswith("Dune"))
    assert dune["title"] == "Dune: Messiah" and dune["authors"] == "Frank Herbert & Rui Costa e Silva"
    assert dune["tags"] == ["Development.NET old"] and dune["series"] == "Dune & co" and dune["series_index"] == 2
    assert dune["isbn"] == "9780306406157" and "spice" in dune["comments"] and dune["cover"]
    assert sorted(f.rsplit(".", 1)[1] for f in dune["formats"]) == ["epub", "pdf"]


def test_joined_versions_are_one_record_while_undecided(conn, books, tmp_path):
    epub, clean = sha(conn, "dune.epub"), sha(conn, "clean.epub")
    copy_to_library(conn, tmp_path / "lib", {epub, clean})
    before = len(calibre.choices(conn))
    db.add_same_book(conn, [epub, clean])
    joined = [b for b in calibre.choices(conn) if {epub, clean} <= set(b["contents"])]
    assert before == 2 and joined and all(b["undecided"] for b in joined)
