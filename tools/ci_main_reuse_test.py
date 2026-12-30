#!/usr/bin/env python3
"""Unit tests for tools/ci_main_reuse.py and tools/ci_check_shell_shots_closure.py."""
from __future__ import annotations

import datetime
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

TOOLS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_check_shell_shots_closure as closure_mod
import ci_main_reuse as reuse_mod

BEFORE = "a" * 40
HEAD = "b" * 40
PR_HEAD = "c" * 40
TREE = "d" * 40
OTHER_TREE = "e" * 40
REPO = "AFK-surf/farview"
NOW = datetime.datetime(2026, 12, 30, 17, 0, 0, tzinfo=datetime.timezone.utc)


def _iso(hours_ago: float) -> str:
    return (NOW - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _base_api(
    *,
    pr_runs=None,
    pr_tree=TREE,
    pr_jobs=None,
    mac_cache_age_h=1.0,
    lin_cache_age_h=1.0,
    include_mac_cache=True,
    include_lin_cache=True,
    main_runs=None,
    main_jobs_by_id=None,
    compare_payload=None,
):
    if pr_runs is None:
        pr_runs = [
            {
                "id": 200,
                "conclusion": "success",
                "created_at": _iso(1.0),
                "head_sha": PR_HEAD,
                "head_repository": {"full_name": REPO},
            }
        ]
    if pr_jobs is None:
        pr_jobs = [
            {"name": "Pion (macos-arm64)", "conclusion": "success"},
            {"name": "Pion (linux-x64)", "conclusion": "success"},
        ]
    if main_runs is None:
        main_runs = [
            {"id": 100, "created_at": _iso(1.0)},
            {"id": 99, "created_at": _iso(2.0)},
        ]
    if main_jobs_by_id is None:
        main_jobs_by_id = {
            100: [
                {"name": "Pion (macos-arm64)", "conclusion": "success"},
                {"name": "Pion (linux-x64)", "conclusion": "success"},
            ],
            99: [
                {"name": "Pion (macos-arm64)", "conclusion": "success"},
                {"name": "Pion (linux-x64)", "conclusion": "success"},
            ],
        }

    def api_get(endpoint: str):
        if endpoint.startswith(f"repos/{REPO}/compare/"):
            if compare_payload is None:
                return {"status": "ahead", "files": [{"filename": "pion/packages/page/page.pion"}]}
            return compare_payload
        if endpoint == f"repos/{REPO}/commits/{HEAD}":
            return {"commit": {"tree": {"sha": TREE}}}
        if endpoint == f"repos/{REPO}/commits/{PR_HEAD}":
            return {"commit": {"tree": {"sha": pr_tree}}}
        if "workflows/pion-ci.yml/runs?event=pull_request" in endpoint:
            return {"workflow_runs": pr_runs}
        if endpoint.startswith(f"repos/{REPO}/actions/runs/200/jobs"):
            return {"jobs": pr_jobs}
        if endpoint.startswith(f"repos/{REPO}/actions/caches?"):
            if "pion-cas-v6-macos-arm64-" in endpoint:
                return {
                    "actions_caches": (
                        [
                            {
                                "key": "pion-cas-v6-macos-arm64-abc",
                                "ref": "refs/heads/main",
                                "created_at": _iso(mac_cache_age_h),
                            }
                        ]
                        if include_mac_cache
                        else []
                    )
                }
            if "pion-cas-v6-linux-x64-" in endpoint:
                return {
                    "actions_caches": (
                        [
                            {
                                "key": "pion-cas-v6-linux-x64-abc",
                                "ref": "refs/heads/main",
                                "created_at": _iso(lin_cache_age_h),
                            }
                        ]
                        if include_lin_cache
                        else []
                    )
                }
        if "workflows/pion-ci.yml/runs?event=push&branch=main" in endpoint:
            return {"workflow_runs": main_runs}
        for rid, jobs in main_jobs_by_id.items():
            if endpoint.startswith(f"repos/{REPO}/actions/runs/{rid}/jobs"):
                return {"jobs": jobs}
        raise AssertionError(f"Unexpected endpoint: {endpoint}")

    return api_get


def _no_git(_args):
    return None


class MainReuseTests(unittest.TestCase):
    def test_exact_same_tree_hit(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(),
            git_cmd=_no_git,
        )
        self.assertTrue(ok, reason)
        self.assertIn("reused_pr_run:200", reason)

    def test_different_tree_falls_back(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(pr_tree=OTHER_TREE),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_matching_green_pr")

    def test_infra_and_native_changes_fall_back(self):
        paths = [
            "tools/deps.env",
            "./tools/deps.env",
            "tools/deps_pion.sh",
            "tools/deps_icons.sh",
            "tools/node-bundle.sh",
            "tools/ci_prune_caches.sh",
            "native/fetch/fetch.c",
            "pion/packages/net/bridge.c",
            "pion/packages/raster/draw.m",
            "pion/packages/stage/view.mm",
            "pion/packages/webgl/shader.sl",
            "pion/packages/raster/kernel.metal",
            "pion/packages/foo/c_compat/win.h",
            ".github/workflows/pion-ci.yml",
            "tools/ci_main_reuse.py",
        ]
        for p in paths:
            with self.subTest(path=p):
                ok, reason = reuse_mod.evaluate_reuse(
                    repo=REPO,
                    before_sha=BEFORE,
                    head_sha=HEAD,
                    current_run_id="300",
                    now_utc=NOW,
                    api_get=_base_api(compare_payload={"status": "ahead", "files": [{"filename": p}]}),
                    git_cmd=_no_git,
                )
                self.assertFalse(ok)
                self.assertTrue(reason.startswith("infra_changed:"), reason)

    def test_before_zero_or_compare_truncated_falls_back(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=reuse_mod.ZERO_SHA,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "before_missing_or_zero")

        big_files = [{"filename": f"docs/f{i}.md"} for i in range(300)]
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(compare_payload={"status": "ahead", "files": big_files}),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "diff_unavailable:compare_truncated")

    def test_cas_missing_or_stale_falls_back(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(include_mac_cache=False),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertIn("cas_missing:", reason)

        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(lin_cache_age_h=3.5),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertIn("cas_stale:", reason)

    def test_consecutive_skip_limit_expanded_and_unexpanded_template(self):
        runs_3 = [
            {"id": 103, "created_at": _iso(0.2)},
            {"id": 102, "created_at": _iso(0.4)},
            {"id": 101, "created_at": _iso(0.6)},
            {"id": 100, "created_at": _iso(0.8)},
        ]
        jobs_expanded = {
            103: [
                {"name": "Check main tree reuse", "conclusion": "success"},
                {"name": "Pion (macos-arm64)", "conclusion": "skipped"},
                {"name": "Pion (linux-x64)", "conclusion": "skipped"},
            ],
            102: [
                {"name": "Check main tree reuse", "conclusion": "success"},
                {"name": "Pion (${{ matrix.name }})", "conclusion": "skipped"},
            ],
            101: [
                {"name": "Check main tree reuse", "conclusion": "success"},
                {"name": "Pion (${{ matrix.name }})", "conclusion": "skipped"},
            ],
            100: [
                {"name": "Pion (macos-arm64)", "conclusion": "success"},
                {"name": "Pion (linux-x64)", "conclusion": "success"},
            ],
        }
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs_3, main_jobs_by_id=jobs_expanded),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "consecutive_skips:3")

        # 2 consecutive unexpanded template skips followed by full green -> allowed
        runs_2 = runs_3[1:]
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs_2, main_jobs_by_id=jobs_expanded),
            git_cmd=_no_git,
        )
        self.assertTrue(ok, reason)

        # Unexpanded skip without Check main tree reuse == success -> fail-closed
        bad_gate = {
            101: [
                {"name": "Check main tree reuse", "conclusion": "failure"},
                {"name": "Pion (${{ matrix.name }})", "conclusion": "skipped"},
            ],
            100: jobs_expanded[100],
        }
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs_3[2:], main_jobs_by_id=bad_gate),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertIn("prior_main_not_success", reason)

    def test_prior_main_linux_failure_fails_closed(self):
        runs = [{"id": 105, "created_at": _iso(0.3)}]
        jobs = {
            105: [
                {"name": "Pion (macos-arm64)", "conclusion": "success"},
                {"name": "Pion (linux-x64)", "conclusion": "failure"},
            ]
        }
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs, main_jobs_by_id=jobs),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertIn("prior_main_not_success", reason)

    def test_no_prior_full_main_run_fails_closed(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=[], main_jobs_by_id={}),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_prior_full_main_run")

        runs = [{"id": 101, "created_at": _iso(0.2)}, {"id": 100, "created_at": _iso(0.4)}]
        jobs = {
            101: [
                {"name": "Check main tree reuse", "conclusion": "success"},
                {"name": "Pion (${{ matrix.name }})", "conclusion": "skipped"},
            ],
            100: [
                {"name": "Check main tree reuse", "conclusion": "success"},
                {"name": "Pion (${{ matrix.name }})", "conclusion": "skipped"},
            ],
        }
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs, main_jobs_by_id=jobs),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_prior_full_main_run")

    def test_stale_or_missing_created_at_pr_run_rejected(self):
        old_pr = [
            {
                "id": 200,
                "conclusion": "success",
                "created_at": _iso(25.0),
                "head_sha": PR_HEAD,
                "head_repository": {"full_name": REPO},
            }
        ]
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(pr_runs=old_pr),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_matching_green_pr")

        no_ts_pr = [
            {
                "id": 200,
                "conclusion": "success",
                "head_sha": PR_HEAD,
                "head_repository": {"full_name": REPO},
            }
        ]
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(pr_runs=no_ts_pr),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_matching_green_pr")

    def test_prior_main_failure_fails_closed(self):
        runs = [{"id": 105, "created_at": _iso(0.3)}]
        jobs = {105: [{"name": "Pion (macos-arm64)", "conclusion": "failure"}]}
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(main_runs=runs, main_jobs_by_id=jobs),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertIn("prior_main_not_success", reason)

    def test_pr_job_skipped_or_failed_rejected(self):
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(
                pr_jobs=[
                    {"name": "Pion (macos-arm64)", "conclusion": "skipped"},
                    {"name": "Pion (linux-x64)", "conclusion": "success"},
                ]
            ),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_matching_green_pr")

    def test_fork_pr_rejected(self):
        fork_pr = [
            {
                "id": 200,
                "conclusion": "success",
                "created_at": _iso(1.0),
                "head_sha": PR_HEAD,
                "head_repository": {"full_name": "external-user/farview"},
            }
        ]
        ok, reason = reuse_mod.evaluate_reuse(
            repo=REPO,
            before_sha=BEFORE,
            head_sha=HEAD,
            current_run_id="300",
            now_utc=NOW,
            api_get=_base_api(pr_runs=fork_pr),
            git_cmd=_no_git,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "no_matching_green_pr")

    def test_cli_api_error_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = pathlib.Path(td) / "out.txt"
            env = {
                "GITHUB_REPOSITORY": REPO,
                "GITHUB_SHA": HEAD,
                "BEFORE_SHA": BEFORE,
                "CURRENT_RUN_ID": "300",
                "GH_TOKEN": "dummy",
                "GITHUB_OUTPUT": str(out_file),
            }

            def boom(_endpoint: str):
                raise TimeoutError("simulated timeout")

            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                reuse_mod, "make_api_getter", return_value=boom
            ):
                rc = reuse_mod.main([])
            self.assertEqual(rc, 0)
            txt = out_file.read_text(encoding="utf-8")
            self.assertIn("reuse_skip=false", txt)
            self.assertIn("TimeoutError", txt)


