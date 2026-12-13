# Ebook Manager

A **local-only** tool to catalog ebooks (PDF, EPUB, MOBI, AZW3, FB2, DJVU, ...)
spread across many disks and devices, find duplicates, and eventually keep a
single chosen copy of each book on one external disk.

Nothing leaves your machine: the catalog is a single SQLite file and no
online service is used.

## How it works

1. **Scan** a folder or a whole disk and give that disk a name. Each scan
   *adds to* the same catalog, so you can scan your laptop today, an external
   disk tomorrow and a USB stick next week, then compare everything together.
2. For every ebook the catalog stores: disk name (plus the volume id when the
   OS exposes one, so the disk is recognised even under another drive letter),
   path, size, dates, SHA-256 hash, format and the metadata found inside the
   file (title, authors, ISBN, publisher, year, language, pages).
3. **Find duplicates** in tiers, from certain to likely. You always decide:
   two files about the same book may be different editions, translations,
   scans or formats.

Rescans are incremental: unchanged files are skipped, changed files are
re-read, moved/renamed files are recognised by their hash, and files that
disappeared are flagged as *missing* (never silently deleted from the catalog).
Scanning a sub-folder only reconciles that sub-folder.

## Install

Requires Python 3.10+.

```bash
git clone https://github.com/hugfil/my-ebook-manager.git
cd my-ebook-manager
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e .
```

## Graphical interface

```bash
ebookmgr ui
```

This starts a small server **on this computer only** (`127.0.0.1`) and opens
the interface in your browser. Nothing is reachable from the network and no
internet connection is needed. Stop it with `Ctrl+C`.

- **Library**: search by title, author, file name, publisher or ISBN; filter by
  drive and format; sort any column; click a book for every detail, its
  identical copies, and buttons to open the file or show it in its folder.
- **Duplicates**: each group shows its versions side by side, with the fields
  that differ highlighted. Tick the version(s) to keep and press
  **Save choice**; the others are marked *discard*. **Not duplicates** separates
  books that only look alike. Decisions are stored in the catalog and can be
  reviewed or reset under *Decided*. Nothing is moved or deleted.
- **Categories**: see how many books are categorized, suggest categories,
  look books up online (optional), and edit the category list and the keyword
  rules. In the Library, filter by category, tick books and set a category for
  all of them at once, or change one book's category in its details panel.
- **Drives & scan**: scan a folder (with a folder picker), watch progress, and
  rescan folders of drives that are connected.

![Library](docs/screenshots/library.png)
![Duplicates](docs/screenshots/dupes.png)
![Drives & scan](docs/screenshots/drives.png)

Options: `--port 8765` (default; the next free port is used if busy) and
`--no-browser`.

## Command line

```bash
# First scan of each disk needs a name
ebookmgr scan "D:\Books" --name "WD Passport 2TB"
ebookmgr scan ~/Documents/ebooks --name "MacBook"
ebookmgr scan /Volumes/KINDLE --name "Kindle"

# Rescan later (the name can be omitted when the disk can be identified)
ebookmgr scan "E:\Books"

ebookmgr volumes                 # scanned disks, file counts, last scan
ebookmgr stats                   # totals per format, metadata coverage, duplicates
ebookmgr list saramago           # search title / author / filename / ISBN
ebookmgr list --volume "Kindle" --format pdf
ebookmgr list --missing          # files that were not found on the last scan
ebookmgr show 42                 # every detail of file #42 and its identical copies

ebookmgr dupes                   # all possible duplicate groups
ebookmgr dupes --kind exact      # only byte-identical copies
ebookmgr dupes --kind isbn --kind title
ebookmgr dupes --threshold 92    # stricter fuzzy title matching
ebookmgr dupes --json > dupes.json

ebookmgr not-dupes 12 57         # files 12 and 57 are different books: never group them
ebookmgr keep 12                 # keep file 12's version; other versions in its group -> discard
ebookmgr dupes --pending         # groups still to decide (or --decided)
ebookmgr undecide 12             # clear the decision for file 12's group

ebookmgr export catalog.csv      # or catalog.json (CSV opens in Excel)
```

### Categories

Every book gets at most one category from a hierarchical list
(`Literature/Science Fiction`, `Development/Java`, `Music/Scores`, ...), which
will be used to lay out the folders on the external disk. Identical copies
share their category. Suggestions come from, in this order:

1. **Subjects inside the file**: EPUB `dc:subject`, PDF keywords/subject,
   MOBI/AZW3 subject, FB2 genre.
2. **Online lookup** (optional, only when you run it): subjects from Open
   Library, and Google Books if you add an API key.
3. **Folder names**, e.g. `Programacao/Java` (generic names like `ebooks` or
   `Downloads` are ignored).
4. **Keywords in the title** or publisher.

Keyword rules (English and Portuguese) map words such as `spring boot`,
`poesia` or `machine learning` to a category. Each rule has a **weight**:
*specific* terms (`claude`, `python`, `kubernetes`...) beat *normal* ones, which
beat *generic* ones (`bible`, `handbook`, `history`...), so "The Claude Bible"
goes to AI, not Religion; then the deepest category and the longest keyword
win. A rule can also list words that **cancel** it (`claude` unless `monet`,
`python` unless `monty`). Both the category list and the rules can be edited.

**Review instead of silent guesses.** A suggestion is applied directly only
when it is reliable: a non-generic subject inside the file, a folder name, a
specific term in the title, or an online answer confirmed by ISBN or by title
*and* author. Anything weaker (a generic word, an ordinary title keyword, an
online match without an author to compare) is stored as a suggestion **to
review**: in the UI (Categories → To review, or the Library filter "To review")
you accept it, reject it (it is never suggested again for that book and the
next best guess takes its place) or set another category, one by one or for
many books at once. A category you set or accept is **never** changed
automatically.

