"""Offline graph benchmarks. Keep this generated workload fixed across revisions.

The build covers source reads, tree-sitter and Markdown facts, conversion,
resolution and graph persistence. Vector chunking and embedding are separate.
Cold means an empty application cache for that path, not a cold OS disk cache.
"""

from collections import Counter
from dataclasses import asdict
from pathlib import Path
from shutil import copytree

import pytest
from tree_sitter import Parser

from indexed.connectors.files.files_document_converter import FilesDocumentConverter
from indexed.core.link_scope import LinkScope
from indexed.core.neighbourhood import neighbourhood
from indexed.core.v2.links_store import LinksStore, write_links
from indexed.parsing.code_chunker import LANGUAGE_MAP, _get_language
from indexed.parsing.file_declarations import extract
from indexed.protocols.graph import GraphFilters
from indexed.protocols.links import NodeKey

pytestmark = pytest.mark.benchmark(min_rounds=5, max_time=2.0)


@pytest.fixture(scope="module")
def sources(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("graph_sources").resolve()
    (root / "app").mkdir()
    (root / "docs").mkdir()
    (root / "app/common.py").write_text("TIMEOUT = 10\n")
    for i in range(128):
        (root / f"app/m{i:03}.py").write_text(
            "from app.common import TIMEOUT\n"
            f"import app.m{(i + 1) % 128:03} as downstream\n"
            f"# See docs/guide{i % 32:02}.md\n"
        )
    for i in range(32):
        (root / f"docs/guide{i:02}.md").write_text(
            f"[Module](../app/m{i:03}.py) and [defaults](../app/common.py)\n"
        )
    return root


def _write(root: Path, storage: Path, previous: Path | None = None) -> Path:
    parsers = {}
    converter = FilesDocumentConverter()
    docs = []
    # Every update starts from the same immutable baseline. Replace one module
    # and remove one guide, invalidating references in four unchanged modules.
    paths = [root / "app/m000.py"] if previous else sorted(root.glob("*/*"))
    for path in paths:
        data = b"import app.m042\n" if previous else path.read_bytes()
        tree = None
        if lang := LANGUAGE_MAP.get(path.suffix):
            grammar = "tsx" if path.suffix == ".tsx" else lang
            if grammar not in parsers:
                parsers[grammar] = Parser(_get_language(lang, grammar))
            tree = parsers[grammar].parse(data)
        facts = extract(path, data, tree.root_node if tree else None)
        docs.extend(
            converter.convert(
                {
                    "fileFullPath": str(path),
                    "fileRelativePath": path.relative_to(root).as_posix(),
                    "modifiedTime": "",
                    "content": [{"text": data.decode(), "metadata": {}}],
                    "declarations": [asdict(fact) for fact in facts],
                }
            )
        )
    write_links(
        storage,
        previous,
        docs,
        ["docs/guide31.md"] if previous else [],
        created=previous is None,
        reader={"type": "localFiles", "basePath": str(root)},
    )
    return storage


@pytest.fixture(scope="module")
def baseline(sources, tmp_path_factory):
    return _write(sources, tmp_path_factory.mktemp("baseline"))


def _scope(storage: Path) -> LinkScope:
    store = LinksStore.open(storage)
    assert store is not None and store.complete
    return LinkScope({"app": store}, {}, {}, readers={"app": {"type": "localFiles"}})


def _node(root: Path, relative: str) -> str:
    return NodeKey("file", "local", str(root / relative)).node_id


def test_graph_build(benchmark, sources, tmp_path):
    result = _scope(benchmark(_write, sources, tmp_path / "build")).overview()
    assert len(result["nodes"]) == 161
    assert not result["truncated"] and not result["gaps"]
    assert Counter(e["relation"] for e in result["edges"]) == {
        "imports": 256,
        "references": 128,
        "links": 64,
    }
    assert all(len(e["proofs"]) == 1 for e in result["edges"])


def test_graph_update(benchmark, sources, baseline, tmp_path):
    updated = benchmark(_write, sources, tmp_path / "updated", baseline)
    result = _scope(updated).overview()
    assert (len(result["nodes"]), len(result["edges"])) == (160, 440)
    assert _node(sources, "docs/guide31.md") not in result["nodes"]
    assert {
        e["to"] for e in result["edges"] if e["from"] == _node(sources, "app/m000.py")
    } == {_node(sources, "app/m042.py")}
    assert {g["at"] for g in result["gaps"]} == {
        _node(sources, f"app/m{i:03}.py") for i in range(31, 128, 32)
    }


def test_graph_cold_open(benchmark, sources, baseline, tmp_path_factory):
    def fresh_path():
        storage = tmp_path_factory.mktemp("cold") / "storage"
        return (copytree(baseline, storage),), {}

    store = benchmark.pedantic(
        LinksStore.open, setup=fresh_path, rounds=7, warmup_rounds=1
    )
    assert store.complete and len(store.document_ids()) == 161
    assert len(store.into(_node(sources, "app/common.py"))) == 160


def test_graph_warm_navigation(benchmark, sources, baseline):
    _scope(baseline)
    hub = _node(sources, "app/common.py")
    filters = GraphFilters(include=["app"], path_regex=r"^app/m0[0-5].*\.py$")

    def navigate():
        return neighbourhood(
            hub,
            scope=_scope(baseline),
            direction="in",
            relations={"imports"},
            filters=filters,
        )

    result = benchmark(navigate)
    assert result["center"] == hub and len(result["nodes"]) == 61
    assert {e["from"] for e in result["edges"]} == {
        _node(sources, f"app/m{i:03}.py") for i in range(60)
    }
    assert all(e["to"] == hub for e in result["edges"])


def test_graph_warm_overview(benchmark, baseline):
    _scope(baseline)
    filters = GraphFilters(
        collections=["app"], source_types=["files"], exclude=["docs"], hide_unused=True
    )

    def overview():
        return _scope(baseline).overview(filters=filters)

    result = benchmark(overview)
    assert not result["truncated"] and not result["gaps"]
    assert (len(result["nodes"]), len(result["edges"])) == (129, 256)
    assert {edge["relation"] for edge in result["edges"]} == {"imports"}


def test_graph_ticket_overview(benchmark):
    """Bare mentions need cross-tracker resolution even with a small result cap."""
    nodes, proofs = {}, {}
    for i in range(1, 2001):
        key = f"PAY-{i:04}"
        source = f"ticket|tracker.example|{key}"
        url = f"https://tracker.example/browse/{key}"
        nodes[source] = {
            "doc": url,
            "url": url,
            "title": key,
            "state": "open",
            "aliases": [f"ticket||{key}", f"url||{url}"],
            "truncated": [],
        }
        if i > 1:
            target = f"ticket||PAY-{i - 1:04}"
            proofs[source, "mentions", target] = [
                {
                    "kind": "text",
                    "field": "body",
                    "locator": url,
                    "quote": f"See PAY-{i - 1:04}",
                    "truncated": False,
                }
            ]
    store = LinksStore(nodes, proofs, complete=True)

    def overview():
        scope = LinkScope(
            {"tracker": store}, {}, {}, readers={"tracker": {"type": "jira"}}
        )
        return scope.overview(limit=10)

    result = benchmark(overview)
    assert result["truncated"] and len(result["nodes"]) == 10
    assert len(result["edges"]) == 9
    assert all(key.startswith("ticket|tracker.example|") for key in result["nodes"])


def test_graph_multilingual_build(benchmark, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "go.mod").write_text("module example.org/project\n")
    examples = {
        "api.py": "import requests",
        "api.ts": 'import "react";',
        "api.tsx": 'import "./api.ts";',
        "api.js": 'require("./api.ts");',
        "api.jsx": 'export * from "./api.js";',
        "App.java": "import java.util.List;",
        "api.go": 'package api\nimport "fmt"',
        "lib.rs": "use std::io;",
        "api.c": '#include "api.h"',
        "api.cpp": '#include "api.h"',
        "api.h": "#include <stdint.h>",
    }
    assert set(LANGUAGE_MAP) == {Path(name).suffix for name in examples}
    for i in range(10):
        folder = root / str(i)
        folder.mkdir()
        for name, source in examples.items():
            (folder / name).write_text(source + "\n")
    storage = benchmark(_write, root, tmp_path / "mixed")
    graph = _scope(storage).overview(relations={"imports"})
    assert len(graph["edges"]) == len(examples) * 10
    assert sum(e["to"].startswith("file|") for e in graph["edges"]) == 50


def test_graph_directive_build(benchmark, tmp_path):
    """Measure extraction and persistence for sources outside the chunker grammars."""
    root = tmp_path / "source"
    root.mkdir()
    examples = {
        "api.rb": "require 'json'",
        "api.php": "<?php use Vendor\\Client;",
        "api.kt": "import demo.Order",
        "api.cs": "using System.IO;",
        "api.swift": "import Foundation",
        "api.vue": '<script setup lang="ts">import "./api.mts";</script>',
        "api.mts": 'import "react";',
        "api.scss": '@use "sass:map";',
        "api.m": "@import Foundation;",
        "api.zig": 'const std = @import("std");',
    }
    for i in range(10):
        folder = root / str(i)
        folder.mkdir()
        for name, source in examples.items():
            (folder / name).write_text(source + "\n")
    storage = benchmark(_write, root, tmp_path / "directives")
    graph = _scope(storage).overview(relations={"imports"})
    assert len(graph["edges"]) == len(examples) * 10
    assert sum(e["to"].startswith("file|") for e in graph["edges"]) == 10
