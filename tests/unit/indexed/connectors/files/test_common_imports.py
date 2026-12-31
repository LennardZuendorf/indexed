"""Language coverage through the reader, converter and persisted graph."""

import pytest

from tests.unit.indexed.connectors.files.test_links import _read_store

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("file", "source", "target"),
    [
        ("app.mjs", "export * from './lib.mjs';", "lib.mjs"),
        ("app.cjs", "require('./lib.cjs');", "lib.cjs"),
        ("app.mts", "import './lib.mjs';", "lib.mts"),
        ("app.cts", "import './lib.cjs';", "lib.cts"),
        ("app.cc", '#include "lib.hh"', "lib.hh"),
        ("app.cxx", '#include "lib.hxx"', "lib.hxx"),
        ("app.hpp", '#include "lib.hpp"', "lib.hpp"),
        ("app.cu", '#include "lib.cuh"', "lib.cuh"),
        ("app.m", '#import "Order.h"', "Order.h"),
        ("app.mm", '#include "Order.hpp"', "Order.hpp"),
        ("app.m", "run('lib.m')", "lib.m"),
        ("app.f90", "include 'common.inc'", "common.inc"),
        ("app.sol", 'import {Token} from "./Token.sol";', "Token.sol"),
        ("app.gd", 'var player = preload("res://Player.gd")', "Player.gd"),
    ],
)
def test_local_edges(tmp_path, file, source, target):
    root = tmp_path / "source"
    root.mkdir()
    (root / file).write_text("\n" + source + "\n")
    (root / target).write_text("value = 1\n")
    graph = _read_store(root, tmp_path / "storage")
    (edge,) = graph.out(f"file|local|{root / file}", {"imports"})
    assert edge["target"] == f"file|local|{root / target}"
    assert edge["proofs"][0]["locator"].endswith("#L2")
    assert edge["proofs"][0]["quote"] == source


@pytest.mark.parametrize(
    ("file", "source", "expected"),
    [
        ("app.m", "@import Foundation;", "module|objc|Foundation"),
        ("app.m", "import matlab.io.*", "module|matlab|matlab.io.*"),
        ("app.f90", "use, intrinsic :: iso_c_binding", "module|fortran|iso_c_binding"),
        (
            "app.sol",
            'import "@openzeppelin/token.sol";',
            "module|solidity|@openzeppelin/token.sol",
        ),
    ],
)
def test_named_modules(tmp_path, file, source, expected):
    root = tmp_path / "source"
    root.mkdir()
    (root / file).write_text(source + "\n")
    graph = _read_store(root, tmp_path / "storage")
    assert [
        e["target"] for e in graph.out(f"file|local|{root / file}", {"imports"})
    ] == [expected]


def test_registered_source_extensions_have_import_support():
    from indexed.parsing.router import CODE_EXTENSIONS
    from indexed.parsing.code_chunker import LANGUAGE_MAP
    from indexed.protocols.import_languages import GRAMMAR_ALIASES, TEXT_IMPORTS

    assert (
        CODE_EXTENSIONS <= LANGUAGE_MAP.keys() | TEXT_IMPORTS | GRAMMAR_ALIASES.keys()
    )
    assert set(GRAMMAR_ALIASES.values()) <= LANGUAGE_MAP.keys()


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        (".m", '// #import "X.h"\n/*\n#import "X.h"\n*/'),
        (".m", "% import pkg.Type\nrun(name)"),
        (".mm", 'const char *s = "@import Foundation;";'),
        (".f90", "! use ignored\n! include 'ignored.inc'"),
        (".sol", '// import "./lib.sol";\nstring s = "import \'./lib.sol\';";'),
        (".gd", '# preload("res://lib.gd")\nvar obj = load(path)'),
    ],
)
def test_comments_and_dynamic_operands(suffix, source):
    from indexed.parsing.common_imports import imports

    assert not list(imports(source, suffix))


def test_fortran_fixed_comments_and_module_names():
    from indexed.parsing.common_imports import imports

    source = "C     include 'one.inc'\n*     INCLUDE 'two.inc'\n      USE XYZ\n      use maths, only: sum"
    assert list(imports(source, ".f")) == [("xyz", 2), ("maths", 3)]


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        (".php", "<?php // require 'dead.php';"),
        (".sol", '// import "./Dead.sol";'),
        (".mm", '// #include "dead.h"'),
        (".m", "obj.run('foo.m')"),
        (".gd", "obj.load('res://foo.gd')"),
    ],
)
def test_comments_at_eof_and_unrelated_calls(suffix, source, tmp_path):
    from indexed.parsing.file_declarations import extract

    assert not extract(tmp_path / ("main" + suffix), source.encode())
