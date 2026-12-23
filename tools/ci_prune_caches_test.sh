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
#  10. keep 1 across deps/libnode families     -> keeps newest 1 per prefix, no cross-family bleed (v2/v3, OS)
#  11. keep 1 boundary (0 and 1 entry)         -> no DELETE, exit 0
#  12. keep 1 dry-run (PR and PRUNE_DRY_RUN=1) -> lists "would delete", sends no DELETE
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

run "$later" 1
[ "$(deletes)" = 0 ] || fail "guards: $(deletes) deletes"

# Case 10: keep 1 across active and legacy deps/libnode families with strict prefix isolation.
reset
D2L=pion-deps-v2-linux-x64-
D3L=pion-deps-v3-linux-x64-
L1L=pion-libnode-v1-linux-x64-
L1M=pion-libnode-v1-macos-arm64-
W2=win-deps-v2-
W3=win-deps-v3-
WL1=win-libnode-v1-
SD2=pion-shots-deps-v2-
SD3=pion-shots-deps-v3-
cat > "$work/list-$D2L" <<EOF
2026-12-22T01:00:00Z 101 150000000 ${D2L}old1
2026-12-22T05:00:00Z 103 155000000 ${D2L}new
2026-12-22T03:00:00Z 102 152000000 ${D2L}old2
EOF
cat > "$work/list-$D3L" <<EOF
2026-12-22T06:00:00Z 104 80000000 ${D3L}old
2026-12-22T07:00:00Z 105 81000000 ${D3L}new
EOF
cat > "$work/list-$L1L" <<EOF
2026-12-20T01:00:00Z 106 70000000 ${L1L}old
2026-12-21T01:00:00Z 107 71000000 ${L1L}new
2026-12-19T01:00:00Z 199 71000000 ${L1M}other-os
EOF
cat > "$work/list-$W2" <<EOF
2026-12-22T02:00:00Z 201 140000000 ${W2}old
2026-12-22T08:00:00Z 202 145000000 ${W2}new
2026-12-21T00:00:00Z 299 90000000 ${W3}do-not-touch
EOF
cat > "$work/list-$W3" <<EOF
2026-12-22T09:00:00Z 203 90000000 ${W3}old
2026-12-22T10:00:00Z 204 91000000 ${W3}new
EOF
cat > "$work/list-$WL1" <<EOF
2026-12-22T04:00:00Z 205 50000000 ${WL1}old
2026-12-22T11:00:00Z 206 51000000 ${WL1}new
EOF
cat > "$work/list-$SD2" <<EOF
2026-12-22T01:00:00Z 301 84000000 ${SD2}old
2026-12-22T02:00:00Z 302 85000000 ${SD2}new
EOF
cat > "$work/list-$SD3" <<EOF
2026-12-22T03:00:00Z 303 84000000 ${SD3}old
2026-12-22T04:00:00Z 304 85000000 ${SD3}new
EOF
run "$later" 1 "$D2L" "$D3L" "$L1L" "$W2" "$W3" "$WL1" "$SD2" "$SD3"
[ "$(deleted_ids)" = "101 102 104 106 201 203 205 301 303 " ] || fail "deps/libnode keep-1: deleted '$(deleted_ids)'"

# Case 11: keep 1 boundaries (0 entries and 1 entry) -> zero deletes.
reset
printf '%s\n' "2026-12-22T11:00:00Z 206 51000000 ${WL1}only" > "$work/list-$WL1"
run "$later" 1 "$D3L" "$WL1"
[ "$(deletes)" = 0 ] || fail "keep-1 boundary: $(deletes) deletes"

# Case 12: keep 1 dry-run on PR and PRUNE_DRY_RUN=1 on main.
for mode in pr dispatch; do
  reset
  printf '%s\n' "2026-12-22T10:00:00Z 204 91000000 ${W3}new" "2026-12-22T09:00:00Z 203 90000000 ${W3}old" > "$work/list-$W3"
  if [ "$mode" = pr ]; then GITHUB_REF=refs/pull/42/merge; else PRUNE_DRY_RUN=1; fi
  run "$later" 1 "$W3"
  [ "$(deletes)" = 0 ] || fail "keep-1 dry-run ($mode): $(deletes) deletes"
  grep -q "would delete 203 " "$work/out" || fail "keep-1 dry-run ($mode): missing 'would delete 203'"
  ! grep -q "would delete 204 " "$work/out" || fail "keep-1 dry-run ($mode): would delete newest 204"
done

echo "ci_prune_caches_test: 12 cases passed"
