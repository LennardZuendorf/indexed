"""Facade v2 wiring + per-engine grouping (core-v2/2c).

- ``_engine_impl("2")`` resolves the real v2 services module.
- ``create --engine v2`` builds a v2 collection; ``search``/``status``/``inspect``
  on a detected-v2 collection route to v2 and coerce its field-keyed dicts into
  the shared ``CollectionStatus``/``CollectionInfo`` dataclasses.
- LIST-ALL / mixed ops handle a MIX of v1 and v2 collections: status/inspect
  concatenate per-engine, search merges the per-collection result dicts (R2).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, List

import pytest

from indexed.protocols import SourceConfig


# --- lightweight fakes (facade tests can't use the v2-dir conftest) ----------


def _doc(
    doc_id: str, chunks: List[str], modified: str = "2026-01-10T00:00:00+00:00"
) -> dict:
    return {
        "id": doc_id,
        "url": f"u/{doc_id}",
        "modifiedTime": modified,
        "text": " ".join(chunks),
        "chunks": [{"indexedData": c} for c in chunks],
    }


class _FakeConnector:
    def __init__(self, docs: List[dict]) -> None:
        outer = self

        class _R:
            def read_all_documents(self):
                yield from outer._docs

            def get_reader_details(self):
                return {"type": "localFiles", "basePath": "/corpus"}

        class _C:
            def convert(self, doc):
                return [doc]

        self._docs = docs
        self.reader = _R()
        self.converter = _C()


@contextmanager
def _mock_embed(embed_dim: int = 8) -> Iterator[None]:
    from unittest.mock import patch

    from llama_index.core.embeddings import MockEmbedding

    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=MockEmbedding(embed_dim=embed_dim),
    ):
        yield


def _cfg(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="/corpus")


def _facade_create_v2(cols: Path, name: str, docs: List[dict]) -> None:
    import indexed.core.engine as facade

    with _mock_embed():
        facade.create(
            [_cfg(name)],
            use_cache=False,
            connector_factory=lambda cfg: _FakeConnector(list(docs)),
            collections_path=str(cols),
        )


# --- wiring -------------------------------------------------------------------


def test_create_engine_two_builds_detectable_v2_collection(tmp_path: Path) -> None:
    from indexed.core.versioning import detect_engine_version

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin migration"])])

    assert (cols / "c1" / "manifest.json").is_file()
    assert detect_engine_version(cols / "c1") == "2"


def test_status_on_v2_collection_returns_dataclass_via_facade(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.engine import CollectionStatus

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["a", "b"]), _doc("d2", ["c"])])

    statuses = facade.status(collections_path=str(cols))
    assert len(statuses) == 1
    assert isinstance(statuses[0], CollectionStatus)
    assert statuses[0].name == "c1"
    assert statuses[0].number_of_chunks == 3


def test_inspect_on_v2_collection_returns_dataclass_via_facade(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.engine import CollectionInfo

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["a", "b"]), _doc("d2", ["c"])])

    infos = facade.inspect(collections_path=str(cols))
    assert len(infos) == 1
    assert isinstance(infos[0], CollectionInfo)
    assert infos[0].avg_chunks_per_doc == pytest.approx(1.5)


def test_search_on_v2_collection_routes_via_facade(tmp_path: Path) -> None:
    import indexed.core.engine as facade

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin migration"])])

    with _mock_embed():
        res = facade.search("penguin", configs=[_cfg("c1")], collections_path=str(cols))
    assert set(res.keys()) == {"c1"}
    assert "error" not in res["c1"]


def test_search_rerank_reaches_v2_and_overrides_disabled_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``facade.search(..., rerank=True)`` on a v2 collection overrides the
    default-disabled ``[core.v2.rerank]`` for that one call (core-v2-
    discoverability/2, R2) — proven end to end via the ``scoreKind: rerank``
    marker retrieval.py only sets once a rerank actually ran. ``_apply_rerank``
    is stubbed to identity so no real cross-encoder is loaded."""
    import indexed.core.engine as facade
    from indexed.core.v2 import retrieval

    monkeypatch.setattr(retrieval, "_apply_rerank", lambda nws, q, cfg: nws)

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin migration"])])

    with _mock_embed():
        res = facade.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            rerank=True,
        )
    assert res["c1"]["scoreKind"] == "rerank"


