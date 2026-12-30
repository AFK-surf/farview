#!/bin/bash
# How the browser feels in a person's common flows, measured on the real client: the macOS app (out/pion-app, its
# whole Shell tree drawn offscreen with Metal at real speed) against a real host tab (out/pion-host --tab) on public
# sites. The app's own driver (FV_APP_UX, pion/cmd/app/ux_flows.pion) points at a link as laid out in the client,
# presses and releases it with the events the window feeds `ui`, and times each frame: the press's feedback, the
# loading state, the new address, the new page's first paint, the page usable; Cmd+click and middle click (a new
# tab, this page kept), the wheel turned while a page loads, Back and Forward through the shell's buttons, the
# pointer's shape over a link, and whether the link under the pointer is the one meant (hit-test offsets).
#
#   tools/ux_flows.sh [flow...]        flows: tests/ux_flows/<name>.txt (default: five listed below)
#   UX_VARIANTS="plain zoom sidebar"   window variants for the wikipedia flow (125% zoom; sidebar open)
#   UX_OUT=probe-out/ux                where timelines (<flow>-<variant>.jsonl), logs, frames and summary.{txt,json} go
#   record                             saves every drawn frame of one link click (probe-out/ux/record-plain/frames/)
#   UX_CHROME=0                        skip the Chrome baseline (tools/ux_chrome.mjs: the same flows in Chrome)
#
# Needs macOS (Metal) and built out/pion-host, out/pion-app. Network access to the sites. Exits non-zero only when
# a run could not be done (host, app or Chrome failed). Read summary.json for measurement completeness.
set -uo pipefail
die() { echo "error: $*" >&2; exit 2; }
[ -z "${UX_FLOWS:-}" ] || die "UX_FLOWS is not supported. Pass flow names as positional arguments to tools/ux_flows.sh."
[[ ${UX_VARIANTS:-} != *,* ]] || die "UX_VARIANTS must be space-separated, e.g. 'plain sidebar', without commas."
read -ra variants <<< "${UX_VARIANTS:-plain zoom sidebar}"
[ ${#variants[@]} -gt 0 ] || die "UX_VARIANTS is empty"
for v in "${variants[@]}"; do
  case $v in plain|zoom|sidebar) ;; *) die "unknown UX_VARIANTS entry: $v" ;; esac
