#!/bin/bash
# End-to-end Bilibili walkthrough & smoothness verification on the real macOS Metal client (`out/pion-app` + `out/pion-host`).
# Runs with the real desktop configuration (`FV_NEW_TABS=1`, `FV_LANG=zh-CN`), records a Perfetto / Chrome Trace JSON
# (`FV_TRACE_FILE`), captures 8 numbered screenshots, verifies video playback advances pixels, and enforces smoothness gates.
#
# Usage:
#   tools/bili_walkthrough.sh [out_dir]
# Env:
#   FV_BIN_DIR=out        directory containing pion-host and pion-app
#   FV_LANG=zh-CN         locale sent via Accept-Language & navigator.language
#   BILI_PORT=24940       TCP port for pion-host
set -euo pipefail

B="${FV_BIN_DIR:-$PWD/out}"
O="${1:-$PWD/probe-out/bili-walkthrough}"
P="${BILI_PORT:-24940}"
LANG_TAG="${FV_LANG:-zh-CN}"
W="${UX_W:-1440}"
H="${UX_H:-900}"

if [ ! -x "$B/pion-host" ] || [ ! -x "$B/pion-app" ]; then
  echo "error: need built $B/pion-host and $B/pion-app" >&2
  exit 2
fi

rm -rf "$O"
mkdir -p "$O/state" "$O/shots"

FLOW="$O/flow.txt"
sed "s#FRAMES_DIR#$O/shots#g" "$PWD/tests/ux_flows/bilibili.txt" > "$FLOW"

