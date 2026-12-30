"""Run and score blind ordinary/released/candidate developer task pairs."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Timer
import time
from typing import Any
from uuid import uuid4

ARMS = (("ordinary", "baseline"), ("baseline", "candidate"))
TOOLS = {"command_execution", "mcp_tool_call", "file_change", "dynamic_tool_call"}
INDEXED_TOOLS = ["search", "search_collection", "expand"]
SHELL_PATH = os.defpath
SCORE_FIELDS = (
    "success",
    "seconds",
    "calls",
    "indexed_calls",
    "input_tokens",
    "output_tokens",
)


def _permissions(codex: Path) -> list[str]:
    executable_dir = json.dumps(str(codex.resolve().parent))
    return [
        "-c",
        f'permissions.trial.filesystem={{":minimal"="read",":workspace_roots"="write",{executable_dir}="read"}}',
        "-c",
        "permissions.trial.network.enabled=false",
    ]


@dataclass(frozen=True)
class Pair:
    case: str
    repeat: int
    arms: tuple[str, str]


def pair_schedule(cases: list[str], seed: int, repeats: int) -> list[Pair]:
    if repeats < 1 or not cases or len(set(cases)) != len(cases):
        raise ValueError("a positive repeat count and unique case IDs are required")
    rng = random.Random(seed)
    cases = sorted(cases)
    rows = []
    for repeat in range(repeats):
        batch = [
            Pair(
                case,
                repeat,
                arms if (position + repeat + arm_index) % 2 == 0 else arms[::-1],
            )
            for position, case in enumerate(cases)
            for arm_index, arms in enumerate(ARMS)
        ]
        rng.shuffle(batch)
        rows.extend(batch)
    return rows


def _read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _write(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def write_blind(out: Path, rows: list[dict[str, Any]]) -> None:
    _write(
        out / "blind.json",
        {
            row["id"]: {key: row[key] for key in ("case", "kind", "answer", "patch")}
            for row in sorted(rows, key=lambda row: row["id"])
        },
    )


def _hash(path: Path) -> str:
    with path.open("rb") as source:
        from hashlib import file_digest

        return file_digest(source, "sha256").hexdigest()


def _verify_install(indexed: Path, wheel: Path, cwd: Path) -> dict[str, Any]:
    check = Path(__file__).with_name("release_check_install.py").resolve()
    return json.loads(
        _run(
            [
                str(indexed.parent / "python"),
                "-I",
                str(check),
                "--strict-source",
                str(wheel),
                str(indexed),
            ],
            cwd,
        )
    )


def _valid_usage(usage: Any) -> bool:
    return isinstance(usage, dict) and all(
        type(usage.get(key)) is int and usage[key] >= 0
        for key in ("input_tokens", "output_tokens")
    )


def _run(
    command: list[str],
    root: Path,
    *,
    env: dict[str, str] | None = None,
    limit: float = 120,
) -> str:
    return subprocess.check_output(
        command, cwd=root, env=env, text=True, timeout=limit, stderr=subprocess.PIPE
    )


def _git(root: Path, *args: str) -> str:
    return _run(["git", "-c", "core.hooksPath=/dev/null", *args], root, limit=30)


def _copy_project(source: Path, corpus: Path, workspace: Path) -> str:
    shutil.copytree(source, workspace)
    for name in ("repo", "spec", "issues"):
        shutil.copytree(corpus / name, workspace / name)
    _git(workspace, "init", "-q")
    _git(workspace, "add", "--all")
    _run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Indexed Eval",
            "-c",
            "user.email=eval@example.test",
            "commit",
            "-qm",
            "Seed trial fixture",
        ],
        workspace,
        env=dict(
            os.environ,
            GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
            GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
        ),
        limit=30,
    )
    return _git(workspace, "rev-parse", "HEAD").strip()


def _private_environment(home: Path, hf_home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "HF_HOME": str(hf_home),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "INDEXED__RUNTIME__ENABLED": "false",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "PATH": SHELL_PATH,
        "LC_ALL": "C.UTF-8",
    }


def _protected_command(codex: Path, workspace: Path, *command: str) -> list[str]:
    return [
        str(codex),
        "sandbox",
        "-C",
        str(workspace),
        "-P",
        "trial",
        *_permissions(codex),
        "--",
        *command,
    ]


def _command(
    args: argparse.Namespace, workspace: Path, arm: str, env: dict[str, str]
) -> list[str]:
    command = [
        str(args.codex),
        "-a",
        "never",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--json",
        "--color",
        "never",
        "-C",
        str(workspace),
        "-m",
        args.model,
        *_permissions(args.codex),
    ]
    for flag in ("apps", "hooks", "plugins", "multi_agent", "multi_agent_v2"):
        command.extend(["--disable", flag])
    settings: dict[str, Any] = {
        "model_reasoning_effort": args.reasoning,
        "default_permissions": "trial",
        "project_doc_max_bytes": 0,
        "web_search": "disabled",
        "allow_login_shell": False,
        "shell_environment_policy.inherit": "none",
        "shell_environment_policy.set.PATH": SHELL_PATH,
    }
    if arm != "ordinary":
        indexed = args.baseline_indexed if arm == "baseline" else args.candidate_indexed
        _run([str(indexed), "--simple-output", "init"], workspace, env=env)
        settings.update(
            {
                "mcp_servers.indexed.command": str(indexed),
                "mcp_servers.indexed.args": [
                    "mcp",
                    "run",
                    "--workspace",
                    str(workspace),
                    "--no-banner",
                ],
                "mcp_servers.indexed.cwd": str(workspace),
                "mcp_servers.indexed.required": True,
                "mcp_servers.indexed.enabled_tools": INDEXED_TOOLS,
                "mcp_servers.indexed.default_tools_approval_mode": "approve",
            }
        )
        settings.update(
            {f"mcp_servers.indexed.env.{key}": value for key, value in env.items()}
        )
    for key, value in settings.items():
        command.extend(["-c", f"{key}={json.dumps(value)}"])
    return command


def _events(
    command: list[str], prompt: str, workspace: Path, dest: Path, timeout: int
) -> dict[str, Any]:
    started = time.monotonic()
    status = "invalid"
    answer = ""
    usage = None
    reason = ""
    calls: set[str] = set()
    indexed_calls: set[str] = set()
    with (
        (dest / "stderr.log").open("w") as stderr,
        (dest / "trace.jsonl").open("w", encoding="utf-8") as trace,
    ):
        proc = subprocess.Popen(
            [*command, "-"],
            cwd=workspace,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            start_new_session=True,
            encoding="utf-8",
        )

        def stop() -> None:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        timer = Timer(timeout, stop)
        timer.start()
        try:
            assert proc.stdin and proc.stdout
            proc.stdin.write(prompt)
            proc.stdin.close()
            for line in proc.stdout:
                event = json.loads(line)
                item = event.get("item", {})
                kind = item.get("type")
                if kind == "reasoning":
                    continue
                trace.write(json.dumps(event) + "\n")
                if kind in TOOLS:
                    calls.add(item["id"])
                if kind == "mcp_tool_call" and item.get("server") == "indexed":
                    indexed_calls.add(item["id"])
                if len(calls) > 12:
                    status = "overbudget"
                    stop()
                    break
                if event["type"] == "item.completed" and kind == "agent_message":
                    answer = item["text"]
                if event["type"] == "turn.completed":
                    usage = event.get("usage")
                if event["type"] == "error":
                    message = str(event.get("message", "")).casefold()
                    if (
                        "access token could not be refreshed" in message
                        or "sign in again" in message
                    ):
                        reason = "model_authentication_unavailable"
            proc.wait()
        finally:
            timer.cancel()
            stop()
            proc.wait()
        elapsed = time.monotonic() - started
    if status != "overbudget":
        if proc.returncode == 0 and answer and _valid_usage(usage):
            status = "ok"
        elif elapsed >= timeout:
            status = "timeout"
    return {
        "status": status,
        "seconds": elapsed,
        "calls": len(calls),
        "indexed_calls": len(indexed_calls),
        "usage": usage,
        "answer": answer,
        "exit_code": proc.returncode,
        "reason": reason,
    }


def _accept_patch(
    args: argparse.Namespace, workspace: Path, patch: str, revision: str, dest: Path
) -> bool:
    if not patch:
        return False
    if _copy_project(args.fixture / "project", args.corpus, workspace) != revision:
        raise ValueError("fixture inputs changed before patch acceptance")
    applied = subprocess.run(
        ["git", "apply", "--index", "--binary", "-"],
        cwd=workspace,
        input=patch.encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=30,
        check=False,
    )
    if applied.returncode:
        (dest / "acceptance.log").write_bytes(applied.stdout)
        return False
    acceptance_file = workspace / ".indexed-paired-acceptance.py"
    if acceptance_file.exists() or acceptance_file.is_symlink():
        raise ValueError("trial used the reserved acceptance-test path")
    shutil.copyfile(args.fixture / "accept_scope.py", acceptance_file)
    result = subprocess.run(
        _protected_command(
            args.codex,
            workspace,
            "/usr/bin/python3",
            "-IB",
            str(acceptance_file),
            str(workspace),
        ),
        cwd=workspace,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=30,
        check=False,
    )
    (dest / "acceptance.log").write_bytes(result.stdout)
    return result.returncode == 0


def _attempt(
    args: argparse.Namespace,
    task: dict[str, Any],
    pair: Pair,
    number: int,
    arm: str,
    plan_tree: str,
) -> dict[str, Any]:
    identifier = uuid4().hex
    dest = args.out / "private" / identifier
    dest.mkdir()
    with tempfile.TemporaryDirectory(prefix="indexed-paired-") as temporary:
        root = Path(temporary)
        workspace = root / "workspace"
        if _copy_project(args.fixture / "project", args.corpus, workspace) != plan_tree:
            raise ValueError("fixture inputs changed during trial")
        hidden = args.fixture / "tasks.json"
        _run(
            _protected_command(
                args.codex,
                workspace,
                "/bin/sh",
                "-c",
                'test -r repo/scope.py && ! test -r "$1"',
                "sh",
                str(hidden),
            ),
            workspace,
        )
        env = _private_environment(root / "profile", args.hf_home)
        command = _command(args, workspace, arm, env)
        prompt = (
            task["prompt"]
            + "\nUse only the supplied workspace and tools. Do not name the tools used. Use at most 12 tool calls.\n"
        )
        row = _events(command, prompt, workspace, dest, args.timeout)
        _git(workspace, "add", "-N", ".")
        patch = _git(workspace, "diff", plan_tree, "--binary", "--no-ext-diff")
        acceptance = None
        if task["kind"] == "patch" and row["status"] == "ok":
            acceptance = _accept_patch(args, root / "grading", patch, plan_tree, dest)
        if task["kind"] != "patch" and patch:
            row["status"] = "invalid"
    row.update(
        id=identifier,
        case=pair.case,
        kind=task["kind"],
        pair=number,
        arm=arm,
        patch=patch,
        acceptance=acceptance,
        trace_sha256=_hash(dest / "trace.jsonl"),
        prompt_sha256=sha256(prompt.encode()).hexdigest(),
    )
    _write(dest / "receipt.json", row)
    return row


def run_study(args: argparse.Namespace) -> int:
    for field in (
        "fixture",
        "corpus",
        "codex",
        "hf_home",
        "baseline_indexed",
        "candidate_indexed",
        "baseline_wheel",
        "candidate_wheel",
        "out",
    ):
        setattr(args, field, getattr(args, field).absolute())
    args.out.mkdir(mode=0o700)
    (args.out / "private").mkdir(mode=0o700)
    schedule: list[Pair] = []
    rows: list[dict[str, Any]] = []
    reason = None
    try:
        tasks = _read(args.fixture / "tasks.json")
        if args.cases:
            if set(args.cases) - tasks.keys():
                raise ValueError("unknown trial case")
            tasks = {case: tasks[case] for case in args.cases}
        if args.timeout < 1:
            raise ValueError("trial timeout must be positive")
        schedule = pair_schedule(list(tasks), args.seed, args.repeats)
        with tempfile.TemporaryDirectory(prefix="indexed-paired-source-") as source:
            tree = _copy_project(
                args.fixture / "project", args.corpus, Path(source) / "workspace"
            )
        installs = {
            arm: _verify_install(
                getattr(args, f"{arm}_indexed"), getattr(args, f"{arm}_wheel"), args.out
            )
            for arm in ("baseline", "candidate")
        }
        if (
            installs["baseline"]["wheel_sha256"]
            == installs["candidate"]["wheel_sha256"]
        ):
            raise ValueError("paired comparison requires two different verified wheels")
        plan = {
            "schema": "indexed.developer-paired/1",
            "fixture_tree": tree,
            "task_sha256": _hash(args.fixture / "tasks.json"),
            "acceptance_sha256": _hash(args.fixture / "accept_scope.py"),
            "wheels": {
                arm: receipt["wheel_sha256"] for arm, receipt in installs.items()
            },
            "installs": installs,
            "codex_version": _run([str(args.codex), "--version"], args.out).strip(),
            "seed": args.seed,
            "repeats": args.repeats,
            "model": args.model,
            "reasoning": args.reasoning,
            "budget": {"seconds": args.timeout, "tools": 12},
            "schedule": [asdict(pair) for pair in schedule],
        }
        _write(args.out / "private/plan.json", plan)
        for number, pair in enumerate(schedule):
            for arm in pair.arms:
                row = _attempt(args, tasks[pair.case], pair, number, arm, tree)
                rows.append(row)
                _write(args.out / "private/index.json", rows)
                if row["status"] != "ok":
                    reason = row["reason"] or row["status"]
                    return 2
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        reason = str(error)
        print(f"developer evaluation incomplete: {reason}", file=sys.stderr)
        return 2
    finally:
        write_blind(args.out, rows)
        _write(
            args.out / "status.json",
            {
                "complete": reason is None
                and bool(schedule)
                and len(rows) == 2 * len(schedule),
                "expected_turns": 2 * len(schedule),
                "recorded_turns": len(rows),
                "reason": reason,
            },
        )
    return 0


def score_study(
    rows: list[dict[str, Any]], plan: dict[str, Any], labels: dict[str, Any]
) -> dict[str, Any]:
    schedule = plan["schedule"]
    expected = {
        (index, row["case"], arm)
        for index, row in enumerate(schedule)
        for arm in row["arms"]
    }
    received = {(row["pair"], row["case"], row["arm"]) for row in rows}
    ids = {row["id"] for row in rows}
    if received != expected or len(rows) != len(expected) or len(ids) != len(rows):
        raise ValueError("incomplete or duplicated paired study")
    if labels.keys() != ids:
        raise ValueError("blind labels do not match the trial IDs")
    records = {}
    for row in rows:
        label = labels[row["id"]]
        if not isinstance(label, dict):
            raise ValueError("blind labels must be objects")
        correct = cited = acceptance = None
        if row["kind"] == "patch":
            acceptance = row.get("acceptance")
            if row["status"] == "ok" and type(acceptance) is not bool:
                raise ValueError("completed patch is missing its acceptance outcome")
            good = acceptance is True
        else:
            correct, cited = label.get("correct"), label.get("citation_supported")
            if type(correct) is not bool or type(cited) is not bool:
                raise ValueError(
                    "blind answer labels must record correctness and citation support"
                )
            good = correct and cited
        metrics = {key: row.get(key) for key in ("seconds", "calls", "indexed_calls")}
        usage = row.get("usage")
        seconds = metrics["seconds"]
        if row["status"] == "ok" and (
            not _valid_usage(usage)
            or not isinstance(seconds, (int, float))
            or not math.isfinite(seconds)
            or seconds < 0
            or type(metrics["calls"]) is not int
            or type(metrics["indexed_calls"]) is not int
            or not 0 <= metrics["indexed_calls"] <= metrics["calls"] <= 12
            or (row["arm"] == "ordinary" and metrics["indexed_calls"] != 0)
        ):
            raise ValueError("completed turn is missing valid measured usage")
        metrics.update(
            {
                key: usage.get(key) if isinstance(usage, dict) else None
                for key in ("input_tokens", "output_tokens")
            }
        )
        records[row["pair"], row["arm"]] = {
            "status": row["status"],
            "success": int(good and row["status"] == "ok"),
            "correct": correct,
            "citation_supported": cited,
            "patch_acceptance": acceptance,
            "provider_usage": usage,
            **metrics,
        }
    pairs = []
    for index, row in enumerate(schedule):
        relation = next(arms for arms in ARMS if set(arms) == set(row["arms"]))
        before, after = (records[index, name] for name in relation)
        comparable = before["status"] == after["status"] == "ok"
        delta = {
            key: new - old
            for key in SCORE_FIELDS
            if comparable
            and isinstance((old := before[key]), (int, float))
            and isinstance((new := after[key]), (int, float))
        }
        pairs.append(
            {
                "case": row["case"],
                "repeat": row.get("repeat"),
                "arms": relation,
                "comparable": comparable,
                "delta": delta,
                "before": before,
                "after": after,
            }
        )
    return {
        "schema": "indexed.developer-paired-score/1",
        "wheels": plan.get("wheels", {}),
        "fixture_tree": plan.get("fixture_tree"),
        "task_sha256": plan.get("task_sha256"),
        "acceptance_sha256": plan.get("acceptance_sha256"),
        "model": plan.get("model"),
        "reasoning": plan.get("reasoning"),
        "cases": sorted({str(pair["case"]) for pair in pairs}),
        "repeats": plan.get("repeats"),
        "pairs": pairs,
        "complete": all(pair["comparable"] for pair in pairs),
    }


def _verified_rows(private: Path) -> list[dict[str, Any]]:
    rows = _read(private / "index.json")
    for row in rows:
        identifier = row["id"]
        if (
            not isinstance(identifier, str)
            or len(identifier) != 32
            or any(char not in "0123456789abcdef" for char in identifier)
        ):
            raise ValueError("invalid paired receipt ID")
        receipt = private / identifier
        if (
            _read(receipt / "receipt.json") != row
            or _hash(receipt / "trace.jsonl") != row["trace_sha256"]
        ):
            raise ValueError(
                "paired trial receipt or model trace changed before scoring"
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    root = Path(__file__).resolve().parents[1]
    run.add_argument("--fixture", type=Path, default=root / "eval/developer/paired")
    run.add_argument("--corpus", type=Path, default=root / "eval/evidence/corpus")
    for name in (
        "codex",
        "out",
        "baseline-indexed",
        "candidate-indexed",
        "baseline-wheel",
        "candidate-wheel",
        "hf-home",
    ):
        run.add_argument("--" + name, type=Path, required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--reasoning", default="medium")
    run.add_argument("--seed", type=int, default=235)
    run.add_argument("--repeats", type=int, default=3)
    run.add_argument("--case", action="append", dest="cases")
    run.add_argument("--timeout", type=int, default=120)
    score = commands.add_parser("score")
    for name in ("run", "labels", "out"):
        score.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "run":
            return run_study(args)
        report = score_study(
            _verified_rows(args.run / "private"),
            _read(args.run / "private/plan.json"),
            _read(args.labels),
        )
        report["labels_sha256"] = _hash(args.labels)
        _write(args.out, report)
        return 0 if report["complete"] else 2
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"developer evaluation incomplete: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
