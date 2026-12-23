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
META_VERSION = 3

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
    description: str | None = None  # this and the series are not kept in the catalog
    series: str | None = None
    series_index: float | None = None
    source: str | None = None  # 'embedded' | 'filename' | 'mixed' (title from the name)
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


def parse_number(value: str | None) -> float | None:
    """A place in a series: '2', '2.5'."""
    import re

    return float(value) if value and re.fullmatch(r"\d{1,6}(\.\d{1,4})?", value.strip()) else None


def clean(value) -> str | None:
    if value is None:
        return None
    s = " ".join(str(value).replace("\x00", "").split())
    return s or None


_JUNK_TITLES = {
    "untitled", "unknown", "title", "document", "book", "ebook", "e-book", "cover", "index",
    "microsoft word", "pdf", "epub", "none", "null", "n/a", "na", "no title", "sem titulo",
    "sem título", "layout 1", "default", "new document", "converted",
}
_JUNK_AUTHORS = {
    "unknown", "unknown author", "author", "authors", "admin", "administrator", "user", "owner",
    "none", "null", "n/a", "na", "anonymous author", "desconhecido", "autor", "calibre",
    "microsoft", "microsoft office user", "windows user", "adobe", "pc", "default",
}


def junk_title(value: str | None) -> bool:
    """True for embedded titles that are not real titles: ids, numbers, placeholders.

    Examples: "539179712", "untitled", "Microsoft Word - x.doc", "DK_123456",
    "a1b2c3d4-...", "book.pdf".
    """
    import re

    v = clean(value)
    if not v:
        return True
    low = v.lower()
    if low in _JUNK_TITLES or low.startswith(("microsoft word -", "untitled")):
        return True
    if low.endswith((".doc", ".docx", ".pdf", ".epub", ".mobi", ".indd", ".qxd", ".tex", ".txt", ".rtf", ".htm", ".html")):
        return True
    letters = sum(ch.isalpha() for ch in v)
    if letters < 2:  # "539179712", "1", "--"
        return True
    if " " not in v:
        digits = sum(ch.isdigit() for ch in v)
        if digits >= 4 and digits >= letters / 2:  # "DK_123456", "doc20190312", "B00X4WHP5E"
            return True
        if re.fullmatch(r"[0-9a-f]{8,}(-[0-9a-f]{4,})*", low):  # hashes and uuids
            return True
    return False


def junk_author(value: str | None) -> bool:
    """True for embedded authors that are placeholders or ids rather than people."""
    v = clean(value)
    if not v:
        return True
    low = v.lower().strip(" .-")
    if low in _JUNK_AUTHORS or "@" in low or low.startswith(("www.", "http")):
        return True
    return sum(ch.isalpha() for ch in v) < 2


def guess_from_name(path: Path) -> dict:
    """Title/author/year guessed from the file name, or from its folder when the name is an id."""
    guess = parse_filename(path.stem)
    if junk_title(guess.get("title")) and not guess.get("authors"):
        folder = parse_filename(path.parent.name) if path.parent.name else {}
        if not junk_title(folder.get("title")) and len(folder.get("title", "").split()) >= 2:
            guess = {**folder, **({"year": guess["year"]} if guess.get("year") else {})}
        else:
            guess.pop("title", None)
    return guess


def extract(path: Path, pdf_text_pages: int = 3) -> BookMeta:
    """Extract metadata for any supported file, falling back to the file (or folder) name.

    Embedded titles and authors that are ids or placeholders ("539179712",
    "Unknown") are ignored, so the name is used instead.
    """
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

    if meta.title and junk_title(meta.title):
        meta.set_isbn(meta.title)  # some files carry the ISBN as their title
        meta.title = None
    meta.authors = [a for a in meta.authors if not junk_author(a)]

    if meta.title or meta.authors:
        meta.source = "embedded"
    guess = guess_from_name(path)
    if not meta.title and guess.get("title"):
        meta.title = guess["title"]
        meta.source = "mixed" if meta.source else "filename"
    if not meta.authors and guess.get("authors"):
        meta.authors = [guess["authors"]]
        meta.source = meta.source or "filename"
    if not meta.year and guess.get("year"):
        meta.year = guess["year"]
    return meta
