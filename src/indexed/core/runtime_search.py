"""Narrow, read-only contract between a search caller and its local worker."""

from __future__ import annotations

import hashlib
import os
import stat
from contextlib import ExitStack
from functools import lru_cache
from itertools import islice
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from indexed.core import runtime_transport
from indexed.core._runtime_wire import MAX_DESCRIPTORS
from indexed.core.collection_guard import validate_collection_name
from indexed.core.errors import CoreV2Error
from indexed.core.model_cache import _model_repo_id, _select_cached_snapshot
from indexed.core.v2._common import (
    resolve_ranking_config,
    resolve_rerank_config,
    resolve_search_config,
)
from indexed.core.v2.manifest import V2Manifest
from indexed.utils.publish_lock import reading

_FILES_PER_COLLECTION = 3


class _Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    version: Literal[1]
    root: str
    names: list[str] = Field(
        min_length=1, max_length=MAX_DESCRIPTORS // _FILES_PER_COLLECTION
    )
    query: str = Field(min_length=1)
    ranking: Literal["dense", "hybrid"]
    max_docs: int = Field(ge=1)
    max_chunks: int = Field(ge=1)
    score_threshold: float | None
    include_full_text: bool
    include_all_chunks: bool
    include_matched_chunks: bool


def identity(model: str) -> str | None:
    """Distinguish snapshot switches and in-place repairs without importing ML."""
    try:
        snapshot = _select_cached_snapshot(model)
        if snapshot is None or not all(
            (snapshot / file).is_file()
            for file in ("onnx/model.onnx", "tokenizer.json")
        ):
            return None
        stamps = []
        for path in sorted(snapshot.rglob("*")):
            stat = path.stat()
            stamps.append(
                (
                    path.relative_to(snapshot),
                    stat.st_ino,
                    stat.st_mtime_ns,
                    stat.st_size,
                )
            )
        return hashlib.sha256(repr((snapshot.resolve(), stamps)).encode()).hexdigest()
    except OSError, ValueError, RuntimeError:
        return None


@lru_cache(maxsize=1)
def _encoder(model: str) -> Any:
    """The worker is pinned to one snapshot and can never acquire or repair it."""
    from indexed.core.v2.embedding.onnx import OnnxSnapshotEmbedding
    from indexed.utils.onnx_embedding import pipeline_check

    snapshot = _select_cached_snapshot(model)
    if snapshot is None or not pipeline_check(snapshot)[0]:
        raise ValueError("No compatible local embedding snapshot")
    return OnnxSnapshotEmbedding(snapshot, model)


def warm(model: str) -> bool:
    """Prepare the local backend before accepting work."""
    if identity(model) is None:
        return False
    try:
        _encoder(_model_repo_id(model))
    except Exception:
        # A broken local graph needs the normal caller's acquisition policy.
        return False
    return True


def _paths(root: Path, search: _Search) -> list[Path]:
    """The same file order on both sides binds each open descriptor to a path."""
    if not root.is_absolute() or str(root) != search.root or not search.query.strip():
        raise ValueError("Invalid runtime scope")
    if root.resolve(strict=True) != root:
        raise ValueError("Runtime root changed")
    files = []
    for name in search.names:
        validate_collection_name(name)
        directory = root / name
        storage = directory / "storage"
        if directory.is_symlink() or storage.is_symlink():
            raise ValueError("Indirect runtime collection")
        files.extend(
            (
                directory / "manifest.json",
                storage / "docstore.json",
                storage / "default__vector_store.json",
            )
        )
    return files


def _matches_model(path: Path, model: str) -> bool:
    manifest = V2Manifest.model_validate_json(path.read_bytes())
    embedding = manifest.engine.embedding
    return (
        "version" in manifest.model_fields_set
        and manifest.collection_name == path.parent.name
        and embedding.provider == "local"
        and manifest.engine.vector_store == "simple"
        and _model_repo_id(embedding.model) == _model_repo_id(model)
    )


