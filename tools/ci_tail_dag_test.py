#!/usr/bin/env python3
"""Unit tests for tools/ci_tail_dag.py."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

TOOLS_DIR = pathlib.Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_tail_dag as dag_mod


class TailDagTests(unittest.TestCase):
    def test_dependency_order_and_io_overlap(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            events = root / "events.log"
            py = sys.executable
            plan = {
                "pools": {"pionc": 2, "io": 4},
                "tasks": [
                    {
                        "name": "build:fast",
                        "pool": "pionc",
                        "deps": [],
                        "cmd": [
                            py,
                            "-c",
                            (
                                "import time, pathlib; "
                                f"p=pathlib.Path({str(events)!r}); "
                                "p.open('a').write('fast:start\\n'); "
                                "time.sleep(0.05); "
                                "p.open('a').write('fast:end\\n')"
                            ),
                        ],
                    },
                    {
                        "name": "build:slow",
                        "pool": "pionc",
                        "deps": [],
                        "cmd": [
                            py,
                            "-c",
                            (
                                "import time, pathlib; "
                                f"p=pathlib.Path({str(events)!r}); "
                                "p.open('a').write('slow:start\\n'); "
                                "time.sleep(0.35); "
                                "p.open('a').write('slow:end\\n')"
                            ),
                        ],
                    },
                    {
                        "name": "lane:smoke",
                        "pool": "io",
                        "deps": ["build:fast"],
                        "cmd": [
                            py,
                            "-c",
                            (
                                "import pathlib; "
                                f"p=pathlib.Path({str(events)!r}); "
                                "p.open('a').write('smoke:done\\n')"
                            ),
                        ],
                    },
                ],
            }
            rc, results = dag_mod.run_dag(plan, root / "logs", poll_interval_s=0.01)
            self.assertEqual(rc, 0)
            self.assertTrue(all(r["status"] == "ok" for r in results))
            lines = events.read_text(encoding="utf-8").splitlines()
            self.assertLess(lines.index("fast:end"), lines.index("smoke:done"))
            self.assertLess(lines.index("smoke:done"), lines.index("slow:end"))

    def test_pool_concurrency_cap_respected(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            state_dir = root / "active"
            state_dir.mkdir()
            peak_file = root / "peak.txt"
            peak_file.write_text("0", encoding="utf-8")
            py = sys.executable
            script = (
                "import os, pathlib, time, fcntl\n"
                f"d = pathlib.Path({str(state_dir)!r})\n"
                f"pf = pathlib.Path({str(peak_file)!r})\n"
                "me = d / str(os.getpid())\n"
                "me.write_text('1')\n"
                "try:\n"
                "    cur = len(list(d.iterdir()))\n"
                "    with open(str(pf) + '.lock', 'w') as lf:\n"
                "        fcntl.flock(lf, fcntl.LOCK_EX)\n"
                "        prev = int(pf.read_text())\n"
                "        if cur > prev: pf.write_text(str(cur))\n"
                "    time.sleep(0.12)\n"
                "finally:\n"
                "    me.unlink(missing_ok=True)\n"
            )
            plan = {
                "pools": {"pionc": 2},
                "tasks": [
                    {"name": f"b{i}", "pool": "pionc", "deps": [], "cmd": [py, "-c", script]}
                    for i in range(5)
                ],
            }
            rc, _ = dag_mod.run_dag(plan, root / "logs", poll_interval_s=0.01)
            self.assertEqual(rc, 0)
            self.assertLessEqual(int(peak_file.read_text(encoding="utf-8")), 2)

    def test_failure_skips_downstream_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            py = sys.executable
            marker = root / "ran_downstream"
            plan = {
                "pools": {"pionc": 2, "io": 2},
                "tasks": [
                    {
                        "name": "build:bad",
                        "pool": "pionc",
                        "deps": [],
                        "cmd": [py, "-c", "import sys; print('boom'); sys.exit(7)"],
                    },
                    {
                        "name": "lane:after",
                        "pool": "io",
                        "deps": ["build:bad"],
                        "cmd": [
                            py,
                            "-c",
                            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('bad')",
                        ],
                    },
                ],
            }
            rc, results = dag_mod.run_dag(plan, root / "logs", poll_interval_s=0.01)
            self.assertEqual(rc, 1)
            by_name = {r["name"]: r for r in results}
            self.assertEqual(by_name["build:bad"]["status"], "failed")
            self.assertEqual(by_name["build:bad"]["rc"], 7)
            self.assertEqual(by_name["lane:after"]["status"], "skipped_dep")
            self.assertFalse(marker.exists())

    def test_cycle_rejected(self):
        plan = {
            "pools": {"pionc": 1},
            "tasks": [
                {"name": "a", "pool": "pionc", "deps": ["b"], "cmd": ["true"]},
                {"name": "b", "pool": "pionc", "deps": ["a"], "cmd": ["true"]},
            ],
        }
        with self.assertRaises(ValueError):
            dag_mod.validate_plan(plan)


if __name__ == "__main__":
    unittest.main()
