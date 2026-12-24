"""Measure checkout operations on the candidate installed by developer_eval_run."""

from __future__ import annotations

from hashlib import file_digest, sha256
import sys
import asyncio
import argparse
import math
import shutil
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from typing import Any


def check_hit(payload: dict[str, Any], value: str) -> None:
    if (
        payload.get("schema") != "indexed.search/1"
        or payload.get("collections") != ["checkout"]
        or payload.get("collection_errors")
        or len(payload["documents"]) != 1
    ):
        raise ValueError("Unexpected search scope")
    doc = payload["documents"][0]
    if Path(doc["id"]).name != "api.py" or not doc["hits"]:
        raise ValueError("Unexpected file")
    hits = [
        h for h in doc["hits"] if not (h.get("chunk") == 0 and h["text"] == "api.py")
    ]
    if not hits:
        raise ValueError("No matching passage")
    for hit in hits:
        locator = hit["locator"]
        if (
            hit["text"].strip() != _source(value).strip()
            or locator.get("kind") != "line_span"
            or locator["start_line"] != 1
            or locator["end_line"] != 2
        ):
            raise ValueError("Wrong checkout content or source range")


def _source(value: str) -> str:
    return f"def lookup():\n    return '{value}'\n"


def _seed(repo: Path, env: dict[str, str]) -> str:
    repo.mkdir()

    def git(*args: str, stdin: str | None = None) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=repo, env=env, input=stdin, text=True
        ).strip()

    git("init", "-q", "--initial-branch=main", "--object-format=sha1")
    for name in ("main", "topic"):
        text = _source(name)
        parent = "from refs/heads/main\n" if name == "topic" else ""
        git(
            "fast-import",
            "--quiet",
            stdin=(
                f"commit refs/heads/{name}\ncommitter Fixture <fixture@example.invalid> 1700000000 +0000\n"
                f"data {len(name)}\n{name}\n{parent}M 100644 inline api.py\ndata {len(text)}\n{text}\n\n"
            ),
        )
    git("checkout", "-q", "main", "--", "api.py")
    return git("show-ref", "--heads")