def _generation(
    root: Path, search: _Search, descriptors: list[int]
) -> list[tuple[int, int]] | None:
    """Reject stale file handles and handles without actual permission to read.

    No publication lock: a swap under way also ends in ``None``, and the caller then
    searches for itself.
    """
    try:
        stamps = []
        for path, fd in zip(_paths(root, search), descriptors, strict=True):
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(
                info, path.lstat()
            ):
                return None
            # Reject write-only and O_PATH handles without moving the caller's offset.
            os.pread(fd, 1, 0)
            stamps.append((info.st_ctime_ns, info.st_size))
        return stamps
    except OSError, ValueError, CoreV2Error, RuntimeError:
        return None


def try_search(
    root: Path, model: str, query: str, **kwargs: Any
) -> dict[str, Any] | None:
    """Return None when this search must run under the caller's own policy."""
    if kwargs.get("changed_since") is not None or any(
        kwargs.get(key) for key in ("git_provenance", "git_line_blame", "git_rerank")
    ):
        return None
    rerank = kwargs.get("rerank")
    enabled = resolve_rerank_config().enabled
    if rerank or (rerank is None and enabled):
        return None
    settings = resolve_search_config()
    prerank = kwargs.get("prerank")
    evidence_mode = kwargs.get("evidence_mode") or settings.evidence_mode
    if (
        settings.prerank if prerank is None else prerank
    ) or evidence_mode == "targeted":
        return None
    max_docs = kwargs.get("max_docs")
    if max_docs is None:
        max_docs = settings.max_docs
    max_chunks = kwargs.get("max_chunks")
    ranking = kwargs.get("ranking")
    default_mode = resolve_ranking_config().mode
    with ExitStack() as opened:
        try:
            if root.is_symlink() or not hasattr(os, "pread"):
                return None
            root = root.resolve(strict=True)
            search = _Search(
                version=1,
                root=str(root),
                names=[
                    getattr(cfg, "name", cfg) for cfg in kwargs.get("configs") or []
                ],
                query=query,
                ranking=ranking if ranking is not None else default_mode,
                max_docs=max_docs,
                max_chunks=max_chunks if max_chunks is not None else max_docs * 3,
                score_threshold=kwargs.get("score_threshold"),
                include_full_text=kwargs.get("include_full_text", False),
                include_all_chunks=kwargs.get("include_all_chunks", False),
                include_matched_chunks=kwargs.get("include_matched_chunks", False),
            )
            descriptors = []
            paths = iter(_paths(root, search))
            for name in search.names:
                # Released before the request: the worker locks for itself, and waiting
                # for it with a hold would deadlock behind a waiting publisher.
                with reading(root / name):
                    for path in islice(paths, _FILES_PER_COLLECTION):
                        if not stat.S_ISREG(path.lstat().st_mode):
                            return None
                        stream = opened.enter_context(path.open("rb"))
                        descriptors.append(stream.fileno())
                        if path.name == "manifest.json" and not _matches_model(
                            path, model
                        ):
                            return None
        except OSError, ValueError, CoreV2Error, RuntimeError:
            return None
        return runtime_transport.request(root, model, search.model_dump(), descriptors)


def execute(
    root: Path, model: str, payload: dict[str, Any], descriptors: list[int]
) -> dict[str, Any] | None:
    """Execute the same ranking code without reading config or discovering scope."""
    from indexed.core.v2 import retrieval, services
    from indexed.core.v2.config_models import CoreV2RerankConfig

    try:
        search = _Search.model_validate(payload)
    except ValidationError:
        return None
    before = _generation(root, search, descriptors)
    if before is None:
        return None
    try:
        if not all(
            _matches_model(root / name / "manifest.json", model)
            for name in search.names
        ):
            return None
    except OSError, ValueError:
        return None
    with services._wrap("search"):
        options = retrieval._SearchOptions(
            max_docs=search.max_docs,
            max_chunks=search.max_chunks,
            score_threshold=search.score_threshold,
            include_full_text=search.include_full_text,
            include_all_chunks=search.include_all_chunks,
            include_matched_chunks=search.include_matched_chunks,
            query_vectors=retrieval._QueryVectors(
                search.query, encoder=_encoder(_model_repo_id(model))
            ),
            rerank_cfg=CoreV2RerankConfig(enabled=False),
            changed_since=None,
            git_provenance=False,
            git_line_blame=False,
            git_rerank=None,
        )
        result = retrieval.search_resolved(
            root, search.names, search.query, search.ranking, options
        )
    return result if before == _generation(root, search, descriptors) else None
