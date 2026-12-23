"""Book covers, for the pages of the local UI.

A cover comes from the book file itself: the cover image an EPUB, MOBI/AZW3 or
FB2 declares, the first page of a CBZ, or the first page of a PDF drawn as an
image. Nothing is downloaded, and the book files are only read.

It is made the first time a page shows the book and kept as a small JPEG in
``covers/`` beside the catalog, named by the content's SHA-256. So identical
copies share it, and it is still there when the drive is not connected. The
folder can be deleted at any time: covers are made again when needed.
"""

from __future__ import annotations

import base64
import io
import os
import posixpath
import re
import sqlite3
import struct
import threading
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import unquote

from . import db
from .metadata import FORMATS
from .volume import file_path, volume_mounts

BOX = (320, 480)  # stored size: sharp at the largest size the pages use
QUALITY = 82
MAX_IMAGE_BYTES = 40 * 1024 * 1024  # an embedded image larger than this is not read
MAX_PIXELS = 100_000_000
VERSION = 1  # bump when covers are found or drawn differently: they are made again
_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_pdf_lock = threading.Lock()  # PDFium must not be used by two threads at once


class NotNow(Exception):
    """The cover cannot be read at this moment (drive not connected, file changed...)."""


# ------------------------------------------------------------------ the stored covers


def folder(db_path: str | os.PathLike | None) -> Path:
    base = Path(db_path).expanduser() if db_path else db.default_db_path()
    return base.parent / "covers" / f"v{VERSION}"


def cover(db_path: str | os.PathLike | None, sha: str, connect=db.connect) -> bytes | None:
    """The cover of a content as JPEG; None when the book has none. ``connect`` opens the catalog.

    Raises :class:`NotNow` when no copy of the book can be read now.
    """
    if not _SHA_RE.fullmatch(sha):
        return None
    kept = folder(db_path) / sha[:2] / f"{sha}.jpg"
    none = kept.with_suffix(".none")  # remembers that the book has no cover
    try:
        return kept.read_bytes()
    except OSError:
        if none.exists():
            return None
    conn = connect(db_path)
    try:
        path = _readable_copy(conn, sha)
    finally:
        conn.close()
    try:
        data = make_cover(path)
    except OSError as exc:
        raise NotNow(str(exc)) from exc
    if data is None and not path.exists():
        raise NotNow("the drive was disconnected")
    _keep(kept if data else none, data or b"")
    return data


def _readable_copy(conn: sqlite3.Connection, sha: str) -> Path:
    mounts = volume_mounts(conn)
    for r in conn.execute("SELECT * FROM files WHERE sha256 = ? AND missing = 0 ORDER BY id", (sha,)):
        path = file_path(mounts, r)
        try:
            # another size means another content since the scan: not this book's cover
            if path and path.stat().st_size == r["size"]:
                return path
        except OSError:
            continue
    from .calibre import library_files  # the original may be gone, and its copy in the library not

    if sha in (library := library_files(conn, sha)):
        return library[sha][0]
    raise NotNow("no copy of this book can be read now")


