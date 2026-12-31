"""Go packages and Java source roots in the files graph."""

from pathlib import Path

import pytest

from indexed.protocols.links import NodeKey
from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit


def test_java_qualified_and_static_imports(tmp_path):
    root = tmp_path / "source"
    package = root / "src/main/java/org/example"
    package.mkdir(parents=True)
    (package / "User.java").write_text("package org.example; public class User {}")
    entry = root / "View.java"
    entry.write_text(
        """import org.example.User;
import static org.example.User.find;
import static org. /* why */
    example.User.*;
/* import org.example.User; */
class View { String hint = "import org.example.User;"; }
"""
    )
    store = _read_store(root, tmp_path / "storage")
    (edge,) = store.out(f"file|local|{entry}", {"imports"})
    assert edge["target"] == f"file|local|{package / 'User.java'}"
    assert {p["locator"] for p in edge["proofs"]} == {
        entry.as_uri() + f"#L{row}" for row in (1, 2, 4)
    }


def test_go_module_imports_preserve_each_literal(tmp_path):
    root = tmp_path / "source"
    package = root / "internal/orders"
    package.mkdir(parents=True)
    (root / "go.mod").write_text("module example.org/app\n\ngo 1.24\n")
    (package / "orders.go").write_text("package orders\n")
    (package / "orders_test.go").write_text("package orders_test\n")
    entry = root / "main.go"
    entry.write_text(
        """package main
import "example.org/app/internal/orders"
import (
    alias "example.org/app/internal/orders"
    _ `example.org/app/internal/orders`
    . "example.org/app/internal/orders"
)
// import "example.org/app/internal/orders"
var hint = `import "example.org/app/internal/orders"`
"""
    )
    store = _read_store(root, tmp_path / "storage")
    (edge,) = store.out(f"file|local|{entry}", {"imports"})
    assert edge["target"] == f"file|local|{package / 'orders.go'}"
    assert {p["locator"] for p in edge["proofs"]} == {
        entry.as_uri() + f"#L{row}" for row in (2, 4, 5, 6)
    }


def test_package_resolution_does_not_guess_by_basename(tmp_path):
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.core.v2.package_imports import resolve

    files = {
        file: NodeKey("file", "local", str(tmp_path / file))
        for file in (
            "src/main/java/com/app/Widget.java",
            "src/test/java/com/app/Widget.java",
            "library/a.go",
            "library/b.go",
            "library/b_test.go",
            "fmt/local.go",
        )
    }
    index = FileInventory(tmp_path, files, ("go:example.org/demo",))
    java = Path("app/View.java")
    go = Path("cmd/main.go")
    assert resolve(java, "com.app.Widget", index) == {
        files["src/main/java/com/app/Widget.java"],
        files["src/test/java/com/app/Widget.java"],
    }
    for target in ("org.app.Widget", "com.app.*", "Widget"):
        assert not resolve(java, target, index)
    for target in ("../library", "example.org/demo/library"):
        assert resolve(go, target, index) == {
            files["library/a.go"],
            files["library/b.go"],
        }
    for target in ("../../library", "fmt", "example.org/other/library", "/library"):
        assert not resolve(go, target, index)


def test_package_declarations_keep_external_names(tmp_path):
    from indexed.parsing.code_chunker import CodeChunker

    chunker = CodeChunker()
    for path, source, expected in (
        (
            "App.java",
            "import java.io.*;\nimport static java.lang.Math.max;\n",
            ["java.io.*", "java.lang.Math"],
        ),
        (
            "app.go",
            'package main\nimport (\n _ "example.org/sql/v2"\n "fmt"\n)\n',
            ["example.org/sql/v2", "fmt"],
        ),
    ):
        file = tmp_path / path
        file.write_text(source)
        declarations = []
        chunker.chunk_file(file, declarations=declarations)
        assert [d.target for d in declarations if d.relation == "imports"] == expected


def test_go_imports_do_not_guess_by_directory(tmp_path):
    root = tmp_path / "source"
    (root / "fmt").mkdir(parents=True)
    (root / "fmt/local.go").write_text("package fmt\n")
    (root / "main.go").write_text('package main\nimport "fmt"\n')
    source = f"file|local|{root / 'main.go'}"
    store = _read_store(root, tmp_path / "storage")
    assert [e["target"] for e in store.out(source, {"imports"})] == ["module|go|fmt"]
    (root / "go.mod").write_text("module example.org/project\n")
    (root / "fmt/another.go").write_text("package fmt\n")
    (root / "main.go").write_text('package main\nimport "example.org/project/fmt"\n')
    store = _read_store(root, tmp_path / "other")
    assert [e["target"] for e in store.out(source, {"imports"})] == [
        "module|go|example.org/project/fmt"
    ]
