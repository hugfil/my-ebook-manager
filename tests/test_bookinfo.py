import os

from builders import make_epub, make_pdf

from shelfwise import bookinfo, db
from shelfwise.cli import main
from shelfwise.metadata import extract, junk_author, junk_title
from shelfwise.normalize import parse_filename
from shelfwise.scanner import scan

HACKING = "Hacking - Guide to Computer Hacking and Penetration Testing"


def test_junk_titles_and_authors():
    for t in ("539179712", "untitled", "Microsoft Word - notes.doc", "DK_123456", "B00X4WHP5E",
              "a1b2c3d4e5f6a7b8", "book.pdf", "", "--"):
        assert junk_title(t), t
    for t in ("Clean Code", "Catch-22", "Web 2.0", "Python 3", "A/B Testing Using Python"):
        assert not junk_title(t), t
    for a in ("Unknown", "unknown author", "admin", "user@example.com", "", "123"):
        assert junk_author(a), a
    for a in ("Rex Black", "Smith, Adam", "Westerveld, Dave"):
        assert not junk_author(a), a


def test_filename_sides():
    assert parse_filename(HACKING) == {"title": HACKING}
    assert parse_filename("Robert Martin - Clean Code (2008)") == {"year": 2008, "authors": "Robert Martin", "title": "Clean Code"}
    assert parse_filename("Clean Code - Robert C. Martin") == {"authors": "Robert C. Martin", "title": "Clean Code"}
    assert parse_filename("Ensaio sobre a Cegueira - José Saramago")["authors"] == "José Saramago"


def test_junk_embedded_metadata_falls_back_to_file_name(tmp_path):
    p = make_pdf(tmp_path / HACKING / f"{HACKING}.pdf", title="539179712", author="Unknown")
    m = extract(p, pdf_text_pages=0)
    assert m.title == HACKING
    assert m.authors == []
    assert m.source == "filename"


def test_junk_title_but_real_author_is_mixed(tmp_path):
    p = make_epub(tmp_path / "Clean Code.epub", title="9780306406157", authors=["Robert C. Martin"])
    m = extract(p)
    assert (m.title, m.authors, m.source) == ("Clean Code", ["Robert C. Martin"], "mixed")
    assert m.isbn == "9780306406157"  # an ISBN used as a title is kept as the ISBN


def test_id_file_name_uses_folder_name(tmp_path):
    p = make_pdf(tmp_path / "Clean Code - Robert C. Martin" / "539179712.pdf")
    m = extract(p, pdf_text_pages=0)
    assert (m.title, m.authors) == ("Clean Code", ["Robert C. Martin"])


def _one(conn):
    return conn.execute("SELECT * FROM files").fetchone()


def test_manual_values_survive_rescans_and_reset(conn, tmp_path):
    lib = tmp_path / "lib"
    p = make_epub(lib / "x.epub", title="Wrong", authors=["Somebody Else"])
    scan(conn, lib, name="D")
    sha = _one(conn)["sha256"]

    bookinfo.set_info(conn, [sha], title="Right Title", authors="Jane Doe; John Roe")
    r = _one(conn)
    assert (r["title"], r["authors"], r["meta_source"]) == ("Right Title", "Jane Doe & John Roe", "manual")

    # changed file content keeps a different hash; same content rescanned with a newer extractor:
    conn.execute("UPDATE files SET meta_version = 0")
    scan(conn, lib, name="D")
    assert _one(conn)["title"] == "Right Title"

    # only the author forgotten: title stays, author comes back from the file
    bookinfo.set_info(conn, [sha], authors="")
    r = _one(conn)
    assert (r["title"], r["authors"]) == ("Right Title", "Somebody Else")

    bookinfo.reset(conn, [sha])
    r = _one(conn)
    assert (r["title"], r["authors"], r["meta_source"]) == ("Wrong", "Somebody Else", "embedded")
    assert p.exists()


