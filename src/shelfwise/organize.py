"""Rename and consolidate: copy one chosen copy of every book into one library
folder (e.g. on an external disk), named and organized by templates.

* **Templates** build each book's folder (``{category}/{author}``) and file name
  (``{author} - {title}[ ({year})]``). Text in ``[...]`` is dropped when a field
  inside it is empty. Names are cleaned so they are valid on Windows, macOS and
  Linux, and two books that would get the same name get `` (2)``, `` (3)``...
* **A naming style** reshapes the result: lower/upper case, a character in
  place of spaces, one separator between the parts and no accents, e.g.
  ``Rui Sousa - O Livro`` -> ``rui-sousa_o-livro``. Templates plus a style
  can be saved as named **presets**.
* **The plan** is a preview of what a run would do: which copy is used for each
  book, where it goes and why some books are skipped. Nothing is written.
* **A run** copies each book (one copy per content; versions marked *discard*
  are left out), checks the SHA-256 of the source and of the copy against the
  catalog, and records it. It is resumable: books already in the library are
  not copied again, and a changed template renames them inside the library.
  Every copy and rename goes to a log so a run can be undone.
* **An update** gives books already in the library the name and folder that
  follow from an edit (title, authors, category), without a new run over the
  whole collection. It only moves files inside the library, never copies.
* **Repeated files** inside the library can be set aside, one choice at a time
  (see :mod:`shelfwise.repeats`); that is a run too, and undo puts them back.
* **The report** lists the files elsewhere that are now safe to delete because
  the library holds a verified copy (or the version you kept). Nothing outside
  the library is ever moved, renamed or deleted.

The library folder gets a small ``.shelfwise/library.json`` marker with an id, so
it is recognised even when the disk comes back under another drive letter.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import unicodedata
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import db
from .metadata import DEFAULT_EXTENSIONS
from .normalize import AUTHOR_SEP, split_authors
from .volume import calibre_library, drive_roots, file_path, volume_mounts

DEFAULT_FOLDER_TEMPLATE = "{category}"
DEFAULT_NAME_TEMPLATE = "{author} - {title}[ ({year})]"
FIELDS = {
    "author": "first author, e.g. José Saramago",
    "author_sort": "first author, surname first, e.g. Saramago, José",
    "surname": "first author's surname, e.g. Saramago",
    "authors": "surnames of up to three authors, e.g. Kernighan, Ritchie",
    "all_authors": "up to three authors, e.g. Brian Kernighan & Dennis Ritchie",
    "all_authors_sort": "up to three authors, surname first, e.g. Kernighan, Brian & Ritchie, Dennis",
    "title": "full title (a colon becomes ' - ')",
    "short_title": "title without its subtitle",
    "year": "publication year",
    "publisher": "publisher",
    "isbn": "ISBN-13",
    "language": "language code, e.g. en",
    "format": "file format, e.g. epub",
    "category": "category; in the folder template each level is a folder",
    "category_top": "first level of the category, e.g. Literature",
    "category_last": "last level of the category, e.g. Science Fiction",
}
# "First author / All authors" in Names and folders swaps one for the other. " & " is
# also what Calibre reads as a separator between authors in a file name.
ALL_AUTHORS = {"author": "all_authors", "author_sort": "all_authors_sort", "surname": "authors"}
MAX_AUTHORS = 3  # more than these become "et al."
UNKNOWN_AUTHOR = "Unknown Author"
UNCATEGORIZED = "Uncategorized"
META_DIR = ".shelfwise"
MAX_FOLDER = 80    # characters per folder name
MAX_STEM = 120     # characters of a file name, without the extension
MAX_REL = 200      # whole path inside the library (Windows paths stop at 260)
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}
_TOKEN_RE = re.compile(r"\{([a-z_]+)\}")
_SEP = "\x00"  # stands for a folder separator inside a category value



class OrganizeError(Exception):
    pass


# ------------------------------------------------------------------ naming style

CASES = ("as-is", "lower", "upper")
_BAD_CHARS = set('<>:"/\\|?*')
_SEPARATOR_LITERAL = re.compile(r"[\s\-\u2013\u2014_.,;:|~+]+")  # " - ", "_", ", "...
_FOLD = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
                       "ß": "ss", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "þ": "th", "Þ": "Th"})


def strip_accents(s: str) -> str:
    """'Eça de Queirós' -> 'Eca de Queiros'."""
    s = unicodedata.normalize("NFKD", s.translate(_FOLD))
    return unicodedata.normalize("NFC", "".join(c for c in s if not unicodedata.combining(c)))


@dataclass(frozen=True)
class NameStyle:
    """How the text a template produces is reshaped.

    ``spaces`` replaces the spaces inside each field (" " keeps them, "" removes
    them). ``separator`` replaces the text written between fields in the
    template when it is only punctuation and spaces (" - ", ", ", "_"); None
    keeps it as written. ``folders`` applies the style to folder names too.
    """

    case: str = "as-is"
    spaces: str = " "
    separator: str | None = None
    strip_accents: bool = False
    folders: bool = False

    @property
    def plain(self) -> bool:
        return self == NameStyle()

    def as_dict(self) -> dict:
        return {"case": self.case, "spaces": self.spaces, "separator": self.separator,
                "strip_accents": self.strip_accents, "folders": self.folders}

    @classmethod
    def from_dict(cls, d: dict | None) -> "NameStyle":
        d = d or {}
        sep = d.get("separator")
        style = cls(
            case=str(d.get("case") or "as-is"),
            spaces=" " if d.get("spaces") is None else str(d["spaces"]),
            separator=None if sep is None else str(sep),
            strip_accents=bool(d.get("strip_accents")),
            folders=bool(d.get("folders")),
        )
        style.validate()
        return style

    def validate(self) -> None:
        if self.case not in CASES:
            raise ValueError(f"case must be one of: {', '.join(CASES)}")
        for label, value in (("the character for spaces", self.spaces), ("the separator", self.separator)):
            if value is None or value == " ":
                continue
            if len(value) > 3:
                raise ValueError(f"{label} can have at most 3 characters")
            bad = sorted({c for c in value if c in _BAD_CHARS or ord(c) < 32 or c == "\x7f"})
            if bad:
                raise ValueError(f"{label} cannot contain {' '.join(bad)} (not valid in file names)")

    def describe(self) -> str:
        if self.plain:
            return "as written"
        parts = []
        if self.case != "as-is":
            parts.append("lowercase" if self.case == "lower" else "UPPERCASE")
        if self.spaces != " ":
            parts.append(f"spaces as '{self.spaces}'" if self.spaces else "no spaces")
        if self.separator is not None:
            parts.append(f"separator '{self.separator}'")
        if self.strip_accents:
            parts.append("no accents")
        if self.folders:
            parts.append("folders too")
        return ", ".join(parts)

    # -- applying it

    def field(self, s: str) -> str:
        """A field's value: 'Dune: Messiah' -> 'dune-messiah' (lower, spaces '-')."""
        if self.spaces != " ":
            # punctuation that only reads well with spaces around it
            s = re.sub(r"\s*:\s*|\s+[-\u2013\u2014]+\s+|\s*[,;]\s+", " ", s)
            s = re.sub(r"\s+", self.spaces, s.strip())
        return self._letters(s)

    def literal(self, s: str) -> str:
        """Text written in the template between fields."""
        if not s:
            return s
        if self.separator is not None and _SEPARATOR_LITERAL.fullmatch(s):
            return self.separator
        if self.spaces != " ":
            s = re.sub(r"\s+", self.spaces, s)
        return self._letters(s)

    def _letters(self, s: str) -> str:
        if self.strip_accents:
            s = strip_accents(s)
        if self.case == "lower":
            s = s.lower()
        elif self.case == "upper":
            s = s.upper()
        return s

    def tidy(self, s: str) -> str:
        """Collapse doubled separators and trim them at the ends (from empty fields)."""
        for token in {self.separator, self.spaces} - {None, "", " "}:
            s = re.sub(f"(?:{re.escape(token)}){{2,}}", token, s)
        ends = "".join({c for c in (self.separator or "") + self.spaces if c != " "})
        return s.strip(ends + " ") if ends else s


PLAIN = NameStyle()


def name_style(conn: sqlite3.Connection) -> NameStyle:
    raw = db.get_setting(conn, "name_style")
    if not raw:
        return PLAIN
    try:
        return NameStyle.from_dict(json.loads(raw))
    except (ValueError, TypeError):
        return PLAIN


def save_name_style(conn: sqlite3.Connection, style: NameStyle | dict) -> NameStyle:
    if isinstance(style, dict):
        style = NameStyle.from_dict(style)
    style.validate()
    db.set_setting(conn, "name_style", json.dumps(style.as_dict()))
    return style


# ------------------------------------------------------------------ presets

