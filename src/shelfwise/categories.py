"""Categories: a hierarchical list (e.g. "Development/Java") and automatic suggestions.

Each content (SHA-256, so identical copies share it) gets at most one category.
Suggestions come from, in order of trust:

  embedded  subjects/genres/keywords stored inside the file
  online    subjects returned by an online lookup (only when the user runs it)
  folder    names of the folders the file is in
  keyword   keywords in the title or publisher

Keyword rules map a word or phrase (English or Portuguese) to a category and
are matched against each of those texts. Rules have a weight (generic, normal,
specific) and may list words that cancel them. Guesses that are not reliable
are stored for review instead of being applied silently. A category set or
accepted by the user ("manual") is never changed automatically.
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
    "Development/Data Science & AI": ["claude", "chatgpt", "openai", "anthropic", "gpt", "llms", "large language models", "prompt engineering", "generative ai", "langchain", "machine learning", "deep learning", "artificial intelligence", "inteligencia artificial", "data science", "neural networks", "tensorflow", "pytorch", "llm", "nlp", "big data", "data analysis"],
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


# Rule weights. A specific term beats a generic one wherever it appears, so
# "The Claude Bible" is about AI, not religion. Everything else is normal (0).
WEIGHT_LABELS = {-1: "generic", 0: "normal", 1: "specific"}
GENERIC_KEYWORDS = {
    "bible", "biblia", "handbook", "reference", "referencia", "encyclopedia", "enciclopedia",
    "dictionary", "dicionario", "history", "historia", "historical", "science", "ciencia", "ciencias",
    "computer", "computers", "computing", "security", "seguranca", "design", "network", "redes",
    "drama", "romance", "romances", "terror", "stories", "novel", "novels", "classics", "arte",
    "musical", "instrument", "composition", "scores", "tabs", "harmony", "plays", "children",
    "education", "teaching", "health", "exercise", "evolution", "bd", "sf", "swift", "rust",
    "ruby", "dart", "react", "angular", "pandas", "flask", "baixo", "bateria",
}
SPECIFIC_KEYWORDS = {
    "claude", "chatgpt", "openai", "anthropic", "gpt", "llm", "llms", "large language models",
    "prompt engineering", "generative ai", "langchain", "machine learning", "deep learning",
    "artificial intelligence", "inteligencia artificial", "neural networks", "tensorflow", "pytorch",
    "data science", "java", "jvm", "spring boot", "spring framework", "kotlin", "hibernate", "python",
    "django", "javascript", "typescript", "nodejs", "node js", "golang", "csharp", "dotnet", "asp net",
    "cpp", "kubernetes", "docker", "terraform", "ansible", "devops", "sql", "postgresql", "mysql",
    "mongodb", "nosql", "html", "css", "php", "android", "flutter", "linux", "powershell", "cybersecurity",
    "penetration testing", "cisco", "ccna", "photoshop", "lightroom", "sheet music", "music theory",
    "guitar", "piano", "cookbook",
}
# Words that cancel a rule when they appear in the same text.
DEFAULT_UNLESS = {
    "claude": ["monet", "debussy", "levi strauss", "van damme"],
    "java": ["coffee", "indonesia", "island"],
    "python": ["monty", "snake", "snakes"],
    "swift": ["taylor"],
}
# New default keywords are added to existing catalogs once per version.
DEFAULT_RULES_VERSION = "2"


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
    unless: tuple[str, ...] = ()

    @property
    def depth(self) -> int:
        return self.category.count("/")


@dataclass
class Suggestion:
    category: str
    source: str
    detail: str
    confident: bool = True  # False: shown as a suggestion to review, not applied silently


def default_weight(keyword: str) -> int:
    if keyword in SPECIFIC_KEYWORDS:
        return 1
    if keyword in GENERIC_KEYWORDS:
        return -1
    return 0


def _default_rule_rows() -> list[tuple[str, str, int, str | None]]:
    rows = []
    for cat, kws in DEFAULT_RULES.items():
        for k in kws:
            kw = norm_text(k).strip()
            unless = DEFAULT_UNLESS.get(kw)
            rows.append((kw, cat, default_weight(kw), "; ".join(unless) if unless else None))
    return rows


def seed_defaults(conn: sqlite3.Connection) -> None:
    from .db import set_setting

    cats: set[str] = set()
    for cat in DEFAULT_RULES:
        parts = cat.split("/")
        cats.update("/".join(parts[: i + 1]) for i in range(len(parts)))
    conn.executemany("INSERT OR IGNORE INTO categories (path) VALUES (?)", [(c,) for c in sorted(cats)])
    conn.executemany(
        "INSERT OR IGNORE INTO category_rules (keyword, category, priority, unless) VALUES (?, ?, ?, ?)",
        _default_rule_rows(),
    )
    conn.commit()
    set_setting(conn, "default_rules_version", DEFAULT_RULES_VERSION)


def upgrade_defaults(conn: sqlite3.Connection) -> None:
    """Bring a catalog seeded by an older version up to date, once.

    New default keywords are added, default keywords the user never edited get
    their weight and exceptions, and automatic categories are worked out again
    (manual ones are never touched).
    """
    from .db import get_setting

    if get_setting(conn, "default_rules_version") == DEFAULT_RULES_VERSION:
        return
    conn.executemany(
        "UPDATE category_rules SET priority = ?, unless = ? "
        "WHERE keyword = ? AND category = ? AND priority = 0 AND unless IS NULL",
        [(w, u, kw, cat) for kw, cat, w, u in _default_rule_rows()],
    )
    seed_defaults(conn)  # adds what is missing, sets the version
    categorize(conn, recompute=True)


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


def books_in(conn: sqlite3.Connection, path: str) -> list[str]:
    """The contents in a category or one of its sub-categories."""
    return [r[0] for r in conn.execute(
        "SELECT sha256 FROM book_categories WHERE category = ? OR category LIKE ? ESCAPE '\\'",
        (path, _like_prefix(path)))]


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


def _split_unless(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if not value:
        return ()
    parts = re.split(r"[;,]", value) if isinstance(value, str) else value
    out: list[str] = []
    for p in parts:
        w = norm_text(p).strip()
        if w and w not in out:
            out.append(w)
    return tuple(out)


def load_rules(conn: sqlite3.Connection) -> list[Rule]:
    return [
        Rule(r["keyword"], r["category"], r["priority"], _split_unless(r["unless"]))
        for r in conn.execute("SELECT keyword, category, priority, unless FROM category_rules")
    ]


def list_rules(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, keyword, category, priority, unless FROM category_rules "
            "ORDER BY category COLLATE NOCASE, keyword"
        )
    ]


def add_rule(
    conn: sqlite3.Connection, keyword: str, category: str, priority: int = 0, unless: str | Iterable[str] | None = None
) -> None:
    """Add a rule, or update the weight and exceptions of an existing one."""
    kw = norm_text(keyword).strip()
    if not kw:
        raise ValueError("keyword is empty")
    if priority not in WEIGHT_LABELS:
        raise ValueError("weight must be -1 (generic), 0 (normal) or 1 (specific)")
    category = add_category(conn, category)
    words = _split_unless(unless)
    conn.execute(
        "INSERT INTO category_rules (keyword, category, priority, unless) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(keyword, category) DO UPDATE SET priority = excluded.priority, unless = excluded.unless",
        (kw, category, priority, "; ".join(words) or None),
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
        if pos >= 0 and not any(f" {w} " in padded for w in rule.unless):
            key = _rule_key(rule) + (pos,)
            if best is None or key > best[0]:
                best = (key, rule)
    return best[1] if best else None


# ------------------------------------------------------------------ suggestions


def suggest(
    row: dict,
    rules: list[Rule],
    categories: dict[str, str],
    online_subjects: list[str] | None = None,
    online_quality: str | None = "isbn",
) -> Suggestion | None:
    """Suggest a category for one content from its metadata, path and online subjects.

    `categories` maps a normalised leaf/full name to the category path, so a
    folder called "Java" or "Development/Java" maps straight to that category.
    `online_quality` says how sure we are that the online answer is this book
    (see online.match_quality); None means it is another book and is ignored.

    A suggestion is confident when it comes from a reliable source and a rule
    that is not generic; otherwise it waits for the user to review it. The first
    confident suggestion wins, else the first one found.
    """
    found: list[Suggestion] = []
    title = row.get("title")

    def strong_title_rule() -> Rule | None:
        rule = match_rules(title, rules)
        return rule if rule and rule.priority >= 1 else None

    # 1. subjects inside the file, 2. online subjects: compare all of them together
    sources = [("embedded", _split(row.get("subjects")), True)]
    if online_subjects and online_quality:
        sources.append(("online", online_subjects, online_quality in ("isbn", "title_author")))
    for source, subjects, reliable in sources:
        hit = best_match(subjects, rules)
        if not hit:
            continue
        rule, text = hit
        strong = strong_title_rule()
        if strong and strong.category != rule.category and _rule_key(strong) > _rule_key(rule):
            # e.g. subject "Bible" vs "Claude" in the title: the specific term wins
            found.append(Suggestion(strong.category, "keyword", f'"{strong.keyword}" in title (over subject "{text}")',
                                    confident=reliable))
        detail = f'subject "{text}"'
        found.append(Suggestion(rule.category, source, detail, confident=reliable and rule.priority >= 0))
    # 3. folders, nearest first
    folders = [p for p in (row.get("rel_path") or "").split("/")[:-1] if p]
    for folder in reversed(folders):
        key = norm_text(folder).strip()
        if not key or key in GENERIC_FOLDERS:
            continue
        if key in categories:
            found.append(Suggestion(categories[key], "folder", f'folder "{folder}"'))
            break
        rule = match_rules(folder, rules)
        if rule:
            found.append(Suggestion(rule.category, "folder", f'folder "{folder}"', confident=rule.priority >= 0))
            break
    # 4. title, then publisher: a guess unless the term is specific
    for field in ("title", "publisher"):
        rule = match_rules(row.get(field), rules)
        if rule:
            found.append(Suggestion(rule.category, "keyword", f'"{rule.keyword}" in {field}',
                                    confident=field == "title" and rule.priority >= 1))
            break
    for s in found:
        if s.confident:
            return s
    return found[0] if found else None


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
    Suggestions that are not confident are stored with review = 1.
    Returns counts per source plus "uncategorized" and "review".
    """
    import json

    from .online import match_quality

    rules = load_rules(conn)
    index = category_index(conn)
    current = {r[0]: r[1] for r in conn.execute("SELECT sha256, source FROM book_categories")}
    online = {
        r[0]: (r[1], json.loads(r[2] or "{}"))
        for r in conn.execute("SELECT sha256, query, data FROM online_lookups WHERE status = 'found'")
    }
    rejected: dict[str, set[str]] = {}
    for sha, cat in conn.execute("SELECT sha256, category FROM category_rejections"):
        rejected.setdefault(sha, set()).add(cat)
    sql = (
        "SELECT sha256, rel_path, title, authors, publisher, subjects, meta_source FROM files "
        "WHERE missing = 0 ORDER BY meta_source = 'embedded' DESC, id"
    )
    wanted = set(shas) if shas is not None else None
    by_sha: dict[str, list[dict]] = {}
    for r in conn.execute(sql):
        if wanted is not None and r["sha256"] not in wanted:
            continue
        by_sha.setdefault(r["sha256"], []).append(dict(r))

    counts = {s: 0 for s in SOURCES if s != "manual"}
    counts.update(uncategorized=0, manual=0, kept=0, review=0)
    now = now_iso()
    for sha, rows in by_sha.items():
        src = current.get(sha)
        if src == "manual":
            counts["manual"] += 1
            continue
        if src and not recompute and wanted is None:
            counts["kept"] += 1
            continue
        no = rejected.get(sha)
        book_rules = [r for r in rules if r.category not in no] if no else rules
        book_index = {k: v for k, v in index.items() if v not in no} if no else index
        query, data = online.get(sha, (None, None))
        # identical copies may sit in different folders: take the best suggestion
        best: Suggestion | None = None
        for row in rows:
            quality = match_quality(row["title"], row["authors"], query, data) if data else None
            s = suggest(row, book_rules, book_index, (data or {}).get("subjects"), quality)
            if s and (best is None or (not s.confident, SOURCE_RANK[s.source]) < (not best.confident, SOURCE_RANK[best.source])):
                best = s
        if best:
            conn.execute(
                "INSERT INTO book_categories (sha256, category, source, detail, review, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(sha256) DO UPDATE SET category = excluded.category, source = excluded.source, "
                "detail = excluded.detail, review = excluded.review, updated_at = excluded.updated_at",
                (sha, best.category, best.source, best.detail, 0 if best.confident else 1, now),
            )
            counts[best.source] += 1
            counts["review"] += not best.confident
        else:
            if src:
                conn.execute("DELETE FROM book_categories WHERE sha256 = ?", (sha,))
            counts["uncategorized"] += 1
    conn.commit()
    return counts


