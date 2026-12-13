"""Build tiny but valid ebook files for tests."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape


def make_epub(path: Path, title="A Book", authors=("Jane Doe",), isbn=None, year="2010",
              lang="en", publisher="Pub", body="Hello", subjects=()) -> Path:
    title, publisher = escape(title), escape(publisher)
    creators = "".join(f'<dc:creator opf:role="aut">{escape(a)}</dc:creator>' for a in authors)
    ident = f'<dc:identifier opf:scheme="ISBN">{isbn}</dc:identifier>' if isbn else ""
    ident += "".join(f"<dc:subject>{escape(x)}</dc:subject>" for x in subjects)
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>{title}</dc:title>{creators}{ident}
    <dc:identifier id="id">urn:uuid:1234</dc:identifier>
    <dc:publisher>{publisher}</dc:publisher><dc:date>{year}-01-01</dc:date>
    <dc:language>{lang}</dc:language>
  </metadata>
  <manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c"/></spine>
</package>"""
    container = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/c.xhtml", f"<html><body><p>{body}</p></body></html>")
    return path


def make_pdf(path: Path, title=None, author=None, page_text="", pages=1, keywords=None) -> Path:
    """Hand-written PDF so the first page can carry real, extractable text."""
    objs: list[bytes] = []
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode())
    font_num = 3 + 2 * pages
    for i in range(pages):
        text = page_text if i == 0 else f"Page {i + 1}"
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_num} 0 R >> >> >>".encode()
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    info = []
    if title:
        info.append(f"/Title ({title})")
    if author:
        info.append(f"/Author ({author})")
    if keywords:
        info.append(f"/Keywords ({keywords})")
    objs.append(f"<< {' '.join(info)} /CreationDate (D:20150101000000) >>".encode())
    info_num = len(objs)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {info_num} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


def make_mobi(path: Path, title="A Book", authors=("Jane Doe",), isbn=None, publisher=None,
              pubdate=None, text=b"Hello world", subjects=()) -> Path:
    exth_records = [(105, s.encode()) for s in subjects]
    for a in authors:
        exth_records.append((100, a.encode()))
    if publisher:
        exth_records.append((101, publisher.encode()))
    if isbn:
        exth_records.append((104, isbn.encode()))
    if pubdate:
        exth_records.append((106, pubdate.encode()))
    exth_body = b"".join(struct.pack(">II", t, len(d) + 8) + d for t, d in exth_records)
    exth = b"EXTH" + struct.pack(">II", 12 + len(exth_body), len(exth_records)) + exth_body
    exth += b"\x00" * ((4 - len(exth) % 4) % 4)

    mobi_len = 232
    full_name = title.encode()
    full_name_off = 16 + mobi_len + len(exth)
    palmdoc = struct.pack(">HHIHHHH", 1, 0, len(text), 1, 4096, 0, 0)
    mobi = bytearray(mobi_len)
    mobi[0:4] = b"MOBI"
    struct.pack_into(">III", mobi, 4, mobi_len, 2, 65001)
    struct.pack_into(">II", mobi, 68, full_name_off, len(full_name))
    struct.pack_into(">I", mobi, 112, 0x40)
    rec0 = palmdoc + bytes(mobi) + exth + full_name + b"\x00\x00"
    rec1 = text

    header_len = 78 + 8 * 2 + 2
    off0 = header_len
    off1 = off0 + len(rec0)
    name = title.encode()[:31].ljust(32, b"\x00")
    pdb = bytearray(name)
    pdb += struct.pack(">HHIIIIII", 0, 0, 0, 0, 0, 0, 0, 0)
    pdb += b"BOOKMOBI"
    pdb += struct.pack(">IIH", 0, 0, 2)
    pdb += struct.pack(">IBBBB", off0, 0, 0, 0, 0)
    pdb += struct.pack(">IBBBB", off1, 0, 0, 0, 1)
    pdb += b"\x00\x00"
    assert len(pdb) == header_len
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(pdb) + rec0 + rec1)
    return path


def make_fb2(path: Path, title="A Book", first="Jane", last="Doe", isbn=None, year="2001") -> Path:
    isbn_xml = f"<isbn>{isbn}</isbn>" if isbn else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
 <description>
  <title-info><author><first-name>{first}</first-name><last-name>{last}</last-name></author>
   <book-title>{title}</book-title><lang>pt</lang></title-info>
  <publish-info><publisher>Editora</publisher><year>{year}</year>{isbn_xml}</publish-info>
 </description>
 <body><section><p>Texto</p></section></body>
</FictionBook>""",
        encoding="utf-8",
    )
    return path
