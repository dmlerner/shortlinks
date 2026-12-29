"""d/ short-link server: exact name, else unique prefix, else an index of the matches,
else a close typo (d/tood -> todo), else a 404 with every link.

Serves on 127.0.0.1; the tailnet node `d` proxies http://d/ to it (install.sh).
Links come from two places:
- discovered: every page the desktop exposes with `tailscale serve` (discover.py). A background
  thread refreshes them every REFRESH seconds, and sooner after a miss; requests only read memory.
- links.txt beside this file (re-read on every request; it's tiny): aliases, local files, and
  `-name` lines that hide a discovered link. Its entries win.
"""
from __future__ import annotations

import fnmatch
import html
import mimetypes
import os
import shutil
import re
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import discover

LINKS_FILE = Path(__file__).resolve().parent / "links.txt"
# d/files/<path under life/>: any file in the Drive mirror's life/ folder, so a path Claude names
# is a link Alex can click on any tailnet device (todo mm9p, 2026-12-16).
FILES = "files"
LIFE = Path(os.environ.get("SHORTLINKS_LIFE", "~/Drive/life")).expanduser()
REFRESH = 60  # seconds between discoveries
MIN_GAP = 5  # a miss can trigger an early one, at most this often


@dataclass(frozen=True)
class Link:
    name: str
    target: str
    title: str

    @property
    def is_url(self) -> bool:
        return self.target.startswith(("http://", "https://"))


def parse_links(text: str) -> list[Link]:
    return parse_overrides(text)[0]


def parse_overrides(text: str) -> tuple[list[Link], set[str]]:
    """links.txt -> (links, names to hide). A line `-name` hides a discovered link."""
    links, hidden = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):
            hidden.add(line[1:].strip().lower())
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        name, target = parts[0].lower(), parts[1]
        links.append(Link(name, target, parts[2] if len(parts) > 2 else name))
    return links, hidden


def _covers(target: str, url: str) -> bool:
    """An override pointing at url, or somewhere inside it, stands in for that discovered link."""
    url = url.rstrip("/")
    return target.rstrip("/") == url or target.startswith(url + "/")


def merge(found: list[Link], overrides: list[Link], hidden: set[str]) -> list[Link]:
    """Overrides plus every discovered link they don't name, point into, or hide."""
    names = {l.name for l in overrides}
    keep = [f for f in found
            if f.name not in names and f.name not in hidden
            and not any(o.is_url and _covers(o.target, f.target) for o in overrides)]
    return overrides + keep


class Discovered:
    """The discovered links, refreshed off the request path."""

    def __init__(self) -> None:
        self.links: list[Link] = []
        self._wake = threading.Event()
        self._last_run = 0.0

    def refresh(self) -> None:
        self._last_run = time.monotonic()
        try:
            last = {l.target: (l.name, l.title) for l in self.links}
            self.links = [Link(*t) for t in discover.discover(last)]  # one atomic swap
        except Exception as e:  # keep serving the last good list
            sys.stderr.write(f"discovery failed: {e!r}\n")

    def poke(self) -> None:
        """Ask for an early refresh (a name wasn't found: maybe a new service). Never blocks."""
        self._wake.set()

    def run(self) -> None:
        while True:
            self._wake.wait(REFRESH)
            self._wake.clear()
            time.sleep(max(0.0, self._last_run + MIN_GAP - time.monotonic()))
            self.refresh()


DISCOVERED = Discovered()


def current_links() -> list[Link]:
    try:
        overrides, hidden = parse_overrides(LINKS_FILE.read_text())
    except OSError:
        overrides, hidden = [], set()
    return merge(DISCOVERED.links, overrides, hidden)


def _one_target(found: list[Link]) -> list[Link]:
    """Aliases of one target (ha, homeassistant) aren't ambiguous: keep one."""
    return found[:1] if len({l.target for l in found}) == 1 else found


def words(link: Link) -> set[str]:
    """The words of a link's name and title: hdd-temps / 'HDD temperatures (Grafana)' ->
    hdd, temps, temperatures, grafana."""
    return {w for w in re.split(r"[^a-z0-9]+", f"{link.name} {link.title}".lower()) if len(w) > 1}


