"""Command line interface: ``shelfwise <command>``."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from . import __version__, db
from . import categories as cats
from .duplicates import KINDS, find_duplicates, join_books, keep_versions
from .metadata import DEFAULT_EXTENSIONS
from .scanner import SCAN_CALIBRE, ScanError, includes_calibre, scan
from . import calibre
from . import organize as org
from .volume import file_path, volume_mounts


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
    for folder in res.calibre:
        print(f"  left out the Calibre library {folder} (to scan it: shelfwise calibre scans on)")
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
        print("No volumes yet. Start with: shelfwise scan <folder> --name \"<disk name>\"")
    mounts = volume_mounts(conn)
    for r in rows:
        mount = mounts[r["id"]]
        where = f"connected at {mount}" if mount else f"not connected, last at {r['last_mount'] or '-'}"
        print(
            f"{r['name']}: {r['n']} files ({human_size(r['bytes'])}), {r['gone'] or 0} missing; "
            f"id {r['volume_uuid'] or '-'}; {where}; "
            f"last scan {r['last_scan_at'] or '-'}"
        )
    return 0


def cmd_volume(args, conn) -> int:
    try:
        if args.action == "rename":
            new = db.rename_volume(conn, args.name, args.new_name)
            print(f'Drive "{args.name}" is now called "{new}".')
            return 0
        vol = db.get_volume(conn, args.name)
        if vol is None:
            raise ValueError(f"no drive called {args.name!r}")
        n = conn.execute("SELECT COUNT(*) FROM files WHERE volume_id = ?", (vol["id"],)).fetchone()[0]
        if not args.yes and input(
            f'Remove drive "{args.name}" and its {n} file records from the catalog? '
            "The files themselves are not touched. [y/N] "
        ).strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
        res = db.remove_volume(conn, args.name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f'Removed drive "{res["name"]}" ({res["files"]} file records).')
    if res["backup"]:
        print(f"Copy of the catalog before the change: {res['backup']}")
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
        "SELECT f.*, v.name AS volume, bc.category, bc.source AS category_source, "
        "bc.detail AS category_detail FROM files f JOIN volumes v ON v.id = f.volume_id "
        "LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.id = ?",
        (args.file_id,),
    ).fetchone()
    if not r:
        print(f"No file with id {args.file_id}", file=sys.stderr)
        return 1
    for key in r.keys():
        print(f"{key:12} {r[key]}")
    print(f"{'full_path':12} {file_path(volume_mounts(conn), r) or '- (drive not connected)'}")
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
    print("Choose what to keep:          shelfwise keep <id> [<id> ...]")
    print("Different books, not copies:  shelfwise not-dupes <id> <id> ...")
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


def cmd_same_book(args, conn) -> int:
    shas = _shas_for(conn, args.file_ids)
    if shas is None:
        return 1
    try:
        n = join_books(conn, shas)
    except ValueError as exc:
        print(f"Nothing was joined: {exc}.", file=sys.stderr)
        return 1
    print(f"{n} different files are now versions of one book.")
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
        print(f"{c['review']} of them are guesses to confirm: `shelfwise review list`.")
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
        print(f"{queue['total']} book(s) to review. `shelfwise review accept ID...`, `review reject ID...` "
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
        print("Google API key removed; online lookup no longer asks Google Books.")
    elif args.key:
        try:
            set_google_api_key(conn, args.key)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print("Google API key saved in the catalog; online lookup also asks Google Books.")
    src = google_key_source(conn)
    print({"env": "Google Books: on (key from SHELFWISE_GOOGLE_API_KEY)",
           "settings": "Google Books: on (key saved in the catalog)",
           None: "Google Books: off (no API key)"}[src])
    return 0


def cmd_lookup(args, conn) -> int:
    from .online import NAMES, Sources, candidates, google_api_key, run_lookup

    scope = "all" if args.all else "uncategorized"
    again = "all" if args.refresh else "not_found" if args.retry_not_found else "none"
    shas = _file_shas(conn, args.ids) if args.ids else None
    todo = candidates(conn, scope, again=again, shas=shas)
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("Nothing to look up.")
        return 0
    where = ", ".join(NAMES[s] for s in Sources(google_api_key(conn)).names())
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
    if c.get("later"):
        print(c["later"], file=sys.stderr)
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


def cmd_book(args, conn) -> int:
    from . import bookinfo

    shas = _file_shas(conn, args.file_ids) if args.action != "clean-titles" else []
    try:
        if args.action == "set":
            fields = {k: getattr(args, k) for k in ("title", "authors") if getattr(args, k) is not None}
            if not fields:
                print("error: give --title and/or --authors", file=sys.stderr)
                return 2
            if len(shas) > 1 and (fields.get("title") or "").strip():
                print("error: one title cannot be given to several books (use `book from-filename`)", file=sys.stderr)
                return 2
            bookinfo.set_info(conn, shas, **fields)
            print(f"{len(shas)} book(s) updated. These values now win over the files' own metadata.")
        elif args.action == "from-filename":
            r = bookinfo.use_filename(conn, shas)
            print(f"{r['changed']} book(s) now use their file name"
                  + (f"; {r['skipped']} skipped (no usable name)." if r["skipped"] else "."))
        elif args.action == "clean-titles":
            from . import titles

            found = titles.find_fixes(conn)
            for p in found:
                was, now = (f"{t}{' · ' + a if a else ''}" for t, a in (
                    (p["title"], p["authors"]), (p["new_title"], p["new_authors"])))
                print(f"  {'' if p['sure'] else '? '}{was}\n      -> {now}")
            sure = [sha for p in found if p["sure"] for sha in p["shas"]]
            print(f"{len(found)} title(s) could be corrected" + ("; ? marks a guess." if found else "."))
            if args.apply:
                print(f"{titles.apply_fixes(conn, sure)} file(s) corrected. Guesses are left for you, in All books.")
            elif found:
                print("Nothing was changed. Use --apply to correct those without a ?.")
        elif args.action == "reset":
            bookinfo.reset(conn, shas)
            print(f"{len(shas)} book(s) back to their own metadata.")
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
            print("Rule added. Run `shelfwise categorize --recompute` to apply it to existing books.")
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


# ---------------------------------------------------------------- rename + consolidate


def cmd_template(args, conn) -> int:
    try:
        if args.list_presets:
            for p in org.presets(conn):
                style = org.NameStyle.from_dict(p["style"]).describe()
                kind = "built-in" if p["builtin"] else "yours"
                print(f"{p['name']}  ({kind})\n    folder {p['folder'] or '(root)'!r}  name {p['name_template']!r}  style: {style}")
            return 0
        if args.delete_preset:
            if not org.delete_preset(conn, args.delete_preset):
                print(f"error: no preset of yours named {args.delete_preset!r}", file=sys.stderr)
                return 2
            print(f"Deleted preset {args.delete_preset!r}.")
            return 0
        if args.reset:
            org.save_templates(conn, org.DEFAULT_FOLDER_TEMPLATE, org.DEFAULT_NAME_TEMPLATE)
            org.save_name_style(conn, org.PLAIN)
        if args.preset:
            org.apply_preset(conn, args.preset)
        if args.folder is not None or args.name is not None:
            org.save_templates(conn, args.folder, args.name)
        changes = {k: v for k, v in (
            ("case", args.case), ("spaces", args.spaces), ("separator", args.separator),
            ("strip_accents", args.strip_accents), ("folders", args.style_folders)) if v is not None}
        if changes:
            style = org.name_style(conn).as_dict()
            style.update(changes)
            if style.get("separator") == "keep":
                style["separator"] = None
            org.save_name_style(conn, style)
        folder, name = org.templates(conn)
        style = org.name_style(conn)
        if args.save_preset:
            org.save_preset(conn, args.save_preset, folder, name, style)
            print(f"Saved preset {args.save_preset!r}.")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Folder template: {folder or '(library root)'}")
    print(f"Name template:   {name}   (the extension is added)")
    print(f"Style:           {style.describe()}")
    print("Examples:")
    for r in org.preview_names(conn, folder, name, limit=args.sample, style=style):
        print(f"  {r['current']}\n    -> {r['new']}")
    if args.fields:
        print("Fields (text in [...] is left out when a field in it is empty):")
        for k, v in org.FIELDS.items():
            print(f"  {{{k}}}".ljust(18) + v)
    return 0


def _print_plan(plan, limit: int) -> None:
    s = plan.summary()
    print(f"Library: {s['dest']}" + ("" if s["library"] else " (new)"))
    print(f"Templates: folder {s['folder_template'] or '(root)'!r}, name {s['name_template']!r}")
    if s["style"] != "as written":
        print(f"Style: {s['style']}")
    print(
        f"{s['books']} books: copy {s['copy']}, already in library {s['present']}, "
        f"rename in the library {s['rename']}, same-size file to check {s['adopt']}, "
        f"not reachable {s['unavailable']}"
    )
    print(f"To copy: {human_size(s['bytes_to_copy'])}; free: {human_size(s['free_bytes'])}"
          + ("" if s["enough_space"] else "  ** NOT ENOUGH SPACE **"))
    if s["skipped_discarded"]:
        print(f"Left out: {s['skipped_discarded']} versions you marked to discard")
    if s["skipped_undecided"]:
        print(f"Left out: {s['skipped_undecided']} versions in duplicate groups you have not decided")
    elif s["undecided"]:
        print(f"Note: {s['undecided']} books are in duplicate groups you have not decided; "
              "every version is copied (use --skip-undecided to leave them out)")
    if s["review"]:
        print(f"Note: {s['review']} books use a category that is still waiting for review")
    if s["renamed_for_conflict"]:
        print(f"Note: {s['renamed_for_conflict']} names were numbered because another book or file had the same name")
    if s["extras"]:
        print(f"Note: {s['extras']} files in the library are no longer wanted (discarded since); they are left there")
    labels = {"copy": "copy", "rename": "rename", "adopt": "check", "unavailable": "missing", "present": "ok"}
    shown = 0
    for item in plan.items:
        if item.action == "present":
            continue
        if limit and shown >= limit:
            print(f"... {sum(1 for i in plan.items if i.action != 'present') - shown} more (--limit 0 for all, or --csv)")
            break
        shown += 1
        frm = item.current if item.action == "rename" else item.source
        print(f"  {labels[item.action]:7} {frm}\n          -> {item.target}"
              + (f"  ({'; '.join(item.notes)})" if item.notes else ""))


def _plan_csv(plan, path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["action", "source", "target", "size", "title", "authors", "category", "notes"])
        for i in plan.items:
            w.writerow([i.action, i.current if i.action == "rename" else i.source, i.target, i.size,
                        i.title, i.authors, i.category, "; ".join(i.notes)])


def _consolidate_scope(conn, args) -> tuple[set[str] | None, str | None]:
    if getattr(args, "list", None):
        from . import lists as rl

        store = rl.ListStore(rl.lists_file(args.db))
        match = [x for x in store.all() if x["name"].lower() == args.list.lower()]
        if not match:
            raise ValueError(f"no list called {args.list!r}")
        return set(match[0]["shas"]), f"list {match[0]['name']!r}"
    if getattr(args, "category", None):
        rows = conn.execute("SELECT sha256 FROM book_categories WHERE category = ? OR category LIKE ? ESCAPE '\\'",
                            (args.category, cats._like_prefix(args.category)))
        return {r[0] for r in rows}, f"category {args.category!r}"
    if getattr(args, "drive", None):
        if db.get_volume(conn, args.drive) is None:
            raise ValueError(f"no drive called {args.drive!r}")
        rows = conn.execute("SELECT DISTINCT f.sha256 FROM files f JOIN volumes v ON v.id = f.volume_id "
                            "WHERE v.name = ? AND f.missing = 0", (args.drive,))
        return {r[0] for r in rows}, f"drive {args.drive!r}"
    return None, None


def cmd_calibre(args, conn) -> int:
    try:
        if args.action == "scans":
            if args.state:
                db.set_setting(conn, SCAN_CALIBRE, "1" if args.state == "on" else "0")
            print("Scans " + ("read" if includes_calibre(conn) else "leave out") + " Calibre libraries.")
            return 0
        if args.action == "clear":
            res = calibre.clear(args.folder)
            print(f"Deleted {res['deleted']} exported file(s)."
                  + (f" {res['kept']} changed since the export and were kept." if res["kept"] else ""))
            return 0
        only, scope = _consolidate_scope(conn, args)
        picked = None if only is None else {b["id"] for b in calibre.choices(conn) if only.intersection(b["contents"])}
        print(f"Exporting {scope + ' in the library' if scope else 'the library'} for Calibre to {args.folder}")
        res = calibre.export(conn, args.folder, picked)
    except (org.OrganizeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{res['books']} book(s), {res['files']} file(s) ({human_size(res['bytes'])}).")
    if res["unavailable"]:
        print(f"{res['unavailable']} book(s) with files that cannot be read now: connect their drive.")
    if res["undecided"]:
        print(f"{res['undecided']} book(s) have versions you have not chosen between: all were exported.")
    for title, err in res["errors"]:
        print(f"  error: {title}: {err}", file=sys.stderr)
    print("In Calibre: Add books > Add from folders and sub-folders, choose this folder and answer Yes\n"
          "(several files in a folder are one book). Then: shelfwise calibre clear "
          f"\"{res['folder']}\"")
    return 1 if res["failed"] else 0


def cmd_backup(args, conn) -> int:
    from . import backup

    try:
        r = backup.make(conn, args.db, Path(args.folder).expanduser().absolute(), with_covers=not args.no_covers)
    except backup.BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Backup saved: {r['file']} ({human_size(r['size'])})")
    return 0


def cmd_restore(args, conn) -> int:
    from . import backup

    try:
        info = backup.read_manifest(args.file)
        if not args.yes:
            print(f"Backup of {info.get('created_at')} from {info.get('computer')}: "
                  f"{info.get('files')} files on {info.get('drives')} drives, {info.get('lists')} lists.")
            if input("Replace the catalog and the lists on this computer with it? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return 1
        r = backup.restore(conn, args.db, args.file)
    except backup.BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Restored: {r['files']} files on {r['drives']} drives, {r['lists']} lists.")
    if r["before"]:
        print(f"What was here before is in {r['before']}")
    return 0


def cmd_consolidate(args, conn) -> int:
    try:
        dest = org.reachable_dest(conn, args.dest)
        if dest != args.dest:
            print(f"The library drive has another letter now: using {dest}")
            args.dest = dest
        if args.action in ("preview", "run"):
            only, scope = _consolidate_scope(conn, args)
            plan = org.build_plan(conn, args.dest, skip_undecided=args.skip_undecided, only=only, scope=scope)
            if scope:
                print(f"Only {scope}: {len(plan.items)} book(s).")
            if plan.refreshed:
                print(f"{len(plan.refreshed)} file(s) changed since the last scan (e.g. opened in Calibre): read again.")
                try:
                    from . import lists as rl
                    rl.ListStore(rl.lists_file(args.db)).replace_shas(plan.refreshed)
                except (ValueError, OSError):
                    pass
            if args.action == "preview":
                _print_plan(plan, args.limit)
                if args.csv:
                    _plan_csv(plan, args.csv)
                    print(f"Plan written to {args.csv}")
                return 0
            _print_plan(plan, 10)
            todo = plan.count("copy") + plan.count("rename") + plan.count("adopt")
            if not todo:
                print("Nothing to do.")
                return 0
            if not args.yes and input(f"Copy/rename {todo} books now? Originals are not touched. [y/N] ").strip().lower() not in ("y", "yes"):
                print("Cancelled.")
                return 1
            counter = {"n": 0}

            def progress(event: str, item: str) -> None:
                counter["n"] += 1
                if event in ("error",):
                    print(f"  {event:9} {item}", file=sys.stderr)
                elif counter["n"] % 25 == 0:
                    print(f"  ... {counter['n']} of {len(plan.items)}", file=sys.stderr)

            res = org.run_plan(conn, plan, progress=progress)
            print(f"Run {res['run_id']}: copied {res['copied']}, renamed {res['renamed']}, "
                  f"already in library {res['present'] + res['adopted']}, not reachable {res['unavailable']}, "
                  f"failed {res['failed']}")
            for src, err in res["errors"][:20]:
                print(f"  error: {src}: {err}", file=sys.stderr)
            print(f"{res['deletable']} files elsewhere ({human_size(res['deletable_bytes'])}) now have a "
                  f"verified copy in the library; list: {res['report_file']}")
            print("Nothing was deleted. Run it again to resume or after connecting more drives.")
            return 1 if res["failed"] else 0
        if args.action == "report":
            rep = org.deletable(conn, args.dest)
            if not rep["library"]:
                print(f"{args.dest} is not a library yet: run `shelfwise consolidate run` first.")
                return 1
            for f in rep["files"][: args.limit] if args.limit else rep["files"]:
                print(f"  {f['volume']}:/{f['rel_path']}  ({human_size(f['size'])})\n      {f['reason']}: {f['library_file']}")
            if args.limit and rep["count"] > args.limit:
                print(f"... {rep['count'] - args.limit} more (--limit 0 for all, or --csv)")
            print(f"{rep['count']} files ({human_size(rep['bytes'])}) could be deleted; "
                  f"{rep['not_in_library']} books are not in the library yet. Nothing is deleted by this tool.")
            if args.csv:
                org.write_report(rep, Path(args.dest), Path(args.csv))
                print(f"List written to {args.csv}")
            return 0
        if args.action == "history":
            runs = org.history(conn, args.dest)
            if not runs:
                print("No runs for this library.")
            for r in runs:
                state = f"undone {r['undone_at']}" if r["undone_at"] else "deleted for good" if r["purged"] else ("unfinished" if not r["finished_at"] else "")
                print(f"  run {r['id']}  {r['started_at']}  copied {r['copied']}, renamed {r['renamed']}, "
                      + (f"set aside {r['set_aside']}, " if r["set_aside"] else "")
                      + f"failed {r['failed']}  {state}\n      folder {r['folder_template']!r} name {r['name_template']!r}")
            return 0
        if args.action == "undo":
            if not args.yes and input("Remove the copies made by this run from the library (and undo its renames and what it set aside)? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Cancelled.")
                return 1
            res = org.undo_run(conn, args.dest, args.run)
            print(f"Undid run {res['run_id']}: removed {res['removed']} copies, put back {res['restored']} files, "
                  f"skipped {res['skipped']}")
            for path, note in res["notes"][:20]:
                print(f"  {path}: {note}")
            return 0
    except (org.OrganizeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="shelfwise",
        description="Local-only catalog of ebooks spread across disks, with duplicate detection.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "--db",
        help=f"catalog file (default: $SHELFWISE_DB or {db.default_db_path()})",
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

    s = sub.add_parser("volume", help="rename a drive, or remove it from the catalog")
    vsub = s.add_subparsers(dest="action", required=True)
    v = vsub.add_parser("rename", help="give a drive another name (no rescan needed)")
    v.add_argument("name")
    v.add_argument("new_name")
    v = vsub.add_parser("remove", help="forget a drive and its file records (files are not touched; a backup of the catalog is made)")
    v.add_argument("name")
    v.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    s.set_defaults(func=cmd_volume)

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

    s = sub.add_parser("book", help="set title/author by hand (kept across rescans), or take them from the file name")
    bsub = s.add_subparsers(dest="action", required=True)
    b = bsub.add_parser("set", help='e.g. shelfwise book set 12 --title "Clean Code" --authors "Robert C. Martin"; "" forgets a value')
    b.add_argument("file_ids", type=int, nargs="+")
    b.add_argument("--title")
    b.add_argument("--authors", help='several authors separated by " & "')
    b = bsub.add_parser("from-filename", help="use each book's own file name as its title (and author)")
    b.add_argument("file_ids", type=int, nargs="+")
    b = bsub.add_parser("clean-titles", help="show titles that are an ISBN, or with a site's name, dashes, or the author mixed in")
    b.add_argument("--apply", action="store_true", help="correct those that are not guesses")
    b = bsub.add_parser("reset", help="forget manual title/author: back to the file's metadata")
    b.add_argument("file_ids", type=int, nargs="+")
    s.set_defaults(func=cmd_book)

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

    s = sub.add_parser("same-book", help="join files as versions of one book, also if they were marked as different books")
    s.add_argument("file_ids", type=int, nargs="+")
    s.set_defaults(func=cmd_same_book)

    s = sub.add_parser("categorize", help="suggest categories from file subjects, folders and title keywords")
    s.add_argument("--recompute", action="store_true", help="recalculate automatic categories too (manual ones are kept)")
    s.set_defaults(func=cmd_categorize)

    s = sub.add_parser("google-key", help="show, save or remove the Google API key used by lookup (optional)")
    s.add_argument("key", nargs="?", help="the API key to save")
    s.add_argument("--clear", action="store_true", help="remove the saved key")
    s.set_defaults(func=cmd_google_key)

    s = sub.add_parser("lookup", help="look books up online (Open Library, PORBASE, BnF; Google Books with an API key) to categorize them and fill missing data")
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
    r = rsub.add_parser("add", help='e.g. shelfwise rules add "spring boot" Development/Java')
    r.add_argument("keyword")
    r.add_argument("category")
    r.add_argument("--weight", choices=list(WEIGHTS), default="normal",
                   help="specific terms beat normal ones, which beat generic ones (default: normal)")
    r.add_argument("--unless", help='words that cancel the rule, e.g. "monet, debussy"')
    r = rsub.add_parser("remove")
    r.add_argument("rule_id", type=int)
    rsub.add_parser("reset", help="restore the default rules")
    s.set_defaults(func=cmd_rules, category=None)

    s = sub.add_parser("template", help="show or set the folder and file name templates used to consolidate")
    s.add_argument("--folder", help='folder template, e.g. "{category}/{author_sort}" ("" = library root)')
    s.add_argument("--name", help='file name template, e.g. "{author} - {title}[ ({year})]"')
    s.add_argument("--reset", action="store_true", help="back to the default templates and style")
    g = s.add_argument_group("style", 'reshape the names, e.g. "Rui Sousa - O Livro" -> "rui-sousa_o-livro" '
                             'with --case lower --spaces - --separator _ --no-accents')
    g.add_argument("--case", choices=org.CASES, help="letter case of names")
    g.add_argument("--spaces", metavar="CHAR", help='what replaces spaces inside a field, e.g. "-" ("" removes them, " " keeps them)')
    g.add_argument("--separator", metavar="CHAR", help='replaces the text between fields such as " - ", e.g. "_" ("keep" = as written)')
    g.add_argument("--no-accents", dest="strip_accents", action="store_const", const=True, help="remove accents (ç -> c, é -> e)")
    g.add_argument("--accents", dest="strip_accents", action="store_const", const=False, help="keep accents")
    g.add_argument("--style-folders", dest="style_folders", action="store_const", const=True, help="apply the style to folder names too")
    g.add_argument("--plain-folders", dest="style_folders", action="store_const", const=False, help="folder names as written")
    pg = s.add_argument_group("presets", "named templates + style")
    pg.add_argument("--presets", dest="list_presets", action="store_true", help="list built-in and saved presets")
    pg.add_argument("--preset", metavar="NAME", help="use a preset")
    pg.add_argument("--save-preset", metavar="NAME", help="save the current templates and style as a preset")
    pg.add_argument("--delete-preset", metavar="NAME", help="delete one of your presets")
    s.add_argument("--fields", action="store_true", help="list the fields you can use")
    s.add_argument("--sample", type=int, default=8, help="how many examples to show")
    s.set_defaults(func=cmd_template)

    s = sub.add_parser("consolidate", help="copy one chosen copy of every book to a library folder (e.g. an external disk), renamed by the templates")
    osub = s.add_subparsers(dest="action", required=True)
    for name, help_ in (("preview", "show what a run would do (nothing is written)"),
                        ("run", "copy and verify; resumable; originals are never touched"),
                        ("report", "files elsewhere that now have a verified copy in the library (never deletes)"),
                        ("history", "runs made into this library"),
                        ("undo", "remove the copies of a run from the library and undo its renames")):
        o = osub.add_parser(name, help=help_)
        o.add_argument("dest", help="library folder, e.g. F:\\Ebooks")
        if name in ("preview", "run"):
            part = o.add_mutually_exclusive_group()
            part.add_argument("--list", help="only the books of this list")
            part.add_argument("--category", help="only this category (and its sub-categories)")
            part.add_argument("--drive", help="only books found on this drive")
            o.add_argument("--skip-undecided", action="store_true",
                           help="leave out books in duplicate groups you have not decided yet")
        if name in ("preview", "report"):
            o.add_argument("--limit", type=int, default=40, help="lines to show (0: all)")
            o.add_argument("--csv", help="also write the full list to this .csv file")
        if name in ("run", "undo"):
            o.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")
        if name == "undo":
            o.add_argument("--run", type=int, help="run id (default: the latest one not undone)")
    s.set_defaults(func=cmd_consolidate)

    s = sub.add_parser("calibre", help="prepare a folder of books that Calibre adds with your titles, authors and categories")
    csub = s.add_subparsers(dest="action", required=True)
    o = csub.add_parser("export", help="copy books of the library folder to a new folder, with the details for Calibre")
    o.add_argument("folder", help="a new or empty folder, or the one of an earlier export")
    part = o.add_mutually_exclusive_group()
    part.add_argument("--list", help="only the books of this list")
    part.add_argument("--category", help="only this category (and its sub-categories)")
    o = csub.add_parser("clear", help="delete the files of an export, after Calibre added them")
    o.add_argument("folder")
    o = csub.add_parser("scans", help="whether scans read Calibre libraries too (default: off)")
    o.add_argument("state", nargs="?", choices=("on", "off"))
    s.set_defaults(func=cmd_calibre)

    s = sub.add_parser("backup", help="save the catalog, lists and covers in one file (not the ebooks)")
    s.add_argument("folder", help="where to save it, best on another disk")
    s.add_argument("--no-covers", action="store_true", help="a smaller file; covers are read again from the books")
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("restore", help="replace the catalog and lists with those of a backup")
    s.add_argument("file")
    s.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")
    s.set_defaults(func=cmd_restore)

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
