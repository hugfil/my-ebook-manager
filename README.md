# Shelfwise

*(formerly "Ebook Manager": the command was `ebookmgr` and the catalog lived in
`~/.ebook-manager`.)*

A **local-only** tool to catalog ebooks (PDF, EPUB, MOBI, AZW3, FB2, DJVU, ...)
spread across many disks and devices, find duplicates, and keep a single
chosen copy of each book on one external disk, renamed and organized by category.

Nothing leaves your machine: the catalog is a single SQLite file and no
online service is used unless you run the optional online lookup.

## How it works

1. **Scan** a folder or a whole disk and give that disk a name. Each scan
   *adds to* the same catalog, so you can scan your laptop today, an external
   disk tomorrow and a USB stick next week, then compare everything together.
2. For every ebook the catalog stores: disk name (plus the volume id when the
   OS exposes one, so the disk is recognised even under another drive letter,
   without a new scan),
   path, size, dates, SHA-256 hash, format and the metadata found inside the
   file (title, authors, ISBN, publisher, year, language, pages).
3. **Find duplicates** in tiers, from certain to likely. You always decide:
   two files about the same book may be different editions, translations,
   scans or formats.

Rescans are incremental: unchanged files are skipped, changed files are
re-read, moved/renamed files are recognised by their hash, and files that
disappeared are flagged as *missing* (never silently deleted from the catalog; you can remove them yourself).
Scanning a sub-folder only reconciles that sub-folder. When a file's content
changed (e.g. a reader wrote into it), the category, title and author you set
for it move to the new content. A library folder can live on a scanned disk:
when Shelfwise copies, renames or moves a book there, the catalog follows at
once, so no rescan is needed. Copy to library also reads again, by itself, a
book that another program changed since the last scan (Calibre, for example,
writes into an EPUB it opens): no drive scan is needed, and the book keeps its
category, title, lists and its copy in the library.

## Install

### Windows: installer (recommended)

