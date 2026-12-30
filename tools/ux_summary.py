#!/usr/bin/env python3
"""Summarise UX JSONL. Farview usable (client quiet/live) and Chrome done (action
completion) are separate endpoints. No ratio is inferred between them or between
a restored frame and a new document's first contentful paint."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

CURSOR = {0: "arrow", 1: "hand", 2: "ibeam"}
SCROLL = ("from", "to", "ms", "frames", "mean_ms", "p95_ms", "worst_ms", "over_33", "over_50")
STEPS = {"timeline", "scroll", "hover_sweep", "drag_sidebar", "window_resize", "click_xy", "type", "key"}
NUMERIC = {
    "timeline": ("feedback", "loading", "url", "url_in", "paint", "loaded", "usable", "done", "new_tab", "urls"),
    "target": ("cursor",), "press": ("press_feedback",), "ready": ("t",), "scroll": SCROLL,
}
DETAILS = {"slow_frame": ("ms",), "scrolled": ("ms", "notches"), "restored": ("left_at", "shown_at")}


def expected_steps(path):
    """Match run_ux_flows' event kinds and labels, including repeated script lines."""
    for line in path.read_text().splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        verb, arg, label, extra = (words + [""] * 4)[:4]
        if verb in ("shot", "frames", "noframes", "wait"):
            continue  # capture and pacing directives, not measured steps
        if verb in ("back", "forward"):
            yield "timeline", arg or verb
        elif verb == "open":
            yield "timeline", "open " + arg
        elif verb in ("hover_sweep", "drag_sidebar", "window_resize", "click_xy"):
            yield verb, extra or ("hover_" + arg if verb == "hover_sweep" else verb)
        elif verb == "type":
            yield "type", arg
        else:
            kind = verb if verb == "scroll" or (verb == "key" and arg not in ("Enter", "Return")) else "timeline"
            yield kind, label or verb + " " + arg


def number(value):
    return type(value) in (float, int) and value >= 0


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError
    return value


def is_tab_step(e, detail):
    # Farview puts the click kind on target, Chrome on timeline.
    kind = e.get("kind", detail.get("target", {}).get("kind"))
    label = e["label"]
    return kind in ("cmdclick", "middleclick") or "cmdclick" in label or "middleclick" in label


