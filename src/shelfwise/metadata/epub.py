"""EPUB metadata from the OPF package document (stdlib only)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import BookMeta, clean, parse_number, parse_year

NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def extract_epub(path: Path) -> BookMeta:
    meta = BookMeta()
    with zipfile.ZipFile(path) as zf:
        container = ET.fromstring(zf.read("META-INF/container.xml"))
        rootfile = container.find(".//c:rootfile", NS)
        if rootfile is None:
            raise ValueError("container.xml has no rootfile")
        opf_path = rootfile.get("full-path")
        opf = ET.fromstring(zf.read(opf_path))
        md = opf.find("opf:metadata", NS)
        if md is None:
            md = opf.find(".//{*}metadata")
        if md is None:
            raise ValueError("OPF has no metadata")

        identifiers: list[str] = []
        collections: list[tuple[str | None, str]] = []
        positions: dict[str, float | None] = {}
        for el in md.iter():
            name = _local(el.tag)
            text = clean(el.text)
            if name == "meta":
                if el.get("name") == "calibre:series":
                    meta.series = clean(el.get("content"))
                elif el.get("name") == "calibre:series_index":
                    meta.series_index = parse_number(el.get("content"))
                elif el.get("property") == "belongs-to-collection" and text:  # EPUB 3
                    collections.append((el.get("id"), text))
                elif el.get("property") == "group-position":
                    positions[(el.get("refines") or "").lstrip("#")] = parse_number(text)
                continue
            if not text:
                continue
            if name == "title" and not meta.title:
                meta.title = text
            elif name == "creator":
                role = el.get("{http://www.idpf.org/2007/opf}role") or el.get("role")
                if role in (None, "aut"):
                    meta.authors.append(text)
            elif name == "subject":
                meta.add_subjects(text)
            elif name == "publisher" and not meta.publisher:
                meta.publisher = text
            elif name == "language" and not meta.language:
                meta.language = text
            elif name == "description" and not meta.description:
                meta.description = text
            elif name == "date" and not meta.year:
                meta.year = parse_year(text)
            elif name == "identifier":
                scheme = (el.get("{http://www.idpf.org/2007/opf}scheme") or el.get("scheme") or "").lower()
                # ISBN-scheme identifiers first, then anything that validates as an ISBN
                if scheme == "isbn":
                    identifiers.insert(0, text)
                else:
                    identifiers.append(text)
        meta.set_isbn(*identifiers)
        if collections and not meta.series:
            meta.series, meta.series_index = collections[0][1], positions.get(collections[0][0] or "")
    return meta