Download `Shelfwise-Setup-<version>.exe` from the
[Releases](https://github.com/hugfil/my-ebook-manager/releases) page and run
it. It needs no Python and no administrator rights, and adds **Shelfwise**
to the Start menu (and, if you tick it, the desktop). Opening it starts the
interface in your browser; opening it again while it runs just brings the page
back. Stop it with **Quit** at the top right of the page.

**Your data is safe across versions.** The catalog and settings live in
`%USERPROFILE%\.shelfwise\catalog.sqlite`, apart from the program
(`%LOCALAPPDATA%\Programs\Shelfwise`). To update, run the newer installer
over the old one: it replaces only the program and closes a running copy first.
Uninstalling also leaves the catalog where it is. When a new version changes
the catalog's format, a copy of the old one is kept next to it first
(`catalog.backup-schema5.sqlite`...). The installer can also add the
`shelfwise` command to `PATH` for the terminal.

To publish a new installer: bump `__version__` in `src/shelfwise/__init__.py`
and the version in `pyproject.toml`, merge, then create a release with the tag
`v<version>` (e.g. `v0.6.0`; without the `v` the build stops and says so). GitHub Actions builds the installer and attaches
it to that release (`.github/workflows/release.yml`, `packaging/windows/`).

### From source (any system)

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
shelfwise ui
```

This starts a small server **on this computer only** (`127.0.0.1`) and opens
the interface in your browser. Nothing is reachable from the network and no
internet connection is needed. Stop it with `Ctrl+C` or the **Quit** button at
the bottom of the sidebar (it first stops a running scan, after asking). `shelfwise-app` does the same without a terminal window (it is what
the installer's shortcut runs).

The sidebar groups the pages by what you do with them, and its theme switch
picks **Auto** (follows Windows), **Light** or **Dark**. A running scan, online
lookup or copy shows its progress at the top of every page, with **Stop**.

- **Home**: totals and the four steps to put the collection in order (scan,
  choose between versions, check categories, copy to the library), each with
  what is left to do and a button to do it.
- **All books**: **one row per book**, with its formats and where its files
  are (switch to **Files** to see every file). **Covers** shows large covers with
  the title underneath instead of the list, in the order you choose. Search (press `/` anywhere) by
  title, author, file name, publisher or ISBN; filter by drive, format and
  whether the book is already in the library folder (books already copied have a
  green bar and a soft green row); pick a category (or *To review*, *No category*) in the list
  on the left; sort any column. Drag the edge of a column heading to change its
  width, or double-click it to fit the longest text; **Columns** hides columns
  you do not need and shows them again. **Original missing** lists the files the last
  scan did not find, and **Remove from catalog…** there forgets the ones you
  deleted on purpose (records only, never files). Tick books and a bar at the bottom offers **Set
  category…**, **Add to list**, **Copy to library…** and, under **More**,
  *Look up online*, *Title from file name*, *Set author…* and *Use automatic
  category*. Click a book for its details, every file and version
  of it (which one is kept), and buttons to open it, show it in its folder or
  add it to a list. The selection stays when you search again: the bar says how many
  of the books are not on the page, and shows them all. **Edit title & author** fixes a wrong title or author by
  hand (or with **Use file name**). What you set is kept after rescans and is
  used everywhere: duplicates, categories, online lookup and consolidation.
  In the list, small covers are shown beside the titles; turn them off under **Columns**.
  A title, author or category set in a book's panel applies to every version
  of that book (e.g. its EPUB and PDF), so the book stays one row.
- **Duplicates**: one book at a time, its versions side by side, with the
  values that differ highlighted. **Keep this one** (or the keys `1`–`9`) keeps
  a version and marks the others *discard*; **Keep all** keeps every version.
  A **Suggested** version (EPUB before MOBI before PDF, then an ISBN, details
  read from the file, more copies) comes with its reasons, and
  **Accept all suggestions** decides every book that has one. **These are
  different books** separates books that only look alike; with three or more
  versions, **Not all the same book…** asks which files are another book and
  keeps the others together. To join books that are on separate rows, tick them in
  *All books* and use **Join books…**. Byte-identical copies
  need no decision (one copy goes to the library) and are listed apart under
  *Identical copies*. Decisions are stored in the catalog and can be changed
  under *Decided*. Nothing is moved or deleted there. **Repeated in library**
  looks inside the library folder for books that are there more than once, and
  sets aside the files you do not keep (see [Consolidate](#rename-and-consolidate)).
- **Categories**: the books **to review** first (accept, reject or set another
  category), the category tree beside them, and one **Find categories** button
  (turn on **Also ask online** to look the books up online right after). In
  *All books*, pick a category on the left, tick books and set a category for all
  of them at once, or change one book's category in its details panel. A
  category field opens the whole list with the current one marked; type to
  filter it, or type a new name to create it.
- **Copy to library** (consolidate), in four steps: **where** (the library
  folder), **which books** (all, a list, a category, a drive or an *All books*
  selection; the books are listed, and a selected one can be taken out with ×),
  **names and folders** (start from a preset, pick how folders are made, remove
  or add parts of the file name, choose **First author** or **All authors** for
  books with several, and see the whole library as a folder tree:
  the folders that get books are highlighted, those the copy creates are marked
  *New*, and each book is shown beside its current name; letters, separators
  and the raw templates are under *Advanced*) and **preview and copy**. **History** shows which files elsewhere
  could now be deleted and the past runs, which can be undone.
- **Lists**: reading lists to see on your phone and tablet, always up to date at
  home. See below.
- **Drives & scan**: scan a folder (with a folder picker), watch progress,
  **stop** a scan (what was read so far is kept; scanning again finishes it), rescan folders of drives that are connected, and **rename** a drive or
  **remove** it from the catalog (see below).
- **Calibre**: hands copies of the books you choose over to Calibre, with your
  titles, authors, categories and covers (see [below](#export-for-calibre)).
- **Settings**: theme, the Google Books key for online lookup, the keyword
  rules used to suggest categories, your naming presets, and where the catalog
  file is.
- **Help**: every page, feature and term explained, with a search and a
  glossary. **Help for this page**, at the top of each page, opens its topic.

![Home](docs/screenshots/home.png)
![All books](docs/screenshots/library.png)
![All books as covers](docs/screenshots/library-covers.png)
![Duplicates (dark theme)](docs/screenshots/dupes.png)
![Categories](docs/screenshots/categories.png)
![Drives & scan](docs/screenshots/drives.png)
![Copy to library: names and folders](docs/screenshots/templates.png)
![Copy to library: preview](docs/screenshots/consolidate.png)
![Lists: phones and tablets](docs/screenshots/lists.png)
![Help](docs/screenshots/help.png)

Options: `--port 8765` (default; the next free port is used if busy) and
`--no-browser`.

### Covers

All books, a book's panel, Duplicates, Lists, the categories to review and
*Copy to library* show each book's cover. It comes from the file itself: the
cover inside an EPUB, MOBI/AZW3 or FB2, the first page of a PDF or CBZ.
Nothing is downloaded. Books without one show the first letter of the title.

A cover is made the first time its book is shown, so its drive has to be
connected then. After that it is kept as a small image in the `covers` folder
beside the catalog and is shown even without the drive. That folder can be
deleted at any time; the covers are made again when needed.

### Lists on your phone and tablet

Pick books in **All books** and keep them as a named list: tick books and use
**Add to list**, or search and filter and use **Save as list…** to take every
match. Then, in **Lists**:

1. Under **Phones and tablets**, press **Show QR code**, or **Add a device…** for
   a device with its own lists: give it a name and press the lists it shows.
2. Scan the code with that device's camera, on the same Wi-Fi.
3. In the browser's menu, choose **Add to Home Screen**.

That is done once for each device. The icon opens **My shelf**, which has the
lists of that device as they are now, with covers, search, sorting, the details of each
book and what was added since the last time. There is nothing to send again. On
a tablet the lists, the covers and the book are side by side.

![My shelf on a phone](docs/screenshots/phone.png)
![My shelf on a tablet](docs/screenshots/tablet.png)

- **It stays at home.** Shelfwise answers devices with a second, read-only
  server on your home network, at a secret address that stays the same (port
  8790 or the next free one, kept in `phone.json` beside the catalog). It works
  while Shelfwise is open. Nothing goes through the internet or another service.
  The first time, Windows may ask whether Shelfwise may use the network: allow
  it on **private networks**.
- **Each device has its own lists.** Add as many phones and tablets as you want;
  a list can be on several. Change them on the computer at any time, there or
  under **Show on** in a list. **Lists made later** also shows every new list on
  that device. **My devices** is the address that was there first: it shows all
  lists until you choose, on every device that scanned its code.
- **New address…** and **Remove device** make the icon of that device stop
  working. This organizes what each one shows; it is not a password: whoever has
  the address of a device can open its lists on your network.
- **Download ebook**, in a book, copies the file from the computer to the device,
  to read in any reader app. Only books of the lists of that device can be downloaded,
  from your library folder when the book is there, and only from drives that are
  connected. The page shows where each book is kept in the library.
- **Away from home**, use **Save as one file**: one `.html` page with the
  lists of that device, covers and details inside, which needs no network. It does not
  update itself.

If the computer gets another number on the network, an icon made with its number
stops working. When the device understands the computer's name (`my-pc.local`),
the page moves to that name by itself, so the icon keeps working. Otherwise scan
the code again, or reserve the computer's address in your router.

Lists are kept in `lists.json` next to the catalog, and devices in `devices.json`. Making, changing or deleting
a list, saving it as a file and showing it on devices **never write to the
catalog** (it is opened read-only for this) and never touch your ebook files.

## Command line

```bash
# First scan of each disk needs a name
shelfwise scan "D:\Books" --name "WD Passport 2TB"
shelfwise scan ~/Documents/ebooks --name "MacBook"
shelfwise scan /Volumes/KINDLE --name "Kindle"

# Rescan later (the name can be omitted when the disk can be identified)
shelfwise scan "E:\Books"

shelfwise volumes                 # scanned disks, file counts, last scan
shelfwise volume rename "Kindel" "Kindle"   # fix a drive's name, no rescan needed
shelfwise volume remove "Old disk"          # forget a drive (files untouched, catalog backed up)
shelfwise stats                   # totals per format, metadata coverage, duplicates
shelfwise list saramago           # search title / author / filename / ISBN
shelfwise list --volume "Kindle" --format pdf
shelfwise list --missing          # files that were not found on the last scan
shelfwise show 42                 # every detail of file #42 and its identical copies

shelfwise dupes                   # all possible duplicate groups
shelfwise dupes --kind exact      # only byte-identical copies
shelfwise dupes --kind isbn --kind title
shelfwise dupes --threshold 92    # stricter fuzzy title matching
shelfwise dupes --json > dupes.json

shelfwise not-dupes 12 57         # files 12 and 57 are different books: never group them
shelfwise same-book 12 57         # files 12 and 57 are the same book, even if marked as different before
shelfwise keep 12                 # keep file 12's version; other versions in its group -> discard
shelfwise dupes --pending         # groups still to decide (or --decided)
shelfwise undecide 12             # clear the decision for file 12's group

shelfwise export catalog.csv      # or catalog.json (CSV opens in Excel)
```

### Categories

Every book gets at most one category from a hierarchical list
(`Literature/Science Fiction`, `Development/Java`, `Music/Scores`, ...), which
will be used to lay out the folders on the external disk. Identical copies
share their category. Suggestions come from, in this order:

1. **Subjects inside the file**: EPUB `dc:subject`, PDF keywords/subject,
   MOBI/AZW3 subject, FB2 genre.
2. **Online lookup** (optional, only when you run it): subjects from Open
   Library, the national libraries of Portugal (PORBASE) and France (BnF), and
   Google Books if you add an API key.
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
review**: in the UI (Categories → To review, or the filter "To review" in All books)
you accept it, reject it (it is not suggested again for that book and the
next best guess takes its place) or set another category: one by one, for a
whole group with the same suggestion (**Accept all**), or for the books you tick.
**Undo** takes back the last of these changes, and **Allow again** in a book's
details lets a rejected category be suggested once more. A category you set or accept is **never** changed
automatically.

```bash
shelfwise categorize                    # suggest categories (also runs after every scan)
shelfwise categorize --recompute        # recalculate automatic ones after changing rules
shelfwise category list                 # tree with book counts
shelfwise category set "Development/Java" 12 57   # by file id; stays as you set it
shelfwise category clear 12             # back to the automatic suggestion
shelfwise category add "Development/Rust"
shelfwise category rename "Development" "Programming"
shelfwise category remove "Comics & Graphic Novels"
shelfwise rules list --category Development/Java
shelfwise rules add "spring boot" "Development/Java"
shelfwise rules add claude "Development/Data Science & AI" --weight specific --unless "monet, debussy"
shelfwise review list                   # guesses waiting for confirmation
shelfwise review accept 12 57           # by file id (--all for every one)
shelfwise review reject 31
shelfwise rules remove 42
shelfwise list --category Literature    # includes sub-categories
shelfwise list --uncategorized
```

![Review queue](docs/screenshots/review.png)

#### Online lookup (optional)

```bash
shelfwise lookup                 # uncategorized or weakly categorized books
shelfwise lookup --all           # every book not looked up yet
shelfwise lookup --limit 50
shelfwise lookup --all --retry-not-found   # also ask again for books not found last time
shelfwise lookup --all --refresh           # ask again for every book
shelfwise lookup --ids 12 57               # only these files (always asked again)
```

Only the **ISBN**, or the **title and first author** when there is no ISBN,
is sent. The services are asked one after the other, until one knows the subject:

| Service | Finds by | Good for |
| --- | --- | --- |
| Open Library | ISBN, title and author | books in English |
| PORBASE (National Library of Portugal) | ISBN | editions published in Portugal; asked first for a Portuguese ISBN, last for others |
| BnF (National Library of France) | ISBN, title and author | literature by its original title, also in Portuguese; many technical books |
| Google Books, with your key | ISBN, title and author | everything else |

The libraries classify by number (UDC, Dewey); Shelfwise turns the number into
words for the keyword rules. A title found in BnF gives only the topic, because
the rest is about another edition. A service that fails three times in a row while
others answer is left alone for three minutes. The books it might have known are
not marked as not found, so the next lookup asks about them again. The same goes
for Google Books after its limit of requests for the day (HTTP 429).
Before asking, the name of a site at the start of a title is left out, an ISBN
in the title is used, and "Title by Author" or an exchanged title and author are
understood. Your titles in the catalog do not change. File names,
folders and files never leave your computer. Answers are cached in the catalog,
so by default each book is looked up once; books whose lookup
failed are tried again next time. To ask again (e.g. after adding a Google
key), choose "ask again if not found" or "ask again for all" under
Categories → Options in the UI, or select books in All books (or open one) and use *Look up online*. Besides subjects, the answer fills fields
that are empty locally (publisher, year, pages, language) when the ISBN, or the
title and the author, match; data read from the
files is never overwritten. Results from a title search are only used when the
title really matches: every word of the title counts ("Claude Bible" is not
"The Bible") and, when both sides name authors, the author must match too. The
book that was found is shown next to the suggestion so you can check it.

If a service refuses requests (rate limit, quota or invalid key: HTTP 429,
403, 401) it is skipped for the rest of the run instead of counting as a
connection error; when no service is left the run stops and the remaining books
are kept for later.

**Lookup problems** (Categories, beside Options) appears when there is something to
ask again: the books whose lookup failed, with the reason, and the ones not found
whose title or author changed since. *Ask again* asks only about those.

**Google Books (optional).** Google gives requests without a key no quota, so
it is only asked when you provide your own free API key: in the
[Google Cloud console](https://console.cloud.google.com/) create a project,
enable the *Books API* and create an API key under *Credentials*. Then either
paste it in the UI (Settings → Online lookup), run
`shelfwise google-key YOUR_KEY` (saved in the catalog file; `--clear` removes
it), or set the `SHELFWISE_GOOGLE_API_KEY` environment variable.

### Rename and consolidate

Copy **one copy of every book** into a single *library* folder, for example on
the external disk that will hold the final collection, with uniform names and
one folder per category. Your original files are **never moved, renamed or
deleted**.

1. **Templates.** The folder template (default `{category}`) and the file name
   template (default `{author} - {title}[ ({year})]`) build each book's path;
   the extension is added. Fields: `{author}`, `{author_sort}` (Saramago,
   José), `{surname}`, `{all_authors}` (Brian Kernighan & Dennis Ritchie),
   `{all_authors_sort}` (surname first), `{authors}` (surnames only), `{title}`, `{short_title}`
   (without subtitle), `{year}`, `{publisher}`, `{isbn}`, `{language}`,
   `{format}`, `{category}` (each level becomes a folder), `{category_top}`,
   `{category_last}`. Text in `[ ]` is left out when a field inside it is
   empty. Names are made valid on Windows, macOS and Linux (`?*<>|"` removed, a
   colon becomes ` - `, no trailing dots, reserved names such as `CON`
   avoided; a file name longer than 120 characters loses words from the end of
   the title, so the author and the other parts are kept) and books that would get the same name are
   numbered `(2)`, `(3)`. A missing author becomes *Unknown Author*, a missing
   title the file name, a missing category *Uncategorized*.

   The author fields for several people write up to three names, then *et al.*
   In the UI, **First author / All authors** swaps the fields of the file name for
   you; folders keep going by the first author. After changing it, the next run
   renames the books already in the library, as with any template change.

   **Style** reshapes what the templates produce: letters as written,
   lowercase or UPPERCASE; what replaces spaces (`-`, `_`, `.`, nothing or any
   valid character); what goes **between parts** instead of the text written
   between fields when it is only spaces and punctuation (` - `, `, `), e.g.
   `_`; removing accents (`ç` → `c`); and whether folders get the style too.
   With lowercase, spaces as `-`, `_` between parts and no accents,
   `Rui Sousa - O Livro` becomes `rui-sousa_o-livro`.

   **Presets** keep templates and style together under a name. A few are
   built in (including *Lowercase: author-name_book-title*); save your own from
   the UI (*Save as preset…*) or with `shelfwise template --save-preset NAME`.