def test_update_on_v2_collection_routes_via_facade(tmp_path: Path) -> None:
    """The facade resolves the collection's engine from its manifest (R2) and
    routes ``update`` to the v2 incremental path — a new doc becomes searchable."""
    import json

    import indexed.core.engine as facade
    from indexed.protocols.connectors import ConnectorRun

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin migration antarctic"])])

    def _manifest_factory(manifest, storage_path):  # noqa: ANN001
        # Rebuild a ConnectorRun yielding the new doc (as the files connector's
        # from_manifest would for a changed corpus).
        class _R:
            def read_all_documents(self):
                yield _doc("d2", ["volcanic soil sulfur caldera"])

            def get_reader_details(self):
                return {"type": "localFiles", "basePath": "/corpus"}

        class _C:
            def convert(self, doc):
                return [doc]

        return ConnectorRun(_R(), _C(), [], None)

    with _mock_embed():
        facade.update(
            [_cfg("c1")], collections_path=str(cols), manifest_factory=_manifest_factory
        )

    manifest = json.loads((cols / "c1" / "manifest.json").read_text())
    assert manifest["numberOfDocuments"] == 2

    with _mock_embed():
        res = facade.search(
            "volcanic soil", configs=[_cfg("c1")], collections_path=str(cols)
        )
    assert {r["id"] for r in res["c1"]["results"]} == {"d1", "d2"}


def test_clear_on_v2_collection_via_facade(tmp_path: Path) -> None:
    import indexed.core.engine as facade

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin"])])
    assert (cols / "c1").is_dir()
    facade.clear(["c1"], collections_path=str(cols))
    assert not (cols / "c1").exists()


@pytest.mark.parametrize("ranking", ["dense", "hybrid"])
@pytest.mark.parametrize("mixed", [False, True])
def test_checkout_search_and_expand_lease(tmp_path, monkeypatch, ranking, mixed):
    from indexed.config import checkout_generations, developer
    from indexed.core import engine, runtime
    from indexed.core.errors import StaleReferenceError
    from indexed.protocols.developer import CheckoutContext
    from indexed.protocols.reference import reference_for_chunk

    base, physical = tmp_path / "cols", tmp_path / "generation"
    _facade_create_v2(base, "code", [_doc("old", ["wrong"])])
    if mixed:
        _facade_create_v2(base, "docs", [_doc("plain", ["ordinary"])])
    doc = _doc("file.py", ["needle"])
    doc["chunks"][0]["metadata"] = {"start_line": 0, "end_line": 4}
    _facade_create_v2(physical, "code", [doc])
    generation = "a" * 32
    leased = False

    @contextmanager
    def lease(workspace, collection, *, read_foreign=False):
        nonlocal leased
        assert workspace == tmp_path and read_foreign
        if collection.name == "docs":
            yield collection, None
            return
        assert collection == base / "code"
        leased = True
        try:
            yield (
                physical / "code",
                CheckoutContext(
                    "code",
                    "repo",
                    "wt",
                    "branch",
                    "head",
                    "src",
                    generation,
                    "active",
                    tmp_path,
                ),
            )
        finally:
            leased = False

    def links(ctx, directory, hits, **kwargs):
        assert (
            leased and ctx.generation == generation and directory == physical / "code"
        )
        assert hits == [("src/file.py", 1, 5)]
        return [[{"handle": "evidence"}]]

    monkeypatch.setattr(checkout_generations, "lease_checkout", lease)
    monkeypatch.setattr(
        developer,
        "get_developer_config",
        lambda: developer.DeveloperConfig(history=True),
    )
    monkeypatch.setattr(engine, "links_for_hits", links)
    monkeypatch.setattr(
        runtime, "runtime_model", lambda: pytest.fail("worker cannot resolve leases")
    )
    with _mock_embed():
        results = engine.search(
            "needle",
            collections_path=str(base),
            workspace=tmp_path,
            shared=True,
            include_matched_chunks=True,
            ranking=ranking,
        )
    assert not leased
    if mixed:
        assert "generation" not in results["docs"]
        assert results["docs"]["results"][0]["id"] == "plain"
    assert results["code"]["generation"] == generation
    result = results["code"]["results"][0]
    assert result["id"] == "file.py"
    assert result["matchedChunks"][0]["history"] == [{"handle": "evidence"}]
    ref = reference_for_chunk("code", "file.py", 0, "needle", generation=generation)
    assert ref
    payload = engine.expand(ref, collections_path=str(base), workspace=tmp_path)
    assert payload["reference"]["generation"] == generation
    generation = "b" * 32
    for stale in (ref, reference_for_chunk("code", "file.py", 0, "needle")):
        with pytest.raises(StaleReferenceError, match="generation"):
            engine.expand(stale, collections_path=str(base), workspace=tmp_path)
    assert not leased