def measure_workflows(runtime: Path, out: Path) -> None:
    """Write raw installed CLI observations. One smoke is insufficient for a speed claim."""
    runtime = runtime.resolve()
    setup = json.loads((runtime / "setup.json").read_bytes())
    with Path(setup["wheel"]).open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != setup["sha256"]:
            raise ValueError("Candidate wheel changed")
    out.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        home.mkdir()
        repo = root / "repo"
        linked = root / "linked"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "LANG": "en_US.UTF-8",
            "HF_HOME": (runtime / "models").read_text(),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "INDEXED__DEVELOPER__HISTORY": "true",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        cache = json.loads(
            subprocess.check_output(
                [
                    str(runtime / "UV_TOOL_DIR/indexed-sh/bin/python"),
                    "-I",
                    str(Path(__file__).resolve()),
                ],
                cwd=root,
                env=env,
                timeout=120,
            )
        )
        cache["sha256"] = setup["sha256"]
        (out / "cache.json").write_text(json.dumps(cache, indent=2) + "\n")
        refs = _seed(repo, env)
        collection = home / ".indexed/data/collections/checkout"
        receipt = {
            "sha256": setup["sha256"],
            "refs": refs,
            "samples": records,
            "comparison": "operational smoke only",
            "cache": "cache.json",
            "peak_rss": None,
            "git_processes": None,
        }

        def call(
            tree: Path,
            operation: str,
            *args: str,
            expected: str | None = None,
            reject: str | None = None,
        ) -> None:
            start = time.monotonic_ns()
            result = subprocess.run(
                [str(runtime / "bin/indexed"), "--simple-output", "index", *args],
                env=env,
                cwd=tree,
                text=True,
                capture_output=True,
                timeout=300,
            )
            elapsed = time.monotonic_ns() - start
            sample = dict(
                operation=operation,
                checkout=tree.name,
                elapsed_ns=elapsed,
                status=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
                index_bytes=sum(
                    p.stat().st_size for p in collection.rglob("*") if p.is_file()
                ),
            )
            records.append(sample)
            if reject:
                if not result.returncode:
                    payload = json.loads(result.stdout)
                    if payload.get("documents") != [] or not payload.get(
                        "collection_errors"
                    ):
                        raise ValueError(
                            f"{operation}: silently accepted stale evidence"
                        )
                if reject not in result.stdout + result.stderr:
                    raise ValueError(f"{operation}: expected {reject}")
            else:
                result.check_returncode()
                if expected:
                    payload = json.loads(result.stdout)
                    check_hit(payload, expected)
                    if Path(payload["documents"][0]["path"]) != tree / "api.py":
                        raise ValueError("Wrong worktree path")
            sample["verified"] = True

        query = ("search", "lookup", "--collection", "checkout", "--json")
        try:
            call(
                repo,
                "initial index",
                "create",
                "files",
                "--path",
                str(repo),
                "--collection",
                "checkout",
                "--include",
                "api[.]py",
                "--checkout-index",
                "--no-cache",
            )
            call(repo, "first lookup", *query, expected="main")
            call(repo, "repeat lookup", *query, expected="main")

            def git(*args: str) -> None:
                subprocess.run(["git", *args], cwd=repo, env=env, check=True)

            git("switch", "-q", "topic")
            call(repo, "unindexed switch", *query, reject="unavailable")
            call(repo, "branch index", "update", "checkout")
            call(repo, "branch lookup", *query, expected="topic")
            git("switch", "-q", "main")
            call(repo, "switch back", *query, expected="main")
            git("worktree", "add", "-q", "--detach", str(linked))
            for tree, value in ((repo, "left"), (linked, "right")):
                (tree / "api.py").write_text(_source(value))
                call(
                    tree,
                    "dirty lookup",
                    *query,
                    reject="stale" if tree == repo else "unavailable",
                )
                call(
                    tree,
                    "one-file update" if tree == repo else "detached index",
                    "update",
                    "checkout",
                )
            call(linked, "detached lookup", *query, expected="right")
            call(repo, "sibling lookup", *query, expected="left")
            (linked / "api.py").write_text(_source("main"))
            git("worktree", "remove", str(linked))
            for stage in ("mark", "collect"):
                call(repo, stage, "update", "checkout")
            data = json.loads(
                (collection / ".checkout-index/bindings.json").read_bytes()
            )
            if (
                len(data["bindings"]) != 2
                or data["retired"]
                or any(row["root"] != str(repo) for row in data["bindings"].values())
            ):
                raise ValueError("Retirement failed")
            call(repo, "after cleanup", *query, expected="left")
        finally:
            (out / "checkouts.json").write_text(json.dumps(receipt, indent=2) + "\n")


def _index(root: Path, scope: str, chunks: int) -> Path:
    """Synthetic v2 search files, with identical node IDs and conflicting content."""
    from indexed.core.v2.manifest import V2Manifest
    from indexed.protocols.models import ReaderDetails

    path = root / scope
    storage = path / "storage"
    storage.mkdir(parents=True)
    date = "2024-01-01T00:00:00Z"
    manifest = V2Manifest.new(
        collection_name=scope,
        reader=ReaderDetails(type="localFiles"),
        embedding_model="synthetic",
        dimension=2,
        created_time=date,
        updated_time=date,
        last_modified_document_time=date,
        number_of_documents=1,
        number_of_chunks=chunks,
    )
    (path / "manifest.json").write_text(json.dumps(manifest.to_disk()))
    docs = {
        str(i): {
            "__type__": "1",
            "__data__": {"id_": str(i), "text": f"{scope}:api.py:{i + 1}"},
        }
        for i in range(chunks)
    }
    (storage / "docstore.json").write_text(json.dumps({"docstore/data": docs}))
    vectors = {key: ([1, 0] if key == "0" else [0, 1]) for key in docs}
    (storage / "default__vector_store.json").write_text(
        json.dumps({"embedding_dict": vectors})
    )
    return path


