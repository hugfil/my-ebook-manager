"""The lists on phones and tablets: one page with every list, its covers and its books.

The page is reached in two ways:

* live, from this computer over the home network, at an address that stays the
  same, so that an icon on the phone's home screen always shows the lists as
  they are now (:class:`PhoneShare`);
* as one saved HTML file with everything inside, for when away from home.

Nothing goes through the internet or any other service. Devices only read: the
catalog is opened read-only and the ebook files are never touched.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import __version__, covers
from .lists import ListError, ListStore, books, content_disposition, ebook_file, lists_file, read_only

PORTS = range(8790, 8810)
FILE_COVER = (200, 300)  # covers inside the saved file: small, so that it can hold many
WINDOWS = sys.platform == "win32"
RETRY = 3  # seconds between tries when the port is still taken as Shelfwise starts
MAX_ABOUT = 2000  # characters of a book's description that are shown
SHELF = "My shelf"
WEB_DIR = Path(__file__).parent / "web"


# ------------------------------------------------------------------ what the book is about


def about(db_path: str | os.PathLike | None, sha: str) -> str:
    """The description inside the ebook file, as plain text; "" when it has none (or cannot be read now).

    The catalog does not keep it, so it is stored beside the covers' folder the
    first time, and is still there when the drive is not connected.
    """
    from .calibre import WITH_EXTRAS
    from .metadata import FORMATS, extract

    kept = lists_file(db_path).parent / "about" / "v1" / sha[:2] / f"{sha}.txt"
    try:
        return kept.read_text(encoding="utf-8")
    except OSError:
        pass
    conn = read_only(db_path)
    try:
        found = ebook_file(conn, sha)
    finally:
        conn.close()
    if found is None:
        return ""
    path = found[0]
    text = ""
    if FORMATS.get(path.suffix.lower()) in WITH_EXTRAS:
        text = plain_text(extract(path).description or "")[:MAX_ABOUT]
    tmp = kept.with_name(f"{sha}.{secrets.token_hex(4)}.part")
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, kept)
    except OSError:
        pass  # it is read from the book again next time
    return text


def plain_text(text: str) -> str:
    """Descriptions often hold HTML: keep the words and the paragraphs."""
    text = re.sub(r"(?i)<\s*(?:br|/p|/div|/li|/h\d)\s*/?>", "\n", text)
    text = html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text))
    return re.sub(r" *\n\s*", "\n\n", re.sub(r"[ \t\xa0]+", " ", text)).strip()


# ------------------------------------------------------------------ the page


def collect(db_path: str | os.PathLike | None, lists: list[dict]) -> dict:
    """The lists and their books, each book once."""
    shas = list(dict.fromkeys(s for x in lists for s in x["shas"]))
    conn = read_only(db_path)
    try:
        found, _ = books(conn, shas)
    finally:
        conn.close()
    for b in found:  # the library is where the book is kept: the places it came from do not matter then
        if kept := b.pop("library"):
            b["where"] = [{"drive": "Library folder", "path": kept, "missing": False}]
    order = {b["sha256"]: i for i, b in enumerate(found)}
    return {
        "lists": [{"id": x["id"], "name": x["name"], "shas": sorted((s for s in x["shas"] if s in order), key=order.get)}
                  for x in lists],
        "books": found, "version": __version__, "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def _page(name: str, data: dict, icons: str = "", cover_css: str = "", plain: str = "") -> bytes:
    text = json.dumps({"name": name, **data}, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    values = {"TITLE": html.escape(name), "DATA": text, "ICONS": icons, "COVERS": cover_css, "PLAIN": plain}
    page = (WEB_DIR / "phone.html").read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], page).encode("utf-8")


def saved_page(db_path: str | os.PathLike | None, lists: list[dict], name: str = SHELF) -> bytes:
    """One HTML file with the lists, covers and descriptions inside; it needs no network.

    The books are also there as plain HTML, because some viewers (such as the
    preview of the iPhone's Files app) do not run scripts.
    """
    data = collect(db_path, lists)
    css = []
    for i, b in enumerate(data["books"]):
        b["about"] = about(db_path, b["sha256"])
        try:
            jpeg = covers.cover(db_path, b["sha256"], connect=read_only)
        except covers.NotNow:
            jpeg = None
        b["cover"] = jpeg is not None
        if jpeg:
            small = base64.b64encode(covers.smaller(jpeg, FILE_COVER)).decode("ascii")
            css.append(f".c{i}{{background-image:url(data:image/jpeg;base64,{small})}}")
    return _page(name, {**data, "live": False}, cover_css="\n".join(css), plain=_plain(name, data))


def _plain(name: str, data: dict) -> str:
    esc = html.escape
    at = {b["sha256"]: i for i, b in enumerate(data["books"])}

    def book(i: int) -> str:
        b = data["books"][i]
        line = " · ".join(str(x) for x in (b["authors"], b["year"], b["format"].upper()) if x)
        facts = [("Category", b["category"].replace("/", " › ")), ("Publisher", b["publisher"]), ("Pages", b["pages"]),
                 ("ISBN", b["isbn"]), ("Language", b["language"]),
                 *((w["drive"], w["path"]) for w in b["where"] if not w["missing"])]
        rows = "".join(f"<dt>{esc(k)}</dt><dd>{esc(str(v))}</dd>" for k, v in facts if v)
        picture = f'<span class="cv pic c{i}"></span>' if b["cover"] else f'<span class="cv">{esc(b["title"][:1].upper())}</span>'
        return (f'<details><summary>{picture}<span><b>{esc(b["title"])}</b><br><span class="sub">{esc(line)}</span></span></summary>'
                f'<div class="about">{esc(b["about"])}</div><dl>{rows}</dl></details>')

    parts = [f'<h2>{esc(x["name"])}</h2>' + "".join(book(at[s]) for s in x["shas"]) for x in data["lists"]]
    return f'<div id="plain"><h1>{esc(name)}</h1><div class="sub">Saved copy of {data["generated"]}</div>{"".join(parts)}</div>'


# ------------------------------------------------------------------ home network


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


def lan_name() -> str | None:
    """This computer's name on the home network (mDNS), which stays when its number changes."""
    name = socket.gethostname().split(".")[0].lower()
    return f"{name}.local" if re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name) and name != "localhost" else None