_LOWER_DASHES = NameStyle(case="lower", spaces="-", separator="_", strip_accents=True)
BUILTIN_PRESETS = [
    {"name": "Category / Author - Title (Year)", "folder": "{category}", "name_template": "{author} - {title}[ ({year})]"},
    {"name": "Category / Surname, First / Title (Year)", "folder": "{category}/{author_sort}", "name_template": "{title}[ ({year})]"},
    {"name": "Category / Surname, First - Title", "folder": "{category}", "name_template": "{author_sort} - {title}"},
    {"name": "Surname, First / Title (Year)", "folder": "{author_sort}", "name_template": "{title}[ ({year})]"},
    {"name": "Top category / Title - Author", "folder": "{category_top}", "name_template": "{title} - {author}"},
    {"name": "Lowercase: author-name_book-title", "folder": "{category}", "name_template": "{author} - {title}",
     "style": _LOWER_DASHES.as_dict()},
]
MAX_PRESET_NAME = 60


def presets(conn: sqlite3.Connection) -> list[dict]:
    """Built-in presets first, then the ones you saved (by name)."""
    out = [{**p, "style": NameStyle.from_dict(p.get("style")).as_dict(), "builtin": True} for p in BUILTIN_PRESETS]
    return out + [{**p, "builtin": False} for p in _user_presets(conn)]


def _user_presets(conn: sqlite3.Connection) -> list[dict]:
    try:
        items = json.loads(db.get_setting(conn, "naming_presets") or "[]")
    except ValueError:
        return []
    out = []
    for p in items if isinstance(items, list) else []:
        try:
            out.append({"name": str(p["name"]), "folder": str(p.get("folder") or ""),
                        "name_template": str(p["name_template"]),
                        "style": NameStyle.from_dict(p.get("style")).as_dict()})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda p: p["name"].casefold())


def find_preset(conn: sqlite3.Connection, name: str) -> dict | None:
    key = name.strip().casefold()
    return next((p for p in presets(conn) if p["name"].casefold() == key), None)


def save_preset(conn: sqlite3.Connection, name: str, folder: str, name_template: str,
                style: NameStyle | dict | None = None) -> dict:
    """Save (or replace) a preset of yours. Built-in presets cannot be replaced."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("give the preset a name")
    if len(name) > MAX_PRESET_NAME:
        raise ValueError(f"the preset name can have at most {MAX_PRESET_NAME} characters")
    if any(p["name"].casefold() == name.casefold() for p in BUILTIN_PRESETS):
        raise ValueError(f"'{name}' is a built-in preset; choose another name")
    folder, name_template = (folder or "").strip(), (name_template or "").strip()
    validate_template(folder, folder=True)
    validate_template(name_template, folder=False)
    if not isinstance(style, NameStyle):
        style = NameStyle.from_dict(style)
    preset = {"name": name, "folder": folder, "name_template": name_template, "style": style.as_dict()}
    items = [p for p in _user_presets(conn) if p["name"].casefold() != name.casefold()] + [preset]
    db.set_setting(conn, "naming_presets", json.dumps(items, ensure_ascii=False))
    return {**preset, "builtin": False}


def delete_preset(conn: sqlite3.Connection, name: str) -> bool:
    key = (name or "").strip().casefold()
    if any(p["name"].casefold() == key for p in BUILTIN_PRESETS):
        raise ValueError("built-in presets cannot be deleted")
    items = _user_presets(conn)
    kept = [p for p in items if p["name"].casefold() != key]
    db.set_setting(conn, "naming_presets", json.dumps(kept, ensure_ascii=False))
    return len(kept) != len(items)


def apply_preset(conn: sqlite3.Connection, name: str) -> dict:
    """Make a preset's templates and style the ones in use."""
    p = find_preset(conn, name)
    if not p:
        raise ValueError(f"no preset named '{name}'")
    save_templates(conn, p["folder"], p["name_template"])
    save_name_style(conn, p["style"])
    return p


# ------------------------------------------------------------------ templates


def templates(conn: sqlite3.Connection) -> tuple[str, str]:
    folder = db.get_setting(conn, "folder_template")
    return (
        DEFAULT_FOLDER_TEMPLATE if folder is None else folder,  # "" = the library folder itself
        db.get_setting(conn, "name_template") or DEFAULT_NAME_TEMPLATE,
    )


def save_templates(conn: sqlite3.Connection, folder: str | None, name: str | None) -> tuple[str, str]:
    cur_folder, cur_name = templates(conn)
    folder = cur_folder if folder is None else folder.strip()
    name = cur_name if name is None else name.strip()
    validate_template(folder, folder=True)
    validate_template(name, folder=False)
    db.set_setting(conn, "folder_template", folder)
    db.set_setting(conn, "name_template", name)
    return folder, name


def follow_authors(name_template: str, chosen: str) -> str:
    """``name_template`` with the choice of ``chosen`` between first author and all authors."""
    if any(f"{{{f}}}" in chosen for f in ALL_AUTHORS.values()):
        swap = ALL_AUTHORS
    elif any(f"{{{f}}}" in chosen for f in ALL_AUTHORS):
        swap = {every: first for first, every in ALL_AUTHORS.items()}
    else:
        return name_template
    return _TOKEN_RE.sub(lambda m: f"{{{swap.get(m[1], m[1])}}}", name_template)


def validate_template(tpl: str, folder: bool) -> None:
    unknown = sorted({m for m in _TOKEN_RE.findall(tpl) if m not in FIELDS})
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join('{' + u + '}' for u in unknown)}; "
                         f"available: {', '.join('{' + f + '}' for f in FIELDS)}")
    if tpl.count("[") != tpl.count("]") or re.search(r"\[[^\]]*\[", tpl):
        raise ValueError("optional parts [...] must be closed and cannot be nested")
    stray = re.sub(r"\{[a-z_]+\}", "", tpl)
    if "{" in stray or "}" in stray:
        raise ValueError("write fields as {name}, e.g. {author}")
    if not folder:
        if not tpl.strip():
            raise ValueError("the file name template cannot be empty")
        if "/" in tpl or "\\" in tpl:
            raise ValueError("the file name template cannot contain folders; use the folder template")
        if not _TOKEN_RE.search(tpl):
            raise ValueError("the file name template needs at least one field, e.g. {title}")


def _author_parts(name: str) -> tuple[str, str]:
    """(first names, surname) from 'José Saramago' or 'Saramago, José'."""
    name = " ".join(name.split())
    if "," in name:
        last, _, first = name.partition(",")
        return first.strip(), last.strip()
    words = name.split(" ")
    if len(words) == 1:
        return "", words[0]
    return " ".join(words[:-1]), words[-1]


def book_fields(row, category: str | None) -> dict[str, str]:
    """Template values for a book (a files row plus its category)."""
    authors = split_authors(row["authors"])
    parts = [_author_parts(a) for a in authors] or [("", UNKNOWN_AUTHOR)]
    names = [f"{first} {last}".strip() for first, last in parts]
    sort_names = [f"{last}, {first}" if first else last for first, last in parts]
    surnames = [last or a for (_, last), a in zip(parts, authors or [UNKNOWN_AUTHOR])]
    et_al = " et al." if len(parts) > MAX_AUTHORS else ""
    title = (row["title"] or "").strip() or Path(row["filename"]).stem
    short = re.split(r"\s*[:;]\s+|\s+-\s+", title, maxsplit=1)[0].strip() or title
    cat = category or UNCATEGORIZED
    levels = [p for p in cat.split("/") if p.strip()]
    return {
        "author": names[0],
        "author_sort": sort_names[0],
        "surname": parts[0][1],
        "authors": ", ".join(surnames[:MAX_AUTHORS]) + et_al,
        "all_authors": AUTHOR_SEP.join(names[:MAX_AUTHORS]) + et_al,
        "all_authors_sort": AUTHOR_SEP.join(sort_names[:MAX_AUTHORS]) + et_al,
        "title": title,
        "short_title": short,
        "year": str(row["year"]) if row["year"] else "",
        "publisher": row["publisher"] or "",
        "isbn": row["isbn"] or "",
        "language": row["language"] or "",
        "format": (row["ext"] or "").lstrip(".").lower() or row["format"],
        "category": cat,
        "category_top": levels[0] if levels else UNCATEGORIZED,
        "category_last": levels[-1] if levels else UNCATEGORIZED,
    }


def render(tpl: str, values: dict[str, str], folder: bool, style: NameStyle | None = None) -> str:
    """Fill a template. In a folder template, '/' (and a category's levels) make folders."""
    style = style or PLAIN

    def value(name: str) -> str:
        v = values.get(name, "")
        if folder and name == "category":
            return _SEP.join(style.field(p.replace("\\", "-")) for p in v.split("/"))
        if name in ALL_AUTHORS.values() and style.spaces != " ":
            v = v.replace(AUTHOR_SEP, " ")  # brian-kernighan-dennis-ritchie, not -&-
        return style.field(v.replace("/", "-").replace("\\", "-"))

    def literal(text: str) -> str:
        if folder:  # keep '/' (a new folder) as it is
            return "/".join(style.literal(t) for t in re.split(r"[/\\]", text))
        return style.literal(text)

    def fill(part: str) -> str:
        pieces = re.split(r"(\{[a-z_]+\})", part)
        return "".join(value(p[1:-1]) if i % 2 else literal(p) for i, p in enumerate(pieces))

    out = []
    for i, part in enumerate(re.split(r"\[([^\]]*)\]", tpl)):
        if i % 2 == 1:  # optional part: only when all its fields have a value
            if all(values.get(n) for n in _TOKEN_RE.findall(part)):
                out.append(fill(part))
        else:
            out.append(fill(part))
    text = "".join(out)
    if style.plain:
        return text
    if folder:
        return "/".join(_SEP.join(style.tidy(x) for x in p.split(_SEP)) for p in text.split("/"))
    return style.tidy(text)