2. **Preview.** Shows, for every book, which copy will be read and where it
   goes. Versions you marked to *discard* are left out; every version of a
   duplicate group you have not decided is copied unless you choose to leave
   those groups out. Books whose drive is not connected are listed as *not
   reachable* (the drive is recognised by its volume id even under another
   drive letter). The free space on the disk is checked.
3. **Run.** Each file is copied to a temporary `.part` file, the SHA-256 of the
   source and of the copy are checked against the catalog, and only then the
   file gets its name. A file that already exists is never overwritten. The run
   can be stopped and started again: books already in the library are skipped,
   and after you connect another drive only its books are copied. If you change
   the templates, or a book's title, authors or category, the next run **moves or
   renames the books inside the library** instead of copying them again.
4. **Report.** Files on your other drives that now have a verified identical
   copy in the library, or whose kept version is there, are listed as files you
   *could* delete. The list is shown in the UI, saved as a CSV in the library's
   `.shelfwise` folder after each run, and can be downloaded. Shelfwise does
   not delete them.
5. **Update after an edit.** In the UI, when you change the title, authors or
   category of books that are already in the library folder used last, and that
   gives them another name or folder, the app offers **Update library copy**. It
   moves or renames the files that are there, with the templates they were copied
   with (but the First author / All authors choice in use now), and never copies anything. The library's drive must be connected.