HOST_PID=""
cleanup() {
  if [ -n "$HOST_PID" ]; then
    kill -9 "$HOST_PID" 2>/dev/null || true
    wait "$HOST_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

FV_NO_FORK=1 \
FV_VAULT_TEST_KEY="${FV_VAULT_TEST_KEY:-farview-bili-walkthrough-key}" \
FV_STATE_DIR="$O/state" \
FV_PROFILE_DIR="$O/state" \
FV_NEW_TABS=1 \
FV_LANG="$LANG_TAG" \
FV_TAB_SIZE="${W}x${H}" \
FV_HOST_LOG="$O/host.log" \
FV_HOST_TRACE_FILE="$O/host-trace.json" \
FV_SCRIPT_LOG=1 \
  "$B/pion-host" --tab "$P" "https://www.bilibili.com/" > "$O/host.out" 2>&1 &
HOST_PID=$!

for _ in $(seq 1 150); do
  grep -q 'title ' "$O/host.log" 2>/dev/null && break
  sleep 0.1
done
if ! grep -q 'title ' "$O/host.log" 2>/dev/null; then
  echo "FAIL: pion-host did not reach initial title within 15s" >&2
  cat "$O/host.log" 2>/dev/null || true
  exit 1
fi

APP_RC=0
FV_APP_PORT="$P" \
FV_APP_W="$W" \
FV_APP_H="$H" \
FV_APP_SIDEBAR=1 \
FV_APP_SHOT="$O/shots/last.png" \
FV_APP_UX="$FLOW" \
FV_TRACE_FILE="$O/trace.json" \
  perl -e 'alarm 150; exec @ARGV' "$B/pion-app" > "$O/app.out" 2>&1 || APP_RC=$?

grep '^UX ' "$O/app.out" | sed 's/^UX //' > "$O/ux.jsonl" || true

# Stop pion-host gracefully before inspecting host-trace.json so its exit handler flushes the trace.
if [ -n "$HOST_PID" ]; then
  kill -TERM "$HOST_PID" 2>/dev/null || true
  for _ in $(seq 1 50); do
    kill -0 "$HOST_PID" 2>/dev/null || break
    sleep 0.1
  done
  if kill -0 "$HOST_PID" 2>/dev/null; then
    kill -9 "$HOST_PID" 2>/dev/null || true
  fi
  wait "$HOST_PID" 2>/dev/null || true
  HOST_PID=""
fi

python3 - "$O" "$APP_RC" <<'PYEOF'
import json, os, sys, zlib, struct

out_dir = sys.argv[1]
app_rc = int(sys.argv[2])
ux_path = os.path.join(out_dir, "ux.jsonl")
trace_path = os.path.join(out_dir, "trace.json")
shots_dir = os.path.join(out_dir, "shots")

events = []
with open(ux_path) as f:
    for line in f:
        line = line.strip()
        if line.startswith("{"):
            events.append(json.loads(line))

by_ev = {}
for e in events:
    by_ev.setdefault(e.get("ev"), []).append(e)

def find_timeline(label):
    for e in by_ev.get("timeline", []):
        if e.get("label") == label:
            return e
    return None

def find_scroll(label):
    for e in by_ev.get("scroll", []):
        if e.get("label") == label:
            return e
    return None

def find_hover(label):
    for e in by_ev.get("hover_sweep", []):
        if e.get("label") == label:
            return e
    return None

def find_target(label):
    for e in by_ev.get("target", []):
        if e.get("label") == label:
            return e
    return None

fails = []
def check(cond, msg):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {msg}")
    if not cond:
        fails.append(msg)

check(app_rc == 0, f"pion-app exited cleanly (rc={app_rc})")

ready = (by_ev.get("ready") or [None])[0]
check(ready is not None and "bilibili.com" in ready.get("url", "") and "/en" not in ready.get("url", ""),
      f"Chinese homepage loaded without /en redirect: {ready.get('url') if ready else 'missing'} (ready={ready.get('t') if ready else -1}ms)")

hs = find_scroll("bili-home-scroll")
check(hs is not None and hs["to"] >= 800 and hs["over_50"] == 0 and hs["p95_ms"] <= 16,
      f"homepage scroll smooth: {hs}")

hh = find_hover("bili-home-hover")
check(hh is not None and hh["over_33"] == 0 and hh["p95_ms"] <= 16,
      f"homepage hover smooth: {hh}")

t1 = find_target("bili-home-click-video")
v1 = find_timeline("bili-home-click-video")
check(t1 is not None and t1.get("hover_ok") and t1.get("cursor") == 1,
      f"homepage video link hit-test & hand cursor: hover_ok={t1.get('hover_ok') if t1 else None}, cursor={t1.get('cursor') if t1 else None}")
check(v1 is not None and v1["tabs_before"] == 1 and v1["tabs_after"] == 2 and v1["active_switched"] and "/video/BV" in v1["to"],
      f"clicking target=_blank video card opened foreground tab 2: tabs {v1['tabs_before']}->{v1['tabs_after']}, url={v1['url']}ms, paint={v1['paint']}ms, title={v1['title']}" if v1 else "missing bili-home-click-video timeline")

# Verify actual video playback frames advanced inside the video player viewport region between 02_video_t0.png and 03_video_t3.png
def decode_png_rgba(path):
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, w, h, bit_depth, color_type, idat = 8, 0, 0, 8, 6, bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos+4])[0]
        ctype = data[pos+4:pos+8]
        chunk = data[pos+8:pos+8+length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    bpp = 4 if color_type == 6 else (3 if color_type == 2 else 1)
    raw = zlib.decompress(bytes(idat))
    stride = w * bpp
    out = bytearray(h * stride)
    prev = bytearray(stride)
    idx = 0
    for y in range(h):
        ftype = raw[idx]; idx += 1
        row = bytearray(raw[idx:idx+stride]); idx += stride
        if ftype == 1:
            for i in range(bpp, stride): row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride): row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        out[y*stride:(y+1)*stride] = row
        prev = row
    return w, h, bpp, out

p0 = os.path.join(shots_dir, "02_video_t0.png")
p3 = os.path.join(shots_dir, "03_video_t3.png")
if os.path.exists(p0) and os.path.exists(p3):
    w0, h0, bpp0, pix0 = decode_png_rgba(p0)
    w3, h3, bpp3, pix3 = decode_png_rgba(p3)
    if (w0, h0, bpp0) == (w3, h3, bpp3) and w0 >= 400 and h0 >= 300:
        # Sample the central video player region (x in [20%..70%], y in [20%..65%]) on a 4px grid
        x0, x1 = int(w0 * 0.20), int(w0 * 0.70)
        y0, y1 = int(h0 * 0.20), int(h0 * 0.65)
        total, changed = 0, 0
        stride = w0 * bpp0
        for y in range(y0, y1, 4):
            base = y * stride
            for x in range(x0, x1, 4):
                o = base + x * bpp0
                total += 1
                if abs(pix0[o] - pix3[o]) + abs(pix0[o+1] - pix3[o+1]) + abs(pix0[o+2] - pix3[o+2]) > 24:
                    changed += 1
        ratio = (changed / total) if total else 0.0
        check(ratio >= 0.02,
              f"video playback pixels advanced in player viewport ({changed}/{total} = {ratio*100:.1f}% changed between t0 and t+2.5s)")
    else:
        check(False, f"unexpected screenshot dimensions: {(w0, h0)} vs {(w3, h3)}")
