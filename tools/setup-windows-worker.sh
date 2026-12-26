#!/usr/bin/env bash
# Run inside the chosen WSL2 Ubuntu 24.04 distribution, without sudo.
set -euo pipefail
umask 077
base="$HOME/.local/share/se-team-isolation"
here="$(cd "$(dirname "$0")" && pwd)"
test -x /usr/bin/python3.12
test -f /usr/lib/x86_64-linux-gnu/libseccomp.so.2 || { echo "Requires Ubuntu amd64 libseccomp2" >&2; exit 1; }
uv="$(command -v uv || echo "$HOME/.local/bin/uv")"
test -x "$uv" || { echo "Install uv inside WSL first" >&2; exit 1; }
mkdir -p "$base"
cd "$base"
if [[ ! -x usr/bin/bwrap ]]; then
    download="$(mktemp -d "$base/download.XXXXXXXX")"
    (cd "$download" && apt-get download bubblewrap)
    dpkg-deb -x "$download"/bubblewrap_*.deb "$base"
fi
if [[ ! -x venv/bin/python ]]; then
    "$uv" venv --python /usr/bin/python3.12 venv
fi
"$uv" pip install --python venv/bin/python -r "$here/windows-worker-requirements.txt"
usr/bin/bwrap --version
