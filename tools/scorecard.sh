#!/bin/bash
# tools/scorecard.sh [--ux [flow ...]] [--sp3] [--flows] [--wpt] [--all] [--no-chrome]
#                    [--out DIR] [--dry-run [--skip-idle-check]]
# Defaults to all four. Use prebuilt out/ binaries from this checkout. For WPT, start
# tools/wpt-serve.sh first and set WPT_SUMMARY, WPT_DIRS (space separated), optionally
# WPT_COMPARE. --no-chrome disables live Chrome, not the saved WPT reference data.
set -euo pipefail
source tools/deps.env
die() { echo "scorecard: $2" >&2; exit "$1"; }
all="ux sp3 flows wpt"
selected="" chrome=1 dry=0 skip=0 out=probe-out/scorecard
ux=()
while [ $# -gt 0 ]; do
  case $1 in
    --all) selected=$all ;;
    --ux|--sp3|--flows|--wpt) selected="$selected ${1#--}"
      if [ "$1" = --ux ]; then
        while [ $# -gt 1 ] && [[ $2 != -* ]]; do ux+=("$2"); shift; done
      fi ;;
    --no-chrome) chrome=0 ;;
    --dry-run) dry=1 ;;
    --skip-idle-check) skip=1 ;;
    --out) [ -n "${2:-}" ] || die 2 "--out needs a directory"; out=$2; shift ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) die 2 "unknown option $1" ;;
  esac
  shift
done
selected=${selected:-$all}
load=$(python3 -c 'import os; print(os.getloadavg()[0])')
if [ "$skip" = 1 ]; then
  [ "$dry" = 1 ] || die 2 "--skip-idle-check is for dry runs only"
else
  lock=/tmp/fv-scorecard.lock
  mkdir "$lock" 2>/dev/null || die 75 "cannot acquire $lock (another scorecard may be running)"
  trap 'rmdir "$lock"' EXIT
  trap 'exit 1' HUP INT TERM
  if pids=$(pgrep -x 'pion-wpt|pion-app|pion-host'); then
    die 75 "busy: running Farview process(es) $pids"
  elif [ "$?" != 1 ]; then die 75 "cannot check running processes"; fi
  max=10.0; [ "$(uname -s)" != Darwin ] || max=8.0
  max=${SCORECARD_MAX_LOAD:-$max}
  awk -v n="$load" -v m="$max" 'BEGIN { exit !(n < m+0) }' || die 75 "busy: load_1m=$load (limit $max)"
fi

[[ $PION_REV =~ ^[0-9a-f]{40}$ ]] || die 2 "invalid PION_REV in tools/deps.env"
if [ "$dry" = 0 ] || [ -n "${PIONC:-}" ]; then
  if [ -z "${PIONC:-}" ]; then
    for pc in "$HOME/.cache/pion-toolchain-$PION_REV"/{bin/,}pionc "$HOME/.cache/pion-toolchain/$PION_REV"/{bin/,}pionc \
              pionc .pion/out/pionc2 "$HOME/.pion/bin/pionc"; do
      command -v "$pc" >/dev/null && PIONC=$pc && break
    done
  fi
  [ -n "${PIONC:-}" ] || die 2 "set PIONC to a compiler at $PION_REV"
  rev=$("$PIONC" --version --json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("git_rev",""))') || die 2 "cannot verify PIONC=$PIONC"
  [ "$rev" = "$PION_REV" ] || die 2 "PIONC git_rev=$rev, expected $PION_REV"
  export PIONC
fi

sha=$(git rev-parse HEAD)
short=$(git rev-parse --short HEAD)
mkdir -p "$out"
logs=$(mktemp -d "$out/$short.XXXXXX")
run() {
  case $1 in
    ux) UX_OUT="$logs/ux" UX_CHROME=$chrome bash tools/ux_flows.sh ${ux[@]+"${ux[@]}"} ;;
    sp3) FV_ONLY=$((1-chrome)) bash tools/sp3.sh ;;
    flows) bash tools/flows.sh ;;
    wpt)
      [ -n "${WPT_SUMMARY:-}" ] && [ -n "${WPT_DIRS:-}" ] || { echo "set WPT_SUMMARY and WPT_DIRS"; return 2; }
      if [ -z "${FV_WPT_BASE:-}" ]; then export FV_WPT_BASE=http://web-platform.test:8000 FV_CONNECT_TO=::127.0.0.1:; fi
      read -ra dirs <<< "$WPT_DIRS"
      python3 tools/wpt.py ${WPT_COMPARE:+--compare "$WPT_COMPARE"} "$WPT_SUMMARY" "$logs/wpt.json" "${dirs[@]}" ;;
  esac
}
results=()
for p in $all; do
  status=skipped
  if [[ " $selected " == *" $p "* ]]; then
    if [ "$dry" = 1 ]; then status=dry-run
    elif run "$p" >"$logs/$p.log" 2>&1; then status=ok
    else status=failed; fi
  fi
  results+=("$p=$status")
done
python3 - "$out" "$logs" "$sha" "$short" "$PION_REV" "$load" "$chrome" "$dry" "${results[@]}" <<'PY'
import json, re, socket, sys
from pathlib import Path
out, logs, sha, short, rev, load, chrome, dry, *results = sys.argv[1:]
pillars = {}
for name, status in (s.split("=") for s in results):
    log = Path(logs) / (name + ".log")
    if status == "ok":
        try:
            if name == "ux":
                valid = json.loads((log.parent / "ux/summary.json").read_text())["complete"] is True
            elif name == "flows":
                counts = re.search(r"^(\d+) of (\d+) flows passed\s*\Z", log.read_text(), re.M)
                valid = counts and int(counts[1]) > 0 and counts[1] == counts[2]
            elif name == "wpt":
                rows = json.loads(log.with_suffix(".json").read_text())
                valid = rows and all(total > 0 for path, reference, passed, total in rows)
            else:
                valid = log.stat().st_size > 0
        except (OSError, ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            status = "incomplete"
    pillars[name] = {"status": status, "log": str(log) if log.exists() else None}
complete = all(p["status"] in ("ok", "skipped") for p in pillars.values())
card = dict(git_sha=sha, pion_rev=rev, hostname=socket.gethostname(), load_1m=float(load),
            chrome_enabled=chrome == "1", dry_run=dry == "1", complete=complete, pillars=pillars)
path = Path(out) / f"scorecard-{short}.json"
path.write_text(json.dumps(card, indent=2) + "\n")
print(f"| `{short}` | {card['hostname']} | {float(load):.2f} | Chrome {'on' if chrome == '1' else 'off'} | " +
      " | ".join(f"{k} {p['status']}" for k, p in pillars.items()) + f" | `{path}` |")
sys.exit(0 if complete or dry == "1" else 1)
PY