def test_refresh_history_is_inspected_and_removed_with_the_collection(
    tmp_path: Path,
) -> None:
    import indexed.core.engine as facade
    from indexed.core import refresh_state

    cols = tmp_path / "cols"
    _facade_create_v2(cols, "c1", [_doc("d1", ["penguin"])])
    stamp = refresh_state.read_stamp(cols, "c1")
    assert stamp is not None
    now = datetime.now(timezone.utc) + timedelta(minutes=1)
    state = refresh_state.record_attempt(None, stamp.created_time, 3600, now)
    refresh_state.write_state(cols, "c1", state)

    (info,) = facade.inspect(collections_path=str(cols))
    assert info.refresh is not None
    assert info.refresh["consecutive_failures"] == 1

    facade.clear(["c1"], collections_path=str(cols))
    assert not refresh_state.state_path(cols, "c1").exists()


def test_supporting_passages_keep_the_acquired_checkout_during_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import subprocess

    from indexed.config.checkout_generations import (
        initialize_checkout,
        refresh_checkout,
    )
    from indexed.core import engine
    from indexed.core.errors import StaleReferenceError
    from indexed.core.v2 import retrieval
    from indexed.mcp.formatting import build_search_payload
    from indexed.protocols.reference import decode_reference

    repo = tmp_path / "repo"
    repo.mkdir()
    proc = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=Tests",
        "-c",
        "user.email=t@example.org",
    ]
    subprocess.run([*proc, "init", "-q"], check=True)
    (repo / "a.txt").write_text("track the source")
    subprocess.run([*proc, "add", "."], check=True)
    subprocess.run([*proc, "commit", "-qm", "seed"], check=True)
    base = tmp_path / "collections"
    _facade_create_v2(
        base, "code", [_doc("a.txt", ["logical lead", "logical support"])]
    )
    logical = base / "code"
    manifest_file = logical / "manifest.json"
    manifest = json.loads(manifest_file.read_text())
    manifest["reader"]["basePath"] = str(repo)
    manifest_file.write_text(json.dumps(manifest))

    def build(label: str):
        def generation(ctx, target, previous):
            _facade_create_v2(
                target.parent,
                target.name,
                [_doc("a.txt", ["needle", f"{label} support"])],
            )
            return {}

        return generation

    initialize_checkout(repo, logical, build("original"))
    select = retrieval.select_passages

    def publish_then_select(query, document, chunks):
        assert refresh_checkout(repo, logical, build("replacement"))
        monkeypatch.setattr(retrieval, "select_passages", select)
        return select(query, document, chunks)

    def search():
        with _mock_embed():
            return build_search_payload(
                engine.search(
                    "needle",
                    collections_path=str(base),
                    workspace=repo,
                    max_docs=1,
                    max_chunks=1,
                    evidence_mode="targeted",
                    include_matched_chunks=True,
                ),
                "needle",
                evidence_mode="targeted",
            )["documents"][0]

    monkeypatch.setattr(retrieval, "select_passages", publish_then_select)
    original = search()
    support = original["supporting_passages"][0]
    assert support["text"] == "original support"
    assert (
        decode_reference(original["hits"][0]["ref"]).generation
        == decode_reference(support["ref"]).generation
    )
    for ref in (original["hits"][0]["ref"], support["ref"]):
        with pytest.raises(StaleReferenceError, match="generation"):
            engine.expand(ref, collections_path=str(base), workspace=repo)
    replacement = search()["supporting_passages"][0]
    reopened = engine.expand(
        replacement["ref"],
        before=0,
        after=0,
        collections_path=str(base),
        workspace=repo,
    )
    assert reopened["chunks"][0]["text"] == replacement["text"] == "replacement support"
