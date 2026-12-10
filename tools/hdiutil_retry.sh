# Sourced by tools/app_bundle.sh, tools/mac_signing.sh and .github/workflows/release.yml (POSIX sh): hdiutil_retry runs `hdiutil "$@"` up to
# FV_HDIUTIL_ATTEMPTS times (default 3), FV_HDIUTIL_RETRY_DELAY seconds (default 2) times the attempt number apart.
#
# macOS runners now and then fail `hdiutil create` / `verify` / `attach` with "Resource temporarily unavailable"
# (EAGAIN) while the disk-image driver is still busy with an earlier image; the same command passes a moment later.
# Every failed attempt prints its exit code and stderr; after the last one the original stderr is printed and its exit
# code returned, so a real failure (bad source folder, corrupt image) still fails the build. Before trying `create`
# again, the half-written image (its last argument, when it names a .dmg) is removed.
hdiutil_retry() {
  _hr_cmd=${1:-}
  _hr_attempts=${FV_HDIUTIL_ATTEMPTS:-3}
  _hr_delay=${FV_HDIUTIL_RETRY_DELAY:-2}
  _hr_err=$(mktemp "${TMPDIR:-/tmp}/fv-hdiutil.XXXXXX")
  _hr_n=1
  while :; do
    _hr_rc=0
    hdiutil "$@" 2> "$_hr_err" || _hr_rc=$?
    if [ "$_hr_rc" -eq 0 ]; then
      cat "$_hr_err" >&2
      rm -f "$_hr_err"
      return 0
    fi
    if [ "$_hr_n" -ge "$_hr_attempts" ]; then
      echo "hdiutil_retry: hdiutil $_hr_cmd failed after $_hr_n attempt(s) (exit $_hr_rc); its stderr:" >&2
      cat "$_hr_err" >&2
      rm -f "$_hr_err"
      return "$_hr_rc"
    fi
    echo "hdiutil_retry: hdiutil $_hr_cmd failed (attempt $_hr_n/$_hr_attempts, exit $_hr_rc): $(tr '\n' ' ' < "$_hr_err")" >&2
    if [ "$_hr_cmd" = create ]; then
      eval "_hr_out=\${$#}"
      case "$_hr_out" in
        *.dmg) rm -f "$_hr_out" ;;
      esac
    fi
    echo "hdiutil_retry: retrying in $((_hr_delay * _hr_n))s" >&2
    sleep "$((_hr_delay * _hr_n))"
    _hr_n=$((_hr_n + 1))
  done
}