def cache_workload(root: Path) -> dict[str, Any]:
    """Run in a fresh process. Cache-state contrast only, no optimization claim."""
    from hashlib import sha256
    from statistics import median
    from math import ceil
    from indexed.core.v2 import loaded

    def query(path, read):
        start = time.monotonic_ns()
        index = read(path)
        matches = index.nearest([1, 0], 1)
        elapsed = time.monotonic_ns() - start
        if (
            matches != [("0", 1.0)]
            or index.docs["0"].get_content() != f"{path.name}:api.py:1"
            or len(index.docs) != index.manifest.number_of_chunks
        ):
            raise ValueError("Wrong scope, range or evidence")
        return elapsed

    start = time.monotonic_ns()
    left = _index(root, "left", 64)
    right = _index(root, "right", 49937)
    overflow = _index(root, "overflow", 50001)
    setup = time.monotonic_ns() - start
    files = sorted(p for p in root.rglob("*") if p.is_file())
    fingerprint = sha256()
    for path in files:
        fingerprint.update(str(path.relative_to(root)).encode())
        with path.open("rb") as stream:
            fingerprint.update(file_digest(stream, "sha256").digest())

    load = loaded.load_collection

    def require(*paths):
        if set(loaded._collections) != {str(p.absolute()) for p in paths}:
            raise ValueError("Unexpected cache retention or eviction")

    first = query(left, load)
    large = query(overflow, load)
    require(left)
    pressure = query(right, load)
    require(right)
    reload_ns = query(left, load)
    require(left)
    runs: list[dict[str, Any]] = []
    for run in range(3):
        pairs = []
        for i in range(30):
            arms = [("uncached", loaded._read_collection), ("cached", load)]
            if (i + run) % 2:
                arms.reverse()
            pairs.append({arm: query(left, read) for arm, read in arms})
            require(left)

        def ratio(stat):
            return stat([p["cached"] for p in pairs]) / stat(
                [p["uncached"] for p in pairs]
            )

        runs.append(
            dict(
                pairs=pairs,
                median_ratio=ratio(median),
                p95_ratio=ratio(lambda xs: sorted(xs)[ceil(0.95 * len(xs)) - 1]),
            )
        )
    return dict(
        operation="load and nearest (ns), 64 chunks after eviction",
        contrast="existing cache versus direct read, no product change",
        corpus_sha256=fingerprint.hexdigest(),
        index_bytes=sum(p.stat().st_size for p in files),
        setup_ns=setup,
        first_ns=first,
        overflow_ns=large,
        overflow_chunks=50001,
        pressure_ns=pressure,
        evicted="left",
        reload_ns=reload_ns,
        verified=sum(len(pair) for run in runs for pair in run["pairs"]),
        runs=runs,
        timing_threshold_only=sum(r["median_ratio"] <= 0.85 for r in runs) >= 2
        and all(r["p95_ratio"] <= 1.05 for r in runs),
    )


def _cache_main() -> None:
    with TemporaryDirectory() as tmp:
        report = cache_workload(Path(tmp))
    if os.name == "posix":
        import resource
        import sys

        report["peak_rss_bytes"] = resource.getrusage(
            resource.RUSAGE_SELF
        ).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    print(json.dumps(report))


