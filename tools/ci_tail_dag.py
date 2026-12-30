#!/usr/bin/env python3
"""Run a bounded-concurrency verification/build DAG with dependency scheduling.

Each task in the JSON plan has:
  - name: unique task identifier
  - cmd: argv list executed without a shell
  - pool: resource pool name (e.g. "pionc" bounded by pools.pionc, or "io")
  - deps: list of task names that must succeed before this task starts

Captures each task's combined output to <log_dir>/<safe_name>.log, prints a
per-task timing summary, dumps full logs for any selected verbose tasks or
failures, and exits 1 if any task failed or was skipped due to a failed dep.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "task"


def validate_plan(plan: dict) -> Tuple[Dict[str, int], List[dict]]:
    pools_raw = plan.get("pools")
    if not isinstance(pools_raw, dict):
        raise ValueError("plan.pools must be a mapping")
    pools: Dict[str, int] = {}
    for k, v in pools_raw.items():
        if not isinstance(k, str) or not isinstance(v, int) or v < 1:
            raise ValueError(f"invalid pool limit {k!r}: {v!r}")
        pools[k] = v

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("plan.tasks must be a non-empty list")

    by_name: Dict[str, dict] = {}
    for t in tasks:
        if not isinstance(t, dict):
            raise ValueError(f"task entry must be a mapping: {t!r}")
        name = t.get("name")
        cmd = t.get("cmd")
        pool = t.get("pool")
        deps = t.get("deps", [])
        if not isinstance(name, str) or not name:
            raise ValueError(f"invalid task name: {name!r}")
        if name in by_name:
            raise ValueError(f"duplicate task name: {name!r}")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise ValueError(f"task {name!r} cmd must be a non-empty string list")
        if not isinstance(pool, str) or pool not in pools:
            raise ValueError(f"task {name!r} references unknown pool {pool!r}")
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError(f"task {name!r} deps must be a string list")
        by_name[name] = t

    for t in tasks:
        for d in t.get("deps", []):
            if d not in by_name:
                raise ValueError(f"task {t['name']!r} depends on unknown task {d!r}")

    # Cycle detection (three-color DFS).
    state: Dict[str, int] = {}

    def dfs(n: str) -> None:
        st = state.get(n, 0)
        if st == 1:
            raise ValueError(f"dependency cycle involving {n!r}")
        if st == 2:
            return
        state[n] = 1
        for d in by_name[n].get("deps", []):
            dfs(d)
        state[n] = 2

    for name in by_name:
        dfs(name)

    return pools, tasks


def run_dag(plan: dict, log_dir: pathlib.Path, poll_interval_s: float = 0.05) -> Tuple[int, List[dict]]:
    pools, tasks = validate_plan(plan)
    log_dir.mkdir(parents=True, exist_ok=True)
    by_name = {t["name"]: t for t in tasks}
    order = [t["name"] for t in tasks]

    pending = list(order)
    running: Dict[str, Tuple[subprocess.Popen, object, pathlib.Path, float, str]] = {}
    results: Dict[str, dict] = {}
    pool_used: Dict[str, int] = {k: 0 for k in pools}
    t_wall0 = time.monotonic()

    try:
        while pending or running:
            # Propagate dependency failures before scheduling.
            still_pending: List[str] = []
            progressed = False
            for name in pending:
                deps = by_name[name].get("deps", [])
                failed_dep = next(
                    (
                        d
                        for d in deps
                        if d in results and results[d]["status"] != "ok"
                    ),
                    None,
                )
                if failed_dep is not None:
                    results[name] = {
                        "name": name,
                        "pool": by_name[name]["pool"],
                        "status": "skipped_dep",
                        "rc": None,
                        "elapsed_s": 0.0,
                        "log": None,
                        "reason": f"dep failed: {failed_dep}",
                    }
                    progressed = True
                else:
                    still_pending.append(name)
            pending = still_pending

            # Launch ready tasks in priority order while pool slots allow.
            next_pending: List[str] = []
            for name in pending:
                t = by_name[name]
                deps = t.get("deps", [])
                pool = t["pool"]
                deps_ok = all(d in results and results[d]["status"] == "ok" for d in deps)
                if deps_ok and pool_used[pool] < pools[pool]:
                    log_path = log_dir / f"{_safe_filename(name)}.log"
                    fh = open(log_path, "wb")
                    try:
                        proc = subprocess.Popen(
                            t["cmd"],
                            stdout=fh,
                            stderr=subprocess.STDOUT,
                        )
                    except OSError as exc:
                        fh.write(f"failed to exec {t['cmd']!r}: {exc}\n".encode("utf-8"))
                        fh.close()
                        results[name] = {
                            "name": name,
                            "pool": pool,
                            "status": "failed",
                            "rc": 127,
                            "elapsed_s": 0.0,
                            "log": str(log_path),
                        }
                        progressed = True
                        continue
                    running[name] = (proc, fh, log_path, time.monotonic(), pool)
                    pool_used[pool] += 1
                    progressed = True
                else:
                    next_pending.append(name)
            pending = next_pending

            if not running:
                if pending and not progressed:
                    for name in pending:
                        results[name] = {
                            "name": name,
                            "pool": by_name[name]["pool"],
                            "status": "skipped_dep",
                            "rc": None,
                            "elapsed_s": 0.0,
                            "log": None,
                            "reason": "unschedulable",
                        }
                    pending.clear()
                break

            finished: List[str] = []
            for name, (proc, fh, log_path, t_start, pool) in running.items():
                rc = proc.poll()
                if rc is not None:
                    fh.close()
                    pool_used[pool] -= 1
                    elapsed = time.monotonic() - t_start
                    results[name] = {
                        "name": name,
                        "pool": pool,
                        "status": "ok" if rc == 0 else "failed",
                        "rc": rc,
                        "elapsed_s": elapsed,
                        "log": str(log_path),
                    }
                    finished.append(name)
            for name in finished:
                del running[name]

            if not finished and running:
                time.sleep(poll_interval_s)
    finally:
        # Ensure no child processes or file handles leak on interruption.
        for name, (proc, fh, log_path, t_start, pool) in list(running.items()):
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            try:
                fh.close()
            except Exception:
                pass
            pool_used[pool] -= 1
            results.setdefault(
                name,
                {
                    "name": name,
                    "pool": pool,
                    "status": "failed",
                    "rc": -1,
                    "elapsed_s": time.monotonic() - t_start,
                    "log": str(log_path),
                },
            )

    wall_s = time.monotonic() - t_wall0
    ordered = [results[n] for n in order]
    any_fail = any(r["status"] != "ok" for r in ordered)

    print(f"=== DAG summary (wall={wall_s:.1f}s) ===")
    for r in ordered:
        extra = f" rc={r['rc']}" if r["rc"] is not None else f" ({r.get('reason', '')})"
        print(f"  {r['name']:20s} [{r['pool']:5s}] {r['status']:11s} {r['elapsed_s']:5.1f}s{extra}")

    for r in ordered:
        show_log = r["status"] == "failed" or by_name[r["name"]].get("print_log", False)
        lp = r.get("log")
        if show_log and lp and pathlib.Path(lp).is_file():
            content = pathlib.Path(lp).read_text(encoding="utf-8", errors="replace").strip()
            if content:
                print(f"=== {r['name']} ===")
                print(content)
        if r["status"] == "failed":
            print(f"::error::DAG task failed: {r['name']} (rc={r['rc']})")
        elif r["status"] == "skipped_dep":
            print(f"::error::DAG task skipped due to failed dependency: {r['name']} ({r.get('reason', '')})")

    return (1 if any_fail else 0), ordered


def main(argv: Sequence[str]) -> int:
    if len(argv) != 3:
        print("usage: ci_tail_dag.py <plan.json> <log_dir>", file=sys.stderr)
        return 2
    plan_path = pathlib.Path(argv[1])
    log_dir = pathlib.Path(argv[2])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    rc, _ = run_dag(plan, log_dir)
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
