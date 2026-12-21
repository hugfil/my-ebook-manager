"""Reading lists: named selections of books, exported as one offline HTML page.

Lists are kept in their own small file (``lists.json`` next to the catalog), so
making, changing or deleting a list never writes to the catalog. Exports and the
phone share open the catalog READ-ONLY and never touch the ebook files.
"""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import __version__, db
from .volume import file_path, volume_mounts

MAX_NAME = 80


class ListError(ValueError):
    pass


def lists_file(db_path: str | os.PathLike | None) -> Path:
    return Path(db_path or db.default_db_path()).expanduser().parent / "lists.json"


def read_only(db_path: str | os.PathLike | None) -> sqlite3.Connection:
    """Open the catalog so that nothing can be written to it."""
    path = Path(db_path or db.default_db_path()).expanduser().resolve()
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


# ------------------------------------------------------------------ storage


class ListStore:
    """Named lists of books (by content hash, so they survive rescans and moves)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.lock = threading.Lock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ListError(f"cannot read {self.path}: {exc}")
        return [x for x in data.get("lists", []) if isinstance(x, dict) and x.get("id")]

    def _save(self, lists: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "lists": lists}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> list[dict]:
        with self.lock:
            return sorted(self._load(), key=lambda x: x["name"].lower())

    def get(self, list_id: str) -> dict:
        for x in self.all():
            if x["id"] == list_id:
                return x
        raise ListError("no list with that id")

    def _change(self, fn):
        with self.lock:
            lists = self._load()
            result = fn(lists)
            self._save(lists)
            return result

    @staticmethod
    def _clean_name(name: str, lists: list[dict], skip: str | None = None) -> str:
        name = " ".join((name or "").split())
        if not name:
            raise ListError("give the list a name")
        if len(name) > MAX_NAME:
            raise ListError(f"the name is too long (at most {MAX_NAME} characters)")
        if any(x["name"].lower() == name.lower() and x["id"] != skip for x in lists):
            raise ListError(f"there is already a list called {name}")
        return name

    def create(self, name: str, shas: list[str] = ()) -> dict:
        def run(lists):
            now = db.now_iso()
            item = {"id": secrets.token_hex(4), "name": self._clean_name(name, lists),
                    "created_at": now, "updated_at": now, "shas": sorted(set(shas))}
            lists.append(item)
            return item
        return self._change(run)

    def _edit(self, list_id: str, fn) -> dict:
        def run(lists):
            for x in lists:
                if x["id"] == list_id:
                    fn(x, lists)
                    x["updated_at"] = db.now_iso()
                    return x
            raise ListError("no list with that id")
        return self._change(run)

    def rename(self, list_id: str, name: str) -> dict:
        return self._edit(list_id, lambda x, lists: x.update(name=self._clean_name(name, lists, skip=list_id)))

    def add(self, list_id: str, shas: list[str]) -> dict:
        return self._edit(list_id, lambda x, _: x.update(shas=sorted(set(x["shas"]) | set(shas))))

    def remove(self, list_id: str, shas: list[str]) -> dict:
        return self._edit(list_id, lambda x, _: x.update(shas=sorted(set(x["shas"]) - set(shas))))

    def replace_shas(self, mapping: dict[str, str]) -> int:
        """A book's file changed (new hash): keep it in the lists it was in."""
        if not mapping:
            return 0

        def run(lists):
            n = 0
            for x in lists:
                if any(sha in mapping for sha in x["shas"]):
                    x["shas"] = sorted({mapping.get(sha, sha) for sha in x["shas"]})
                    n += 1
            return n
        return self._change(run)

    def delete(self, list_id: str) -> bool:
        def run(lists):
            n = len(lists)
            lists[:] = [x for x in lists if x["id"] != list_id]
            return len(lists) < n
        return self._change(run)


def summary(item: dict) -> dict:
    return {"id": item["id"], "name": item["name"], "books": len(item["shas"]),
            "created_at": item["created_at"], "updated_at": item["updated_at"]}


# ------------------------------------------------------------------ books


