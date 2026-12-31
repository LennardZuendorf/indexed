"""v2 incremental UPDATE path tests (core-v2/3 ``ingestion.update``).

All model-free via a MockEmbedding. The incrementality proof uses a RECORDING
embedding (``recording_embedding``) that captures every document chunk embedded,
so a test can assert EXACTLY the changed/new chunks were re-embedded and the
unchanged ones were not. Deletions, empty-body no-op, and build-aside
crash-safety (PR #86: an update failing mid-swap must leave the prior collection
fully searchable) are covered here too.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.core.errors import UnsafeDeletionError
from indexed.core.v2 import ingestion, retrieval
from indexed.protocols import SourceConfig

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
    mock_embedding,
    recording_embedding,
)


def _cfg(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="/corpus")


def _create(cols: Path, name: str, docs) -> None:
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [_cfg(name)],
            use_cache=False,
            connector_factory=make_connector_factory(docs),
            collections_path=str(cols),
        )


def _node_ids(cols: Path, name: str) -> set[str]:
    docstore = json.loads((cols / name / "storage" / "docstore.json").read_text())
    return set(docstore["docstore/data"].keys())


def _manifest(cols: Path, name: str) -> dict:
    return json.loads((cols / name / "manifest.json").read_text())


def test_update_reembeds_only_changed_and_new_docs(tmp_path: Path) -> None:
    """R5 core scenario: modified + added + unchanged docs → exactly the changed
    set is re-embedded, unchanged docs are SKIPPED, and their node ids are STABLE."""
    cols = tmp_path / "cols"
    _create(
        cols,
        "c1",
        [make_doc("alpha", ["alpha one", "alpha two"]), make_doc("beta", ["beta one"])],
    )
    ids_before = _node_ids(cols, "c1")

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [
                    make_doc("alpha", ["alpha one", "alpha two"]),  # UNCHANGED
                    make_doc("beta", ["beta one edited", "beta two added"]),  # CHANGED
                    make_doc("gamma", ["gamma one"]),  # NEW
                ]
            ),
        )

    # Only beta's two new chunks + gamma's one chunk were embedded — alpha (the
    # unchanged doc) was NOT re-embedded (proven: no "alpha" text in the record).
    assert len(embedded) == 3, embedded
    assert not any("alpha" in text for text in embedded), embedded
    assert any("beta one edited" in text for text in embedded)
    assert any("gamma one" in text for text in embedded)

    # Unchanged doc's node ids are byte-stable across the update (present both
    # before and after — alpha was never deleted/reinserted).
    ids_after = _node_ids(cols, "c1")
    assert {"alpha::chunk_0", "alpha::chunk_1"} <= ids_before
    assert {"alpha::chunk_0", "alpha::chunk_1"} <= ids_after
    assert ids_after == {
        "alpha::chunk_0",
        "alpha::chunk_1",
        "beta::chunk_0",
        "beta::chunk_1",
        "gamma::chunk_0",
    }

    manifest = _manifest(cols, "c1")
    assert manifest["numberOfDocuments"] == 3
    assert manifest["numberOfChunks"] == 5
    assert manifest["createdTime"]  # preserved from create


def test_update_no_op_when_nothing_changed_does_not_reembed(tmp_path: Path) -> None:
    """Re-supplying identical docs re-embeds nothing (all hashes match → skip)."""
    from indexed.utils import bootstrap_logging, subscribe_status, unsubscribe_status

    cols = tmp_path / "cols"
    docs = [make_doc("alpha", ["alpha one"]), make_doc("beta", ["beta one"])]
    _create(cols, "c1", docs)

    messages: list[str] = []
    bootstrap_logging("WARNING")
    token = subscribe_status(messages.append)
    try:
        with recording_embedding(embed_dim=8) as embedded:
            ingestion.update(
                [_cfg("c1")],
                collections_path=str(cols),
                manifest_factory=make_update_manifest_factory(
                    [make_doc("alpha", ["alpha one"]), make_doc("beta", ["beta one"])]
                ),
            )
    finally:
        unsubscribe_status(token)
    assert messages == ["Collection content unchanged"]
    assert embedded == [], "identical docs must not be re-embedded"


def _storage_stamp(cols: Path, name: str) -> dict[str, tuple[int, bytes]]:
    files = sorted((cols / name / "storage").glob("*.json"))
    assert files
    return {f.name: (f.stat().st_ino, f.read_bytes()) for f in files}


@pytest.mark.parametrize("chunks", [["alpha one"], []], ids=["chunks", "no-chunks"])
def test_unchanged_documents_do_not_rewrite_storage(
    tmp_path: Path, chunks: list[str]
) -> None:
    """Jira/Confluence overlap re-returns documents: only the manifest is written."""
    cols = tmp_path / "cols"
    docs = [make_doc("alpha", chunks), make_doc("beta", ["beta one"])]
    _create(cols, "c1", docs)
    storage_before = _storage_stamp(cols, "c1")
    before = _manifest(cols, "c1")
    called: list[int] = []
    later = "2026-02-01T00:00:00+00:00"

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [make_doc("alpha", chunks, modified_time=later)],
                post_run=lambda: called.append(1),
            ),
        )

    after = _manifest(cols, "c1")
    assert embedded == []
    assert _storage_stamp(cols, "c1") == storage_before
    assert after["updatedTime"] != before["updatedTime"]
    assert after["lastModifiedDocumentTime"] == later
    assert after["numberOfDocuments"] == before["numberOfDocuments"]
    assert after["numberOfChunks"] == before["numberOfChunks"]
    assert called == [1]


def test_update_new_document_without_chunks_is_recorded_once(tmp_path: Path) -> None:
    """A new empty document stores its hash, so the next update can skip it."""
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("beta", ["beta one"])])

    def _update() -> None:
        with mock_embedding(embed_dim=8):
            ingestion.update(
                [_cfg("c1")],
                collections_path=str(cols),
                manifest_factory=make_update_manifest_factory([make_doc("empty", [])]),
            )

    first = _storage_stamp(cols, "c1")
    _update()
    second = _storage_stamp(cols, "c1")
    assert second != first
    _update()
    assert _storage_stamp(cols, "c1") == second


def test_update_honors_deletions_making_doc_unfindable(tmp_path: Path) -> None:
    """``ConnectorRun.deletions`` → ``delete_ref_doc``: the doc + nodes are gone
    and the document is no longer returned by search."""
    cols = tmp_path / "cols"
    _create(
        cols,
        "c1",
        [
            make_doc("keep", ["penguin migration antarctic"]),
            make_doc("drop", ["kubernetes autoscaler crash loop"]),
        ],
    )

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory([], deletions=["drop"]),
        )
    assert embedded == [], "a deletion-only update embeds nothing"

    ids = _node_ids(cols, "c1")
    assert ids == {"keep::chunk_0"}
    assert not any(nid.startswith("drop::") for nid in ids)

    manifest = _manifest(cols, "c1")
    assert manifest["numberOfDocuments"] == 1
    assert manifest["numberOfChunks"] == 1

    with mock_embedding(embed_dim=8):
        results = retrieval.search(
            "kubernetes autoscaler",
            configs=[_cfg("c1")],
            collections_path=str(cols),
        )
    found_ids = {r["id"] for r in results["c1"]["results"]}
    assert "drop" not in found_ids, "deleted doc must be unfindable"


def test_update_changed_doc_deletes_stale_chunks(tmp_path: Path) -> None:
    """A changed doc that SHRINKS (2 chunks → 1) drops the removed chunk's node."""
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("d", ["first chunk", "second chunk"])])
    assert _node_ids(cols, "c1") == {"d::chunk_0", "d::chunk_1"}

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [make_doc("d", ["only one chunk now"])]
            ),
        )
    assert len(embedded) == 1, embedded
    assert _node_ids(cols, "c1") == {"d::chunk_0"}
    assert _manifest(cols, "c1")["numberOfChunks"] == 1