6. **Undo.** Every copy, move and rename is logged. Undoing a run (newest first)
   removes the copies it made, only if they are unchanged, and gives renamed
   books their previous names. Only files inside the library are touched.
7. **Repeated files.** *Duplicates → Repeated in library* finds books that are in
   the library folder more than once: identical files under two names or
   folders (also files Shelfwise did not put there), or several versions of a
   book. You tick the files to keep, for each book. The others are *set aside*:
   moved to `.shelfwise/removed` in the library, as a run that undo puts back.
   Every file of the book is read again first, so nothing is set aside because of
   a copy that is damaged or gone. **Delete for good…** empties that folder,
   and is the only thing in the app that deletes them.

```bash
shelfwise template                                   # current templates with examples
shelfwise template --fields                          # list the fields
shelfwise template --folder "{category}/{author_sort}" --name "{title}[ ({year})]"
shelfwise template --case lower --spaces - --separator _ --no-accents   # rui-sousa_o-livro
shelfwise template --separator keep --case as-is --spaces " " --accents   # style back to as written
shelfwise template --save-preset "My style"           # templates + style under a name
shelfwise template --presets                          # built-in and saved presets
shelfwise template --preset "Lowercase: author-name_book-title"
shelfwise template --delete-preset "My style"
shelfwise template --reset                            # default templates, no style

shelfwise consolidate preview "F:\Ebooks"            # nothing is written
shelfwise consolidate preview "F:\Ebooks" --skip-undecided --csv plan.csv
shelfwise consolidate run "F:\Ebooks"                # asks before starting (--yes to skip)
shelfwise consolidate run "F:\Ebooks" --list "To read"   # only a part: --list, --category or --drive
shelfwise consolidate report "F:\Ebooks" --csv deletable.csv
shelfwise consolidate history "F:\Ebooks"
shelfwise consolidate undo "F:\Ebooks"               # latest run (--run N for a given one)
```