done
flows=("$@")
[ $# -gt 0 ] || flows=(wikipedia mdn hn github github_search)
for f in "${flows[@]}"; do
  [[ $f =~ ^[a-zA-Z0-9_-]+$ && -f tests/ux_flows/$f.txt ]] || die "unknown flow: $f"
done

B=${FV_BIN_DIR:-$PWD/out}
O=${UX_OUT:-$PWD/probe-out/ux}
mkdir -p "$O" || exit 1
# Includes chrome-baseline.jsonl when reusing the directory for a run without Chrome.
rm -f -- "$O"/*-*.jsonl "$O/summary.json" || exit 1
: > "$O/all.jsonl" || exit 1
W=${UX_W:-1280}
H=${UX_H:-800}
port=${UX_PORT:-7610}
host_pid=""
cleanup() {
  if [ -n "$host_pid" ]; then
    kill "$host_pid" 2>/dev/null
    wait "$host_pid" 2>/dev/null
    host_pid=""
  fi
}
trap cleanup EXIT
expect=()
one() {
  local flow=$1 variant=$2
  local name=$flow-$variant
  local d=$O/$name
  expect+=(--expect "$flow/$variant")
  rm -rf "$d" && mkdir -p "$d/state" "$d/frames" || return 1
  local url; url=$(sed -n 's/^# start: //p' "tests/ux_flows/$flow.txt" | head -1)
  local script=$d/script.txt
  sed "s#FRAMES_DIR#$d/frames#g" "tests/ux_flows/$flow.txt" > "$script" || return 1
  for _ in $(seq 1 50); do nc -z 127.0.0.1 "$port" 2>/dev/null || break; sleep 0.2; done
  if [ "$flow" = bilibili ]; then
    local FV_LANG=${FV_LANG:-zh-CN}
    export FV_LANG
  fi
  FV_STATE_DIR=$d/state FV_NEW_TABS=${FV_NEW_TABS:-1} FV_VAULT_TEST_KEY=${FV_VAULT_TEST_KEY:-farview-ux-flows-vault-key} FV_TAB_SIZE=${W}x${H} FV_HOST_LOG=$d/host.log "$B/pion-host" --tab "$port" "$url" > "$d/host.out" 2>&1 &
  host_pid=$!
  if [ "$flow" = bilibili ]; then
    for _ in $(seq 1 150); do
      grep -q 'title ' "$d/host.log" 2>/dev/null && break
      kill -0 "$host_pid" 2>/dev/null || break
      sleep 0.1
    done
    if ! grep -q 'title ' "$d/host.log" 2>/dev/null; then
      echo "error: $name did not reach initial title within 15s (see $d/host.log)" >&2
      cleanup
      return 1
    fi
  else
    for _ in $(seq 1 100); do
      [ -s "$d/state/host.json" ] && break
      kill -0 "$host_pid" 2>/dev/null || break
      sleep 0.1
    done
    if [ ! -s "$d/state/host.json" ]; then
      echo "error: $name host did not start (see $d/host.out)" >&2
      cleanup
      return 1
    fi
  fi
  local env=(FV_APP_PORT="$port" FV_APP_UX="$script" FV_APP_SHOT="$d/last.png" FV_APP_W="$W" FV_APP_H="$H")
  if [ "${UX_TRACE:-0}" = 1 ]; then
    env+=(FV_TRACE_FILE="$d/trace.json")
  fi
  case $variant in
    zoom) env+=(FV_APP_ZOOM=1.25) ;;
    sidebar) env+=(FV_APP_SIDEBAR=1) ;;
  esac
  local t0; t0=$(date +%s)
  env "${env[@]}" perl -e 'alarm 300; exec @ARGV' "$B/pion-app" > "$d/app.out" 2>&1
  local rc=$?
  cleanup
  sed -n 's/^UX //p' "$d/app.out" | sed "s/^{/{\"flow\":\"$flow\",\"variant\":\"$variant\",/" > "$O/$name.jsonl" || return 1
  cat "$O/$name.jsonl" >> "$O/all.jsonl" || return 1
  echo "$name: rc=$rc $(( $(date +%s) - t0 ))s $(wc -l < "$O/$name.jsonl") events"
  port=$((port + 10))
  [ "$rc" -eq 0 ] && [ -s "$O/$name.jsonl" ]
}
failed=0
real=()
for f in "${flows[@]}"; do
  if [ "$f" = wikipedia ]; then
    for v in "${variants[@]}"; do one wikipedia "$v" || failed=1; done
  else
    one "$f" plain || failed=1
  fi
  [ "$f" = record ] || real+=("$f")
done
if [ "${UX_CHROME:-1}" = 1 ] && [ ${#real[@]} -gt 0 ]; then
  for f in "${real[@]}"; do expect+=(--expect "$f/chrome"); done
  NODE=$(command -v node || echo deps/.mm/n24/bin/node)
  baseline=$O/chrome-baseline.jsonl
  if ! "$NODE" tools/ux_chrome.mjs "${real[@]}" 2> "$O/chrome.err" | sed -n 's/^UX //p' > "$baseline" || [ ! -s "$baseline" ]; then
    echo "error: Chrome baseline failed or produced no events (see $O/chrome.err)" >&2
    failed=1
  fi
  cat "$baseline" >> "$O/all.jsonl" || failed=1
  echo "chrome: $(wc -l < "$baseline") events"
fi
python3 tools/ux_summary.py "$O/all.jsonl" --json "$O/summary.json" "${expect[@]}" | tee "$O/summary.txt" || failed=1
exit "$failed"
