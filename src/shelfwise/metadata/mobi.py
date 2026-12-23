"""MOBI / AZW / AZW3 metadata from the PalmDB record 0 MOBI header and EXTH block.

Reads only the first record, so it is fast even for large files. DRM does not
affect these headers.
"""

from __future__ import annotations

import struct
from pathlib import Path

from . import BookMeta, clean, parse_year

EXTH_AUTHOR = 100
EXTH_PUBLISHER = 101
EXTH_DESCRIPTION = 103
EXTH_ISBN = 104
EXTH_SUBJECT = 105
EXTH_PUBDATE = 106
EXTH_UPDATED_TITLE = 503
EXTH_LANGUAGE = 524


def _decode(data: bytes, codepage: int) -> str:
    enc = "utf-8" if codepage == 65001 else "cp1252"
    return data.decode(enc, errors="replace")


def parse_mobi_header(head: bytes) -> BookMeta:
    if len(head) < 78 or head[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
        raise ValueError("not a MOBI/PalmDOC file")
    meta = BookMeta()
    (num_records,) = struct.unpack(">H", head[76:78])
    if num_records == 0:
        raise ValueError("no records")
    (rec0,) = struct.unpack(">I", head[78:82])

    palm_name = clean(head[:32].split(b"\x00", 1)[0].decode("latin-1"))
    if head[rec0 + 16 : rec0 + 20] != b"MOBI":
        meta.title = palm_name  # plain PalmDOC: only the database name is available
        return meta

    mobi_len, _mobi_type, codepage = struct.unpack(">III", head[rec0 + 20 : rec0 + 32])
    full_name_off, full_name_len = struct.unpack(">II", head[rec0 + 84 : rec0 + 92])
    if full_name_len:
        meta.title = clean(_decode(head[rec0 + full_name_off : rec0 + full_name_off + full_name_len], codepage))
    (exth_flags,) = struct.unpack(">I", head[rec0 + 128 : rec0 + 132])

    if exth_flags & 0x40:
        pos = rec0 + 16 + mobi_len
        if head[pos : pos + 4] == b"EXTH":
            _hlen, count = struct.unpack(">II", head[pos + 4 : pos + 12])
            pos += 12
            isbns: list[str] = []
            for _ in range(count):
                if pos + 8 > len(head):
                    break
                rtype, rlen = struct.unpack(">II", head[pos : pos + 8])
                if rlen < 8:
                    break
                value = clean(_decode(head[pos + 8 : pos + rlen], codepage))
                pos += rlen
                if not value:
                    continue
                if rtype == EXTH_AUTHOR:
                    meta.authors.append(value)
                elif rtype == EXTH_PUBLISHER and not meta.publisher:
                    meta.publisher = value
                elif rtype == EXTH_DESCRIPTION and not meta.description:
                    meta.description = value
                elif rtype == EXTH_SUBJECT:
                    meta.add_subjects(value)
                elif rtype == EXTH_ISBN:
                    isbns.append(value)
                elif rtype == EXTH_PUBDATE and not meta.year:
                    meta.year = parse_year(value)
                elif rtype == EXTH_UPDATED_TITLE:
                    meta.title = value
                elif rtype == EXTH_LANGUAGE and not meta.language:
                    meta.language = value
            meta.set_isbn(*isbns)
    meta.title = meta.title or palm_name
    return meta


def extract_mobi(path: Path) -> BookMeta:
    with open(path, "rb") as fh:
        start = fh.read(78)
        if len(start) < 78:
            raise ValueError("file too small")
        (num_records,) = struct.unpack(">H", start[76:78])
        table = fh.read(8 * max(num_records, 1))
        rec0 = struct.unpack(">I", table[:4])[0] if len(table) >= 4 else 0
        rec1 = struct.unpack(">I", table[8:12])[0] if num_records > 1 and len(table) >= 12 else rec0 + 65536
        # Record 0 holds PalmDOC + MOBI + EXTH headers; read through its end.
        end = max(rec1, rec0 + 1024)
        fh.seek(0)
        head = fh.read(min(end, 4 * 1024 * 1024))
    return parse_mobi_header(head)
