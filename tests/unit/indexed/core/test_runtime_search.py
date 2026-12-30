"""Contract of the shared search worker, independent of the socket transport."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from indexed.core import _runtime_wire, runtime_search, runtime_transport
from indexed.core.v2 import ingestion, services
from indexed.core.v2.config_models import CoreV2RankingConfig
from indexed.protocols import SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    mock_embedding,
)

pytestmark = pytest.mark.unit
MODEL = "all-MiniLM-L6-v2"


@pytest.fixture
def store(tmp_path):
    cfg = SourceConfig(name="docs", type="localFiles", base_url_or_path="/private/path")
    with mock_embedding():
        ingestion.create(
            [cfg],
            use_cache=False,
            collections_path=str(tmp_path),
            connector_factory=make_connector_factory([make_doc("id", ["one", "two"])]),
        )
        yield cfg


@pytest.mark.parametrize("mode", ["dense", "hybrid"])
def test_scoped_round_trip(tmp_path: Path, store, monkeypatch, mode: str):
    from llama_index.core.embeddings import MockEmbedding

    monkeypatch.setattr(
        runtime_search,
        "_encoder",
        lambda model: MockEmbedding(embed_dim=8, model_name=model),
    )

    def request(root, model, payload, descriptors):
        assert str(root) == payload["root"] == str(tmp_path)
        assert payload["names"] == ["docs"]
        assert payload["ranking"] == mode
        assert payload["max_chunks"] == 3
        assert "/private/path" not in json.dumps(payload)
        assert (
            runtime_search.execute(tmp_path / "other", model, payload, descriptors)
            is None
        )
        for change in (
            {"names": []},
            {"names": ["../docs"]},
            {"extra": True},
            {"version": 2},
        ):
            assert (
                runtime_search.execute(root, model, payload | change, descriptors)
                is None
            )
        assert runtime_search.execute(root, model, payload, []) is None
        assert runtime_search.execute(root, model, payload, descriptors[::-1]) is None
        with (root / "docs" / "manifest.json").open("ab") as write_only:
            assert (
                runtime_search.execute(
                    root, model, payload, [write_only.fileno(), *descriptors[1:]]
                )
                is None
            )
        result = runtime_search.execute(
            root, model, json.loads(json.dumps(payload)), descriptors
        )
        return json.loads(json.dumps(result))

    monkeypatch.setattr(runtime_transport, "request", request)
    opts: dict[str, Any] = dict(
        configs=[store],
        max_docs=1,
        ranking=mode,
        include_matched_chunks=True,
        include_all_chunks=True,
        include_full_text=True,
        collections_path=str(tmp_path),
    )
    direct = services.search("one", **opts)
    assert direct["docs"]["results"]
    assert runtime_search.try_search(tmp_path, MODEL, "one", **opts) == direct


def test_scope_and_defaults_are_per_request(tmp_path: Path, store, monkeypatch):
    from llama_index.core.embeddings import MockEmbedding

    monkeypatch.setattr(
        runtime_search,
        "_encoder",
        lambda model: MockEmbedding(embed_dim=8, model_name=model),
    )
    monkeypatch.setattr(runtime_transport, "request", runtime_search.execute)
    other = tmp_path / "other"
    ingestion.create(
        [store],
        use_cache=False,
        collections_path=str(other),
        connector_factory=make_connector_factory([make_doc("other-id", ["one"])]),
    )
    for root, mode, doc in (
        (tmp_path, "dense", "id"),
        (other, "hybrid", "other-id"),
        (tmp_path, "hybrid", "id"),
    ):
        monkeypatch.setattr(
            runtime_search,
            "resolve_ranking_config",
            lambda: CoreV2RankingConfig(mode=mode),
        )
        result = runtime_search.try_search(root, MODEL, "one", configs=[store])
        assert result is not None
        assert result["docs"]["results"][0]["id"] == doc
        assert result["docs"]["scoreKind"] == (
            "hybrid" if mode == "hybrid" else "cosine"
        )


def test_ineligible_requests_stay_local(tmp_path: Path, store, monkeypatch):
    monkeypatch.setattr(
        runtime_transport, "request", lambda *args: pytest.fail("unexpected IPC")
    )
    for opts in (
        {"rerank": True},
        {"prerank": True},
        {"evidence_mode": "targeted"},
        {"git_provenance": True},
        {"changed_since": "HEAD"},
        {"git_line_blame": True},
        {"git_rerank": object()},
        {"configs": []},
    ):
        assert (
            runtime_search.try_search(
                tmp_path, MODEL, "one", **({"configs": [store]} | opts)
            )
            is None
        )
    assert (
        runtime_search.try_search(tmp_path, "other-model", "one", configs=[store])
        is None
    )
    path = tmp_path / "docs" / "storage" / "docstore.json"
    real = path.rename(tmp_path / "other")
    path.symlink_to(real)
    assert runtime_search.try_search(tmp_path, MODEL, "one", configs=[store]) is None


def test_cache_only_warmup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    snapshot = (
        tmp_path / f"models--sentence-transformers--{MODEL}" / "snapshots" / "rev"
    )
    graph = snapshot / "onnx/model.onnx"
    graph.parent.mkdir(parents=True)
    with patch("indexed.core.v2.embedding.local.fetch_onnx_export") as fetch:
        assert runtime_search.identity(MODEL) is None
        assert not runtime_search.warm(MODEL)
        graph.write_bytes(b"broken")
        assert runtime_search.identity(MODEL) is None
        (snapshot / "model.safetensors").touch()
        (snapshot / "tokenizer.json").touch()
        first = runtime_search.identity(MODEL)
        assert first and first == runtime_search.identity(
            f"sentence-transformers/{MODEL}"
        )
        graph.write_bytes(b"replacement")
        assert runtime_search.identity(MODEL) != first
        assert not runtime_search.warm(MODEL)
        fetch.assert_not_called()


def test_snapshot_is_loaded_once_without_acquisition(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    snapshot = (
        tmp_path / f"models--sentence-transformers--{MODEL}" / "snapshots" / "rev"
    )
    (snapshot / "onnx").mkdir(parents=True)
    for file in ("model.safetensors", "onnx/model.onnx", "tokenizer.json"):
        (snapshot / file).touch()
    runtime_search._encoder.cache_clear()
    try:
        with (
            patch(
                "indexed.utils.onnx_embedding.pipeline_check", return_value=(True, "")
            ),
            patch("indexed.core.v2.embedding.onnx.OnnxSnapshotEmbedding") as build,
            patch("indexed.core.v2.embedding.local.fetch_onnx_export") as fetch,
        ):
            assert runtime_search.warm(MODEL)
            assert runtime_search.warm(f"sentence-transformers/{MODEL}")
            build.assert_called_once_with(snapshot, f"sentence-transformers/{MODEL}")
            fetch.assert_not_called()
    finally:
        runtime_search._encoder.cache_clear()


@pytest.mark.skipif(not hasattr(socket, "send_fds"), reason="Unix descriptor passing")
def test_descriptor_wire_closes_on_success_and_failure(tmp_path):
    path = tmp_path / "file"
    path.write_text("test")
    left, right = socket.socketpair()
    with left, right, path.open("rb") as stream:
        _runtime_wire.send_descriptors(left, [stream.fileno()])
        with _runtime_wire.receive_descriptors(right) as descriptors:
            (fd,) = descriptors
            assert os.pread(fd, 4, 0) == b"test"
            assert not os.get_inheritable(fd)
        with pytest.raises(OSError):
            os.fstat(fd)
        socket.send_fds(left, [b"?"], [stream.fileno()])
        with pytest.raises(ValueError), _runtime_wire.receive_descriptors(right):
            pytest.fail("malformed frame accepted")


def test_replacement_during_request_discards_result(tmp_path, store, monkeypatch):
    from indexed.core.v2 import retrieval

    captured = []

    def dispatch(root, model, payload, descriptors):
        captured.extend(descriptors)
        return runtime_search.execute(root, model, payload, descriptors)

    def replace(*args):
        path = tmp_path / "docs" / "storage" / "docstore.json"
        new = tmp_path / "new"
        new.write_bytes(path.read_bytes())
        new.replace(path)
        return {"docs": {"results": []}}

    monkeypatch.setattr(runtime_transport, "request", dispatch)
    monkeypatch.setattr(runtime_search, "_encoder", lambda model: object())
    monkeypatch.setattr(retrieval, "search_resolved", replace)
    assert runtime_search.try_search(tmp_path, MODEL, "one", configs=[store]) is None
    assert len(captured) == 3
    for fd in captured:
        with pytest.raises(OSError):
            os.fstat(fd)
