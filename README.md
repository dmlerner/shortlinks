# d/ short links

Type `d/todo` or `d/piano` in a browser on any tailnet device (desktop, laptop, phone, tablet).
`d/` lists them all. Set up 2026-11-15.

Any prefix works (since 2026-11-20). An exact name wins. A prefix that only one name starts with
opens that link (`d/p` → piano, `d/t` → todo). A prefix that several names start with shows a list
of just those. If nothing matches, you get a 404 with the full list. Anything after the name is
passed through to the target (`d/todo/x?y=1` → `<todo url>/x?y=1`). Magic to-do uses that: `d/todo/buy milk` adds the task "buy milk", for Claude unless the app's Add box last sent with Add (todo ntes, fe5d; magic-todo README "Capture").

`d/chat` (or `d/c`) opens a new Magic to-do chat with Claude; `d/chat/<words>` opens it with the words in the box, not sent (todo hjee, 2026-11-27; magic-todo README "Chat from the address bar").

Aliases that point at the same target (`ha`, `homeassistant`) are not ambiguous: `d/h` opens Home Assistant (tailnet address, so it works away from home too).


## How it works

- `d` is a second Tailscale node that runs on the desktop, separate from the `desktop` node. It is a
  userspace `tailscaled` (snap binary, no TUN) running as alex, in the systemd user unit
  `tailscale-d.service`. Its state is in `~/.local/share/tailscale-d/` and its socket is
  `$XDG_RUNTIME_DIR/tailscale-d.sock`. Key expiry is off for it in the admin console.
- MagicDNS makes the bare name `d` resolve on every tailnet device. That node's `tailscale serve`
  (plain HTTP, port 80) proxies everything to `shortlinks.py` on `127.0.0.1:8380` (user unit
  `shortlinks.service`, stdlib Python in `venv/`). It sends a 302 redirect, or serves a local file
  such as `d/dash`.
- Links find themselves (since 2026-11-20, `discover.py`). Every page the desktop node exposes with
  `tailscale serve` is a link. The name comes from the handler path (`:8444/mealprep` → `mealprep`),
  or for a `/` handler from the systemd unit on the backend port (`magic-todo.service` → `magic-todo`).
  The title is the page's `<title>`, or else the unit's Description. Backends that answer with JSON
  rather than HTML (APIs such as castgroupsd) are left out. A backend that is restarting keeps last
  run's name and title.
- None of this slows requests. A background thread runs discovery (about 1 s) every 60 s, plus
  once within 5 s after any "not found", so a new service is reachable on the next reload. Requests
  only read the list in memory and the small `links.txt`, and take under 1 ms.
- Bare `/todo` can't work: browsers read a leading `/` as a search or a local file. A short host is
  as short as it gets.
- If Chrome searches for `d/todo` instead of opening it, type `http://d/todo` once. After that,
  Chrome's history treats `d/` as a site.

## Adding a link

Usually nothing: expose the service with `tailscale serve` and it's a link. `links.txt` holds only
the exceptions, and edits to it apply on the next request:
- `name  target  title`: an alias or a local file. It replaces a discovered link with the same name
  or one whose URL it points into, so `todo → :8445/` replaces `magic-todo` and `piano → :8446/tablet`
  replaces `piano-practice`. A target that starts with `http(s)://` is a redirect. Anything else is
  a local file served as is (`d/dash` serves `~/.local/share/activity-dashboard/site/index.html`).
- `-name`: hides a discovered link.

`venv/bin/python discover.py` prints what discovery finds right now.

The older `http://desktop/todo` and `http://desktop/piano` links still work (on the desktop itself too, since
2026-11-16: `/etc/hosts` maps `desktop` to its tailnet address 100.64.0.10 instead of 127.0.1.1). They are served by the
root `desktop` node from fixed pages in `/var/snap/tailscale/common/www/`, a copy the snap can read, and don't use prefixes.

## Commands

    ./install.sh                     # venv, tests, both units, serve config (safe to rerun)
    venv/bin/python -m unittest -q   # prefix-matching, discovery and merge tests
    venv/bin/python discover.py      # what discovery finds now
    systemctl --user status tailscale-d shortlinks
    journalctl --user -u shortlinks  # one line per request
    /snap/tailscale/current/bin/tailscale --socket=$XDG_RUNTIME_DIR/tailscale-d.sock serve status

A fresh machine: `install.sh` prints a login URL the first time. Open it, connect the device as `d`,
then turn off key expiry for `d` at login.tailscale.com/admin/machines.