def clean_component(s: str, max_len: int) -> str:
    """One folder or file name that is valid on Windows, macOS and Linux."""
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"\s*:\s*", " - ", s)              # "Dune: Messiah" -> "Dune - Messiah"
    s = s.replace('"', "'").replace("|", "-")
    s = re.sub(r"[<>?*\x00-\x1f\x7f]", "", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"(\s-)+\s*$", "", s)              # dangling " -" from an empty field
    s = re.sub(r"^\s*(-\s)+", "", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", "", s)         # "()" left by an empty field
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > max_len:
        cut = s[:max_len]
        space = cut.rfind(" ")
        s = (cut[:space] if space > max_len * 0.6 else cut).rstrip(" .-,;")
    if not s:
        s = "_"
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def target_path(folder_tpl: str, name_tpl: str, values: dict[str, str],
                style: NameStyle | None = None) -> str:
    """Relative library path ('/' separated) for one book, before conflicts."""
    style = style or PLAIN
    folder_style = style if style.folders else PLAIN
    folder = render(folder_tpl, values, folder=True, style=folder_style).replace("\\", "/").replace(_SEP, "/")
    parts = [clean_component(p, MAX_FOLDER) for p in folder.split("/") if p.strip(" .")]
    ext = "." + values["format"] if values["format"] else ""
    room = MAX_REL - sum(len(p) + 1 for p in parts) - len(ext) - 4  # 4: room for " (9)"
    limit = max(20, min(MAX_STEM, room))
    stem = clean_component(render(name_tpl, values, folder=False, style=style), 10**6)
    if len(stem) > limit:
        stem = _fit_by_shortening_title(name_tpl, values, style, limit, stem)
    return "/".join(parts + [clean_component(stem, limit) + ext])


TITLE_FIELDS = ("title", "short_title")
MIN_TITLE = 15  # a shortened title keeps at least this many characters


def _cut_words(text: str, n: int) -> str:
    """At most n characters, ending on a whole word where possible."""
    if len(text) <= n:
        return text
    cut = text[:n]
    space = cut.rfind(" ")
    return (cut[:space] if space > n * 0.5 else cut).rstrip(" .-,;:")


def _fit_by_shortening_title(name_tpl: str, values: dict[str, str], style: NameStyle,
                             limit: int, stem: str) -> str:
    """A name that is too long loses words from the END OF THE TITLE, so the
    author, year and other parts of the template are always kept."""
    used = [f for f in TITLE_FIELDS if "{" + f + "}" in name_tpl and values.get(f)]
    if not used:
        return stem
    for _ in range(6):  # the style can change lengths a little: a few passes
        excess = len(stem) - limit
        if excess <= 0:
            break
        shorter = dict(values)
        for f in used:
            shorter[f] = _cut_words(values[f], max(MIN_TITLE, len(values[f]) - excess))
        if shorter == values:
            break  # the titles cannot get any shorter: the end of the name is cut instead
        values = shorter
        stem = clean_component(render(name_tpl, values, folder=False, style=style), 10**6)
    return stem


def with_suffix_number(rel: str, n: int) -> str:
    head, _, name = rel.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    name = f"{stem} ({n})" + (f".{ext}" if dot else "")
    return f"{head}/{name}" if head else name


# ------------------------------------------------------------------ where things are


def library_id(dest: Path) -> str | None:
    marker = dest / META_DIR / "library.json"
    try:
        return json.loads(marker.read_text(encoding="utf-8"))["id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _off_drive(path: str) -> str | None:
    """The path without its drive ("E:\\Ebooks\\Library" -> "Ebooks/Library"); None for a relative path."""
    p = Path(path)
    return p.relative_to(p.anchor).as_posix() if p.anchor else None


def locate_library(conn: sqlite3.Connection, dest: str, lib: str | None = None) -> str:
    """Where the library folder ``dest`` is now, when its drive got another letter.

    The same folder is looked for on the other drives and must hold the marker
    of that library (``lib``, or the one copied into that folder before). When it
    is not found, ``dest`` is returned as it is.
    """
    rel = _off_drive(dest)
    if rel is None:
        return dest
    if lib is None:
        runs = conn.execute("SELECT library, dest FROM organize_runs ORDER BY id DESC").fetchall()
        lib = next((r["library"] for r in runs if r["dest"].casefold() == dest.casefold()), None) or next(
            (r["library"] for r in runs if (_off_drive(r["dest"]) or "").casefold() == rel.casefold()), None)
    if lib is None or library_id(Path(dest)) == lib:
        return dest
    for root in drive_roots():
        if library_id(root / rel) == lib:
            return str(root / rel)
    return dest


def reachable_dest(conn: sqlite3.Connection, dest: str) -> str:
    """A library folder given by the user. It is only looked for elsewhere when its
    drive is gone, so a folder on a connected drive is never replaced by another."""
    anchor = Path(dest).anchor
    return dest if not anchor or os.path.isdir(anchor) else locate_library(conn, dest)


def remembered_dest(conn: sqlite3.Connection) -> str:
    """The library folder used last, under the letter its drive has now."""
    dest = db.get_setting(conn, "library_dest") or ""
    return locate_library(conn, dest, db.get_setting(conn, "library_dest_id") or None) if dest else ""


def remember_dest(conn: sqlite3.Connection, plan: "Plan") -> None:
    db.set_setting(conn, "library_dest", plan.dest)
    db.set_setting(conn, "library_dest_id", plan.library or "")


def _create_library(dest: Path) -> str:
    lid = library_id(dest)
    if lid:
        return lid
    lid = uuid.uuid4().hex
    (dest / META_DIR).mkdir(parents=True, exist_ok=True)
    (dest / META_DIR / "library.json").write_text(
        json.dumps({"id": lid, "created_at": db.now_iso(), "tool": "shelfwise"}, indent=2),
        encoding="utf-8",
    )
    return lid


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# ------------------------------------------------------------------ plan


@dataclass
class PlanItem:
    sha256: str
    size: int
    title: str
    authors: str
    category: str
    target: str                     # path in the library
    action: str                     # copy | present | rename | adopt | unavailable
    source_id: int | None = None    # catalog file id of the copy that will be read
    source: str | None = None       # 'drive:/path'
    source_path: str | None = None  # absolute path now, when connected
    current: str | None = None      # rename: current path in the library
    notes: list[str] = field(default_factory=list)
    undecided: bool = False
    review: bool = False
    why_not: list[str] = field(default_factory=list)  # why no copy can be read now

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "sha256", "size", "title", "authors", "category", "target", "action", "source_id",
            "source", "source_path", "current", "notes", "undecided", "review")}


@dataclass
class Plan:
    dest: str
    library: str | None
    folder_template: str
    name_template: str
    items: list[PlanItem]
    style: NameStyle = PLAIN
    skipped_discarded: int = 0
    skipped_undecided: int = 0
    free_bytes: int | None = None
    extras: list[str] = field(default_factory=list)  # in the library but no longer wanted
    scope: str | None = None  # label of the part of the catalog this plan covers (None: everything)
    refreshed: dict[str, str] = field(default_factory=dict)  # old sha -> new sha of files read again

    def count(self, action: str) -> int:
        return sum(1 for i in self.items if i.action == action)

    @property
    def bytes_to_copy(self) -> int:
        return sum(i.size for i in self.items if i.action in ("copy", "adopt"))

    def summary(self) -> dict:
        return {
            "dest": self.dest,
            "library": self.library,
            "folder_template": self.folder_template,
            "name_template": self.name_template,
            "name_style": self.style.as_dict(),
            "style": self.style.describe(),
            "books": len(self.items),
            "copy": self.count("copy"),
            "adopt": self.count("adopt"),
            "rename": self.count("rename"),
            "present": self.count("present"),
            "unavailable": self.count("unavailable"),
            "renamed_for_conflict": sum(1 for i in self.items if any("same name" in n for n in i.notes)),
            "undecided": sum(1 for i in self.items if i.undecided),
            "review": sum(1 for i in self.items if i.review),
            "skipped_discarded": self.skipped_discarded,
            "skipped_undecided": self.skipped_undecided,
            "extras": len(self.extras),
            "scope": self.scope,
            "refreshed": len(self.refreshed),
            "bytes_to_copy": self.bytes_to_copy,
            "free_bytes": self.free_bytes,
            "enough_space": self.free_bytes is None or self.free_bytes > self.bytes_to_copy,
        }


_CALIBRE_BOOK_RE = re.compile(r" \(\d+\)$")