**A part at a time.** Under *Books to copy* choose all books, a list, a
category (with its sub-categories), a drive, or the books ticked in All books
(**Copy to library…** in the selection bar, which lists them first). The
folder tree then shows those books, and only they are previewed and copied.
When the copy ends, the copied books are unticked in All books; any that
could not be copied stay ticked. Books already in the library are left as they
are, so the library can be filled step by step. Running it with *All books*
later copies whatever is still missing.

The library folder gets a small `.shelfwise/library.json` marker, so it is
found again after a drive letter change: *Copy to library* then shows its folder
under the new letter. If you later scan the library folder
itself, its files show up as identical copies of the originals, which is
expected.

![Could be deleted elsewhere](docs/screenshots/deletable.png)

### Export for Calibre

[Calibre](https://calibre-ebook.com) keeps a library of its own: it copies every
book you add and reads the details stored *inside* the file. The titles, authors
and categories you set in Shelfwise are not in there, so adding your library
folder to Calibre would lose them. The **Calibre** page, apart from the others in
the sidebar, prepares a folder of copies that Calibre reads with those details.
Choose the books there: it lists only what is in your library folder now, by list
or category, as a list or as covers:

- one sub-folder per book, with its formats together (EPUB and PDF become one
  book in Calibre), copied from the library folder and
  checked by SHA-256;
- a `metadata.opf`, the file Calibre itself writes when it saves books to disk:
  title, all authors, category, ISBN, publisher, year, language, and the
  description and series found in the ebook;
- the cover.

In Calibre, click the arrow beside **Add books**, choose **Add from folders and
sub-folders**, answer **Yes** (the files in a folder are formats of one book)
and choose the folder. Then **Delete exported files**: Calibre has its own copies.
Neither your ebooks nor Calibre's library is changed by Shelfwise.

A category becomes a tag such as `Literature.Science Fiction`. Calibre shows such
tags as a tree after you tick *Tags* under *Preferences → Look & feel → Tag
browser → Hierarchy and searching*. A comma or a dot inside a category's name is
replaced, because they have a meaning there.

Books go one way, from your archive to Calibre: nothing done in Calibre reaches
your library folder. Later corrections in Shelfwise do not reach books Calibre
already has. Keep Calibre's library outside your library folder, and do not open
files of the library folder in Calibre: its viewer can write notes inside an EPUB.

A library folder cannot be placed inside a Calibre library, and its files
are not listed as files you could delete. Scans leave Calibre libraries out, so
the copies Calibre changed or converted do not come back as new versions; turn
on *Scans also read Calibre libraries* to bring in books you only have there.

```bash
shelfwise calibre export "C:\Temp\For Calibre" # the library folder; or a part: --list, --category
shelfwise calibre clear "C:\Temp\For Calibre"              # after Calibre added them
shelfwise calibre scans on    # scans read Calibre libraries too (default: off)
```

### Renaming or removing a drive

A drive's name can be changed at any time (Drives & scan → **Rename**, or
`shelfwise volume rename`); nothing needs to be scanned again.

