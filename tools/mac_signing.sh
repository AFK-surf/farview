#!/bin/bash
# AFK AI's Developer ID for Farview.app release builds (macOS, CI).
#
#   tools/mac_signing.sh import      opens the signing keychain and prints FV_SIGN_IDENTITY=... / FV_SIGN_KEYCHAIN=...
#                                    lines (for $GITHUB_ENV), so tools/app_bundle.sh signs with hardened runtime
#   tools/mac_signing.sh notarize <dmg> <app>
#                                    signs the DMG, has Apple notarize it (which covers the app inside), staples the
#                                    ticket to both and checks that Gatekeeper accepts them
#
# The identity ("Developer ID Application: AFK AI, Inc. (D9AAN3VJK8)") and the notarytool profile
# (AFK-Developer-ID-Keychain) live in one keychain: base64 in two Actions secrets, MACOS_DEVELOPER_ID_KEYCHAIN_B64_1 and
# _2 (a secret holds 48 KB at most), opened with KEYCHAIN_PASSWORD_AFK.
set -euo pipefail
team=D9AAN3VJK8
profile=AFK-Developer-ID-Keychain

case "${1:-}" in
  import)
    : "${MACOS_DEVELOPER_ID_KEYCHAIN_B64_1:?}" "${MACOS_DEVELOPER_ID_KEYCHAIN_B64_2:?}" "${KEYCHAIN_PASSWORD_AFK:?}"
    kc="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/farview-signing.keychain-db"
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
    # (on the search list, so app_bundle.sh's plain `codesign --sign "$FV_SIGN_IDENTITY"` finds the identity)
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
    dmg="$2"
    app="$3"
    : "${FV_SIGN_IDENTITY:?}" "${FV_SIGN_KEYCHAIN:?}"
    kc="$FV_SIGN_KEYCHAIN"
    codesign --force --timestamp --keychain "$kc" --sign "$FV_SIGN_IDENTITY" "$dmg"
    codesign --verify --strict -vv "$dmg"
    # (Apple's notary service now and then fails a submit with a server error a later try does not meet; a verdict,
    # Invalid as well as Accepted, is never asked again)
    verdict=""
    for wait_s in 0 10 30; do
      sleep "$wait_s"
      if verdict=$(xcrun notarytool submit "$dmg" --keychain-profile "$profile" --keychain "$kc" --wait --output-format json); then
        break
      fi
      case "$verdict" in *'"status"'*) break ;; esac
      echo "mac_signing.sh: notarytool submit failed with no verdict: trying again" >&2
      verdict=""
    done
    echo "notarytool: $verdict"
    status=$(printf %s "$verdict" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true)
    if [ "$status" != "Accepted" ]; then
      id=$(printf %s "$verdict" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin).get("id",""))' 2>/dev/null || true)
      if [ -n "$id" ]; then xcrun notarytool log "$id" --keychain-profile "$profile" --keychain "$kc" || true; fi
      echo "mac_signing.sh: Apple did not notarize $dmg: ${status:-no verdict}" >&2
      exit 1
    fi
    xcrun stapler staple "$dmg"
    xcrun stapler staple "$app"
    spctl --assess --type open --context context:primary-signature -vv "$dmg"
    spctl --assess --type execute -vv "$app"
    ;;
  *)
    echo "usage: tools/mac_signing.sh import | notarize <dmg> <app>" >&2
    exit 2
    ;;
esac
