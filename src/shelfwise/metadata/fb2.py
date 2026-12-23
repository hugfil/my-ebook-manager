"""FictionBook (FB2) metadata from <title-info> / <publish-info>."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from . import BookMeta, clean, parse_number, parse_year


def _find(el, name):
    return el.find(f"{{*}}{name}") if el is not None else None


def _text(el, name):
    child = _find(el, name)
    return clean(child.text) if child is not None else None


def extract_fb2(path: Path) -> BookMeta:
    meta = BookMeta()
    # Only the header is needed; stop parsing at <body> to avoid reading huge embedded images.
    desc = None
    for _event, el in ET.iterparse(str(path), events=("end",)):
        if el.tag.endswith("}description") or el.tag == "description":
            desc = el
            break
    if desc is None:
        raise ValueError("no <description> header")
    ti = _find(desc, "title-info")
    meta.title = _text(ti, "book-title")
    for author in ti.findall("{*}author") if ti is not None else []:
        parts = [_text(author, p) for p in ("first-name", "middle-name", "last-name")]
        name = " ".join(p for p in parts if p) or _text(author, "nickname")
        if name:
            meta.authors.append(name)
    meta.language = _text(ti, "lang")
    for genre in ti.findall("{*}genre") if ti is not None else []:
        meta.add_subjects(clean(genre.text))
    meta.add_subjects(_text(ti, "keywords"))
    meta.year = parse_year(_text(ti, "date"))
    annotation = _find(ti, "annotation")
    if annotation is not None:
        meta.description = clean(" ".join(annotation.itertext()))
    sequence = _find(ti, "sequence")
    if sequence is not None:
        meta.series, meta.series_index = clean(sequence.get("name")), parse_number(sequence.get("number"))
    pi = _find(desc, "publish-info")
    if pi is not None:
        meta.publisher = _text(pi, "publisher")
        meta.year = parse_year(_text(pi, "year")) or meta.year
        meta.set_isbn(_text(pi, "isbn"))
    return meta