def test_update_empty_body_is_timestamp_bump_not_crash(tmp_path: Path) -> None:
    """No new docs and no deletions → timestamp-only manifest bump (v1 invariant).

    Nothing is embedded, counts are unchanged, and no staging dir is left behind.
    """
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("d", ["only chunk"])])
    before = _manifest(cols, "c1")

    called = {"post": 0}

    def _post() -> None:
        called["post"] += 1

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory([], post_run=_post),
        )
    assert embedded == []

    after = _manifest(cols, "c1")
    assert after["updatedTime"] != before["updatedTime"], "updatedTime bumped"
    assert after["numberOfDocuments"] == before["numberOfDocuments"]
    assert after["numberOfChunks"] == before["numberOfChunks"]
    assert after["createdTime"] == before["createdTime"]
    assert called["post"] == 1, "post_run runs on the no-op path too (v1 parity)"
    assert not any(".tmp-" in p.name for p in cols.iterdir())


def test_update_calls_post_run_after_swap(tmp_path: Path) -> None:
    """The connector's ``post_run`` (files: persist change-tracker state) runs
    only after a successful update, and the final collection is already present."""
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("d", ["one"])])

    seen = {}

    def _post() -> None:
        # By the time post_run runs, the swap is done: the live collection has
        # the updated content on disk.
        seen["chunks"] = _manifest(cols, "c1")["numberOfChunks"]

    with mock_embedding(embed_dim=8):
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [make_doc("d", ["one"]), make_doc("e", ["two"])], post_run=_post
            ),
        )
    assert seen["chunks"] == 2


