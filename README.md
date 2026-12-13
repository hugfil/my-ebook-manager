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
- [ ] Later: optional metadata enrichment and cover thumbnails.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests build tiny synthetic EPUB, PDF, MOBI and FB2 files, so no real ebooks
are needed.
