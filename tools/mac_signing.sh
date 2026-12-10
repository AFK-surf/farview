#!/bin/bash
# AFK AI's Developer ID for Farview.app release builds (macOS, CI).
#
#   tools/mac_signing.sh import          opens the signing keychain and prints FV_SIGN_IDENTITY=... / FV_SIGN_KEYCHAIN=...
#                                        lines (for $GITHUB_ENV), so tools/app_bundle.sh signs with hardened runtime
#   tools/mac_signing.sh notarize <app> <dmg>
#                                        has Apple notarize the signed app and staples its ticket, then rebuilds <dmg>
#                                        from that stapled app, signs it, notarizes and staples it too: the DMG and the
#                                        app dragged out of it both open offline, and Gatekeeper accepts both
#   tools/mac_signing.sh cleanup         deletes the keychain and puts the keychain search list back
#
# The identity ("Developer ID Application: AFK AI, Inc. (D9AAN3VJK8)") and the notarytool profile
# (AFK-Developer-ID-Keychain) live in one keychain: base64 in two Actions secrets, MACOS_DEVELOPER_ID_KEYCHAIN_B64_1 and
# _2 (a secret holds 48 KB at most), opened with KEYCHAIN_PASSWORD_AFK.
set -euo pipefail
team=D9AAN3VJK8
profile=AFK-Developer-ID-Keychain
. "$(dirname "$0")/hdiutil_retry.sh"
kc_default="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/farview-signing.keychain-db"

# (Apple's notary service now and then fails a submit with a server error a later try does not meet; a verdict,
# Invalid as well as Accepted, is never asked again)
submit() {
  local what="$1" verdict="" status id
  for wait_s in 0 10 30; do
    sleep "$wait_s"
    if verdict=$(xcrun notarytool submit "$what" --keychain-profile "$profile" --keychain "$FV_SIGN_KEYCHAIN" --wait --output-format json); then
      break
    fi
    case "$verdict" in *'"status"'*) break ;; esac
    echo "mac_signing.sh: notarytool submit failed with no verdict: trying again" >&2
    verdict=""
  done
  echo "notarytool ($(basename "$what")): $verdict"
  status=$(printf %s "$verdict" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true)
  if [ "$status" != "Accepted" ]; then
    id=$(printf %s "$verdict" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)
    if [ -n "$id" ]; then xcrun notarytool log "$id" --keychain-profile "$profile" --keychain "$FV_SIGN_KEYCHAIN" || true; fi
    echo "mac_signing.sh: Apple did not notarize $what: ${status:-no verdict}" >&2
    exit 1
  fi
}

# (the ticket is fetched from Apple's CDN, which now and then drops the connection, "Error 68", or has not yet got a
# ticket seconds after Accepted)
staple() {
  for wait_s in 0 10 30 60; do
    sleep "$wait_s"
    if xcrun stapler staple "$1"; then
      return 0
    fi
    echo "mac_signing.sh: stapling $1 failed: trying again" >&2
  done
  echo "mac_signing.sh: could not staple $1" >&2
  exit 1
}

case "${1:-}" in
  import)
    : "${MACOS_DEVELOPER_ID_KEYCHAIN_B64_1:?}" "${MACOS_DEVELOPER_ID_KEYCHAIN_B64_2:?}" "${KEYCHAIN_PASSWORD_AFK:?}"
    kc="$kc_default"
    rm -f "$kc"
    printf %s "$MACOS_DEVELOPER_ID_KEYCHAIN_B64_1$MACOS_DEVELOPER_ID_KEYCHAIN_B64_2" | tr -d ' \n\r' | base64 -D > "$kc"
    chmod 600 "$kc"
    security unlock-keychain -p "$KEYCHAIN_PASSWORD_AFK" "$kc"
    security set-keychain-settings -lut 7200 "$kc"
    previous=()
    while IFS= read -r line; do
      line="${line#"${line%%[![:space:]]*}"}"
      previous+=("${line//\"/}")
    done < <(security list-keychains -d user)
    printf '%s\n' "${previous[@]}" > "$kc.previous"
    # (on the search list too, for codesign's lookups of the certificate chain)
    security list-keychains -d user -s "$kc" "${previous[@]}"
    identity=$(security find-identity -v -p codesigning "$kc" | sed -n "s/.*\"\(Developer ID Application: .*($team)\)\".*/\1/p" | head -1)
    if [ -z "$identity" ]; then
      echo "mac_signing.sh: no Developer ID Application identity of $team in the signing keychain" >&2
      exit 1
    fi
    echo "mac_signing.sh: signing with $identity" >&2
    echo "FV_SIGN_IDENTITY=$identity"
    echo "FV_SIGN_KEYCHAIN=$kc"
    ;;
  notarize)
    app="$2"
    dmg="$3"
    : "${FV_SIGN_IDENTITY:?}" "${FV_SIGN_KEYCHAIN:?}"
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT

    ditto -c -k --sequesterRsrc --keepParent "$app" "$work/Farview.zip"
    submit "$work/Farview.zip"
    staple "$app"
    spctl --assess --type execute -vv "$app"

    mkdir "$work/dmg"
    ditto "$app" "$work/dmg/$(basename "$app")"
    ln -s /Applications "$work/dmg/Applications"
    rm -f "$dmg"
    hdiutil_retry create -volname "Farview" -srcfolder "$work/dmg" -ov -format UDZO -imagekey zlib-level=9 "$dmg" > /dev/null
    hdiutil_retry verify "$dmg" > /dev/null
    codesign --force --timestamp --keychain "$FV_SIGN_KEYCHAIN" --sign "$FV_SIGN_IDENTITY" "$dmg"
    codesign --verify --strict -vv "$dmg"
    submit "$dmg"
    staple "$dmg"
    spctl --assess --type open --context context:primary-signature -vv "$dmg"
    ;;
  cleanup)
    kc="${FV_SIGN_KEYCHAIN:-$kc_default}"
    if [ -f "$kc.previous" ]; then
      previous=()
      while IFS= read -r line; do previous+=("$line"); done < "$kc.previous"
      security list-keychains -d user -s "${previous[@]}" || true
      rm -f "$kc.previous"
    fi
    security delete-keychain "$kc" 2> /dev/null || rm -f "$kc"
    ;;
  *)
    echo "usage: tools/mac_signing.sh import | notarize <app> <dmg> | cleanup" >&2
    exit 2
    ;;
esac