**Remove from catalog** (or `shelfwise volume remove`) forgets a drive and the
records of its files. The files themselves are never touched, and a copy of the
catalog is saved first as `catalog.before-remove-<date>.sqlite`. Categories,
duplicate choices and lists are kept, because they belong to a book's content,
not to a drive: they come back if the same books are scanned again.

### Where the catalog lives

By default `~/.shelfwise/catalog.sqlite`. Use `--db PATH` or the
`SHELFWISE_DB` environment variable to keep it elsewhere, for example on the
external disk that will hold the final collection:

```bash
shelfwise --db "F:\catalog.sqlite" scan "C:\Users\me\Downloads" --name "Laptop"
```

The catalog contains your file names and paths, so it is ignored by git.

### Backup and another computer

While the app is open it also makes a backup by itself, every week (or every
day, or never: your choice), in the folder of your last backup. It waits when
that disk is not connected, and keeps the newest five automatic ones.

**Settings, Backup and restore** saves the catalog, lists, devices and covers (not the
ebooks) in one zip file, in a folder you choose, and lists the backups found
there to restore one. To continue on another computer, install Shelfwise there,
connect the disk with the backup and restore it. The catalog and lists that a
restore replaces are saved first in `before-restore`, beside the catalog. A
backup holds your Google Books key, if you saved one.

