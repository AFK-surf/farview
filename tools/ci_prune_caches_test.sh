#!/bin/sh
# Self-test of tools/ci_prune_caches.sh against a fake `gh` (runs on any OS, no network):
#   1. 5 entries listed out of order, keep 2   -> deletes the 3 oldest by created_at, never the 2 newest
#   2. as many entries as keep                 -> no DELETE
#   3. a key outside the prefix in the listing -> not counted, not deleted
#   4. GITHUB_REF of a pull request            -> lists, prints "would delete", sends no DELETE
#   5. PRUNE_DRY_RUN=1 on main                 -> no DELETE
#   6. fewer than 4 s left before the deadline -> no `gh` call at all
#   7. listing fails / hangs                   -> exit 0, next prefix still pruned; a hang is cut at the call cap
#   8. a DELETE fails                          -> exit 0, the other deletes still sent
#   9. keep 0, a too-short prefix, bad args    -> exit 0, nothing deleted
set -eu
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/bin"
cat > "$work/bin/gh" <<'FAKE'
#!/bin/sh
echo "$*" >> "$FAKE_DIR/calls"
case "$*" in
  *"-X DELETE"*)
    eval "last=\${$#}"; id=${last##*/}
    case " ${FAKE_DELETE_FAIL:-} " in *" $id "*) echo "HTTP 500" >&2; exit 1 ;; esac
    exit 0 ;;
esac
for a in "$@"; do
  case "$a" in *"&key="*) k=${a#*&key=}; k=${k%%&*} ;; esac
done
case " ${FAKE_LIST_FAIL:-} " in *" $k "*) echo "HTTP 502: Bad Gateway" >&2; exit 1 ;; esac
case " ${FAKE_LIST_HANG:-} " in *" $k "*) sleep 30; exit 0 ;; esac
[ -f "$FAKE_DIR/list-$k" ] && cat "$FAKE_DIR/list-$k"
exit 0
FAKE
chmod +x "$work/bin/gh"
PATH="$work/bin:$PATH"
FAKE_DIR=$work
GITHUB_REPOSITORY=example/repo
export PATH FAKE_DIR GITHUB_REPOSITORY

fail() { echo "ci_prune_caches_test: FAIL: $*" >&2; [ -f "$work/out" ] && cat "$work/out" >&2; exit 1; }
reset() {
  rm -f "$work/calls" "$work/out" "$work"/list-*
  : > "$work/calls"
  GITHUB_REF=refs/heads/main PRUNE_DRY_RUN=0 PRUNE_CALL_TIMEOUT=8 FAKE_LIST_FAIL='' FAKE_LIST_HANG='' FAKE_DELETE_FAIL=''
  export GITHUB_REF PRUNE_DRY_RUN PRUNE_CALL_TIMEOUT FAKE_LIST_FAIL FAKE_LIST_HANG FAKE_DELETE_FAIL
}
run() {
  rc=0
  ${PRUNE_SH:-sh} "$here/ci_prune_caches.sh" "$@" > "$work/out" 2>&1 || rc=$?
  [ "$rc" -eq 0 ] || fail "exit $rc for: $*"
}
deletes() { grep -c -- '-X DELETE' "$work/calls" || true; }
deleted_ids() { grep -- '-X DELETE' "$work/calls" | sed 's|.*/||' | sort | tr '\n' ' '; }
later=$(( $(date +%s) + 120 ))
P=pion-cas-v5-linux-x64-
Q=pion-cas-v5-macos-arm64-

reset
cat > "$work/list-$P" <<EOF
2026-12-07T23:18:05Z 11 400000000 ${P}a
2026-12-08T05:16:02Z 15 462000000 ${P}e
2026-12-06T10:00:00Z 10 300000000 ${P}z
2026-12-08T00:48:18Z 14 410000000 ${P}d
2026-12-07T23:51:07Z 12 379000000 ${P}b
EOF
run "$later" 2 "$P"
[ "$(deleted_ids)" = "10 11 12 " ] || fail "keep-2: deleted '$(deleted_ids)', want '10 11 12 '"
grep -q "Pruned 1029 MB" "$work/out" || fail "keep-2: summary"

