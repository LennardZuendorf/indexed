"""Capture comparable search evidence from an installed wheel and three sources."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from hashlib import sha256
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
from time import perf_counter
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from mcp.types import Root, TextContent
from pydantic import FileUrl

from search_evidence import payload

COLLECTIONS = ("quarry-repo", "quarry-spec", "quarry-issues")
PROBE = "exact-workspace-symbol"
REFRESH = 'The refreshed scope receipt is "marble".'
FOREIGN = "The other checkout owns the onyx receipt."
CAP_BYTES = 16_384
COMMON_SCHEMA = "indexed.eval.packaged-evidence/1"
EMBEDDING = "sentence-transformers/all-MiniLM-L6-v2"
NEURAL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
EXPERIMENT_OPTIONS = {"evidence_mode", "max_response_bytes", "prerank", "rerank"}
COMMAND_TIMEOUT = 360
MCP_TIMEOUT = 240


def sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def write(path: Path, value: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


@dataclass
class Workflow:
    cli: Path
    daemon: Path
    directory: Path
    fixture: Path
    root: Path
    env: dict[str, str]
    timings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def workspace(self) -> Path:
        return self.root / "checkout"

    @property
    def foreign(self) -> Path:
        return self.root / "second-checkout"

    @property
    def server(self) -> Path:
        return self.root / "server"

    def command(
        self, name: str, *argv: str | Path, cwd: Path | None = None, code: int = 0
    ) -> str:
        cwd = cwd or self.workspace
        start = perf_counter()
        receipt = (
            self.directory / "commands" / f"{len(self.timings) + 1:04d}-{name}.json"
        )
        invocation = {"command": list(map(str, argv)), "cwd": str(cwd)}
        try:
            result = subprocess.run(
                argv,
                cwd=cwd,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=COMMAND_TIMEOUT,
            )
        except subprocess.TimeoutExpired as error:
            write(
                receipt,
                {
                    **invocation,
                    "timeout_seconds": COMMAND_TIMEOUT,
                    "stdout": os.fsdecode(error.stdout or b""),
                    "stderr": os.fsdecode(error.stderr or b""),
                },
            )
            raise RuntimeError(
                f"{name} exceeded {COMMAND_TIMEOUT}s: {receipt}"
            ) from error
        self.timings.append(
            {
                "operation": name,
                "seconds": perf_counter() - start,
                "status": result.returncode,
            }
        )
        write(
            receipt,
            {
                **invocation,
                "code": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            },
        )
        assert result.returncode == code, (receipt, result.stdout, result.stderr)
        return result.stdout

    def git(self, *argv: str, cwd: Path | None = None) -> str:
        return self.command("git", "git", *argv, cwd=cwd).strip()

    def commit(self, message: str, *, cwd: Path | None = None) -> str:
        self.git("add", ".", cwd=cwd)
        self.git(
            "-c",
            "user.name=Indexed Evidence",
            "-c",
            "user.email=evidence@example.test",
            "commit",
            "-qm",
            message,
            cwd=cwd,
        )
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def search(
        self,
        query: str,
        *args: str,
        cwd: Path | None = None,
        operation: str = "cli-search",
    ) -> dict[str, Any]:
        return payload(
            self.command(
                operation, self.cli, "index", "search", query, "--json", *args, cwd=cwd
            )
        )

    def expand(
        self,
        ref: str,
        *,
        cwd: Path | None = None,
        code: int = 0,
        operation: str = "cli-expand",
    ) -> dict[str, Any]:
        return payload(
            self.command(
                operation,
                self.cli,
                "index",
                "expand",
                ref,
                "--json",
                "--before",
                "0",
                "--after",
                "0",
                cwd=cwd,
                code=code,
            )
        )


def isolated_env(
    home: Path, hf_home: Path, hub: Path, k: int, floor: float
) -> dict[str, str]:
    return {
        **{
            name: os.environ[name]
            for name in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "NO_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
                "no_proxy",
            )
            if name in os.environ
        },
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "HF_HOME": str(hf_home),
        "HF_HUB_CACHE": str(hub),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "INDEXED__RUNTIME__ENABLED": "false",
        "INDEXED__CORE__V2__SEARCH__MAX_DOCS": str(k),
        "INDEXED__CORE__V2__SEARCH__MAX_CHUNKS": str(k * 3),
        "INDEXED__CORE__V2__SEARCH__MIN_RELEVANCE": str(floor),
        "INDEXED__CORE__V2__RERANK__ENABLED": "false",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "GIT_CONFIG_NOSYSTEM": "1",
        "TQDM_DISABLE": "1",
        "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", "1"),
        "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS", "1"),
        "OPENBLAS_NUM_THREADS": os.environ.get("OPENBLAS_NUM_THREADS", "1"),
        "TOKENIZERS_PARALLELISM": os.environ.get("TOKENIZERS_PARALLELISM", "false"),
        "PYTHONHASHSEED": os.environ.get("PYTHONHASHSEED", "0"),
    }


DEFINITION = """version = 2