```bash
shelfwise backup "F:\Shelfwise backups"
shelfwise restore "F:\Shelfwise backups\Shelfwise 2026-12-23 153000.zip"
```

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

When a file has no embedded title/author, or they are placeholders or ids
(`539179712`, `untitled`, `Microsoft Word - x.doc`, author `Unknown`), the file
name is used instead: `Author - Title (Year).ext` or `Title - Author.ext` (the
side that reads like a person's name is the author; otherwise the whole name is
the title). A file named only with an id uses its folder's name.

Titles and authors can also be set by hand; they always win and survive rescans:

```bash
shelfwise book set 12 --title "Clean Code" --authors "Robert C. Martin"
shelfwise book set 14 --authors "Brian Kernighan & Dennis Ritchie"
shelfwise book from-filename 12 57     # each book takes its own file name
shelfwise book clean-titles            # titles that are an ISBN, or with a site's name, dashes or the author mixed in
shelfwise book clean-titles --apply    # correct them, except those marked as a guess
shelfwise book reset 12                # back to what the file says
```

In All books, **Clean up titles** shows the same proposals, one kind at a time, and
corrects only those you tick; **Edit** lets you write another title or author. A title that is only an ISBN gets the title and author
that the online lookup found; if it found none, the book is not listed. **Leave as is** refuses
a correction for good.

