#!/usr/bin/env python3
"""Offline checks for the measurement tools. Run python3 -B tools/scorecard_test.py."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import wpt

TOOLS = Path(__file__).resolve().parent
REV = next(s.split("=")[1] for s in (TOOLS / "deps.env").read_text().splitlines() if s.startswith("PION_REV="))
VALID = {"state": "finished", "error": "", "m": [["suite", 10.5]]}


class Tools(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for d in ("bin", "tools", "tests/ux_flows"):
            (self.root / d).mkdir(parents=True)
        for f in ("deps.env", "ux_summary.py", "ux_flows.sh", "sp3.sh", "scorecard.sh"):
            shutil.copy(TOOLS / f, self.root / "tools")
        self.env = dict(PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"], HOME=temp.name,
                        FV_BIN_DIR=str(self.root / "bin"), UX_OUT="results", SP3=temp.name, SP3_PORT="0", WPT="runner")

    def cli(self, *args, **env):
        return subprocess.run(args, cwd=self.root, text=True, capture_output=True, timeout=10,
                              env={**self.env, **env})

    def stub(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    def test_wpt_disjoint_or_empty_is_not_a_comparison(self):
        rows = [["/a", [1, 1], 1, 1]]
        for base, head in (([], rows), (rows, []), ([], []), (None, rows), (rows, [["/b", [1, 1], 1, 1]])):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(wpt.compare_results("base", base, head, True), 1)
            self.assertIn("no common", err.getvalue())
            self.assertNotIn("regressed", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wpt.compare_results("base", rows, rows, False), 0)

    def summary(self, *lines, args=()):
        (self.root / "in").write_text("\n".join(x if isinstance(x, str) else json.dumps(x) for x in lines) + "\n")
        result = self.cli(sys.executable, "tools/ux_summary.py", "in", "--json", "out", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout, json.loads((self.root / "out").read_text())

    def test_bad_lines_missing_step_and_negative_endpoints(self):
        event = dict(ev="timeline", flow="local", label="back", paint=4, loaded=2)
        text, data = self.summary("{broken", "noise", "[]", dict(event, variant="plain", usable=-1, loaded=-1),
                                  dict(event, variant="chrome", done=-1, paint=-1),
                                  dict(event, variant="plain", label="forward", usable=6))
        self.assertFalse(data["complete"])
        self.assertEqual(data["bad_lines"], 3)
        self.assertIn("local/chrome timeline forward", data["missing_steps"])
        for part in ("INCOMPLETE", "bad_lines=3", "paint=-1", "loaded=-1", "usable=-1", "done=-1"):
            self.assertIn(part, text)

    def test_script_detects_absent_run_and_truncated_tail(self):
        (self.root / "tests/ux_flows/local.txt").write_text("back first\nscroll 900 second\n")
        text, data = self.summary(dict(flow="local", variant="plain", ev="timeline", label="first",
                                      paint=1, loaded=2, usable=3), args=("--expect", "local/chrome"))
        self.assertFalse(data["complete"])
        self.assertIn("local/plain scroll second", text)
        self.assertIn("local/chrome timeline first", text)

    def test_malformed_fields_and_missing_endpoint(self):
        event = dict(flow="local", variant="plain", label="x", ev="timeline", loaded=3, usable=5)
        text, data = self.summary(event, dict(event, paint=None), dict(event, paint=float("nan")),
                                  dict(event, ev="slow_frame"), dict(event, ev="restored"))
        self.assertEqual(data["bad_lines"], 4)
        self.assertIn("paint=missing", text)
        self.assertIn("INCOMPLETE", text)

    def test_separate_usable_and_done(self):
        event = dict(ev="timeline", flow="demo", label="step", loading=1, url=2, paint=4, loaded=5)
        text, data = self.summary(dict(event, variant="plain", usable=700), dict(event, variant="chrome", done=5))
        self.assertTrue(data["complete"])
        self.assertIn("usable   done", text)
        self.assertNotIn("140x", text)
        self.assertNotIn("usable", data["steps"][1])

    def test_background_tabs_do_not_require_foreground_navigation(self):
        target = dict(flow="wikipedia", variant="plain", ev="target", label="wiki-cmdclick", kind="cmdclick")
        event = dict(flow="wikipedia", variant="plain", ev="timeline", label="wiki-cmdclick",
                     loading=-1, url=-1, paint=-1, loaded=-1, usable=474, new_tab=184)
        # Also exercise a custom label that can only be identified by its target event.
        text, data = self.summary(target, event, dict(event, flow="hn", label="hn-middleclick"),
                                  dict(target, label="custom"), dict(event, label="custom"))
        self.assertTrue(data["complete"], text)
        self.assertNotIn("NOTHING HAPPENED", text)
        self.assertEqual(data["steps"][0]["paint"], -1)

    def test_background_tabs_still_require_tab_and_completion(self):
        target = dict(flow="wikipedia", variant="plain", ev="target", label="wiki-cmdclick", kind="cmdclick")
        event = dict(flow="wikipedia", variant="plain", ev="timeline", label="wiki-cmdclick",
                     loading=-1, url=-1, paint=-1, loaded=-1, usable=474, new_tab=184)
        for field in ("new_tab", "usable"):
            text, data = self.summary(target, dict(event, **{field: -1}))
            self.assertFalse(data["complete"])
            self.assertIn("INCOMPLETE", text)
            self.assertEqual(data["reasons"], [f"wikipedia/plain wiki-cmdclick {field}=-1"])
        text, data = self.summary(dict(flow="hn", variant="chrome", ev="timeline", kind="middleclick",
                                       label="custom", new_tab=184, done=-1))
        self.assertFalse(data["complete"])
        self.assertIn("done=-1", text)

    def test_ux_arguments_fail_before_startup(self):
        for key, value in [("UX_VARIANTS", "plain,sidebar"), ("UX_FLOWS", "hn")]:
            r = self.cli("bash", "tools/ux_flows.sh", **{key: value})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(key, r.stderr)
            self.assertFalse((self.root / "results").exists())

    def fake_ux(self):
        (self.root / "tests/ux_flows/bilibili.txt").write_text("# start: http://localhost/\nback previous\n")
        self.stub("nc", "exit 1")
        self.stub("pion-host", '''echo "$FV_LANG" > host-lang
echo "title OK" > "$FV_HOST_LOG"
exec python3 -c 'import signal; signal.pause()' ''')
        self.stub("pion-app", '''echo "$FV_LANG" > app-lang
echo 'UX {"ev":"ready","t":1,"url":"http://localhost/"}'
echo 'UX {"ev":"timeline","label":"previous","paint":4,"loaded":2,"usable":6}'
echo 'UX {"ev":"done","t":8}' ''')

    def test_bilibili_and_stale_results(self):
        self.fake_ux()
        out = self.root / "results"
        out.mkdir()
        for name in ("older-plain", "chrome-baseline"):
            (out / (name + ".jsonl")).write_text("stale\n")
        r = self.cli("bash", "tools/ux_flows.sh", "bilibili", UX_CHROME="0")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        for name in ("host-lang", "app-lang"):
            self.assertEqual((self.root / name).read_text().strip(), "zh-CN")
        self.assertEqual([p.stem for p in out.glob("*-*.jsonl")], ["bilibili-plain"])
        self.assertTrue(json.loads((out / "summary.json").read_text())["complete"])

    def test_bilibili_waits_for_title_and_preserves_locale(self):
        self.fake_ux()
        self.stub("pion-host", 'echo "$FV_LANG" > host-lang\necho "{}" > "$FV_STATE_DIR/host.json"')
        r = self.cli("bash", "tools/ux_flows.sh", "bilibili", UX_CHROME="0", FV_LANG="en-US")
        self.assertEqual(r.returncode, 1)
        self.assertIn("initial title", r.stderr)
        self.assertEqual((self.root / "host-lang").read_text().strip(), "en-US")
        self.assertFalse((self.root / "app-lang").exists())

    def test_chrome_empty_or_failed_is_propagated(self):
        self.fake_ux()
        for body in ("exit 0", """echo 'UX {"flow":"bilibili","variant":"chrome","ev":"ready","t":1}'; exit 7"""):
            self.stub("node", body)
            r = self.cli("bash", "tools/ux_flows.sh", "bilibili", UX_CHROME="1")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("Chrome baseline", r.stderr)
            self.assertIn("INCOMPLETE", r.stdout)

    def test_sp3_host_must_finish_without_errors(self):
        self.stub("runner", 'echo "$DATA"')
        for data, error in [("", "no Speedometer result"), (json.dumps(dict(VALID, state="running")), "running"),
                            (json.dumps(dict(VALID, error="One or more subtests produced no duration")), "no duration"),
                            (json.dumps(dict(VALID, m=[])), "no metrics"), (json.dumps(dict(VALID, m=[["bad", 0]])), "invalid")]:
            r = self.cli("bash", "tools/sp3.sh", FV_ONLY="1", DATA=data)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(error, r.stderr)
            self.assertNotIn(" ms", r.stdout)

    def test_sp3_chrome_required_unless_host_only(self):
        self.stub("runner", 'echo "$HOST"')
        self.stub("node", 'echo "$BASELINE"')
        self.env.update(HOST=json.dumps(VALID), BASELINE="")
        for only in ("", "0"):
            r = self.cli("bash", "tools/sp3.sh", FV_ONLY=only)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("chrome", r.stderr)
        r = self.cli("bash", "tools/sp3.sh", FV_ONLY="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli("bash", "tools/sp3.sh", BASELINE=json.dumps(VALID))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("x  1.0", r.stdout)

    def card_setup(self):
        # Redirect only the lock operations into this test's private directory.
        for cmd in ("mkdir", "rmdir"):
            self.stub(cmd, f'if [ "$1" = /tmp/fv-scorecard.lock ]; then set -- test-lock; fi\nexec /bin/{cmd} "$@"')
        self.stub("pgrep", '''[ "$*" = "-x pion-wpt|pion-app|pion-host" ] || exit 2
[ "${BUSY:-}" = yes ] || exit 1
echo 123''')
        self.stub("pionc", '''printf '{"git_rev":"%s"}\\n' "$REV"''')
        self.env.update(REV=REV, SCORECARD_MAX_LOAD="999999")
        self.cli("git", "init", "-q").check_returncode()
        self.cli("git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "--allow-empty", "-qm", "fixture").check_returncode()

    def card(self):
        return json.loads(next((self.root / "cards").glob("scorecard-*.json")).read_text())

    def test_scorecard_dry_run(self):
        self.card_setup()
        r = self.cli("bash", "tools/scorecard.sh", "--dry-run", "--skip-idle-check", "--out", "cards")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = self.card()
        self.assertEqual(data["git_sha"], self.cli("git", "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(data["pion_rev"], REV)
        self.assertIsInstance(data["load_1m"], float)
        self.assertTrue(data["hostname"] and data["chrome_enabled"])
        self.assertFalse(data["complete"])
        self.assertEqual(set(data["pillars"]), {"ux", "sp3", "flows", "wpt"})
        self.assertEqual(r.stdout.count("\n"), 1)

    def test_busy_process_load_and_lock(self):
        self.card_setup()
        for env, reason in (({"BUSY": "yes"}, "123"), ({"SCORECARD_MAX_LOAD": "0"}, "load_1m")):
            r = self.cli("bash", "tools/scorecard.sh", "--dry-run", **env)
            self.assertEqual(r.returncode, 75, r.stderr)
            self.assertIn(reason, r.stderr)
            self.assertFalse((self.root / "test-lock").exists())
        (self.root / "test-lock").mkdir()
        r = self.cli("bash", "tools/scorecard.sh", "--dry-run")
        self.assertEqual(r.returncode, 75)
        self.assertTrue((self.root / "test-lock").is_dir())

    def test_compiler_must_report_full_pin(self):
        self.card_setup()
        for rev in (REV[:8], "1" * 40):
            r = self.cli("bash", "tools/scorecard.sh", "--ux", PIONC="pionc", REV=rev)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(REV, r.stderr)

    def test_pillar_logs_and_incompleteness(self):
        self.card_setup()
        self.fake_ux()
        self.stub("runner", 'echo "$DATA"')
        args = ("bash", "tools/scorecard.sh", "--no-chrome", "--out", "cards")
        r = self.cli(*args, "--ux", "bilibili", "--sp3", DATA=json.dumps(VALID))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(self.card()["complete"])
        self.assertFalse(self.card()["chrome_enabled"])
        for name in ("ux", "sp3"):
            p = self.card()["pillars"][name]
            self.assertEqual(p["status"], "ok")
            self.assertTrue((self.root / p["log"]).is_file())
        (self.root / "tools/flows.sh").write_text("echo '2 of 3 flows passed'\n")
        self.stub("pion-app", """echo 'UX {"ev":"done","t":1}'""")
        r = self.cli(*args, "--ux", "bilibili", "--flows", "--wpt")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertFalse(self.card()["complete"])
        self.assertEqual({k: v["status"] for k, v in self.card()["pillars"].items()},
                         {"ux": "incomplete", "sp3": "skipped", "flows": "incomplete", "wpt": "failed"})

    def test_all_pillars_and_wpt_zero_results(self):
        self.card_setup()
        self.fake_ux()
        self.stub("runner", 'echo "$DATA"')
        self.stub("node", """if [ "$1" = tools/sp3_chrome.mjs ]; then echo "$DATA"; exit; fi
