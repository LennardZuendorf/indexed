#!/usr/bin/env python3
"""Decide which checks a change needs, and whether the CI run passed.

Each part is a CI job and, except ``bench``, a Task command of the same name.

``detect`` writes the parts to ``$GITHUB_OUTPUT``; ``gate`` judges the job
results in ``$NEEDS``; ``check`` runs the parts locally through Task.
The rules say what may be skipped: a path no rule names runs everything.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from fnmatch import fnmatchcase

PARTS = ("lint", "spec", "audit", "test", "e2e", "eval", "bench")
# Both compare a PR's merge commit with its first parent.
PR_ONLY = frozenset({"eval", "bench"})
# The comparison lives in the benchmark action, so there is no Task command.
CI_ONLY = frozenset({"bench"})
EVERYTHING = frozenset(PARTS)
CODE = frozenset({"lint", "test", "e2e"})
TESTS = frozenset({"lint", "test"})

# First match wins. `*` also matches "/".
RULES: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    # Saved results the benchmark action commits to a PR.
    ((".benchmarks/baselines/*",), frozenset()),
    # Build config, lockfiles, the CI itself and the checker.
    (
        (
            "pyproject.toml",
            "uv.lock",
            ".python-version",
            "Taskfile.yml",
            ".github/workflows/ci.yml",
            "scripts/changes.py",
        ),
        EVERYTHING,
    ),
    # Shared test helpers reach every code check.
    (
        (
            "tests/__init__.py",
            "*conftest.py",
            "tests/_*.py",
            "tests/*/_*storage.py",
        ),
        CODE | {"eval", "bench"},
    ),
    # A unit test parses the indexed.toml example in this spec.
    (
        ("docs/spec/features/project-init/product.md",),
        frozenset({"spec", "lint", "test"}),
    ),
    (("docs/spec/*", "docs/superpowers/*"), frozenset({"spec"})),
    # Prose that nothing tests.
    (
        (
            "docs/*",
            "README.md",
            "AGENTS.md",
            "CLAUDE.md",
            "WARP.md",
            "LICENSE",
            ".coderabbit.yaml",
            ".env.example",
            ".github/dependabot.yml",
        ),
        frozenset(),
    ),
    (
        (".github/workflows/weekly.yml", ".github/workflows/python-release-ci.yml"),
        frozenset({"lint"}),
    ),
    # Developer evaluation: unit and integration tests read it, the gate not.
    (("eval/developer/*",), frozenset({"test"})),
    (("scripts/developer_eval_*.py", "scripts/measure_history.py"), TESTS),
    # Retrieval inputs.
    (("eval/*",), frozenset({"test", "eval"})),
    (("tests/eval/*",), frozenset({"lint", "eval"})),
    (
        (
            "tests/unit/indexed/eval/*",
            "tests/unit/test_benchmark_ab.py",
            "scripts/build_eval_corpus.py",
            "scripts/benchmark_ab.py",
            "scripts/eval_ab_run.py",
            ".github/scripts/*",
        ),
        TESTS | {"eval"},
    ),
    (
        (
            "src/indexed/core/*",
            "src/indexed/parsing/*",
            "src/indexed/connectors/files/files_document_converter.py",
        ),
        CODE | {"eval", "bench"},
    ),
    (("src/indexed/eval/*", "src/indexed/connectors/*"), CODE | {"eval"}),
    # The config CLI is loaded by the timed code but never runs in it.
    (("src/indexed/config/cli.py", "src/indexed/config/commands/*"), CODE),
    # The rest of what `index search` runs, which the e2e benchmark times.
    (
        (
            "src/indexed/cli/app.py",
            "src/indexed/cli/composition.py",
            "src/indexed/cli/help.py",
            "src/indexed/cli/usage_errors.py",
            "src/indexed/cli/knowledge/commands/search*.py",
            "src/indexed/cli/utils/*",
            "src/indexed/config/*",
            "src/indexed/mcp/formatting.py",
            "src/indexed/protocols/*",
            "src/indexed/utils/*",
        ),
        CODE | {"bench"},
    ),
    (("tests/benchmarks/*",), TESTS | {"bench"}),
    (("tests/e2e/*",), frozenset({"lint", "e2e"})),
    (
        (
            "tests/unit/*",
            "tests/integration/*",
            "tests/fixtures/*",
        ),
        TESTS,
    ),
    # Product code, including the markdown and hooks that ship.
    (
        (
            "src/*",
            "skills/*",
            "installers/*",
            ".claude/*",
            ".claude-plugin/*",
            ".mcp.json",
        ),
        CODE,
    ),
)


def parts_for(path: str) -> frozenset[str]:
    for patterns, parts in RULES:
        if any(fnmatchcase(path, pattern) for pattern in patterns):
            return parts
    return EVERYTHING


def select(paths: list[str]) -> set[str]:
    """Parts for a changed-file list; an empty list proves nothing, so run all."""
    if not paths:
        return set(EVERYTHING)
    return set().union(*(parts_for(path) for path in paths))


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout


def changed_paths(base: str, *, worktree: bool) -> list[str]:
    """Files changed since ``base``; ``worktree`` adds uncommitted and untracked."""
    _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    target = [] if worktree else ["HEAD"]
    fields = _git("diff", "--name-status", "-M", "-z", base, *target).split("\0")
    paths: list[str] = []
    while fields and fields[0]:
        status = fields.pop(0)
        for _ in range(2 if status[0] in "RC" else 1):
            paths.append(fields.pop(0))
    if worktree:
        others = _git("ls-files", "--others", "--exclude-standard", "-z")
        paths += [path for path in others.split("\0") if path]
    return paths


def detect(event: str, base: str | None) -> set[str]:
    if event not in ("pull_request", "push"):
        return set(EVERYTHING)
    selected = set(EVERYTHING)
    if base and base.strip("0"):
        try:
            selected = select(changed_paths(base, worktree=False))
        except subprocess.CalledProcessError as error:
            print(f"comparison failed, running everything: {error}", file=sys.stderr)
    return selected - PR_ONLY if event == "push" else selected


def gate(needs: dict) -> list[str]:
    """Return why the run fails; empty means it passed."""
    changes = needs.get("changes", {})
    if changes.get("result") != "success":
        return [f"changes: {changes.get('result', 'missing')}"]
    outputs = changes.get("outputs", {})
    failures = []
    for part in PARTS:
        result = needs.get(part, {}).get("result", "missing")
        if result == "success":
            continue
        if result == "skipped" and outputs.get(part) == "false":
            continue
        failures.append(f"{part}: {result}")
    return failures


def check(run_all: bool, base_ref: str) -> int:
    if run_all:
        selected = set(EVERYTHING)
    else:
        try:
            base = _git("merge-base", base_ref, "HEAD").strip()
            selected = select(changed_paths(base, worktree=True))
        except subprocess.CalledProcessError as error:
            print(f"comparison failed, running everything: {error}", file=sys.stderr)
            selected = set(EVERYTHING)
    if selected & CI_ONLY:
        print("only CI runs:", " ".join(sorted(selected & CI_ONLY)), flush=True)
    parts = [part for part in PARTS if part in selected - CI_ONLY]
    print("check runs:", " ".join(parts), flush=True)
    for part in parts:
        code = subprocess.run(["task", part]).returncode
        if code:
            return code
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    detect_args = sub.add_parser("detect")
    detect_args.add_argument("--event", required=True)
    detect_args.add_argument("--base")
    sub.add_parser("gate")
    check_args = sub.add_parser("check")
    check_args.add_argument("--all", action="store_true")
    check_args.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)

    if args.command == "check":
        return check(args.all, args.base)
    if args.command == "gate":
        failures = gate(json.loads(os.environ["NEEDS"]))
        for failure in failures:
            print(f"::error title=CI failed::{failure}")
        return 1 if failures else 0

    selected = detect(args.event, args.base)
    lines = "".join(f"{part}={str(part in selected).lower()}\n" for part in PARTS)
    print(lines, end="")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