def books(conn: sqlite3.Connection, shas: list[str]) -> tuple[list[dict], int]:
    """One entry per content, with every place it is stored. Returns (books, not found)."""
    out: list[dict] = []
    shas = list(dict.fromkeys(shas))
    found: set[str] = set()
    mounts = volume_mounts(conn)
    for i in range(0, len(shas), 500):
        part = shas[i:i + 500]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            "SELECT f.*, v.name AS volume, bc.category FROM files f JOIN volumes v ON v.id = f.volume_id "
            f"LEFT JOIN book_categories bc ON bc.sha256 = f.sha256 WHERE f.sha256 IN ({marks}) "
            "ORDER BY f.sha256, f.missing, (f.meta_source = 'embedded') DESC, f.id",
            part,
        ).fetchall()
        by_sha: dict[str, list] = {}
        for r in rows:
            by_sha.setdefault(r["sha256"], []).append(r)
        for sha, rs in by_sha.items():
            found.add(sha)
            b = rs[0]
            out.append({
                "sha256": sha,
                "title": b["title"] or Path(b["filename"]).stem,
                "authors": b["authors"] or "",
                "year": b["year"],
                "format": b["format"],
                "size": b["size"],
                "pages": b["pages"],
                "publisher": b["publisher"] or "",
                "isbn": b["isbn"] or "",
                "language": b["language"] or "",
                "category": b["category"] or "",
                "where": [{"drive": r["volume"], "path": r["rel_path"], "missing": bool(r["missing"])} for r in rs],
                "available": any(_reachable(r, mounts) for r in rs),
            })
    out.sort(key=lambda b: (b["title"].lower(), b["authors"].lower()))
    return out, len(set(shas) - found)


def _path(r: sqlite3.Row, mounts: dict) -> Path | None:
    return None if r["missing"] else file_path(mounts, r)


def _reachable(r: sqlite3.Row, mounts: dict) -> bool:
    p = _path(r, mounts)
    return p is not None and p.is_file()


MIME = {
    "epub": "application/epub+zip", "pdf": "application/pdf", "mobi": "application/x-mobipocket-ebook",
    "azw3": "application/vnd.amazon.ebook", "azw": "application/vnd.amazon.ebook", "fb2": "application/x-fictionbook+xml",
    "djvu": "image/vnd.djvu", "cbz": "application/vnd.comicbook+zip", "cbr": "application/vnd.comicbook-rar",
}


def ebook_file(conn: sqlite3.Connection, sha: str) -> tuple[Path, str, str] | None:
    """A copy of this content that can be read now: (path, file name, MIME type)."""
    rows = conn.execute(
        "SELECT f.rel_path, f.filename, f.format, f.size, f.missing, f.volume_id FROM files f "
        "WHERE f.sha256 = ? ORDER BY f.missing, f.id", (sha,)
    ).fetchall()
    mounts = volume_mounts(conn)
    for r in rows:
        p = _path(r, mounts)
        if p is not None and p.is_file() and p.stat().st_size == r["size"]:
            return p, r["filename"], MIME.get(r["format"], "application/octet-stream")
    return None


def content_disposition(filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename).strip() or "ebook"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


# ------------------------------------------------------------------ offline page


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return s[:60] or "list"