def _in_calibre(rel_path: str, path: Path | None, seen: dict[Path, bool]) -> bool:
    """Whether a scanned file belongs to a Calibre library: ``Author/Title (id)/file``. When its
    drive is not connected that is judged by the folder's name alone, to be on the safe side."""
    parts = rel_path.split("/")
    if len(parts) < 3 or not _CALIBRE_BOOK_RE.search(parts[-2]):
        return False
    if path is None:
        return True
    top = path.parents[2]
    if top not in seen:
        seen[top] = (top / "metadata.db").is_file()
    return seen[top]


def _free_space(dest: Path) -> int | None:
    p = dest
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def build_plan(
    conn: sqlite3.Connection,
    dest: str | os.PathLike,
    folder_template: str | None = None,
    name_template: str | None = None,
    skip_undecided: bool = False,
    style: NameStyle | None = None,
    only: set[str] | None = None,
    scope: str | None = None,
    reread: bool = True,
) -> Plan:
    """What a run would do. Reads the catalog and looks at the disks; copies nothing.

    A book file that changed since the last scan (another program such as
    Calibre wrote into it) is read again at once, so no drive scan is needed;
    ``plan.refreshed`` maps its old hash to the new one. ``reread=False`` only
    reports it.

    ``only`` limits the run to these contents (a list, a category, a drive...),
    so a library can be filled a part at a time; books outside it are left as
    they are. ``scope`` is a label for that part, shown in the summary.
    """
    from .duplicates import find_duplicates

    dest = Path(dest).expanduser()
    if dest.exists() and not dest.is_dir():
        raise OrganizeError(f"not a folder: {dest}")
    if calibre_library(dest.absolute()):
        raise OrganizeError(f"{calibre_library(dest.absolute())} is a Calibre library, which only Calibre may change. "
                            "Choose another folder, and use the Calibre page to add books to it")
    saved_folder, saved_name = templates(conn)
    folder_tpl = saved_folder if folder_template is None else folder_template
    name_tpl = saved_name if name_template is None else name_template
    validate_template(folder_tpl, folder=True)
    validate_template(name_tpl, folder=False)
    style = name_style(conn) if style is None else style
    style.validate()
    dest_abs = dest.resolve() if dest.exists() else dest.absolute()

    mounts = volume_mounts(conn, fresh=True)
    rows: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT f.*, v.name AS volume FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.missing = 0 ORDER BY f.id"
    ):
        rows[r["sha256"]].append(r)
    decisions = db.decisions(conn)
    cats = {r["sha256"]: (r["category"], r["review"]) for r in conn.execute(
        "SELECT sha256, category, review FROM book_categories")}
    undecided = {c.sha256 for g in find_duplicates(conn) if g.status == "pending" for c in g.contents}

    lib = library_id(dest_abs) if dest_abs.is_dir() else None
    recorded: dict[str, sqlite3.Row] = {}
    if lib:
        recorded = {r["sha256"]: r for r in conn.execute(
            "SELECT * FROM library_copies WHERE library = ?", (lib,))}

    plan = Plan(str(dest_abs), lib, folder_tpl, name_tpl, [], style=style, free_bytes=_free_space(dest_abs))
    wanted: list[tuple[PlanItem, str]] = []  # item, base target
    other_libraries: dict[str, Path] | None = None  # looked up only when a book needs them
    changed: list[tuple[sqlite3.Row, Path]] = []  # files that changed on disk since the last scan
    for sha, copies in rows.items():
        if only is not None and sha not in only:
            continue
        if decisions.get(sha) == "discard":
            plan.skipped_discarded += 1
            continue
        if sha in undecided and skip_undecided:
            plan.skipped_undecided += 1
            continue
        meta = sorted(copies, key=lambda r: (r["meta_source"] != "embedded", r["id"]))[0]
        category, review = cats.get(sha, (None, 0))
        values = book_fields(meta, category)
        base = target_path(folder_tpl, name_tpl, values, style)
        # read from a connected copy outside the library, with the expected size
        source = None
        n_changed = len(changed)
        why_not: list[str] = []  # why each copy cannot be read, shown when none can
        for r in sorted(copies, key=lambda r: (r["meta_source"] != "embedded", r["id"])):
            p = file_path(mounts, r)
            if p is None:
                why_not.append(f"drive '{r['volume']}' is not connected")
                continue
            if _under(p, dest_abs):
                continue
            try:
                size = p.stat().st_size
            except FileNotFoundError:
                why_not.append(f"{p} was not found (moved or renamed since the last scan? scan the drive again)")
                continue
            except OSError as exc:
                why_not.append(f"{p} cannot be read: {exc.strerror or exc}")
                continue
            if size == r["size"]:
                source = (r, p)
                break
            if reread:
                changed.append((r, p))
            why_not.append(f"{p} changed since the last scan (size {size} instead of {r['size']}): scan the drive again")
        from_library = None
        if source is None:
            if other_libraries is None:
                other_libraries = _other_libraries(conn, lib, dest_abs)
            from_library = _library_copy(conn, sha, meta["size"], other_libraries)
            if from_library:
                source = (meta, from_library)
        r = source[0] if source else meta
        item = PlanItem(
            sha256=sha, size=meta["size"], title=values["title"],
            authors=meta["authors"] or "", category=category or "",
            target=base, action="copy", source_id=r["id"], source=f"{r['volume']}:/{r['rel_path']}",
            source_path=str(source[1]) if source else None,
            undecided=sha in undecided, review=bool(review),
        )
        item.why_not = why_not
        if len(changed) > n_changed and source is None:
            continue  # read again below, then planned with its new content
        if from_library:
            item.source = str(from_library)
            item.notes.append(f"read from the copy in your other library: {from_library}")
        wanted.append((item, base))

    if changed:
        from .scanner import reread_file

        refreshed: dict[str, str] = {}
        for row, path in changed:
            res = reread_file(conn, row["id"], path)
            if res and res[0] != res[1]:
                refreshed[res[0]] = res[1]
        if only is not None:
            only = only | set(refreshed.values())
        plan = build_plan(conn, dest, folder_template, name_template, skip_undecided, style, only, scope, reread=False)
        plan.refreshed = {**refreshed, **plan.refreshed}
        return plan

    # Names are given out in a stable order; books already in the library at
    # their name keep it, so a re-run never shuffles the (2), (3) suffixes.
    taken: dict[str, str] = {}  # casefolded path -> sha

    def is_ours(rel: str, sha: str) -> bool:
        rec = recorded.get(sha)
        return bool(rec) and rec["rel_path"].casefold() == rel.casefold()

    in_plan = {item.sha256 for item, _ in wanted}
    recorded_at = {rec["rel_path"].casefold(): other for other, rec in recorded.items()}

    def free_on_disk(rel: str, sha: str) -> bool:
        p = dest_abs / Path(*rel.split("/"))
        if not p.exists():
            return True
        # ours already, or one of our copies that this run renames away
        return recorded_at.get(rel.casefold()) in in_plan

    order = sorted(wanted, key=lambda x: (not is_ours(x[1], x[0].sha256), x[1].casefold(), x[0].sha256))
    for item, base in order:
        n, rel = 1, base
        while True:
            key = rel.casefold()
            if key not in taken:
                p = dest_abs / Path(*rel.split("/"))
                if free_on_disk(rel, item.sha256):
                    break
                # a file we did not record: the same book (adopt) or another file
                try:
                    same_size = p.is_file() and p.stat().st_size == item.size
                except OSError:
                    same_size = False
                if same_size and item.sha256 not in recorded:
                    item.action = "adopt"
                    break
            n += 1
            rel = with_suffix_number(base, n)
        if n > 1:
            item.notes.append("another file has the same name: numbered")
        taken[rel.casefold()] = item.sha256
        item.target = rel
        rec = recorded.get(item.sha256)
        if item.action == "adopt":
            item.notes.append("a file of the same size is already there: it is checked and kept if identical")
        elif rec:
            cur = dest_abs / Path(*rec["rel_path"].split("/"))
            try:
                there = cur.stat().st_size == rec["size"]
            except OSError:
                there = False
            if there and rec["rel_path"] == rel:
                item.action = "present"
            elif there:
                item.action, item.current = "rename", rec["rel_path"]
            else:
                item.notes.append("was copied before but is no longer in the library")
        if item.action == "copy" and not item.source_path:
            item.action = "unavailable"
            item.notes.extend(item.why_not or ["no copy is reachable now: connect its drive"])
        plan.items.append(item)
    _find_moved_copies(plan, dest_abs, recorded, taken)
    for sha, rec in recorded.items():
        if only is None and sha not in in_plan and (dest_abs / Path(*rec["rel_path"].split("/"))).is_file():
            plan.extras.append(rec["rel_path"])
    plan.extras.sort(key=str.casefold)
    plan.scope = scope
    plan.items.sort(key=lambda i: i.target.casefold())
    return plan