# ------------------------------------------------------------------ review


def accept_suggestions(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """Confirm automatic categories: they become the user's own (never changed again)."""
    n = 0
    now = now_iso()
    for sha in set(shas):
        n += conn.execute(
            "UPDATE book_categories SET source = 'manual', review = 0, "
            "detail = 'accepted: ' || COALESCE(detail, source), updated_at = ? "
            "WHERE sha256 = ? AND source != 'manual'",
            (now, sha),
        ).rowcount
    conn.commit()
    return n


def reject_suggestions(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """Reject the automatic category; the next best suggestion (if any) is offered."""
    shas = list(set(shas))
    now = now_iso()
    n = 0
    for sha in shas:
        row = conn.execute(
            "SELECT category FROM book_categories WHERE sha256 = ? AND source != 'manual'", (sha,)
        ).fetchone()
        if row:
            conn.execute(
                "INSERT OR IGNORE INTO category_rejections (sha256, category, created_at) VALUES (?, ?, ?)",
                (sha, row[0], now),
            )
            n += 1
    conn.commit()
    categorize(conn, shas=shas)
    return n


def allow_rejected(conn: sqlite3.Connection, shas: Iterable[str]) -> int:
    """Forget the rejected categories of these contents: they can be suggested again."""
    shas = list(set(shas))
    n = 0
    for sha in shas:
        n += conn.execute("DELETE FROM category_rejections WHERE sha256 = ?", (sha,)).rowcount
    conn.commit()
    categorize(conn, shas=shas)
    return n


def review_queue(conn: sqlite3.Connection, limit: int = 500) -> dict:
    """Books whose automatic category waits for confirmation, one row per content."""
    import json

    from .online import match_quality

    total = conn.execute(
        "SELECT COUNT(DISTINCT bc.sha256) FROM book_categories bc "
        "JOIN files f ON f.sha256 = bc.sha256 AND f.missing = 0 WHERE bc.review = 1"
    ).fetchone()[0]
    items = []
    for r in conn.execute(
        "SELECT f.id, f.sha256, f.title, f.authors, f.filename, f.rel_path, bc.category, bc.source, bc.detail, "
        "ol.query AS ol_query, ol.data AS ol_data, ol.provider AS ol_provider "
        "FROM book_categories bc JOIN files f ON f.id = ("
        "  SELECT id FROM files WHERE sha256 = bc.sha256 AND missing = 0 ORDER BY meta_source = 'embedded' DESC, id LIMIT 1) "
        "LEFT JOIN online_lookups ol ON ol.sha256 = bc.sha256 AND ol.status = 'found' "
        "WHERE bc.review = 1 ORDER BY bc.category COLLATE NOCASE, f.title COLLATE NOCASE LIMIT ?",
        (limit,),
    ):
        item = {k: r[k] for k in ("id", "sha256", "title", "authors", "filename", "rel_path", "category", "source", "detail")}
        if r["ol_data"]:
            data = json.loads(r["ol_data"])
            item["online"] = {
                "title": data.get("title"),
                "authors": data.get("authors") or [],
                "provider": r["ol_provider"],
                "match": match_quality(r["title"], r["authors"], r["ol_query"], data),
            }
        items.append(item)
    return {"total": total, "items": items}


def set_manual(conn: sqlite3.Connection, shas: Iterable[str], category: str) -> int:
    category = add_category(conn, category)
    now = now_iso()
    n = 0
    for sha in set(shas):
        conn.execute(
            "INSERT INTO book_categories (sha256, category, source, detail, updated_at) VALUES (?, ?, 'manual', NULL, ?) "
            "ON CONFLICT(sha256) DO UPDATE SET category = excluded.category, source = 'manual', "
            "detail = NULL, review = 0, updated_at = excluded.updated_at",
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