## Roadmap

- [x] **Phase 1: catalog.** Scanner, accumulating SQLite catalog, incremental
  rescans, metadata extraction, duplicate detection, search and export.
- [x] **Phase 2: decisions.** For each duplicate group choose the version(s) to
  keep, side by side, stored in the catalog and resumable (UI and CLI).
- [x] **Phase 3: rename.** Name files by a template such as
  `{author} - {title}[ ({year})]` with a preview, conflict numbering,
  invalid-character cleanup and an undo log. Renaming is applied to the copies
  in the library; originals keep their names.
- [x] **Phase 4: consolidate.** Copy each chosen copy to the library folder
  (folder template, e.g. `{category}/{author_sort}`), verify the hash after
  copying, resume, and report what could be deleted elsewhere. Originals are
  never deleted automatically.
- [x] **Local UI.** All books, duplicates and scanning in the browser
  (`shelfwise ui`), running only on this computer.
- [x] Rename and consolidation previews in the UI.
- [x] **Categories** from file subjects, folders, keywords and optional online
  lookup, with manual and bulk editing.
- [x] **Lists** on phones and tablets: a fixed address on the home network, with
  covers, and one file for away from home.
- [x] **Export for Calibre** with your titles, authors, categories and covers.
- [x] **Backup and restore** of the catalog, lists and covers, also to another
  computer, and automatic backups.
- [x] **More catalogs** in the online lookup: the national libraries of Portugal
  and France.
- [x] **Covers** from the files themselves, beside every title.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests build tiny synthetic EPUB, PDF, MOBI and FB2 files, so no real ebooks
are needed.
