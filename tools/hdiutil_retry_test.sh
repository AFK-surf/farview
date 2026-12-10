#!/bin/sh
# Self-test of tools/hdiutil_retry.sh against a fake hdiutil (runs on any OS, no disk images):
#   1. fails twice with EAGAIN, then passes       -> 0, three calls, the half-written .dmg removed before each retry
#   2. fails three times                           -> the fake's exit code, its stderr shown, no fourth call
#   3. passes at once                              -> 0, one call, no retry message
set -eu
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/bin"
cat > "$work/bin/hdiutil" <<'FAKE'
#!/bin/sh
n=$(($(cat "$FAKE_DIR/calls" 2>/dev/null || echo 0) + 1))
echo "$n" > "$FAKE_DIR/calls"
eval "out=\${$#}"
if [ "$1" = create ]; then
  [ ! -e "$out" ] || echo "stale $out" >> "$FAKE_DIR/stale"
  echo partial > "$out"
fi
if [ "$n" -le "$FAKE_FAILS" ]; then
  echo "hdiutil: $1 failed - Resource temporarily unavailable (call $n)" >&2
  exit 35
fi
echo "ok $1"
FAKE
chmod +x "$work/bin/hdiutil"
PATH="$work/bin:$PATH"
FAKE_DIR=$work
FV_HDIUTIL_RETRY_DELAY=0
export PATH FAKE_DIR FV_HDIUTIL_RETRY_DELAY
. "$here/hdiutil_retry.sh"

fail() { echo "hdiutil_retry_test: FAIL: $*" >&2; exit 1; }
reset() { rm -f "$work/calls" "$work/stale" "$work/out.dmg" "$work/err"; FAKE_FAILS=$1; export FAKE_FAILS; }

reset 2
rc=0; out=$(hdiutil_retry create -srcfolder "$work" -ov "$work/out.dmg" 2> "$work/err") || rc=$?
[ "$rc" -eq 0 ] || fail "transient: exit $rc"
[ "$(cat "$work/calls")" = 3 ] || fail "transient: $(cat "$work/calls") calls, want 3"
[ "$out" = "ok create" ] || fail "transient: stdout '$out'"
[ ! -e "$work/stale" ] || fail "transient: half-written image not removed before retry: $(cat "$work/stale")"
[ "$(grep -c 'retrying in' "$work/err")" = 2 ] || fail "transient: want 2 retry diagnostics: $(cat "$work/err")"
grep -q 'attempt 1/3, exit 35): hdiutil: create failed - Resource temporarily unavailable' "$work/err" \
  || fail "transient: diagnostic lacks the stderr: $(cat "$work/err")"
echo "hdiutil_retry_test: transient EAGAIN x2 then success: PASS"

reset 9
rc=0; hdiutil_retry verify "$work/out.dmg" > /dev/null 2> "$work/err" || rc=$?
[ "$rc" -eq 35 ] || fail "persistent: exit $rc, want 35"
[ "$(cat "$work/calls")" = 3 ] || fail "persistent: $(cat "$work/calls") calls, want 3"
grep -q 'failed after 3 attempt(s) (exit 35)' "$work/err" || fail "persistent: no final diagnostic: $(cat "$work/err")"
tail -n 1 "$work/err" | grep -qx 'hdiutil: verify failed - Resource temporarily unavailable (call 3)' \
  || fail "persistent: last stderr not shown: $(cat "$work/err")"
echo "hdiutil_retry_test: persistent failure x3 -> stderr + exit 35: PASS"

reset 0
rc=0; hdiutil_retry verify "$work/out.dmg" > /dev/null 2> "$work/err" || rc=$?
[ "$rc" -eq 0 ] || fail "first-try: exit $rc"
[ "$(cat "$work/calls")" = 1 ] || fail "first-try: $(cat "$work/calls") calls, want 1"
[ ! -s "$work/err" ] || fail "first-try: unexpected stderr: $(cat "$work/err")"
echo "hdiutil_retry_test: first-try success, no retry: PASS"

# (set -e callers: a failure that outlasts the retries still stops the script; run in its own shell, since set -e is
# ignored inside an `if` condition)
reset 9
rc=0
sh -c '. "$1"; set -e; hdiutil_retry verify x.dmg > /dev/null 2>&1; echo unreachable' sh "$here/hdiutil_retry.sh" \
  > "$work/out" || rc=$?
[ "$rc" -eq 35 ] && [ ! -s "$work/out" ] || fail "set -e: a persistent failure did not stop the caller (exit $rc)"
echo "hdiutil_retry_test: set -e caller stops on persistent failure: PASS"