def scope_books(conn: sqlite3.Connection, dest: str | os.PathLike, only: set[str] | None = None,
                skip_undecided: bool = False) -> list[dict]:
    """The books a run covers, from the catalog alone, before names are chosen.

    One entry per content, by title. ``state`` says what a run does with it:
    ``copy``, ``there`` (already in this library, at ``library_path``),
    ``discarded`` or ``undecided`` (left out by those choices). Whether the
    source can be read now is only checked by :func:`build_plan`.
    """
    dest_abs = Path(dest).expanduser().absolute()
    rows: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.missing = 0 ORDER BY f.id"
    ):
        if only is None or r["sha256"] in only:
            rows[r["sha256"]].append(r)
    decisions = db.decisions(conn)
    undecided: set[str] = set()
    if skip_undecided:
        from .duplicates import find_duplicates

        undecided = {c.sha256 for g in find_duplicates(conn) if g.status == "pending" for c in g.contents}
    lib = library_id(dest_abs)
    recorded = {r["sha256"]: r for r in conn.execute(
        "SELECT * FROM library_copies WHERE library = ?", (lib,))} if lib else {}
    out = []
    for sha, copies in rows.items():
        meta = min(copies, key=lambda r: (r["meta_source"] != "embedded", r["id"]))
        state, library_path = "copy", None
        rec = recorded.get(sha)
        if decisions.get(sha) == "discard":
            state = "discarded"
        elif sha in undecided:
            state = "undecided"
        elif rec:
            try:
                if (dest_abs / Path(*rec["rel_path"].split("/"))).stat().st_size == rec["size"]:
                    state, library_path = "there", rec["rel_path"]
            except OSError:
                pass  # deleted from the library since: it is copied again
        out.append({
            "sha256": sha, "title": meta["title"] or meta["filename"], "authors": meta["authors"] or "",
            "format": meta["format"], "size": meta["size"], "category": meta["category"] or "",
            "volumes": sorted({r["volume"] for r in copies}, key=str.casefold),
            "file_ids": [r["id"] for r in copies], "state": state, "library_path": library_path,
            "current": f"{meta['volume']}:/{meta['rel_path']}", "row": meta,
        })
    out.sort(key=lambda b: (b["title"].casefold(), b["sha256"]))
    return out


_NUMBERED_RE = re.compile(r" \(\d+\)(?=(\.[^./]*)?$)")


def preview_targets(books: list[dict], folder_tpl: str, name_tpl: str, style: NameStyle,
                    per_folder: int = 20, limit: int = 400) -> dict:
    """Where the templates put these books (from :func:`scope_books`), for the folder tree.

    ``folders`` has every destination folder with the number of books that go
    there; ``files`` only the first ones of each. Books that are in the library
    under the same name already are only counted (``staying``). Names that would
    need a number, e.g. "(2)", are settled by :func:`build_plan`.
    """
    validate_template(folder_tpl, folder=True)
    validate_template(name_tpl, folder=False)
    style.validate()
    folders: dict[str, int] = {}
    files: list[dict] = []
    copying = renaming = staying = 0
    for b in books:
        if b["state"] not in ("copy", "there"):
            continue
        new = target_path(folder_tpl, name_tpl, book_fields(b["row"], b["category"] or None), style)
        now = b["library_path"]
        if now is not None and new in (now, _NUMBERED_RE.sub("", now)):
            staying += 1
            continue
        copying += now is None
        renaming += now is not None
        folder = new.rpartition("/")[0]
        folders[folder] = folders.get(folder, 0) + 1
        if folders[folder] <= per_folder and len(files) < limit:
            files.append({"new": new, "current": now or b["current"], "rename": now is not None})
    return {"copying": copying, "renaming": renaming, "staying": staying, "files": files,
            "folders": [{"path": p, "books": n} for p, n in folders.items()]}


def library_folders(dest: str | os.PathLike, limit: int = 20000, seconds: float = 8.0) -> dict:
    """The folders a library has now, with the number of books directly in each.

    ``reachable`` is False when its drive is not connected. A very large or slow
    library is read only in part (``truncated``), upper levels first.
    """
    root = Path(dest).expanduser().absolute()
    out = {"exists": root.is_dir(), "reachable": not root.anchor or os.path.isdir(root.anchor),
           "folders": [], "truncated": False}
    if not out["exists"]:
        return out
    extensions = {"." + e.lower().lstrip(".") for e in DEFAULT_EXTENSIONS}
    stop_at = time.monotonic() + seconds
    todo = deque([("", root)])
    while todo:
        if len(out["folders"]) >= limit or time.monotonic() > stop_at:
            out["truncated"] = True
            break
        rel, folder = todo.popleft()
        books, subfolders = 0, []
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.name.startswith("."):
                        continue  # .shelfwise and other hidden folders
                    if e.is_dir(follow_symlinks=False):
                        subfolders.append(e.name)
                    elif os.path.splitext(e.name)[1].lower() in extensions:
                        books += 1
        except OSError:
            pass  # e.g. System Volume Information: shown, but not opened
        out["folders"].append({"path": rel, "books": books})
        for name in sorted(subfolders, key=str.casefold):
            todo.append((f"{rel}/{name}" if rel else name, folder / name))
    return out


def _other_libraries(conn: sqlite3.Connection, lib: str | None, dest_abs: Path) -> dict[str, Path]:
    """Other library folders that are connected now (id -> folder), from the runs made into them."""
    out: dict[str, Path] = {}
    for r in conn.execute("SELECT library, dest FROM organize_runs ORDER BY id"):
        if r["library"] != lib:
            out[r["library"]] = Path(r["dest"])  # the latest folder of each library wins
    found = {}
    for other, last in out.items():
        folder = Path(locate_library(conn, str(last), other))
        if not _under(folder, dest_abs) and library_id(folder) == other:
            found[other] = folder
    return found


def _library_copy(conn: sqlite3.Connection, sha: str, size: int, libraries: dict[str, Path]) -> Path | None:
    """A copy of this content in another library, when its drive path in the
    catalog cannot be read (moved or renamed since the last scan, or deleted
    after it was copied). The copy is checked against the hash when it is read."""
    if not libraries:
        return None
    for r in conn.execute("SELECT library, rel_path, size FROM library_copies WHERE sha256 = ?", (sha,)):
        folder = libraries.get(r["library"])
        if folder is None or r["size"] != size:
            continue
        p = folder / Path(*r["rel_path"].split("/"))
        try:
            if p.stat().st_size == size:
                return p
        except OSError:
            continue
    return None


class CatalogSync:
    """Keeps the catalog in step with what Shelfwise itself does in a library.

    A library folder can lie inside a drive folder that was scanned (e.g. the
    library on the same external disk as the books). Its files are then in the
    catalog too, and when a run renames or moves one of them (a new title or
    category gives it a new name or folder), the catalog still had the old
    path: the next copy found nothing there ("Not reachable") until the drive
    was scanned again. Moves, copies and undos now update those rows at once.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.places: list[tuple[int, Path, list[str]]] = []  # volume id, mount, scanned folders
        for vid, mount in volume_mounts(conn, fresh=True).items():
            if mount is None:
                continue
            roots = [r[0] for r in conn.execute("SELECT DISTINCT root FROM scans WHERE volume_id = ?", (vid,))]
            try:
                self.places.append((vid, mount.resolve(), roots))
            except OSError:
                continue

    def _where(self, path: Path) -> list[tuple[int, str, bool]]:
        """(volume id, path on that volume, inside a scanned folder) for each volume holding ``path``."""
        try:
            p = path.resolve()
        except OSError:
            return []
        out = []
        for vid, mount, roots in self.places:
            try:
                rel = p.relative_to(mount).as_posix()
            except ValueError:
                continue
            scanned = any(r == "" or rel == r or rel.startswith(r + "/") for r in roots)
            out.append((vid, rel, scanned))
        return out

    def _clear(self, vid: int, rel: str, keep_id: int | None = None) -> None:
        # nothing was at the destination before the move/copy: a row there is stale
        self.conn.execute("DELETE FROM files WHERE volume_id = ? AND rel_path = ? AND id IS NOT ?",
                          (vid, rel, keep_id))

    def moved(self, old: Path, new: Path) -> int:
        n = 0
        try:
            st = new.stat()
        except OSError:
            return 0
        new_at = {vid: rel for vid, rel, _ in self._where(new)}
        for vid, rel, _ in self._where(old):
            row = self.conn.execute("SELECT id FROM files WHERE volume_id = ? AND rel_path = ?", (vid, rel)).fetchone()
            if row is None or vid not in new_at:
                continue
            self._clear(vid, new_at[vid], row["id"])
            self.conn.execute(
                "UPDATE files SET rel_path = ?, filename = ?, mtime = ?, last_seen = ?, missing = 0 WHERE id = ?",
                (new_at[vid], new.name, st.st_mtime, db.now_iso(), row["id"]))
            n += 1
        return n

    def copied(self, new: Path, sha: str, source_id: int | None = None) -> int:
        """Add the new copy to the catalog when it lands in a scanned folder."""
        template = self.conn.execute(
            "SELECT * FROM files WHERE sha256 = ? ORDER BY id = ? DESC, missing, id LIMIT 1", (sha, source_id)).fetchone()
        if template is None:
            return 0
        try:
            st = new.stat()
        except OSError:
            return 0
        n = 0
        for vid, rel, scanned in self._where(new):
            if not scanned:
                continue
            self._clear(vid, rel)
            values = {k: template[k] for k in template.keys() if k != "id"}
            now = db.now_iso()
            values.update(volume_id=vid, rel_path=rel, filename=new.name, mtime=st.st_mtime,
                          ctime=getattr(st, "st_birthtime", st.st_ctime), first_seen=now, last_seen=now, missing=0)
            cols = ", ".join(values)
            self.conn.execute(f"INSERT INTO files ({cols}) VALUES ({', '.join('?' * len(values))})",
                              list(values.values()))
            n += 1
        return n

    def set_aside(self, path: Path, sha: str) -> None:
        """A repeated file left the library. Its row goes, unless it is the last one
        of this content: that one is kept as missing, with the book's details."""
        for vid, rel, _ in self._where(path):
            other = self.conn.execute("SELECT 1 FROM files WHERE sha256 = ? AND missing = 0 "
                                      "AND NOT (volume_id = ? AND rel_path = ?)", (sha, vid, rel)).fetchone()
            self.conn.execute("DELETE FROM files WHERE volume_id = ? AND rel_path = ?" if other else
                              "UPDATE files SET missing = 1 WHERE volume_id = ? AND rel_path = ?", (vid, rel))

    def put_back(self, path: Path, sha: str) -> None:
        n = 0
        for vid, rel, _ in self._where(path):
            n += self.conn.execute("UPDATE files SET missing = 0 WHERE volume_id = ? AND rel_path = ? AND sha256 = ?",
                                   (vid, rel, sha)).rowcount
        if not n:
            self.copied(path, sha)

    def forget(self, path: Path) -> None:
        """Drop the missing record of a file that was deleted for good."""
        for vid, rel, _ in self._where(path):
            self.conn.execute("DELETE FROM files WHERE volume_id = ? AND rel_path = ? AND missing = 1", (vid, rel))

    def removed(self, path: Path) -> int:
        n = 0
        for vid, rel, _ in self._where(path):
            n += self.conn.execute("UPDATE files SET missing = 1 WHERE volume_id = ? AND rel_path = ?",
                                   (vid, rel)).rowcount
        return n


