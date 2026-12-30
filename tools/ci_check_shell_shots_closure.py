#!/usr/bin/env python3
"""Verify pion-shell-shots.yml covers the full local transitive closure of shell_shots.

Checks that every local pion/ package directory reachable from pion/cmd/shell_shots/pion.toml
(and required icon/dep/workflow inputs) is listed in:
  - on.push.paths in .github/workflows/pion-shell-shots.yml
  - on.pull_request.paths in .github/workflows/pion-shell-shots.yml
  - the pion-cas-shots-v3 cache key hashFiles(...) expressions
"""
from __future__ import annotations

import pathlib
import re
import sys
from typing import Dict, List, Sequence, Set, Tuple

REQUIRED_NON_PKG_PATHS = (
    "tools/deps.env",
    "tools/deps_icons.sh",
    "tools/icon_map.txt",
    "tools/gen_icon_pack.py",
    "tools/icon_pack_empty/**",
    ".github/workflows/pion-shell-shots.yml",
)


def discover_local_closure(repo_root: pathlib.Path) -> List[str]:
    start = (repo_root / "pion/cmd/shell_shots/pion.toml").resolve()
    if not start.is_file():
        raise ValueError(f"Missing manifest: {start}")
    deps_root = (repo_root / "deps").resolve()
    root_resolved = repo_root.resolve()
    visited: Set[pathlib.Path] = set()
    closure: List[str] = []
    queue: List[pathlib.Path] = [start]

    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        rel_dir = cur.parent.relative_to(root_resolved).as_posix()
        closure.append(rel_dir)
        txt = "\n".join(
            line
            for line in cur.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        for m in re.finditer(r'path\s*=\s*"([^"]+)"', txt):
            target = (cur.parent / m.group(1)).resolve()
            try:
                target.relative_to(deps_root)
                continue
            except ValueError:
                pass
            cand = target / "pion.toml"
            if not cand.is_file():
                raise ValueError(
                    f"Unresolved local dependency {m.group(1)!r} in {rel_dir}/pion.toml"
                )
            queue.append(cand.resolve())

    return sorted(set(closure))


def _strip_quotes(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def parse_trigger_paths(workflow_text: str) -> Dict[str, List[str]]:
    lines = workflow_text.splitlines()
    in_on = False
    section = None
    in_paths = False
    paths_indent = -1
    result: Dict[str, List[str]] = {"push": [], "pull_request": []}

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_on = stripped == "on:"
            section = None
            in_paths = False
            continue
        if not in_on:
            continue
        if indent == 2:
            if stripped == "push:":
                section = "push"
            elif stripped == "pull_request:":
                section = "pull_request"
            else:
                section = None
            in_paths = False
            continue
        if section is None:
            continue
        if indent == 4:
            in_paths = stripped == "paths:"
            paths_indent = indent
            continue
        if in_paths and indent > paths_indent:
            if stripped.startswith("- "):
                item = stripped[2:].split("#", 1)[0].strip()
                result[section].append(_strip_quotes(item))
        elif in_paths and indent <= paths_indent:
            in_paths = False

    return result


def parse_cas_shots_hash_patterns(workflow_text: str) -> List[str]:
    key_match = re.search(r"(?m)^\s*key:\s*pion-cas-shots-v3-.*$", workflow_text)
    if not key_match:
        raise ValueError("Missing pion-cas-shots-v3 cache key line")
    key_line = key_match.group(0)
    patterns: List[str] = []
    for hm in re.finditer(r"hashFiles\(([^)]*)\)", key_line):
        for arg in hm.group(1).split(","):
            val = _strip_quotes(arg)
            if val:
                patterns.append(val)
    return patterns


def check_closure(repo_root: pathlib.Path) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    wf_path = repo_root / ".github/workflows/pion-shell-shots.yml"
    if not wf_path.is_file():
        return False, [f"Missing workflow: {wf_path}"]

    wf_txt = wf_path.read_text(encoding="utf-8")
    closure_dirs = discover_local_closure(repo_root)
    trigger_paths = parse_trigger_paths(wf_txt)
    cas_patterns = set(parse_cas_shots_hash_patterns(wf_txt))

    for ev in ("push", "pull_request"):
        ev_paths = set(trigger_paths.get(ev, []))
        for pkg_dir in closure_dirs:
            expected = f"{pkg_dir}/**"
            if expected not in ev_paths:
                errors.append(
                    f"pion-shell-shots.yml on.{ev}.paths missing local closure entry: {expected}"
                )
        for req in REQUIRED_NON_PKG_PATHS:
            if req not in ev_paths:
                errors.append(
                    f"pion-shell-shots.yml on.{ev}.paths missing required input: {req}"
                )

    for pkg_dir in closure_dirs:
        expected = f"{pkg_dir}/**"
        if expected not in cas_patterns:
            errors.append(
                f"pion-cas-shots-v3 hashFiles(...) missing local closure entry: {expected}"
            )

    return len(errors) == 0, errors


def main(argv: Sequence[str]) -> int:
    root = pathlib.Path(argv[1] if len(argv) > 1 else ".").resolve()
    ok, errors = check_closure(root)
    if not ok:
        for err in errors:
            print(f"shell-shots closure gate failed: {err}", file=sys.stderr)
        return 1
    closure_dirs = discover_local_closure(root)
    print(
        f"shell-shots closure gate passed: {len(closure_dirs)} local manifests covered "
        f"in push.paths, pull_request.paths, and pion-cas-shots-v3 ({', '.join(closure_dirs)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
