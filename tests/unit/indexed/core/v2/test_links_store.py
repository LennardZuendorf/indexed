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
