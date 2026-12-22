import base64
import io
import struct
import urllib.request
import zipfile

import pytest
from builders import make_epub, make_fb2, make_mobi, make_pdf
from PIL import Image

from shelfwise import covers, db
from shelfwise.scanner import scan

RED, BLUE = (200, 30, 30), (30, 30, 200)


def picture(color=RED, size=(600, 900), fmt="JPEG", mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, fmt)
    return out.getvalue()


def shown(data):
    """(size, rough colour) of a cover."""
    im = Image.open(io.BytesIO(data))
    assert im.format == "JPEG" and im.mode == "RGB"
    return im.size, im.getpixel((im.width // 2, im.height // 2))


def is_color(data, color):
    return all(abs(a - b) < 12 for a, b in zip(shown(data)[1], color))


def epub_with(path, manifest="", metadata="", guide="", files=()):
    """The test EPUB with more things in its package."""
    make_epub(path)
    with zipfile.ZipFile(path) as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}
    opf = parts["OEBPS/content.opf"].decode()
    opf = opf.replace("</metadata>", metadata + "</metadata>").replace("<manifest>", "<manifest>" + manifest)
    parts["OEBPS/content.opf"] = opf.replace("</package>", guide + "</package>").encode()
    parts.update(files)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in parts.items():
            zf.writestr(name, data)
    return path


def test_epub3_and_epub2_covers(tmp_path):
    three = epub_with(tmp_path / "3.epub", files={"OEBPS/img/a b.jpg": picture(), "OEBPS/x.jpg": picture(BLUE)}.items(),
                      manifest='<item id="x" href="x.jpg" media-type="image/jpeg"/>'
                               '<item id="i" href="img/a%20b.jpg" media-type="image/jpeg" properties="cover-image"/>')
    data = covers.make_cover(three)
    assert shown(data)[0] == (320, 480) and is_color(data, RED)
    two = epub_with(tmp_path / "2.epub", files={"OEBPS/x.png": picture(BLUE, fmt="PNG")}.items(),
                    metadata='<meta name="cover" content="pic"/>', manifest='<item id="pic" href="x.png" media-type="image/png"/>')
    assert is_color(covers.make_cover(two), BLUE)


def test_epub_cover_page_and_first_page(tmp_path):
    page = b'<html><body><svg><image width="1" xlink:href="../img/c.jpg"/></svg></body></html>'
    guided = epub_with(tmp_path / "g.epub", files={"OEBPS/text/t.xhtml": page, "OEBPS/img/c.jpg": picture()}.items(),
                       guide='<guide><reference type="cover" href="text/t.xhtml"/></guide>')
    assert is_color(covers.make_cover(guided), RED)
    first = epub_with(tmp_path / "f.epub", files={"OEBPS/c.xhtml": b"<p><img alt='' src='p.jpg'></p>",
                                                   "OEBPS/p.jpg": picture(BLUE)}.items())
    assert is_color(covers.make_cover(first), BLUE)


def test_books_without_a_usable_cover(tmp_path):
    assert covers.make_cover(make_epub(tmp_path / "plain.epub")) is None
    tiny = epub_with(tmp_path / "tiny.epub", files={"OEBPS/cover.png": picture(size=(1, 1), fmt="PNG")}.items(),
                     manifest='<item id="cover" href="cover.png" media-type="image/png"/>')
    assert covers.make_cover(tiny) is None
    for name in ("broken.epub", "broken.pdf", "broken.mobi", "broken.fb2", "broken.cbz", "notes.txt"):
        (tmp_path / name).write_bytes(b"not a book" * 20)
        assert covers.make_cover(tmp_path / name) is None
    with pytest.raises(OSError):
        covers.make_cover(tmp_path / "gone.epub")


def test_pdf_first_page(tmp_path):
    data = covers.make_cover(make_pdf(tmp_path / "a.pdf", page_text="Hello", pages=2))
    im = Image.open(io.BytesIO(data)).convert("L")
    assert im.width == 320 and im.height in (414, 415)  # Letter page, fitted
    assert im.getextrema()[0] < 120 and im.getpixel((300, 400)) > 250  # text on white


def test_mobi_fb2_and_cbz(tmp_path):
    # the MOBI builder has two records; add a picture as the third and point EXTH 201 at it
    book = make_mobi(tmp_path / "m.mobi", publisher="OFFS")
    raw = bytearray(book.read_bytes())
    at = raw.index(struct.pack(">II", 101, 12) + b"OFFS")
    raw[at:at + 12] = struct.pack(">III", 201, 12, 0)
    (rec0,) = struct.unpack(">I", raw[78:82])
    raw[rec0 + 108:rec0 + 112] = struct.pack(">I", 2)
    raw[76:78] = struct.pack(">H", 3)
    raw[78:86] = struct.pack(">II", rec0 + 8, 0)
    (rec1,) = struct.unpack(">I", raw[86:90])
    raw[86:90] = struct.pack(">I", rec1 + 8)
    raw[94:94] = struct.pack(">II", len(raw) + 8, 2)
    book.write_bytes(bytes(raw) + picture())
    assert is_color(covers.make_cover(book), RED)

    fb2 = make_fb2(tmp_path / "f.fb2")
    text = fb2.read_text(encoding="utf-8")
    text = text.replace("<lang>", '<coverpage><image xmlns:l="http://www.w3.org/1999/xlink" l:href="#c.jpg"/></coverpage><lang>')
    text = text.replace("</FictionBook>", f'<binary id="z.jpg">AAAA</binary><binary id="c.jpg">{base64.b64encode(picture(BLUE)).decode()}</binary></FictionBook>')
    fb2.write_text(text, encoding="utf-8")
    assert is_color(covers.make_cover(fb2), BLUE)

    with zipfile.ZipFile(tmp_path / "c.cbz", "w") as zf:
        zf.writestr("p02.jpg", picture(BLUE))
        zf.writestr("p01.jpg", picture(RED))
    assert is_color(covers.make_cover(tmp_path / "c.cbz"), RED)


def test_transparent_covers_get_a_white_background(tmp_path):
    book = epub_with(tmp_path / "t.epub", files={"OEBPS/cover.png": picture((0, 0, 0, 0), fmt="PNG", mode="RGBA")}.items(),
                     manifest='<item id="cover" href="cover.png" media-type="image/png"/>')
    assert is_color(covers.make_cover(book), (255, 255, 255))


@pytest.fixture
def catalog(tmp_path):
    epub_with(tmp_path / "d" / "red.epub", files={"OEBPS/cover.jpg": picture()}.items(),
              manifest='<item id="cover" href="cover.jpg" media-type="image/jpeg"/>')
    make_epub(tmp_path / "d" / "plain.epub", title="Plain")
    dbp = tmp_path / "data" / "c.sqlite"
    conn = db.connect(dbp)
    scan(conn, tmp_path / "d", name="D")
    shas = {r["filename"]: r["sha256"] for r in conn.execute("SELECT filename, sha256 FROM files")}
    conn.close()
    return dbp, shas, tmp_path / "d"


def test_covers_are_kept_for_when_the_drive_is_away(catalog, monkeypatch):
    dbp, shas, books = catalog
    data = covers.cover(dbp, shas["red.epub"])
    assert is_color(data, RED) and covers.cover(dbp, shas["plain.epub"]) is None
    kept = sorted(p.suffix for p in (dbp.parent / "covers").rglob("*.*") if p.is_file())
    assert kept == [".jpg", ".none"]
    for p in books.iterdir():
        p.unlink()
    monkeypatch.setattr(covers, "make_cover", lambda path: pytest.fail("read again"))
    assert covers.cover(dbp, shas["red.epub"]) == data
    assert covers.cover(dbp, shas["plain.epub"]) is None


def test_unreadable_or_changed_book_is_asked_again_later(catalog):
    dbp, shas, books = catalog
    original = (books / "red.epub").read_bytes()
    (books / "red.epub").write_bytes(original + b"x")  # another content now
    with pytest.raises(covers.NotNow):
        covers.cover(dbp, shas["red.epub"])
    (books / "red.epub").write_bytes(original)
    assert is_color(covers.cover(dbp, shas["red.epub"]), RED)
    assert covers.cover(dbp, "../../secret") is None


def test_cover_address(catalog):
    import threading

    from shelfwise.server import make_server

    dbp, shas, _ = catalog
    httpd, _app = make_server(str(dbp), port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/cover/"
    try:
        with urllib.request.urlopen(base + shas["red.epub"], timeout=5) as r:
            assert r.headers["Content-Type"] == "image/jpeg" and "max-age" in r.headers["Cache-Control"]
            assert is_color(r.read(), RED)
        for name in (shas["plain.epub"], "0" * 64, "..%2Fc.sqlite"):
            with urllib.request.urlopen(base + name, timeout=5) as r:
                assert r.status == 204 and r.headers["Cache-Control"] == "no-store"
    finally:
        httpd.shutdown()
        httpd.server_close()
