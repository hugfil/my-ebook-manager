"""Find groups of files that are probably the same book.

Files are first grouped by content (SHA-256). Distinct contents are then linked
when they look like the same book:

  exact  - byte-identical copies (same SHA-256)
  isbn   - same ISBN
  title  - same normalised title and same author surnames
  fuzzy  - similar title (rapidfuzz) by the same first-author surname
  joined - the user said they are the same book

Links are merged into groups. Nothing is decided automatically: different
contents in a group may be different editions, formats or scans, and the user
chooses (``suggest`` only proposes one). A group of byte-identical copies only
has nothing to choose: its status is "identical" and it needs no review.
Pairs the user marked as "not duplicates" are never linked.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations, product

from rapidfuzz import fuzz

from . import db
from .db import decisions as load_decisions
from .db import not_duplicate_pairs, same_book_pairs
from .normalize import author_surname, book_key, normalize_title

KINDS = ("exact", "isbn", "title", "fuzzy", "joined")

MAX_JOIN = 50  # contents joined in one go: a book does not have more, a mistaken selection may


@dataclass
class Content:
    sha256: str
    files: list[sqlite3.Row]
    decision: str | None = None  # 'keep' | 'discard' | None

    @property
    def best(self) -> sqlite3.Row:
        # prefer a copy whose metadata came from inside the file
        return sorted(self.files, key=lambda r: (r["meta_source"] != "embedded", r["id"]))[0]


@dataclass
class DuplicateGroup:
    contents: list[Content]
    reasons: set[str] = field(default_factory=set)
    score: float | None = None  # lowest fuzzy score that linked this group

    @property
    def files(self) -> list[sqlite3.Row]:
        return [f for c in self.contents for f in c.files]

    @property
    def key(self) -> str:
        """Stable id for the group: the smallest content hash in it."""
        return min(c.sha256 for c in self.contents)[:16]

    @property
    def same_folder_formats(self) -> list[str]:
        """Folders ('drive:/dir') holding this book in two or more formats.

        Often intentional (e.g. book.epub next to book.pdf), so it is shown as a
        notice only; the group is still listed for review.
        """
        formats: dict[tuple[str, str], set[str]] = defaultdict(set)
        for f in self.files:
            folder = f["rel_path"].rsplit("/", 1)[0] if "/" in f["rel_path"] else ""
            formats[(f["volume"], folder)].add(f["format"])
        return sorted(f"{vol}:/{folder}" for (vol, folder), fmts in formats.items() if len(fmts) > 1)

    @property
    def status(self) -> str:
        """'decided' when every version has a decision and at least one is kept;
        'identical' when the group is byte-identical copies only (nothing to choose)."""
        ds = [c.decision for c in self.contents]
        if all(ds) and "keep" in ds:
            return "decided"
        if len(self.contents) == 1 and not any(ds):
            return "identical"
        return "pending"

    @property
    def title(self) -> str:
        best = self.contents[0].best
        return best["title"] or best["filename"]


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def find_duplicates(
    conn: sqlite3.Connection,
    kinds: tuple[str, ...] = KINDS,
    fuzzy_threshold: float = 88.0,
    volume: str | None = None,
    status: str | None = None,
    include: set[str] | None = None,
) -> list[DuplicateGroup]:
    """The groups in the catalog. ``include``: contents to compare even when every
    file of theirs is missing (e.g. books whose only copy is in the library)."""
    sql = (
        "SELECT f.*, v.name AS volume FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.missing = ? ORDER BY f.id"
    )
    by_sha: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in conn.execute(sql, (0,)):
        by_sha[row["sha256"]].append(row)
    if include:
        gone = include - by_sha.keys()
        for row in conn.execute(sql, (1,)):
            if row["sha256"] in gone:
                by_sha[row["sha256"]].append(row)
    chosen = load_decisions(conn)
    contents = {sha: Content(sha, rows, chosen.get(sha)) for sha, rows in by_sha.items()}
    ignored = not_duplicate_pairs(conn)
    apart = {sha for pair in ignored for sha in pair}

    edges: dict[tuple[str, str], set[str]] = defaultdict(set)
    scores: dict[tuple[str, str], float] = {}

    def link(a: str, b: str, kind: str, score: float | None = None) -> None:
        if a == b:
            return
        pair = (a, b) if a < b else (b, a)
        if pair in ignored:
            return
        edges[pair].add(kind)
        if score is not None:
            scores[pair] = min(score, scores.get(pair, 100.0))

    def link_buckets(buckets: dict[str, list[str]], kind: str) -> None:
        for shas in buckets.values():
            if apart.isdisjoint(shas):
                for other in shas[1:]:
                    link(shas[0], other, kind)
            else:  # the first one may be the different book: the others must still find each other
                for a, b in combinations(shas, 2):
                    link(a, b, kind)

    if "isbn" in kinds:
        buckets: dict[str, list[str]] = defaultdict(list)
        for c in contents.values():
            if c.best["isbn"]:
                buckets[c.best["isbn"]].append(c.sha256)
        link_buckets(buckets, "isbn")

    if "title" in kinds:
        buckets = defaultdict(list)
        for c in contents.values():
            key = book_key(c.best["title"], c.best["authors"])
            if key and not key.endswith("|"):  # require at least one author
                buckets[key].append(c.sha256)
        link_buckets(buckets, "title")

    if "fuzzy" in kinds:
        blocks: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for c in contents.values():
            surname = author_surname(c.best["authors"])
            title = normalize_title(c.best["title"])
            if surname and len(title) >= 3:
                blocks[surname].append((c.sha256, title))
        for items in blocks.values():
            if len(items) < 2:
                continue
            for i in range(len(items)):
                for j in range(i + 1, len(items)):
                    score = fuzz.token_sort_ratio(
                        items[i][1], items[j][1], score_cutoff=fuzzy_threshold
                    )
                    if score:
                        link(items[i][0], items[j][0], "fuzzy", float(score))

    if "joined" in kinds:
        for a, b in same_book_pairs(conn):
            if a in contents and b in contents:
                link(a, b, "joined")

    uf = _UnionFind()
    for a, b in edges:
        uf.union(a, b)
    members: dict[str, list[str]] = defaultdict(list)
    for sha in contents:
        if sha in uf.parent:
            members[uf.find(sha)].append(sha)

    groups: list[DuplicateGroup] = []
    for shas in members.values():
        group = DuplicateGroup([contents[s] for s in shas])
        shaset = set(shas)
        for (a, b), ks in edges.items():
            if a in shaset:
                group.reasons |= ks
                if (a, b) in scores:
                    group.score = min(scores[(a, b)], group.score or 100.0)
        groups.append(group)
    # contents that are only linked to themselves: plain byte-identical copies
    if "exact" in kinds:
        for sha, c in contents.items():
            if sha not in uf.parent and len(c.files) > 1:
                groups.append(DuplicateGroup([c]))
    for g in groups:
        if any(len(c.files) > 1 for c in g.contents):
            g.reasons.add("exact")
        g.contents.sort(key=lambda c: (-len(c.files), c.best["format"], -c.best["size"]))

    groups = [g for g in groups if g.reasons & set(kinds)]
    if volume:
        groups = [g for g in groups if any(f["volume"] == volume for f in g.files)]
    if status:
        groups = [g for g in groups if g.status == status]
    groups.sort(key=lambda g: g.title.lower())
    return groups


# Formats that reflow and carry metadata best come first; unknown formats last.
FORMAT_RANK = {"epub": 6, "azw3": 5, "kfx": 5, "mobi": 4, "azw": 4, "fb2": 3, "pdf": 2, "djvu": 1, "cbz": 1, "cbr": 1}
_FACTS = (
    ("format", lambda c: FORMAT_RANK.get((c.best["format"] or "").lower(), 0)),
    ("isbn", lambda c: bool(c.best["isbn"])),
    ("embedded", lambda c: c.best["meta_source"] == "embedded"),
    ("details", lambda c: sum(1 for k in ("title", "authors", "year", "isbn", "publisher", "language") if c.best[k])),
    ("copies", lambda c: len(c.files)),
)


def suggest(group: DuplicateGroup) -> tuple[str, list[str]] | None:
    """The version that is probably best to keep, and why; None when it is a tie.

    Only a proposal shown in the UI: nothing is decided until the user accepts it.
    """
    if len(group.contents) < 2:
        return None

    def facts(c: Content) -> tuple:
        return tuple(get(c) for _, get in _FACTS)

    ranked = sorted(group.contents, key=facts, reverse=True)
    top, others = facts(ranked[0]), [facts(c) for c in ranked[1:]]
    if top == others[0]:
        return None
    best = ranked[0]
    labels = {
        "format": f"{(best.best['format'] or '').upper()} format",
        "isbn": "has an ISBN",
        "embedded": "details read from inside the file",
        "details": "more details filled in",
        "copies": "more copies",
    }
    # facts where it beats every other version; else the first one that decided the tie
    why = [labels[name] for i, (name, _) in enumerate(_FACTS) if all(top[i] > o[i] for o in others)]
    if not why:
        i = next(i for i in range(len(top)) if top[i] != others[0][i])
        why = [labels[_FACTS[i][0]]]
    return best.sha256, why


def join_books(conn: sqlite3.Connection, shas: list[str]) -> int:
    """Make these contents one book, also when their details differ or they were marked as
    different books before. Returns how many contents were joined."""
    shas = sorted(set(shas))
    if len(shas) < 2:
        raise ValueError("choose at least two different files; identical copies are already one book")
    if len(shas) > MAX_JOIN:
        raise ValueError(f"at most {MAX_JOIN} files can be joined at once")
    db.add_same_book(conn, shas)
    return len(shas)


def group_of(conn: sqlite3.Connection, shas: list[str]) -> list[str]:
    """Every content in the groups that have any of these."""
    wanted = set(shas)
    found = {c.sha256 for g in find_duplicates(conn) if wanted & {c.sha256 for c in g.contents} for c in g.contents}
    return sorted(wanted | found)


def separate(conn: sqlite3.Connection, different: list[str]) -> int:
    """Take these contents out of their group, as another book; the others stay together.

    Decisions that no longer make sense are cleared. Returns how many stayed together.
    """
    out = set(different)
    rest = [s for s in group_of(conn, different) if s not in out]
    if not rest:
        raise ValueError("leave at least one file that is not a different book")
    db.set_different(conn, product(sorted(out), rest))
    if len(rest) > 1 and not any(set(rest) <= {c.sha256 for c in g.contents} for g in find_duplicates(conn)):
        db.add_same_book(conn, rest)  # only the one taken out held them together
    chosen = load_decisions(conn)
    cleared = sorted(out)
    if len(rest) < 2 or "keep" not in {chosen.get(s) for s in rest}:
        cleared += rest
    db.clear_decisions(conn, cleared)
    return len(rest)


def keep_versions(conn: sqlite3.Connection, keep: list[str]) -> list[DuplicateGroup]:
    """Keep these versions; every other version in their groups is marked discard.

    Returns the groups that were affected.
    """
    from .db import set_decisions

    keep_set = set(keep)
    affected = [g for g in find_duplicates(conn) if keep_set & {c.sha256 for c in g.contents}]
    discard = [c.sha256 for g in affected for c in g.contents if c.sha256 not in keep_set]
    set_decisions(conn, sorted(keep_set), discard)
    return affected
