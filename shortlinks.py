"""d/ short-link server: exact name, else unique prefix, else an index of the matches.

Serves on 127.0.0.1; the tailnet node `d` proxies http://d/ to it (install.sh).
Links come from two places:
- discovered: every page the desktop exposes with `tailscale serve` (discover.py). A background
  thread refreshes them every REFRESH seconds, and sooner after a miss; requests only read memory.
- links.txt beside this file (re-read on every request; it's tiny): aliases, local files, and
  `-name` lines that hide a discovered link. Its entries win.
"""
from __future__ import annotations

import html
import os
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import discover

LINKS_FILE = Path(__file__).resolve().parent / "links.txt"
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


def resolve(links: list[Link], key: str) -> list[Link]:
    """Exact name wins; otherwise every link whose name starts with key (case-insensitive)."""
    key = key.lower()
    exact = [l for l in links if l.name == key]
    if exact:
        return exact
    found = [l for l in links if l.name.startswith(key)]
    if len({l.target for l in found}) == 1:  # aliases of one target (ha, homeassistant) aren't ambiguous
        return found[:1]
    return found


def index_page(links: list[Link], heading: str, note: str = "") -> str:
    rows = "\n".join(
        f'<a href="/{html.escape(l.name)}"><b>d/{html.escape(l.name)}</b> {html.escape(l.title)}</a>'
        for l in sorted(links, key=lambda l: l.name)
    )
    note_html = f"<p>{html.escape(note)}</p>" if note else ""
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="light dark"><title>{html.escape(heading)}</title>
<style>body{{font:18px system-ui,sans-serif;margin:2em 16px}}a{{display:block;margin:.6em 0}}p{{opacity:.7}}</style>
<h1>{html.escape(heading)}</h1>{note_html}
{rows}
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        segs = [s for s in parts.path.split("/") if s]
        links = current_links()
        if not segs:
            return self._html(200, index_page(links, "d/"))
        key, rest = segs[0], "/".join(segs[1:])
        matches = resolve(links, key)
        if len(matches) == 1:
            return self._go(matches[0], rest, parts.query)
        if matches:
            return self._html(200, index_page(matches, f"d/{key}…"))
        DISCOVERED.poke()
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
