#!/usr/bin/env bash
# Install/refresh the d/ short links. Safe to rerun.
# - tailscale-d.service: a second tailscale node, named d, in userspace as this user.
# - shortlinks.service: shortlinks.py on 127.0.0.1:8380. Its links are whatever the desktop node
#   exposes with `tailscale serve` (discover.py, refreshed in the background) plus links.txt;
#   a name resolves by exact match, else unique prefix, else an index of the matches.
# d proxies http://d/ to the server. First run on a fresh machine: `ts up` prints a login URL to
# open once (then disable key expiry for d in the admin console). README.md has the rest.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
port=8380
ts() { /snap/tailscale/current/bin/tailscale --socket="$XDG_RUNTIME_DIR/tailscale-d.sock" "$@"; }

# Stdlib only, but always a venv (the unit runs venv/bin/python).
[ -x "$here/venv/bin/python" ] || python3 -m venv "$here/venv"
"$here/venv/bin/python" -m unittest discover -s "$here" -p 'test_*.py' -q

mkdir -p ~/.config/systemd/user ~/.local/share/tailscale-d ~/.local/bin
ln -sfn "$here/dlink" ~/.local/bin/dlink  # dlink PATH -> http://d/files/... (README "Files")
command cp -f "$here/systemd/tailscale-d.service" "$here/systemd/shortlinks.service" ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable tailscale-d.service shortlinks.service
systemctl --user restart tailscale-d.service shortlinks.service
for _ in $(seq 20); do ts status >/dev/null 2>&1 && break; sleep 1; done

ts status >/dev/null 2>&1 || ts up --hostname=d --accept-dns=false

ts serve reset
ts serve --bg --http=80 "http://127.0.0.1:$port"
ts serve --bg --https=443 "http://127.0.0.1:$port"
ts serve status