def _find_moved_copies(plan: Plan, dest_abs: Path, recorded: dict, taken: dict) -> None:
    """A book to copy may already be in the library under another name: copied
    earlier with another title or category, when the catalog did not record it
    (e.g. a new catalog). A file there that the catalog does not know, with the
    same size, is checked at run time and moved to the new name if identical,
    instead of leaving two copies."""
    todo = [i for i in plan.items if i.action == "copy" and i.sha256 not in recorded]
    if not todo or not dest_abs.is_dir():
        return
    known = {rec["rel_path"].casefold() for rec in recorded.values()} | set(taken)
    by_size: dict[int, list[str]] = defaultdict(list)
    for root, dirs, files in os.walk(dest_abs):
        if Path(root) == dest_abs:
            dirs[:] = [d for d in dirs if d != META_DIR]
        for name in files:
            if name.endswith(".part") or ".renaming-" in name:
                continue
            p = Path(root) / name
            rel = p.relative_to(dest_abs).as_posix()
            if rel.casefold() in known:
                continue
            try:
                by_size[p.stat().st_size].append(rel)
            except OSError:
                continue
    for item in todo:
        candidates = by_size.get(item.size)
        if candidates:
            item.action, item.current = "adopt", candidates.pop(0)
            item.notes.append(f"a file of the same size is already in the library ({item.current}): "
                              "it is checked and moved here if identical")


# ------------------------------------------------------------------ run


def _hash_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def _copy_verified(src: Path, dst: Path, expected: str) -> None:
    """Copy src to dst through a temporary file, checking both hashes."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while block := fi.read(1024 * 1024):
                h.update(block)
                fo.write(block)
            fo.flush()
            os.fsync(fo.fileno())
        if h.hexdigest() != expected:
            raise OrganizeError("the source changed since it was scanned (rescan its drive)")
        if _hash_file(tmp) != expected:
            raise OrganizeError("the copy does not match the original (disk error?)")
        try:
            shutil.copystat(src, tmp)
        except OSError:
            pass
        if dst.exists():
            raise OrganizeError("a file appeared at the destination meanwhile")
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()


def _record(conn, lib: str, run_id: int, action: str, item: PlanItem, src: str | None) -> None:
    now = db.now_iso()
    conn.execute(
        "INSERT INTO library_copies (library, sha256, rel_path, size, copied_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(library, sha256) DO UPDATE SET rel_path = excluded.rel_path, size = excluded.size, "
        "copied_at = excluded.copied_at",
        (lib, item.sha256, item.target, item.size, now),
    )
    conn.execute(
        "INSERT INTO organize_log (run_id, action, sha256, src, dst, done_at) VALUES (?, ?, ?, ?, ?, ?)",
        (run_id, action, item.sha256, src, item.target, now),
    )
    conn.commit()


def run_plan(
    conn: sqlite3.Connection,
    plan: Plan,
    progress: Callable[[str, str], None] | None = None,
    report: bool = True,
) -> dict:
    """Carry out a plan: renames inside the library first, then copies.

    ``report=False`` skips the list of files that could be deleted elsewhere,
    which only changes when something was copied."""
    progress = progress or (lambda e, i: None)
    dest = Path(plan.dest)
    if not plan.summary()["enough_space"]:
        raise OrganizeError(
            f"not enough free space in {dest}: {plan.bytes_to_copy} bytes to copy, {plan.free_bytes} free")
    dest.mkdir(parents=True, exist_ok=True)
    lib = _create_library(dest)
    if plan.library and plan.library != lib:
        raise OrganizeError("the library folder changed since the preview; preview again")
    cur = conn.execute(
        "INSERT INTO organize_runs (library, dest, folder_template, name_template, name_style, started_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (lib, str(dest), plan.folder_template, plan.name_template,
         None if plan.style.plain else json.dumps(plan.style.as_dict()), db.now_iso()),
    )
    run_id = cur.lastrowid
    conn.commit()
    counts = {"copied": 0, "renamed": 0, "adopted": 0, "present": 0, "unavailable": 0, "failed": 0}
    errors: list[tuple[str, str]] = []
    sync = CatalogSync(conn)

    def abs_(rel: str) -> Path:
        return dest / Path(*rel.split("/"))

    # 1. renames, in two steps so that two books can swap names
    renames = [i for i in plan.items if i.action == "rename"]
    staged: list[tuple[PlanItem, Path]] = []
    for item in renames:
        tmp = abs_(item.current).with_name(abs_(item.current).name + f".renaming-{run_id}")
        try:
            os.replace(abs_(item.current), tmp)
            staged.append((item, tmp))
        except OSError as exc:
            counts["failed"] += 1
            errors.append((item.current, f"cannot rename: {exc.strerror or exc}"))
    for item, tmp in staged:
        dst = abs_(item.target)
        try:
            if dst.exists():
                raise OrganizeError("a file with the new name already exists")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dst)
            _remove_empty_dirs(abs_(item.current).parent, dest)
            sync.moved(abs_(item.current), dst)
            _record(conn, lib, run_id, "rename", item, item.current)
            counts["renamed"] += 1
            progress("renamed", item.target)
        except (OSError, OrganizeError) as exc:
            os.replace(tmp, abs_(item.current))
            counts["failed"] += 1
            errors.append((item.current, f"cannot rename: {getattr(exc, 'strerror', None) or exc}"))
            progress("error", item.current)

    # 2. copies (and files already there that may be the same book)
    taken = {i.target.casefold() for i in plan.items}
    for item in plan.items:
        if item.action in ("present", "rename"):
            if item.action == "present":
                counts["present"] += 1
                progress("present", item.target)
            continue
        if item.action == "unavailable":
            counts["unavailable"] += 1
            progress("unavailable", item.title)
            continue
        try:
            if item.action == "adopt" and item.current:
                # the same book under an older name: move it, or copy if it differs
                cur = abs_(item.current)
                if (cur.is_file() and not abs_(item.target).exists()
                        and _hash_file(cur) == item.sha256):
                    abs_(item.target).parent.mkdir(parents=True, exist_ok=True)
                    os.replace(cur, abs_(item.target))
                    _remove_empty_dirs(cur.parent, dest)
                    sync.moved(cur, abs_(item.target))
                    _record(conn, lib, run_id, "rename", item, item.current)
                    counts["renamed"] += 1
                    progress("renamed", item.target)
                    continue
                if not item.source_path:
                    raise OrganizeError("no copy is reachable now: connect its drive")
            elif item.action == "adopt":
                if _hash_file(abs_(item.target)) == item.sha256:
                    _record(conn, lib, run_id, "adopt", item, None)
                    counts["adopted"] += 1
                    progress("adopted", item.target)
                    continue
                n, base = 2, item.target
                while (abs_(with_suffix_number(base, n)).exists()
                       or with_suffix_number(base, n).casefold() in taken):
                    n += 1
                item.target = with_suffix_number(base, n)
                taken.add(item.target.casefold())
            src = Path(item.source_path)
            if abs_(item.target).exists():
                raise OrganizeError("a file with this name appeared in the library meanwhile")
            _copy_verified(src, abs_(item.target), item.sha256)
            sync.copied(abs_(item.target), item.sha256, item.source_id)
            _record(conn, lib, run_id, "copy", item, item.source)
            counts["copied"] += 1
            progress("copied", item.target)
        except (OSError, OrganizeError) as exc:
            counts["failed"] += 1
            errors.append((item.source or item.target, str(getattr(exc, "strerror", None) or exc)))
            progress("error", item.source or item.target)

    conn.execute(
        "UPDATE organize_runs SET finished_at = ?, copied = ?, renamed = ?, failed = ? WHERE id = ?",
        (db.now_iso(), counts["copied"] + counts["adopted"], counts["renamed"], counts["failed"], run_id),
    )
    conn.commit()
    result = {"run_id": run_id, "dest": str(dest), **counts, "errors": errors[:100]}
    if report:
        rep = deletable(conn, dest)
        result.update(deletable=rep["count"], deletable_bytes=rep["bytes"],
                      report_file=str(write_report(rep, dest)))
    return result


def _remove_empty_dirs(folder: Path, root: Path) -> None:
    root = root.resolve()
    folder = folder.resolve()
    while folder != root and _under(folder, root):
        try:
            folder.rmdir()  # only succeeds when empty
        except OSError:
            return
        folder = folder.parent


# ------------------------------------------------------------------ update after an edit

Layout = tuple[str, str, str]  # folder template, name template, JSON of the style ("" = as written)


def _layout_style(raw: str) -> NameStyle:
    try:
        return NameStyle.from_dict(json.loads(raw)) if raw else PLAIN
    except (ValueError, TypeError):
        return PLAIN


@dataclass
class LibraryUpdates:
    """Copies in the library whose name or folder no longer follows from the book's details."""

    dest: str = ""
    library: str | None = None
    reachable: bool = True          # False: the library's drive is not connected
    items: list[tuple[PlanItem, Layout]] = field(default_factory=list)

    def as_dict(self, limit: int = 20) -> dict:
        return {"dest": self.dest, "reachable": self.reachable, "count": len(self.items),
                "items": [{"sha256": i.sha256, "title": i.title, "from": i.current, "to": i.target}
                          for i, _ in self.items[:limit]]}


