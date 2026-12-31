"""Language-specific static imports and source evidence (graph design contract)."""

from pathlib import Path

import pytest

from indexed.core.v2.file_resolution import FileInventory
from indexed.core.v2.extra_imports import resolve, module
from indexed.parsing.extra_imports import imports
from indexed.protocols.import_languages import EXTRA
from indexed.protocols.links import NodeKey
from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit

CASES = {
    ".vue": (
        '<script setup lang="ts">\nimport type {T} from "./data"\n</script>',
        "./data",
        "data.ts",
    ),
    ".svelte": ('<script>\nexport {T} from "./data"\n</script>', "./data", "data.ts"),
    ".astro": (
        '---\nimport Widget from "./Widget.vue"\n---',
        "./Widget.vue",
        "Widget.vue",
    ),
    ".css": ('/* reset */\n@import url("reset.css") screen;', "reset.css", "reset.css"),
    ".scss": ('// palette\n@use "theme" as t;', "theme", "_theme.scss"),
    ".sass": ('// palette\n@forward "theme"', "theme", "_theme.sass"),
    ".less": ('// layout\n@import (reference) "base";', "base", "base.less"),
    ".proto": (
        'syntax = "proto3";\nimport public "lib/items.proto";',
        "lib/items.proto",
        "lib/items.proto",
    ),
    ".sql": ("-- migration\n\\ir setup.sql", "setup.sql", "setup.sql"),
    ".graphql": (
        '# schema\n#import User from "./user.graphql"',
        "./user.graphql",
        "user.graphql",
    ),
    ".gql": ('# schema\n# import "user.gql"', "user.gql", "user.gql"),
    ".zig": ('// math\nconst x = @import("math.zig");', "math.zig", "math.zig"),
    ".ex": ("defmodule A do\n  use Web.Router\nend", "Web.Router", "lib/web/router.ex"),
    ".exs": (
        "# test\nimport Web.Router, only: [get: 1]",
        "Web.Router",
        "lib/web/router.ex",
    ),
    ".erl": ("-module(main).\n-import(users, [get/1]).", "users", "src/users.erl"),
    ".hrl": ('% types\n-include("common.hrl").', "common.hrl", "include/common.hrl"),
    ".hs": (
        "module A where\nimport qualified Lib.Map as M",
        "Lib.Map",
        "src/Lib/Map.hs",
    ),
}


def test_language_matrix():
    assert CASES.keys() == EXTRA


@pytest.mark.parametrize("suffix", CASES)
def test_graph_evidence(tmp_path, suffix):
    source, target, destination = CASES[suffix]
    assert list(imports(source, suffix)) == [(target, 1)]
    root = tmp_path / "source"
    file = root / destination
    file.parent.mkdir(parents=True)
    file.write_text("test\n")
    entry = root / ("main" + suffix)
    entry.write_text(source)
    store = _read_store(root, tmp_path / "storage")
    (edge,) = store.out(f"file|local|{entry}", {"imports"})
    assert edge["target"] == f"file|local|{file}"
    assert edge["proofs"][0]["locator"] == entry.as_uri() + "#L2"


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        (".css", '/* @import "x.css" */ a { content: \'@import "x.css"\'; }'),
        (".scss", '@import "#{$theme}"; // @use "fake";'),
        (".zig", '// @import("x")\nconst y = @import(dynamic);'),
        (".sql", "/*\nSOURCE fake.sql;\n*/\nSELECT 'source foo.sql';"),
        (
            ".vue",
            '<!-- <script>import "./fake"</script> --><script>import(foo)</script>',
        ),
        (".proto", '// import "fake.proto";'),
        (".hs", "{-\nimport Bogus\n-}\n-- import Fake"),
        (".ex", '# use X\ntext = "import Bogus"'),
        (".graphql", '"""\n#import "fake"\n"""'),
    ],
)
def test_no_guesses(suffix, source):
    assert not list(imports(source, suffix))


def test_external_and_ambiguous():
    assert module(Path("main.zig"), "std") == NodeKey("module", "zig", "std")
    assert module(Path("main.hs"), "Data.Map") == NodeKey(
        "module", "haskell", "Data.Map"
    )
    assert module(Path("app.vue"), "vue") == NodeKey("module", "js", "vue")
    assert module(Path("main.zig"), "missing.zig") is None
    files = {
        path: NodeKey("file", "local", path) for path in ("theme.scss", "_theme.scss")
    }
    inventory = FileInventory(Path("/source"), files)
    assert resolve(Path("a.scss"), "theme", inventory) == set(files.values())
    assert not resolve(Path("a.scss"), "../theme", inventory)


def test_styles_dont_infer_invalid_css_or_dynamic_imports():
    assert not list(imports('@use "sass:map"; @forward "theme";', ".css"))
    assert not list(imports("@import \"broken.css';", ".css"))
    assert not list(imports('@import "prefix" + $suffix;', ".scss"))
    assert list(imports('@import "one", "two";', ".scss")) == [("one", 0), ("two", 0)]
    assert list(imports("@import url(font.css) print;", ".css")) == [("font.css", 0)]


def test_script_and_frontmatter_offsets():
    text = (
        '---\nimport "../header.astro";\n---\n<script>\nimport "./app.js";\n</script>'
    )
    assert list(imports(text, ".astro")) == [("../header.astro", 1), ("./app.js", 4)]
    assert list(imports('<script\n src="./app.ts"\n></script>', ".vue")) == [
        ("./app.ts", 1)
    ]
    assert not list(
        imports('<script type="application/json">import "./fake"</script>', ".svelte")
    )


def test_haskell_primes_preserve_following_imports():
    source = "import Data.List (foldl')\nimport Data.Map"
    assert list(imports(source, ".hs")) == [("Data.List", 0), ("Data.Map", 1)]


@pytest.mark.parametrize("delimiter", ["$$", "$body$", "$_Block42$"])
def test_sql_dollar_quotes_require_matching_tag(delimiter):
    source = f"select {delimiter}\n$other$\n\\ir bad.sql\n{delimiter};\n\\ir ok.sql"
    assert list(imports(source, ".sql")) == [("ok.sql", 4)]
