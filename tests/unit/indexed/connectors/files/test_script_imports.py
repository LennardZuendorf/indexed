"""Static script dependencies through the same inventory as other imports."""

from pathlib import Path

import pytest

from indexed.core.v2 import script_imports
from indexed.core.v2.file_resolution import FileInventory
from indexed.parsing.script_imports import imports
from indexed.protocols.import_languages import SCRIPT
from indexed.protocols.links import NodeKey

from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit


def test_script_edges_and_proofs(tmp_path):
    examples = {
        "rb": (
            "require_relative 'models/order'",
            "models/order.rb",
            "require 'json'",
            "ruby|json",
        ),
        "php": (
            "<?php require_once __DIR__ . '/local.php';",
            "local.php",
            r"use Vendor\Client;",
            r"php|Vendor\Client",
        ),
        "lua": (
            "local o = require('models.order')",
            "models/order.lua",
            "require 'socket'",
            "lua|socket",
        ),
        "R": (
            'source("models/order.R")',
            "models/order.R",
            "library(ggplot2)",
            "r|ggplot2",
        ),
        "sh": ('. "./lib.sh"', "lib.sh", "", ""),
        "bash": ("source ./lib.sh", "lib.sh", "", ""),
        "zsh": ("source 'lib.sh'", "lib.sh", "", ""),
        "ps1": (
            r'. "$PSScriptRoot\helper.ps1"',
            "helper.ps1",
            "Import-Module -Name Az",
            "powershell|Az",
        ),
        "pl": (
            "use Models::Order;",
            "lib/Models/Order.pm",
            "use JSON::PP;",
            "perl|JSON::PP",
        ),
        "pm": (
            "require 'lib/Models/Order.pm';",
            "lib/Models/Order.pm",
            "use JSON;",
            "perl|JSON",
        ),
        "jl": (
            'include("order.jl")',
            "order.jl",
            "using DataFrames",
            "julia|DataFrames",
        ),
    }
    assert SCRIPT == {"." + suffix.lower() for suffix in examples}
    root = tmp_path / "source"
    for ext, (local, target, external, _) in examples.items():
        dest = root / target
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("value = 1\n")
        (root / f"main.{ext}").write_text(f"\n{local}\n{external}\n")
    store = _read_store(root, tmp_path / "storage")
    for ext, (_, target, _, module) in examples.items():
        path = root / f"main.{ext}"
        edges = store.out(f"file|local|{path}", {"imports"})
        expected = {f"file|local|{root / target}": path.as_uri() + "#L2"}
        if module:
            expected["module|" + module] = path.as_uri() + "#L3"
        assert {e["target"]: e["proofs"][0]["locator"] for e in edges} == expected, ext


@pytest.mark.parametrize(
    ("suffix", "text"),
    [
        (
            ".rb",
            """# require "no"
x = "require 'bad'"
require_relative "#{name}.rb"
handler.require "local"
require 'part' + suffix""",
        ),
        (
            ".php",
            """<?php /* require 'bad'; */
echo "use Fake;";
require 'prefix' . $var;""",
        ),
        (
            ".lua",
            """-- require 'no'
x = [[require "no"]]
require("bad" .. suffix)""",
        ),
        (
            ".r",
            """# source("no")
"library(no)"
source(file)
library(pkg, character.only = TRUE)""",
        ),
        (
            ".bash",
            """# source bad
echo source bad
source "$var"
cat <<EOF
source bad
EOF""",
        ),
        (
            ".ps1",
            """<# Import-Module Foo #>
Import-Module $name
Write-Host '. ./no.ps1'""",
        ),
        (
            ".pl",
            """# use Bad;
print 'use Bad;';
require $name;""",
        ),
        (
            ".jl",
            """#= using Nope =#
include("bad" * x)
"using Nope" """,
        ),
    ],
)
def test_dynamic_strings_and_comments_are_not_imports(suffix, text):
    assert not list(imports(text, suffix))


def test_script_package_roots_and_ambiguity(tmp_path):
    files = {
        f: NodeKey("file", "local", f)
        for f in (
            "src/App/Service.php",
            "lib/test.rb",
            "helpers.lua",
            "helpers/init.lua",
            "global.sh",
        )
    }
    inventory = FileInventory(tmp_path, files)
    assert script_imports.resolve(Path("main.php"), r"App\Service", inventory) == {
        files["src/App/Service.php"]
    }
    assert script_imports.resolve(Path("app/entry.rb"), "test", inventory) == {
        files["lib/test.rb"]
    }
    assert script_imports.resolve(Path("app/entry.lua"), "helpers", inventory) == {
        files["helpers.lua"],
        files["helpers/init.lua"],
    }
    for name in ("../../global.sh", "/global.sh", "../outside.sh"):
        assert not script_imports.resolve(Path("app/run.sh"), name, inventory)
        assert not script_imports.module(Path("app/run.sh"), name)


def test_module_references_and_wrapped_calls():
    assert list(imports("y <- ggplot2::ggplot()\nsys.source('test.R', env)", ".r")) == [
        ("ggplot2", 0),
        ("./test.R", 1),
    ]
    assert list(imports("using Foo, Bar\nimport Qux: x", ".jl")) == [
        ("Foo", 0),
        ("Bar", 0),
        ("Qux", 1),
    ]
    assert list(imports("require('socket').connect()", ".lua")) == [("socket", 0)]
    assert not list(imports("<?php $lib->require('fake');", ".php"))
    assert not list(imports("mod . require('bad')", ".lua"))
