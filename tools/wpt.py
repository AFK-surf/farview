# Runs WPT directories and compares with Chrome's results:
#   python3 tools/wpt.py [--compare <base.json>] [--allow-regressions] <summary.json[.gz]> <out.json> <dir>...
# FV_WPT_EXE: the wpt.exe to run (a copy keeps a long run on one build while the tree is rebuilt).
# FV_WPT_BASE: where the tests are served, wpt.live by default; a local server (tools/wpt-serve.sh) is fast and gives
# every run the same answers.
import argparse, concurrent.futures as cf, gzip, json, os, re, resource, signal, ssl, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request

_CONNECT_RE = re.compile(r"^(\[[^\]]+\]|[^:]*):([^:]*):(\[[^\]]+\]|[^:]*):([^:]*)$")
_TIMEOUT_SIGS = tuple(-getattr(signal, s) for s in ("SIGXCPU", "SIGKILL") if hasattr(signal, s))


def load_json(path):
    with (gzip.open if path.endswith(".gz") else open)(path, "rt", encoding="utf-8") as f:
        return json.load(f)

def _probe_target(base):
    u = urllib.parse.urlsplit(base)
    m = _CONNECT_RE.match(os.environ.get("FV_CONNECT_TO", "").strip())
    if not m: return base, {}, None
    src_h, src_p, dst_h, dst_p = m.groups()
    port = u.port or (443 if u.scheme == "https" else 80)
    if (src_h and src_h.lower() != (u.hostname or "").lower()) or (src_p and src_p != str(port)):
        return base, {}, None
    host = dst_h or (f"[{u.hostname}]" if u.hostname and ":" in u.hostname else u.hostname)
    p_str = dst_p or (str(u.port) if u.port else "")
    netloc = f"{host}:{p_str}" if p_str else host
    ctx = ssl._create_unverified_context() if u.scheme == "https" else None
    return urllib.parse.urlunsplit((u.scheme, netloc, u.path, "", "")).rstrip("/"), {"Host": u.netloc}, ctx

def wait_ready(base, timeout=15.0, interval=0.25):
    probe_base, headers, ctx = _probe_target(base)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    deadline, last_err = time.monotonic() + timeout, "no response"
    while True:
        per_req = min(2.0, max(0.25, deadline - time.monotonic()))
        for suffix in ("/resources/testharness.js", "/"):
            try:
                with opener.open(urllib.request.Request(probe_base + suffix, headers=headers), timeout=per_req) as resp:
                    if resp.getcode() == 200: return
                    last_err = f"{suffix}: HTTP {resp.getcode()}"
            except urllib.error.HTTPError as e:
                last_err = f"{suffix}: HTTP {e.code}"
            except Exception as e:
                last_err = f"{suffix}: {e}"
                break
        left = deadline - time.monotonic()
        if left <= 0:
            raise RuntimeError(f"local WPT server not ready at {base} after {timeout:.1f}s ({last_err})")
        time.sleep(min(interval, left))

def run_one(item, exe, base, local):
    p, c = item
    attempts = 2 if local else 3
    for attempt in range(attempts):
        r_rc = 0
        try:
            # a limit on CPU time, not on the clock: a busy machine makes a run slower, never different
            r = subprocess.run([exe, base + p], capture_output=True, text=True, timeout=600, errors="replace",
                               preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CPU, (60, 60)))
            r_rc = r.returncode
            d = json.loads(r.stdout.splitlines()[0])
            if not isinstance(d, dict): raise ValueError("non-object JSON")
            if "none" in d:
                if attempt + 1 < attempts:
                    if local: time.sleep(0.1)
                    continue
                return (p, c, int(d.get("pass") or 0), int(d.get("total") or 0)), "none"
            ps, tot = int(d.get("pass") or 0), int(d.get("total") or 0)
            return (p, c, ps, tot), ("zero" if tot == 0 else "ok")
        except subprocess.TimeoutExpired:
            return (p, c, 0, 0), "err"
        except Exception:
            if r_rc in _TIMEOUT_SIGS or attempt + 1 >= attempts:
                return (p, c, 0, 0), "err"
            if local: time.sleep(0.1)
    return (p, c, 0, 0), "err"

