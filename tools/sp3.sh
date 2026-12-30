#!/bin/bash
# Speedometer 3 (github.com/WebKit/Speedometer, cloned beside the tree in ../sp3) in the host's page runner and in
# headless Chrome on the same machine: each suite's and each of its steps' mean time, ms, side by side.
# SUITES=a,b (default TodoMVC-React), N iterations (default 3); FV_ONLY=1: the host only. The page runner renders the
# frames a display would show (FV_RENDER), as Chrome does between its tasks: the two times count the same work.
set -eu
SP=${SP3:-$PWD/../sp3}
[ -d "$SP" ] || git clone -q --depth 1 https://github.com/WebKit/Speedometer.git "$SP"
if [ -z "${WPT:-}" ]; then
  WPT="$PWD/out/pion-wpt"
  mkdir -p "$PWD/out"
  "${PIONC:-pionc}" build pion/cmd/wpt -o "$WPT" >/dev/null
fi
# Upstream reports DONE for both valid and invalid scores. Even a successful page contains
# the hidden "no duration" message. Only #summary.valid certifies a successful DONE.
EXPR='JSON.stringify((() => {
  const client = globalThis.benchmarkClient, state = client?._state;
  const valid = document.getElementById("summary")?.classList.contains("valid");
  return { state: state === "DONE" && valid ? "finished" : state,
    error: valid ? "" : document.getElementById("invalid-score-text")?.textContent,
    m: Object.values(client?._metrics || {}).filter(m => !m.name.startsWith("Iteration-") && m.name.split("/").length <= 2)
      .map(m => [m.name, m.mean]) };
})())'
python3 - "$SP" "$WPT" "$EXPR" <<'PY'
import functools, http.server, json, math, os, subprocess, sys, threading

sp, wpt, expr = sys.argv[1:]


def measure(name, cmd, **env):
    try:
        proc = subprocess.run([*cmd, url, expr], stdout=subprocess.PIPE, text=True, env={**os.environ, **env})
    except OSError as exc:
        sys.exit(f"error: cannot launch {name}: {exc}")
    if proc.returncode:
        sys.exit(f"error: {name} exited with status {proc.returncode}")
    # pion-wpt also prints its testharness result and profiling lines.
    for line in reversed(proc.stdout.splitlines()):
        if not line.lstrip().startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            sys.exit(f"error: {name} returned invalid JSON")
        if "state" in row or "error" in row or "m" in row:
            break
    else:
        sys.exit(f"error: {name} produced no Speedometer result")
    error = str(row.get("error") or "").strip()
    if row.get("state") != "finished" or error:
        sys.exit(f"error: {name} state={row.get('state')!r} {error}")
    metrics = {}
    if not isinstance(row.get("m"), list) or not row["m"]:
        sys.exit(f"error: {name} produced no metrics")
    for pair in row["m"]:
        if not isinstance(pair, list) or len(pair) != 2:
            sys.exit(f"error: malformed {name} metric {pair!r}")
        key, value = pair
        if (not isinstance(key, str) or not key or key in metrics or type(value) not in (float, int)
                or not math.isfinite(value) or value <= 0):
            sys.exit(f"error: invalid {name} metric {pair!r}")
        metrics[key] = value
    return metrics


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


# Bind before launching either browser. A failed bind must not silently benchmark another checkout.
with http.server.ThreadingHTTPServer(("127.0.0.1", int(os.getenv("SP3_PORT", "8765"))),
                                     functools.partial(Handler, directory=sp)) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = (f"http://127.0.0.1:{server.server_port}/index.html?startAutomatically=true&developerMode"
           f"&iterationCount={os.getenv('N', '3')}&suites={os.getenv('SUITES', 'TodoMVC-React')}")
    host = measure("host", [wpt], FV_RENDER="1", FV_WIDTH="800", FV_WAIT=os.getenv("FV_WAIT", "600000"))
    chrome = {} if os.getenv("FV_ONLY") == "1" else measure("chrome", ["node", "tools/sp3_chrome.mjs"])
    if chrome and chrome.keys() != host.keys():
        sys.exit(f"error: host and chrome metrics differ: {sorted(chrome.keys() ^ host.keys())}")
print("host: finished | chrome:", "finished" if chrome else "-")
for name, value in host.items():
    w = chrome.get(name)
    print(f"{name:60s} {value:9.1f} ms" + (f"  chrome {w:8.1f} ms  x{value / w:5.1f}" if w else ""))
PY