def resolve(links: list[Link], key: str) -> list[Link]:
    """Exact name; else names that start with key; else (3+ letters) links with a word that does
    (d/temps -> hdd, d/grafana -> the Grafana links). Case-insensitive."""
    key = key.lower()
    exact = [l for l in links if l.name == key]
    if exact:
        return exact
    found = [l for l in links if l.name.startswith(key)]
    if found:
        return _one_target(found)
    if len(key) < 3:
        return []
    return _one_target([l for l in links if any(w.startswith(key) for w in words(l))])


def _osa(a: str, b: str) -> int:
    """Edit distance counting a swap of two neighbouring letters as one edit (tood -> todo)."""
    d = [[i + j if not i * j else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def typo_distance(key: str, name: str) -> int:
    """How far key is from being name or a prefix of it (piaon -> piano 1)."""
    return min(_osa(key, name[:k]) for k in range(max(1, len(key) - 1), len(key) + 2))


def fuzzy(links: list[Link], key: str) -> list[Link]:
    """For a key nothing starts with: the links it is a typo of (1 edit, 2 from 6 letters on),
    by name, else by a word of the name or title (d/tmeps -> hdd-temps).

    One target -> one link (the caller redirects); several equally close -> all of them."""
    key = key.lower()
    if len(key) < 3:  # one edit on two letters matches half the list
        return []
    allowed = 1 if len(key) < 6 else 2
    for by_words in (False, True):  # a typo of a name first, then of a word in a name or title
        scored = [(min(typo_distance(key, w) for w in words(l)) if by_words else typo_distance(key, l.name), l)
                  for l in links if not by_words or words(l)]
        best = min((d for d, _ in scored), default=allowed + 1)
        if best <= allowed:
            found = [l for d, l in scored if d == best]
            return _one_target(found)
    return []


def index_page(links: list[Link], heading: str, note: str = "") -> str:
    def row(l: Link) -> str:
        return f'<a href="/{html.escape(l.name)}"><b>d/{html.escape(l.name)}</b> {html.escape(l.title)}</a>'
    rows = "\n".join(row(l) for l in sorted(links, key=lambda l: l.name))
    note_html = f"<p>{html.escape(note)}</p>" if note else ""
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="light dark"><title>{html.escape(heading)}</title>
<style>body{{font:18px system-ui,sans-serif;margin:2em 16px}}a{{display:block;margin:.6em 0}}p{{opacity:.7}}</style>
<h1>{html.escape(heading)}</h1>{note_html}
{rows}
"""


# Paths d/files never serves (security audit A1, SECA-gqr1cz, 2026-12-16): tokens, cookies, keys
# and session files that sit in the Drive mirror. Any segment starting with "." is refused too.
SECRET_DIRS = ("devtools/credentials", "private/accounting/data/bankfeed")
SECRET_NAMES = ("*.pickle", "*token*", "credentials*.json", "client_secret*", "*.env", "cookies*",
                "*cookies*.txt", "*payload*.json", "mfa_*.json", "secrets*.yaml", "*.unf", "*.unifi",
                "*.pem", "*.key", "id_rsa*", "id_ed25519*")


def is_secret(rel: str) -> bool:
    """True if `rel` (relative to life/, already resolved) names a secret-looking path."""
    parts = [s for s in rel.split("/") if s]
    if any(s.startswith(".") for s in parts):
        return True
    low = "/".join(parts).lower()
    if any(low == d or low.startswith(d + "/") for d in SECRET_DIRS):
        return True
    return any(fnmatch.fnmatch(s.lower(), pat) for s in parts for pat in SECRET_NAMES)


def life_file(rel: str, life: Path = LIFE) -> Path | None:
    """The file or folder `rel` (URL-decoded, relative to life/) names, or None if it doesn't exist,
    resolves (via .. or a symlink) outside life/, or is a secret (is_secret, on both the asked-for
    and the resolved path)."""
    root = life.resolve()
    asked = unquote(rel).lstrip("/")
    p = (root / asked).resolve()
    if p != root and root not in p.parents:
        return None
    if is_secret(asked) or (p != root and is_secret(str(p.relative_to(root)))):
        return None
    return p if p.exists() else None


def file_url(path: str | Path, life: Path = LIFE) -> str:
    """https://d.example.ts.net/files/... for a path under life/ (absolute, ~/..., or `life/...`)."""
    s = str(path)
    if s.startswith(life.name + "/"):
        s = str(life.parent / s)
    rel = Path(os.path.expanduser(s)).resolve().relative_to(life.resolve())
    return f"https://d.example.ts.net/{FILES}/" + quote(str(rel))


def folder_page(p: Path, rel: str) -> str:
    rows = []
    for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
        if is_secret(c.name):
            continue
        name = c.name + ("/" if c.is_dir() else "")
        rows.append(f'<a href="/{FILES}/{quote((rel.strip("/") + "/" if rel.strip("/") else "") + name)}">{html.escape(name)}</a>')
    title = f"life/{rel.strip('/')}"
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="light dark"><title>{html.escape(title)}</title>
<style>body{{font:18px system-ui,sans-serif;margin:2em 16px}}a{{display:block;margin:.4em 0}}</style>
<h1>{html.escape(title)}</h1>
""" + "\n".join(rows)


def split_path(path: str) -> tuple[str, str]:
    """'/todo/see%20https://host/x' -> ('todo', 'see%20https://host/x'). The rest is passed through as
    sent: empty segments too, so a pasted 'https://' keeps both slashes (magic-todo todo kctb)."""
    key, _, rest = path.lstrip("/").partition("/")
    return key, rest.lstrip("/")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        segs = [s for s in parts.path.split("/") if s]
        if segs and segs[0] == FILES:
            return self._file("/".join(segs[1:]))
        links = current_links()
        if not segs:
            return self._html(200, index_page(links, "d/"))
        key, rest = split_path(parts.path)
        matches = resolve(links, key)
        if len(matches) == 1:
            return self._go(matches[0], rest, parts.query)
        if matches:
            return self._html(200, index_page(matches, f"d/{key}…"))
        DISCOVERED.poke()  # maybe a new service with this very name: look again soon
        close = fuzzy(links, key)
        if len(close) == 1:
            return self._go(close[0], rest, parts.query)
        if close:
            return self._html(200, index_page(close, f"d/{key}: did you mean"))
        return self._html(404, index_page(links, "d/", f"Nothing starts with “{key}”. "
                                          "If you just added it, reload in a few seconds."))

    def _go(self, link: Link, rest: str, query: str) -> None:
        if not link.is_url:
            path = Path(os.path.expanduser(link.target))
            try:
                body = path.read_bytes()
            except OSError:
                return self._html(502, f"<p>d/{html.escape(link.name)}: can't read {html.escape(str(path))}</p>")
            return self._send(200, body, "text/html; charset=utf-8")
        url = link.target
        if rest:
            url = url.rstrip("/") + "/" + rest
        if query:
            url += ("&" if "?" in url else "?") + query
        self.send_response(302)  # not 301: browsers would cache it past a links.txt edit
        self.send_header("Location", url)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _file(self, rel: str) -> None:
        p = life_file(rel)
        if p is None:
            return self._html(404, f"<p>No such file under life/: {html.escape(unquote(rel))}</p>")
        if p.is_dir():
            return self._html(200, folder_page(p, unquote(rel)))
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or p.suffix.lower() in (".md", ".markdown", ".txt", ".csv", ".log", ".py", ".json", ".yaml", ".yml"):
            ctype = ("text/plain" if not ctype.startswith("text/html") else ctype) + "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(p.stat().st_size))
        self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(p.name))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with p.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def _html(self, code: int, page: str) -> None:
        self._send(code, page.encode(), "text/html; charset=utf-8")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:  # journald gets stderr; keep it to one short line
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8380
    DISCOVERED.refresh()  # once before serving, so the first request has the full list
    threading.Thread(target=DISCOVERED.run, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