class ShellShotsClosureTests(unittest.TestCase):
    def test_repo_closure_passes(self):
        ok, errors = closure_mod.check_closure(REPO_ROOT)
        self.assertTrue(ok, errors)

    def _make_fixture(self, root: pathlib.Path, push_extra=(), pr_extra=(), cas_extra=()):
        (root / "pion/cmd/shell_shots").mkdir(parents=True)
        (root / "pion/packages/shell_ui").mkdir(parents=True)
        (root / "pion/packages/new_dep").mkdir(parents=True)
        (root / ".github/workflows").mkdir(parents=True)
        (root / "pion/cmd/shell_shots/pion.toml").write_text(
            '[dependencies]\nshell_ui = { path = "../../packages/shell_ui" }\n',
            encoding="utf-8",
        )
        (root / "pion/packages/shell_ui/pion.toml").write_text(
            '[dependencies]\n'
            '# commented_out = { path = "../missing_commented" }\n'
            '  # indented_comment = { path = "../missing_indented" }\n'
            'new_dep = { path = "../new_dep" }\n',
            encoding="utf-8",
        )
        (root / "pion/packages/new_dep/pion.toml").write_text(
            '[package]\nname = "new_dep"\n',
            encoding="utf-8",
        )
        base_paths = [
            "pion/cmd/shell_shots/**",
            "pion/packages/shell_ui/**",
            "tools/deps.env",
            "tools/deps_icons.sh",
            "tools/icon_map.txt",
            "tools/gen_icon_pack.py",
            "tools/icon_pack_empty/**",
            ".github/workflows/pion-shell-shots.yml",
        ]
        push_list = "\n".join(f"      - '{p}'" for p in [*base_paths, *push_extra])
        pr_list = "\n".join(f"      - '{p}'" for p in [*base_paths, *pr_extra])
        cas_list = ", ".join(
            f"'{p}'"
            for p in ["pion/cmd/shell_shots/**", "pion/packages/shell_ui/**", *cas_extra]
        )
        wf = (
            "on:\n"
            "  push:\n"
            "    branches: [main]\n"
            "    paths:\n"
            f"{push_list}\n"
            "  pull_request:\n"
            "    branches: [main]\n"
            "    paths:\n"
            f"{pr_list}\n"
            "jobs:\n"
            "  shell-shots:\n"
            "    steps:\n"
            "        with:\n"
            f"          key: pion-cas-shots-v3-mac-${{{{ hashFiles({cas_list}) }}}}\n"
        )
        (root / ".github/workflows/pion-shell-shots.yml").write_text(wf, encoding="utf-8")

    def test_missing_new_dep_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._make_fixture(root)
            ok, errors = closure_mod.check_closure(root)
            self.assertFalse(ok)
            self.assertEqual(len(errors), 3)

    def test_push_only_missing_pr_and_cas_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._make_fixture(root, push_extra=["pion/packages/new_dep/**"])
            ok, errors = closure_mod.check_closure(root)
            self.assertFalse(ok)
            self.assertEqual(len(errors), 2)

    def test_missing_cas_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._make_fixture(
                root,
                push_extra=["pion/packages/new_dep/**"],
                pr_extra=["pion/packages/new_dep/**"],
            )
            ok, errors = closure_mod.check_closure(root)
            self.assertFalse(ok)
            self.assertEqual(len(errors), 1)
            self.assertIn("pion-cas-shots-v3", errors[0])

    def test_all_covered_passes(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._make_fixture(
                root,
                push_extra=["pion/packages/new_dep/**"],
                pr_extra=["pion/packages/new_dep/**"],
                cas_extra=["pion/packages/new_dep/**"],
            )
            ok, errors = closure_mod.check_closure(root)
            self.assertTrue(ok, errors)


if __name__ == "__main__":
    unittest.main()