def _p95(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def watch_budget(runs: list) -> bool:
    """Fail closed on missing controls, liveness failures or insufficient samples."""
    try:
        if len(runs) != 3:
            return False
        for n, pair in enumerate(runs):
            if len(pair) != 2:
                return False
            for index, arm in enumerate(pair):
                enabled = bool((index + n) % 2)
                if not (
                    arm["enabled"] is enabled
                    and arm["clients"] == 2
                    and arm["verified"] == len(arm["warm_ns"]) == 30
                    and all(type(t) is int and t > 0 for t in arm["warm_ns"])
                    and arm["poll_seconds"] == 2
                    and arm["quiet_seconds"] == 5
                    and arm["idle_seconds"] >= 9
                    and 0 <= arm["cpu_fraction"] < 0.01
                    and arm["peak_rss_bytes"] > 0
                    and arm["read_blocks"] >= 0
                    and arm["init_ns"] > 0
                    and arm["idle_writes"]
                    == arm["idle_embeddings"]
                    == arm["stale"]
                    == 0
                    and arm["builds"] == arm["publications"] == int(enabled)
                    and len(arm["first_ns"]) == 2
                    and all(t > 0 for t in arm["first_ns"])
                    and len(arm["build_ns"]) == len(arm["publish_ns"]) == int(enabled)
                    and all(t > 0 for t in arm["build_ns"])
                    and all(
                        5_000_000_000 <= t <= arm["fresh_ns"] for t in arm["publish_ns"]
                    )
                    and arm["fresh_clients"] == 2 * int(enabled)
                    and (
                        type(arm["fresh_ns"]) is int
                        and arm["fresh_ns"] >= 5_000_000_000
                        if enabled
                        else arm["fresh_ns"] is None
                    )
                ):
                    return False
            control, watch = sorted(pair, key=lambda a: a["enabled"])
            if _p95(watch["warm_ns"]) > 1.05 * _p95(control["warm_ns"]):
                return False
        return True
    except (ValueError, TypeError, KeyError):
        return False


def default_eligible(reports: list) -> bool:
    import re

    try:
        return (
            len(reports) == 2
            and {r["profile"] for r in reports} == {"small", "large"}
            and len({r["sha256"] for r in reports}) == 1
            and all(
                re.fullmatch(r"[a-f0-9]{64}", r["sha256"])
                and type(r["defaults"]["enabled"]) is bool
                and r["defaults"]["quiet_seconds"] == 5
                and r["defaults"]["poll_seconds"] == 2
                and (
                    r["chunks"] > 50000
                    if r["profile"] == "large"
                    else 0 < r["chunks"] <= 50000
                )
                and watch_budget(r["runs"])
                for r in reports
            )
        )
    except (KeyError, TypeError):
        return False


# (author, subject, symbol, body, independent query)
_HISTORY = [
    (
        "Ada Pierce",
        "Retry expired credentials",
        "authenticate",
        "renew_token()",
        "Ada Pierce",
    ),
    (
        "Tao Carter",
        "Skip duplicate invoices",
        "invoice",
        "unique_receipts()",
        "Tao Carter",
    ),
    (
        "Noor Meyer",
        "Mask billing addresses",
        "redact",
        "strip_location()",
        "Mask billing addresses",
    ),
    (
        "Eve Cho",
        "Reject deactivated users",
        "sign_in",
        "deny_inactive()",
        "block suspended accounts",
    ),
    (
        "Ali Malik",
        "Extend stale sessions",
        "refresh",
        "increase_lifetime()",
        "Ali Malik login duration",
    ),
    (
        "Zoe Gray",
        "Restore cancelled bookings",
        "rebook",
        "reinstate_reservation()",
        "recover voided reservations",
    ),
    ("Ira Khan", "Limit refunds", "refund", "cap_reimbursement()", "Limit refunds"),
]


def seed_history(repo: Path, env: dict[str, str]) -> list[dict]:
    """Build deterministic first-parent commits and check Git's line-level ground truth."""
    repo.mkdir()

    def git(*args, stdin=None):
        return subprocess.check_output(
            ["git", *args], cwd=repo, env=env, input=stdin, text=True
        ).strip()

    git("init", "-q", "--initial-branch=main", "--object-format=sha1")
    stream = ""
    code = ""
    for n, (author, subject, name, body, _) in enumerate(_HISTORY):
        code += f"def {name}():\n    return {body}\n"
        stamp = 1700000000 + n
        stream += (
            f"commit refs/heads/main\nmark :{n + 1}\n"
            f"author {author} <author{n}@example.invalid> {stamp} +0000\n"
            f"committer Builder <robot@example.invalid> {stamp} +0000\n"
            f"data {len(subject)}\n{subject}\n"
            + (f"from :{n}\n" if n else "")
            + f"M 100644 inline api.py\ndata {len(code)}\n{code}\n"
        )
    git("fast-import", "--quiet", stdin=stream)
    git("checkout", "-q", "main", "--", "api.py")
    blame = git("blame", "--line-porcelain", "HEAD", "--", "api.py").splitlines()
    lines = [
        (blame[i - 1].split()[0], line[7:])
        for i, line in enumerate(blame)
        if line.startswith("author ")
    ]
    rows = []
    for i, (author, subject, _, _, query) in enumerate(_HISTORY):
        start = i * 2 + 1
        commit = lines[start - 1][0]
        if (
            lines[start - 1 : start + 1] != [(commit, author)] * 2
            or git("show", "-s", "--format=%s", commit) != subject
        ):
            raise ValueError("Unexpected Git blame fixture")
        rows.append(
            dict(
                query=query,
                author=author,
                commit=commit,
                start=start,
                end=start + 1,
                path="api.py",
                text="\n".join(code.splitlines()[start - 1 : start + 1]),
            )
        )
    return rows


def _read(path):
    return json.loads(path.read_bytes())


def _index_cli(repo, env, *args):
    started = time.perf_counter_ns()
    run = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "indexed.cli.app",
            "--simple-output",
            "index",
            *args,
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=3600,
    )
    if run.returncode:
        raise ValueError(f"{args[0]} failed: {run.stdout[-600:]} {run.stderr[-600:]}")
    return run.stdout, time.perf_counter_ns() - started


