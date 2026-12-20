#!/usr/bin/env bash
# Write usage.json for a factory run from the seats' Claude Code logs only.
# Usage: usage.sh <kickoff dir (WSL)> <workspace as the seats wrote it, e.g. /c/Users/User/df/final> <out (WSL path)>
# The seats' logs are copied to a scratch home first: scanning every ~/.claude folder over /mnt/c is slow and
# would also count sessions that only named the workspace without being seats.
set -euo pipefail
KIT="$1"; WS="$2"; OUT="$3"
HOME_COPY=$(mktemp -d)
mkdir -p "$HOME_COPY/projects"
for d in /mnt/c/Users/User/.claude-acc2/projects/C--Users-User-df-seats-*; do
  [ -d "$d" ] && cp -r "$d" "$HOME_COPY/projects/"
done
cd "$KIT"
/opt/df-venv/bin/python -m harness usage "$WS" --home "$HOME_COPY" --out "$OUT"
rm -rf "$HOME_COPY"