def _keep(path: Path, data: bytes) -> None:
    """Best effort: a cover that cannot be stored is just made again next time."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# ------------------------------------------------------------------ finding the cover


def make_cover(path: Path, box: tuple[int, int] = BOX) -> bytes | None:
    """The cover of a book file as a JPEG that fits ``box``, or None when it has none that can be used.

    OSError (the file cannot be read) is passed on; a damaged file has no cover.
    """
    with open(path, "rb") as fh:
        fh.read(1)
    fmt = FORMATS.get(path.suffix.lower())
    if fmt == "pdf":
        try:
            return _pdf_page(path, box)
        except OSError:
            raise
        except Exception:
            return None
    find = {"epub": _epub_images, "mobi": _mobi_images, "azw": _mobi_images, "azw3": _mobi_images,
            "fb2": _fb2_images, "cbz": _cbz_images}.get(fmt or "")
    if not find:
        return None
    try:
        for raw in find(path):  # best candidate first
            data = _small_jpeg(raw, box)
            if data:
                return data
    except OSError:
        raise
    except Exception:  # corrupt or unusual files: no cover
        pass
    return None


def _small_jpeg(raw: bytes, box: tuple[int, int] = BOX) -> bytes | None:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if w < 40 or h < 40 or w * h > MAX_PIXELS:  # a spacer or icon; or a decompression bomb
                return None
            im.draft("RGB", (box[0] * 2, box[1] * 2))  # large JPEGs are decoded at a lower size
            return _encode(im, box)
    except Exception:  # not an image Pillow can read (its errors include OSError)
        return None


def smaller(cover_jpeg: bytes, box: tuple[int, int]) -> bytes:
    """A stored cover made to fit ``box``, for pages that carry their covers inside."""
    return _small_jpeg(cover_jpeg, box) or cover_jpeg


def _encode(im, box: tuple[int, int]) -> bytes:
    from PIL import Image

    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        page = Image.new("RGB", im.size, "white")
        page.paste(im, mask=im.getchannel("A"))
        im = page
    else:
        im = im.convert("RGB")
    im.thumbnail(box, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=QUALITY, optimize=True)
    return out.getvalue()


def _pdf_page(path: Path, box: tuple[int, int]) -> bytes | None:
    import pypdfium2

    with _pdf_lock:
        pdf = pypdfium2.PdfDocument(path)
        try:
            page = pdf[0]
            w, h = page.get_size()
            if w <= 0 or h <= 0:
                return None
            # drawn at twice the stored size, then reduced: small text stays smooth
            bitmap = page.render(scale=min(2 * box[0] / w, 2 * box[1] / h))
            return _encode(bitmap.to_pil(), box)
        finally:
            pdf.close()


def _read(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        low = name.lower()  # some files spell the name differently from the manifest
        info = next((i for i in zf.infolist() if i.filename.lower() == low), None)
    if info is None or info.file_size > MAX_IMAGE_BYTES:
        return None
    return zf.read(info)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _epub_images(path: Path):
    """Where EPUBs say their cover is, from the clearest statement to a guess."""
    with zipfile.ZipFile(path) as zf:
        container = ET.fromstring(zf.read("META-INF/container.xml"))
        opf_path = next(el.get("full-path") for el in container.iter() if _local(el.tag) == "rootfile")
        opf = ET.fromstring(zf.read(opf_path))
        base = posixpath.dirname(opf_path)

        def full(href: str, start: str = base) -> str:
            return posixpath.normpath(posixpath.join(start, unquote(href.split("#")[0])))

        items, order, named, guide = {}, [], [], []
        for el in opf.iter():
            tag = _local(el.tag)
            if tag == "item" and el.get("href"):
                items[el.get("id")] = (full(el.get("href")), el.get("media-type") or "", el.get("properties") or "")
            elif tag == "itemref":
                order.append(el.get("idref"))
            elif tag == "meta" and (el.get("name") or "").lower() == "cover":
                named.append(el.get("content") or "")
            elif tag == "reference" and (el.get("type") or "").lower() == "cover" and el.get("href"):
                guide.append(full(el.get("href")))

        def is_image(name: str, media: str = "") -> bool:
            return (media.startswith("image/") and "svg" not in media) or name.lower().endswith(_IMAGE_EXT)

        names = [n for n, _, props in items.values() if "cover-image" in props.split()]  # EPUB 3
        for ref in named:  # EPUB 2: an item's id, or (wrongly) its file name
            names.append(items[ref][0] if ref in items else full(ref))
        names += guide
        names += [n for i, (n, media, _) in items.items()
                  if is_image(n, media) and "cover" in f"{i} {posixpath.basename(n)}".lower()]
        if order and order[0] in items:
            names.append(items[order[0]][0])  # the first page often is the cover
        for name in dict.fromkeys(names):
            media = next((m for n, m, _ in items.values() if n == name), "")
            if not is_image(name, media):  # a page: the image it shows
                page = _read(zf, name)
                found = _page_image(page) if page else None
                if not found:
                    continue
                name = full(found, posixpath.dirname(name))
            raw = _read(zf, name)
            if raw:
                yield raw


def _page_image(page: bytes) -> str | None:
    """The first <img src> or SVG <image href> of an XHTML page (often not valid XML)."""
    m = re.search(rb"<(?:\w+:)?(?:img\b[^>]*?\bsrc|image\b[^>]*?\bhref)\s*=\s*[\"']([^\"']+)", page, re.I)
    return m.group(1).decode("utf-8", "replace").replace("&amp;", "&") if m else None


def _mobi_images(path: Path):
    """The cover (EXTH 201) or else the thumbnail (202) record of a MOBI/AZW3 file."""
    with open(path, "rb") as fh:
        start = fh.read(78)
        if len(start) < 78:
            return
        (count,) = struct.unpack(">H", start[76:78])
        table = fh.read(8 * count)
        offsets = [struct.unpack(">I", table[i:i + 4])[0] for i in range(0, len(table) - 7, 8)]
        offsets.append(fh.seek(0, os.SEEK_END))

        def record(n: int) -> bytes:
            size = offsets[n + 1] - offsets[n] if 0 <= n < len(offsets) - 1 else 0
            if not 0 < size <= MAX_IMAGE_BYTES:
                return b""
            fh.seek(offsets[n])
            return fh.read(size)

        head = record(0)
        if head[16:20] != b"MOBI" or len(head) < 132 or not struct.unpack(">I", head[128:132])[0] & 0x40:
            return
        (mobi_len,), (first_image,) = struct.unpack(">I", head[20:24]), struct.unpack(">I", head[108:112])
        pos = 16 + mobi_len
        if head[pos:pos + 4] != b"EXTH":
            return
        (n,) = struct.unpack(">I", head[pos + 8:pos + 12])
        pos += 12
        found = {}
        for _ in range(n):
            if pos + 8 > len(head):
                break
            kind, length = struct.unpack(">II", head[pos:pos + 8])
            if length < 8:
                break
            if kind in (201, 202) and length == 12:
                found[kind] = struct.unpack(">I", head[pos + 8:pos + 12])[0]
            pos += length
        for kind in (201, 202):
            if found.get(kind, 0xFFFFFFFF) != 0xFFFFFFFF:
                yield record(first_image + found[kind])


def _fb2_images(path: Path):
    wanted = None
    for _event, el in ET.iterparse(str(path), events=("end",)):
        tag = _local(el.tag)
        if tag == "coverpage":
            wanted = next((v.lstrip("#") for im in el.iter() for k, v in im.attrib.items() if _local(k) == "href"), None)
        elif tag == "description" and not wanted:
            return
        elif tag == "binary":
            if el.get("id") == wanted:
                yield base64.b64decode(el.text or "")
                return
            el.clear()


def _cbz_images(path: Path):
    with zipfile.ZipFile(path) as zf:
        pages = [i for i in zf.infolist() if i.filename.lower().endswith(_IMAGE_EXT)
                 and not i.filename.startswith("__MACOSX") and i.file_size <= MAX_IMAGE_BYTES]
        for info in sorted(pages, key=lambda i: i.filename.lower())[:1]:
            yield zf.read(info)