[sources.quarry-repo]
type = "files"
path = "repo"

[sources.quarry-spec]
type = "files"
path = "spec"

[collections]
use = ["quarry-issues"]
"""


def setup(work: Workflow) -> dict[str, Any]:
    work.workspace.mkdir()
    work.server.mkdir()
    version = work.command(
        "cli-version", work.cli, "--version", cwd=work.server
    ).strip()
    installed = distribution("indexed-sh")
    spec = find_spec("indexed")
    assert spec is not None and spec.origin is not None
    module = Path(spec.origin).resolve()
    assert version == installed.version
    assert module.is_relative_to(Path(sys.prefix).resolve())
    assert module == Path(str(installed.locate_file("indexed/__init__.py"))).resolve()
    help_text = work.command(
        "cli-search-help", work.cli, "index", "search", "--help", cwd=work.server
    )

    for folder in ("repo", "spec"):
        shutil.copytree(work.fixture / "corpus" / folder, work.workspace / folder)
    definition = work.workspace / "indexed.toml"
    definition.write_text(DEFINITION, encoding="utf-8")
    work.git("init", "-q")
    revision = work.commit("Seed evidence checkout")

    seed = Path(__file__).with_name("search_evidence_seed.py")
    provider = payload(
        work.command(
            "recorded-github-build", sys.executable, seed, work.fixture, cwd=work.server
        )
    )
    built = payload(work.command("cli-build", work.cli, "--simple-output", "init"))
    assert [(item["name"], item["result"]) for item in built["sources"]] == [
        (name, "built") for name in COLLECTIONS[:2]
    ], built
    work.git("worktree", "add", "--detach", str(work.foreign), "HEAD")
    scope = work.foreign / "repo/scope.py"
    scope.write_text(
        scope.read_text(encoding="utf-8").replace(
            "Resolve the requested workspace before loading any project data.", FOREIGN
        ),
        encoding="utf-8",
    )
    foreign_revision = work.commit("Define independent scope", cwd=work.foreign)
    foreign = payload(
        work.command(
            "cli-build-foreign", work.cli, "--simple-output", "init", cwd=work.foreign
        )
    )
    assert [(item["name"], item["result"]) for item in foreign["sources"]] == [
        (name, "built") for name in COLLECTIONS[:2]
    ], foreign
    return {
        "version": version,
        "module": str(module),
        "prefix": str(sys.prefix),
        "python": sys.executable,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "cli": str(work.cli),
        "mcp": str(work.daemon),
        "cli_search_options": sorted(
            name
            for name in EXPERIMENT_OPTIONS
            if f"--{name.replace('_', '-')}" in help_text
        ),
        "revision": revision,
        "foreign_revision": foreign_revision,
        "checkout": str(work.workspace),
        "provider": provider,
        "build": built,
        "foreign_build": foreign,
    }


def model_snapshot(hub: Path, model: str) -> Path:
    root = hub / ("models--" + model.replace("/", "--"))
    revision = (root / "refs/main").read_text(encoding="utf-8").strip()
    assert len(revision) == 40 and all(
        character in "0123456789abcdef" for character in revision
    ), model
    return root / "snapshots" / revision


def model_identity(hub: Path, model: str, *, required: bool) -> dict[str, Any]:
    try:
        snapshot = model_snapshot(hub, model)
        files = {
            path.relative_to(snapshot).as_posix(): {
                "sha256": sha(path),
                "bytes": path.stat().st_size,
            }
            for path in sorted(snapshot.rglob("*"))
            if path.is_file()
        }
        assert "tokenizer.json" in files, model
    except (OSError, AssertionError) as error:
        if required:
            print(
                f"Required model snapshot unavailable for {model}: {error}",
                file=sys.stderr,
            )
            raise SystemExit(2) from error
        return {"model": model, "status": "unavailable"}
    return {
        "model": model,
        "status": "available",
        "revision": snapshot.name,
        "files": files,
    }


def scope_states(result: dict[str, Any]) -> dict[str, str]:
    assert result.get("schema") == "indexed.search/1", result
    assert result.get("scope", {}).get("kind") != "global_store", result
    states = {entry["collection"]: entry["status"] for entry in result["sources"]}
    assert len(states) == len(result["sources"]), result
    return states


def citations(
    result: dict[str, Any],
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    for document in result.get("documents", []):
        for item in (*document["hits"], *document.get("supporting_passages", [])):
            if item.get("ref"):
                yield document, item


def citation_signature(result: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (
            document["collection"],
            document["id"],
            item["chunk"],
            item["ref"],
            item["locator"],
            item["text"],
            item.get("url"),
        )
        for document, item in citations(result)
    ]


def verify_expansion(
    result: dict[str, Any], document: dict[str, Any], hit: dict[str, Any]
) -> None:
    assert result.get("schema") == "indexed.expand/1", result
    reference = result["reference"]
    assert (reference["collection"], reference["document_id"], reference["chunk"]) == (
        document["collection"],
        document["id"],
        hit["chunk"],
    ), result
    assert result["anchor"]["returned"] is True, result
    [anchor] = [item for item in result["chunks"] if item["role"] == "match"]
    locator = dict(anchor["locator"])
    if locator.get("path") == document.get("path") and "path" not in hit["locator"]:
        locator.pop("path", None)
    assert (anchor["chunk"], locator, anchor["text"]) == (
        hit["chunk"],
        hit["locator"],
        hit["text"],
    ), (anchor, hit)


def matching_citation(
    result: dict[str, Any], collection: str, document_id: str, text: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    for document, hit in citations(result):
        if (document["collection"], document["id"]) == (
            collection,
            document_id,
        ) and text in hit["text"]:
            return document, hit
    raise AssertionError(f"No citation for {collection}/{document_id}: {text!r}")


@dataclass
class Requests:
    work: Workflow
    client: Client
    expansions: dict[str, Any] = field(default_factory=dict)
    neighbors: dict[str, Any] = field(default_factory=dict)

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        started = perf_counter()
        try:
            response = await self.client.call_tool(tool, arguments)
        except Exception as error:
            write(
                self.work.directory / "mcp-failure.json",
                {
                    "tool": tool,
                    "arguments": arguments,
                    "seconds": perf_counter() - started,
                    "type": type(error).__name__,
                    "detail": str(error),
                },
            )
            raise
        self.work.timings.append(
            {
                "operation": f"mcp-{tool}",
                "seconds": perf_counter() - started,
                "is_error": response.is_error,
            }
        )
        assert not response.is_error, response
        structured = response.structured_content
        if isinstance(structured, dict):
            return structured.get("result", structured)
        [content] = response.content
        assert isinstance(content, TextContent), response
        return payload(content.text)

    async def verify_results(self, *results: dict[str, Any]) -> None:
        for result in results:
            for document, hit in citations(result):
                reference = hit["ref"]
                if reference not in self.expansions:
                    self.expansions[reference] = await self.call(
                        "expand", reference=reference, before=0, after=0
                    )
                verify_expansion(self.expansions[reference], document, hit)


async def common_requests(
    requests: Requests, cases: list[dict[str, Any]], *, timing: bool
) -> list[dict[str, Any]]:
    rows = []
    for case in cases:
        query = case["query"]
        cli = requests.work.search(query)
        mcp = await requests.call("search", query=query)
        assert (
            scope_states(cli) == scope_states(mcp) == dict.fromkeys(COLLECTIONS, "ok")
        ), (cli, mcp)
        assert citation_signature(cli) == citation_signature(mcp), (cli, mcp)
        row = {"case_id": case["id"], "cli": cli, "mcp": mcp}
        write(requests.work.directory / "common" / f"{case['id']}.json", row)
        if not timing:
            await requests.verify_results(cli, mcp)
        rows.append(row)
    return rows


async def probes(requests: Requests) -> dict[str, Any]:
    cases = (
        ("line_span", "quarry-repo", "scope.py", "resolve_workspace"),
        (
            "headings",
            "quarry-spec",
            "request-scope.md",
            '"Request workspace selection"',
        ),
        ("document", "quarry-issues", "fixtures/quarry#41", "fixtures/quarry#41"),
        (
            "ambiguity",
            "quarry-spec",
            "duplicate-passages.md",
            '"sable calibration seal"',
        ),
    )
    captures = {}
    for label, collection, document_id, query in cases:
        result = await requests.call(
            "search_collection", collection=collection, query=query, min_relevance=0.0
        )
        write(requests.work.directory / f"locator-{label}.json", result)
        assert scope_states(result) == {collection: "ok"}, result
        assert any(document["id"] == document_id for document in result["documents"]), (
            result
        )
        await requests.verify_results(result)
        if label == "ambiguity":
            hits = [
                hit
                for doc, hit in citations(result)
                if doc["id"] == document_id and "sable calibration seal" in hit["text"]
            ]
            assert len(hits) >= 2, hits
        else:
            assert any(
                doc["id"] == document_id and hit["locator"]["kind"] == label
                for doc, hit in citations(result)
            ), result
        captures[label] = result
    return captures


async def lifecycle(
    requests: Requests,
    roots: list[Root],
    source: dict[str, Any],
    manifest: dict[str, Any],
    supporting_ref: str | None = None,
) -> dict[str, Any]:
    work = requests.work
    document, hit = matching_citation(
        source, "quarry-repo", "scope.py", "def resolve_workspace"
    )
    original_reference = hit["ref"]
    cli = work.expand(original_reference)
    mcp = await requests.call("expand", reference=original_reference, before=0, after=0)
    verify_expansion(cli, document, hit)
    verify_expansion(mcp, document, hit)
    assert cli == mcp, (cli, mcp)
    assert "generation" in cli["reference"], cli

    roots[:] = [Root(uri=FileUrl(work.foreign.as_uri()), name="second-checkout")]
    foreign_search = await requests.call(
        "search_collection",
        collection="quarry-repo",
        query='"onyx receipt"',
        min_relevance=0.0,
    )
    foreign_doc, foreign_hit = matching_citation(
        foreign_search, "quarry-repo", "scope.py", FOREIGN
    )
    foreign_own = await requests.call(
        "expand", reference=foreign_hit["ref"], before=0, after=0
    )
    verify_expansion(foreign_own, foreign_doc, foreign_hit)
    assert foreign_own["reference"]["generation"] != cli["reference"]["generation"]
    foreign_cli = work.expand(original_reference, cwd=work.foreign, code=1)
    foreign_mcp = await requests.call(
        "expand", reference=original_reference, before=0, after=0
    )
    for result in (foreign_cli, foreign_mcp):
        assert (
            result.get("type") in {"StaleReferenceError", "CollectionOutsideScopeError"}
            and "chunks" not in result
        ), result
    roots[:] = [Root(uri=FileUrl(work.workspace.as_uri()), name="checkout")]

    attested_files = []
    for row in manifest["files"]:
        if row["collection"] == "quarry-issues":
            continue
        path = work.workspace / row["path"]
        assert sha(path) == row["sha256"], row
        attested_files.append({**row, "materialized_path": str(path)})
    scope_file = work.workspace / "repo/scope.py"
    scope_file.write_text(
        scope_file.read_text(encoding="utf-8").replace(
            "return configured_default", f"return {REFRESH!r}"
        ),
        encoding="utf-8",
    )
    revision = work.commit("Publish refreshed scope")
    refresh = payload(
        work.command(
            "cli-refresh", work.cli, "--simple-output", "index", "update", "quarry-repo"
        )
    )
    assert refresh.get("status") == "updated" and {
        item["name"] for item in refresh["collections"]
    } == {"quarry-repo"}, refresh
    stale_cli = work.expand(original_reference, code=1)
    stale_mcp = await requests.call(
        "expand", reference=original_reference, before=0, after=0
    )
    assert stale_cli == stale_mcp and stale_cli.get("type") == "StaleReferenceError", (
        stale_cli,
        stale_mcp,
    )
    stale_support = None
    if supporting_ref:
        original_support = requests.expansions[supporting_ref]
        assert (
            original_support["reference"]["generation"]
            == cli["reference"]["generation"]
        )
        stale = await requests.call(
            "expand", reference=supporting_ref, before=0, after=0
        )
        assert stale.get("type") == "StaleReferenceError" and "chunks" not in stale, (
            stale
        )
        stale_support = {
            "reference": supporting_ref,
            "before": original_support,
            "after": stale,
        }
    query = '"marble" scope.py'
    fresh_cli = work.search(query, "--min-relevance", "0")
    fresh_mcp = await requests.call("search", query=query, min_relevance=0.0)
    assert citation_signature(fresh_cli) == citation_signature(fresh_mcp), (
        fresh_cli,
        fresh_mcp,
    )
    fresh_doc, fresh_hit = matching_citation(
        fresh_mcp, "quarry-repo", "scope.py", REFRESH
    )
    fresh = await requests.call("expand", reference=fresh_hit["ref"], before=0, after=0)
    verify_expansion(fresh, fresh_doc, fresh_hit)
    assert fresh["reference"]["generation"] != cli["reference"]["generation"], fresh
    return {
        "before": {"reference": original_reference, "cli": cli, "mcp": mcp},
        "foreign": {
            "cli": foreign_cli,
            "mcp": foreign_mcp,
            "search": foreign_search,
            "own_expansion": foreign_own,
        },
        "refresh": {
            "revision": revision,
            "receipt": refresh,
            "source_sha256": sha(scope_file),
            "stale_cli": stale_cli,
            "stale_mcp": stale_mcp,
            "stale_supporting_passage": stale_support,
            "fresh": fresh,
        },
        "attested_files": attested_files,
    }


async def run_requests(
    work: Workflow,
    cases: dict[str, Any],
    manifest: dict[str, Any],
    role: str,
    *,
    timing: bool,
) -> dict[str, Any]:
    work.env["INDEXED_WORKSPACE"] = str(work.foreign)
    transport = StdioTransport(
        command=str(work.daemon),
        args=["run", "--no-banner", "--log-level", "ERROR"],
        env=work.env,
        cwd=str(work.server),
        log_file=work.directory / "mcp-stderr.log",
        keep_alive=False,
    )
    roots = [Root(uri=FileUrl(work.workspace.as_uri()), name="checkout")]
    seen_roots = []

    def request_roots(_context: Any) -> list[Root]:
        seen_roots.extend(str(root.uri) for root in roots)
        return roots

    started = perf_counter()
    async with Client(transport, timeout=MCP_TIMEOUT, roots=request_roots) as client:
        work.timings.append(
            {"operation": "mcp-startup", "seconds": perf_counter() - started}
        )
        requests = Requests(work, client)
        tool_options = {
            tool.name: sorted(set(tool.input_schema["properties"]) & EXPERIMENT_OPTIONS)
            for tool in await client.list_tools()
            if tool.name in {"search", "search_collection"}
        }
        expected = EXPERIMENT_OPTIONS if role == "candidate" else set()
        assert tool_options.keys() == {"search", "search_collection"}, tool_options
        assert all(set(options) == expected for options in tool_options.values()), (
            tool_options
        )
        (work.directory / "common").mkdir()
        measured_cases = (
            [case for case in cases["cases"] if case["id"] == PROBE]
            if timing
            else cases["cases"]
        )
        common = await common_requests(requests, measured_cases, timing=timing)
        anchor = next(row for row in common if row["case_id"] == PROBE)
        locator_probes = {} if timing else await probes(requests)
        experiments: dict[str, Any] = {
            "status": "unsupported"
            if role == "baseline"
            else "timing-only"
            if timing
            else "pending",
            "options": ["evidence_mode", "max_response_bytes", "prerank", "mcp_rerank"],
        }
        repeated: list[dict[str, Any]] = []
        if timing:
            query = anchor["mcp"]["query"]
            document, hit = matching_citation(
                anchor["mcp"], "quarry-repo", "scope.py", "def resolve_workspace"
            )
            for repeat in range(3):
                sequence = (
                    cases["cases"]
                    if repeat % 2 == 0
                    else list(reversed(cases["cases"]))
                )
                for case in sequence:
                    result = await requests.call("search", query=case["query"])
                    assert scope_states(result) == dict.fromkeys(COLLECTIONS, "ok")
                    repeated.append(
                        {"case_id": case["id"], "repeat": repeat, **work.timings[-1]}
                    )
                assert scope_states(
                    work.search(query, operation="cli-repeat-search")
                ) == dict.fromkeys(COLLECTIONS, "ok")
                work.timings[-1].update(case_id=PROBE, repeat=repeat)
                verify_expansion(
                    work.expand(hit["ref"], operation="cli-repeat-expand"),
                    document,
                    hit,
                )
                work.timings[-1].update(case_id=PROBE, repeat=repeat)
            reranked = work.search(
                query, "--min-relevance", "0", "--rerank", operation="cli-rerank-search"
            )
            assert scope_states(reranked) == dict.fromkeys(COLLECTIONS, "ok"), reranked
            assert any(
                document["score_kind"] == "rerank" for document in reranked["documents"]
            ), reranked
            work.timings[-1]["case_id"] = PROBE
        if role == "candidate" and not timing:
            from search_evidence_experiments import candidate_experiments

            write(work.directory / "common-citations.json", requests.expansions)
            tokenizer = (
                model_snapshot(Path(work.env["HF_HUB_CACHE"]), EMBEDDING)
                / "tokenizer.json"
            )
            experiments = await candidate_experiments(
                requests, cases, common, str(tokenizer)
            )
        write(
            work.directory / "pre-refresh.json",
            {
                "common": common,
                "locator_probes": locator_probes,
                "citation_expansions": requests.expansions,
                "candidate_experiments": experiments,
            },
        )
        supporting_ref = next(
            (
                passage["ref"]
                for row in experiments.get("arms", {}).get("product-targeted", [])
                for document in row["result"]["documents"]
                if document["collection"] == "quarry-repo"
                for passage in document.get("supporting_passages", [])
            ),
            None,
        )
        checkout = await lifecycle(
            requests, roots, anchor["mcp"], manifest, supporting_ref
        )
        assert set(seen_roots) == {work.workspace.as_uri(), work.foreign.as_uri()}, (
            seen_roots
        )
    return {
        "scope": "mcp-client-roots-over-configured-default",
        "mcp_search_options": tool_options,
        "common": common,
        "citation_expansions": requests.expansions,
        "locator_probes": locator_probes,
        "checkout": checkout,
        "candidate_experiments": experiments,
        "warm_repeats": repeated,
    }


def capture(args: argparse.Namespace, cli: Path, daemon: Path, hf_home: Path) -> None:
    fixture = args.fixture.resolve(strict=True)
    cases = payload((fixture / "cases.json").read_text(encoding="utf-8"))
    manifest = payload((fixture / "corpus.json").read_text(encoding="utf-8"))
    assert manifest["tree_sha256"] == cases["tree_sha256"]
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "commands").mkdir()
    hub = (args.hf_hub_cache or hf_home / "hub").resolve(strict=True)
    embedding_model = model_identity(hub, EMBEDDING, required=True)
    neural_model = model_identity(hub, NEURAL, required=False)
    with tempfile.TemporaryDirectory(
        prefix="indexed-packaged-evidence-", dir="/tmp"
    ) as scratch:
        root = Path(scratch)
        home = root / "home"
        home.mkdir()
        env = isolated_env(home, hf_home, hub, cases["k"], cases["abstention_floor"])
        work = Workflow(cli, daemon, out, fixture, root, env)
        for row in manifest["files"]:
            assert sha(fixture / "corpus" / row["path"]) == row["sha256"], row
        provenance = setup(work)
        provenance["embedding_model"] = embedding_model
        provenance["neural_model"] = neural_model
        write(out / "provenance.json", provenance)
        result = asyncio.run(
            run_requests(work, cases, manifest, args.role, timing=args.timing)
        )
        result.update(
            {
                "schema": COMMON_SCHEMA,
                "role": args.role,
                "mode": "timing" if args.timing else "workflow",
                "provenance": provenance,
                "fixture": {
                    "id": manifest["corpus_id"],
                    "tree_sha256": manifest["tree_sha256"],
                    "manifest_sha256": sha(fixture / "corpus.json"),
                    "cases_sha256": sha(fixture / "cases.json"),
                },
                "settings": {
                    "k": cases["k"],
                    "max_chunks": cases["k"] * 3,
                    "abstention_floor": cases["abstention_floor"],
                    "runtime": "disabled",
                },
                "timings": work.timings,
            }
        )
    write(out / "capture.json", result)
    print(
        json.dumps(
            {
                "capture": str(out / "capture.json"),
                "role": args.role,
                "mode": result["mode"],
            }
        )
    )