def _current(collection):
    store = collection / ".checkout-index"
    (row,) = _read(store / "bindings.json")["bindings"].values()
    return store / row["generation"] / collection.name


def _bytes(path):
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _history_sizes(directory: Path):
    return dict(
        history_bytes=(directory / "history.json").stat().st_size,
        attribution_bytes=sum(
            (directory / f"attribution.{ext}").stat().st_size for ext in ("json", "npy")
        ),
        index_bytes=_bytes(directory),
    )


def _history_profile(repo, env, collection, gold):
    rows: list[dict[str, Any]] = []
    for i, expected in enumerate(gold):
        for semantic in [False, True] if i % 2 == 0 else [True, False]:
            command = [
                "history",
                "search",
                expected["query"],
                "-c",
                "checkout",
                "--limit",
                "5",
                "--json",
            ]
            if semantic:
                command.append("--semantic")
            raw, latency = _index_cli(repo, env, *command)
            payload = json.loads(raw)
            if payload["status"] != "ok" or "@example.invalid" in raw:
                raise ValueError("Unavailable history or unexpected email")
            results = payload["results"]
            row = dict(
                semantic=semantic,
                query=expected["query"],
                elapsed_ns=latency,
                results=results,
                coverage=payload["coverage"],
                rank=None,
                author=False,
                exact_range=False,
                opened=False,
            )
            for rank, result in enumerate(results, 1):
                if (
                    result["commit"] != expected["commit"]
                    or result["new_path"] != expected["path"]
                ):
                    continue
                row["rank"] = rank
                row["author"] = result["author"] == expected["author"]
                if semantic:
                    lo, hi = result["start_line"], result["end_line"]
                else:
                    hunk = result.get("hunk") or {}
                    lo = hunk.get("new_start", 0)
                    hi = lo + hunk.get("new_count", 0) - 1
                row["exact_range"] = (lo, hi) == (expected["start"], expected["end"])
                opened, row["open_ns"] = _index_cli(
                    repo,
                    env,
                    "history",
                    "open",
                    result["handle"],
                    "-c",
                    "checkout",
                    "--json",
                )
                obj = json.loads(opened)
                expected_text = expected["text"]
                if not semantic:
                    expected_text = "\n".join(
                        "+" + s for s in expected_text.splitlines()
                    )
                row["opened"] = (
                    obj["status"] == "ok"
                    and obj["metadata"]["commit"] == expected["commit"]
                    and obj["metadata"]["new_path"] == expected["path"]
                    and obj["metadata"]["author"] == expected["author"]
                    and row["exact_range"]
                    and expected_text
                    == (
                        obj["diff"] if semantic else obj["diff"].partition("\n")[2]
                    ).rstrip("\n")
                    and "@example.invalid" not in opened
                )
                break
            rows.append(row)
    summary = {}
    for semantic in (False, True):
        arm = [r for r in rows if r["semantic"] == semantic]
        summary["semantic" if semantic else "existing"] = dict(
            questions=len(arm),
            hit_at_5=sum(r["rank"] is not None for r in arm),
            missing=[r["query"] for r in arm if r["rank"] is None],
            correct_author=sum(r["author"] for r in arm),
            exact_ranges=sum(r["exact_range"] for r in arm),
            opened=sum(r["opened"] for r in arm),
        )
    before = _history_sizes(_current(collection))
    # Changing one tracked line to an uncommitted value must not inherit blame.
    file = repo / "api.py"
    file.write_text(file.read_text().replace("renew_token()", "request_code()"))
    _, update_ns = _index_cli(repo, env, "update", "checkout")
    raw, _ = _index_cli(
        repo,
        env,
        "history",
        "search",
        gold[0]["query"],
        "-c",
        "checkout",
        "--semantic",
        "--json",
    )
    after = json.loads(raw)
    if (
        after["status"] != "ok"
        or "uncommitted" not in after["coverage"]["omissions"]
        or not after["results"]
        or any(
            r["new_path"] == "api.py" and r["start_line"] <= 2 <= r["end_line"]
            for r in after["results"]
        )
    ):
        raise ValueError("Dirty attribution invalid")
    return dict(
        gold=gold,
        measurements=rows,
        summary=summary,
        **before,
        update_ns=update_ns,
        updated=_history_sizes(_current(collection)),
        after_update=after["coverage"],
    )


