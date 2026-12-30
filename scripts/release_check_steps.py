"""Execute an Indexed release verification lane inside the scheduler's profile."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from email.parser import BytesParser
from hashlib import file_digest, sha1, sha256
import json
import math
import os
from pathlib import Path
import re
import resource
import shutil
import stat
import statistics
import subprocess
import sys
import time
from typing import Any
from zipfile import ZipFile

ROLES = ("baseline", "candidate")
BUILD_PINS = (
    "hatchling==1.29.0",
    "hatch-vcs==0.5.0",
    "packaging==26.4",
    "pathspec==1.1.1",
    "pluggy==1.7.0",
    "setuptools-scm==10.3.4",
    "trove-classifiers==2026.9.21.13",
)
MODEL_PINS = {
    "sentence-transformers/all-MiniLM-L6-v2": (
        "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        (
            "config.json",
            "modules.json",
            "tokenizer.json",
            "model.safetensors",
            "onnx/model.onnx",
        ),
    ),
    "cross-encoder/ms-marco-MiniLM-L-6-v2": (
        "233902d25c440f23af6f7d6e94d2946bac0bee0a",
        ("config.json", "tokenizer.json", "model.safetensors"),
    ),
    "docling-project/docling-layout-heron": (
        "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
        ("config.json", "preprocessor_config.json", "model.safetensors"),
    ),
    "docling-project/docling-models": (
        "fc0f2d45e2218ea24bce5045f58a389aed16dc23",
        ("config.json", "model_artifacts/tableformer"),
    ),
}


class Blocked(ValueError):
    """The lane lacks comparable or provisioned inputs."""


class Failed(RuntimeError):
    """The lane ran and found a failing check."""


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify_model_blob(path: Path, copied: Path, checksum: str) -> None:
    if not path.is_symlink():
        return
    expected = Path(os.readlink(path)).name
    if re.fullmatch(r"[a-f0-9]{64}", expected):
        actual = checksum
    elif re.fullmatch(r"[a-f0-9]{40}", expected):
        content = copied.read_bytes()
        actual = sha1(
            f"blob {len(content)}\0".encode() + content, usedforsecurity=False
        ).hexdigest()
    else:
        return
    if actual != expected:
        raise Blocked(f"Cached model blob does not match the pinned snapshot: {path}")


def write(path: Path, value: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def execute(
    *command: str | Path,
    cwd: Path,
    env: dict[str, str] | None = None,
    setup: bool = False,
    cached: bool = False,
    incomplete_codes: tuple[int, ...] = (),
) -> str:
    """Keep verbatim child output in the lane log and classify provisioning errors."""
    print(f"$ {list(map(str, command))!r}", flush=True)
    tail: deque[str] = deque(maxlen=50)
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        text=True,
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as child:
        assert child.stdout is not None
        for line in child.stdout:
            print(line, end="", flush=True)
            tail.append(line)
        code = child.wait()
    output = "".join(tail)
    if code:
        unavailable = cached and re.search(
            r"offline (mode|cache)|network.*disabled|could not acquire lock|"
            r"no suitable version|permission denied|read-only file system|"
            r"no space left on device|command not found|not in the cache",
            output,
            re.IGNORECASE,
        )
        reason = f"{Path(command[0]).name} exited {code}"
        print(reason, file=sys.stderr, flush=True)
        if setup or code in incomplete_codes or unavailable:
            raise Blocked(reason + " during offline verification. See the lane logs.")
        raise Failed(reason)
    return output


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=root)


def snapshot(original: Path, captured: Path) -> str:
    """Overlay tracked and unignored worktree bytes and identify the captured content."""
    original_paths = set(
        git(original, "ls-files", "-c", "-o", "--exclude-standard", "-z").split(b"\0")
    )
    original_paths.discard(b"")
    tracked_paths = set(git(captured, "ls-files", "-z").split(b"\0")) - {b""}
    state = sha256()
    for entry in sorted(original_paths | tracked_paths):
        filename = os.fsdecode(entry)
        source, target = original / filename, captured / filename
        if entry not in original_paths or not (source.exists() or source.is_symlink()):
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = source.lstat().st_mode
        if target.is_symlink() or target.exists():
            target.unlink()
        if stat.S_ISLNK(mode):
            destination = os.readlink(source)
            if not (source.parent / destination).resolve().is_relative_to(original):
                raise Blocked(f"Candidate symlink leaves the checkout: {filename}")
            target.symlink_to(destination)
            content_hash = sha256(os.fsencode(destination)).hexdigest()
        elif stat.S_ISREG(mode):
            shutil.copy2(source, target)
            content_hash = digest(target)
        else:
            raise Blocked(
                f"Candidate input is not a regular file or symlink: {filename}"
            )
        state.update(
            entry + b"\0" + str(mode).encode() + b"\0" + content_hash.encode() + b"\0"
        )
    return state.hexdigest()


class Check:
    def __init__(self, run: Path) -> None:
        self.run = run
        self.work = Path(os.environ["INDEXED_RELEASE_WORK"])
        self.provenance = read(run / "manifest.json")["provenance"]
        self.candidate = run / "inputs" / "candidate"
        self.baseline = run / "inputs" / "baseline"
        self.fixture = self.candidate / "eval" / "evidence"
        self.dev = run / "source-venv"
        self.hf = run / "models"
        self.external = self.work / "workspace"
        self.external.mkdir()
        self.env = dict(
            os.environ,
            UV_PROJECT_ENVIRONMENT=str(self.dev),
            UV_PYTHON=self.provenance["interpreter"],
            HF_HOME=str(self.hf),
            HF_HUB_CACHE=str(self.hf / "hub"),
        )
        self.receipt: dict[str, Any] = {}

    def inputs(self) -> None:
        root = Path(os.environ["INDEXED_RELEASE_SOURCE"])
        (self.run / "inputs").mkdir()
        for role, destination in (
            ("candidate", self.candidate),
            ("baseline", self.baseline),
        ):
            revision = self.provenance[f"{role}_sha"]
            execute(
                "git",
                "clone",
                "--shared",
                "--no-checkout",
                "--",
                root,
                destination,
                cwd=self.external,
                setup=True,
            )
            execute(
                "git", "checkout", "--detach", revision, cwd=destination, setup=True
            )
            if git(destination, "rev-parse", "HEAD").decode().strip() != revision:
                raise Blocked(f"Could not capture {role} at {revision}")
        if (
            git(root, "rev-parse", "HEAD").decode().strip()
            != self.provenance["candidate_sha"]
        ):
            raise Blocked("Candidate revision changed while preparing source")
        copied = snapshot(root, self.candidate)
        if (
            digest(self.candidate / "uv.lock")
            != self.provenance["candidate_lock_sha256"]
        ):
            raise Blocked("Candidate lockfile changed while preparing source")
        self.receipt.update(
            candidate_tree_sha256=copied,
            baseline_lock_sha256=digest(self.baseline / "uv.lock"),
            evidence_inputs={
                path.name: digest(path)
                for path in (self.fixture / "corpus.json", self.fixture / "cases.json")
                if path.is_file()
            },
        )

    def spec(self) -> None:
        command = (
            ("vibe", "spec", "validate")
            if shutil.which("vibe")
            else ("vibe-spec", "validate")
        )
        execute(*command, cwd=self.candidate, env=self.env)

    def source(self) -> None:
        execute(
            "uv",
            "sync",
            "--offline",
            "--locked",
            "--all-groups",
            "--python",
            self.provenance["interpreter"],
            cwd=self.candidate,
            env=self.env,
            setup=True,
        )
        for name in ("task", "pytest", "ruff", "ty"):
            if not (self.dev / "bin" / name).is_file():
                raise Blocked(f"Locked source environment did not provide {name}")
        self.receipt["python"] = str(self.dev / "bin/python")

    def models(self) -> None:
        cache = Path(os.environ["INDEXED_RELEASE_MODEL_CACHE"])
        models: dict[str, Any] = {}
        self.receipt.update(
            provisioned_cache=str(cache), models=models, hub=str(self.hf / "hub")
        )
        for model, (revision, required) in MODEL_PINS.items():
            name = "models--" + model.replace("/", "--")
            source = cache / name / "snapshots" / revision
            missing = [item for item in required if not (source / item).exists()]
            if missing:
                raise Blocked(
                    f"Model {model}@{revision} is missing {', '.join(missing)}"
                )
            destination = self.hf / "hub" / name
            target = destination / "snapshots" / revision
            shutil.copytree(source, target)
            (destination / "refs").mkdir()
            (destination / "refs/main").write_text(revision, encoding="utf-8")
            files = {
                str(path.relative_to(target)): digest(path)
                for path in sorted(target.rglob("*"))
                if path.is_file()
            }
            for path, checksum in files.items():
                verify_model_blob(source / path, target / path, checksum)
            models[model] = {"revision": revision, "files_sha256": files}

    def task(self, task: str, **settings: str) -> None:
        execute(
            "uv",
            "run",
            "--offline",
            "--no-sync",
            "task",
            "--exit-code",
            task,
            cwd=self.candidate,
            env=dict(self.env, UV_NO_SYNC="1", **settings),
        )

    def lint(self) -> None:
        execute(
            "uvx",
            "--offline",
            "--with",
            "shellcheck-py==0.12.0.1",
            "--from",
            "actionlint-py==1.7.12.25",
            "actionlint",
            "--version",
            cwd=self.external,
            env=self.env,
            setup=True,
        )
        self.task("lint")

    def tests(self) -> None:
        self.task("test", INDEXED_REQUIRE_LIVE_MODEL="1")

    def retrieval(self) -> None:
        self.task("eval", INDEXED_REQUIRE_LIVE_MODEL="1")

    def audit(self) -> None:
        env = dict(self.env, UV_NO_SYNC="1")
        for key in ("UV_OFFLINE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
            env.pop(key, None)
        self.receipt.update(
            service="OSV", access="live", lock_sha256=digest(self.candidate / "uv.lock")
        )
        execute(
            self.dev / "bin/task", "--exit-code", "audit", cwd=self.candidate, env=env
        )

    def build(self, role: str) -> None:
        source = self.baseline if role == "baseline" else self.candidate
        interpreter = self.provenance["interpreter"]
        if sys.version_info[:2] != (3, 14):
            raise Blocked(
                f"Both wheel installs require Python 3.14, found {sys.version.split()[0]}"
            )
        constraints = self.work / "build-constraints.txt"
        constraints.write_text("\n".join(BUILD_PINS) + "\n", encoding="utf-8")
        dist = self.work / "dist"
        source_date_epoch = (
            git(source, "show", "-s", "--format=%ct", "HEAD").decode().strip()
        )
        execute(
            "uv",
            "build",
            "--no-create-gitignore",
            "--build-constraints",
            constraints,
            "--python",
            interpreter,
            "--out-dir",
            dist,
            cwd=source,
            env=dict(self.env, SOURCE_DATE_EPOCH=source_date_epoch),
            cached=True,
        )
        wheels = list(dist.glob("*.whl"))
        if len(wheels) != 1:
            raise Failed(f"Expected one built wheel, found {len(wheels)}")
        wheel = wheels[0]
        execute(
            sys.executable,
            self.candidate / "scripts/validate_wheel.py",
            wheel,
            cwd=self.external,
        )
        with ZipFile(wheel) as archive:
            members = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            if len(members) != 1:
                raise Failed("Wheel does not contain one core metadata file")
            metadata = BytesParser().parsebytes(archive.read(members[0]))
        if metadata["Name"] != "indexed-sh" or not metadata["Version"]:
            raise Failed("Wheel metadata does not identify an Indexed distribution")
        version = metadata["Version"]
        if (
            role == "baseline"
            and self.provenance["baseline_ref"] in {"v0.5.0", "refs/tags/v0.5.0"}
            and version != "0.5.0"
        ):
            raise Blocked(f"The v0.5.0 baseline built unexpected version {version}")
        execute(
            sys.executable,
            self.candidate / "scripts/check_release_dist.py",
            "--dist-dir",
            dist,
            "--version",
            version,
            "--project-root",
            source,
            cwd=self.external,
        )
        self.receipt.update(
            role=role,
            revision=self.provenance[f"{role}_sha"],
            version=version,
            wheel=str(wheel),
            sha256=digest(wheel),
            lock_sha256=digest(source / "uv.lock"),
            dist=str(dist),
            build_pins=list(BUILD_PINS),
            source_date_epoch=int(source_date_epoch),
        )
        requirements = self.work / "requirements.txt"
        execute(
            "uv",
            "export",
            "--frozen",
            "--no-default-groups",
            "--no-emit-project",
            "--output-file",
            requirements,
            "--quiet",
            cwd=source,
            env=self.env,
            setup=True,
        )
        venv = self.work / "venv"
        python, indexed, daemon, evaluator = (
            venv / "bin" / path
            for path in ("python", "indexed", "indexed-mcp", "indexed-eval")
        )
        execute(
            "uv",
            "sync",
            "--offline",
            "--locked",
            "--no-default-groups",
            "--no-install-project",
            "--no-build",
            "--python",
            interpreter,
            cwd=source,
            env=dict(self.env, UV_PROJECT_ENVIRONMENT=str(venv)),
            setup=True,
        )
        execute(
            "uv",
            "pip",
            "install",
            "--python",
            python,
            "--no-deps",
            wheel,
            cwd=self.external,
            env=self.env,
        )
        execute(
            "uv", "pip", "check", "--python", python, cwd=self.external, env=self.env
        )
        result = execute(
            python,
            "-I",
            self.candidate / "scripts/release_check_install.py",
            "--strict-source",
            wheel,
            indexed,
            daemon,
            evaluator,
            cwd=self.external,
            env=self.env,
        )
        installed = json.loads(result)
        if (
            installed["version"] != version
            or installed["wheel_sha256"] != self.receipt["sha256"]
        ):
            raise Failed(f"{role} executable is inconsistent with its built wheel")
        self.receipt.update(
            python=str(python),
            indexed=str(indexed),
            indexed_mcp=str(daemon),
            indexed_eval=str(evaluator),
            installed=installed,
        )
        if (
            execute(indexed, "--version", cwd=self.external, env=self.env).strip()
            != version
        ):
            raise Failed("Installed CLI version differs from wheel metadata")
        execute(daemon, "--help", cwd=self.external, env=self.env)

    def package(self) -> None:
        wheels = {role: self.lane_receipt(f"package_{role}") for role in ROLES}
        if wheels["baseline"]["sha256"] == wheels["candidate"]["sha256"]:
            raise Blocked("Baseline and candidate wheels have the same digest")
        self.receipt["wheels"] = wheels

    def lane_receipt(self, lane: str) -> dict[str, Any]:
        return read(self.run / "lanes" / lane / "receipt.json")

    def profile(self, name: str) -> dict[str, str]:
        env = self.env.copy()
        for key in (
            "HOME",
            "XDG_DATA_HOME",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_CACHE_HOME",
            "TMPDIR",
        ):
            directory = self.work / "profiles" / name / key.lower()
            directory.mkdir(parents=True, exist_ok=True)
            env[key] = str(directory)
        return env

    def package_metadata(self) -> None:
        for role in ROLES:
            dist = Path(self.lane_receipt("package")["wheels"][role]["dist"])
            execute(
                "uvx",
                "--offline",
                "--from",
                "twine==6.2.0",
                "twine",
                "check",
                "--strict",
                *sorted(dist.glob("*.whl")),
                *sorted(dist.glob("*.tar.gz")),
                cwd=self.external,
                env=self.env,
                cached=True,
            )
        self.receipt["twine"] = "6.2.0"

    def host(self, host: str) -> None:
        candidate = self.lane_receipt("package_candidate")
        env = self.env
        if host == "opencode":
            env = dict(
                self.env,
                OPENCODE_DISABLE_MODELS_FETCH="1",
                OPENCODE_DISABLE_FREE_MODELS="1",
                INDEXED_E2E_OPENCODE_TIMEOUT_MS="60000",
            )
            version = execute(
                "opencode", "--version", cwd=self.external, env=env
            ).strip()
            normalized = version.removeprefix("opencode ").removeprefix("v")
            self.receipt["opencode_version"] = normalized
            self.receipt["opencode_fixture_timeout_ms"] = 60000
            if normalized != "2.3.2":
                raise Blocked(f"OpenCode host requires 2.3.2, found {version}")
        execute(
            self.candidate / "tests/e2e/run.sh",
            "--wheel",
            candidate["wheel"],
            "--python",
            candidate["python"],
            "--host",
            host,
            "--require-hosts",
            cwd=self.external,
            env=env,
            incomplete_codes=(2,),
        )
        self.receipt.update(host=host, wheel_sha256=candidate["sha256"])

    def hosts(self) -> None:
        self.receipt["hosts"] = {
            host: self.lane_receipt("host_" + host.replace("-", "_"))
            for host in ("claude-code", "codex", "opencode")
        }
        self.receipt["hosts"].update(self.lane_receipt("host_generic")["hosts"])

    def host_generic(self) -> None:
        candidate = self.lane_receipt("package_candidate")
        output = self.work / "configuration-hosts.json"
        execute(
            candidate["python"],
            "-I",
            self.candidate / "scripts/release_check_generic_hosts.py",
            candidate["indexed"],
            output,
            cwd=self.external,
            env=self.env,
        )
        self.receipt.update(
            hosts={row["host"]: row for row in read(output)},
            wheel_sha256=candidate["sha256"],
        )

    def agent_trials(self) -> None:
        path = Path(os.environ["INDEXED_RELEASE_PAIRED_REPORT"])
        report = read(path)
        if not isinstance(report, dict):
            raise Blocked("Paired scorer report must be a JSON object")
        wheels = self.lane_receipt("package")["wheels"]
        expected_wheels = {role: wheels[role]["sha256"] for role in ROLES}
        fixture = self.candidate / "eval/developer/paired"
        tasks = fixture / "tasks.json"
        from developer_eval_compare import _copy_project

        revision = _copy_project(
            fixture / "project", self.fixture / "corpus", self.work / "paired-fixture"
        )
        verify_paired_report(
            report,
            expected_wheels,
            set(read(tasks)),
            digest(tasks),
            digest(fixture / "accept_scope.py"),
            revision,
        )
        receipt = self.work / "paired-score.json"
        write(receipt, report)
        self.receipt.update(
            report=str(receipt),
            report_sha256=digest(receipt),
            cases=report["cases"],
            repeats=report["repeats"],
            model=report["model"],
            reasoning=report["reasoning"],
        )

    def developer_workflows(self) -> None:
        receipts = {}
        self.receipt["workflows"] = receipts
        for role, install in self.lane_receipt("package")["wheels"].items():
            path = self.work / f"{role}.json"
            execute(
                install["python"],
                "-I",
                self.candidate / "scripts/release_check_features.py",
                install["indexed"],
                install["indexed_mcp"],
                path,
                cwd=self.external,
                env=self.profile(role),
                incomplete_codes=(2,),
            )
            receipts[role] = str(path)

    def capture(
        self, role: str, destination: Path, *, timing: bool = False
    ) -> dict[str, Any]:
        install = self.lane_receipt("package")["wheels"][role]
        if digest(Path(install["wheel"])) != install["sha256"]:
            raise Blocked(f"{role} wheel changed after validation")
        if (
            not (self.candidate / "tests/e2e/search_evidence.py").is_file()
            or not self.fixture.is_dir()
        ):
            raise Blocked("Packaged evidence harness or fixture unavailable")
        execute(
            install["python"],
            "-E",
            "-s",
            self.candidate / "tests/e2e/search_evidence.py",
            "--indexed",
            install["indexed"],
            "--indexed-mcp",
            install["indexed_mcp"],
            "--hf-home",
            self.hf,
            "--hf-hub-cache",
            self.hf / "hub",
            "--fixture",
            self.fixture,
            "--role",
            role,
            "--out",
            destination,
            *(("--timing",) if timing else ()),
            cwd=self.external,
            env=self.env,
            incomplete_codes=(2,),
        )
        capture = destination / "capture.json"
        if not capture.is_file():
            raise Blocked(f"{role} workflow did not write its capture")
        return {
            "role": role,
            "capture": str(capture),
            "wheel_sha256": install["sha256"],
        }

    def workflow(self) -> None:
        results = []
        self.receipt["captures"] = results
        for role in ROLES:
            results.append(self.capture(role, self.work / role))

    def quality(self) -> None:
        captures = self.lane_receipt("workflow")["captures"]
        comparison = self.work / "comparison"
        execute(
            self.dev / "bin/python",
            self.candidate / "tests/e2e/search_evidence.py",
            "--compare",
            *(row["capture"] for row in captures),
            "--fixture",
            self.fixture,
            "--out",
            comparison,
            cwd=self.external,
            env=self.env,
            incomplete_codes=(2,),
        )
        self.receipt["comparison"] = str(comparison)
        report = read(comparison / "comparison.json")
        regressions = evidence_regressions(report)
        self.receipt.update(
            common_default_policy="no per-case regression", regressions=regressions
        )
        if regressions:
            raise Failed(f"{len(regressions)} per-case evidence regressions")
        required = {
            "ranking-hybrid",
            "ranking-exact",
            "ranking-neural",
            "ranking-both",
            "passage-lead",
            "passage-neighbor",
            "passage-targeted",
        }
        experiments = report["candidate"]["experiments"]
        missing = required - experiments.keys()
        if missing:
            raise Blocked(
                "Missing matched-budget evidence arms: " + ", ".join(sorted(missing))
            )
        self.receipt["diagnostic_arms"] = sorted(required)

    def retrieval_compare(self) -> None:
        reports = {}
        self.receipt.update(tolerance=0.04, reports=reports)
        for role in ROLES:
            install = self.lane_receipt("package")["wheels"][role]
            scope = self.work / role
            scope.mkdir()
            output = scope / "retrieval.json"
            execute(
                install["python"],
                "-I",
                self.candidate / "scripts/release_check_retrieval.py",
                self.candidate,
                output,
                install["revision"],
                install["installed"]["module"],
                cwd=self.external,
                env=dict(self.profile(role), GIT_COMMIT=install["revision"]),
            )
            reports[role] = str(output)
        result = self.work / "retrieval-comparison.json"
        self.receipt["comparison"] = str(result)
        candidate = self.lane_receipt("package")["wheels"]["candidate"]
        execute(
            candidate["python"],
            self.candidate / "scripts/benchmark_ab.py",
            "--base",
            reports["baseline"],
            "--head",
            reports["candidate"],
            "--base-label",
            "installed baseline",
            "--head-label",
            "installed candidate",
            "--tolerance",
            "0.04",
            "--require-common-harness",
            "--out",
            result,
            "--summary",
            self.work / "retrieval-comparison.md",
            cwd=self.external,
            env=self.env,
            incomplete_codes=(2,),
        )

    def time_sample(
        self, role: str, label: str, *, warmup: bool = False
    ) -> dict[str, Any]:
        install = self.lane_receipt("package")["wheels"][role]
        profile = self.profile(label + "-" + role)
        start = time.monotonic()
        execute(
            install["indexed"],
            "--version",
            cwd=self.external,
            env=profile,
        )
        cold_startup = time.monotonic() - start
        usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        result = self.capture(role, self.work / f"{label}-{role}", timing=True)
        worker_capture = self.work / f"{label}-{role}-warm-cli.json"
        execute(
            install["python"],
            "-I",
            self.candidate / "scripts/release_check_features.py",
            install["indexed"],
            install["indexed_mcp"],
            worker_capture,
            "--warm-cli",
            cwd=self.external,
            env=profile,
            incomplete_codes=(2,),
        )
        usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        return dict(
            result,
            warmup=warmup,
            sample=label,
            warm_cli_capture=str(worker_capture),
            cold_startup_seconds=cold_startup,
            workflow_cpu_seconds=usage_after.ru_utime
            + usage_after.ru_stime
            - usage_before.ru_utime
            - usage_before.ru_stime,
            cumulative_peak_child_rss=usage_after.ru_maxrss,
        )

    def timing(self) -> None:
        repetitions = int(os.environ["INDEXED_RELEASE_REPEATS"])
        measurements: list[dict[str, Any]] = []
        calibration: list[dict[str, Any]] = []
        self.receipt.update(
            measurements=measurements,
            calibration=calibration,
            unit="seconds",
            repetitions=repetitions,
            peak_rss_unit="bytes" if sys.platform == "darwin" else "KiB",
            warmup_per_arm=1,
            schedule="baseline calibration then alternating AB/BA",
        )
        measurements.append(self.time_sample("baseline", "warmup", warmup=True))
        for repetition in range(repetitions):
            calibration.append(
                self.time_sample("baseline", f"calibration-{repetition}")
            )
        limits = calibrated_limits(calibration)
        limits_path = self.work / "timing-limits.json"
        write(limits_path, limits)
        self.receipt["limits"] = str(limits_path)

        measurements.append(self.time_sample("candidate", "warmup", warmup=True))
        for repetition in range(repetitions):
            for role in ROLES if repetition % 2 == 0 else ROLES[::-1]:
                measurements.append(self.time_sample(role, f"measured-{repetition}"))

        measurements_summary = timing_summary(measurements, calibration)
        regressions = []
        for operation, threshold in limits["operations"].items():
            result = measurements_summary.get(operation, {})
            if not result.get("paired_sample_counts"):
                raise Blocked(f"Timing sample counts differ for {operation}")
            baseline = result["arms"]["baseline"]["p95"]
            candidate = result["arms"]["candidate"]["p95"]
            if baseline > threshold["limit_p95_seconds"]:
                raise Blocked(
                    f"Baseline timing drift exceeds the calibrated limit for {operation}"
                )
            if candidate > threshold["limit_p95_seconds"]:
                regressions.append(operation)
        self.receipt.update(operations=measurements_summary, regressions=regressions)
        if regressions:
            raise Failed("Calibrated p95 limit exceeded for " + ", ".join(regressions))


def evidence_regressions(report: dict[str, Any]) -> list[dict[str, Any]]:
    regressions = []
    for surface in ("cli", "mcp"):
        rows = {
            role: {
                row["case_id"]: row
                for row in report[role]["common"][surface]["scores"]["all"]["cases"]
            }
            for role in ROLES
        }
        if not rows["baseline"] or rows["baseline"].keys() != rows["candidate"].keys():
            raise Blocked(f"Missing comparable {surface} case evidence")
        for case, before in rows["baseline"].items():
            after = rows["candidate"][case]
            lost = [
                key
                for key in ("healthy", "outcome_matches", "gold_documents_found")
                if before[key] > after[key]
            ]
            lost.extend(
                key
                for key in ("unexpected_referral", "distractor_exposed")
                if before[key] < after[key]
            )
            if before["complete"] is True and after["complete"] is not True:
                lost.append("complete")
            if set(before["supported_claims"]) - set(after["supported_claims"]):
                lost.append("supported_claims")
            if any(
                value > after["claim_span_recall"].get(claim, 0)
                for claim, value in before["claim_span_recall"].items()
            ):
                lost.append("span_recall")
            if lost:
                regressions.append({"case": case, "surface": surface, "metrics": lost})
    return regressions


def verify_paired_report(
    report: dict[str, Any],
    wheels: dict[str, str],
    cases: set[str],
    tasks_sha256: str,
    acceptance_sha256: str,
    fixture_revision: str,
) -> None:
    if (
        report.get("schema") != "indexed.developer-paired-score/1"
        or report.get("wheels") != wheels
    ):
        raise Blocked("Paired scorer report does not identify these exact wheels")
    if (
        report.get("complete") is not True
        or report.get("task_sha256") != tasks_sha256
        or report.get("acceptance_sha256") != acceptance_sha256
        or report.get("fixture_tree") != fixture_revision
        or sorted(report.get("cases", [])) != sorted(cases)
        or not all(
            isinstance(report.get(key), str) and report[key]
            for key in ("model", "reasoning")
        )
        or not all(
            re.fullmatch(pattern, str(report.get(key, "")))
            for key, pattern in (
                ("labels_sha256", r"[a-f0-9]{64}"),
                ("fixture_tree", r"[a-f0-9]{40}"),
            )
        )
    ):
        raise Blocked(
            "Paired scorer report lacks reviewed outcomes or frozen fixture identity"
        )
    repeats = report.get("repeats")
    pairs = report.get("pairs")
    if type(repeats) is not int or repeats < 1 or not isinstance(pairs, list):
        raise Blocked("Paired scorer report lacks the paired repetition schedule")
    expected = Counter(
        {
            (case, arms): repeats
            for case in cases
            for arms in (("ordinary", "baseline"), ("baseline", "candidate"))
        }
    )
    observed: Counter[tuple[str, tuple[str, ...]]] = Counter()
    for pair in pairs:
        if (
            not isinstance(pair, dict)
            or pair.get("comparable") is not True
            or not isinstance(pair.get("case"), str)
            or pair.get("arms")
            not in (["ordinary", "baseline"], ["baseline", "candidate"])
            or any(
                not isinstance(pair.get(side), dict)
                or pair[side].get("status") != "ok"
                or pair[side].get("success") not in (0, 1)
                for side in ("before", "after")
            )
        ):
            raise Blocked("Paired scorer report contains an incomplete pair")
        observed[pair["case"], tuple(pair["arms"])] += 1
    if observed != expected:
        raise Blocked(
            "Paired scorer report does not cover every case, arm and repetition"
        )


TIMING_REQUIRED = {
    "cli-cold-startup",
    "cli-build",
    "cli-refresh",
    "cli-repeat-search",
    "cli-repeat-expand",
    "cli-rerank-search",
    "cli-worker-search",
    "cli-global-expand",
    "mcp-startup",
    "mcp-search",
    "mcp-expand",
}


def timing_samples(
    measurements: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, list[float]]]]:
    samples: dict[str, dict[str, list[float]]] = {}
    experiment: dict[str, Any] = {}
    for row in measurements:
        captured = read(Path(row["capture"]))
        provenance = captured["provenance"]
        identity = {key: captured.get(key) for key in ("fixture", "settings")}
        identity.update(
            {
                key: provenance.get(key)
                for key in (
                    "embedding_model",
                    "neural_model",
                    "platform",
                    "python_version",
                )
            }
        )
        if not all(identity.values()) or (experiment and experiment != identity):
            raise Blocked(
                "Timing captures use different fixtures, models, host or effective settings"
            )
        experiment = identity
        if row["warmup"]:
            continue
        operations = [
            {"operation": "cli-cold-startup", "seconds": row["cold_startup_seconds"]},
            *captured["timings"],
        ]
        if worker_capture := row.get("warm_cli_capture"):
            operations.extend(read(Path(worker_capture))["timings"])
        for operation in operations:
            duration = operation["seconds"]
            if (
                not isinstance(duration, (int, float))
                or not math.isfinite(duration)
                or duration < 0
            ):
                raise Blocked("Timing capture contains an invalid duration")
            bucket = samples.setdefault(
                operation["operation"], {role: [] for role in ROLES}
            )
            bucket[row["role"]].append(duration)
    return experiment, samples


def _p95(samples: list[float]) -> float:
    return sorted(samples)[math.ceil(len(samples) * 0.95) - 1]


def calibrated_limits(measurements: list[dict[str, Any]]) -> dict[str, Any]:
    identity, samples = timing_samples(measurements)
    limits = {}
    for operation in sorted(TIMING_REQUIRED):
        baseline = samples.get(operation, {}).get("baseline", [])
        if len(baseline) < 2:
            raise Blocked(f"Baseline timing calibration lacks {operation} samples")
        p95 = _p95(baseline)
        spread = max(baseline) - min(baseline)
        margin = max(0.20 * p95, 2 * spread, 0.05)
        limits[operation] = {
            "baseline_samples_seconds": baseline,
            "baseline_p95_seconds": p95,
            "baseline_spread_seconds": spread,
            "margin_seconds": margin,
            "limit_p95_seconds": p95 + margin,
        }
    return {
        "identity": identity,
        "policy": "baseline p95 + max(20% of baseline p95, 2 × observed spread, 50 ms)",
        "operations": limits,
    }


def timing_summary(
    measurements: list[dict[str, Any]], calibration: list[dict[str, Any]]
) -> dict[str, Any]:
    identity, samples = timing_samples(measurements)
    calibrated_identity, _ = timing_samples(calibration)
    if identity != calibrated_identity:
        raise Blocked(
            "Measured timing experiment differs from the baseline calibration"
        )
    summary = {}
    for operation, arms in sorted(samples.items()):
        statistics_by_role = {
            role: {
                "count": len(values),
                "p50": statistics.median(values) if values else None,
                "p95": _p95(values) if values else None,
            }
            for role, values in arms.items()
        }
        baseline, candidate = (statistics_by_role[role] for role in ROLES)
        comparable = baseline["count"] == candidate["count"] and baseline["count"] > 0
        summary[operation] = {
            "arms": statistics_by_role,
            "paired_sample_counts": comparable,
            "p50_delta_seconds": candidate["p50"] - baseline["p50"]
            if comparable
            else None,
            "p95_delta_seconds": candidate["p95"] - baseline["p95"]
            if comparable
            else None,
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", nargs="?")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--show-build-constraints", action="store_true")
    args = parser.parse_args()
    if args.show_build_constraints:
        print("\n".join(BUILD_PINS))
        return 0
    if not args.step or not args.run:
        parser.error("step and --run are required")
    check = Check(args.run)
    try:
        if args.step in {"package_baseline", "package_candidate"}:
            check.build(args.step.removeprefix("package_"))
        elif args.step in {"host_claude_code", "host_codex", "host_opencode"}:
            check.host(args.step.removeprefix("host_").replace("_", "-"))
        else:
            getattr(check, args.step)()
    except (Blocked, OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        check.receipt["reason"] = str(exc)
        status = 2
    except Failed as exc:
        check.receipt["reason"] = str(exc)
        status = 1
    else:
        status = 0
    write(check.work / "receipt.json", check.receipt)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
