#!/usr/bin/env bash
# Emit one line per new event in a factory run: commits, check results, room messages (grouped), errors.
# Usage: watch_run.sh <result repo> <checks dir> [seconds between polls]
REPO="$1"; CHECKS="$2"; EVERY="${3:-30}"
B="C:/Users/User/AppData/Local/Band/band.exe"
SEATS="lead builder-a builder-b reviewer optimizer"
STATE=$(mktemp -d)
IDLE_LIMIT="${4:-2700}"   # seconds without a commit or a room message before a stall warning
LAST_ACTIVITY=$(date +%s); WARNED=0
git -C "$REPO" log --all --format='%h %an: %s' 2>/dev/null | sort > "$STATE/commits"
ls -d "$CHECKS"/*/report.json 2>/dev/null > "$STATE/checks"
for s in $SEATS; do "$B" logs --as shuvo1728/$s 2>/dev/null | wc -l > "$STATE/$s.n"; done
while true; do
  git -C "$REPO" log --all --format='%h %an: %s' 2>/dev/null | sort > "$STATE/commits.new"
  comm -13 "$STATE/commits" "$STATE/commits.new" | sed 's/^/commit /' | cut -c1-160
  mv "$STATE/commits.new" "$STATE/commits"
  for r in "$CHECKS"/*/report.json; do
    [ -f "$r" ] || continue
    grep -qxF "$r" "$STATE/checks" && continue
    python -c "
import json,sys; d=json.load(open(sys.argv[1]))
sys.exit(0 if d.get('state') == 'completed' else 3)" "$r" 2>/dev/null || continue
    echo "$r" >> "$STATE/checks"
    python -c "
import json,sys; d=json.load(open(sys.argv[1]))
print('check', sys.argv[1].replace(chr(92),'/').split('/')[-2], '| claimed:', d.get('claimed_stage'), '| highest:', d.get('highest_contiguous'), '| stages:', d.get('stages'))" "$r" 2>/dev/null || echo "check $r (unreadable report)"
  done
  : > "$STATE/inbound"
  for s in $SEATS; do
    n0=$(cat "$STATE/$s.n"); "$B" logs --as shuvo1728/$s 2>/dev/null > "$STATE/$s.log"; n1=$(wc -l < "$STATE/$s.log")
    if [ "$n1" -gt "$n0" ]; then
      tail -n $((n1 - n0)) "$STATE/$s.log" > "$STATE/$s.new"
      grep -oE "inbound [0-9a-f-]{36} from shuvo1728/[a-z-]+" "$STATE/$s.new" | awk -v to="$s" '{print substr($2,1,8), $4, to}' >> "$STATE/inbound"
      grep -E "turn_failed|Error|error:|panic|crash" "$STATE/$s.new" | grep -v "remote activity" | sed -E "s/^[^ ]+ /$s ERROR: /" | cut -c1-200
    fi
    echo "$n1" > "$STATE/$s.n"
  done
  if [ -s "$STATE/inbound" ]; then
    awk '{k=$1" "$2; r[k]=(k in r)? r[k]","$3 : $3} END {for (k in r) {split(k,a," "); sub("shuvo1728/","",a[2]); print "msg " a[1] " " a[2] " -> " r[k]}}' "$STATE/inbound"
  fi
  if [ -s "$STATE/inbound" ] || [ -n "$(comm -13 "$STATE/commits.prev" "$STATE/commits" 2>/dev/null)" ]; then LAST_ACTIVITY=$(date +%s); WARNED=0; fi
  cp "$STATE/commits" "$STATE/commits.prev"
  IDLE=$(( $(date +%s) - LAST_ACTIVITY ))
  if [ "$IDLE" -ge "$IDLE_LIMIT" ] && [ "$WARNED" -eq 0 ]; then echo "STALL? no commit or room message for $((IDLE / 60)) min"; WARNED=1; fi
  sleep "$EVERY"
done