def test_update_missing_collection_raises_typed_error(tmp_path: Path) -> None:
    from indexed.core.errors import CoreV2Error

    cols = tmp_path / "cols"
    cols.mkdir(parents=True)
    with pytest.raises(CoreV2Error, match="does not exist"):
        ingestion.update(
            [_cfg("ghost")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory([make_doc("d", ["x"])]),
        )


def test_update_failure_mid_swap_leaves_prior_collection_searchable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #86 regression: an update that fails DURING the atomic swap must never
    damage the prior collection — it stays byte-identical AND fully searchable
    (build-aside: the live dir is only read until the swap)."""
    cols = tmp_path / "cols"
    _create(
        cols,
        "c1",
        [make_doc("keep", ["penguin migration antarctic coastline survey"])],
    )
    manifest_before = (cols / "c1" / "manifest.json").read_bytes()
    docstore_before = (cols / "c1" / "storage" / "docstore.json").read_bytes()

    def _boom(staging, dest):  # noqa: ANN001
        raise RuntimeError("swap boom")

    monkeypatch.setattr("indexed.core.v2.persist.replace_dir", _boom)

    with pytest.raises(RuntimeError, match="swap boom"):
        with mock_embedding(embed_dim=8):
            ingestion.update(
                [_cfg("c1")],
                collections_path=str(cols),
                manifest_factory=make_update_manifest_factory(
                    [make_doc("new", ["volcanic soil sulfur caldera"])]
                ),
            )

    # The prior collection's files are byte-identical (never mutated in place).
    assert (cols / "c1" / "manifest.json").read_bytes() == manifest_before
    assert (cols / "c1" / "storage" / "docstore.json").read_bytes() == docstore_before

    # A graceful swap failure (Exception) removes the staging dir before
    # re-raising — no leaked ``.tmp-`` dir (item 6).
    assert not any(".tmp-" in p.name for p in cols.iterdir())

    # And it is still fully searchable — the original doc is returned; the
    # would-be new doc was never swapped in.
    with mock_embedding(embed_dim=8):
        results = retrieval.search(
            "penguin migration antarctic",
            configs=[_cfg("c1")],
            collections_path=str(cols),
        )
    found = {r["id"] for r in results["c1"]["results"]}
    assert found == {"keep"}, found


def _prefixed_doc(doc_id: str, content: str) -> dict:
    """A files-shaped doc: chunk text carries its absolute path, metadata names it."""
    path = f"/deep/corpus/{doc_id}.txt"
    return {
        "id": doc_id,
        "url": f"file://{path}",
        "modifiedTime": "2026-01-10T00:00:00+00:00",
        "text": content,
        "chunks": [
            {"indexedData": f"{path}\n{content}", "metadata": {"file_path": path}}
        ],
    }


def test_update_embeds_content_not_the_path_prefixed_node_text(tmp_path: Path) -> None:
    """The incremental path must match create: content-only vectors, payload intact.

    ``node.text`` (and therefore the stored chunk) keeps the source path, but a
    changed document re-embedded by ``update`` must send only the content to the
    model — otherwise every later update reintroduces the path dilution (#403).
    """
    cols = tmp_path / "cols"
    _create(cols, "c1", [_prefixed_doc("alpha", "alpha one")])

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [_prefixed_doc("alpha", "alpha one edited")]
            ),
        )

    assert embedded == ["alpha one edited"], embedded

    # The persisted payload still says where the hit sits.
    docstore = json.loads((cols / "c1" / "storage" / "docstore.json").read_text())
    stored = docstore["docstore/data"]["alpha::chunk_0"]["__data__"]["text"]
    assert stored == "/deep/corpus/alpha.txt\nalpha one edited"


def test_snapshot_deletes_documents_not_yielded(tmp_path: Path) -> None:
    """A snapshot run is the whole source: a stored doc it did not yield is gone."""
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("keep", ["one"]), make_doc("drop", ["two"])])

    with recording_embedding(embed_dim=8) as embedded:
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(
                [make_doc("keep", ["one"])], snapshot=True
            ),
        )

    assert embedded == []
    assert _node_ids(cols, "c1") == {"keep::chunk_0"}
    manifest = _manifest(cols, "c1")
    assert manifest["numberOfDocuments"] == 1
    assert manifest["numberOfChunks"] == 1


def test_snapshot_with_no_documents_refuses_to_empty_the_collection(
    tmp_path: Path,
) -> None:
    """A read that returns nothing is a suspect read, not proof the source is empty.

    A snapshot read is the whole source, so a run that goes wrong (a narrowed
    window, a token that lost a scope, a channel list that resolved to nothing)
    proves "absence" for every stored document at once. #525: that emptied a
    collection with no refusal and no confirmation.
    """
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("a", ["one"]), make_doc("b", ["two"])])
    empty = make_update_manifest_factory([], snapshot=True)

    with mock_embedding(embed_dim=8):
        with pytest.raises(
            UnsafeDeletionError, match="the source returned no documents"
        ):
            ingestion.update(
                [_cfg("c1")], collections_path=str(cols), manifest_factory=empty
            )

        # Refused means untouched, not half-applied.
        assert _node_ids(cols, "c1") == {"a::chunk_0", "b::chunk_0"}
        assert _manifest(cols, "c1")["numberOfDocuments"] == 2

        # The flag is the decision: emptied, and a second run over the emptied
        # collection must load and stay empty rather than refuse.
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=empty,
            allow_deletions=True,
        )
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=empty,
            allow_deletions=True,
        )
        results = retrieval.search(
            "one", configs=[_cfg("c1")], collections_path=str(cols)
        )

    assert _node_ids(cols, "c1") == set()
    manifest = _manifest(cols, "c1")
    assert manifest["numberOfDocuments"] == 0
    assert manifest["numberOfChunks"] == 0
    assert results["c1"]["results"] == []


def test_snapshot_refuses_to_delete_more_than_half_a_guarded_collection(
    tmp_path: Path,
) -> None:
    """The share the syncing guard refuses is the share a snapshot refuses too.

    A snapshot read confirms nothing with the source, so it is the weaker
    evidence: 11 of 20 documents vanishing at once gets the same refusal a
    partial-sync listing would. Exactly half still passes — the threshold is the
    existing ``_GUARDED_DOCUMENTS`` share rule, not a new policy.
    """
    cols = tmp_path / "cols"
    docs = [make_doc(f"d{i:02}", [f"text {i}"]) for i in range(20)]
    _create(cols, "c1", docs)

    with mock_embedding(embed_dim=8):
        with pytest.raises(
            UnsafeDeletionError, match="11 of 20 documents would be deleted"
        ):
            ingestion.update(
                [_cfg("c1")],
                collections_path=str(cols),
                manifest_factory=make_update_manifest_factory(docs[:9], snapshot=True),
            )

        assert len(_node_ids(cols, "c1")) == 20
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(docs[10:], snapshot=True),
        )

    assert len(_node_ids(cols, "c1")) == 10


def test_snapshot_read_failure_removes_nothing(tmp_path: Path) -> None:
    """A partial read proves no absence: nothing is deleted or rewritten."""
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("a", ["one"]), make_doc("b", ["two"])])
    manifest_before = (cols / "c1" / "manifest.json").read_bytes()
    docstore_before = (cols / "c1" / "storage" / "docstore.json").read_bytes()
    posted: list[bool] = []

    with pytest.raises(RuntimeError, match="read boom"):
        with mock_embedding(embed_dim=8):
            ingestion.update(
                [_cfg("c1")],
                collections_path=str(cols),
                manifest_factory=make_update_manifest_factory(
                    [make_doc("a", ["one"]), make_doc("b", ["two"])],
                    snapshot=True,
                    fail_after=1,
                    post_run=lambda: posted.append(True),
                ),
            )

    assert (cols / "c1" / "manifest.json").read_bytes() == manifest_before
    assert (cols / "c1" / "storage" / "docstore.json").read_bytes() == docstore_before
    assert posted == []


def test_without_snapshot_missing_documents_stay(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _create(cols, "c1", [make_doc("a", ["one"]), make_doc("b", ["two"])])

    with mock_embedding(embed_dim=8):
        ingestion.update(
            [_cfg("c1")],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory([make_doc("a", ["one"])]),
        )

    assert _node_ids(cols, "c1") == {"a::chunk_0", "b::chunk_0"}