echo 'UX {"flow":"bilibili","variant":"chrome","ev":"ready","t":1}'
echo 'UX {"flow":"bilibili","variant":"chrome","ev":"timeline","label":"previous","paint":4,"loaded":2,"done":4}'""")
        (self.root / "tools/flows.sh").write_text("echo '3 of 3 flows passed'\n")
        (self.root / "tools/wpt.py").write_text("""import os, sys
from pathlib import Path
assert sys.argv[1:4] == ["--compare", "base.json", "summary.json"]
assert sys.argv[5:] == ["css", "html"]
Path(sys.argv[4]).write_text(os.environ["ROWS"])
print("WPT results")
""")
        args = ("bash", "tools/scorecard.sh", "--all", "--ux", "bilibili", "--out", "cards")
        self.env.update(WPT_SUMMARY="summary.json", WPT_COMPARE="base.json", WPT_DIRS="css html", DATA=json.dumps(VALID))
        r = self.cli(*args, ROWS='[["/css/a",[1,2],1,2]]')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(self.card()["complete"])
        self.assertEqual({p["status"] for p in self.card()["pillars"].values()}, {"ok"})
        r = self.cli("bash", "tools/scorecard.sh", "--wpt", "--out", "cards", ROWS='[["/css/a",[1,2],0,0]]')
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.card()["pillars"]["wpt"]["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