def render_html(name: str, items: list[dict], generated: datetime | None = None, list_id: str | None = None) -> str:
    """A single HTML file with everything inside (no internet needed), for phones.

    When the page is opened from the home-network share (``list_id`` given), each
    book also gets a link to download its ebook file; the saved page works offline.
    """
    generated = generated or datetime.now()
    data = json.dumps({"name": name, "generated": generated.strftime("%Y-%m-%d %H:%M"), "list": list_id,
                       "version": __version__, "books": items}, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    values = {"TITLE": html.escape(name), "DATA": data}
    return re.sub(r"\{\{(TITLE|DATA)\}\}", lambda m: values[m.group(1)], PAGE)


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="Shelfwise">
<title>{{TITLE}}</title>
<style>
:root { --bg:#f6f7f9; --panel:#fff; --text:#1d2330; --muted:#667085; --line:#e3e6ec; --accent:#5b3fd1; --soft:#efeafd; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --bg:#14171c; --panel:#1c2027; --text:#e6e8ec; --muted:#98a1b0; --line:#2c323c; --accent:#b59af0; --soft:#2a2340; } }
* { box-sizing: border-box; }
body { margin:0; font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
header { position:sticky; top:0; background:var(--panel); border-bottom:1px solid var(--line); padding:12px 14px 10px; z-index:2; }
h1 { font-size:19px; margin:0 0 2px; }
.sub { color:var(--muted); font-size:13px; }
.bar { display:flex; gap:8px; margin-top:10px; }
input, select { font:inherit; color:inherit; background:var(--bg); border:1px solid var(--line); border-radius:10px; padding:9px 11px; }
input { flex:1; min-width:0; }
select { flex:0 0 auto; max-width:45%; }
.save { margin:10px 0 0; padding:9px 11px; border-radius:10px; background:var(--soft); font-size:14px; }
.save a { color:var(--accent); font-weight:600; }
main { padding:10px 12px 40px; max-width:820px; margin:0 auto; }
.book { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:11px 13px; margin:0 0 9px; }
.book summary { list-style:none; cursor:pointer; }
.book summary::-webkit-details-marker { display:none; }
.t { font-weight:600; }
.a { color:var(--muted); }
.m { display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; font-size:13px; }
.chip { background:var(--bg); border:1px solid var(--line); border-radius:20px; padding:1px 9px; }
.chip.cat { background:var(--soft); border-color:transparent; color:var(--accent); }
.dl { display:inline-block; margin-top:10px; padding:8px 14px; border-radius:10px; background:var(--accent); color:#fff; font-weight:600; text-decoration:none; font-size:14px; }
.na { display:inline-block; margin-top:10px; color:var(--muted); font-size:13px; }
dl { display:grid; grid-template-columns:auto 1fr; gap:3px 12px; margin:10px 0 0; font-size:14px; }
dt { color:var(--muted); }
dd { margin:0; overflow-wrap:anywhere; }
.gone { color:var(--muted); text-decoration:line-through; }
.empty { text-align:center; color:var(--muted); padding:40px 0; }
footer { text-align:center; color:var(--muted); font-size:12px; padding:0 0 24px; }
</style>
</head>
<body>
<header>
  <h1 id="name"></h1>
  <div class="sub" id="info"></div>
  <div class="bar">
    <input id="q" type="search" placeholder="Search title, author, category..." autocomplete="off">
    <select id="sort" aria-label="Sort by">
      <option value="title">Title</option>
      <option value="authors">Author</option>
      <option value="year">Newest</option>
      <option value="category">Category</option>
      <option value="format">Format</option>
    </select>
  </div>
  <p class="save" id="save" hidden>To keep this list on your phone without internet, <a id="save-link" href="?download=1">download it</a> and open the file later. Tap a book to download the ebook itself.</p>
</header>
<main id="list"></main>
<footer id="foot"></footer>
<script type="application/json" id="data">{{DATA}}</script>
<script>
"use strict";
const D = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function size(n) { if (!n) return ""; const u = ["B","KB","MB","GB"]; let i = 0; while (n >= 1024 && i < 3) { n /= 1024; i++; } return (i ? n.toFixed(1) : n) + " " + u[i]; }
const fold = s => (s || "").toString().normalize("NFD").replace(/[\\u0300-\\u036f]/g, "").toLowerCase();
for (const b of D.books) b._k = fold([b.title, b.authors, b.category, b.publisher, b.isbn, b.format, b.year].join(" "));
$("name").textContent = D.name;
document.title = D.name;
$("foot").textContent = "Made with Shelfwise " + D.version + " on " + D.generated + ". Read-only copy.";
const ONLINE = location.protocol.startsWith("http") && !!D.list;
if (ONLINE) $("save").hidden = false;
const cmp = {
  title: (a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base", numeric: true }),
  authors: (a, b) => (a.authors || "~").localeCompare(b.authors || "~", undefined, { sensitivity: "base" }) || cmp.title(a, b),
  year: (a, b) => (b.year || 0) - (a.year || 0) || cmp.title(a, b),
  category: (a, b) => (a.category || "~").localeCompare(b.category || "~", undefined, { sensitivity: "base" }) || cmp.title(a, b),
  format: (a, b) => a.format.localeCompare(b.format) || cmp.title(a, b),
};
function card(b) {
  const d = el("details", "book"), s = el("summary");
  s.append(el("div", "t", b.title));
  if (b.authors) s.append(el("div", "a", b.authors));
  const m = el("div", "m");
  if (b.category) m.append(el("span", "chip cat", b.category));
  for (const x of [b.year, b.format && b.format.toUpperCase(), size(b.size)]) if (x) m.append(el("span", "chip", x));
  s.append(m);
  d.append(s);
  const dl = el("dl");
  const row = (k, v) => { if (v) { dl.append(el("dt", null, k)); dl.append(v instanceof Node ? v : el("dd", null, v)); } };
  row("Publisher", b.publisher); row("ISBN", b.isbn); row("Language", b.language); row("Pages", b.pages);
  for (const w of b.where) {
    const dd = el("dd", w.missing ? "gone" : null, w.path);
    row(w.drive, dd);
  }
  d.append(dl);
  if (ONLINE && b.available) {
    const a = el("a", "dl", "Download ebook (" + b.format.toUpperCase() + (b.size ? ", " + size(b.size) : "") + ")");
    a.href = "f/" + encodeURIComponent(D.list) + "/" + b.sha256;
    a.setAttribute("download", "");
    d.append(a);
  } else if (ONLINE) {
    d.append(el("span", "na", "The ebook is on a drive that is not connected now."));
  }
  return d;
}
function render() {
  const words = fold($("q").value).split(/\\s+/).filter(Boolean);
  const shown = D.books.filter(b => words.every(w => b._k.includes(w))).sort(cmp[$("sort").value]);
  $("info").textContent = (shown.length === D.books.length ? "" : shown.length + " of ") + D.books.length + (D.books.length === 1 ? " book" : " books");
  const list = $("list");
  list.replaceChildren(...shown.map(card));
  if (!shown.length) list.append(el("p", "empty", "No books match."));
}
$("q").addEventListener("input", render);
$("sort").addEventListener("change", render);
render();
</script>
</body>
</html>
"""


# ------------------------------------------------------------------ home network share


def lan_addresses() -> list[str]:
    """IPv4 addresses of this computer on the local network, best first."""
    found: list[str] = []
    try:  # the address used to reach the network (no packet is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.254.254.254", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    private = [a for a in dict.fromkeys(found) if not a.startswith("127.")]
    return sorted(private, key=lambda a: not a.startswith(("192.168.", "10.", "172.")))


def qr_svg_data_uri(text: str) -> str | None:
    try:
        import segno
    except ImportError:  # pragma: no cover - dependency missing
        return None
    return segno.make(text, error="m").svg_data_uri(scale=6, border=2, dark="#1d2330", light="#ffffff")


class ShareServer:
    """A separate, read-only server on the home network for phones.

    It answers only GET requests under a random secret path, serves nothing but
    list pages, reads the catalog read-only and stops by itself after a while.
    The main Shelfwise server stays on this computer only.
    """

    def __init__(self, db_path, store: ListStore, port: int = 8790, minutes: int = 30):
        from .server import LocalHTTPServer

        self.db_path = db_path
        self.store = store
        self.secret = secrets.token_urlsafe(12)
        self.expires = time.time() + minutes * 60
        self.httpd = None
        for p in [port + i for i in range(20)] + [0]:
            try:
                self.httpd = LocalHTTPServer(("0.0.0.0", p), _share_handler(self))
                break
            except OSError:
                continue
        if self.httpd is None:
            raise OSError("no free port to share on the home network")
        self.port = self.httpd.server_address[1]
        self.ips = lan_addresses()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.timer = threading.Timer(minutes * 60, self.stop)
        self.timer.daemon = True
        self.timer.start()

    @property
    def running(self) -> bool:
        return self.httpd is not None and time.time() < self.expires

    def stop(self) -> None:
        httpd, self.httpd = self.httpd, None
        self.timer.cancel()
        if httpd is not None:
            threading.Thread(target=lambda: (httpd.shutdown(), httpd.server_close()), daemon=True).start()

    def url(self, list_id: str | None = None, ip: str | None = None) -> str:
        host = ip or (self.ips[0] if self.ips else "127.0.0.1")
        return f"http://{host}:{self.port}/s/{self.secret}/" + (f"{quote(list_id)}.html" if list_id else "")

    def status(self, list_id: str | None = None) -> dict:
        if not self.running:
            return {"running": False}
        url = self.url(list_id)
        return {"running": True, "url": url, "qr": qr_svg_data_uri(url), "port": self.port,
                "addresses": [self.url(list_id, ip) for ip in self.ips],
                "expires_in": int(self.expires - time.time())}

    def page(self, list_id: str) -> tuple[str, str]:
        item = self.store.get(list_id)
        conn = read_only(self.db_path)
        try:
            items, _ = books(conn, item["shas"])
        finally:
            conn.close()
        return render_html(item["name"], items, list_id=list_id), f"{slug(item['name'])}.html"

    def ebook(self, list_id: str, sha: str) -> tuple[Path, str, str] | None:
        """Only books of a list can be downloaded, and the file is only read."""
        if sha not in self.store.get(list_id)["shas"]:
            return None
        conn = read_only(self.db_path)
        try:
            return ebook_file(conn, sha)
        finally:
            conn.close()

    def index(self) -> str:
        links = "".join(
            f'<li><a href="{html.escape(x["id"])}.html">{html.escape(x["name"])}</a> '
            f'<span>{len(x["shas"])} books</span></li>' for x in self.store.all())
        return ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
                "<title>Shelfwise lists</title><style>body{font:17px system-ui,sans-serif;margin:20px}"
                "li{margin:10px 0}span{color:#888;font-size:14px}</style><h1>Shelfwise lists</h1>"
                f"<ul>{links or '<li>No lists yet.</li>'}</ul>")


def _share_handler(share: ShareServer):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"shelfwise-share/{__version__}"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, body: bytes, ctype: str = "text/plain; charset=utf-8", filename: str | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            prefix = f"/s/{share.secret}/"
            if not share.running or not secrets.compare_digest(url.path[:len(prefix)], prefix):
                return self._send(404, b"not found")
            rest = url.path[len(prefix):]
            if rest == "":
                return self._send(200, share.index().encode("utf-8"), "text/html; charset=utf-8")
            if rest.startswith("f/"):
                return self._file(*(unquote(rest[2:]).split("/", 1) + [""])[:2])
            if not rest.endswith(".html"):
                return self._send(404, b"not found")
            try:
                page, filename = share.page(rest[:-5])
            except ListError:
                return self._send(404, b"this list no longer exists")
            except sqlite3.Error as exc:
                return self._send(500, f"cannot read the catalog: {exc}".encode())
            download = parse_qs(url.query).get("download") == ["1"]
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8", filename if download else None)

        def _file(self, list_id: str, sha: str):
            try:
                found = share.ebook(list_id, sha)
            except ListError:
                found = None
            except (sqlite3.Error, OSError) as exc:
                return self._send(500, f"cannot read the ebook: {exc}".encode())
            if found is None:
                return self._send(404, b"this ebook is not reachable now (is its drive connected?)")
            path, filename, ctype = found
            try:
                f = open(path, "rb")  # read only; the file is never changed
            except OSError as exc:
                return self._send(500, f"cannot read the ebook: {exc}".encode())
            with f:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.send_header("Content-Disposition", content_disposition(filename))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    shutil.copyfileobj(f, self.wfile, 256 * 1024)
                except (ConnectionError, OSError):
                    pass  # the phone stopped the download

        def do_HEAD(self):
            self._send(405, b"")

        def do_POST(self):
            # read a small body before refusing: closing a connection with unread
            # data makes Windows abort it (WinError 10053) instead of answering
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if 0 < length <= 64 * 1024:
                self.rfile.read(length)
            else:
                self.close_connection = True
            self._send(405, b"")

        do_PUT = do_DELETE = do_POST

    return Handler
