"""PDF metadata via pypdf: document info, XMP, page count and ISBNs from the first pages."""

from __future__ import annotations

import logging
from pathlib import Path

from ..normalize import find_isbns
from . import BookMeta, clean

logging.getLogger("pypdf").setLevel(logging.ERROR)

_JUNK_TITLES = {"untitled", "microsoft word", "title", "document", "unknown"}


def _good(value: str | None) -> str | None:
    v = clean(value)
    if not v:
        return None
    low = v.lower()
    if low in _JUNK_TITLES or low.startswith("microsoft word -") or low.endswith((".doc", ".docx", ".pdf", ".indd", ".qxd")):
        return None
    return v


def extract_pdf(path: Path, text_pages: int = 3) -> BookMeta:
    from pypdf import PdfReader

    meta = BookMeta()
    reader = PdfReader(str(path), strict=False)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            meta.error = "encrypted"
            return meta

    try:
        meta.pages = len(reader.pages)
    except Exception:
        pass

    info = None
    try:
        info = reader.metadata
    except Exception:
        pass
    if info:
        meta.title = _good(info.get("/Title"))
        author = _good(info.get("/Author"))
        if author:
            meta.authors = [author]
        meta.add_subjects(clean(info.get("/Subject")), clean(info.get("/Keywords")))
        # /CreationDate is when the PDF file was produced (often a scan date),
        # not the publication year, so it is deliberately not used.

    try:
        xmp = reader.xmp_metadata
    except Exception:
        xmp = None
    if xmp is not None:
        try:
            if not meta.title and xmp.dc_title:
                meta.title = _good(next(iter(xmp.dc_title.values()), None))
            if not meta.authors and xmp.dc_creator:
                meta.authors = [a for a in (clean(c) for c in xmp.dc_creator) if a]
            for subj in xmp.dc_subject or []:
                meta.add_subjects(clean(subj))
            if not meta.publisher and xmp.dc_publisher:
                meta.publisher = clean(xmp.dc_publisher[0])
            if not meta.language and xmp.dc_language:
                meta.language = clean(xmp.dc_language[0])
            for ident in xmp.dc_identifier or []:
                meta.set_isbn(ident)
        except Exception:
            pass

    # Copyright pages usually carry the ISBN within the first few pages.
    if not meta.isbn and text_pages > 0 and meta.pages:
        for i in range(min(text_pages, meta.pages)):
            try:
                text = reader.pages[i].extract_text() or ""
            except Exception:
                continue
            isbns = find_isbns(text)
            if isbns:
                meta.isbn = isbns[0]
                break
    return meta
