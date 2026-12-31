"""Static Rust and C family dependencies in the indexed file inventory."""

from pathlib import Path

import pytest
from tree_sitter import Parser

from indexed.core.v2.file_resolution import FileInventory
from indexed.core.v2.native_imports import resolve
from indexed.parsing.code_chunker import LANGUAGE_MAP, _get_language
from indexed.parsing.native_imports import collector
from indexed.protocols.links import NodeKey

pytestmark = pytest.mark.unit


def _facts(path: str, source: str) -> list[tuple[str, int]]:
    language = _get_language(LANGUAGE_MAP[Path(path).suffix])
    tree = Parser(language).parse(source.encode())
    imports = collector(tree.root_node)
    stack = [tree.root_node]
    facts = []
    while stack:
        node = stack.pop()
        facts.extend(imports(node))
        stack.extend(reversed(node.named_children))
    return facts


def _targets(path: str, name: str, *files: str) -> set[str]:
    inventory = FileInventory(
        Path("/repo"), {p: NodeKey("file", "local", p) for p in (path, *files)}
    )
    return {key.id for key in resolve(Path(path), name, inventory)}


@pytest.mark.parametrize("file", ["a.c", "a.cpp", "a.h"])
def test_include_literals(file):
    assert _facts(
        file,
        """// #include "no.h"
#include /* local */ "ok.h"
#include <sys/types.h>
#include MACRO
const char *text = "#include <fake>";
""",
    ) == [('"ok.h"', 1), ("<sys/types.h>", 2)]


def test_header_paths_are_scoped():
    files = ("src/x.h", "include/x.h", "y.h", "elsewhere/z.h")
    assert _targets("src/a.cpp", '"x.h"', *files) == {"src/x.h"}
    assert _targets("src/a.cpp", "<x.h>", *files) == {"include/x.h"}
    assert _targets("src/a.c", '"../y.h"', *files) == {"y.h"}
    assert _targets("src/a.h", "<x.h>", "x.h", *files) == {"x.h", "include/x.h"}
    for name in ('"z.h"', '"../../y.h"', '"/y.h"', "<../y.h>", "MACRO"):
        assert not _targets("src/a.c", name, *files)


def test_rust_use_trees_and_modules():
    assert _facts(
        "lib.rs",
        """pub mod api;
mod inline { mod inner; }
pub use crate::api::{
    self, client::Client as C,
    other::{A, B}, /* skip */ net::*
};
use super::model::Id;
extern crate serde as serialization;
use ::serde::Deserialize;
#[/*comment*/ path = "alt.rs"] mod implementation;
mod outer { use super::api::Client; use self::inner::Thing; }
""",
    ) == [
        ("mod api", 0),
        ("mod inline::inner", 1),
        ("crate::api", 3),
        ("crate::api::client::Client", 3),
        ("crate::api::other::A", 4),
        ("crate::api::other::B", 4),
        ("crate::api::net", 4),
        ("super::model::Id", 6),
        ("::serde", 7),
        ("::serde::Deserialize", 8),
        ('mod implementation "alt.rs"', 9),
        ("self::api::Client", 10),
        ("self::outer::inner::Thing", 10),
    ]


def test_rust_crate_roots_and_submodules():
    files = ("src/lib.rs", "src/api/client.rs", "src/model/mod.rs", "src/alt.rs")
    assert _targets("src/api.rs", "mod client", *files) == {"src/api/client.rs"}
    assert _targets("src/api/mod.rs", "self::client::C", *files) == {
        "src/api/client.rs"
    }
    assert _targets("src/api.rs", "super::model::Id", *files) == {"src/model/mod.rs"}
    assert _targets("src/api/client.rs", "crate::model::Id", *files) == {
        "src/model/mod.rs"
    }
    assert _targets("src/main.rs", 'mod implementation "alt.rs"', *files) == {
        "src/alt.rs"
    }
    assert _targets("src/main.rs", "mod model", "src/model.rs", *files) == {
        "src/model.rs",
        "src/model/mod.rs",
    }
    for name in ("super::model", "mod missing", "::model::Id", "std::io", "mod ../alt"):
        assert not _targets("src/lib.rs", name, *files)


def test_native_imports_preserve_proofs_and_direction(tmp_path):
    from tests.unit.indexed.connectors.files.test_links import _read_store

    root = tmp_path / "source"
    root.mkdir()
    (root / "main.rs").write_text("mod api;\nuse crate::api::Client;\n")
    (root / "api.rs").write_text("pub struct Client;\n")
    (root / "lib.c").write_text('#include "api.h"\n')
    (root / "lib.cpp").write_text("#include <api.h>\n")
    (root / "api.h").write_text("void hello();\n")
    store = _read_store(root, tmp_path / "storage")
    for source, target, locators in (
        ("main.rs", "api.rs", {"L1", "L2"}),
        ("lib.c", "api.h", {"L1"}),
        ("lib.cpp", "api.h", {"L1"}),
    ):
        (edge,) = store.out(f"file|local|{root / source}", {"imports"})
        assert edge["target"] == f"file|local|{root / target}"
        assert {p["locator"].split("#")[-1] for p in edge["proofs"]} == locators


def test_rust_explicit_crate_and_path_override_beat_stray_files(tmp_path):
    from tests.unit.indexed.connectors.files.test_links import _read_store

    root = tmp_path / "source" / "src"
    root.mkdir(parents=True)
    (root / "main.rs").write_text(
        'extern crate serde;\nuse serde::Serialize;\n#[path = "alt.rs"] mod api;\nuse crate::api::Client;\n'
    )
    (root / "consumer.rs").write_text("use crate::api::Client;\n")
    for filename in ("api.rs", "alt.rs", "serde.rs"):
        (root / filename).write_text("pub struct Client;\n")
    store = _read_store(root.parent, tmp_path / "storage")
    alternate = f"file|local|{root / 'alt.rs'}"
    assert {
        edge["target"]: {p["locator"].split("#")[-1] for p in edge["proofs"]}
        for edge in store.out(f"file|local|{root / 'main.rs'}", {"imports"})
    } == {
        "module|rust|serde": {"L1"},
        "module|rust|serde::Serialize": {"L2"},
        alternate: {"L3", "L4"},
    }
    edges = store.out(f"file|local|{root / 'consumer.rs'}", {"imports"})
    assert [edge["target"] for edge in edges] == [alternate]


def test_extern_aliases_are_scoped():
    assert _facts(
        "lib.rs",
        """use codec::Decode;
extern crate serde as codec;
mod sub { extern crate other as codec; use codec::{Read, Write}; }
use crate::codec::Local;
""",
    ) == [
        ("::serde::Decode", 0),
        ("::serde", 1),
        ("::other", 2),
        ("::other::Read", 2),
        ("::other::Write", 2),
        ("crate::codec::Local", 3),
    ]
