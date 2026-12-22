#!/bin/bash
# WebRTC data channels between a built host and headless Chrome over 127.0.0.1, signalled by tools/webrtc_interop.mjs:
# either side offers; both open channels at once, before and after the connection is up; text, binary, empty and 256 KiB
# messages are echoed both ways; channel properties, a negotiated channel, 8 MiB each way, close from either side.
# Needs Node 22 or later and Chrome (CHROME=<path>).
set -u
B=${FV_BIN_DIR:-$PWD/out}
O=$PWD/probe-out/webrtc_interop${WEBRTC_PORT:+-$WEBRTC_PORT}
rm -rf "$O" && mkdir -p "$O/state"
port=${WEBRTC_PORT:-7960}
HOST=${HOST:-$B/pion-host}
AGENT=${AGENT:-$B/pion-agent}
H=
trap 'kill $H 2>/dev/null' EXIT
FV_STATE_DIR="$O/state" FV_HOST_LOG="$O/host.log" \
  "$HOST" --tab "$port" "data:text/html,<title>webrtc</title>" > "$O/host.out" 2>&1 & H=$!
for _ in $(seq 200); do [ -s "$O/state/host.json" ] && break; sleep 0.05; done
[ -s "$O/state/host.json" ] || { echo "webrtc_interop: no host.json"; tail -25 "$O/host.out"; exit 1; }
node tools/webrtc_interop.mjs "$AGENT" $((port + 1)) || { tail -25 "$O/host.out" "$O"/host.log* 2>/dev/null; exit 1; }
