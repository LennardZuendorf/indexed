"""JavaScript and TypeScript dependencies from the parser to the graph."""

from pathlib import Path

import pytest

from indexed.protocols.links import NodeKey, parse_node_id
from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("ext", [".js", ".jsx", ".ts", ".tsx"])
def test_web_imports_keep_destination_proofs(tmp_path, ext):
    root = tmp_path / "source"
    src = root / "src"
    src.mkdir(parents=True)
    (root / "app").mkdir()
    (root / "app/index.ts").write_text("export const a = 1;\n")
    (src / "button.tsx").write_text("export const Button = () => <b/>;\n")
    entry = src / ("main" + ext)
    entry.write_text(
        """import { Button }
  from './button';
import '../app';
export * from './button.js';
const app = require(/* note */ '../app');
const lazy = import(`./button.tsx`);
// require('./button');
const x = "import '../app'";
const y = object.require('./button');
const z = import(`./${name}`);
const q = require('../app' + suffix);
"""
    )
    store = _read_store(root, tmp_path / "storage")
    edges = store.out(f"file|local|{entry}", {"imports"})
    assert {
        Path(parse_node_id(edge["target"]).id).name: {
            proof["locator"].split("#")[-1] for proof in edge["proofs"]
        }
        for edge in edges
    } == {"button.tsx": {"L2", "L4", "L6"}, "index.ts": {"L3", "L5"}}


def test_typescript_import_forms(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "api.ts").write_text("export type User = string;")
    entry = root / "entry.ts"
    entry.write_text(
        """import type { User } from './api';
import Api = require("./api");
export type { User } from "./api";
type Alias = import("./api").User;
"""
    )
    store = _read_store(root, tmp_path / "storage")
    (edge,) = store.out(f"file|local|{entry}", {"imports"})
    assert edge["target"] == f"file|local|{root / 'api.ts'}"
    assert len(edge["proofs"]) == 4


@pytest.mark.parametrize(
    ("target", "matches"),
    [
        ("./widget", {"src/widget.ts", "src/widget.tsx"}),
        ("./widget.ts", {"src/widget.ts"}),
        ("./widget/", {"src/widget/index.js"}),
        ("./widget/../widget.js", {"src/widget.ts", "src/widget.tsx"}),
        ("../root", {"root.js"}),
        ("../../root", set()),
        ("/root.js", set()),
        ("widget", set()),
        ("./missing", set()),
    ],
)
def test_web_resolution_uses_only_the_inventory(tmp_path, target, matches):
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.core.v2.web_imports import resolve

    files = {
        file: NodeKey("file", "local", str(tmp_path / file))
        for file in (
            "src/widget.ts",
            "src/widget.tsx",
            "src/widget/index.js",
            "root.js",
        )
    }
    inventory = FileInventory(tmp_path, files)
    assert resolve(Path("src/main.ts"), target, inventory) == {
        files[file] for file in matches
    }


def test_web_specifiers_keep_bare_names_and_skip_computed_calls(tmp_path):
    from indexed.parsing.code_chunker import CodeChunker

    source = tmp_path / "main.tsx"
    source.write_text(
        """import { render } from "@scope/pkg/ui";
const root = <div/>;
const fs = require("node:fs");
import("react-dom/client");
import(`./views/${page}`);
import(name);
require.resolve("not-loaded");
"""
    )
    facts = []
    CodeChunker().chunk_file(source, declarations=facts, chunk=False)
    assert [fact.target for fact in facts if fact.relation == "imports"] == [
        "@scope/pkg/ui",
        "node:fs",
        "react-dom/client",
    ]


@pytest.mark.parametrize("ext", [".js", ".ts"])
def test_shadowed_require_is_limited_to_its_lexical_scope(tmp_path, ext):
    root = tmp_path / "source"
    root.mkdir()
    (root / "button.js").write_text("export const button = true;")
    masked = root / ("masked" + ext)
    masked.write_text("const require = console.log; require('./button');")
    entry = root / ("entry" + ext)
    entry.write_text(
        """function check(require){ require('./button'); }
{ require('./button'); const require = console.log; }
const fn = require => require('./button');
function nested() { if (x) { var require = console.log; } require('./button'); }
function destructured({ log: require }) { require('./button'); }
function alias({ require: log }) { require('./button'); }
require('./button');
for (const require of handlers) { require('./button'); }
"""
    )
    store = _read_store(root, tmp_path / "storage")
    assert not list(store.out(f"file|local|{masked}", {"imports"}))
    (edge,) = store.out(f"file|local|{entry}", {"imports"})
    assert {proof["locator"] for proof in edge["proofs"]} == {
        entry.as_uri() + "#L6",
        entry.as_uri() + "#L7",
    }
