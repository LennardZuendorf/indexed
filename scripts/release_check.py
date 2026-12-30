"""Run the available local release checks and retain an incomplete verdict when needed."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from graphlib import TopologicalSorter
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

_PENDING = {"pending", "running"}
_STATUSES = {"pass": 0, "fail": 1, "incomplete": 2}


@dataclass(frozen=True)
class Lane:
    name: str
    command: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    required: bool = True
    selected: bool = True
    incomplete_reason: str = ""
    timeout_seconds: float = 1800
    exclusive: bool = False
    incomplete_codes: tuple[int, ...] = ()
    resource_pool: str = ""
    stop_grace: float = 0.2
    slots: int = 1
    after: tuple[str, ...] = ()


def _write(path: Path, content: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _environment(work: Path, options: dict[str, str]) -> dict[str, str]:
    names = ("PATH", "LANG", "LC_ALL", "TERM", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR")
    env = {name: os.environ[name] for name in names if name in os.environ}
    env.setdefault(
        "UV_CACHE_DIR",
        str(Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "uv"),
    )
    env.setdefault(
        "UV_PYTHON_INSTALL_DIR",
        str(
            Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "uv/python"
        ),
    )
    for name in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "TMPDIR",
    ):
        directory = work / name.lower()
        directory.mkdir()
        env[name] = str(directory)
    env.update(options)
    env.update(
        UV_OFFLINE="1",
        UV_PYTHON_DOWNLOADS="never",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        GIT_CONFIG_NOSYSTEM="1",
        PYTHONNOUSERSITE="1",
        PYTHONHASHSEED="0",
        PYTEST_XDIST_AUTO_NUM_WORKERS=options.get("INDEXED_RELEASE_XDIST_WORKERS", "1"),
        PYTEST_ADDOPTS="-o cache_dir=" + shlex.quote(str(work / "pytest-cache")),
        COVERAGE_FILE=str(work / ".coverage"),
        PYTHONPYCACHEPREFIX=str(work / "pycache"),
        RUFF_CACHE_DIR=str(work / "ruff-cache"),
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        TOKENIZERS_PARALLELISM="false",
        INDEXED_RELEASE_WORK=str(work),
        HTTP_PROXY="http://127.0.0.1:0",
        HTTPS_PROXY="http://127.0.0.1:0",
        ALL_PROXY="http://127.0.0.1:0",
        NO_PROXY="localhost,127.0.0.1,::1",
    )
    return env


def _start(
    command: tuple[str, ...], root: Path, work: Path, environment: dict[str, str]
) -> subprocess.Popen[bytes]:
    work.mkdir(parents=True)
    env = _environment(work, environment)
    with (
        (work / "stdout.log").open("wb") as stdout,
        (work / "stderr.log").open("wb") as stderr,
    ):
        return subprocess.Popen(
            command,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )


def _stop(
    active: dict[str, tuple[subprocess.Popen[bytes], float]], grace: float = 0.2
) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        signaled = False
        for process, _ in active.values():
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                continue
            signaled = True
        if signaled and sig == signal.SIGTERM:
            time.sleep(grace)
    for process, _ in active.values():
        process.wait()


def _verdict(rows: dict[str, dict[str, Any]]) -> str:
    required = [row["state"] for row in rows.values() if row["required"]]
    if "fail" in required:
        return "fail"
    return (
        "pass"
        if required and all(state == "pass" for state in required)
        else "incomplete"
    )


def _report(out: Path, report: dict[str, Any], *, final: bool = False) -> int:
    rows = report["lanes"]
    verdict = _verdict(rows)
    code = _STATUSES[verdict]
    report.update(verdict=verdict, exit_code=code, final=final)
    payload = json.dumps(report, indent=2) + "\n"
    _write(out / "manifest.json", payload)
    if final:
        _write(out / "summary.json", payload)
        lines = [
            "# Indexed release check",
            "",
            f"**Exit {code}** ({verdict})",
            "",
            *(
                f"- `{name}` — {row['state']}. {row['reason']}"
                for name, row in rows.items()
            ),
        ]
        _write(out / "summary.md", "\n".join(lines) + "\n")
    return code


def run(
    lanes: tuple[Lane, ...],
    root: Path,
    out: Path,
    *,
    jobs: int,
    provenance: dict[str, Any] | None = None,
    environment: dict[str, str] | None = None,
) -> int:
    if jobs < 1:
        raise ValueError("jobs must be positive")
    names = {lane.name for lane in lanes}
    if len(names) != len(lanes) or any(
        set(lane.requires + lane.after) - names for lane in lanes
    ):
        raise ValueError("lane names must be unique and prerequisites must exist")
    if any(Path(name).name != name or name in {"", ".", ".."} for name in names):
        raise ValueError("lane names must be single path components")
    if any(not 1 <= lane.slots <= jobs for lane in lanes):
        raise ValueError("lane worker slots must fit within jobs")
    slots = {lane.name: lane.slots for lane in lanes}
    exclusive_names = {lane.name for lane in lanes if lane.exclusive}
    if any(
        not lane.exclusive and exclusive_names.intersection(lane.requires + lane.after)
        for lane in lanes
    ):
        raise ValueError("parallel lanes cannot depend on the exclusive phase")
    tuple(
        TopologicalSorter(
            {lane.name: lane.requires + lane.after for lane in lanes}
        ).static_order()
    )
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.mkdir()
    rows: dict[str, dict[str, Any]] = {
        lane.name: {
            "selected": lane.selected,
            "required": lane.required,
            "requires": lane.requires,
            "after": lane.after,
            "exclusive": lane.exclusive,
            "resource_pool": lane.resource_pool or None,
            "worker_slots": lane.slots,
            "state": "pending" if lane.selected else "not_selected",
            "reason": ""
            if lane.selected
            else (lane.incomplete_reason or "Excluded by the selected profile"),
            "command": lane.command,
            "returncode": None,
            "elapsed_seconds": None,
            "outputs": [],
            "receipt": None,
        }
        for lane in lanes
    }
    report = {
        "schema": "indexed.release-check/1",
        "jobs": jobs,
        "provenance": provenance or {},
        "lanes": rows,
    }
    active: dict[str, tuple[subprocess.Popen[bytes], float]] = {}
    interrupted = False

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal interrupted
        interrupted = True

    previous = {
        sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        _report(out, report)
        # The main thread owns the process registry and writes every receipt.
        while not interrupted and any(
            row["state"] in _PENDING for row in rows.values()
        ):
            changed = False
            for lane in lanes:
                row = rows[lane.name]
                if row["state"] == "running":
                    process, started = active[lane.name]
                    code = process.poll()
                    elapsed = time.monotonic() - started
                    if code is None and elapsed < lane.timeout_seconds:
                        continue
                    _stop(
                        {lane.name: active.pop(lane.name)},
                        lane.stop_grace if code is None else 0.2,
                    )
                    directory = Path("lanes") / lane.name
                    receipt_path = out / directory / "receipt.json"
                    invalid_receipt = False
                    if receipt_path.is_file():
                        row["outputs"].append(str(directory / receipt_path.name))
                        try:
                            receipt = json.loads(
                                receipt_path.read_text(encoding="utf-8")
                            )
                            if not isinstance(receipt, dict):
                                raise ValueError("Lane receipt must be an object")
                        except OSError, ValueError:
                            receipt = {"reason": "Lane receipt cannot be read"}
                            invalid_receipt = True
                        row["receipt"] = receipt
                    if code is None:
                        row.update(
                            state="blocked",
                            reason=f"Timed out after {lane.timeout_seconds:g}s",
                            returncode=process.returncode,
                            elapsed_seconds=round(elapsed, 3),
                        )
                        changed = True
                        continue
                    reason = (row["receipt"] or {}).get(
                        "reason"
                    ) or lane.incomplete_reason
                    state = (
                        "blocked"
                        if code in lane.incomplete_codes
                        or (not code and (reason or invalid_receipt))
                        else "fail"
                        if code
                        else "pass"
                    )
                    row.update(
                        state=state,
                        reason=reason or (f"Command exited {code}" if code else ""),
                        returncode=code,
                        elapsed_seconds=round(time.monotonic() - started, 3),
                    )
                elif row["state"] == "pending" and not interrupted:
                    waiting = [
                        name for name in lane.requires if rows[name]["state"] != "pass"
                    ]
                    if any(rows[name]["state"] in _PENDING for name in waiting):
                        continue
                    if any(rows[name]["state"] in _PENDING for name in lane.after):
                        continue
                    if waiting:
                        row.update(
                            state="blocked",
                            reason="Prerequisites did not pass: " + ", ".join(waiting),
                        )
                    elif not lane.command:
                        row.update(
                            state="blocked",
                            reason=lane.incomplete_reason or "Check unavailable",
                        )
                    elif (
                        sum(slots[name] for name in active) + lane.slots > jobs
                        or (
                            lane.resource_pool
                            and any(
                                other.name in active
                                and other.resource_pool == lane.resource_pool
                                for other in lanes
                            )
                        )
                        or (
                            lane.exclusive
                            and (
                                active
                                or any(
                                    rows[other.name]["state"] in _PENDING
                                    for other in lanes
                                    if not other.exclusive
                                )
                            )
                        )
                        or any(
                            rows[other.name]["state"] == "running"
                            for other in lanes
                            if other.exclusive
                        )
                    ):
                        continue
                    else:
                        directory = Path("lanes") / lane.name
                        try:
                            process = _start(
                                lane.command,
                                root,
                                out / directory,
                                dict(
                                    environment or {},
                                    INDEXED_RELEASE_XDIST_WORKERS=str(lane.slots),
                                ),
                            )
                        except OSError as exc:
                            row.update(
                                state="blocked", reason=f"Cannot start command: {exc}"
                            )
                        else:
                            active[lane.name] = (process, time.monotonic())
                            row.update(
                                state="running",
                                outputs=[
                                    str(directory / log)
                                    for log in ("stdout.log", "stderr.log")
                                ],
                            )
                else:
                    continue
                changed = True
            if changed:
                _report(out, report)
            elif not interrupted:
                time.sleep(0.05)
    finally:
        _stop(
            active,
            max(
                (lane.stop_grace for lane in lanes if lane.name in active), default=0.2
            ),
        )
        for name, row in rows.items():
            if row["state"] in _PENDING:
                row.update(
                    state="interrupted", reason="Verification stopped before completion"
                )
                if name in active:
                    process, started = active[name]
                    row.update(
                        returncode=process.returncode,
                        elapsed_seconds=round(time.monotonic() - started, 3),
                    )
        code = _report(out, report, final=True)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code


BASELINE_V050 = "33e3209766f8b68dfab92c8cd3405054d9dbfb9b"


def _lanes(
    out: Path,
    unavailable: str = "",
    *,
    paired: bool = False,
    audit_online: bool = False,
    test_workers: int = 1,
) -> tuple[Lane, ...]:
    helper = Path(__file__).with_name("release_check_steps.py")
    tools = {
        name: shutil.which(name) for name in ("uv", "uvx", "git", "unzip", "opencode")
    }
    spec_ready = shutil.which("vibe") or shutil.which("vibe-spec")

    def lane(
        name: str,
        *requires: str,
        missing: str = "",
        timeout: float = 1800,
        exclusive: bool = False,
        resource_pool: str = "",
        stop_grace: float = 0.2,
        slots: int = 1,
        after: tuple[str, ...] = (),
    ) -> Lane:
        reason = unavailable or missing
        step_script = (
            helper
            if name in {"inputs", "models"}
            else (out / "inputs" / "candidate" / "scripts" / helper.name)
        )
        command = (
            sys.executable,
            str(step_script),
            name,
            "--run",
            str(out),
        )
        return Lane(
            name,
            command if not reason else (),
            requires,
            incomplete_reason=reason,
            timeout_seconds=timeout,
            exclusive=exclusive,
            incomplete_codes=(2,),
            resource_pool=resource_pool,
            stop_grace=stop_grace,
            slots=slots,
            after=after,
        )

    prerequisites = "" if tools["git"] else "Git is unavailable"
    uv_missing = "" if tools["uv"] else "uv is unavailable"
    without_unzip = "" if tools["unzip"] else "unzip is unavailable"
    return (
        lane("inputs", missing=prerequisites),
        lane(
            "spec", "inputs", missing="" if spec_ready else "Spec validator unavailable"
        ),
        lane("source", "inputs", missing=uv_missing),
        lane("models"),
        lane("lint", "source", missing="" if tools["uvx"] else "uvx is unavailable"),
        lane("package_candidate", "inputs", missing=uv_missing, timeout=3600),
        lane("package_baseline", "inputs", missing=uv_missing, timeout=3600),
        lane("package", "package_candidate", "package_baseline"),
        lane(
            "package_metadata",
            "package",
            missing="" if tools["uvx"] else "uvx is unavailable",
        ),
        lane("host_claude_code", "package_candidate", missing=without_unzip),
        lane("host_codex", "package_candidate", missing=without_unzip),
        lane(
            "host_opencode",
            "package_candidate",
            missing=without_unzip
            or (
                ""
                if tools["opencode"]
                else "The pinned OpenCode executable is unavailable"
            ),
        ),
        lane("host_generic", "package_candidate"),
        lane(
            "hosts", "host_claude_code", "host_codex", "host_opencode", "host_generic"
        ),
        lane(
            "workflow", "package", "models", timeout=3600, resource_pool="local-model"
        ),
        lane(
            "developer_workflows",
            "package",
            "models",
            timeout=1800,
            resource_pool="local-model",
        ),
        lane(
            "retrieval",
            "source",
            "models",
            timeout=3600,
            resource_pool="local-model",
            after=("workflow",),
        ),
        lane(
            "retrieval_compare",
            "package",
            "models",
            timeout=3600,
            resource_pool="local-model",
        ),
        lane(
            "tests",
            "source",
            "models",
            timeout=3600,
            resource_pool="local-model",
            slots=test_workers,
            after=("workflow",),
        ),
        lane("quality", "workflow", "source", timeout=3600),
        lane(
            "timing",
            "package",
            "models",
            "workflow",
            timeout=7200,
            exclusive=True,
            stop_grace=10,
        ),
        lane("audit", "source")
        if audit_online
        else Lane(
            "audit",
            required=False,
            selected=False,
            incomplete_reason="Requires current advisory data",
        ),
        Lane(
            "live_providers",
            required=False,
            selected=False,
            incomplete_reason="Requires live provider configuration",
        ),
        lane("agent_trials", "package", "inputs")
        if paired
        else Lane(
            "agent_trials",
            required=False,
            selected=False,
            incomplete_reason="Requires an explicitly configured executor, tasks and model",
        ),
    )


def _provenance(root: Path, baseline: str) -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=root, text=True, stderr=subprocess.PIPE, timeout=15
        ).rstrip("\n")

    candidate_sha = git("rev-parse", "--verify", "HEAD^{commit}")
    baseline_sha = git(
        "rev-parse", "--verify", "--end-of-options", f"{baseline}^{{commit}}"
    )
    if baseline_sha == candidate_sha:
        raise ValueError("the candidate and baseline resolve to the same commit")
    if baseline in {"v0.5.0", "refs/tags/v0.5.0"} and baseline_sha != BASELINE_V050:
        raise ValueError(
            f"{baseline} resolves to {baseline_sha}, expected {BASELINE_V050}"
        )
    return {
        "profile": "offline",
        "candidate_sha": candidate_sha,
        "baseline_ref": baseline,
        "baseline_sha": baseline_sha,
        "dirty": bool(
            status := git("status", "--porcelain=v1", "--untracked-files=normal")
        ),
        "git_status": status.splitlines(),
        "candidate_lock_sha256": hashlib.sha256(
            (root / "uv.lock").read_bytes()
        ).hexdigest(),
        "interpreter": sys.executable,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "architecture": platform.machine(),
        "cpu_count": os.process_cpu_count(),
        "selected_platform": {
            "system": platform.system(),
            "machine": platform.machine(),
        },
        "seed": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline",
        required=True,
        help="Local known-good Git revision (v0.5.0 has a verified commit pin)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=4,
        help="Shared lane and pytest worker budget",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="New directory outside the release checkout",
    )
    parser.add_argument("--profile", choices=["offline"], default="offline")
    parser.add_argument(
        "--audit-online",
        action="store_true",
        help="Require a separate live OSV dependency audit",
    )
    parser.add_argument(
        "--paired-report",
        type=Path,
        help="Require a complete blinded score report for the exact wheels built during this run",
    )
    parser.add_argument(
        "--hf-home", type=Path, help="Provisioned Hugging Face model cache root"
    )
    parser.add_argument(
        "--hf-hub-cache",
        type=Path,
        help="Provisioned Hugging Face hub cache when separate from HF_HOME/hub",
    )
    parser.add_argument(
        "--uv-cache",
        type=Path,
        help="Provisioned writable uv cache for locked dependencies and tools",
    )
    parser.add_argument(
        "--timing-repeats",
        type=int,
        default=2,
        choices=(2, 4, 6),
        help="Exclusive measured samples per arm; even repeats balance order",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    out = args.out.resolve()
    try:
        if os.name != "posix":
            raise ValueError("the local runner requires POSIX process groups")
        if out.is_relative_to(root):
            raise ValueError("--out must be outside the release checkout")
        try:
            provenance = _provenance(root, args.baseline)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            provenance = {"profile": args.profile, "baseline_ref": args.baseline}
            unavailable = f"Cannot verify candidate or baseline inputs: {exc}"
        else:
            unavailable = ""
        hf_home = args.hf_home or Path(
            os.getenv("HF_HOME")
            or (
                Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache"))
                / "huggingface"
            )
        )
        hub = args.hf_hub_cache or (
            hf_home / "hub"
            if args.hf_home
            else Path(
                os.getenv("HF_HUB_CACHE")
                or os.getenv("HUGGINGFACE_HUB_CACHE")
                or hf_home / "hub"
            )
        )
        env = {
            "INDEXED_RELEASE_SOURCE": str(root),
            "INDEXED_RELEASE_MODEL_CACHE": str(hub.resolve()),
            "INDEXED_RELEASE_REPEATS": str(args.timing_repeats),
        }
        if args.paired_report:
            env["INDEXED_RELEASE_PAIRED_REPORT"] = str(args.paired_report.resolve())
        if args.uv_cache:
            env["UV_CACHE_DIR"] = str(args.uv_cache.resolve())
        code = run(
            _lanes(
                out,
                unavailable,
                paired=args.paired_report is not None,
                audit_online=args.audit_online,
                test_workers=max(1, args.jobs - 1),
            ),
            root,
            out,
            jobs=args.jobs,
            provenance=provenance,
            environment=env,
        )
    except (OSError, ValueError) as exc:
        print(f"release:check: {exc}", file=sys.stderr)
        return 2
    print(out / "summary.md")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