else:
    check(False, "missing 02_video_t0.png or 03_video_t3.png")

vs = find_scroll("bili-video-scroll")
check(vs is not None and vs["to"] >= 1000 and vs["over_50"] == 0 and vs["p95_ms"] <= 20,
      f"video page scroll smooth: {vs}")

vh = find_hover("bili-video-hover")
check(vh is not None and vh["over_33"] == 0 and vh["p95_ms"] <= 16,
      f"video page hover smooth: {vh}")

rel = find_timeline("bili-click-related-video")
check(rel is not None and rel["url"] > 0 and rel["from"] != rel["to"] and "/video/BV" in rel["to"],
      f"related video SPA switch succeeded: {rel['from'][:48]} -> {rel['to'][:48]} (url={rel['url']}ms, title={rel['title']})" if rel else "missing bili-click-related-video timeline")

sw = find_timeline("bili-switch-home")
check(sw is not None and sw["active_switched"] and "bilibili.com" in sw["to"] and "/video/" not in sw["to"],
      f"tab_switch back to homepage tab succeeded: url={sw['url']}ms, to={sw['to']}" if sw else "missing bili-switch-home timeline")

sr = find_timeline("bili-search-enter")
check(sr is not None and sr["tabs_after"] >= 3 and "search.bilibili.com" in sr["to"],
      f"search box type + Enter opened search.bilibili.com in new tab: tabs {sr['tabs_before']}->{sr['tabs_after']}, url={sr['url']}ms, title={sr['title']}" if sr else "missing bili-search-enter timeline")

sv = find_timeline("bili-search-click-video")
check(sv is not None and sv["tabs_after"] >= 4 and "/video/BV" in sv["to"],
      f"clicking search result video opened tab 4: tabs {sv['tabs_before']}->{sv['tabs_after']}, url={sv['url']}ms, title={sv['title']}" if sv else "missing bili-search-click-video timeline")

if os.path.exists(trace_path):
    td = json.load(open(trace_path))
    evs = td.get("traceEvents", [])
    xs = [e for e in evs if e.get("ph") == "X"]
    slows = [e for e in evs if e.get("ph") == "i" and e.get("name") == "slow_frame"]
    print(f"\n=== Perfetto Trace Summary ({trace_path}) ===")
    print(f"Events: {len(evs)}, spans: {len(xs)}, dropped: {td.get('dropped', 0)}, slow_frames(>=50ms): {len(slows)}")
    inner = [e for e in xs if e["name"] not in ("app.frame", "app.pump_io_frame", "app.dispatch_incoming")]
    for e in sorted(inner, key=lambda x: -x.get("dur", 0))[:12]:
        print(f"  {e['dur']/1000.0:7.2f} ms  [{e['cat']}] {e['name']:18}  {e.get('args',{}).get('detail','')}")
else:
    check(False, "Perfetto trace.json not produced")

host_trace_path = os.path.join(out_dir, "host-trace.json")
if os.path.exists(host_trace_path):
    htd = json.load(open(host_trace_path))
    hevs = [e for e in htd.get("traceEvents", []) if e.get("ph") == "X"]
    print(f"\n=== Host Perfetto Trace Summary ({host_trace_path}, spans={len(hevs)}) ===")
    for e in hevs:
        if e["name"].startswith("host.") and e.get("dur", 0) >= 5000:
            print(f"  t={e['ts']/1e6:6.2f}s  {e['dur']/1000.0:7.2f} ms  {e['name']:22}  {e.get('args',{}).get('detail','')[:72]}")
else:
    check(False, "Host Perfetto host-trace.json not produced")

if fails:
    print(f"\nWALKTHROUGH FAILED ({len(fails)} issues):", file=sys.stderr)
    for m in fails:
        print(f"  - {m}", file=sys.stderr)
    sys.exit(1)

print(f"\nALL BILIBILI WALKTHROUGH CHECKS PASSED! Screenshots: {shots_dir}, Perfetto trace: {trace_path}")
PYEOF
