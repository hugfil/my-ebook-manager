"""Command line interface: ``ebookmgr <command>``."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from . import __version__, db
from . import categories as cats
from .duplicates import KINDS, find_duplicates, keep_versions
from .metadata import DEFAULT_EXTENSIONS
from .scanner import ScanError, scan


def human_size(n: int | None) -> str:
    if n is None:
        return "-"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return str(n)


def _file_line(r, indent: str = "  ") -> str:
    bits = [r["format"], human_size(r["size"])]
    if r["pages"]:
        bits.append(f"{r['pages']} p.")
    if r["year"]:
        bits.append(str(r["year"]))
    if r["isbn"]:
        bits.append(f"ISBN {r['isbn']}")
    if r["language"]:
        bits.append(r["language"])
    if "category" in r.keys() and r["category"]:
        bits.append(f"[{r['category']}]")
    return f"{indent}[{r['id']}] {r['volume']}:/{r['rel_path']}\n{indent}     " + " | ".join(bits)


# ---------------------------------------------------------------- commands


def cmd_scan(args, conn) -> int:
    exts = [e.strip() for e in args.ext.split(",")] if args.ext else DEFAULT_EXTENSIONS
    counter = {"n": 0}

    def progress(event: str, rel: str) -> None:
        if args.quiet:
            return
        counter["n"] += 1
        if args.verbose or event in ("error", "moved", "missing"):
            print(f"  {event:9} {rel}", file=sys.stderr)
        elif counter["n"] % 50 == 0:
            print(f"  ... {counter['n']} files", file=sys.stderr)

    try:
        res = scan(
            conn,
            args.folder,
            name=args.name,
            extensions=exts,
            pdf_text_pages=args.pdf_text_pages,
            progress=progress,
        )
    except ScanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f'Scanned "{res.volume}" {res.root}')
    print(
        f"  added {res.added}, updated {res.updated}, moved {res.moved}, "
        f"missing {res.missing}, unchanged {res.unchanged}, errors {len(res.errors)}"
    )
    for rel, err in res.errors[:20]:
        print(f"  error: {rel}: {err}", file=sys.stderr)
    return 0


def cmd_volumes(args, conn) -> int:
    rows = conn.execute(
        "SELECT v.*, COUNT(f.id) AS n, COALESCE(SUM(f.size), 0) AS bytes, "
        "SUM(f.missing) AS gone FROM volumes v LEFT JOIN files f ON f.volume_id = v.id "
        "GROUP BY v.id ORDER BY v.name"
    ).fetchall()
    if not rows:
        print("No volumes yet. Start with: ebookmgr scan <folder> --name \"<disk name>\"")
    for r in rows:
        print(
            f"{r['name']}: {r['n']} files ({human_size(r['bytes'])}), {r['gone'] or 0} missing; "
            f"id {r['volume_uuid'] or '-'}; last mount {r['last_mount'] or '-'}; "
            f"last scan {r['last_scan_at'] or '-'}"
        )
    return 0


def cmd_stats(args, conn) -> int:
    total = conn.execute(
        "SELECT COUNT(*) n, COUNT(DISTINCT sha256) u, COALESCE(SUM(size),0) b FROM files WHERE missing = 0"
    ).fetchone()
    print(f"Files: {total['n']} ({human_size(total['b'])}), distinct contents: {total['u']}")
    print("By format:")
    for r in conn.execute(
        "SELECT format, COUNT(*) n, SUM(size) b FROM files WHERE missing = 0 GROUP BY format ORDER BY n DESC"
    ):
        print(f"  {r['format']:6} {r['n']:6}  {human_size(r['b'])}")
    meta = conn.execute(
        "SELECT SUM(isbn IS NOT NULL) i, SUM(meta_source = 'embedded') e, "
        "SUM(meta_source = 'filename') f, SUM(meta_error IS NOT NULL) x FROM files WHERE missing = 0"
    ).fetchone()
    print(
        f"Metadata: {meta['e'] or 0} embedded, {meta['f'] or 0} from filename only, "
        f"{meta['i'] or 0} with ISBN, {meta['x'] or 0} unreadable"
    )
    groups = find_duplicates(conn)
    extra = sum(len(g.files) - 1 for g in groups)
    print(f"Possible duplicate groups: {len(groups)} ({extra} extra files)")
    return 0


def _select_files(conn, args):
    sql = (
        "SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source FROM files f "
        "JOIN volumes v ON v.id = f.volume_id LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE 1=1"
    )
    params: list = []
    if not getattr(args, "missing", False):
        sql += " AND f.missing = 0"
    else:
        sql += " AND f.missing = 1"
    if getattr(args, "volume", None):
        sql += " AND v.name = ?"
        params.append(args.volume)
    if getattr(args, "format", None):
        sql += " AND f.format = ?"
        params.append(args.format.lower().lstrip("."))
    if getattr(args, "uncategorized", False):
        sql += " AND bc.category IS NULL"
    elif getattr(args, "category", None):
        sql += " AND (bc.category = ? OR bc.category LIKE ? ESCAPE '\\')"
        params += [args.category, cats._like_prefix(args.category)]
    if getattr(args, "search", None):
        sql += " AND (f.title LIKE ? OR f.authors LIKE ? OR f.filename LIKE ? OR f.isbn = ?)"
        like = f"%{args.search}%"
        params += [like, like, like, args.search.replace("-", "")]
    sql += " ORDER BY COALESCE(f.authors, ''), COALESCE(f.title, f.filename)"
    return conn.execute(sql, params).fetchall()


def cmd_list(args, conn) -> int:
    rows = _select_files(conn, args)
    for r in rows[: args.limit] if args.limit else rows:
        print(f"{r['authors'] or '?'} - {r['title'] or r['filename']}")
        print(_file_line(r))
    if args.limit and len(rows) > args.limit:
        print(f"... {len(rows) - args.limit} more (use --limit 0 for all)")
    return 0


def cmd_show(args, conn) -> int:
    r = conn.execute(
        "SELECT f.*, v.name AS volume, v.last_mount, bc.category, bc.source AS category_source, "
        "bc.detail AS category_detail FROM files f JOIN volumes v ON v.id = f.volume_id "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.id = ?",
        (args.file_id,),
    ).fetchone()
    if not r:
        print(f"No file with id {args.file_id}", file=sys.stderr)
        return 1
    for key in r.keys():
        print(f"{key:12} {r[key]}")
    copies = conn.execute(
        "SELECT f.id, v.name AS volume, f.rel_path FROM files f JOIN volumes v ON v.id = f.volume_id "
        "WHERE f.sha256 = ? AND f.id != ? AND f.missing = 0",
        (r["sha256"], r["id"]),
    ).fetchall()
    if copies:
        print("identical copies:")
        for c in copies:
            print(f"  [{c['id']}] {c['volume']}:/{c['rel_path']}")
    return 0


def _group_dict(i: int, g) -> dict:
    return {
        "group": i,
        "key": g.key,
        "status": g.status,
        "title": g.title,
        "reasons": sorted(g.reasons),
        "fuzzy_score": g.score,
        "same_folder_formats": g.same_folder_formats,
        "versions": [
            {
                "sha256": c.sha256,
                "decision": c.decision,
                "title": c.best["title"],
                "authors": c.best["authors"],
                "format": c.best["format"],
                "size": c.best["size"],
                "pages": c.best["pages"],
                "year": c.best["year"],
                "isbn": c.best["isbn"],
                "files": [
                    {"id": f["id"], "volume": f["volume"], "path": f["rel_path"]} for f in c.files
                ],
            }
            for c in g.contents
        ],
    }


def cmd_dupes(args, conn) -> int:
    kinds = tuple(args.kind) if args.kind else KINDS
    groups = find_duplicates(
        conn, kinds=kinds, fuzzy_threshold=args.threshold, volume=args.volume, status=args.status
    )
    if args.json:
        json.dump([_group_dict(i, g) for i, g in enumerate(groups, 1)], sys.stdout, indent=2, ensure_ascii=False)
        print()
        return 0
    if not groups:
        print("No possible duplicates found.")
        return 0
    for i, g in enumerate(groups, 1):
        reasons = ", ".join(k for k in KINDS if k in g.reasons)
        if g.score is not None and not g.reasons & {"isbn", "title"}:
            reasons += f" ({g.score:.0f}%)"
        print(f"#{i} {g.title}  [{reasons}]  {g.status}")
        for folder in g.same_folder_formats:
            print(f"  note: several formats side by side in {folder} (often intentional)")
        for v, c in enumerate(g.contents, 1):
            b = c.best
            label = f"version {v}" if len(g.contents) > 1 else "identical copies"
            if c.decision:
                label += f" ({c.decision.upper()})"
            print(f"  {label}: {b['authors'] or '?'} - {b['title'] or b['filename']}")
            for f in c.files:
                print(_file_line(f, indent="    "))
        print()
    extra = sum(len(g.files) - 1 for g in groups)
    print(f"{len(groups)} group(s), {extra} extra file(s).")
    print("Choose what to keep:          ebookmgr keep <id> [<id> ...]")
    print("Different books, not copies:  ebookmgr not-dupes <id> <id> ...")
    return 0


def cmd_not_dupes(args, conn) -> int:
    rows = conn.execute(
        f"SELECT id, sha256 FROM files WHERE id IN ({','.join('?' * len(args.file_ids))})",
        args.file_ids,
    ).fetchall()
    found = {r["id"] for r in rows}
    missing = [i for i in args.file_ids if i not in found]
    if missing:
        print(f"Unknown file ids: {missing}", file=sys.stderr)
        return 1
    shas = {r["sha256"] for r in rows}
    if len(shas) < 2:
        print("These files are byte-identical copies, so they are the same book.", file=sys.stderr)
        return 1
    added = db.add_not_duplicates(conn, list(shas))
    print(f"Recorded {added} pair(s) as not duplicates.")
    return 0


def _shas_for(conn, file_ids: list[int]) -> list[str] | None:
    rows = conn.execute(
        f"SELECT id, sha256 FROM files WHERE id IN ({','.join('?' * len(file_ids))})", file_ids
    ).fetchall()
    unknown = sorted(set(file_ids) - {r["id"] for r in rows})
    if unknown:
        print(f"Unknown file ids: {unknown}", file=sys.stderr)
        return None
    return sorted({r["sha256"] for r in rows})


def cmd_keep(args, conn) -> int:
    shas = _shas_for(conn, args.file_ids)
    if shas is None:
        return 1
    groups = keep_versions(conn, shas)
    if not groups:
        print("These files are not in any duplicate group.", file=sys.stderr)
        return 1
    discarded = sum(1 for g in groups for c in g.contents if c.sha256 not in shas)
    print(f"Kept {len(shas)} version(s); {discarded} other version(s) marked to discard "
          f"in {len(groups)} group(s).")
    return 0


def cmd_undecide(args, conn) -> int:
    shas = _shas_for(conn, args.file_ids)
    if shas is None:
        return 1
    groups = [g for g in find_duplicates(conn) if set(shas) & {c.sha256 for c in g.contents}]
    group_shas = {c.sha256 for g in groups for c in g.contents} | set(shas)
    n = db.clear_decisions(conn, sorted(group_shas))
    print(f"Cleared {n} decision(s).")
    return 0


def cmd_ui(args, conn) -> int:
    from .server import serve

    conn.close()
    return serve(args.db, host=args.host, port=args.port, open_browser=not args.no_browser)


def cmd_categorize(args, conn) -> int:
    c = cats.categorize(conn, recompute=args.recompute)
    print(
        f"From file subjects {c['embedded']}, online data {c['online']}, folders {c['folder']}, "
        f"title keywords {c['keyword']}; kept {c['kept']}; set by you {c['manual']}; "
        f"still uncategorized {c['uncategorized']}."
    )
    if c["review"]:
        print(f"{c['review']} of them are guesses to confirm: `ebookmgr review list`.")
    if c["kept"]:
        print("Use --recompute to recalculate automatic categories that already exist.")
    return 0


WEIGHTS = {"generic": -1, "normal": 0, "specific": 1}


def cmd_review(args, conn) -> int:
    queue = cats.review_queue(conn, limit=100000)
    if args.action == "list":
        for i in queue["items"]:
            online = i.get("online")
            who = ", ".join(online["authors"][:2]) if online else ""
            seen = f"  [online: {online['title'] or '?'}{' by ' + who if who else ''}]" if online else ""
            print(f"[{i['id']}] {i['title'] or i['filename']}  ->  {i['category']}  ({i['detail']}){seen}")
        print(f"{queue['total']} book(s) to review. `ebookmgr review accept ID...`, `review reject ID...` "
              "or `category set CATEGORY ID...`.")
        return 0
    if args.all:
        shas = [i["sha256"] for i in queue["items"]]
    elif args.file_ids:
        shas = _file_shas(conn, args.file_ids)
    else:
        print("error: give file ids or --all", file=sys.stderr)
        return 2
    if args.action == "accept":
        print(f"Accepted {cats.accept_suggestions(conn, shas)} book(s).")
    else:
        print(f"Rejected {cats.reject_suggestions(conn, shas)} suggestion(s); "
              f"{cats.review_queue(conn)['total']} book(s) still to review.")
    return 0


def cmd_google_key(args, conn) -> int:
    from .online import google_key_source, set_google_api_key

    if args.clear:
        set_google_api_key(conn, "")
        print("Google API key removed; online lookup uses Open Library only.")
    elif args.key:
        try:
            set_google_api_key(conn, args.key)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print("Google API key saved in the catalog; online lookup also asks Google Books.")
    src = google_key_source(conn)
    print({"env": "Google Books: on (key from EBOOKMGR_GOOGLE_API_KEY)",
           "settings": "Google Books: on (key saved in the catalog)",
           None: "Google Books: off (no API key)"}[src])
    return 0


def cmd_lookup(args, conn) -> int:
    from .online import candidates, google_api_key, run_lookup

    scope = "all" if args.all else "uncategorized"
    again = "all" if args.refresh else "not_found" if args.retry_not_found else "none"
    shas = _file_shas(conn, args.ids) if args.ids else None
    todo = candidates(conn, scope, again=again, shas=shas)
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("Nothing to look up.")
        return 0
    where = "Open Library and Google Books" if google_api_key(conn) else "Open Library"
    print(f"Looking up {len(todo)} book(s) on {where}.")
    print("Only the ISBN, or the title and author, is sent. Ctrl+C stops (results so far are kept).")

    def progress(status: str, label: str) -> None:
        if not args.quiet:
            print(f"  {status:9} {label}", file=sys.stderr)

    try:
        c = run_lookup(conn, scope=scope, again=again, shas=shas, limit=args.limit, progress=progress)
    except KeyboardInterrupt:
        print("Stopped.")
        return 130
    print(f"Found {c['found']}, not found {c['not_found']}, errors {c['errors']}; "
          f"{c['filled']} empty field(s) filled.")
    for reason in c.get("skipped", []):
        print(f"Skipped for the rest of the run: {reason}", file=sys.stderr)
    if c.get("stopped"):
        print(c["stopped"], file=sys.stderr)
        return 1
    return 0


def _file_shas(conn, ids):
    shas = _shas_for(conn, ids)
    if shas is None:
        raise SystemExit(1)
    return shas


def cmd_category(args, conn) -> int:
    try:
        if args.action == "list":
            for c in cats.list_categories(conn):
                depth = c["path"].count("/")
                name = c["path"].rsplit("/", 1)[-1]
                extra = "  (not in list)" if c.get("unlisted") else ""
                print(f"{'  ' * depth}{name}  {c['books']}{extra}")
            n = conn.execute(
                "SELECT COUNT(DISTINCT f.sha256) FROM files f LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
                "WHERE f.missing = 0 AND bc.sha256 IS NULL"
            ).fetchone()[0]
            print(f"Uncategorized  {n}")
        elif args.action == "set":
            n = cats.set_manual(conn, _file_shas(conn, args.file_ids), args.category)
            print(f'{n} book(s) set to "{cats.clean_category(args.category)}".')
        elif args.action == "clear":
            n = cats.clear_manual(conn, _file_shas(conn, args.file_ids))
            print(f"Cleared {n} manual choice(s); automatic suggestions recalculated.")
        elif args.action == "add":
            print(f"Added {cats.add_category(conn, args.path)}")
        elif args.action == "rename":
            n = cats.rename_category(conn, args.old, args.new)
            print(f"Renamed; {n} book(s) moved.")
        elif args.action == "remove":
            n = cats.remove_category(conn, args.path)
            print(f"Removed; {n} book(s) are now uncategorized.")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_rules(args, conn) -> int:
    try:
        if args.action == "list":
            for r in cats.list_rules(conn):
                if args.category and not (r["category"] == args.category or r["category"].startswith(args.category + "/")):
                    continue
                weight = cats.WEIGHT_LABELS.get(r["priority"], str(r["priority"]))
                unless = f"  (unless: {r['unless']})" if r["unless"] else ""
                print(f"[{r['id']}] {r['keyword']!r} -> {r['category']}  [{weight}]{unless}")
        elif args.action == "add":
            cats.add_rule(conn, args.keyword, args.category, WEIGHTS[args.weight], args.unless)
            print("Rule added. Run `ebookmgr categorize --recompute` to apply it to existing books.")
        elif args.action == "remove":
            print(f"Removed {cats.remove_rule(conn, args.rule_id)} rule(s).")
        elif args.action == "reset":
            cats.reset_rules(conn)
            print("Rules reset to the defaults.")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


EXPORT_COLUMNS = [
    "id", "volume", "rel_path", "filename", "format", "size", "pages", "sha256",
    "title", "authors", "isbn", "publisher", "year", "language", "meta_source",
    "subjects", "category", "category_source", "meta_error", "first_seen", "last_seen", "missing",
]


def cmd_export(args, conn) -> int:
    rows = conn.execute(
        "SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source FROM files f "
        "JOIN volumes v ON v.id = f.volume_id LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 "
        "ORDER BY v.name, f.rel_path"
    ).fetchall()
    out_path = Path(args.output)
    if out_path.suffix.lower() == ".json":
        data = [{k: r[k] for k in EXPORT_COLUMNS} for r in rows]
        out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        # utf-8-sig so Excel opens accents correctly
        with open(out_path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(EXPORT_COLUMNS)
            for r in rows:
                w.writerow([r[k] for k in EXPORT_COLUMNS])
    print(f"Exported {len(rows)} files to {out_path}")
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ebookmgr",
        description="Local-only catalog of ebooks spread across disks, with duplicate detection.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "--db",
        help=f"catalog file (default: $EBOOKMGR_DB or {db.default_db_path()})",
    )
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="scan a folder or disk and update the catalog")
    s.add_argument("folder")
    s.add_argument("--name", "-n", help='name for this disk/device, e.g. "WD Passport 2TB" (required the first time)')
    s.add_argument("--ext", help=f"comma-separated extensions (default: {','.join(DEFAULT_EXTENSIONS)})")
    s.add_argument("--pdf-text-pages", type=int, default=3, help="PDF pages to search for an ISBN (0 = off)")
    s.add_argument("--verbose", "-v", action="store_true", help="print every file")
    s.add_argument("--quiet", "-q", action="store_true")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("volumes", help="list scanned disks/devices")
    s.set_defaults(func=cmd_volumes)

    s = sub.add_parser("stats", help="catalog summary")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("list", help="list or search catalogued files")
    s.add_argument("search", nargs="?", help="text in title, author or filename, or an ISBN")
    s.add_argument("--volume")
    s.add_argument("--format")
    s.add_argument("--missing", action="store_true", help="show files no longer found")
    s.add_argument("--category", help="only this category (and its sub-categories)")
    s.add_argument("--uncategorized", action="store_true", help="only books without a category")
    s.add_argument("--limit", type=int, default=200, help="0 = no limit")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="all details of one file")
    s.add_argument("file_id", type=int)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("dupes", help="list groups of possible duplicates")
    s.add_argument("--kind", action="append", choices=KINDS, help="only these match kinds (repeatable)")
    s.add_argument("--threshold", type=float, default=88.0, help="fuzzy title similarity, 0-100")
    s.add_argument("--volume", help="only groups with a file on this volume")
    s.add_argument("--json", action="store_true")
    st = s.add_mutually_exclusive_group()
    st.add_argument("--pending", dest="status", action="store_const", const="pending",
                    help="only groups without a decision")
    st.add_argument("--decided", dest="status", action="store_const", const="decided",
                    help="only groups already decided")
    s.set_defaults(func=cmd_dupes, status=None)

    s = sub.add_parser("keep", help="keep these files' versions; other versions in their groups are marked to discard")
    s.add_argument("file_ids", type=int, nargs="+")
    s.set_defaults(func=cmd_keep)

    s = sub.add_parser("undecide", help="clear the decision of the groups containing these files")
    s.add_argument("file_ids", type=int, nargs="+")
    s.set_defaults(func=cmd_undecide)

    s = sub.add_parser("ui", help="open the local graphical interface in your browser")
    s.add_argument("--host", default="127.0.0.1", help="address to listen on (default: only this computer)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("not-dupes", help="mark files as different books so they are never grouped")
    s.add_argument("file_ids", type=int, nargs="+")
    s.set_defaults(func=cmd_not_dupes)

    s = sub.add_parser("categorize", help="suggest categories from file subjects, folders and title keywords")
    s.add_argument("--recompute", action="store_true", help="recalculate automatic categories too (manual ones are kept)")
    s.set_defaults(func=cmd_categorize)

    s = sub.add_parser("google-key", help="show, save or remove the Google API key used by lookup (optional)")
    s.add_argument("key", nargs="?", help="the API key to save")
    s.add_argument("--clear", action="store_true", help="remove the saved key")
    s.set_defaults(func=cmd_google_key)

    s = sub.add_parser("lookup", help="look books up online (Open Library; Google Books with an API key) to categorize them and fill missing data")
    s.add_argument("--all", action="store_true", help="every book not looked up yet (default: only uncategorized or weakly categorized)")
    s.add_argument("--retry-not-found", action="store_true", help="also ask again for books not found last time")
    s.add_argument("--refresh", action="store_true", help="look up again every book, even those already found")
    s.add_argument("--ids", type=int, nargs="+", metavar="ID", help="only these files (by id), always asked again")
    s.add_argument("--limit", type=int, help="at most this many books")
    s.add_argument("--quiet", "-q", action="store_true")
    s.set_defaults(func=cmd_lookup)

    s = sub.add_parser("category", help="list, set or edit categories")
    csub = s.add_subparsers(dest="action", required=True)
    csub.add_parser("list", help="category tree with book counts")
    c = csub.add_parser("set", help="set the category of these files' books (manual: never changed automatically)")
    c.add_argument("category")
    c.add_argument("file_ids", type=int, nargs="+")
    c = csub.add_parser("clear", help="forget manual choices for these files and suggest again")
    c.add_argument("file_ids", type=int, nargs="+")
    c = csub.add_parser("add", help='add a category, e.g. "Development/Rust"')
    c.add_argument("path")
    c = csub.add_parser("rename", help="rename a category and its sub-categories")
    c.add_argument("old")
    c.add_argument("new")
    c = csub.add_parser("remove", help="remove a category; its books become uncategorized")
    c.add_argument("path")
    s.set_defaults(func=cmd_category)

    s = sub.add_parser("review", help="confirm or reject automatic categories that are only guesses")
    vsub = s.add_subparsers(dest="action", required=True)
    vsub.add_parser("list")
    for name, help_ in (("accept", "keep the suggested category (it becomes yours)"),
                        ("reject", "never suggest that category for the book again")):
        v = vsub.add_parser(name, help=help_)
        v.add_argument("file_ids", type=int, nargs="*")
        v.add_argument("--all", action="store_true", help="every book waiting for review")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("rules", help="keyword rules used to suggest categories")
    rsub = s.add_subparsers(dest="action", required=True)
    r = rsub.add_parser("list")
    r.add_argument("--category")
    r = rsub.add_parser("add", help='e.g. ebookmgr rules add "spring boot" Development/Java')
    r.add_argument("keyword")
    r.add_argument("category")
    r.add_argument("--weight", choices=list(WEIGHTS), default="normal",
                   help="specific terms beat normal ones, which beat generic ones (default: normal)")
    r.add_argument("--unless", help='words that cancel the rule, e.g. "monet, debussy"')
    r = rsub.add_parser("remove")
    r.add_argument("rule_id", type=int)
    rsub.add_parser("reset", help="restore the default rules")
    s.set_defaults(func=cmd_rules, category=None)

    s = sub.add_parser("export", help="export the catalog to .csv or .json")
    s.add_argument("output")
    s.set_defaults(func=cmd_export)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    conn = db.connect(args.db)
    try:
        return args.func(args, conn) or 0
    except BrokenPipeError:  # output piped into `head` etc.
        return 0
    finally:
        conn.close()
