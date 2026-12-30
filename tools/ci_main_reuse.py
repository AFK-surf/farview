#!/usr/bin/env python3
"""Decide whether a push to main can safely skip full pion-ci execution.

A push to main may reuse a prior green pull_request run of pion-ci.yml only when
all of the following hold (otherwise fail-closed with reuse_skip=false):
  1. The push diff (before..after) is known and complete (< 300 files) and does
     not touch toolchain, native, C/C++ shim, or CI-control paths.
  2. A completed successful pull_request run of pion-ci.yml from the same
     repository (not a fork), created at most REUSE_MAX_PR_AGE_HOURS (24h) ago,
     has the exact same Git tree SHA as GITHUB_SHA and both
     "Pion (macos-arm64)" and "Pion (linux-x64)" finished with "success".
  3. Main-branch CAS caches for both macos-arm64 and linux-x64 exist and the
     newest entry in each family is at most REUSE_MAX_CACHE_AGE_HOURS (3h) old.
  4. Fewer than REUSE_MAX_CONSECUTIVE_SKIPS (3) immediately preceding completed
     push runs on main were skipped, and a full green main run is seen before
     the scan ends (no unrefreshed failure/cancel or missing full baseline).

Uses only the Python standard library. Every error or budget expiry fails closed.
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ZERO_SHA = "0" * 40
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
REQUIRED_PR_JOBS = ("Pion (macos-arm64)", "Pion (linux-x64)")
UNEXPANDED_MATRIX_NAMES = ("Pion (${{ matrix.name }})", "pion", "Pion ()")
REUSE_GATE_JOB_NAME = "Check main tree reuse"
BAD_JOB_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled", "action_required"})
CAS_PREFIXES = ("pion-cas-v6-macos-arm64-", "pion-cas-v6-linux-x64-")
INFRA_EXACT_PATHS = frozenset(
    {
        "tools/deps.env",
        "tools/deps_pion.sh",
        "tools/deps_icons.sh",
        "tools/node-bundle.sh",
        "tools/ci_prune_caches.sh",
        ".github/workflows/pion-ci.yml",
        "tools/ci_main_reuse.py",
    }
)
PION_NATIVE_SUFFIXES = (".c", ".cc", ".h", ".hpp", ".m", ".mm", ".sl", ".metal")
DEFAULT_MAX_PR_AGE_HOURS = 24.0
DEFAULT_MAX_CACHE_AGE_HOURS = 3.0
DEFAULT_MAX_CONSECUTIVE_SKIPS = 3
DEFAULT_API_TIMEOUT_S = 15.0
DEFAULT_TOTAL_BUDGET_S = 30.0
MAX_CANDIDATE_PR_LOOKUPS = 12


def sanitize_reason(reason: str) -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", str(reason)).strip()
    return cleaned[:200] or "unknown"


def is_infra_or_native_path(path: str) -> bool:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if p in INFRA_EXACT_PATHS:
        return True
    if p.startswith("native/"):
        return True
    if p.startswith("pion/") and p.endswith(PION_NATIVE_SUFFIXES):
        return True
    parts = p.split("/")
    if "c_compat" in parts[:-1]:
        return True
    return False


def parse_iso_utc(raw: str) -> datetime.datetime:
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _write_output(path: str, reuse_skip: bool, reason: str) -> None:
    if not path:
        return
    val = "true" if reuse_skip else "false"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"reuse_skip={val}\n")
        fh.write(f"reuse_reason={sanitize_reason(reason)}\n")


def _default_git_cmd(args: Sequence[str]) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


class BudgetExpired(RuntimeError):
    pass


def make_api_getter(
    token: str,
    timeout_s: float,
    deadline: float,
) -> Callable[[str], Any]:
    def api_get(endpoint: str) -> Any:
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            raise BudgetExpired("api budget exhausted")
        req_timeout = min(timeout_s, max(1.0, remaining))
        url = f"https://api.github.com/{endpoint.lstrip('/')}"
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "User-Agent": "farview-ci-main-reuse",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            raw = resp.read().decode("utf-8")
        return json.loads(raw)

    return api_get


def get_changed_files(
    repo: str,
    before_sha: str,
    head_sha: str,
    api_get: Callable[[str], Any],
    git_cmd: Callable[[Sequence[str]], Optional[str]],
) -> Tuple[Optional[List[str]], str]:
    diff_out = git_cmd(["diff", "--name-only", before_sha, head_sha])
    if diff_out is not None:
        files = [line.strip() for line in diff_out.splitlines() if line.strip()]
        return files, "git"

    comp = api_get(f"repos/{repo}/compare/{before_sha}...{head_sha}")
    if not isinstance(comp, dict):
        return None, "compare_invalid_payload"
    if comp.get("status") == "diverged":
        return None, "compare_diverged"
    files_raw = comp.get("files")
    if not isinstance(files_raw, list):
        return None, "compare_missing_files"
    if len(files_raw) >= 300:
        return None, "compare_truncated"
    out: List[str] = []
    for item in files_raw:
        if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
            return None, "compare_invalid_file_entry"
        out.append(item["filename"])
        prev = item.get("previous_filename")
        if isinstance(prev, str) and prev:
            out.append(prev)
    return out, "api"


def get_commit_tree_sha(
    repo: str,
    sha: str,
    api_get: Callable[[str], Any],
    git_cmd: Callable[[Sequence[str]], Optional[str]],
) -> Optional[str]:
    local_tree = git_cmd(["rev-parse", "--verify", f"{sha}^{{tree}}"])
    if local_tree and HEX_SHA_RE.match(local_tree):
        return local_tree.lower()
    commit = api_get(f"repos/{repo}/commits/{sha}")
    if not isinstance(commit, dict):
        return None
    tree_obj = (commit.get("commit") or {}).get("tree")
    tree_sha = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
    if isinstance(tree_sha, str) and HEX_SHA_RE.match(tree_sha):
        return tree_sha.lower()
    return None


def find_matching_green_pr_run(
    repo: str,
    target_tree: str,
    now_utc: datetime.datetime,
    max_pr_age_hours: float,
    api_get: Callable[[str], Any],
    git_cmd: Callable[[Sequence[str]], Optional[str]],
) -> Tuple[Optional[int], str]:
    data = api_get(
        f"repos/{repo}/actions/workflows/pion-ci.yml/runs"
        "?event=pull_request&status=success&per_page=50"
    )
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        return None, "pr_runs_invalid_payload"

    max_age = datetime.timedelta(hours=max_pr_age_hours)
    lookups = 0
    seen_shas = set()
    for run in runs:
        if not isinstance(run, dict):
            continue
        if run.get("conclusion") != "success":
            continue
        created_at = run.get("created_at")
        if not isinstance(created_at, str) or not created_at.strip():
            continue
        try:
            run_age = now_utc - parse_iso_utc(created_at)
        except ValueError:
            continue
        if run_age > max_age:
            continue
        head_repo = run.get("head_repository")
        if not isinstance(head_repo, dict):
            continue
        full_name = head_repo.get("full_name")
        if not isinstance(full_name, str) or full_name.lower() != repo.lower():
            continue
        head_sha = run.get("head_sha")
        run_id = run.get("id")
        if not isinstance(head_sha, str) or not HEX_SHA_RE.match(head_sha):
            continue
        if not isinstance(run_id, int):
            continue
        if head_sha in seen_shas:
            continue
        seen_shas.add(head_sha)
        if lookups >= MAX_CANDIDATE_PR_LOOKUPS:
            break
        lookups += 1
        pr_tree = get_commit_tree_sha(repo, head_sha, api_get, git_cmd)
        if pr_tree != target_tree:
            continue
        jobs_data = api_get(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=50")
        jobs = jobs_data.get("jobs") if isinstance(jobs_data, dict) else None
        if not isinstance(jobs, list):
            return None, "pr_jobs_invalid_payload"
        by_name: Dict[str, Optional[str]] = {}
        for job in jobs:
            if isinstance(job, dict) and isinstance(job.get("name"), str):
                by_name[job["name"]] = job.get("conclusion")
        missing_or_bad = [
            name for name in REQUIRED_PR_JOBS if by_name.get(name) != "success"
        ]
        if missing_or_bad:
            continue
        return run_id, "ok"

    return None, "no_matching_green_pr"


def check_cas_freshness(
    repo: str,
    now_utc: datetime.datetime,
    max_age_hours: float,
    api_get: Callable[[str], Any],
) -> Tuple[bool, str]:
    max_age = datetime.timedelta(hours=max_age_hours)
    for prefix in CAS_PREFIXES:
        q = urllib.parse.urlencode(
            {"ref": "refs/heads/main", "key": prefix, "per_page": 100}
        )
        data = api_get(f"repos/{repo}/actions/caches?{q}")
        caches = data.get("actions_caches") if isinstance(data, dict) else None
        if not isinstance(caches, list):
            return False, f"cas_invalid_payload:{prefix}"
        matched = [
            c
            for c in caches
            if isinstance(c, dict)
            and c.get("ref") == "refs/heads/main"
            and isinstance(c.get("key"), str)
            and c["key"].startswith(prefix)
            and isinstance(c.get("created_at"), str)
        ]
        if not matched:
            return False, f"cas_missing:{prefix}"
        newest = max(parse_iso_utc(c["created_at"]) for c in matched)
        age = now_utc - newest
        if age > max_age:
            return False, f"cas_stale:{prefix}:{age.total_seconds() / 3600.0:.2f}h"
    return True, "ok"


def check_consecutive_skips(
    repo: str,
    current_run_id: str,
    max_skips: int,
    api_get: Callable[[str], Any],
) -> Tuple[bool, str]:
    data = api_get(
        f"repos/{repo}/actions/workflows/pion-ci.yml/runs"
        "?event=push&branch=main&status=completed&per_page=15"
    )
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        return False, "main_runs_invalid_payload"

    prior = [
        r
        for r in runs
        if isinstance(r, dict)
        and isinstance(r.get("id"), int)
        and str(r["id"]) != str(current_run_id)
        and isinstance(r.get("created_at"), str)
    ]
    prior.sort(key=lambda r: r["created_at"], reverse=True)

    skips = 0
    for run in prior[:max_skips]:
        rid = run["id"]
        jobs_data = api_get(f"repos/{repo}/actions/runs/{rid}/jobs?per_page=50")
        jobs = jobs_data.get("jobs") if isinstance(jobs_data, dict) else None
        if not isinstance(jobs, list):
            return False, f"main_jobs_invalid_payload:{rid}"
        by_name = {
            j["name"]: j.get("conclusion")
            for j in jobs
            if isinstance(j, dict) and isinstance(j.get("name"), str)
        }
        if all(by_name.get(name) == "success" for name in REQUIRED_PR_JOBS):
            return True, f"ok:prior_skips={skips}"

        reuse_ok = by_name.get(REUSE_GATE_JOB_NAME) == "success"
        no_bad_jobs = not any(
            concl in BAD_JOB_CONCLUSIONS for concl in by_name.values()
        )
        expanded_skipped = all(
            by_name.get(name) == "skipped" for name in REQUIRED_PR_JOBS
        )
        # When a matrix job is skipped at job-level `if:`, GitHub Actions emits
        # the unexpanded template name rather than per-matrix-entry job names.
        unexpanded_skipped = all(
            name not in by_name for name in REQUIRED_PR_JOBS
        ) and any(
            by_name.get(tpl) == "skipped" for tpl in UNEXPANDED_MATRIX_NAMES
        )
        if reuse_ok and no_bad_jobs and (expanded_skipped or unexpanded_skipped):
            skips += 1
            if skips >= max_skips:
                return False, f"consecutive_skips:{skips}"
            continue
        status_summary = ",".join(
            f"{name}={by_name.get(name)}" for name in REQUIRED_PR_JOBS
        )
        return False, f"prior_main_not_success:{rid}:{status_summary}"

    return False, "no_prior_full_main_run"


def evaluate_reuse(
    *,
    repo: str,
    before_sha: str,
    head_sha: str,
    current_run_id: str,
    now_utc: datetime.datetime,
    api_get: Callable[[str], Any],
    git_cmd: Callable[[Sequence[str]], Optional[str]] = _default_git_cmd,
    max_pr_age_hours: float = DEFAULT_MAX_PR_AGE_HOURS,
    max_cache_age_hours: float = DEFAULT_MAX_CACHE_AGE_HOURS,
    max_consecutive_skips: int = DEFAULT_MAX_CONSECUTIVE_SKIPS,
) -> Tuple[bool, str]:
    if not repo or "/" not in repo:
        return False, "invalid_repository"
    if not head_sha or not HEX_SHA_RE.match(head_sha):
        return False, "invalid_head_sha"
    if not before_sha or before_sha == ZERO_SHA or not HEX_SHA_RE.match(before_sha):
        return False, "before_missing_or_zero"

    changed, diff_src = get_changed_files(repo, before_sha, head_sha, api_get, git_cmd)
    if changed is None:
        return False, f"diff_unavailable:{diff_src}"
    for path in changed:
        if is_infra_or_native_path(path):
            return False, f"infra_changed:{path}"

    target_tree = get_commit_tree_sha(repo, head_sha, api_get, git_cmd)
    if not target_tree:
        return False, "target_tree_unavailable"

    matched_run_id, pr_reason = find_matching_green_pr_run(
        repo, target_tree, now_utc, max_pr_age_hours, api_get, git_cmd
    )
    if matched_run_id is None:
        return False, pr_reason

    cas_ok, cas_reason = check_cas_freshness(repo, now_utc, max_cache_age_hours, api_get)
    if not cas_ok:
        return False, cas_reason

    skips_ok, skips_reason = check_consecutive_skips(
        repo, current_run_id, max_consecutive_skips, api_get
    )
    if not skips_ok:
        return False, skips_reason

    return True, f"reused_pr_run:{matched_run_id}:tree:{target_tree[:12]}"


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ = argv
    out_path = os.environ.get("GITHUB_OUTPUT", "")
    reuse_skip = False
    reason = "init"
    try:
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        head_sha = os.environ.get("GITHUB_SHA", "").strip()
        before_sha = os.environ.get("BEFORE_SHA", "").strip()
        current_run_id = os.environ.get("CURRENT_RUN_ID", "").strip()
        token = os.environ.get("GH_TOKEN", "").strip()
        if not token:
            reason = "missing_token"
        else:
            timeout_s = float(os.environ.get("REUSE_API_TIMEOUT", DEFAULT_API_TIMEOUT_S))
            budget_s = float(os.environ.get("REUSE_TOTAL_BUDGET", DEFAULT_TOTAL_BUDGET_S))
            max_pr_age_h = float(
                os.environ.get("REUSE_MAX_PR_AGE_HOURS", DEFAULT_MAX_PR_AGE_HOURS)
            )
            max_age_h = float(
                os.environ.get("REUSE_MAX_CACHE_AGE_HOURS", DEFAULT_MAX_CACHE_AGE_HOURS)
            )
            max_skips = int(
                os.environ.get(
                    "REUSE_MAX_CONSECUTIVE_SKIPS", DEFAULT_MAX_CONSECUTIVE_SKIPS
                )
            )
            deadline = time.monotonic() + min(budget_s, 30.0)
            api_get = make_api_getter(token, min(timeout_s, 15.0), deadline)
            reuse_skip, reason = evaluate_reuse(
                repo=repo,
                before_sha=before_sha,
                head_sha=head_sha,
                current_run_id=current_run_id,
                now_utc=datetime.datetime.now(datetime.timezone.utc),
                api_get=api_get,
                max_pr_age_hours=max_pr_age_h,
                max_cache_age_hours=max_age_h,
                max_consecutive_skips=max_skips,
            )
    except Exception as exc:  # fail-closed on any unexpected error or timeout
        reuse_skip = False
        reason = f"error:{type(exc).__name__}:{exc}"

    reason = sanitize_reason(reason)
    print(f"main-reuse: reuse_skip={str(reuse_skip).lower()} reason={reason}")
    _write_output(out_path, reuse_skip, reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