def test_new_copy_of_edited_book_gets_manual_title(conn, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_epub(a / "x.epub", title="Wrong")
    scan(conn, a, name="D")
    sha = _one(conn)["sha256"]
    bookinfo.set_info(conn, [sha], title="Right")
    b.mkdir()
    (b / "copy.epub").write_bytes((a / "x.epub").read_bytes())
    scan(conn, b, name="D")
    assert {r[0] for r in conn.execute("SELECT title FROM files")} == {"Right"}


def test_use_filename_and_reset_when_drive_offline(conn, tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "Clean Code - Robert C. Martin.epub", title="Wrong", authors=["Unknown Person"])
    make_epub(lib / f"{HACKING}.epub", title="Other", authors=["Unknown"], body="2")
    scan(conn, lib, name="D")
    shas = [r[0] for r in conn.execute("SELECT sha256 FROM files ORDER BY filename")]
    assert bookinfo.use_filename(conn, shas) == {"changed": 2, "skipped": 0}
    got = {r["filename"]: (r["title"], r["authors"]) for r in conn.execute("SELECT * FROM files")}
    assert got["Clean Code - Robert C. Martin.epub"] == ("Clean Code", "Robert C. Martin")
    assert got[f"{HACKING}.epub"] == (HACKING, None)  # "Unknown" placeholder dropped

    # drive not connected: reset uses the file name and refreshes at the next scan
    # (no id either, or Windows would find the drive again under its letter)
    conn.execute("UPDATE volumes SET last_mount = ?, volume_uuid = NULL", (str(tmp_path / "gone"),))
    bookinfo.reset(conn, shas[:1])
    r = conn.execute("SELECT * FROM files WHERE sha256 = ?", (shas[0],)).fetchone()
    assert (r["title"], r["meta_source"], r["meta_version"]) == ("Clean Code", "filename", 0)


def test_cli_book(conn, tmp_path, capsys):
    lib = tmp_path / "lib"
    make_epub(lib / "Real Title.epub", title="Wrong")
    db_path = str(tmp_path / "catalog.sqlite")
    scan(conn, lib, name="D")
    fid = str(_one(conn)["id"])
    assert main(["--db", db_path, "book", "set", fid, "--title", "Right", "--authors", "Ann Lee"]) == 0
    assert (_one(conn)["title"], _one(conn)["authors"]) == ("Right", "Ann Lee")
    assert main(["--db", db_path, "book", "reset", fid]) == 0
    assert _one(conn)["title"] == "Wrong"
    assert main(["--db", db_path, "book", "from-filename", fid]) == 0
    assert _one(conn)["title"] == "Real Title"
    assert os.path.exists(lib / "Real Title.epub")


def test_several_authors_are_written_one_way(tmp_path):
    lib = tmp_path / "lib"
    make_epub(lib / "a.epub", title="Dune Tales", authors=["Ann One", "Bob Two"])
    make_epub(lib / "b.epub", title="Python Tales", authors=["Ann One & Bob Two"], body="2")
    make_epub(lib / "c.epub", title="Java Tales", authors=["Ann One"], body="3")
    path = tmp_path / "catalog.sqlite"
    conn = db.connect(path)
    scan(conn, lib, name="A")
    sha = conn.execute("SELECT sha256 FROM files WHERE filename = 'c.epub'").fetchone()[0]

    def written():
        return {r[0] for r in conn.execute("SELECT authors FROM files UNION SELECT authors FROM book_edits")}

    for typed in ("Ann One; Bob Two", "Ann One & Bob Two", " Ann One ;Bob  Two; "):
        bookinfo.set_info(conn, [sha], authors=typed)
        assert written() == {"Ann One & Bob Two"}
    # a catalog of an older version is brought over when it is opened
    conn.execute("UPDATE files SET authors = 'Ann One; Bob Two'")
    conn.execute("UPDATE book_edits SET authors = 'Ann One; Bob Two'")
    conn.execute("PRAGMA user_version = 7")
    conn.commit()
    conn.close()
    conn = db.connect(path)
    assert written() == {"Ann One & Bob Two"}
    conn.close()