def qr_svg_data_uri(text: str) -> str | None:
    try:
        import segno
    except ImportError:  # pragma: no cover - dependency missing
        return None
    return segno.make(text, error="m").svg_data_uri(scale=6, border=2, dark="#1d2330", light="#ffffff")


class PhoneShare:
    """A separate, read-only server on the home network for phones and tablets.

    It answers only GET requests under a random secret path and shows only the
    lists chosen for devices. Its port and secret are kept in ``phone.json``
    beside the catalog, so the address is the same every time Shelfwise runs.
    The main Shelfwise server stays on this computer only.
    """

    def __init__(self, db_path, store: ListStore):
        self.db_path = db_path
        self.store = store
        self.file = store.path.with_name("phone.json")
        self.httpd = None
        self.error: str | None = None
        self.lock = threading.RLock()
        self.closed = threading.Event()  # tells the retries of resume() to end

    # ---------------------------------------------------------------- settings

    def _load(self) -> dict:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            if re.fullmatch(r"[\w-]{16,}", data["secret"]) and 0 < int(data["port"]) < 65536:
                return {"on": bool(data.get("on")), "port": int(data["port"]), "secret": data["secret"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {}

    def _save(self, data: dict) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_name(self.file.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.file)

    # ---------------------------------------------------------------- on and off

    def start(self, fresh: bool = False) -> None:
        """Turn on, at the address used before; ``fresh`` makes a new one (the old one stops working)."""
        with self.lock:
            old = self._load()
            if self.httpd is not None and not fresh:
                return
            self._stop()
            self.error = None
            known = old.get("port") if not fresh else None
            httpd = None
            for port in [known] if known else PORTS:
                try:
                    httpd = self._listen(port, again=port == known)
                    break
                except OSError:
                    continue
            if httpd is None:
                self.error = (f"Port {known} is being used by another program, so your devices cannot connect. "
                              "Close that program and try again, or make a new address." if known
                              else "No free port was found on this computer.")
                if not fresh:
                    self._save({"port": PORTS[0], "secret": secrets.token_urlsafe(12), **old, "on": True})
                return
            secret = old["secret"] if old and not fresh else secrets.token_urlsafe(12)
            try:
                self._save({"on": True, "port": httpd.server_address[1], "secret": secret})
            except OSError:
                httpd.server_close()
                raise
            self.secret, self.httpd = secret, httpd
            threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def _listen(self, port: int, again: bool = False):
        """``again``: this port was ours the last time."""
        from .server import LocalHTTPServer

        class Server(LocalHTTPServer):
            request_queue_size = 64  # a page asks for many covers at once

        class Again(Server):
            def server_bind(self) -> None:
                super(LocalHTTPServer, self).server_bind()

        try:
            return Server(("0.0.0.0", port), _handler(self))
        except OSError:
            if not (again and WINDOWS):
                raise
        # Asking Windows for exclusive use fails for some minutes after a device was connected.
        # A plain bind does not wait for that, and still fails when a program is listening there.
        return Again(("0.0.0.0", port), _handler(self))

    def resume(self) -> None:
        """When Shelfwise starts: on again if it was left on."""
        if self._load().get("on"):
            self.start()
            if self.httpd is None:
                threading.Thread(target=self._keep_trying, args=(self.closed,), daemon=True).start()

    def _keep_trying(self, closed: threading.Event) -> None:
        """The port may be free again later: the program that has it can close."""
        while not closed.wait(RETRY):
            with self.lock:
                if closed.is_set() or self.httpd is not None or not self._load().get("on"):
                    return
                try:
                    self.start()
                except OSError:
                    return

    def turn_off(self) -> None:
        with self.lock:
            self.close()
            self.error = None
            data = self._load()
            if data:
                self._save({**data, "on": False})

    def close(self) -> None:
        """Stop answering, without changing whether it is on next time."""
        with self.lock:
            self.closed.set()
            self.closed = threading.Event()
            self._stop()

    def _stop(self) -> None:
        with self.lock:
            httpd, self.httpd = self.httpd, None
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()

    def base(self, host: str) -> str:
        return f"http://{host}:{self.httpd.server_address[1]}/s/{self.secret}/"

    def status(self) -> dict:
        with self.lock:
            if self.httpd is None:
                return {"on": bool(self._load().get("on")), "running": False, "error": self.error}
            hosts = lan_addresses()
            url = self.base(hosts[0] if hosts else "127.0.0.1")
            name = lan_name()
            return {"on": True, "running": True, "error": None, "url": url, "qr": qr_svg_data_uri(url),
                    "others": [self.base(h) for h in ([name] if name else []) + hosts[1:]]}

    # ---------------------------------------------------------------- what devices can read

    def data(self) -> dict:
        name = lan_name()
        return {**collect(self.db_path, self.store.on_phone()), "live": True, "named": self.base(name) if name else None}

    def shown(self, sha: str) -> bool:
        return any(sha in x["shas"] for x in self.store.on_phone())

    def ebook(self, sha: str) -> tuple[Path, str, str] | None:
        conn = read_only(self.db_path)
        try:
            return ebook_file(conn, sha)
        finally:
            conn.close()


ICONS = '<link rel="icon" type="image/png" href="icon.png">\n<link rel="apple-touch-icon" href="icon.png">'


def _handler(share: PhoneShare):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"shelfwise-share/{__version__}"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
                  filename: str | None = None, cache: str = "no-store", **headers: str):
            name = lan_name()
            named = f" http://{name}:{self.server.server_address[1]}" if name else ""
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             f"img-src 'self' data:; connect-src 'self'{named}")
            if filename:
                self.send_header("Content-Disposition", content_disposition(filename))
            for k, v in headers.items():
                self.send_header(k.replace("_", "-"), v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            prefix = f"/s/{share.secret}/"
            if not secrets.compare_digest(path[:len(prefix)].encode(), prefix.encode()):
                return self._send(404, b"not found")
            try:
                self._answer(unquote(path[len(prefix):]))
            except ConnectionError:
                pass  # the device stopped listening
            except ListError as exc:
                self._send(500, str(exc).encode("utf-8"))
            except (sqlite3.Error, OSError) as exc:
                self._send(500, f"cannot read the books now: {exc}".encode("utf-8"))

        def _answer(self, rest: str):
            page = "text/html; charset=utf-8"
            if rest == "":
                return self._send(200, _page(SHELF, share.data(), ICONS), page)
            if rest == "data.json":
                return self._json({"name": SHELF, **share.data()})
            if rest == "Shelfwise.html":
                return self._send(200, saved_page(share.db_path, share.store.on_phone()), page, rest)
            if rest == "icon.png":
                return self._send(200, (WEB_DIR / "icon-192.png").read_bytes(), "image/png", cache="max-age=86400")
            if rest == "ping":  # asked from the page when it was opened by number: does the name work too?
                return self._send(200, b"ok", Access_Control_Allow_Origin="*")
            kind, _, sha = rest.partition("/")
            sha = sha.split(".")[0]
            if kind not in ("c", "i", "f") or not re.fullmatch(r"[0-9a-f]{64}", sha) or not share.shown(sha):
                return self._send(404, b"not found")
            if kind == "i":
                return self._json({"about": about(share.db_path, sha)})
            if kind == "f":
                return self._file(sha)
            try:
                jpeg = covers.cover(share.db_path, sha, connect=read_only)
            except covers.NotNow:
                jpeg = None
            if jpeg is None:
                return self._send(404, b"no cover")
            self._send(200, jpeg, "image/jpeg", cache="private, max-age=604800")

        def _json(self, data: dict):
            self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _file(self, sha: str):
            found = share.ebook(sha)
            if found is None:
                return self._send(404, b"this ebook is not reachable now (is its drive connected?)")
            path, filename, ctype = found
            with open(path, "rb") as f:  # read only; the file is never changed
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.send_header("Content-Disposition", content_disposition(filename))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    shutil.copyfileobj(f, self.wfile, 256 * 1024)
                except OSError:
                    self.close_connection = True  # the device stopped the download, or the drive went away

        def do_HEAD(self):
            self._send(405)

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
            self._send(405)

        do_PUT = do_DELETE = do_POST

    return Handler