def compare_results(base_path, base_rows, head_rows, allow_regressions):
    base_map, head_map = {r[0]: r for r in base_rows or []}, {r[0]: r for r in head_rows or []}
    common = sorted(base_map.keys() & head_map.keys())
    if not common:
        print(f"error: no common WPT files vs {base_path} (base {len(base_map)}, head {len(head_map)})",
              file=sys.stderr)
        return 1
    imp, reg, net = [], [], 0
    for p in common:
        b, h = min(base_map[p][2], base_map[p][1][0]), min(head_map[p][2], head_map[p][1][0])
        d = h - b
        net += d
        if d: (imp if d > 0 else reg).append((p, b, h, d))
    print(f"compare vs {base_path}: common {len(common)} improved {len(imp)} (+{sum(x[3] for x in imp)}) "
          f"regressed {len(reg)} ({sum(x[3] for x in reg)}) net {net:+d}")
    for tag, rows in (("IMP", imp), ("REG", reg)):
        for p, b, h, d in rows:
            print(f"  {tag} {d:+d}  {p} ({b} -> {h})")
    if reg and not allow_regressions:
        print(f"error: {len(reg)} file(s) regressed vs {base_path}", file=sys.stderr)
        return 1
    return 0

def main(argv=None):
    ap = argparse.ArgumentParser(description="Run WPT directories against Chrome baseline results.")
    ap.add_argument("--compare", metavar="BASE_JSON", help="compare per-file passes against a baseline result JSON")
    ap.add_argument("--allow-regressions", action="store_true", help="print regressions without exiting non-zero")
    ap.add_argument("summary", help="Chrome summary JSON (or .json.gz)")
    ap.add_argument("out", help="output JSON path")
    ap.add_argument("dirs", nargs="+", help="WPT directory prefixes to run")
    args = ap.parse_intermixed_args(argv)
    summary, base_rows = load_json(args.summary), (load_json(args.compare) if args.compare else None)
    # a test page may run one long script (thousands of subtests in a loop): the host's watchdog gives it a minute
    os.environ.setdefault("FV_SCRIPT_MS", "60000")
    os.environ.setdefault("FV_TEST_INPUT", "1")
    exe = os.environ.get("FV_WPT_EXE", "out/pion-wpt")
    base = os.environ.get("FV_WPT_BASE", "https://wpt.live").rstrip("/")
    local = base != "https://wpt.live"
    prefixes = ["/" + d.strip("/") + "/" for d in args.dirs]
    todo = sorted(((p, v["c"]) for p, v in summary.items()
                   if any(p.startswith(pfx) for pfx in prefixes) and v["c"][1] > 1), key=lambda x: x[0])
    print("tests", len(todo), flush=True)
    if not todo:
        print("error: no WPT tests match the requested directories", file=sys.stderr)
        return 1
    if local:
        try:
            wait_ready(base, timeout=float(os.environ.get("FV_WPT_READY_TIMEOUT", "15")))
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    res, kinds = [], []
    with cf.ThreadPoolExecutor(4) as ex:
        for i, (row, kind) in enumerate(ex.map(lambda item: run_one(item, exe, base, local), todo)):
            res.append(row)
            kinds.append(kind)
            if i % 50 == 0:
                with open(args.out, "w", encoding="utf-8") as f: json.dump(res, f)
                print(i, sum(x[2] for x in res), sum(x[1][0] for x in res), flush=True)
    with open(args.out, "w", encoding="utf-8") as f: json.dump(res, f)
    for d, pfx in zip(args.dirs, prefixes):
        rows = [(x, k) for x, k in zip(res, kinds) if x[0].startswith(pfx)]
        # a file counts no more passes than Chrome's there (a test can generate more subtests from what exists)
        a, b = sum(min(x[2], x[1][0]) for x, _ in rows), sum(x[1][0] for x, _ in rows)
        fp = sum(1 for x, _ in rows if x[1][0] > 0 and x[2] >= x[1][0])
        nn, er, zr = (sum(1 for _, k in rows if k == tag) for tag in ("none", "err", "zero"))
        print(f"{d}: ours {a} chrome {b} = {a * 100 / max(b, 1):.1f}%  files {len(rows)}  "
              f"full_pass={fp}/{len(rows)} ({fp * 100 / max(len(rows), 1):.1f}%) none={nn} err={er} zero={zr}")
    return compare_results(args.compare, base_rows, res, args.allow_regressions) if args.compare else 0


if __name__ == "__main__":
    sys.exit(main())
