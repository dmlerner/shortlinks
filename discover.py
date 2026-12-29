"""Find d/ links on their own: whatever the desktop node exposes with `tailscale serve`.

Runs off the request path (a background thread in shortlinks.py), so it may take a few seconds.
Each Proxy handler of the root `desktop` node's serve config becomes a link:
- name: the handler's path (`/mealprep` -> mealprep), or for a `/` handler the systemd unit
  listening on the backend port (`magic-todo.service` -> magic-todo);
- title: the page's <title>, else the unit's Description, else the name;
- dropped if the backend answers with something other than HTML (a JSON API). A backend that
  doesn't answer (restarting) stays, with the title it had last time.
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

TAILSCALE = "/snap/bin/tailscale"


@dataclass(frozen=True)
class Exposed:
    name: str  # proposed link name
    url: str  # tailnet URL people open
    backend: str  # local URL the handler proxies to
    unit: str  # systemd unit on the backend port, or ""


def exposed_from_serve(serve: dict, port_units: dict[int, str]) -> list[Exposed]:
    """Pure: the serve-status JSON plus {backend port: unit} -> one Exposed per Proxy handler."""
    tcp = serve.get("TCP") or {}
    out: dict[str, Exposed] = {}
    for hostport, web in sorted((serve.get("Web") or {}).items()):
        host, _, port = hostport.rpartition(":")
        https = bool((tcp.get(port) or {}).get("HTTPS"))
        scheme = "https" if https else "http"
        origin = f"{scheme}://{host}" + ("" if port == ("443" if https else "80") else f":{port}")
        for path, handler in sorted((web.get("Handlers") or {}).items()):
            backend = handler.get("Proxy")
            if not backend:
                continue  # static Path handlers are the old fixed desktop/todo pages
            unit = port_units.get(urlsplit(backend).port or 80, "")
            seg = path.strip("/").rsplit("/", 1)[-1]
            name = (seg or unit.removesuffix(".service") or f"port{port}").lower()
            if name in out:
                name = f"{name}-{port}"
            # Trailing slash: tailscale serves /x and /x/ alike, but at /x a page's relative
            # URLs (data.js, api/...) resolve against the root and 404 (todo 1njf).
            out[name] = Exposed(name, origin + path.rstrip("/") + "/", backend, unit)
    return list(out.values())


def port_units() -> dict[int, str]:
    """{listening TCP port: systemd unit} for this user's processes (ss shows only our pids)."""
    res = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=5)
    units: dict[int, str] = {}
    for line in res.stdout.splitlines():
        cols = line.split()
        m = re.search(r"pid=(\d+)", line)
        if len(cols) < 4 or not m:
            continue
        try:
            port = int(cols[3].rpartition(":")[2])
            cgroup = Path(f"/proc/{m.group(1)}/cgroup").read_text()
        except (ValueError, OSError):
            continue
        found = re.findall(r"([^/\s]+\.service)", cgroup)
        if found:
            units[port] = found[-1]
    return units


def unit_title(unit: str) -> str:
    """A unit's Description, shortened: 'mealprep: phone cook view (...) on 127...' -> 'phone cook view'."""
    if not unit:
        return ""
    res = subprocess.run(["systemctl", "--user", "show", "-p", "Description", "--value", unit],
                         capture_output=True, text=True, timeout=5)
    desc = res.stdout.strip()
    desc = re.sub(r"^[\w.-]+:\s+", "", desc)
    return re.split(r"\s+\(| on 127\.| on port ", desc)[0].strip()


NOT_HTML = object()


def page_title(backend: str):
    """The backend page's <title> ('' if it has none), NOT_HTML for an API, None if it didn't answer."""
    try:
        with urllib.request.urlopen(backend, timeout=2) as r:
            ctype, body = r.headers.get("Content-Type", ""), r.read(65536)
    except urllib.error.HTTPError as e:
        ctype, body = e.headers.get("Content-Type", ""), e.read(65536)
    except Exception:
        return None
    if "html" not in ctype:
        return NOT_HTML
    m = re.search(r"<title[^>]*>([^<]*)", body.decode("utf-8", "replace"), re.I)
    title = html.unescape(m.group(1)).strip() if m else ""
    return "" if title.lower().startswith("directory listing") else title


def discover(last: dict[str, tuple[str, str]] | None = None) -> list[tuple[str, str, str]]:
    """(name, url, title) for every page the desktop exposes on the tailnet.

    last: {url: (name, title)} from the previous run. While a backend is down (restarting) its
    unit can't be seen on the port, so its link keeps last run's name and title."""
    last = last or {}
    res = subprocess.run([TAILSCALE, "serve", "status", "--json"], capture_output=True, text=True, timeout=10)
    serve = json.loads(res.stdout or "{}")
    links = []
    for e in exposed_from_serve(serve, port_units()):
        title = page_title(e.backend)
        if title is NOT_HTML:
            continue
        if title is None and e.url in last:
            links.append((last[e.url][0], e.url, last[e.url][1]))
            continue
        links.append((e.name, e.url, title or unit_title(e.unit) or e.name))
    return links


if __name__ == "__main__":
    for name, url, title in discover():
        print(f"{name:20} {url:50} {title}")
