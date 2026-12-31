"""The per-collection link graph, written by v2 create and update (knowledge-graph/3)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from indexed.core.v2 import ingestion
from indexed.core.v2.links_store import LinksStore, write_links
from indexed.protocols import SourceConfig
from indexed.protocols.links import format_node_id

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
    mock_embedding,
)

REPO = "github.com/o/r"


def item(number: int) -> str:
    return format_node_id("item", REPO, str(number))


def url(number: int) -> str:
    return format_node_id("url", "", f"https://github.com/o/r/pull/{number}")


def ref(source: str, relation: str, target: str, field: str = "body") -> dict:
    proof = {
        "kind": "text",
        "field": field,
        "locator": "l",
        "quote": "q",
        "truncated": False,
    }
    return {"source": source, "relation": relation, "target": target, "proof": proof}


def doc(number: int, refs: list[dict], *, title: str = "", text: str = "t") -> dict:
    result = make_doc(f"o/r#{number}", [f"{text} {number}"])
    result["links"] = {
        "node": {
            "id": item(number),
            "title": title or f"Item {number}",
            "state": "open",
            "url": f"https://github.com/o/r/pull/{number}",
            "updated_at": "2026-12-01T00:00:00Z",
        },
        "keys": [url(number)],
        "refs": refs,
        "truncated": [],
    }
    return result


def _cfg() -> SourceConfig:
    return SourceConfig(name="c", type="localFiles", base_url_or_path="/corpus")


def create(cols: Path, docs: list[dict]) -> Path:
    with mock_embedding():
        ingestion.create(
            [_cfg()],
            connector_factory=make_connector_factory(docs),
            collections_path=str(cols),
        )
    return cols / "c" / "storage"


def update(cols: Path, docs: list[dict], deletions: list[str] | None = None) -> Path:
    with mock_embedding():
        ingestion.update(
            [_cfg()],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(docs, deletions=deletions),
        )
    return cols / "c" / "storage"


def opened(storage: Path) -> LinksStore:
    store = LinksStore.open(storage)
    assert store is not None
    return store


def snapshot(store: LinksStore, *ids: str) -> list[Any]:
    return [(i, store.node(i), store.out(i), store.into(i)) for i in ids]


def test_create_writes_nodes_edges_and_aliases(tmp_path: Path) -> None:
    store = opened(create(tmp_path, [doc(1, [ref(item(1), "closes", item(2))])]))

    assert store.complete
    node = store.node(url(1))
    assert node is not None and node["id"] == item(1)
    assert node["doc"] == "o/r#1" and node["title"] == "Item 1"
    assert store.aliases(url(1)) == {item(1), url(1)}
    # A target that is not indexed carries nothing.
    assert store.node(item(2)) is None
    assert store.aliases(item(2)) == {item(2)}
    (edge,) = store.into(item(2))
    assert (edge["source"], edge["relation"]) == (item(1), "closes")
    assert edge["proofs"][0]["doc"] == "o/r#1"
    assert store.out(item(1), {"mentions"}) == []


def test_second_proof_is_kept(tmp_path: Path) -> None:
    refs = [
        ref(item(1), "mentions", item(2), "body"),
        ref(item(1), "mentions", item(2), "comment"),
    ]
    other = doc(3, [ref(item(1), "mentions", item(2), "review")])

    store = opened(create(tmp_path, [doc(1, refs), other]))

    (edge,) = store.out(item(1))
    assert {p["field"] for p in edge["proofs"]} == {"body", "comment", "review"}


def test_removed_doc_keeps_shared_nodes(tmp_path: Path) -> None:
    create(
        tmp_path,
        [
            doc(1, [ref(item(1), "mentions", item(9))]),
            doc(
                2, [ref(item(2), "mentions", item(9)), ref(item(2), "closes", item(1))]
            ),
        ],
    )

    store = opened(update(tmp_path, [], deletions=["o/r#1"]))

    assert store.complete
    assert [e["source"] for e in store.into(item(9))] == [item(2)]
    assert store.node(item(1)) is None and store.node(url(1)) is None
    assert [e["source"] for e in store.into(item(1))] == [item(2)]


def test_no_dangling_triplet_after_update(tmp_path: Path) -> None:
    from llama_index.core.graph_stores.simple_labelled import SimplePropertyGraphStore

    create(
        tmp_path,
        [
            doc(1, [ref(item(1), "mentions", item(9))]),
            doc(2, [ref(item(2), "mentions", item(9))]),
        ],
    )

    storage = update(tmp_path, [doc(1, [])], deletions=["o/r#2"])

    graph = SimplePropertyGraphStore.from_persist_dir(str(storage)).graph
    assert graph.get_triplets() == [] and graph.relations == {}
    assert set(graph.nodes) == {item(1)}


def test_unchanged_chunks_still_update_links(tmp_path: Path) -> None:
    create(tmp_path, [doc(1, [ref(item(1), "mentions", item(2))])])

    store = opened(update(tmp_path, [doc(1, [ref(item(1), "closes", item(3))])]))

    assert [(e["relation"], e["target"]) for e in store.out(item(1))] == [
        ("closes", item(3))
    ]


def test_update_equals_fresh_build(tmp_path: Path) -> None:
    kept = doc(2, [ref(item(2), "mentions", item(5))])
    changed = doc(1, [ref(item(1), "closes", item(2))], title="new", text="edited")
    added = doc(4, [ref(item(4), "mentions", item(2))])
    create(
        tmp_path / "a",
        [
            doc(1, [ref(item(1), "mentions", item(3))]),
            kept,
            doc(3, [ref(item(3), "mentions", item(2))]),
        ],
    )

    updated = opened(update(tmp_path / "a", [changed, added], deletions=["o/r#3"]))
    fresh = opened(create(tmp_path / "b", [changed, kept, added]))

    ids = [item(n) for n in range(1, 6)]
    assert snapshot(updated, *ids) == snapshot(fresh, *ids)
    assert updated.complete and fresh.complete


def test_document_without_links_is_incomplete(tmp_path: Path) -> None:
    store = opened(create(tmp_path, [doc(1, []), make_doc("plain", ["x"])]))

    assert not store.complete


def test_old_collection_stays_incomplete(tmp_path: Path) -> None:
    storage = create(tmp_path, [doc(1, [])])
    (storage / "links_meta.json").unlink()
    (storage / "property_graph_store.json").unlink()
    assert LinksStore.open(storage) is None

    store = opened(update(tmp_path, [doc(2, [])]))

    assert not store.complete
    assert store.node(item(2)) is not None


def test_failed_swap_keeps_previous_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = create(tmp_path, [doc(1, [ref(item(1), "mentions", item(2))])])
    before = snapshot(opened(storage), item(1))

    def fail(*_: object) -> None:
        raise OSError("swap")

    monkeypatch.setattr("indexed.core.v2.persist.replace_dir", fail)
    with pytest.raises(OSError, match="swap"):
        update(tmp_path, [doc(1, [])])

    assert snapshot(opened(storage), item(1)) == before


@pytest.mark.parametrize("name", ["property_graph_store.json", "links_meta.json"])
def test_corrupt_graph_does_not_fail_update(tmp_path: Path, name: str) -> None:
    storage = create(tmp_path, [doc(1, [])])
    (storage / name).write_text("{not json", encoding="utf-8")
    assert not opened(storage).complete

    store = opened(update(tmp_path, [doc(2, [])]))

    assert not store.complete
    assert store.node(item(2)) is not None


def test_extractor_change_clears_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = create(tmp_path, [doc(1, [])])
    monkeypatch.setattr("indexed.utils.links.EXTRACTOR_VERSION", 2)
    assert not opened(storage).complete

    update(tmp_path, [doc(2, [])])

    store = opened(storage)
    assert not store.complete
    assert store.node(item(1)) is not None


def test_managed_update_carries_graph(tmp_path: Path) -> None:
    from indexed.cli.knowledge.commands._checkout_index import (
        create_checkout,
        update_checkout,
    )
    from indexed.config.checkout_generations import lease_checkout
    from indexed.core import engine

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.md").write_text("a", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run([*git, *args], check=True)
    source = SourceConfig(name="c", type="localFiles", base_url_or_path=str(repo))
    details = {"type": "localFiles", "basePath": str(repo)}
    cols = tmp_path / "cols"

    with mock_embedding():
        create_checkout(
            [source],
            collections_path=str(cols),
            create=engine.create,
            connector_factory=make_connector_factory(
                [doc(1, [ref(item(1), "mentions", item(2))])], details
            ),
        )
        update_checkout(
            None,
            source,
            cols / "c",
            {"manifest_factory": make_update_manifest_factory([doc(3, [])])},
            workspace=repo,
        )

    with lease_checkout(repo, cols / "c") as (active, _):
        store = opened(active / "storage")
    assert store.complete
    assert [e["target"] for e in store.out(item(1))] == [item(2)]
    assert store.node(item(3)) is not None


def test_alias_edge_found_across_stores(tmp_path: Path) -> None:
    mentions = doc(7, [ref(item(7), "mentions", url(1))])
    write_links(tmp_path / "docs", None, [mentions], [], created=True)
    write_links(tmp_path / "code", None, [doc(1, [])], [], created=True)
    stores = [opened(tmp_path / "docs"), opened(tmp_path / "code")]

    keys = set().union(*(store.aliases(item(1)) for store in stores))
    edges = [e for store in stores for key in keys for e in store.into(key)]

    assert [e["source"] for e in edges] == [item(7)]


def test_shared_alias_resolves_to_no_node(tmp_path: Path) -> None:
    first, second = doc(1, []), doc(2, [])
    second["links"]["keys"] = [url(1)]
    write_links(tmp_path, None, [first, second], [], created=True)
    store = opened(tmp_path)

    assert store.node(url(1)) is None
    assert store.aliases(url(1)) == {url(1)}


@pytest.mark.parametrize(
    ("where", "key", "value"),
    [
        ("nodes", "aliases", None),
        ("nodes", "aliases", [["x"]]),
        ("nodes", "doc", ["x"]),
        ("nodes", "truncated", None),
        ("relations", "proofs", "abc"),
        ("relations", "proofs", [{}]),
        ("relations", "proofs", [{"doc": None}]),
    ],
)
def test_wrong_shape_graph_is_incomplete_not_fatal(
    tmp_path: Path, where: str, key: str, value: object
) -> None:
    storage = create(tmp_path, [doc(1, [ref(item(1), "mentions", item(2))])])
    path = storage / "property_graph_store.json"
    graph = json.loads(path.read_text(encoding="utf-8"))
    for entry in graph[where].values():
        if key in entry["properties"]:
            entry["properties"][key] = value
    path.write_text(json.dumps(graph), encoding="utf-8")
    assert not opened(storage).complete

    store = opened(update(tmp_path, [doc(3, [])]))

    assert not store.complete
    assert store.node(item(3)) is not None


def test_truncated_list_is_stored_on_the_node(tmp_path: Path) -> None:
    capped = doc(1, [])
    capped["links"]["truncated"] = ["files", "commits"]
    create(tmp_path, [capped])

    store = opened(update(tmp_path, [doc(2, [])]))

    assert store.complete
    first, second = store.node(item(1)), store.node(item(2))
    assert first is not None and first["truncated"] == ["files", "commits"]
    assert second is not None and second["truncated"] == []


def test_null_links_count_as_unsupported(tmp_path: Path) -> None:
    plain = make_doc("plain", ["x"])
    plain["links"] = None

    assert not opened(create(tmp_path, [doc(1, []), plain])).complete


def test_lone_surrogate_does_not_fail_create_or_update(tmp_path: Path) -> None:
    bad = "\ud800"
    target = item(2) + bad
    odd = doc(1, [ref(item(1), "mentions", target)], title=f"a{bad}b")
    odd["id"] += bad
    odd["links"]["node"]["id"] += bad
    odd["links"]["refs"][0]["source"] += bad

    create(tmp_path, [odd])
    store = opened(update(tmp_path, [odd, doc(3, [])]))

    escaped = item(1) + "\\ud800"
    node = store.node(escaped)
    assert node is not None and node["title"] == "a\\ud800b"
    assert [len(e["proofs"]) for e in store.out(escaped)] == [1]

    storage = update(tmp_path, [], deletions=[odd["id"]])
    assert opened(storage).node(escaped) is None


def file_doc(path: str, *facts: tuple[str, str], root: Path = Path("/corpus")) -> dict:
    result = make_doc(path, ["unchanged embedded text"])
    source = format_node_id("file", "local", str(root / path))
    declarations = []
    for line, (relation, target) in enumerate(facts, 1):
        proof = ref(source, relation, target)["proof"]
        proof["locator"] = f"#L{line}"
        declarations.append({"relation": relation, "target": target, "proof": proof})
    result["links"] = {
        "node": {"id": source, "title": path},
        "keys": [],
        "refs": [ref(source, "mentions", url(1))],
        "truncated": [],
        "declarations": declarations,
    }
    return result


def test_incremental_equals_rebuild(tmp_path: Path, monkeypatch) -> None:
    caller = file_doc(
        "src/pkg/a.py", ("imports", ".b"), ("links", "b.py#here"), ("links", "b.py")
    )
    target = file_doc("src/pkg/b.py")
    renamed = file_doc("src/pkg/c.py")
    edited = file_doc("src/pkg/a.py", ("references", "./c.py"))
    source = caller["links"]["node"]["id"]
    live = tmp_path / "live"
    storage = create(live, [caller])
    for step, (changes, deletions, all_docs, relations) in enumerate(
        [
            ([target], [], [caller, target], ["imports", "links", "mentions"]),
            ([renamed], [target["id"]], [caller, renamed], ["mentions"]),
            ([edited], [], [edited, renamed], ["mentions", "references"]),
            ([], [renamed["id"]], [edited], ["mentions"]),
        ]
    ):
        current = opened(update(live, changes, deletions))
        rebuilt = opened(create(tmp_path / str(step), all_docs))
        assert current.document_ids() == rebuilt.document_ids()
        assert snapshot(current, *current.document_ids()) == snapshot(
            rebuilt, *rebuilt.document_ids()
        )
        assert [e["relation"] for e in current.out(source)] == relations
        if step == 0:
            assert len(current.out(source, {"links"})[0]["proofs"]) == 2

    before = opened(storage)
    update(live, [edited])
    assert opened(storage) is before

    def fail(*args):
        raise OSError("failed staging")

    monkeypatch.setattr("indexed.core.v2.links_store._save", fail)
    with pytest.raises(OSError, match="failed staging"):
        update(live, [renamed])
    assert opened(storage) is before


@pytest.mark.parametrize("version", [None, 1, 2, 3])
def test_legacy_coverage(tmp_path: Path, version: int | None) -> None:
    source = file_doc("a.py")
    storage = create(tmp_path, [source])
    assert opened(storage).complete
    meta = storage / "links_meta.json"
    old = json.loads(meta.read_bytes())
    old.pop("file_extractor", None)
    if version is not None:
        old["file_extractor"] = version
    meta.write_text(json.dumps(old))
    assert not opened(storage).complete
    assert not opened(update(tmp_path, [file_doc("b.py")])).complete
    assert opened(create(tmp_path / "new", [source])).complete
    other = create(tmp_path / "other", [doc(1, [])])
    assert opened(other).complete


def test_package_paths_and_local_destinations(tmp_path: Path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "pyproject.toml").write_text('[tool.setuptools.package-dir]\n"" = "lib"')
    (root / "escape").symlink_to(tmp_path)
    owner = file_doc(
        "docs/start.md",
        ("imports", "pkg"),
        ("imports", "pkg.entry"),
        ("imports", "helper"),
        ("imports", "module"),
        ("imports", "src.pkg"),
        ("imports", "duplicate"),
        ("links", "../src/pkg/entry.py?foo#bar"),
        ("links", "/src/pkg/entry.py"),
        ("references", "src/pkg/entry.py"),
        ("links", "../a%20file"),
        ("links", "../a%2520file"),
        ("links", "%2f%2fhost/file"),
        ("links", "../escape/../src/pkg/entry.py"),
        ("links", "%2e%2e/%2e%2e/source/a%20file"),
        ("links", "https://example.org/a"),
        ("links", "file:///etc/passwd"),
        ("links", "%00"),
        ("links", "\\\\server\\file"),
        root=root,
    )
    paths = [
        "src/pkg/__init__.py",
        "src/pkg/entry.py",
        "src/pkg/helper.py",
        "a file",
        "a%20file",
        "pkg.entry.py",
        "lib/module.py",
        "lib/duplicate.py",
        "duplicate.py",
    ]
    targets = [file_doc(p, root=root) for p in paths]
    write_links(
        tmp_path,
        None,
        [owner, *targets],
        [],
        created=True,
        reader={"basePath": str(root)},
    )
    graph = opened(tmp_path)
    source = owner["links"]["node"]["id"]
    row = graph.node(source)
    assert row and row["path"] == "docs/start.md"
    assert {
        (row["declarations"][f["index"]]["relation"], f["status"])
        for f in row["pending"]
    } == {
        ("imports", "ambiguous"),
        ("imports", "unresolved"),
    }
    assert len(row["pending"]) == 2
    assert {
        (e["relation"], Path(e["target"]).name, len(e["proofs"]))
        for e in graph.out(source, {"imports", "links", "references"})
    } == {
        ("imports", "__init__.py", 2),
        ("imports", "entry.py", 1),
        ("imports", "module.py", 1),
        ("links", "entry.py", 2),
        ("references", "entry.py", 1),
        ("links", "a%20file", 1),
        ("links", "a%2520file", 1),
    }


def test_change_without_resolved_edges(tmp_path: Path):
    from indexed.core.v2.links_store import links_changed

    source = file_doc("docs/a.md", ("links", "missing"))
    write_links(tmp_path, None, [source], [], created=True)
    assert not links_changed(tmp_path, [source])
    assert links_changed(tmp_path, [file_doc("docs/a.md", ("links", "still-missing"))])


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("pending", [{"index": 999, "status": "unresolved", "key": "a"}]),
        ("declarations", [{"relation": "imports", "target": "pkg", "proof": {}}]),
        ("path", "../escape"),
        ("checkout_path", "/absolute"),
    ],
)
def test_corrupt_file_facts_mark_coverage_incomplete(tmp_path, key, value):
    write_links(tmp_path, None, [file_doc("a.py", ("imports", "b"))], [], created=True)
    file = tmp_path / "property_graph_store.json"
    graph = json.loads(file.read_bytes())
    for node in graph["nodes"].values():
        if "doc" in node["properties"]:
            node["properties"][key] = value
    file.write_text(json.dumps(graph))
    assert not opened(tmp_path).complete


def test_declared_root_changes_without_embedded_changes(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    project = root / "pyproject.toml"
    project.write_text('[tool.setuptools.package-dir]\n"" = "custom"')
    cfg = SourceConfig(name="c", type="localFiles", base_url_or_path=str(root))
    documents = [
        file_doc("main.py", ("imports", "helper"), root=root),
        file_doc("custom/helper.py", root=root),
    ]
    source = documents[0]["links"]["node"]["id"]
    details = {"type": "localFiles", "basePath": str(root)}
    with mock_embedding():
        ingestion.create(
            [cfg],
            connector_factory=make_connector_factory(documents, details),
            collections_path=str(tmp_path),
        )
    storage = tmp_path / "c" / "storage"
    assert [e["target"] for e in opened(storage).out(source, {"imports"})] == [
        documents[1]["links"]["node"]["id"]
    ]
    project.write_text('[tool.setuptools.package-dir]\n"" = "../escape"')
    update(tmp_path, [])
    assert [e["target"] for e in opened(storage).out(source, {"imports"})] == [
        "module|python|helper"
    ]
    project.write_text('[tool.setuptools.package-dir]\n"" = "custom"')
    update(tmp_path, [])
    assert [e["target"] for e in opened(storage).out(source, {"imports"})] == [
        documents[1]["links"]["node"]["id"]
    ]
    project.rename(tmp_path / "outside")
    project.symlink_to(tmp_path / "outside")
    update(tmp_path, [])
    assert [e["target"] for e in opened(storage).out(source, {"imports"})] == [
        "module|python|helper"
    ]


def test_repeated_facts_preserve_encoded_ids_and_locality(tmp_path):
    name = 'src/a |"%.py'
    owners = [
        file_doc(
            f"{folder}/main.py",
            ("imports", "pkg"),
            ("links", "./a%20%7C%22%25.py"),
            ("links", "./a%20%7C%22%25.py"),
        )
        for folder in ("src", "other")
    ]
    target = file_doc(name)
    write_links(tmp_path, None, [*owners, target, file_doc("pkg.py")], [], created=True)
    store = opened(tmp_path)
    (edge,) = store.into(target["links"]["node"]["id"])
    assert edge["source"] == owners[0]["links"]["node"]["id"]
    assert [p["locator"] for p in edge["proofs"]] == ["#L2", "#L3"]
    assert store.out(owners[1]["links"]["node"]["id"], {"links"}) == []


def test_windows_source_root_respects_path_case(monkeypatch):
    from pathlib import PureWindowsPath

    from indexed.core.v2 import file_resolution
    from indexed.protocols.links import NodeKey

    monkeypatch.setattr(file_resolution, "Path", PureWindowsPath)
    key = NodeKey("file", "local", "C:/repo/Lib/module.py")
    inventory = file_resolution.FileInventory(
        PureWindowsPath("C:/repo"), {"Lib/module.py": key}, ("lib",)
    )
    assert inventory.modules["module"] == {key}


def test_ticket_lookup_does_not_rescan_documents():
    class CountedNodes(dict):
        iterations = 0

        def __iter__(self):
            self.iterations += 1
            return super().__iter__()

    a, b = "ticket|a|PAY-1", "ticket|b|PAY-1"
    bare = "ticket||PAY-1"
    external = "ticket|other|PAY-1"
    nodes = CountedNodes({a: {}, b: {"aliases": [bare]}, "ticket|a|PAY-10": {}})
    store = LinksStore(nodes, {(a, "mentions", external): []}, complete=True)
    before = nodes.iterations
    for _ in range(3):
        assert store.claimants(bare) == {a, b}
        assert store.spellings("PAY-1") == {a, b, bare, external}
        assert store.claimants("ticket||PAY-2") == set()
    assert nodes.iterations == before


def test_module_endpoint_tracks_indexed_files(tmp_path):
    from indexed.core.link_scope import LinkScope
    from indexed.protocols.graph import GraphFilters

    caller = file_doc("api.py", ("imports", "requests"), ("imports", ".missing"))
    target = file_doc("requests.py")
    source = caller["links"]["node"]["id"]
    module = "module|python|requests"
    initial = tmp_path / "initial"
    write_links(initial, None, [caller], [], created=True)
    graph = opened(initial)
    assert [e["target"] for e in graph.out(source, {"imports"})] == [module]
    scope = LinkScope({"app": graph}, {}, {})
    result = scope.overview(
        filters=GraphFilters(collections=["app"]), relations={"imports"}
    )
    assert set(scope.overview(filters=GraphFilters(kinds=["module"]))["nodes"]) == {
        module
    }
    assert not scope.overview(filters=GraphFilters(kinds=["module"], hide_unused=True))[
        "nodes"
    ]
    assert set(scope.overview(filters=GraphFilters(groups=["module"]))["nodes"]) == {
        module
    }
    assert not scope.overview(filters=GraphFilters(exclude=["api.py"]))["nodes"]
    assert result["nodes"][module]["status"] == "unresolved"
    assert result["nodes"][module]["title"] == "requests"
    assert result["nodes"][module]["collections"] == {"app": ""}
    assert result["edges"][0]["proofs"][0]["locator"] == "#L1"
    assert not scope.overview(filters=GraphFilters(collections=["other"]))["nodes"]
    later = tmp_path / "later"
    write_links(later, initial, [target], [], created=False)
    assert not opened(later).into(module)
    assert (
        opened(later).out(source, {"imports"})[0]["target"]
        == target["links"]["node"]["id"]
    )


def test_go_module_metadata(tmp_path):
    from indexed.core.v2.file_resolution import declared_roots

    mod = tmp_path / "go.mod"
    mod.write_text("// example\nmodule example.org/team/project // comment\ngo 1.24\n")
    assert declared_roots(tmp_path) == ("go:example.org/team/project",)
    mod.write_text('module "example.org/team/project"')
    assert declared_roots(tmp_path) == ("go:example.org/team/project",)
    mod.write_text("module ../other")
    assert not declared_roots(tmp_path)
    mod.rename(tmp_path / "other")
    mod.symlink_to(tmp_path / "other")
    assert not declared_roots(tmp_path)
