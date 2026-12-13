"""Categories: a hierarchical list (e.g. "Development/Java") and automatic suggestions.

Each content (SHA-256, so identical copies share it) gets at most one category.
Suggestions come from, in order of trust:

  embedded  subjects/genres/keywords stored inside the file
  online    subjects returned by an online lookup (only when the user runs it)
  folder    names of the folders the file is in
  keyword   keywords in the title or publisher

Keyword rules map a word or phrase (English or Portuguese) to a category and
are matched against each of those texts. A category set by the user ("manual")
is never changed automatically.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Iterable

from .db import now_iso
from .normalize import strip_accents

SOURCES = ("manual", "embedded", "online", "folder", "keyword")
# Lower number wins when several sources suggest something.
SOURCE_RANK = {"manual": 0, "embedded": 1, "online": 2, "folder": 3, "keyword": 4}
SOURCE_LABEL = {
    "manual": "set by you",
    "embedded": "from the file's own subjects",
    "online": "from online lookup",
    "folder": "from folder name",
    "keyword": "from a keyword in the title",
}

# Category -> keywords (English and Portuguese). Order matters little: the most
# specific (deepest) category wins when several rules match the same text.
DEFAULT_RULES: dict[str, list[str]] = {
    "Literature": ["literature", "literatura", "novels", "romances", "literary"],
    "Literature/Fiction": ["fiction", "ficcao", "novel", "romance", "contos", "short stories", "stories"],
    "Literature/Classics": ["classics", "classicos", "classic literature"],
    "Literature/Poetry": ["poetry", "poesia", "poems", "poemas", "poeta"],
    "Literature/Drama": ["drama", "theatre", "theater", "teatro", "plays"],
    "Literature/Science Fiction": ["science fiction", "sci fi", "scifi", "ficcao cientifica", "sf"],
    "Literature/Fantasy": ["fantasy", "fantasia", "epic fantasy"],
    "Literature/Mystery & Thriller": ["mystery", "thriller", "crime fiction", "policial", "suspense", "detective"],
    "Literature/Horror": ["horror", "terror"],
    "Comics & Graphic Novels": ["comics", "graphic novel", "graphic novels", "manga", "banda desenhada", "bd"],
    "Children & Young Adult": ["juvenile fiction", "juvenile", "children", "infantil", "young adult", "juvenil"],
    "Biography & Memoir": ["biography", "biografia", "autobiography", "autobiografia", "memoir", "memorias"],
    "History": ["history", "historia", "historical"],
    "Philosophy": ["philosophy", "filosofia"],
    "Religion & Spirituality": ["religion", "religiao", "spirituality", "espiritualidade", "bible", "biblia", "theology", "teologia"],
    "Psychology": ["psychology", "psicologia"],
    "Self-Help": ["self help", "self-help", "autoajuda", "auto ajuda", "personal growth", "desenvolvimento pessoal", "productivity", "produtividade"],
    "Business & Economics": ["business", "economics", "economia", "gestao", "management", "marketing", "finance", "financas", "investing", "investimento", "entrepreneurship", "empreendedorismo", "leadership", "lideranca"],
    "Politics & Society": ["politics", "politica", "political science", "sociology", "sociologia", "social science"],
    "Science": ["science", "ciencia", "ciencias"],
    "Science/Mathematics": ["mathematics", "matematica", "algebra", "calculus", "calculo", "statistics", "estatistica", "probability", "geometry"],
    "Science/Physics": ["physics", "fisica", "quantum", "astrophysics"],
    "Science/Biology": ["biology", "biologia", "genetics", "evolution", "ecology"],
    "Science/Chemistry": ["chemistry", "quimica"],
    "Science/Astronomy": ["astronomy", "astronomia", "cosmology", "astrophotography"],
    "Health & Fitness": ["health", "saude", "fitness", "nutrition", "nutricao", "medicine", "medicina", "diet", "dieta", "exercise"],
    "Cooking": ["cooking", "culinaria", "cookbook", "receitas", "recipes", "cozinha", "baking"],
    "Travel": ["travel", "viagem", "viagens", "guidebook", "guia de viagem"],
    "Art & Design": ["fine arts", "art history", "arte", "design", "drawing", "desenho", "painting", "pintura", "architecture", "arquitetura", "graphic design"],
    "Photography": ["photography", "fotografia", "photoshop", "lightroom"],
    "Music": ["music", "musica", "musical"],
    "Music/Theory": ["music theory", "teoria musical", "harmony", "harmonia", "solfejo", "composition"],
    "Music/Instruments": ["guitar", "guitarra", "piano", "bass guitar", "baixo", "drums", "bateria", "violin", "violino", "ukulele", "saxophone", "instrument"],
    "Music/Scores": ["sheet music", "scores", "partituras", "partitura", "songbook", "tablature", "tabs"],
    "Languages": ["language learning", "linguas", "grammar", "gramatica", "dictionary", "dicionario", "vocabulary", "english language", "learn english", "ingles"],
    "Education": ["education", "educacao", "teaching", "ensino", "study guides"],
    "Reference": ["reference", "referencia", "encyclopedia", "enciclopedia", "handbook"],
    "Computing": ["computers", "computer", "computacao", "informatica", "computing", "information technology"],
    "Computing/Networking": ["networking", "redes", "network", "tcp ip", "cisco", "ccna"],
    "Computing/Operating Systems": ["operating systems", "linux", "unix", "windows server", "macos", "bash", "shell scripting", "powershell"],
    "Computing/Security": ["security", "seguranca", "cybersecurity", "hacking", "penetration testing", "cryptography", "criptografia", "malware"],
    "Development": ["programming", "programacao", "software development", "software engineering", "engenharia de software", "coding", "developer", "algorithms", "algoritmos", "data structures"],
    "Development/Java": ["java", "jvm", "spring boot", "spring framework", "hibernate", "jakarta ee", "java ee", "kotlin", "maven", "gradle"],
    "Development/Python": ["python", "django", "flask", "pandas", "numpy"],
    "Development/JavaScript": ["javascript", "typescript", "node js", "nodejs", "react", "angular", "vue js", "jquery"],
    "Development/Web": ["web development", "html", "css", "php", "wordpress", "web design", "rest api"],
    "Development/.NET": ["dotnet", "csharp", "asp net", "visual basic", "f sharp"],
    "Development/C & C++": ["c programming", "cpp", "c language", "programming in c"],
    "Development/Other Languages": ["golang", "rust", "ruby", "rails", "scala", "haskell", "perl", "swift", "objective c", "lisp", "clojure", "elixir", "erlang", "lua", "dart"],
    "Development/Mobile": ["android", "ios development", "mobile development", "flutter", "react native", "swiftui"],
    "Development/Databases": ["database", "databases", "sql", "mysql", "postgresql", "oracle database", "mongodb", "nosql", "bases de dados", "redis"],
    "Development/DevOps & Cloud": ["devops", "docker", "kubernetes", "cloud computing", "aws", "azure", "google cloud", "terraform", "ansible", "ci cd", "microservices"],
    "Development/Data Science & AI": ["machine learning", "deep learning", "artificial intelligence", "inteligencia artificial", "data science", "neural networks", "tensorflow", "pytorch", "llm", "nlp", "big data", "data analysis"],
    "Development/Architecture & Practices": ["software architecture", "design patterns", "clean code", "refactoring", "agile", "scrum", "test driven", "tdd", "domain driven", "ddd", "uml", "object oriented"],
    "Development/Games": ["game development", "game programming", "unity 3d", "unity game", "unreal engine", "godot"],
}

# Folder names that say nothing about the content.
GENERIC_FOLDERS = {
    "books", "book", "ebooks", "ebook", "livros", "livro", "library", "biblioteca", "downloads",
    "download", "documents", "documentos", "desktop", "users", "home", "new", "old", "org",
    "misc", "outros", "other", "others", "temp", "tmp", "kindle", "calibre", "pdf", "pdfs",
    "epub", "epubs", "mobi", "azw3", "unsorted", "inbox", "to read", "por ler", "volumes", "media",
}


def norm_text(text: str | None) -> str:
    """Normalise text for keyword matching; padded with spaces for whole-word search."""
    if not text:
        return " "
    t = strip_accents(text).lower()
    t = t.replace("c++", " cpp ").replace("c#", " csharp ").replace("f#", " f sharp ")
    t = t.replace(".net", " dotnet ").replace("node.js", " nodejs ").replace("vue.js", " vue js ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return f" {' '.join(t.split())} "


@dataclass
class Rule:
    keyword: str  # already normalised, without padding
    category: str
    priority: int = 0

    @property
    def depth(self) -> int:
        return self.category.count("/")


@dataclass
class Suggestion:
    category: str
    source: str
    detail: str


def seed_defaults(conn: sqlite3.Connection) -> None:
    cats: set[str] = set()
    for cat in DEFAULT_RULES:
        parts = cat.split("/")
        cats.update("/".join(parts[: i + 1]) for i in range(len(parts)))
    conn.executemany("INSERT OR IGNORE INTO categories (path) VALUES (?)", [(c,) for c in sorted(cats)])
    conn.executemany(
        "INSERT OR IGNORE INTO category_rules (keyword, category, priority) VALUES (?, ?, 0)",
        [(norm_text(k).strip(), cat) for cat, kws in DEFAULT_RULES.items() for k in kws],
    )
    conn.commit()


def reset_rules(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM category_rules")
    seed_defaults(conn)


# ------------------------------------------------------------------ category list


def list_categories(conn: sqlite3.Connection) -> list[dict]:
    counts = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT bc.category, COUNT(DISTINCT f.sha256) FROM book_categories bc "
            "JOIN files f ON f.sha256 = bc.sha256 AND f.missing = 0 GROUP BY bc.category"
        )
    }
    out = []
    for (path,) in conn.execute("SELECT path FROM categories ORDER BY path COLLATE NOCASE"):
        out.append({"path": path, "books": counts.pop(path, 0)})
    # categories in use that are not in the list (e.g. typed by hand)
    for path, n in sorted(counts.items()):
        out.append({"path": path, "books": n, "unlisted": True})
    out.sort(key=lambda c: c["path"].lower())
    return out


def clean_category(path: str) -> str:
    parts = [" ".join(p.split()) for p in re.split(r"[/\\]", path or "")]
    path = "/".join(p for p in parts if p)
    if not path:
        raise ValueError("category name is empty")
    return path


def add_category(conn: sqlite3.Connection, path: str) -> str:
    path = clean_category(path)
    parts = path.split("/")
    conn.executemany(
        "INSERT OR IGNORE INTO categories (path) VALUES (?)",
        [("/".join(parts[: i + 1]),) for i in range(len(parts))],
    )
    conn.commit()
    return path


def rename_category(conn: sqlite3.Connection, old: str, new: str) -> int:
    """Rename a category and its sub-categories everywhere. Returns books moved."""
    new = clean_category(new)
    moved = 0
    rows = conn.execute(
        "SELECT path FROM categories WHERE path = ? OR path LIKE ? ESCAPE '\\'",
        (old, _like_prefix(old)),
    ).fetchall()
    for (path,) in rows:
        target = new + path[len(old):]
        conn.execute("DELETE FROM categories WHERE path = ?", (path,))
        add_category(conn, target)
    for table, col in (("book_categories", "category"), ("category_rules", "category")):
        for (path,) in conn.execute(
            f"SELECT DISTINCT {col} FROM {table} WHERE {col} = ? OR {col} LIKE ? ESCAPE '\\'",
            (old, _like_prefix(old)),
        ).fetchall():
            target = new + path[len(old):]
            if table == "category_rules":
                conn.execute(
                    "UPDATE OR IGNORE category_rules SET category = ? WHERE category = ?", (target, path)
                )
            else:
                moved += conn.execute(
                    "UPDATE book_categories SET category = ? WHERE category = ?", (target, path)
                ).rowcount
    conn.commit()
    return moved


def remove_category(conn: sqlite3.Connection, path: str) -> int:
    """Remove a category, its sub-categories and their rules; their books become uncategorised."""
    like = _like_prefix(path)
    conn.execute("DELETE FROM categories WHERE path = ? OR path LIKE ? ESCAPE '\\'", (path, like))
    conn.execute("DELETE FROM category_rules WHERE category = ? OR category LIKE ? ESCAPE '\\'", (path, like))
    n = conn.execute(
        "DELETE FROM book_categories WHERE category = ? OR category LIKE ? ESCAPE '\\'", (path, like)
    ).rowcount
    conn.commit()
    return n


def _like_prefix(path: str) -> str:
    return path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


# ------------------------------------------------------------------ rules


def load_rules(conn: sqlite3.Connection) -> list[Rule]:
    return [
        Rule(r["keyword"], r["category"], r["priority"])
        for r in conn.execute("SELECT keyword, category, priority FROM category_rules")
    ]


def list_rules(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, keyword, category, priority FROM category_rules ORDER BY category COLLATE NOCASE, keyword"
        )
    ]


def add_rule(conn: sqlite3.Connection, keyword: str, category: str, priority: int = 0) -> None:
    kw = norm_text(keyword).strip()
    if not kw:
        raise ValueError("keyword is empty")
    category = add_category(conn, category)
    conn.execute(
        "INSERT INTO category_rules (keyword, category, priority) VALUES (?, ?, ?) "
        "ON CONFLICT(keyword, category) DO UPDATE SET priority = excluded.priority",
        (kw, category, priority),
    )
    conn.commit()


def remove_rule(conn: sqlite3.Connection, rule_id: int) -> int:
    n = conn.execute("DELETE FROM category_rules WHERE id = ?", (rule_id,)).rowcount
    conn.commit()
    return n


def _rule_key(rule: Rule) -> tuple:
    # Most specific wins: explicit priority, deeper category, longer keyword
    # ("science fiction" beats "fiction"); within one text, the later match
    # (subjects read "FICTION / Fantasy / Epic").
    return (rule.priority, rule.depth, len(rule.keyword))


def best_match(texts: Iterable[str], rules: list[Rule]) -> tuple[Rule, str] | None:
    """Best rule over several texts (e.g. all subjects of a book) and the text it matched."""
    best = None
    for text in texts:
        rule = match_rules(text, rules)
        if rule and (best is None or _rule_key(rule) > _rule_key(best[0])):
            best = (rule, text)
    return best


def match_rules(text: str | None, rules: list[Rule]) -> Rule | None:
    """Best rule whose keyword appears as whole words in the text."""
    padded = norm_text(text)
    if padded == " ":
        return None
    best = None
    for rule in rules:
        pos = padded.rfind(f" {rule.keyword} ")
        if pos >= 0:
            key = _rule_key(rule) + (pos,)
            if best is None or key > best[0]:
                best = (key, rule)
    return best[1] if best else None


# ------------------------------------------------------------------ suggestions


def suggest(row: dict, rules: list[Rule], categories: dict[str, str], online_subjects: list[str] | None = None) -> Suggestion | None:
    """Suggest a category for one content from its metadata, path and online subjects.

    `categories` maps a normalised leaf/full name to the category path, so a
    folder called "Java" or "Development/Java" maps straight to that category.
    """
    # 1. subjects inside the file, 2. online subjects: compare all of them together
    for source, subjects in (("embedded", _split(row.get("subjects"))), ("online", online_subjects or [])):
        hit = best_match(subjects, rules)
        if hit:
            return Suggestion(hit[0].category, source, f'subject "{hit[1]}"')
    # 3. folders, nearest first
    folders = [p for p in (row.get("rel_path") or "").split("/")[:-1] if p]
    for folder in reversed(folders):
        key = norm_text(folder).strip()
        if not key or key in GENERIC_FOLDERS:
            continue
        if key in categories:
            return Suggestion(categories[key], "folder", f'folder "{folder}"')
        rule = match_rules(folder, rules)
        if rule:
            return Suggestion(rule.category, "folder", f'folder "{folder}"')
    # 4. title, then publisher
    for field in ("title", "publisher"):
        rule = match_rules(row.get(field), rules)
        if rule:
            return Suggestion(rule.category, "keyword", f'"{rule.keyword}" in {field}')
    return None


def _split(value: str | None) -> list[str]:
    return [s.strip() for s in (value or "").split(";") if s.strip()]


def category_index(conn: sqlite3.Connection) -> dict[str, str]:
    index: dict[str, str] = {}
    for (path,) in conn.execute("SELECT path FROM categories ORDER BY length(path) DESC"):
        index[norm_text(path).strip()] = path
        leaf = norm_text(path.rsplit("/", 1)[-1]).strip()
        index.setdefault(leaf, path)  # deeper paths come first, so leaves keep the specific one
    return index


def categorize(conn: sqlite3.Connection, shas: Iterable[str] | None = None, recompute: bool = False) -> dict:
    """Store suggestions for contents without a manual category.

    Only contents given in `shas` are looked at (all when None). Existing
    automatic categories are replaced only when `recompute` or when shas are given.
    Returns counts per source plus "uncategorized".
    """
    import json

    rules = load_rules(conn)
    index = category_index(conn)
    current = {r[0]: r[1] for r in conn.execute("SELECT sha256, source FROM book_categories")}
    online = {
        r[0]: json.loads(r[1] or "{}").get("subjects", [])
        for r in conn.execute("SELECT sha256, data FROM online_lookups WHERE status = 'found'")
    }
    sql = (
        "SELECT sha256, rel_path, title, publisher, subjects, meta_source FROM files "
        "WHERE missing = 0 ORDER BY meta_source = 'embedded' DESC, id"
    )
    wanted = set(shas) if shas is not None else None
    by_sha: dict[str, list[dict]] = {}
    for r in conn.execute(sql):
        if wanted is not None and r["sha256"] not in wanted:
            continue
        by_sha.setdefault(r["sha256"], []).append(dict(r))

    counts = {s: 0 for s in SOURCES if s != "manual"}
    counts.update(uncategorized=0, manual=0, kept=0)
    now = now_iso()
    for sha, rows in by_sha.items():
        src = current.get(sha)
        if src == "manual":
            counts["manual"] += 1
            continue
        if src and not recompute and wanted is None:
            counts["kept"] += 1
            continue
        # identical copies may sit in different folders: take the best suggestion
        best: Suggestion | None = None
        for row in rows:
            s = suggest(row, rules, index, online.get(sha))
            if s and (best is None or SOURCE_RANK[s.source] < SOURCE_RANK[best.source]):
                best = s
        if best:
            conn.execute(
                "INSERT INTO book_categories (sha256, category, source, detail, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(sha256) DO UPDATE SET category = excluded.category, source = excluded.source, "
                "detail = excluded.detail, updated_at = excluded.updated_at",
                (sha, best.category, best.source, best.detail, now),
            )
            counts[best.source] += 1
        else:
            if src:
                conn.execute("DELETE FROM book_categories WHERE sha256 = ?", (sha,))
            counts["uncategorized"] += 1
    conn.commit()
    return counts


def set_manual(conn: sqlite3.Connection, shas: Iterable[str], category: str) -> int:
    category = add_category(conn, category)
    now = now_iso()
    n = 0
    for sha in set(shas):
        conn.execute(
            "INSERT INTO book_categories (sha256, category, source, detail, updated_at) VALUES (?, ?, 'manual', NULL, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET category = excluded.category, source = 'manual', "
            "detail = NULL, updated_at = excluded.updated_at",
            (sha, category, now),
        )
        n += 1
    conn.commit()
    return n


def clear_manual(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """Forget manual choices; the automatic suggestion is computed again."""
    shas = list(set(shas))
    n = 0
    for sha in shas:
        n += conn.execute("DELETE FROM book_categories WHERE sha256 = ? AND source = 'manual'", (sha,)).rowcount
    conn.commit()
    categorize(conn, shas=shas)
    return n