def library_updates(conn: sqlite3.Connection, shas: Iterable[str] | None = None) -> LibraryUpdates:
    """Which of these books (default: all) an edit left with an old name or folder
    in the library folder copied to last.

    Each copy is compared with the name that the templates it was copied with
    give it now. So only a change to the book's details counts: templates chosen
    since are applied by the next copy, as before. The one exception is First
    author / All authors, where the choice in use now counts: otherwise a second
    author added to a book copied with First author would never show. The disk is only looked at
    when there is something to update; a copy that is gone from it is left out.
    """
    last = conn.execute(
        "SELECT library, dest FROM organize_runs r WHERE EXISTS "
        "(SELECT 1 FROM library_copies c WHERE c.library = r.library) ORDER BY id DESC LIMIT 1").fetchone()
    if last is None:
        return LibraryUpdates()
    out = LibraryUpdates(dest=last["dest"], library=last["library"])
    wanted = None if shas is None else set(shas)
    recorded = {r["sha256"]: r["rel_path"] for r in conn.execute(
        "SELECT sha256, rel_path FROM library_copies WHERE library = ?", (out.library,))
        if wanted is None or r["sha256"] in wanted}
    if not recorded:
        return out
    if len(recorded) <= 500:
        only, params = f"AND %s.sha256 IN ({','.join('?' * len(recorded))})", list(recorded)
    else:
        only, params = "", []
    layouts: dict[str, Layout] = {}
    for r in conn.execute(
        "SELECT l.sha256, r.folder_template, r.name_template, r.name_style FROM organize_log l "
        "JOIN organize_runs r ON r.id = l.run_id WHERE r.library = ? AND r.undone_at IS NULL "
        f"{only and only % 'l'} ORDER BY l.id", (out.library, *params)):
        layouts[r["sha256"]] = (r["folder_template"], r["name_template"], r["name_style"] or "")
    # the same file gives the details as in build_plan; a book whose original is gone still has its record
    meta: dict[str, sqlite3.Row] = {}
    for r in conn.execute(
        "SELECT f.*, bc.category FROM files f LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        f"WHERE 1 {only and only % 'f'} ORDER BY f.missing, f.meta_source IS NOT 'embedded', f.id", params):
        if r["sha256"] in recorded:
            meta.setdefault(r["sha256"], r)
    chosen_name = templates(conn)[1]
    styles: dict[str, NameStyle] = {}
    for sha, rel in recorded.items():
        row = meta.get(sha)
        if row is None:
            continue
        layout = layouts.get(sha)
        if layout is None:  # another program changed the original since, so its hash is new: go by the path
            run = conn.execute(
                "SELECT r.folder_template, r.name_template, r.name_style FROM organize_runs r "
                "LEFT JOIN organize_log l ON l.run_id = r.id AND l.dst = ? "
                "WHERE r.library = ? AND r.undone_at IS NULL ORDER BY l.id IS NULL, r.id DESC LIMIT 1",
                (rel, out.library)).fetchone()
            if run is None:
                continue
            layout = (run[0], run[1], run[2] or "")
        if not row["title"] and row["filename"] == rel.rpartition("/")[2]:
            continue  # known only by the name it has in the library: nothing to correct
        folder_tpl, name_tpl, raw = layout
        name_tpl = follow_authors(name_tpl, chosen_name)
        layout = (folder_tpl, name_tpl, raw)
        if raw not in styles:
            styles[raw] = _layout_style(raw)
        values = book_fields(row, row["category"])
        target = target_path(folder_tpl, name_tpl, values, styles[raw])
        if target in (rel, _NUMBERED_RE.sub("", rel)):
            continue
        out.items.append((PlanItem(
            sha256=sha, size=row["size"], title=values["title"], authors=row["authors"] or "",
            category=row["category"] or "", target=target, action="rename", current=rel), layout))
    if out.items:
        out.dest = locate_library(conn, out.dest, out.library)
        out.reachable = library_id(Path(out.dest)) == out.library
        if out.reachable:
            dest = Path(out.dest)
            out.items = [x for x in out.items if (dest / Path(*x[0].current.split("/"))).is_file()]
    out.items.sort(key=lambda x: x[0].target.casefold())
    return out


def update_library(conn: sqlite3.Connection, shas: Iterable[str],
                   progress: Callable[[str, str], None] | None = None) -> dict:
    """Move or rename the library copies of these books to follow their details.

    Nothing is copied or added. It is a run like any other, so History can undo
    it; copies made with different templates keep theirs, in a run for each.
    """
    todo = library_updates(conn, shas)
    counts = {"dest": todo.dest, "renamed": 0, "failed": 0, "errors": [], "moved_to": []}
    if not todo.items:
        return counts
    if not todo.reachable:
        raise OrganizeError(f"the library folder {todo.dest} cannot be reached now: connect its drive")
    dest = Path(todo.dest)
    by_layout: dict[Layout, list[PlanItem]] = defaultdict(list)
    for item, layout in todo.items:
        by_layout[layout].append(item)
    sizes = {r["sha256"]: r["size"] for r in conn.execute(
        "SELECT sha256, size FROM library_copies WHERE library = ?", (todo.library,))}
    for (folder_tpl, name_tpl, raw), items in by_layout.items():
        # two books may swap names: run_plan sets all of a run's files aside first
        leaving = {i.current.casefold() for i in items}
        taken: set[str] = set()
        for item in items:
            n, base = 1, item.target
            while item.target.casefold() in taken or (
                    item.target.casefold() not in leaving and (dest / Path(*item.target.split("/"))).exists()):
                n += 1
                item.target = with_suffix_number(base, n)
            taken.add(item.target.casefold())
            item.size = sizes[item.sha256]
        res = run_plan(conn, Plan(str(dest), todo.library, folder_tpl, name_tpl, items, _layout_style(raw)),
                       progress=progress, report=False)
        failed = {path for path, _ in res["errors"]}
        counts["renamed"] += res["renamed"]
        counts["failed"] += res["failed"]
        counts["errors"] += res["errors"]
        counts["moved_to"] += [i.target for i in items if i.current not in failed]
    counts["moved_to"] = counts["moved_to"][:20]
    return counts


# ------------------------------------------------------------------ history and undo

# Runs whose set-aside files were all deleted for good: nothing is left to undo.
_PURGED_RUN = ("(EXISTS (SELECT 1 FROM library_removed x WHERE x.run_id = organize_runs.id) AND NOT EXISTS "
               "(SELECT 1 FROM library_removed x WHERE x.run_id = organize_runs.id AND x.purged_at IS NULL))")


def history(conn: sqlite3.Connection, dest: str | os.PathLike) -> list[dict]:
    lib = library_id(Path(dest).expanduser())
    if not lib:
        return []
    out = []
    for r in conn.execute(
        f"SELECT *, {_PURGED_RUN} AS purged, (SELECT COUNT(*) FROM library_removed x "
        "WHERE x.run_id = organize_runs.id) AS set_aside "
        "FROM organize_runs WHERE library = ? ORDER BY id DESC", (lib,)):
        d = dict(r)
        try:
            d["style"] = NameStyle.from_dict(json.loads(d["name_style"])).describe() if d.get("name_style") else "as written"
        except (ValueError, TypeError):
            d["style"] = "?"
        out.append(d)
    return out


def undo_run(
    conn: sqlite3.Connection,
    dest: str | os.PathLike,
    run_id: int | None = None,
    progress: Callable[[str, str], None] | None = None,
) -> dict:
    """Undo a run (the latest one by default): delete the copies it made, after
    checking they are still the same file, and put renamed books and repeated
    files that were set aside back.

    Only files inside the library are touched."""
    progress = progress or (lambda e, i: None)
    dest = Path(dest).expanduser()
    lib = library_id(dest)
    if not lib:
        raise OrganizeError(f"{dest} is not a library made by Shelfwise")
    if run_id is None:
        row = conn.execute(
            f"SELECT id FROM organize_runs WHERE library = ? AND undone_at IS NULL AND NOT {_PURGED_RUN} "
            "ORDER BY id DESC LIMIT 1", (lib,)).fetchone()
        if not row:
            raise OrganizeError("nothing to undo")
        run_id = row["id"]
    run = conn.execute("SELECT * FROM organize_runs WHERE id = ? AND library = ?", (run_id, lib)).fetchone()
    if not run:
        raise OrganizeError(f"run {run_id} is not a run of this library")
    if run["undone_at"]:
        raise OrganizeError(f"run {run_id} was already undone")
    later = conn.execute(
        f"SELECT COUNT(*) FROM organize_runs WHERE library = ? AND id > ? AND undone_at IS NULL AND NOT {_PURGED_RUN}",
        (lib, run_id)).fetchone()[0]
    if later:
        raise OrganizeError("undo the later runs first (newest first)")

    counts = {"removed": 0, "restored": 0, "kept": 0, "skipped": 0}
    notes: list[tuple[str, str]] = []
    sync = CatalogSync(conn)
    entries = conn.execute(
        "SELECT * FROM organize_log WHERE run_id = ? ORDER BY id DESC", (run_id,)).fetchall()
    for e in entries:
        p = dest / Path(*e["dst"].split("/"))
        rec = conn.execute("SELECT * FROM library_copies WHERE library = ? AND sha256 = ?",
                           (lib, e["sha256"])).fetchone()
        if e["action"] == "adopt":  # the file was already there: just forget it
            conn.execute("DELETE FROM library_copies WHERE library = ? AND sha256 = ?", (lib, e["sha256"]))
            counts["kept"] += 1
            continue
        if not p.is_file():
            counts["skipped"] += 1
            notes.append((e["dst"], "not in the library any more"))
            continue
        if e["action"] == "copy":
            if _hash_file(p) != e["sha256"]:
                counts["skipped"] += 1
                notes.append((e["dst"], "changed since it was copied: left in place"))
                continue
            p.unlink()
            _remove_empty_dirs(p.parent, dest)
            sync.removed(p)
            if rec and rec["rel_path"] == e["dst"]:
                conn.execute("DELETE FROM library_copies WHERE library = ? AND sha256 = ?", (lib, e["sha256"]))
            counts["removed"] += 1
            progress("removed", e["dst"])
        else:  # rename: put it back
            old = dest / Path(*e["src"].split("/"))
            if old.exists():
                counts["skipped"] += 1
                notes.append((e["dst"], f"cannot go back to {e['src']}: a file is there"))
                continue
            old.parent.mkdir(parents=True, exist_ok=True)
            os.replace(p, old)
            _remove_empty_dirs(p.parent, dest)
            sync.moved(p, old)
            conn.execute("UPDATE library_copies SET rel_path = ? WHERE library = ? AND sha256 = ?",
                         (e["src"], lib, e["sha256"]))
            counts["restored"] += 1
            progress("restored", e["src"])
    from .repeats import put_back

    put_back(conn, dest, lib, run_id, sync, counts, notes, progress)
    conn.execute("UPDATE organize_runs SET undone_at = ? WHERE id = ?", (db.now_iso(), run_id))
    conn.commit()
    return {"run_id": run_id, **counts, "notes": notes[:100]}


# ------------------------------------------------------------------ report


def deletable(conn: sqlite3.Connection, dest: str | os.PathLike) -> dict:
    """Files outside the library that could be deleted: the library holds an
    identical copy, or the version you kept of that book. Never deletes."""
    from .duplicates import find_duplicates

    dest = Path(dest).expanduser()
    lib = library_id(dest)
    out = {"dest": str(dest), "library": lib, "count": 0, "bytes": 0, "files": [], "not_in_library": 0, "in_calibre": 0}
    if not lib:
        return out
    in_lib: dict[str, str] = {}
    for r in conn.execute("SELECT * FROM library_copies WHERE library = ?", (lib,)):
        p = dest / Path(*r["rel_path"].split("/"))
        try:
            if p.stat().st_size == r["size"]:
                in_lib[r["sha256"]] = r["rel_path"]
        except OSError:
            pass
    kept_for: dict[str, list[str]] = {}
    decisions = db.decisions(conn)
    for g in find_duplicates(conn):
        kept = [c.sha256 for c in g.contents if c.sha256 in in_lib and decisions.get(c.sha256) == "keep"]
        for c in g.contents:
            if decisions.get(c.sha256) == "discard" and kept:
                kept_for[c.sha256] = kept
    mounts = volume_mounts(conn, fresh=True)
    files = []
    outside: set[str] = set()
    calibre_tops: dict[Path, bool] = {}
    for r in conn.execute(
        "SELECT f.*, v.name AS volume FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.missing = 0 ORDER BY v.name, f.rel_path"
    ):
        p = file_path(mounts, r)
        if p is not None and _under(p, dest):
            continue  # the library itself
        outside.add(r["sha256"])
        if r["sha256"] in in_lib:
            reason, lib_file = "identical copy in the library", in_lib[r["sha256"]]
        elif r["sha256"] in kept_for:
            reason, lib_file = "version you discarded; the kept version is in the library", in_lib[kept_for[r["sha256"]][0]]
        else:
            continue
        if _in_calibre(r["rel_path"], p, calibre_tops):
            out["in_calibre"] += 1  # deleting it there would break Calibre's library
            continue
        files.append({
            "id": r["id"], "volume": r["volume"], "rel_path": r["rel_path"],
            "full_path": str(p) if p else None, "connected": p is not None,
            "size": r["size"], "title": r["title"] or r["filename"],
            "reason": reason, "library_file": lib_file,
        })
    out["files"] = files
    out["count"] = len(files)
    out["bytes"] = sum(f["size"] for f in files)
    out["not_in_library"] = sum(
        1 for sha in outside if sha not in in_lib and sha not in kept_for and decisions.get(sha) != "discard")
    return out


REPORT_COLUMNS = ("drive", "path", "full_path", "size", "title", "reason", "library_file")


def write_report(report: dict, dest: Path, path: Path | None = None) -> Path:
    if path is None:
        stamp = db.now_iso().replace(":", "").replace("-", "")[:15]
        path = dest / META_DIR / f"deletable-{stamp}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:  # BOM: Excel reads accents right
        w = csv.writer(fh)
        w.writerow(REPORT_COLUMNS)
        for f in report["files"]:
            w.writerow([f["volume"], f["rel_path"], f["full_path"] or "", f["size"], f["title"],
                        f["reason"], f["library_file"]])
    return path


def preview_names(conn: sqlite3.Connection, folder_tpl: str, name_tpl: str, limit: int = 8,
                  style: NameStyle | None = None, only: set[str] | None = None) -> list[dict]:
    """A few books with their current name and the one the templates (and style) give them.

    With ``only`` (the books chosen for a run), those books are shown instead of samples.
    """
    validate_template(folder_tpl, folder=True)
    validate_template(name_tpl, folder=False)
    style = name_style(conn) if style is None else style
    if only is not None:
        shas = sorted(only)[:5000]
        marks = ",".join("?" * len(shas)) or "NULL"
        rows = conn.execute(
            "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
            f"LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.missing = 0 AND f.sha256 IN ({marks}) "
            "GROUP BY f.sha256 ORDER BY COALESCE(f.title, f.filename) COLLATE NOCASE LIMIT ?", (*shas, limit)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
            "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.missing = 0 "
            "GROUP BY f.sha256 ORDER BY (f.meta_source = 'embedded') DESC, (f.year IS NOT NULL) DESC, "
            "(bc.category IS NOT NULL) DESC, f.id LIMIT ?", (limit,)
        ).fetchall()
    return [{
        "current": f"{r['volume']}:/{r['rel_path']}",
        "new": target_path(folder_tpl, name_tpl, book_fields(r, r["category"]), style),
    } for r in rows]