def summarise(path, expected):
    rows, reasons, bad_lines = [], [], []
    info = defaultdict(dict)
    seen = defaultdict(Counter)
    for group in expected:
        seen[group]  # a whole run can be missing, including its ready event
    with open(path, "rb") as f:
        for lineno, line in enumerate(f, 1):
            try:
                e = json.loads(line, parse_float=finite_float, parse_constant=finite_float)
                if not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e[k] for k in ("flow", "variant", "ev")):
                    raise ValueError
                ev = e["ev"]
                label = e.get("label", e.get("text", "") if ev == "type" else "")
                if not isinstance(label, str) or (ev in STEPS and not label):
                    raise ValueError
                # Validate optional fields before using them in the human-readable table, too.
                for field in NUMERIC.get(ev, ()):
                    if field in e and type(e[field]) not in (int, float):
                        raise ValueError
                if any(not number(e.get(field)) for field in DETAILS.get(ev, ())):
                    raise ValueError
            except ValueError:
                bad_lines.append(lineno)
                continue
            group = e["flow"] + "/" + e["variant"]
            key = (group, label)
            counts = seen[group]
            if ev in STEPS or ev in ("ready", "done"):
                counts[ev, label] += 1
            if ev == "slow_frame":
                info[group, label.removesuffix(" (second press)")].setdefault("slow", []).append(e)
            elif ev in ("target", "press", "missed", "scrolled", "restored"):
                info[key][ev] = e
            elif ev in ("error", "unsupported"):
                reasons.append(f"{group} {label} {ev}: {e.get('why', 'unknown')}")
            if ev in STEPS or ev in ("ready", "error", "unsupported", "skipped"):
                rows.append(e)
            required = set()
            extra = {"paint", "loaded", "usable", "done"} & e.keys()
            if ev == "timeline":
                required = {"done"} if e["variant"] == "chrome" else {"usable"}
                if is_tab_step(e, info[key]):
                    required.add("new_tab")
                    # A background tab leaves the foreground document in place.
                    extra -= {"paint", "loaded"}
                else:
                    required.update(("paint", "loaded"))
            elif ev == "scroll":
                required.update(SCROLL)
                if e.get("frames") == 0:
                    reasons.append(f"{group} {label} no scroll frames")
            elif ev == "ready":
                required.add("t")
            for field in sorted(required | extra):
                if not number(e.get(field)):
                    reasons.append(f"{group} {label} {field}={e.get(field, 'missing')}")

    if bad_lines:
        reasons.append(f"bad_lines={len(bad_lines)} at lines " + ", ".join(map(str, bad_lines)))
    if not seen:
        reasons.append("no UX events")
    missing = []
    for group, counts in seen.items():
        flow, variant = group.rsplit("/", 1)
        path = Path("tests/ux_flows") / (flow + ".txt")
        needed = Counter()
        if path.is_file() and path.parent == Path("tests/ux_flows"):
            needed.update(expected_steps(path))
            needed["ready", ""] = 1
            if variant != "chrome":
                needed["done", ""] = 1
        else:
            # Standalone traces without the original script: check peers and unfinished presses.
            for other, peers in seen.items():
                if other.rsplit("/", 1)[0] == flow:
                    needed |= Counter({k: n for k, n in peers.items() if k[0] in STEPS})
            for (name, label), detail in info.items():
                if name == group and ("press" in detail or "target" in detail):
                    needed["timeline", label] = max(1, needed["timeline", label])
        if not any(kind in STEPS for kind, _ in counts):
            reasons.append(f"{group} no measured steps")
        for (kind, label) in (needed - counts).elements():
            missing.append(f"{group} {kind} {label}".rstrip())
    reasons.extend("missing step: " + name for name in missing)
    summary = dict(complete=not reasons, bad_lines=len(bad_lines), missing_steps=missing, reasons=reasons,
                   steps=[e for e in rows if e["ev"] in STEPS])
    return summary, rows, info