```bash
ebookmgr categorize                    # suggest categories (also runs after every scan)
ebookmgr categorize --recompute        # recalculate automatic ones after changing rules
ebookmgr category list                 # tree with book counts
ebookmgr category set "Development/Java" 12 57   # by file id; stays as you set it
ebookmgr category clear 12             # back to the automatic suggestion
ebookmgr category add "Development/Rust"
ebookmgr category rename "Development" "Programming"
ebookmgr category remove "Comics & Graphic Novels"
ebookmgr rules list --category Development/Java
ebookmgr rules add "spring boot" "Development/Java"
ebookmgr rules add claude "Development/Data Science & AI" --weight specific --unless "monet, debussy"
ebookmgr review list                   # guesses waiting for confirmation
ebookmgr review accept 12 57           # by file id (--all for every one)
ebookmgr review reject 31
ebookmgr rules remove 42
ebookmgr list --category Literature    # includes sub-categories
ebookmgr list --uncategorized
```

![Review queue](docs/screenshots/review.png)

#### Online lookup (optional)

```bash
ebookmgr lookup                 # uncategorized or weakly categorized books
ebookmgr lookup --all           # every book not looked up yet
ebookmgr lookup --limit 50
ebookmgr lookup --all --retry-not-found   # also ask again for books not found last time
ebookmgr lookup --all --refresh           # ask again for every book
ebookmgr lookup --ids 12 57               # only these files (always asked again)
```

Only the **ISBN**, or the **title and first author** when there is no ISBN,
is sent to Open Library and, if you set up a key, Google Books. File names,
folders and files never leave your computer. Answers are cached in the catalog,
so by default each book is looked up once; books whose lookup
failed are tried again next time. To ask again (e.g. after adding a Google
key), choose "ask again for those not found" or "for all of them" in the UI,
or select books in the Library (or open one) and use *Look up online*. Besides subjects, the answer fills fields
that are empty locally (publisher, year, pages, language); data read from the
files is never overwritten. Results from a title search are only used when the
title really matches: every word of the title counts ("Claude Bible" is not
"The Bible") and, when both sides name authors, the author must match too. The
book that was found is shown next to the suggestion so you can check it.

If a service refuses requests (rate limit, quota or invalid key: HTTP 429,
403, 401) it is skipped for the rest of the run instead of counting as a
connection error; when no service is left the run stops and the remaining books
are kept for later.

**Google Books (optional).** Google gives requests without a key no quota, so
it is only asked when you provide your own free API key: in the
[Google Cloud console](https://console.cloud.google.com/) create a project,
enable the *Books API* and create an API key under *Credentials*. Then either
paste it in the UI (Categories → Look up online → Google Books), run
`ebookmgr google-key YOUR_KEY` (saved in the catalog file; `--clear` removes
it), or set the `EBOOKMGR_GOOGLE_API_KEY` environment variable.

### Where the catalog lives

By default `~/.ebook-manager/catalog.sqlite`. Use `--db PATH` or the
`EBOOKMGR_DB` environment variable to keep it elsewhere, for example on the
external disk that will hold the final collection:

```bash
ebookmgr --db "F:\catalog.sqlite" scan "C:\Users\me\Downloads" --name "Laptop"
```

The catalog contains your file names and paths, so it is ignored by git.

### Duplicate kinds

| Kind    | Meaning                                                       |
|---------|---------------------------------------------------------------|
| `exact` | Byte-identical files (same SHA-256), e.g. the same file on two disks |
| `isbn`  | Same ISBN (ISBN-10 and ISBN-13 are normalised)                |
| `title` | Same normalised title and same author surnames (accents, case, articles, subtitles and author order ignored) |
| `fuzzy` | Similar titles by the same first-author surname (rapidfuzz, default 88%) |

A group can show several *versions* (different contents); each version lists
the files that are identical copies of it.

### Metadata sources

| Format             | Source                                                        |
|--------------------|---------------------------------------------------------------|
| EPUB               | OPF package metadata (`dc:title`, `dc:creator`, `dc:identifier`, ...) |
| PDF                | Document info + XMP; ISBN searched in the text of the first pages (`--pdf-text-pages`, default 3) |
| MOBI / AZW / AZW3  | MOBI header and EXTH records (works on DRM files too)         |
| FB2                | `<title-info>` / `<publish-info>`                             |
| Others             | Filename only                                                  |

When a file has no embedded title/author, the filename is parsed
(`Author - Title (Year).ext`).

## Roadmap

- [x] **Phase 1: catalog.** Scanner, accumulating SQLite catalog, incremental
  rescans, metadata extraction, duplicate detection, search and export.
- [x] **Phase 2: decisions.** For each duplicate group choose the version(s) to
  keep, side by side, stored in the catalog and resumable (UI and CLI).
- [ ] **Phase 3: rename.** Rename files to a template such as
  `{author} - {title} ({year}).{ext}` with a preview, conflict handling,
  invalid-character cleanup and an undo log.
- [ ] **Phase 4: consolidate.** Build a plan that copies each chosen copy to
  the external disk (folder template, e.g. `{author}/{title}`), verifies the
  hash after copying and produces a report. Originals are never deleted
  automatically.
- [x] **Local UI.** Library, duplicates and scanning in the browser
  (`ebookmgr ui`), running only on this computer.
- [ ] Rename and consolidation previews in the UI.
- [x] **Categories** from file subjects, folders, keywords and optional online
  lookup, with manual and bulk editing.
- [ ] Later: cover thumbnails.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests build tiny synthetic EPUB, PDF, MOBI and FB2 files, so no real ebooks
are needed.
