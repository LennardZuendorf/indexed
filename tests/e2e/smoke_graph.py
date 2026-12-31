"""Drive the installed CLI from outside the checkout with an offline file index."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# Run the wheel's entry point with deterministic embeddings and tokenizer fallback.
OFFLINE_INDEX = """
import runpy
import sys
from unittest.mock import patch
from llama_index.core.embeddings import MockEmbedding

sys.argv.pop(0)
with (
    patch("indexed.core.v2.embedding.local.build_embed_model",
          return_value=MockEmbedding(embed_dim=8)),
    patch("indexed.parsing._model_window._load_tokenizer", return_value=None),
):
    runpy.run_path(sys.argv[0], run_name="__main__")
"""


def smoke(home: Path) -> None:
    project = home / "project"
    src = project / "src"
    src.mkdir(parents=True)
    target = src / "orders.py"
    target.write_text("total = 1\n")
    (src / "api.py").write_text("import src.orders\n")
    (project / "guide.md").write_text("[Orders](src/orders.py)\n")
    examples = {
        "entry.ts": 'export { size } from "./lib";',
        "lib.ts": 'import "react"; export const size = 1;',
        "entry.js": 'require("./lib");',
        "Client.java": "import demo.Order; class Client {}",
        "demo/Order.java": "package demo; public class Order {}",
        "go.mod": "module example.org/project",
        "main.go": 'package main\nimport "example.org/project/demo"',
        "demo/cart.go": "package demo",
        "main.rs": "mod cart;",
        "cart.rs": "pub struct Cart;",
        "cart.h": "int count(void);",
        "cart.c": '#include "cart.h"',
        "test.cpp": '#include "cart.h"',
    }
    directives = {
        "Client.kt": ("import demo.Order", "demo/Order.java"),
        "Client.scala": ("import demo.Order", "demo/Order.java"),
        "App.cs": ("using System.IO;", "System.IO"),
        "App.swift": ("import Foundation", "Foundation"),
        "app.dart": ("import 'dart:io';", "dart:io"),
        "app.rb": ("require 'json'", "json"),
        "app.php": ("<?php require __DIR__ . '/cart.php';", "cart.php"),
        "app.sh": (". ./cart.sh", "cart.sh"),
        "app.ps1": ("Import-Module -Name Az", "Az"),
        "app.R": ("library(ggplot2)", "ggplot2"),
        "app.lua": ("require 'socket'", "socket"),
        "app.jl": ("using DataFrames", "DataFrames"),
        "app.m": ('#import "cart.h"', "cart.h"),
        "cli.mjs": ("import './entry.js';", "entry.js"),
        "app.vue": ('<script>import "./lib.ts";</script>', "lib.ts"),
        "app.svelte": ('<script>import "./lib.ts";</script>', "lib.ts"),
        "app.css": ('@import "theme.css";', "theme.css"),
        "app.proto": ('import "cart.proto";', "cart.proto"),
        "app.zig": ('const std = @import("std");', "std"),
    }
    examples.update(
        {
            "cart.php": "<?php echo 1;",
            "cart.sh": "echo OK",
            "theme.css": "body {}",
            "cart.proto": "message Cart {}",
        }
    )
    for path, (line, _) in directives.items():
        examples[path] = "\n" + line
    for path, content in examples.items():
        file = project / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(content + "\n")
    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "HF_HUB_OFFLINE": "1",
        "INDEXED__RUNTIME__ENABLED": "false",
    }

    def cli(*args: str) -> str:
        command = [os.environ["INDEXED"], "--simple-output", *args]
        if args[:2] in (("index", "create"), ("index", "update")):
            command = [sys.executable, "-I", "-c", OFFLINE_INDEX, *command]
        result = subprocess.run(
            command, cwd=home, env=env, text=True, stdout=subprocess.PIPE, timeout=300
        )
        if result.returncode:
            raise AssertionError(f"{args} failed: {result.stdout}")
        return result.stdout

    def export(*options: str) -> dict:
        return json.loads(cli("graph", "export", "--json", *options))

    create = ("index", "create", "files", "--path", "project", "--collection", "app")
    cli(*create)
    full = export()
    assert full["schema"] == "indexed.overview/1"
    assert {e["relation"] for e in full["edges"]} >= {"imports", "links"}, full

    def pairs(graph):
        return {
            (graph["nodes"][e["from"]]["title"], graph["nodes"][e["to"]]["title"])
            for e in graph["edges"]
            if e["relation"] == "imports" and e["proofs"]
        }

    assert pairs(full) == {
        ("src/api.py", "src/orders.py"),
        ("entry.ts", "lib.ts"),
        ("entry.js", "lib.ts"),
        ("lib.ts", "react"),
        ("Client.java", "demo/Order.java"),
        ("main.go", "demo/cart.go"),
        ("main.rs", "cart.rs"),
        ("cart.c", "cart.h"),
        ("test.cpp", "cart.h"),
    } | {(name, target) for name, (_, target) in directives.items()}, pairs(full)
    for dependency in full["edges"]:
        title = full["nodes"][dependency["from"]]["title"]
        if title in directives and dependency["relation"] == "imports":
            assert dependency["proofs"][0]["locator"].endswith("#L2"), dependency
    assert full["nodes"]["module|js|react"]["status"] == "unresolved"
    filters = ("--relation", "imports", "--include", "src", "--hide-unused")
    filtered = export(*filters)
    (edge,) = filtered["edges"]
    assert edge["proofs"] and set(filtered["nodes"]) == {edge["from"], edge["to"]}
    walk = json.loads(
        cli("index", "links", edge["to"], "--direction", "in", "--json", *filters)
    )
    assert walk["schema"] == "indexed.links/1" and walk["edges"] == [edge], walk

    cli("graph", "open", "--no-open", "--html", "graph.html", *filters)
    html = (home / "graph.html").read_text()
    embedded = re.search(
        r'<script id="data" type="application/json">(.*?)</script>', html, re.S
    )
    assert embedded and not re.search(r"<script\b[^>]*\bsrc=", html)
    snapshot = json.loads(embedded[1])
    for link in snapshot["edges"]:
        assert link.pop("label") == "imports"
    assert snapshot == filtered

    target.unlink()
    cli("index", "update", "app")
    removed = export()
    assert edge["to"] not in removed["nodes"]
    assert pairs(removed) == pairs(full) - {("src/api.py", "src/orders.py")} | {
        ("src/api.py", "src.orders")
    }
    assert not export(*filters)["edges"]
    target.write_text("total = 2\n")
    cli("index", "update", "app")
    restored = export()
    assert edge in restored["edges"], restored
    cli(*create, "--force")
    assert export() == restored
    print("Graph creation, navigation, offline viewer and incremental updates passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        smoke(Path(directory))