def _cost():
    import resource

    rows = [
        resource.getrusage(k) for k in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
    ]
    return dict(
        cpu=sum(r.ru_utime + r.ru_stime for r in rows),
        read_blocks=sum(r.ru_inblock for r in rows),
        rss=rows[0].ru_maxrss * (1 if sys.platform == "darwin" else 1024),
    )


def _stamps(root):
    return {
        p: (p.stat().st_mtime_ns, p.stat().st_ino)
        for p in root.rglob("*")
        if p.is_file()
    }


async def _watch_arm(samples: int):
    """One fresh installed process, two local clients and an isolated store."""
    from contextlib import AsyncExitStack
    from unittest.mock import patch
    from fastmcp import Client
    from indexed.cli.knowledge.commands import _checkout_index as update
    from indexed.config import checkout_generations as generations
    from indexed.core.v2.embedding import local
    from indexed.mcp.scope import set_explicit_workspace
    from indexed.mcp.server import mcp, _get_config, MCPConfig

    repo = Path.cwd()
    set_explicit_workspace(repo)
    collection = Path.home() / ".indexed/data/collections/checkout"
    original = _current(collection)
    published = [original.parent.name]
    at = []
    invalid = []
    builds = []
    embeds = []
    save = generations._save
    refresh = update.refresh_checkout
    embed = local.embed_content_only

    def counted_save(store, data):
        save(store, data)
        for binding in data["bindings"].values():
            generation = binding["generation"]
            if generation != published[-1]:
                published.append(generation)
                current, digest = generations.checkout_snapshot(repo, collection)
                if (
                    current.generation != generation
                    or current.freshness != "active"
                    or binding["head"] != current.head
                    or binding["ref"] != current.ref
                    or binding["digest"] != digest
                ):
                    invalid.append(generation)
                at.append(time.perf_counter_ns())

    def counted_refresh(workspace, collection, build, **kwargs):
        def measured(*args):
            start = time.perf_counter_ns()
            try:
                return build(*args)
            finally:
                builds.append(time.perf_counter_ns() - start)

        return refresh(workspace, collection, measured, **kwargs)

    def counted_embed(nodes, embed_model):
        embeds.append(len(nodes))
        return embed(nodes, embed_model)

    async def lookup(client, value):
        start = time.perf_counter_ns()
        reply = await client.call_tool(
            "search", {"query": "lookup", "min_relevance": 0.0}
        )
        duration = time.perf_counter_ns() - start
        payload = reply.structured_content or json.loads(
            getattr(reply.content[0], "text")
        )
        if value is None:
            if payload.get("documents") != [] or not payload.get("collection_errors"):
                raise ValueError("Dirty checkout silently returned evidence")
        else:
            api = [
                d for d in payload["documents"] if d.get("path") == str(repo / "api.py")
            ]
            check_hit({**payload, "documents": api}, value)
        return duration

    async with AsyncExitStack() as stack:
        stack.enter_context(patch.object(generations, "_save", counted_save))
        stack.enter_context(patch.object(update, "refresh_checkout", counted_refresh))
        stack.enter_context(patch.object(local, "embed_content_only", counted_embed))
        start = time.perf_counter_ns()
        # A persistent watcher needs initialize, not stateless server/discover.
        clients = [
            await stack.enter_async_context(Client(mcp, mode="legacy"))
            for _ in range(2)
        ]
        init = time.perf_counter_ns() - start
        config = _get_config(MCPConfig)
        first = [await lookup(client, "main") for client in clients]
        # Include several complete polling periods. No client calls during idle.
        stamps = _stamps(collection)
        initial = _cost()
        start = time.monotonic()
        await asyncio.sleep(10)
        idle = time.monotonic() - start
        final = _cost()
        writes = int(stamps != _stamps(collection) or bool(at) or bool(builds))
        embedded = sum(embeds)
        warm = [await lookup(clients[i % 2], "main") for i in range(samples)]

        file = repo / "api.py"
        file.write_text(_source("intermediate"))
        await asyncio.sleep(0.5)
        file.write_text(_source("final"))
        saved = time.perf_counter_ns()
        fresh = None
        if config.watch_enabled:
            await lookup(clients[0], None)
            deadline = time.monotonic() + 180
            while not at and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
            if at:
                for client in clients:
                    await lookup(client, "final")
                fresh = time.perf_counter_ns() - saved
                await asyncio.sleep(7.5)
        else:
            await asyncio.sleep(9)
            for client in clients:
                await lookup(client, None)
    return dict(
        enabled=config.watch_enabled,
        poll_seconds=config.watch_poll_interval_seconds,
        quiet_seconds=config.managed_debounce_seconds,
        clients=len(clients),
        init_ns=init,
        first_ns=first,
        warm_ns=warm,
        verified=len(warm),
        idle_seconds=idle,
        idle_writes=writes,
        idle_embeddings=embedded,
        cpu_fraction=(final["cpu"] - initial["cpu"]) / idle,
        peak_rss_bytes=_cost()["rss"],
        read_blocks=final["read_blocks"] - initial["read_blocks"],
        publications=len(at),
        publish_ns=[t - saved for t in at],
        builds=len(builds),
        build_ns=builds,
        stale=len(invalid) + sum(t - saved < 5_000_000_000 for t in at),
        fresh_ns=fresh,
        fresh_clients=(2 if fresh else 0),
    )


