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


AUTHOR_SEP = " & "  # between the authors of a book, in the catalog and in file names


def join_authors(authors: str | list[str] | None) -> str | None:
    """One way to write several authors: "Ann One; Bob Two" -> "Ann One & Bob Two"."""
    if not authors:
        return None
    text = authors if isinstance(authors, str) else ";".join(authors)
    parts = (" ".join(p.split()) for p in re.split(r";|\s&\s", text.replace("&amp;", "&")))
    return AUTHOR_SEP.join(p for p in parts if p) or None


def split_authors(authors: str | None) -> list[str]:
    """The people in an authors field.

    The Portuguese "e" does not separate them: it is part of names such as "Rui
    Costa e Silva". Two people joined by it are written with "&" instead.
    """
    if not authors:
        return []
    parts = re.split(r"\s*(?:;|&|\band\b|\|)\s*", authors)
    return [p.strip() for p in parts if p and p.strip()]


def _people(authors: str | None) -> list[str]:
    """:func:`split_authors` for comparing books only, where a wrong guess costs little.

    "Ana Silva e Rui Costa" (a full name on both sides) is taken as two people, so
    it still matches a file that says "Ana Silva & Rui Costa".
    """
    out: list[str] = []
    for name in split_authors(authors):
        sides = re.split(r"\s+e\s+", name)
        full = len(sides) > 1 and "," not in name and all(len(s.split()) > 1 for s in sides)
        out += sides if full else [name]
    return out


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
    names = _people(authors)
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
        for words in (normalize_author(a).split() for a in _people(authors))
        if words
    )
    return t + "|" + ",".join(surnames)


_FILENAME_YEAR_RE = re.compile(r"[\(\[]((?:1[5-9]|20)\d{2})[\)\]]")


# Words that appear in titles but not in people's names (lower case).
_TITLE_WORDS = set("""
the an of to for in on with from by at how what why your my our this that into
guide code clean introduction handbook edition ed vol volume part book books learning beginning
beginners programming testing using art science history complete practical manual
essentials fundamentals principles mastering advanced basics hacking computer
penetration security python java data design patterns
guia livro como para com sobre uma um os no na nos nas pelo pela introducao
""".split())
_NAME_PARTICLES = {"de", "da", "do", "dos", "das", "van", "von", "der", "den", "la", "le",
                   "di", "du", "del", "y", "e", "st", "st.", "jr", "jr.", "sr", "sr."}


def _one_name(name: str) -> bool:
    name = name.strip()
    if "," in name:  # "Saramago, José"
        last, _, first = name.partition(",")
        name = f"{first} {last}"
    words = name.split()
    if not 2 <= len(words) <= 5:
        return False
    capitals = 0
    for w in words:
        low = w.lower()
        if any(ch.isdigit() for ch in w) or strip_accents(low).strip(".") in _TITLE_WORDS:
            return False
        if low in _NAME_PARTICLES:
            continue
        if not w[0].isupper():
            return False
        capitals += 1
    return capitals >= 2


def _name_signals(text: str) -> int:
    """How strongly a name-like text reads as names: initials, "Last, First", particles, several people."""
    words = text.split()
    return (
        sum(1 for w in words if re.fullmatch(r"[A-Z]\.(?:[A-Z]\.)*", w))
        + text.count(",") + len(re.findall(r";|&", text))
        + sum(1 for w in words if w.lower() in _NAME_PARTICLES)
    )


def looks_like_names(text: str | None) -> bool:
    """True when the text reads like one or more people's names ("Jane Doe; John Smith")."""
    parts = re.split(r"\s*(?:;|&|\band\b|\|)\s*", text or "")
    parts = [p for p in parts if p.strip()]
    return bool(parts) and all(_one_name(p) for p in parts)


def parse_filename(stem: str) -> dict:
    """Best-effort guess of author/title/year from a file (or folder) name.

    Understands "Author - Title (2001)" and "Title - Author" (the side that
    reads like a person's name is the author). When neither side does, as in
    "Hacking - Guide to Computer Hacking", the whole name is the title.
    """
    s = stem.replace("_", " ")
    out: dict = {}
    m = _FILENAME_YEAR_RE.search(s)
    if m:
        out["year"] = int(m.group(1))
        s = s[: m.start()] + s[m.end() :]
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s)  # drop other bracketed tags
    s = " ".join(s.split()).strip(" -.")
    if " - " in s:
        left, right = (x.strip() for x in s.split(" - ", 1))
        left_name, right_name = looks_like_names(left), looks_like_names(right)
        if left_name and right_name:  # both could be names: the more name-like side wins
            right_name = _name_signals(right) > _name_signals(left)
            left_name = not right_name
        if left_name:  # "Author - Title"
            out["authors"], out["title"] = left, right
        elif right_name and " - " not in right:  # "Title - Author"
            out["authors"], out["title"] = right, left
        else:
            out["title"] = s
    elif s:
        out["title"] = s
    return out