def print_table(rows, details):
    hdr = f"{'flow/variant':22} {'step':26} {'press':>5} {'load':>5} {'url':>6} {'paint':>6} {'loaded':>6} {'usable':>6} {'done':>6} {'stall':>5} cursor hit  notes"
    print(hdr)
    print("-" * len(hdr))
    for e in rows:
        group = e["flow"] + "/" + e["variant"]
        label = e.get("label", e.get("text", "") if e["ev"] == "type" else "")
        prefix = f"{group:22} {label[:26]:26}"
        if e["ev"] == "ready":
            print(f"{group:22} {'(start page ready)':26} {e.get('t', '?')} ms  first page {e.get('url', '')}")
            continue
        if e["ev"] == "scroll":
            print(prefix + " scroll {from}->{to} px in {ms} ms: {frames} frames, mean {mean_ms} p95 {p95_ms} "
                  "worst {worst_ms} ms, {over_33} >33 ms, {over_50} >50 ms".format_map(defaultdict(lambda: "?", e)))
            continue
        if e["ev"] != "timeline":
            print(f"{prefix} {e['ev'].upper()} {e.get('why', '')}")
            continue
        info = details[group, label]
        wants_tab = is_tab_step(e, info)
        if e["variant"] == "chrome":
            notes = ["BFCache restore" if e.get("bfcache") else str(e.get("loaded_by", ""))]
            if e.get("paint_by"):
                notes.append(str(e["paint_by"]))
            if wants_tab:
                notes.append("new tab" if number(e.get("new_tab")) else "NO NEW TAB")
            if "dcl" in e:
                notes.append(f"DCL {e['dcl']}")
            print(f"{prefix} {'':>5} {e.get('loading',''):>5} {e.get('url',''):>6} {e.get('paint',''):>6} "
                  f"{e.get('loaded',''):>6} {'':>6} {e.get('done',''):>6} {'':17} {' '.join(notes)}")
            continue
        tgt = info.get("target", {})
        prs = info.get("press", {})
        notes = []
        if tgt:
            if not tgt.get("hover_ok", True):
                notes.append(f"WRONG TARGET: meant {tgt.get('href')} hover {tgt.get('hover_url') or '-'} hit {tgt.get('hit')}")
        if wants_tab:
            if e.get("new_tab", -1) < 0:
                notes.append("NO NEW TAB")
            if e.get("from") != e.get("to"):
                notes.append("PAGE REPLACED (should stay)")
            if e.get("active_switched"):
                notes.append("switched to new tab")
        elif e.get("url", -1) < 0:
            notes.append("NOTHING HAPPENED")
        if "missed" in info:
            notes.append("second press " + ("worked" if info["missed"].get("second_press_worked") else "did not work either"))
        if e.get("loading", -1) < 0 and e.get("url", -1) >= 0:
            notes.append("no loading state shown")
        u_in = e.get("url_in", e.get("url", -1))
        if e.get("paint", -1) >= 0 and u_in >= 0 and e.get("paint", -1) - u_in > 150:
            notes.append(f"new page drawn {e['paint'] - u_in} ms after it arrived (old page frozen meanwhile)")
        if e.get("scroll_moves") and "scroll" in e["label"]:
            notes.append(f"scroll moved {e['scroll_moves']}x, ended at {e.get('scroll_end', '?')}")
        if e.get("urls", 0) > 1:
            notes.append(f"{e['urls']} address changes")
        slow = info.get("slow", [])
        stall = max([x["ms"] for x in slow], default=0)
        if slow:
            notes.append(f"{len(slow)} frames >=50ms ({sum(x['ms'] for x in slow)} ms frozen)")
        if tgt and tgt.get("cursor") != 1:
            sc = tgt.get("stage_cursor")
            notes.append("no hand cursor over link" + (" (the page asks for the hand, the window is not told)" if sc == 1 else f" (stage asks {sc})"))
        if "restored" in info:
            rs = info["restored"]
            notes.append(f"scroll restore: left at {rs['left_at']}, shown at {rs['shown_at']}" + ("" if rs.get("ok") else " (NOT RESTORED)"))
        if "#" in str(e.get("to", "")) and e["label"].startswith("open "):
            notes.append(f"fragment: shown from {e.get('scroll_end', '?')}")
        if "scrolled" in info:
            sc = info["scrolled"]
            notes.append(f"scrolled {sc['notches']} notches in {sc['ms']} ms to reach it")
        cur_s = CURSOR.get(tgt.get("cursor"), str(tgt.get("cursor", prs.get("cursor", "")))) if (tgt or prs) else ""
        hit = "" if not tgt else ("ok" if tgt.get("hover_ok") else "BAD")
        fb = prs.get("press_feedback", -1) if prs else e.get("feedback", "")
        print(f"{prefix} {fb:>5} {e.get('loading',''):>5} {e.get('url_in', e.get('url','')):>6} "
              f"{e.get('paint',''):>6} {e.get('loaded',''):>6} {e.get('usable',''):>6} {'':>6} "
              f"{stall:>5} {cur_s:6} {hit:4} {'; '.join(notes)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path")
    ap.add_argument("--json", type=Path, help="write a machine-readable summary")
    ap.add_argument("--expect", action="append", default=[], metavar="FLOW/VARIANT", help="include even absent runs")
    args = ap.parse_args()
    if any(len(g.split("/")) != 2 or not all(g.split("/")) for g in args.expect):
        ap.error("--expect must be FLOW/VARIANT")
    summary, rows, info = summarise(args.path, args.expect)
    print_table(rows, info)
    print(f"bad_lines={summary['bad_lines']}")
    if not summary["complete"]:
        print("INCOMPLETE")
        for reason in summary["reasons"]:
            print("  - " + reason)
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