def _profile(root: Path, args, digest: str):
    repo = root / "repo"
    home = root / "home"
    home.mkdir()
    history = args.profile == "history"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "LANG": "en_US.UTF-8",
        "HF_HOME": str(Path(os.environ["HF_HOME"]).resolve()),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "INDEXED__DEVELOPER__HISTORY": str(history).lower(),
        "INDEXED__DEVELOPER__SEMANTIC_HISTORY": str(history).lower(),
    }
    gold = seed_history(repo, env) if history else []
    refs = gold[-1]["commit"] if history else _seed(repo, env)
    if args.profile == "large":
        for i in range(51):
            (repo / f"fields{i}.py").write_text(
                "".join(
                    f"def field_{n}():\n    return {n}\n"
                    for n in range(i * 1000, (i + 1) * 1000)
                )
            )
    (repo / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["checkout"]\n'
    )
    collection = home / ".indexed/data/collections/checkout"
    fingerprint = sha256()
    for path in sorted(repo.glob("*.py")):
        fingerprint.update(path.name.encode())
        fingerprint.update(path.read_bytes())
    _, setup = _index_cli(
        repo,
        env,
        "create",
        "files",
        "--path",
        str(repo),
        "--collection",
        "checkout",
        "--include",
        ".*[.]py",
        "--checkout-index",
        "--no-cache",
    )
    chunks = _read(_current(collection) / "manifest.json")["numberOfChunks"]
    if not chunks or (chunks > 50000) != (args.profile == "large"):
        raise ValueError(f"Unexpected fixture size: {chunks}")
    report: dict[str, Any] = dict(
        profile=args.profile,
        refs=refs,
        sha256=digest,
        setup_ns=setup,
        chunks=chunks,
        source_files=len(list(repo.glob("*.py"))),
        corpus_sha256=fingerprint.hexdigest(),
        index_bytes=_bytes(collection),
    )
    path = args.out / "report.json"
    if history:
        report.update(_history_profile(repo, env, collection, gold))
    else:
        defaults = """from indexed.mcp.server import _get_config, MCPConfig
from indexed.cli.composition import register_app_config
from indexed.config import get_config
import json
register_app_config(get_config())
c=_get_config(MCPConfig)
print(json.dumps(dict(enabled=c.watch_enabled,quiet_seconds=c.managed_debounce_seconds,poll_seconds=c.watch_poll_interval_seconds)))"""
        report["defaults"] = json.loads(
            subprocess.check_output(
                [sys.executable, "-I", "-c", defaults], cwd=repo, env=env, timeout=60
            )
        )
        snapshot = root / "snapshot"
        collection.rename(snapshot)
        runs = report["runs"] = []
        worker = """import asyncio,json,runpy,sys
run=runpy.run_path(sys.argv[1])["_watch_arm"]
with open(sys.argv[2],"x") as stream:
    json.dump(asyncio.run(run(int(sys.argv[3]))),stream)"""
        for n in range(1 if args.smoke else 3):
            pair = []
            runs.append(pair)
            for i in range(2):
                (repo / "api.py").write_text(_source("main"))
                shutil.copytree(snapshot, collection)
                arm = args.out / f"arm-{n}-{i}.json"
                env.update(
                    INDEXED__MCP__WATCH_ENABLED=str(bool((i + n) % 2)).lower(),
                )
                subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-c",
                        worker,
                        str(Path(__file__).resolve()),
                        str(arm),
                        "1" if args.smoke else "30",
                    ],
                    check=True,
                    cwd=repo,
                    env=env,
                    timeout=3600,
                )
                pair.append(_read(arm))
                path.write_text(json.dumps(report, indent=2))
                shutil.rmtree(collection)
        report["warm_p95_ratios"] = [
            _p95(watch["warm_ns"]) / _p95(control["warm_ns"])
            for control, watch in (
                sorted(pair, key=lambda a: a["enabled"]) for pair in runs
            )
        ]
        report["meets_budget"] = watch_budget(runs)
    path.write_text(json.dumps(report, indent=2))
    print(path)


def main():
    import runpy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--profile", choices=["history", "small", "large"], required=True
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="One pair with one warm search per arm, never qualifies",
    )
    args = parser.parse_args()
    digest = runpy.run_path(str(Path(__file__).with_name("measure_history.py")))[
        "verify_install"
    ](args.wheel.resolve())
    args.out = args.out.resolve()
    args.out.mkdir(parents=True)
    with TemporaryDirectory() as tmp:
        _profile(Path(tmp).resolve(), args, digest)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        _cache_main()
    else:
        main()
