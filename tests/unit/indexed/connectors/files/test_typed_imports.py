"""Language-specific import proofs without guessing files from namespaces."""

import pytest

from indexed.protocols.import_languages import TYPED
from indexed.parsing.typed_imports import imports
from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit

CASES = {
    ".cs": ("global using static System.Math;", "csharp", "System.Math"),
    ".csx": ("using IO = global::System.IO;", "csharp", "System.IO"),
    ".fs": ("open type System.Math", "fsharp", "System.Math"),
    ".fsx": ("open System.IO", "fsharp", "System.IO"),
    ".vb": ("imports IO = System.IO", "vb", "System.IO"),
    ".kt": (
        "import kotlinx.coroutines.launch as start",
        "kotlin",
        "kotlinx.coroutines.launch",
    ),
    ".kts": ("import org.example.*", "kotlin", "org.example.*"),
    ".swift": ("@testable import MyKit", "swift", "MyKit"),
    ".scala": ("import scala.io.Source", "scala", "scala.io.Source"),
    ".sc": ("import scala.util._", "scala", "scala.util._"),
    ".dart": (
        "export 'package:widgets/ui.dart' show Label;",
        "dart",
        "package:widgets/ui.dart",
    ),
    ".groovy": ("import groovy.json.JsonSlurper", "groovy", "groovy.json.JsonSlurper"),
}


def test_named_modules_and_evidence(tmp_path):
    assert set(CASES) == TYPED
    root = tmp_path / "source"
    root.mkdir()
    for ext, (source, _, _) in CASES.items():
        (root / f"app{ext}").write_text("\n" + source + "\n")
    (root / "MyKit.swift").write_text("struct MyKit {}")
    (root / "System").mkdir()
    (root / "System" / "IO.cs").write_text("class IO {}")
    store = _read_store(root, tmp_path / "storage")
    for ext, (source, namespace, target) in CASES.items():
        entry = root / f"app{ext}"
        edges = store.out(f"file|local|{entry}", {"imports"})
        assert [e["target"] for e in edges] == [f"module|{namespace}|{target}"], ext
        (proof,) = edges[0]["proofs"]
        assert proof["locator"] == entry.as_uri() + "#L2"
        assert proof["quote"] == source


@pytest.mark.parametrize(
    ("ext", "text", "expected"),
    [
        (
            ".cs",
            'using var stream = File.Open("demo");\n/*\nusing Fake;\n*/\nvar text = @"\nusing Fake;\n";',
            [],
        ),
        (
            ".vb",
            "' Imports Fake\nImports One, API = Example.Two",
            [("One", 1), ("Example.Two", 1)],
        ),
        (".kt", 'val text = """\nimport fake.Fake\n"""\n// import Foo', []),
        (
            ".fsx",
            '(*\nopen Fake\n*)\n#load @"scripts/site.fsx"',
            [("#load scripts/site.fsx", 3)],
        ),
        (
            ".dart",
            """part of 'other.dart';\nimport 'fake/$name.dart';\n/* export 'fake.dart'; */\npart 'app.g.dart';""",
            [("app.g.dart", 3)],
        ),
        (
            ".scala",
            "import store.{Cart, Bill => Invoice}",
            [("store.Cart", 0), ("store.Bill", 0)],
        ),
        (
            ".swift",
            "/* import Fake */\nimport struct Swift.String",
            [("Swift.String", 1)],
        ),
        (".groovy", "import static app.X.go as run", [("app.X", 0)]),
    ],
)
def test_literal_directives_only(ext, text, expected):
    assert list(imports(text, ext)) == expected


def test_typed_local_files(tmp_path):
    root = tmp_path / "source"
    cases = {
        "app.kt": ("import com.shop.Cart", "src/main/kotlin/com/shop/Cart.kt"),
        "app.groovy": ("import com.shop.Cart", "src/main/kotlin/com/shop/Cart.kt"),
        "app.sc": ("import com.shop.Bill", "src/main/scala/com/shop/Bill.scala"),
        "bin/run.csx": ('#load "../lib.csx"', "lib.csx"),
        "bin/run.fsx": ('#load "../lib.fsx"', "lib.fsx"),
        "bin/app.dart": ("import '../lib.dart' as app;", "lib.dart"),
    }
    for path, (statement, dest) in cases.items():
        entry, target = root / path, root / dest
        entry.parent.mkdir(parents=True, exist_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(statement + "\n")
        target.write_text("class Example {}\n")
    (root / "missing.dart").write_text("import '../lib.dart';\n")
    store = _read_store(root, tmp_path / "storage")
    for path, (_, dest) in cases.items():
        edges = store.out(f"file|local|{root / path}", {"imports"})
        assert [e["target"] for e in edges] == [f"file|local|{root / dest}"], path
    assert not store.out(f"file|local|{root / 'missing.dart'}", {"imports"})


@pytest.mark.parametrize(
    ("ext", "text", "expected"),
    [
        (
            ".kt",
            "import com.example.`in`.Class as Chosen // alias",
            [("com.example.in.Class", 0)],
        ),
        (".kt", "import com.example.`invalid-name`.Class", []),
        (".kt", "import store.Cart /* comment */ .Line", []),
        (".scala", "import store.Cart.{", []),
        (".groovy", "import app.Box$Item", []),
        (".fs", "open Example.``F Sharp``", []),
        (".vb", "Imports Example.[Class]", []),
        (".swift", "import struct Foundation.`class`", []),
        (".dart", "import 'bad.dart\";", []),
        (".fsx", '#load "lib.fsx" + name', []),
    ],
)
def test_no_partial_operands(ext, text, expected):
    assert list(imports(text, ext)) == expected
