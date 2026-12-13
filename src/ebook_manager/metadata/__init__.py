"""Metadata extraction per format. Every extractor returns a BookMeta and never raises."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..normalize import normalize_isbn, parse_filename

# extension -> format family
FORMATS: dict[str, str] = {
    ".epub": "epub",
    ".kepub": "epub",
    ".pdf": "pdf",
    ".mobi": "mobi",
    ".prc": "mobi",
    ".azw": "azw",
    ".azw3": "azw3",
    ".kfx": "kfx",
    ".fb2": "fb2",
    ".djvu": "djvu",
    ".djv": "djvu",
    ".cbz": "cbz",
    ".cbr": "cbr",
    ".lit": "lit",
    ".chm": "chm",
    ".rtf": "rtf",
    ".doc": "doc",
    ".docx": "docx",
    ".odt": "odt",
    ".txt": "txt",
}

# Bump when extraction changes, so rescans refresh metadata of unchanged files.
META_VERSION = 2

DEFAULT_EXTENSIONS = (
    ".epub .kepub .pdf .mobi .prc .azw .azw3 .kfx .fb2 .djvu .djv .cbz .cbr .lit .chm"
).split()


@dataclass
class BookMeta:
    title: str | None = None
    authors: list[str] = field(default_factory=list)
    isbn: str | None = None
    publisher: str | None = None
    year: int | None = None
    language: str | None = None
    pages: int | None = None
    subjects: list[str] = field(default_factory=list)  # genres / keywords from the file
    source: str | None = None  # 'embedded' | 'filename'
    error: str | None = None

    def add_subjects(self, *values: str | None) -> None:
        """Add subjects, splitting ';' or ',' separated keyword strings."""
        import re

        for value in values:
            for part in re.split(r"\s*[;,]\s*", value or ""):
                part = clean(part)
                if part and part not in self.subjects and len(part) <= 200:
                    self.subjects.append(part)

    def set_isbn(self, *candidates: str | None) -> None:
        if self.isbn:
            return
        for c in candidates:
            n = normalize_isbn(c)
            if n:
                self.isbn = n
                return


def parse_year(value: str | None) -> int | None:
    import re

    if not value:
        return None
    m = re.search(r"(1[5-9]\d{2}|20\d{2})", str(value))
    return int(m.group(1)) if m else None


def clean(value) -> str | None:
    if value is None:
        return None
    s = " ".join(str(value).replace("\x00", "").split())
    return s or None


def extract(path: Path, pdf_text_pages: int = 3) -> BookMeta:
    """Extract metadata for any supported file, falling back to the filename."""
    fmt = FORMATS.get(path.suffix.lower())
    meta = BookMeta()
    try:
        if fmt == "epub":
            from .epub import extract_epub

            meta = extract_epub(path)
        elif fmt == "pdf":
            from .pdf import extract_pdf

            meta = extract_pdf(path, text_pages=pdf_text_pages)
        elif fmt in ("mobi", "azw", "azw3"):
            from .mobi import extract_mobi

            meta = extract_mobi(path)
        elif fmt == "fb2":
            from .fb2 import extract_fb2

            meta = extract_fb2(path)
    except Exception as exc:  # corrupt or unusual files must not stop a scan
        meta = BookMeta(error=f"{type(exc).__name__}: {exc}"[:500])

    if meta.title or meta.authors:
        meta.source = "embedded"
    guess = parse_filename(path.stem)
    if not meta.title and guess.get("title"):
        meta.title = guess["title"]
        meta.source = meta.source or "filename"
    if not meta.authors and guess.get("authors"):
        meta.authors = [guess["authors"]]
        meta.source = meta.source or "filename"
    if not meta.year and guess.get("year"):
        meta.year = guess["year"]
    return meta
