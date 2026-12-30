#!/usr/bin/env python3
"""Loopback integration check. Needs Node 24 and real Chrome with BFCache enabled."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

TOOLS = Path(__file__).resolve().parent


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        page = b'<!doctype html><title>Fixture</title><a href="/page-b">Next</a><p style="height:4200px">Scroll</p>'
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args):
        pass


class Chrome(unittest.TestCase):
    def test_cleanup_after_failure(self):
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(["node", TOOLS / "ux_chrome.mjs", "missing"], cwd=td, env=dict(os.environ, TMPDIR=td),
                                  text=True, capture_output=True, timeout=15)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("missing.txt", proc.stderr)
            self.assertFalse(list(Path(td).glob("fv-chrome-*")))

    def test_history_wheel_and_exit(self):
        with tempfile.TemporaryDirectory() as td, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/page-a"
            folder = Path(td) / "tests/ux_flows"
            folder.mkdir(parents=True)
            (folder / "local.txt").write_text(f"# start: {url}\ncmdclick /page-b cmd\nmiddleclick /page-b middle\n"
                                              "click /page-b next\nback previous\n"
                                              "forward redo\nscroll 360 wheel\nhover_sweep page 60 hover\n")
            proc = subprocess.run(["node", TOOLS / "ux_chrome.mjs", "local"], cwd=td, env=dict(os.environ, TMPDIR=td),
                                  text=True, capture_output=True, timeout=25)
            server.shutdown()
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(list(Path(td).glob("fv-chrome-*")))
            rows = [json.loads(line[3:]) for line in proc.stdout.splitlines() if line.startswith("UX ")]
            events = {e.get("label"): e for e in rows}
            for name in ("cmd", "middle"):
                e = events[name]
                self.assertGreaterEqual(e["new_tab"], 0, proc.stdout)
                self.assertEqual(e["done"], e["new_tab"])
                self.assertEqual(e["from"], e["to"])
            self.assertEqual(events["next"]["paint_by"], "fcp")
            self.assertTrue(events["previous"]["bfcache"] or events["redo"]["bfcache"], proc.stdout)
            for name in ("previous", "redo"):
                e = events[name]
                self.assertGreaterEqual(min(e["paint"], e["loaded"], e["done"]), 0)
                self.assertGreaterEqual(e["done"], max(e["loaded"], e["paint"]))
                if e["bfcache"]:
                    self.assertEqual(e["paint_by"], "double_raf")
            wheel = events["wheel"]
            self.assertEqual(wheel["ev"], "scroll")
            self.assertGreater(wheel["to"], wheel["from"])
            self.assertGreater(wheel["frames"], 0)
            for k in ("ms", "mean_ms", "p95_ms", "worst_ms", "over_33", "over_50"):
                self.assertGreaterEqual(wheel[k], 0)
            self.assertEqual(events["hover"]["ev"], "unsupported")


if __name__ == "__main__":
    unittest.main()
