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

## Usage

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
- [ ] **Phase 2: decisions.** For each duplicate group choose the copy to keep
  (with side-by-side comparison: format, size, pages, year, metadata quality),
  stored in the catalog and resumable.
- [ ] **Phase 3: rename.** Rename files to a template such as
  `{author} - {title} ({year}).{ext}` with a preview, conflict handling,
  invalid-character cleanup and an undo log.
- [ ] **Phase 4: consolidate.** Build a plan that copies each chosen copy to
  the external disk (folder template, e.g. `{author}/{title}`), verifies the
  hash after copying and produces a report. Originals are never deleted
  automatically.
- [ ] **Phase 5: local UI.** A small local web UI (runs on `localhost`) to
  browse the catalog, review duplicates side by side and run the steps above.
- [ ] Later: optional metadata enrichment and cover thumbnails.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests build tiny synthetic EPUB, PDF, MOBI and FB2 files, so no real ebooks
are needed.
