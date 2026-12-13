"""Normalisation helpers used for matching books across files."""

from __future__ import annotations

import re
import unicodedata

ISBN_CANDIDATE_RE = re.compile(
    r"(?:ISBN(?:-1[03])?:?\s*)?((?:97[89][\s-]?)?\d[\d\s-]{7,15}[\dXx])"
)


def _isbn10_valid(digits: str) -> bool:
    if len(digits) != 10 or not digits[:9].isdigit():
        return False
    if not (digits[9].isdigit() or digits[9] in "Xx"):
        return False
    total = sum((10 - i) * int(c) for i, c in enumerate(digits[:9]))
    total += 10 if digits[9] in "Xx" else int(digits[9])
    return total % 11 == 0


def _isbn13_check(digits12: str) -> int:
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(digits12))
    return (10 - total % 10) % 10


def _isbn13_valid(digits: str) -> bool:
    return (
        len(digits) == 13
        and digits.isdigit()
        and digits[:3] in ("978", "979")
        and _isbn13_check(digits[:12]) == int(digits[12])
    )


def normalize_isbn(raw: str | None) -> str | None:
    """Return a valid ISBN as ISBN-13 digits, or None."""
    if not raw:
        return None
    s = re.sub(r"(?i)^(urn:)?isbn:?", "", raw.strip())
    s = re.sub(r"[\s\-]", "", s).upper()
    if _isbn13_valid(s):
        return s
    if _isbn10_valid(s):
        core = "978" + s[:9]
        return core + str(_isbn13_check(core))
    return None


def find_isbns(text: str) -> list[str]:
    """Find valid ISBNs in free text (e.g. a PDF copyright page), in order, deduplicated."""
    found: list[str] = []
    for m in ISBN_CANDIDATE_RE.finditer(text or ""):
        isbn = normalize_isbn(m.group(1))
        if isbn and isbn not in found:
            found.append(isbn)
    return found


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    )


_ARTICLES = {"the", "a", "an", "o", "a", "os", "as", "um", "uma", "le", "la", "les", "el", "los", "las", "der", "die", "das"}
_NOISE_RE = re.compile(
    r"\b(ebook|e-book|retail|epub|pdf|mobi|azw3|scan|ocr|v\d+(\.\d+)*)\b", re.I
)


def normalize_title(title: str | None) -> str:
    """Lowercase, no accents, punctuation, bracketed tags or leading article.

    Subtitles are kept: "Harry Potter: Chamber of Secrets" and "Harry Potter:
    Prisoner of Azkaban" are different books.
    """
    if not title:
        return ""
    t = strip_accents(title).lower()
    t = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", t)  # "(ePub)", "[retail]", "(2nd ed)"
    t = _NOISE_RE.sub(" ", t)
    t = re.sub(r"[^\w\s]", " ", t)
    words = t.split()
    if len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    return " ".join(words)


def split_authors(authors: str | None) -> list[str]:
    if not authors:
        return []
    parts = re.split(r"\s*(?:;|&|\band\b|\be\b|\|)\s*", authors)
    return [p.strip() for p in parts if p and p.strip()]


def normalize_author(author: str | None) -> str:
    """Normalise one author name to 'first last' order, lowercase, without accents."""
    if not author:
        return ""
    a = strip_accents(author).lower().strip()
    if "," in a:  # "Saramago, José" -> "jose saramago"
        last, _, first = a.partition(",")
        a = f"{first} {last}"
    a = re.sub(r"[^\w\s]", " ", a)
    return " ".join(a.split())


def author_surname(authors: str | None) -> str:
    """Surname of the first author, used to block fuzzy comparisons."""
    names = split_authors(authors)
    if not names:
        return ""
    words = normalize_author(names[0]).split()
    return words[-1] if words else ""


def book_key(title: str | None, authors: str | None) -> str | None:
    """Exact-match key from normalised title + sorted author surnames."""
    t = normalize_title(title)
    if not t:
        return None
    surnames = sorted(
        words[-1]
        for words in (normalize_author(a).split() for a in split_authors(authors))
        if words
    )
    return t + "|" + ",".join(surnames)


_FILENAME_YEAR_RE = re.compile(r"[\(\[]((?:1[5-9]|20)\d{2})[\)\]]")


def parse_filename(stem: str) -> dict:
    """Best-effort guess of author/title/year from names like 'Author - Title (2001)'."""
    s = stem.replace("_", " ")
    out: dict = {}
    m = _FILENAME_YEAR_RE.search(s)
    if m:
        out["year"] = int(m.group(1))
        s = s[: m.start()] + s[m.end() :]
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s)  # drop other bracketed tags
    s = " ".join(s.split()).strip(" -.")
    if " - " in s:
        left, right = s.split(" - ", 1)
        out["authors"] = left.strip()
        out["title"] = right.strip()
    elif s:
        out["title"] = s
    return out
