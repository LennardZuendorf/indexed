"""Isolated installed-wheel measurements for the frozen developer slice."""

from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import time
from typing import Any
from uuid import uuid4

PROFILES = ("current-source", "augmented")


def _read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _save(path: Path, obj: Any) -> None:
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )


def _digest(file: Path) -> str:
    with file.open("rb") as stream:
        from hashlib import file_digest

        return file_digest(stream, "sha256").hexdigest()


def _inventory(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): _digest(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix != ".pyc" and "__pycache__" not in p.parts
    }


def _env(runtime: Path) -> dict[str, str]:
    result = {
        "HOME": str(runtime / "home"),
        "LANG": "en_US.UTF-8",
        "PATH": os.environ["PATH"],
        "HF_HOME": (runtime / "models").read_text(),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for key in (
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
    ):
        result[key] = str(runtime / key)
    result["INDEXED__CORE__V2__SEARCH__MAX_DOCS"] = "10"
    result["UV_CACHE_DIR"] = str(runtime / "UV_CACHE_DIR")
    return result


def _collection(runtime: Path, profile: str) -> Path:
    return runtime / "home/.indexed/data/collections" / ("developer-" + profile)


def _verify(
    runtime: Path, fixture: Path, profile: str, *, candidate_only: bool = False
) -> None:
    stamp = _read(runtime / "setup.json")
    if _digest(Path(stamp["wheel"])) != stamp["sha256"] or stamp[
        "fixture"
    ] != _inventory(fixture):
        raise ValueError("wheel or frozen evidence changed")
    if (
        _inventory(runtime / profile) != stamp[profile]["workspace"]
        or _inventory(_collection(runtime, profile)) != stamp[profile]["collection"]
    ):
        raise ValueError("workspace or collection changed")
    lib = runtime / "UV_TOOL_DIR/indexed-sh/lib"
    expected = stamp["installed"]
    if candidate_only:
        pattern = re.compile(
            r"python[^/]*/site-packages/(indexed|indexed_sh-[^/]+[.]dist-info)/"
        )
        expected = {
            path: digest for path, digest in expected.items() if pattern.match(path)
        }
        actual = {}
        for folder in ("indexed", "indexed_sh-*.dist-info"):
            roots = list(lib.glob("python*/site-packages/" + folder))
            if len(roots) != 1 or not roots[0].is_dir():
                raise ValueError("Missing or ambiguous installed dependency")
            root = roots[0]
            actual.update(
                {
                    str(root.relative_to(lib) / p): digest
                    for p, digest in _inventory(root).items()
                }
            )
    else:
        actual = _inventory(lib)
    if actual != expected:
        raise ValueError("installed dependency drift")


def prepare(runtime: Path, fixture: Path, wheel: Path) -> None:
    runtime.mkdir(mode=0o700)
    (runtime / "models").write_text(str(Path(os.environ["HF_HOME"]).resolve()))
    env = _env(runtime)
    if seed := os.environ.get("DEVELOPER_CACHE_SEED"):
        if runtime.is_relative_to(Path(seed).resolve()):
            raise ValueError("Cache seed contains runtime")
        shutil.copytree(seed, runtime / "UV_CACHE_DIR", symlinks=True)
    for line in (fixture / "frozen.sha256").read_text().splitlines():
        if _digest(fixture / line[66:]) != line[:64]:
            raise ValueError("fixture drift")
    stamp: dict[str, Any] = dict(
        wheel=str(wheel), sha256=_digest(wheel), fixture=_inventory(fixture)
    )

    def run(args: list[str], log: str, cwd: Path) -> float:
        start = time.monotonic()
        with (runtime / log).open("wb") as stream:
            subprocess.run(
                args,
                cwd=cwd,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=True,
            )
        return time.monotonic() - start

    freeze = subprocess.check_output(
        [
            "uv",
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--format",
            "requirements-txt",
        ]
    )
    (runtime / "constraints.txt").write_bytes(freeze)
    stamp["install_s"] = run(
        [
            "uv",
            "--no-config",
            "tool",
            "install",
            "--python",
            sys.executable,
            "--constraints",
            str(runtime / "constraints.txt"),
            str(wheel),
        ],
        "install.log",
        runtime,
    )
    binary = runtime / "UV_TOOL_BIN_DIR/indexed"
    (runtime / "bin").mkdir()
    (runtime / "bin/indexed").symlink_to(binary)
    python = runtime / "UV_TOOL_DIR/indexed-sh/bin/python"
    run(
        [
            str(python),
            "-I",
            "-c",
            "import indexed,importlib.metadata as m;print(indexed.__file__,m.version('indexed-sh'));assert 'site-packages' in indexed.__file__",
        ],
        "origin.log",
        runtime,
    )
    stamp["init_s"] = run([str(binary), "init"], "init.log", runtime)
    for profile in PROFILES:
        workspace = runtime / profile
        shutil.copytree(fixture / profile / "evidence", workspace / "evidence")
        shutil.copy(fixture / profile / "origins.json", workspace)
        name = "developer-" + profile
        elapsed = run(
            [
                str(binary),
                "index",
                "create",
                "files",
                "--collection",
                name,
                "--path",
                str(workspace / "evidence"),
                "--no-cache",
            ],
            profile + ".log",
            workspace,
        )
        (workspace / "indexed.toml").write_text(
            f'version = 1\n[collections]\nuse = ["{name}"]\n'
        )
        run(
            [
                str(python),
                "-I",
                "-c",
                "from indexed.config import get_config;from indexed.cli.composition import register_app_config;from indexed.core.facade_config import resolve_search_config;register_app_config(get_config());print(resolve_search_config().model_dump_json())",
            ],
            profile + "-settings.json",
            workspace,
        )
        settings = _read(runtime / (profile + "-settings.json"))
        if settings["max_docs"] != 10:
            raise ValueError("Expected 10 documents")
        collection = _collection(runtime, profile)
        if str(_read(collection / "manifest.json")["version"]) != "2":
            raise ValueError("expected v2 collection")
        chunks = []
        for item in _read(collection / "storage/docstore.json")[
            "docstore/data"
        ].values():
            node = item["__data__"]
            meta = node["metadata"]
            chunks.append(
                dict(
                    source=meta["source_id"],
                    chunk=meta["chunk_number"],
                    text_sha256=sha256(node["text"].encode()).hexdigest(),
                    start=meta.get("start_line"),
                    end=meta.get("end_line"),
                )
            )
        if {Path(c["source"]).name for c in chunks} != {
            p.name for p in (workspace / "evidence").iterdir()
        }:
            raise ValueError("source inventory mismatch")
        stamp[profile] = dict(
            index_s=elapsed,
            settings=settings,
            collection=_inventory(collection),
            workspace=_inventory(workspace),
            chunks=sorted(chunks, key=lambda c: (c["source"], c["chunk"])),
        )
    stamp["installed"] = _inventory(runtime / "UV_TOOL_DIR/indexed-sh/lib")
    _save(runtime / "setup.json", stamp)


def inspect_payload(payload: dict, name: str) -> None:
    if (
        payload.get("schema") != "indexed.search/1"
        or payload.get("collection_errors")
        or payload.get("collections") != [name]
        or not isinstance(payload.get("documents"), list)
    ):
        raise ValueError("invalid or failed search")


def _markdown(text: str) -> str:
    # The Markdown reader wraps inline code in fenced blocks and splits paragraphs.
    return " ".join(re.findall(r"\w+|[^\w\s`]", text))


def grade(fixture: Path, profile: str, case: str, payload: dict) -> dict:
    names = _read(fixture / "scorer/crosswalk.json")
    claims = _read(fixture / "scorer/claims.json")
    root = fixture / profile / "evidence"
    docs = {d["id"]: (n, d) for n, d in enumerate(payload["documents"], 1)}
    if len(docs) != len(payload["documents"]) or not set(docs) <= set(names.values()):
        raise ValueError("Unexpected or duplicate document identity")

    def anchor_status(anchor: str) -> dict:
        alias, span = anchor.split(":")
        file = names[alias]
        start, end = map(int, span.split("-"))
        result: dict[str, Any] = dict(file=file, span=span, opens=[])
        if not (root / file).exists():
            if file in docs:
                raise ValueError("Retrieved out-of-profile document")
            return dict(result, status="absent")
        if file not in docs:
            return dict(result, status="not_returned")
        rank, doc = docs[file]
        source = (root / file).read_text().splitlines()
        needed = {i for i in range(start, end + 1) if source[i - 1].strip()}
        invalid = False
        for hit in doc["hits"]:
            locator = hit.get("locator") or {}
            text = hit["text"]
            kind = locator.get("kind")
            path = locator.get("path") or doc.get("path")
            location_ok = not path or Path(path).name == file
            if kind == "line_span":
                lo, hi = locator.get("start_line"), locator.get("end_line")
                if (
                    type(lo) is not int
                    or type(hi) is not int
                    or not 1 <= lo <= hi <= len(source) + 1
                ):
                    invalid = True
                    continue
                left, right = max(start, lo), min(end, hi)
                if left > right:
                    if "\n".join(source[start - 1 : end]).strip() in text:
                        invalid = True
                    continue
            else:
                left, right = start, end
                location_ok &= kind in {"headings", "document"}
            if file.endswith(".md") and kind == "headings":
                normalized = _markdown(text)
                covered = {i for i in needed if _markdown(source[i - 1]) in normalized}
            else:
                passage = "\n".join(source[left - 1 : right]).strip()
                if not passage or passage not in text:
                    continue
                covered = needed.intersection(range(left, right + 1))
            if not covered:
                continue
            if not location_ok:
                invalid = True
                continue
            result["opens"].append(
                hit.get("_open", "not_requested" if hit.get("ref") else "no_handle")
            )
            needed.difference_update(covered)
        status = "supported"
        if rank > 5:
            status = "outside_cut"
        elif needed:
            status = "invalid_locator" if invalid else "missing_span"
        return dict(result, rank=rank, status=status)

    results = {}
    for key, claim in claims.items():
        if key[:-1] != case or not claim["bundles"]:
            continue
        bundles = [[anchor_status(a) for a in b] for b in claim["bundles"]]
        results[key] = dict(
            hit=any(all(a["status"] == "supported" for a in b) for b in bundles),
            bundles=bundles,
        )
    return results


def history_rows(
    fixture: Path, profile: str, scores: dict, diagnostic: dict
) -> list[dict]:
    claims = _read(fixture / "scorer/claims.json")
    origins = {
        entry["file"]: entry for entry in _read(fixture / "augmented/origins.json")
    }
    rows = []
    for claim, score in scores.items():
        if not claims[claim]["current_source_gap"]:
            continue
        anchors = score["bundles"][0]
        first = anchors[0]
        origin = origins[first["file"]]
        check = diagnostic[claim]["bundles"][0][0]
        rows.append(
            dict(
                claim=claim,
                profile=profile,
                origin=origin,
                repo=origin["repo"],
                revision=origin["revision"],
                parent=origin.get("parent"),
                paths=origin.get("paths", [origin.get("path")]),
                spans=[a["span"] for a in anchors],
                present=first["status"] != "absent",
                rank=first.get("rank"),
                floor_zero_rank=check.get("rank"),
                hit=score["hit"],
                outcomes=[a["status"] for a in anchors],
                opens=[status for a in anchors for status in a["opens"]],
            )
        )
    return rows


def _open_status(payload: dict, doc: dict, hit: dict) -> str:
    ref = payload.get("reference", {})
    if payload.get("schema") != "indexed.expand/1":
        return "failed"
    if (ref.get("document_id"), ref.get("collection"), ref.get("chunk")) != (
        doc["id"],
        doc["collection"],
        hit["chunk"],
    ):
        return "stale"
    if not any(
        c["chunk"] == hit["chunk"] and c["text"] == hit["text"]
        for c in payload["chunks"]
    ):
        return "text_mismatch"
    return "opened"


async def probe(runtime: Path, fixture: Path, profile: str, out: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    _verify(runtime, fixture, profile)
    out.mkdir()
    root = runtime / profile
    server = StdioServerParameters(
        command=str(runtime / "bin/indexed"),
        args=["mcp", "run", "--workspace", str(root)],
        env=_env(runtime),
        cwd=root,
    )
    start = time.monotonic()
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        _save(out / "init.json", dict(seconds=time.monotonic() - start))

        async def call(tool: str, args: dict, label: str) -> dict:
            start = time.monotonic()
            result = await asyncio.wait_for(session.call_tool(tool, args), 60)
            _save(
                out / (label + ".json"),
                dict(
                    seconds=time.monotonic() - start,
                    args=args,
                    response=result.model_dump(mode="json"),
                ),
            )
            if result.isError:
                raise ValueError("protocol error")
            if result.structuredContent is not None:
                return result.structuredContent
            return json.loads(getattr(result.content[0], "text"))

        denied = await call(
            "search_collection", {"collection": "outside", "query": "scope"}, "outside"
        )
        if denied.get("type") != "CollectionOutsideScopeError":
            raise ValueError("scope failure")
        history = []
        summary = {}
        cases = {
            case["id"]: case
            for case in _read(fixture / profile / "cases.json")["cases"]
        }
        for key, question in _read(fixture / "scorer/questions.json").items():
            payload = await call(
                "search", {"query": question, "min_relevance": 0.45}, key
            )
            inspect_payload(payload, "developer-" + profile)
            zero = await call(
                "search", {"query": question, "min_relevance": 0.0}, key + "-zero"
            )
            inspect_payload(zero, "developer-" + profile)
            if (
                payload.get("min_relevance") != 0.45
                or zero.get("min_relevance", 0) != 0
            ):
                raise ValueError("Unexpected relevance floor")
            diagnostic = grade(fixture, profile, key, zero)
            _save(out / (key + "-zero-claims.json"), diagnostic)
            case = cases[key]
            ranks = {doc["id"]: i for i, doc in enumerate(payload["documents"], 1)}
            best = min(
                (ranks[file] for file in case["relevant"] if file in ranks),
                default=None,
            )
            opens = {}
            for n, doc in enumerate(payload["documents"][:5]):
                for i, hit in enumerate(doc["hits"]):
                    if i and doc["id"] not in case["relevant"]:
                        continue
                    label = f"{key}-open-{n}-{i}"
                    status = "no_handle"
                    if hit.get("ref"):
                        expanded = await call(
                            "expand", {"reference": hit["ref"]}, label
                        )
                        status = _open_status(expanded, doc, hit)
                    hit["_open"] = opens[label] = status
            scores = grade(fixture, profile, key, payload)
            _save(out / (key + "-claims.json"), scores)
            history.extend(history_rows(fixture, profile, scores, diagnostic))
            summary[key] = dict(
                refs=payload.get("refs"),
                opens=opens,
                ranks=ranks,
                eligible=bool(case["relevant"]),
                top1=best == 1,
                top5=bool(best and best <= 5),
                reciprocal_rank=1 / best if best else 0,
                distractors={
                    file: ranks[file] for file in case["distractors"] if file in ranks
                },
                suppressed=[
                    doc["id"] for doc in zero["documents"] if doc["id"] not in ranks
                ],
                healthy_empty=not zero["documents"] and not ranks,
                evidence_hits=sum(c["hit"] for c in scores.values()),
                eligible_claims=sum(
                    any(all(a["status"] != "absent" for a in b) for b in c["bundles"])
                    for c in scores.values()
                ),
            )
            _save(out / "summary.json", summary)
            _save(out / "history-355.json", history)
    _verify(runtime, fixture, profile)


def schedule(cases: list[str], seed: int) -> list[tuple[int, str, list[str]]]:
    rng = random.Random(seed)
    rows = []
    for repeat in range(1, 4):
        order = cases.copy()
        rng.shuffle(order)
        for i, key in enumerate(order):
            arms = ["baseline", "assisted"]
            if (i + repeat) % 2:
                arms.reverse()
            rows.append((repeat, key, arms))
    return rows


_POLICY = [
    "-c",
    'permissions.developer.filesystem={":minimal"="read","/private/tmp"="deny",":workspace_roots"="read","/opt/homebrew"="read"}',
    "-c",
    "permissions.developer.network.enabled=false",
]


def _command(runtime: Path, codex: Path, arm: str) -> list[str]:
    root = runtime / "augmented"
    command = [
        str(codex),
        "-a",
        "never",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--json",
        "--color",
        "never",
        "--skip-git-repo-check",
        "-C",
        str(root),
        "-m",
        "gpt-6.2-sol",
        *_POLICY,
    ]
    settings: dict[str, Any] = {
        "model_reasoning_effort": "medium",
        "default_permissions": "developer",
        "suppress_unstable_features_warning": True,
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        "allow_login_shell": False,
        "shell_environment_policy.inherit": "none",
        "shell_environment_policy.set.PATH": "/opt/homebrew/bin:/usr/bin:/bin",
    }
    for flag in ("apps", "hooks", "plugins", "multi_agent", "multi_agent_v2"):
        command.extend(["--disable", flag])
    command.extend(["--enable", "skip_host_skill_discovery"])
    if arm == "assisted":
        settings.update(
            {
                "mcp_servers.indexed.command": str(runtime / "bin/indexed"),
                "mcp_servers.indexed.args": ["mcp", "run", "--workspace", str(root)],
                "mcp_servers.indexed.cwd": str(root),
                "mcp_servers.indexed.required": True,
                "mcp_servers.indexed.default_tools_approval_mode": "approve",
                "mcp_servers.indexed.enabled_tools": [
                    "search",
                    "search_collection",
                    "expand",
                ],
            }
        )
        for name, value in _env(runtime).items():
            settings["mcp_servers.indexed.env." + name] = value
    for name, value in settings.items():
        command.extend(["-c", name + "=" + json.dumps(value)])
    return command


_TOOLS = {
    "command_execution",
    "mcp_tool_call",
    "dynamic_tool_call",
    "web_search",
    "file_change",
    "collab_tool_call",
}


def summarize_turn(events: list[dict], arm: str, code: int, seconds: float) -> dict:
    """Replay the recorded stream with the same budget rules used at collection."""
    started = finished = invalid = False
    previous = 0.0
    starts: dict[str, float] = {}
    done = set()
    wrappers: dict[str, str] = {}
    closed = set()
    errors = size = 0
    answer = ""
    usage = None
    latency = []
    for record in events:
        elapsed = record["elapsed_s"]
        event = record["event"]
        if not previous <= elapsed <= seconds or finished:
            raise ValueError("Invalid trace timing or terminal order")
        previous = elapsed
        action = event["type"]
        item = event.get("item", {})
        kind = item.get("type")
        if action == "turn.started":
            invalid |= started
            started = True
        elif action == "turn.completed":
            finished = True
            usage = event.get("usage")
        elif action in {"error", "turn.failed"}:
            invalid = True
        elif action == "item.completed" and kind == "agent_message":
            answer = item["text"]
        elif (
            kind == "error"
            and action == "item.completed"
            and not started
            and item.get("severity") == "warning"
            and item.get("message", "").startswith(
                "Under-development features enabled: skip_host_skill_discovery."
            )
            and "suppress_unstable_features_warning" in item["message"]
        ):
            continue
        elif kind == "tool_call":
            # Codex groups zero or more leaf calls behind an exec/wait lifecycle.
            wrapper = item.get("id")
            tool = item.get("tool")
            if (
                not started
                or not wrapper
                or tool not in ("exec", "wait")
                or item.get("error")
                or item.get("status") == "failed"
            ):
                invalid = True
            elif action == "item.started":
                invalid |= wrapper in wrappers or wrapper in closed
                wrappers[wrapper] = tool
            elif action == "item.completed":
                invalid |= wrappers.pop(wrapper, None) != tool
                closed.add(wrapper)
            else:
                invalid = True
        elif kind in _TOOLS:
            token = item["id"]
            invalid |= not started or token in done
            if kind == "mcp_tool_call":
                invalid |= (
                    arm != "assisted"
                    or item.get("server") != "indexed"
                    or item.get("tool") not in {"search", "search_collection", "expand"}
                )
            elif kind != "command_execution":
                invalid = True
            if action == "item.started":
                invalid |= token in starts
                starts[token] = elapsed
            elif action == "item.completed":
                invalid |= token not in starts
                done.add(token)
                output = item.get("aggregated_output")
                if output is None:
                    output = json.dumps(
                        item.get("result") or item.get("error"),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                size += len(output.encode())
                failed = bool(
                    item.get("error")
                    or item.get("exit_code")
                    or item.get("status") == "failed"
                )
                errors += failed
                if kind == "mcp_tool_call":
                    result = item.get("result") or {}
                    invalid |= (
                        failed
                        or item.get("status") != "completed"
                        or not result
                        or bool(result.get("isError") or result.get("is_error"))
                    )
                    latency.append(1000 * (elapsed - starts.get(token, elapsed)))
        elif action.startswith("item.") and kind not in {
            "agent_message",
            "todo_list",
            "plan",
        }:
            invalid = True
    status = "invalid"
    if started and not invalid:
        if len(starts) > 12:
            status = "overbudget"
        elif seconds >= 120:
            status = "timeout"
        elif (
            finished
            and code == 0
            and answer.strip()
            and isinstance(usage, dict)
            and all(
                type(usage.get(k)) is int and usage[k] >= 0
                for k in ("input_tokens", "output_tokens")
            )
            and not wrappers
            and starts.keys() == done
        ):
            status = "ok"
    return dict(
        status=status,
        exit_code=code,
        seconds=seconds,
        calls=len(starts),
        completed=len(done),
        errors=errors,
        bytes=size,
        usage=usage,
        answer=answer,
        retrieval_ms=latency,
    )


def _turn(
    runtime: Path,
    fixture: Path,
    codex: Path,
    out: Path,
    key: str,
    arm: str,
    repeat: int,
) -> dict:
    root = runtime / "augmented"
    dest = out / uuid4().hex
    dest.mkdir()
    home = dest / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "SHELL": "/bin/bash",
        "TERM": "dumb",
        "CODEX_HOME": os.environ.get("CODEX_HOME", str(Path.home() / ".codex")),
    }
    command = _command(runtime, codex, arm)
    _save(dest / "command.json", command)
    prompt = fixture / "scorer/prompts" / (key + ".txt")
    start = time.monotonic()
    with (
        prompt.open("rb") as source,
        (dest / "stderr.log").open("wb") as error,
        (dest / "events.jsonl").open("w") as trace,
    ):
        import threading

        proc = subprocess.Popen(
            [*command, "-"],
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=error,
            cwd=root,
            env=env,
        )
        timer = threading.Timer(120, proc.kill)
        timer.start()
        attempts = set()
        records = []
        try:
            assert proc.stdout
            for line in proc.stdout:
                elapsed = time.monotonic() - start
                event = json.loads(line)
                item = event.get("item", {})
                kind = item.get("type")
                if kind == "reasoning":
                    continue
                record = dict(elapsed_s=elapsed, event=event)
                trace.write(json.dumps(record) + "\n")
                records.append(record)
                if kind in _TOOLS:
                    attempts.add(item["id"])
                    if len(attempts) > 12:
                        proc.kill()
                        break
            code = proc.wait()
            seconds = time.monotonic() - start
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    stats = summarize_turn(records, arm, code, seconds)
    (dest / "answer.txt").write_text(stats["answer"])
    return {
        "case": key,
        "pass": repeat,
        "arm": arm,
        "id": dest.name,
        "schedule_sha256": _digest(out / "schedule.json"),
        "prompt_sha256": _digest(prompt),
        "command_sha256": _digest(dest / "command.json"),
        "trace_sha256": _digest(dest / "events.jsonl"),
        **stats,
    }


def run_pairs(
    runtime: Path,
    fixture: Path,
    codex: Path,
    out: Path,
    *,
    seed: int,
    smoke: bool = False,
) -> None:
    root = runtime / "augmented"
    out.mkdir(mode=0o700)
    preflight = """set -eu
cat origins.json >/dev/null
for path in "$@"; do
    if cat "$path" >/dev/null 2>&1; then exit 1; fi
done
if curl -sf --max-time 3 https://pypi.org >/dev/null; then exit 1; fi"""
    stamp = _read(runtime / "setup.json")
    protected = [
        fixture / "scorer/claims.json",
        runtime / "setup.json",
        Path.cwd() / "pyproject.toml",
        Path(stamp["wheel"]),
        _collection(runtime, "augmented") / "storage/docstore.json",
    ]
    for folder in (
        runtime / "UV_CACHE_DIR",
        runtime / "XDG_CACHE_HOME",
        Path((runtime / "models").read_text()),
    ):
        sentinel = next((file for file in folder.rglob("*") if file.is_file()), None)
        if sentinel:
            protected.append(sentinel)
    if not all(path.is_file() for path in protected):
        raise ValueError("Missing preflight file")
    subprocess.run(
        [
            str(codex),
            "sandbox",
            "-C",
            str(root),
            "-P",
            "developer",
            *_POLICY,
            "--",
            "/bin/sh",
            "-c",
            preflight,
            "sh",
            *map(str, protected),
        ],
        check=True,
    )
    cases = sorted(_read(fixture / "scorer/questions.json"))
    order = schedule(cases, seed)
    if smoke:
        order = order[:1]
    _save(
        out / "schedule.json",
        dict(
            order=order,
            seed=seed,
            smoke=smoke,
            codex=subprocess.check_output([str(codex), "--version"], text=True),
            wheel=stamp["sha256"],
            claims_sha256=_digest(fixture / "scorer/claims.json"),
            prompts={
                case: _digest(fixture / "scorer/prompts" / (case + ".txt"))
                for case in cases
            },
            commands={
                arm: _command(runtime, codex, arm) for arm in ("baseline", "assisted")
            },
        ),
    )
    _verify(runtime, fixture, "augmented")
    index: list[dict] = []
    for repeat, key, arms in order:
        for attempt in range(2):
            pair = []
            for arm in arms:
                _verify(runtime, fixture, "augmented", candidate_only=True)
                row = _turn(runtime, fixture, codex, out, key, arm, repeat)
                _verify(runtime, fixture, "augmented", candidate_only=True)
                pair.append(row)
                row["wheel"] = stamp["sha256"]
                receipt = out / row["id"] / "receipt.json"
                _save(receipt, row)
                row["receipt_sha256"] = _digest(receipt)
            if all(row["status"] != "invalid" for row in pair):
                break
        if len(index) + len(pair) == 2 * len(order):
            _verify(runtime, fixture, "augmented")
        index.extend(pair)
        _save(out / "index.json", index)
        if any(row["status"] == "invalid" for row in pair):
            raise RuntimeError("Incomplete trial, see trace receipts")
    _save(
        out / "blind.json",
        {
            r["id"]: dict(case=r["case"], answer=r["answer"])
            for r in sorted(index, key=lambda r: r["id"])
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "probe", "pair"):
        cmd = commands.add_parser(name)
        for flag in ["fixture", "runtime", "wheel" if name == "prepare" else "out"]:
            cmd.add_argument(
                "--" + flag, type=lambda arg: Path(arg).resolve(), required=True
            )
        if name == "probe":
            cmd.add_argument("--profile", choices=PROFILES, required=True)
        if name == "pair":
            cmd.add_argument("--codex", type=Path, required=True)
            cmd.add_argument("--seed", type=int, required=True)
            cmd.add_argument("--smoke", action="store_true")
    args = vars(parser.parse_args())
    command = args.pop("command")
    if command == "prepare":
        prepare(**args)
    elif command == "probe":
        asyncio.run(probe(**args))
    else:
        run_pairs(**args)


if __name__ == "__main__":
    main()