reset
printf '%s\n' "2026-12-08T05:16:02Z 15 1 ${P}e" "2026-12-08T00:48:18Z 14 1 ${P}d" > "$work/list-$P"
run "$later" 2 "$P"
[ "$(deletes)" = 0 ] || fail "at-keep: $(deletes) deletes"

reset
printf '%s\n' "2026-12-08T05:16:02Z 15 1 ${P}e" "2026-12-08T00:48:18Z 14 1 ${P}d" \
  "2026-12-01T00:00:00Z 99 1 other-${P}x" > "$work/list-$P"
run "$later" 2 "$P"
[ "$(deletes)" = 0 ] || fail "foreign key: deleted '$(deleted_ids)'"

for mode in pr dispatch; do
  reset
  printf '%s\n' "2026-12-08T05:16:02Z 15 1 ${P}e" "2026-12-08T00:48:18Z 14 1 ${P}d" \
    "2026-12-07T00:00:00Z 13 1 ${P}c" > "$work/list-$P"
  if [ "$mode" = pr ]; then GITHUB_REF=refs/pull/7/merge; else PRUNE_DRY_RUN=1; fi
  run "$later" 2 "$P"
  [ "$(deletes)" = 0 ] || fail "dry-run ($mode): $(deletes) deletes"
  grep -q "would delete 13 " "$work/out" || fail "dry-run ($mode): no 'would delete 13'"
  grep -q "ref=refs/heads/main" "$work/calls" || fail "dry-run ($mode): did not list main caches"
done

reset
printf '%s\n' "2026-12-08T05:16:02Z 15 1 ${P}e" "2026-12-08T00:48:18Z 14 1 ${P}d" \
  "2026-12-07T00:00:00Z 13 1 ${P}c" > "$work/list-$P"
run "$(( $(date +%s) + 3 ))" 2 "$P"
[ ! -s "$work/calls" ] || fail "deadline: gh was called: $(cat "$work/calls")"
grep -q "Cache prune stopped" "$work/out" || fail "deadline: no notice"

reset
printf '%s\n' "2026-12-08T05:16:02Z 25 1 ${Q}e" "2026-12-08T00:48:18Z 24 1 ${Q}d" \
  "2026-12-07T00:00:00Z 23 1 ${Q}c" > "$work/list-$Q"
FAKE_LIST_FAIL=$P
run "$later" 2 "$P" "$Q"
grep -q "listing $P failed: HTTP 502" "$work/out" || fail "list-fail: no warning"
[ "$(deleted_ids)" = "23 " ] || fail "list-fail: deleted '$(deleted_ids)', want '23 '"

reset
printf '%s\n' "2026-12-08T05:16:02Z 25 1 ${Q}e" "2026-12-08T00:48:18Z 24 1 ${Q}d" \
  "2026-12-07T00:00:00Z 23 1 ${Q}c" > "$work/list-$Q"
FAKE_LIST_HANG=$P PRUNE_CALL_TIMEOUT=1
t0=$(date +%s)
run "$later" 2 "$P" "$Q"
[ $(( $(date +%s) - t0 )) -le 5 ] || fail "hang: took $(( $(date +%s) - t0 ))s with a 1 s call cap"
[ "$(deleted_ids)" = "23 " ] || fail "hang: deleted '$(deleted_ids)', want '23 '"

reset
cat > "$work/list-$P" <<EOF
2026-12-08T05:16:02Z 15 1 ${P}e
2026-12-08T00:48:18Z 14 1 ${P}d
2026-12-07T00:00:00Z 13 1 ${P}c
2026-12-06T00:00:00Z 12 1 ${P}b
EOF
FAKE_DELETE_FAIL=13
run "$later" 2 "$P"
[ "$(deleted_ids)" = "12 13 " ] || fail "delete-fail: sent '$(deleted_ids)', want '12 13 '"
grep -q "could not delete 13" "$work/out" || fail "delete-fail: no message"

reset
printf '%s\n' "2026-12-08T05:16:02Z 15 1 ${P}e" "2026-12-07T00:00:00Z 13 1 ${P}c" > "$work/list-$P"
run "$later" 0 "$P"
run "$later" 1 ""
run "$later" 1 pion-
run "$later" x "$P"
run "soon" 1 "$P"
run "$later" 1
[ "$(deletes)" = 0 ] || fail "guards: $(deletes) deletes"

echo "ci_prune_caches_test: 9 cases passed"
