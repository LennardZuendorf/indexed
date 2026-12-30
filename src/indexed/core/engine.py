"""The app-facing facade for v2 operations and legacy collection metadata."""

from __future__ import annotations

import json
import os
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Generator
from typing import Any, Dict, List, Optional

from loguru import logger

from indexed.config.collection_names import is_valid_collection_name, stored_names
from indexed.config.errors import ConfigurationError
from indexed.core import refresh_state
from indexed.core.collection_guard import (
    MIGRATION_FIELD,
    assert_live_scope,
    assert_no_migration_artifacts,
    collection_guard,
    path_exists,
    validate_collection_name,
)
from indexed.core.collection_models import CollectionInfo, CollectionStatus
from indexed.core.errors import (
    CollectionRecoveryError,
    CoreV2Error,
    EmptyQueryError,
    InvalidReferenceError,
    LegacyCollectionError,
    StaleReferenceError,
    UnknownEngineVersionError,
)
from indexed.core.expand import build_expand_payload
from indexed.protocols.results import EvidenceMode
from indexed.core.runtime import runtime_status, start_runtime, stop_runtime
from indexed.core.history import (
    build_history,
    links_for_hits,
    open_history,
    search_history,
)
from indexed.core.links_html import edge_label, render_html
from indexed.core.link_scope import (
    UNREADABLE,
    LinkScope,
    open_link_stores,
    parse_node_input,
)
from indexed.core.navigation import navigate
from indexed.core.neighbourhood import neighbourhood, query_links
from indexed.core.proof_text import proof_summary
from indexed.core.trail import trail
from indexed.protocols.developer import CheckoutContext
from indexed.core.versioning import detect_engine_version, read_collection_manifest
from indexed.protocols.models import PhasedProgressCallback, SourceConfig
from indexed.protocols.reference import decode_reference
from indexed.utils import freshness
from indexed.utils.publish_lock import publishing, reading

__all__ = [
    "CollectionInfo",
    "CollectionStatus",
    "PhasedProgressCallback",
    "SourceConfig",
    "build_history",
    "changed_reader",
    "checkout_source",
    "links_for_hits",
    "open_history",
    "search_history",
    "navigate",
    "publish_new",
    "LinkScope",
    "UNREADABLE",
    "open_link_stores",
    "parse_node_input",
    "neighbourhood",
    "query_links",
    "render_html",
    "edge_label",
    "link_collection_names",
    "proof_summary",
    "trail",
    "validate_collection_name",
    "initialize_logical_storage",
    "clear",
    "collection_exists",
    "create",
    "expand",
    "has_sync_state",
    "inspect",
    "runtime_status",
    "search",
    "source_reader",
    "start_runtime",
    "status",
    "stop_runtime",
    "update",
]


def _validate_engine(engine: str | None) -> None:
    if engine is None or engine in {"2", "v2"}:
        return
    if engine in {"1", "v1"}:
        raise ConfigurationError(
            "Engine v1 is retired. Use v2, and build a v1 collection again with "
            "`indexed index create`."
        )
    raise ConfigurationError(f"Unknown engine {engine!r}; use v2.")


def _collections_base(collections_path: str | None) -> Path:
    from indexed.core.v2._common import collections_base

    return collections_base(collections_path)


def _preserved(base: Path, names: Optional[List[str]] = None) -> Dict[str, str]:
    """Collections whose data sits under ``.recovery/``, and why (durable).

    Read back from the marker ``core.recovery`` writes beside the preserved
    data, because the quarantining pass is one-shot: after the move nothing is
    left to detect, so a marker is the only thing that keeps a read from
    reporting a bare "not found" for data that is still on disk.
    """
    try:
        from indexed.core.recovery import quarantine_reasons

        reasons = quarantine_reasons(base)
    except Exception as exc:  # housekeeping must never mask the real operation
        logger.warning(f"collection recovery: unreadable quarantine markers: {exc}")
        return {}
    if names is None:
        return reasons
    wanted = set(names)
    return {name: reason for name, reason in reasons.items() if name in wanted}


def _recover(
    base: Path,
    names: Optional[List[str]] = None,
    *,
    strict: bool = False,
) -> None:
    """Resolve generations stranded by an interrupted swap, before listing/opening.

    ``core.recovery`` restores a complete collection whose canonical directory a
    crashed ``replace_dir`` left missing (both generations sit in ``.tmp-``/
    ``.trash-`` dirs discovery skips) or quarantines what it cannot prove.
    Called from every collection *list* and *open* gate below, so a crash
    between the swap's two renames is healed on the next read instead of
    leaving the collection permanently invisible.

    ``strict`` (an explicitly requested collection) raises
    :class:`~indexed.core.errors.CollectionRecoveryError` when the name could
    not be restored — a silent omission would read as "no such collection" and
    hide the preserved data.

    A sweep never raises: housekeeping must not break a read. It does not fall
    silent either — the durable quarantine marker is re-read on EVERY read path,
    so a collection whose data was preserved keeps explaining itself on later
    reads instead of vanishing into "no results found".
    """
    try:
        from indexed.core.recovery import QUARANTINE_DIRNAME, recover_stranded
    except Exception as exc:  # pragma: no cover - recovery is best effort
        logger.warning(f"collection recovery skipped: {exc}")
        return

    fresh: Dict[str, str] = {}
    moved: set[str] = set()
    try:
        outcome = recover_stranded(base, names=names)
    except Exception as exc:  # housekeeping must never mask the real operation
        logger.warning(f"collection recovery skipped: {exc}")
    else:
        fresh = dict(outcome.unrecoverable)
        # Names whose data this pass actually moved under `.recovery/<name>/`.
        moved = {name for name, _target in outcome.quarantined}

    durable = _preserved(base, names)
    preserved: Dict[str, str] = {**durable, **fresh}
    if not preserved:
        return
    # Only a name whose data really sits under `.recovery/<name>/` may claim it:
    # a hold on a live writer, or an incomplete canonical left in place, must
    # point the operator at the data instead of at an empty quarantine dir.
    located = set(durable) | moved
    if strict and names:
        for name in names:
            reason = preserved.get(name)
            if reason is None:
                continue
            if name in fresh:
                # This refusal has its own remedy; a generic one would contradict it.
                assert_no_migration_artifacts(base / name)
            if name in located:
                raise CollectionRecoveryError(
                    name,
                    reason=reason,
                    quarantine_path=base / QUARANTINE_DIRNAME / name,
                )
            canonical = base / name
            with reading(canonical):
                present = canonical.is_dir()
            raise CollectionRecoveryError(
                name,
                reason=reason,
                canonical_path=canonical if present else None,
            )
        return
    for name, reason in preserved.items():
        if name in fresh:
            continue  # the pass itself already logged this incident
        logger.warning(
            f"collection '{name}' is not readable: {reason}. Its data is preserved "
            f"under {str(base / QUARANTINE_DIRNAME / name)!r} — inspect that "
            f"directory and move it back by hand, or rebuild the collection."
        )


def _existing_collection_names(base: Path) -> list[str]:
    _recover(base)
    return [
        name
        for name in stored_names(base)
        if not (base / name).is_symlink() and _has_manifest(base / name)
    ]


def _has_manifest(path: Path) -> bool:
    with reading(path):
        return (path / "manifest.json").is_file()


def _exists(path: Path) -> bool:
    with reading(path):
        return path_exists(path)


#: What a link walk may read: unreadable manifests included, so they are reported.
link_collection_names = _existing_collection_names


def _check_path(path: Path) -> None:
    validate_collection_name(path.name)
    with reading(path):
        linked = path.is_symlink() or (path / "manifest.json").is_symlink()
    if linked:
        raise CoreV2Error(
            f"Collection {path.name!r} has a symlinked directory or manifest."
        )


def _require_v2(path: Path) -> None:
    _check_path(path)
    try:
        version = detect_engine_version(path)
    except ValueError as exc:
        raise CoreV2Error(str(exc)) from exc
    if version == "1":
        raise LegacyCollectionError(path.name, path)


def _validate_v2_manifest(path: Path) -> None:
    from indexed.core.v2.manifest import V2Manifest

    _require_v2(path)
    try:
        V2Manifest.from_disk(read_collection_manifest(path))
    except ValueError as exc:
        raise CoreV2Error(
            f"Collection {path.name!r} has an unreadable v2 manifest."
        ) from exc


def _targets(base: Path, names: list[str]) -> list[Path]:
    for name in names:
        validate_collection_name(name)
    return [base / name for name in names]


def preflight_create(name: str, collections_path: str | None = None) -> None:
    """Check that the requested name can be created or replaced without writes."""
    from indexed.core.recovery import stranded_generation

    (path,) = _targets(_collections_base(collections_path), [name])
    _check_path(path)
    assert_no_migration_artifacts(path, include_backup=True)
    if _exists(path):
        _validate_v2_manifest(path)
        return
    strand = stranded_generation(path)
    if strand is not None:
        raise CoreV2Error(
            f"Collection {name!r} has a stranded generation at '{strand}'. "
            "Inspect or recover the existing collection before creating with this name."
        )


def source_reader(
    name: str, collections_path: str | None = None
) -> Optional[Dict[str, Any]]:
    """The manifest ``reader`` block of ``name``; ``None`` when the name is free.

    Raises like :func:`preflight_create` for a collection that cannot be replaced.
    """
    preflight_create(name, collections_path)
    path = _collections_base(collections_path) / name
    if not _exists(path):
        return None
    reader = read_collection_manifest(path).get("reader")
    return reader if isinstance(reader, dict) else {}


def checkout_source(
    name: str, collections_path: str | None = None, *, workspace: Path
) -> Optional[Dict[str, Any]]:
    """What ``workspace`` holds of a checkout-managed collection; ``None`` if unmanaged.

    ``state`` is ``missing``, ``active`` or ``stale``. ``reader`` and ``documents``
    are this checkout's version, or the logical collection's when it has none.
    """
    from indexed.config.checkout_generations import (
        checkout_snapshot,
        generation_directory,
        is_managed,
    )

    path = _collections_base(collections_path) / name
    if not is_managed(path):
        return None
    context = checkout_snapshot(workspace, path)[0]
    generation = context.generation
    manifest = read_collection_manifest(
        generation_directory(path, generation) if generation else path
    )
    return {
        "source_path": context.source_path,
        "state": context.freshness if generation else "missing",
        "reader": manifest.get("reader") or {},
        "documents": manifest.get("numberOfDocuments") or 0,
    }


@contextmanager
def changed_reader(
    name: str, collections_path: str | None, updates: Dict[str, Any]
) -> Generator[None, None, None]:
    """Change a managed collection's reader options; restore them if the body fails."""
    path = _collections_base(collections_path) / name / "manifest.json"

    def write(data: bytes) -> None:
        temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    original = path.read_bytes()
    manifest = json.loads(original)
    manifest["reader"].update(updates)
    write(json.dumps(manifest).encode())
    try:
        yield
    except BaseException:
        write(original)
        raise


def require_live_source(name: str, collections_path: str | None = None) -> None:
    """Refuse source reads for legacy collections and unverified snapshots."""
    (path,) = _targets(_collections_base(collections_path), [name])
    _validate_v2_manifest(path)
    assert_no_migration_artifacts(path)
    assert_live_scope(path)


def _partition(
    base: Path, names: list[str]
) -> tuple[list[str], list[str], dict[str, str]]:
    active, legacy, failures = [], [], {}
    for name in names:
        try:
            (path,) = _targets(base, [name])
            _require_v2(path)
        except LegacyCollectionError as exc:
            legacy.append(name)
            failures[name] = str(exc)
        except (CoreV2Error, UnknownEngineVersionError) as exc:
            failures[name] = str(exc)
        else:
            active.append(name)
    return active, legacy, failures


def _legacy_info(base: Path, name: str) -> CollectionInfo | None:
    from indexed.core.source_metadata import source_metadata
    from indexed.core.v2.services import _dir_size, _relative_path

    path = base / name
    try:
        raw = read_collection_manifest(path)
        documents = int(raw.get("numberOfDocuments") or 0)
        chunks = int(raw.get("numberOfChunks") or 0)
    except TypeError, ValueError:
        return None
    reader = raw.get("reader")
    reader = reader if isinstance(reader, dict) else {}
    indexers = raw.get("indexers")
    indexers = indexers if isinstance(indexers, list) else []
    source = source_metadata(reader)
    return CollectionInfo(
        name=name,
        engine_version="1",
        source_type=reader.get("type"),
        source_path=source["source_path"],
        source_url=source["source_url"],
        source_query=source["source_query"],
        number_of_documents=documents,
        number_of_chunks=chunks,
        created_time=raw.get("createdTime"),
        updated_time=raw.get("updatedTime"),
        last_modified_document_time=raw.get("lastModifiedDocumentTime"),
        indexers=[
            entry["name"]
            for entry in indexers
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        ]
        or ["v1 (retired)"],
        relative_path=_relative_path(path),
        disk_size_bytes=_dir_size(path),
    )


def _freshness_for(
    name: str, collections_path: Optional[str]
) -> Optional[Dict[str, Any]]:
    """One collection's freshness verdict (issue #146 slice 1), or ``None``.

    Engine-agnostic by construction: the baseline is the files connector's
    ``state.json`` and the source path comes from the manifest, both of which
    v1 and v2 collections write. ``None`` means the manifest itself is
    unreadable (that collection is omitted from every surface anyway); every
    other "can't tell" path returns a verdict with a reason code.
    """
    collection_dir = _collections_base(collections_path) / name
    # One hold: the manifest and the baseline must come from the same index.
    with reading(collection_dir):
        try:
            manifest = read_collection_manifest(collection_dir)
        except ValueError:
            return None
        reader = manifest.get("reader")
        if not isinstance(reader, dict):
            return None
        if MIGRATION_FIELD in manifest:
            try:
                assert_live_scope(collection_dir)
            except CoreV2Error, OSError, ValueError:
                return freshness.Freshness(
                    freshness.UNKNOWN, reason=freshness.UNVERIFIED_SCOPE
                ).to_dict()
        baseline, hashes = freshness.read_baseline(collection_dir)
    return freshness.evaluate(
        reader_type=reader.get("type"),
        source_path=reader.get("basePath"),
        baseline_commit=baseline,
        indexed_hashes=hashes,
    ).to_dict()


def _attach_freshness(entries: Dict[str, Any], collections_path: Optional[str]) -> None:
    """Add ``freshness`` to every successful per-collection search entry."""
    for name, entry in entries.items():
        if isinstance(entry, dict) and "error" not in entry:
            verdict = _freshness_for(name, collections_path)
            if verdict is not None:
                entry["freshness"] = verdict


@dataclass(frozen=True)
class EngineDescriptor:
    """Engine identity for one collection — the R13 diagnostics view.

    A lightweight, engine-agnostic record the app layer renders in
    inspect/status output so a user can always tell which engine owns which
    collection. Built by the FACADE (which may read a v2 manifest lazily); the
    CLI imports it from ``indexed.core.engine``, never from ``core.v2`` directly.
    ``embedding_*``/``vector_store`` are populated for v2 (from the manifest
    engine block) and best-effort for v1.
    """

    name: str
    engine_version: str  # "1" | "2"
    embedding_model: Optional[str] = None
    embedding_provider: Optional[str] = None
    vector_store: Optional[str] = None


def engine_descriptors(
    collection_names: Optional[List[str]] = None,
    *,
    collections_path: Optional[str] = None,
) -> List[EngineDescriptor]:
    """Per-collection engine identity for diagnostics (R13).

    For each readable collection returns its engine version and — for v2 — the
    recorded embedding model/provider and vector store (read from the v2
    manifest engine block via a lazy ``core.v2`` import; no LlamaIndex). v1
    collections report ``engine_version="1"`` with best-effort model/store from
    the v1 manifest (``vector_store="faiss"``; the indexer name as the model).

    Collections the facade can't classify — missing/corrupt manifest, or an
    unknown ``version`` marker — are OMITTED (matching v1 inspect/status). This
    is a DISPLAY helper only, so it never fails loud: the operational ops
    (search/inspect/status/update/clear) already reject unknown markers via
    ``_group_names_by_engine``/``_resolve_existing_engine``.
    """
    base = _collections_base(collections_path)
    names = (
        _existing_collection_names(base)
        if collection_names is None
        else collection_names
    )
    out: List[EngineDescriptor] = []
    for name in names:
        try:
            (collection_path,) = _targets(base, [name])
            _check_path(collection_path)
            version = detect_engine_version(collection_path)
        except ValueError, CoreV2Error, UnknownEngineVersionError:
            # Corrupt/unreadable or unknown marker → omit (display never crashes).
            continue
        descriptor = (
            _v2_descriptor(name, collection_path)
            if version == "2"
            else _v1_descriptor(name, collection_path)
        )
        if descriptor is not None:
            out.append(descriptor)
    return out


def _v2_descriptor(name: str, collection_path: Path) -> Optional[EngineDescriptor]:
    """Read the v2 manifest engine block (lazy ``core.v2`` import, no LlamaIndex)."""
    from indexed.core.v2.manifest import V2Manifest

    try:
        raw = read_collection_manifest(collection_path)
        manifest = V2Manifest.from_disk(raw)
    except Exception:
        return None
    return EngineDescriptor(
        name=name,
        engine_version="2",
        embedding_model=manifest.engine.embedding.model,
        embedding_provider=manifest.engine.embedding.provider,
        vector_store=manifest.engine.vector_store,
    )


def _v1_descriptor(name: str, collection_path: Path) -> EngineDescriptor:
    """Best-effort v1 identity (do not over-invest — key requirement is v1 vs v2).

    v1 always embeds with FAISS + sentence-transformers; the manifest's first
    indexer name is the closest thing v1 records to an embedding-model id.
    """
    model: Optional[str] = None
    try:
        raw = read_collection_manifest(collection_path)
        indexers = raw.get("indexers") or []
        if indexers and isinstance(indexers[0], dict):
            model = indexers[0].get("name")
    except Exception:
        model = None
    return EngineDescriptor(
        name=name,
        engine_version="1",
        embedding_model=model,
        embedding_provider=None,
        vector_store="faiss",
    )


def create(
    configs: List[Any],
    *,
    engine: Optional[str] = None,
    use_cache: bool = True,
    force: bool = False,
    phased_progress: Any = None,
    collections_path: Optional[str] = None,
    caches_path: Optional[str] = None,
    connector_factory: Any,
    cache_decorator_factory: Any = None,
    rebuild_of: Optional[Path] = None,
) -> None:
    from indexed.core.v2 import services

    _validate_engine(engine)
    names = [cfg.name for cfg in configs]
    paths = _targets(_collections_base(collections_path), names)
    for name in names:
        preflight_create(name, collections_path)
    with collection_guard(*paths):
        from indexed.config.checkout_generations import is_managed

        if any(is_managed(path) for path in paths):
            raise ConfigurationError(
                "Use indexed index update to refresh checkout indexes"
            )
        for name in names:
            preflight_create(name, collections_path)
        services.create(
            configs,
            use_cache=use_cache,
            force=force,
            phased_progress=phased_progress,
            collections_path=collections_path,
            caches_path=caches_path,
            connector_factory=connector_factory,
            cache_decorator_factory=cache_decorator_factory,
            rebuild_of=rebuild_of,
        )


def update(
    configs: List[Any],
    phased_progress: Any = None,
    collections_path: Optional[str] = None,
    *,
    manifest_factory: Any,
    engine: Optional[str] = None,
    allow_deletions: bool = False,
) -> None:
    from indexed.core.v2 import services

    _validate_engine(engine)
    names = [cfg.name for cfg in configs]
    base = _collections_base(collections_path)
    paths = _targets(base, names)
    for path in paths:
        if _exists(path):
            require_live_source(path.name, collections_path)
    with collection_guard(*paths):
        from indexed.config.checkout_generations import is_managed

        if any(is_managed(path) for path in paths):
            raise ConfigurationError(
                "Use indexed index update to refresh checkout indexes"
            )
        _recover(base, names)
        for name in names:
            require_live_source(name, collections_path)
        services.update(
            configs,
            phased_progress=phased_progress,
            collections_path=collections_path,
            manifest_factory=manifest_factory,
            allow_deletions=allow_deletions,
        )


def has_sync_state(name: str, collections_path: str | None = None) -> bool:
    """Whether a collection has usable partial-sync state.

    Without it an update fetches everything, which an unattended refresh skips.
    """
    from indexed.core.v2.sync import SyncState

    (path,) = _targets(_collections_base(collections_path), [name])
    with reading(path):
        return SyncState.read(path) is not None


def publish_new(staged: Path, collection: Path) -> None:
    """Move a complete, separately built collection to a name that is still free."""
    with collection_guard(collection), publishing(collection):
        if path_exists(collection):
            raise ConfigurationError(
                f"Collection '{collection.name}' was created by another process."
            )
        staged.rename(collection)


def initialize_logical_storage(path: Path) -> None:
    """Keep the logical manifest recoverable without retaining a duplicate index."""
    from indexed.core.v2.stores import new_storage_context, persist

    persist(new_storage_context(), path / "storage")


def clear(
    collection_names: List[str],
    collections_path: Optional[str] = None,
    *,
    engine: Optional[str] = None,
) -> None:
    from indexed.core.v2 import services

    _validate_engine(engine)
    paths = _targets(_collections_base(collections_path), collection_names)
    for path in paths:
        _check_path(path)
        assert_no_migration_artifacts(path, include_backup=True)
        if _exists(path):
            _validate_v2_manifest(path)
    existing = [path for path in paths if _exists(path)]
    with collection_guard(*existing):
        for path in existing:
            _check_path(path)
            assert_no_migration_artifacts(path, include_backup=True)
            _validate_v2_manifest(path)
        services.clear(
            [path.name for path in existing], collections_path=collections_path
        )
        for path in existing:
            refresh_state.remove_state(path.parent, path.name)


def collection_exists(
    name: str,
    collections_path: Optional[str] = None,
    *,
    engine: Optional[str] = None,
) -> bool:
    _validate_engine(engine)
    (path,) = _targets(_collections_base(collections_path), [name])
    return _has_manifest(path)


def _surface_preserved(
    base: Path, result: Dict[str, Any], names: Optional[List[str]] = None
) -> None:
    """Add an ``{"error": ...}`` entry for every collection data was preserved for.

    ``search``'s return type is a dict keyed by collection name, so a
    quarantined collection CAN explain itself here (the CLI renders an ``error``
    entry as a failed collection) instead of the whole read reporting
    "no results found" while its data sits under ``.recovery/``. Same shape as
    the unknown-manifest-version entry above.
    """
    from indexed.core.recovery import QUARANTINE_DIRNAME

    for name, reason in _preserved(base, names).items():
        if name in result and "error" not in result[name]:
            continue  # a readable copy answered for this name
        result[name] = {
            "error": str(
                CollectionRecoveryError(
                    name,
                    reason=reason,
                    quarantine_path=base / QUARANTINE_DIRNAME / name,
                )
            )
        }


def _git_rerank_options(enabled: bool | None) -> Any:
    if not enabled:
        return None
    from indexed.core.facade_config import resolve_search_config
    from indexed.core.v2.retrieval import GitRerankOptions

    cfg = resolve_search_config()
    return GitRerankOptions(
        recency_weight=cfg.git_rerank_recency_weight,
        churn_weight=cfg.git_rerank_churn_weight,
        author=cfg.git_rerank_author,
        author_weight=cfg.git_rerank_author_weight,
    )


def _attach_history(
    context: CheckoutContext,
    directory: Path,
    entry: dict[str, Any],
    tracker_urls: list[str],
) -> None:
    from indexed.utils.git_meta import repo_relative

    chunks, hits = [], []
    for doc in entry.get("results", []):
        path = repo_relative(
            str(context.root), str(context.root / context.source_path), doc["id"]
        )
        for chunk in doc["matchedChunks"]:
            metadata = chunk.get("content", {}).get("metadata", {})
            start, end = metadata.get("start_line"), metadata.get("end_line")
            if type(start) is int and type(end) is int and 0 <= start <= end:
                # Parser lines are zero-based, unified diff ranges one-based.
                hits.append((path, start + 1, end + 1))
                chunks.append(chunk)
    links = links_for_hits(context, directory, hits, tracker_urls=tracker_urls)
    for chunk, evidence in zip(chunks, links, strict=True):
        if evidence:
            chunk["history"] = evidence


def search(
    query: str,
    configs: Optional[List[Any]] = None,
    max_chunks: Optional[int] = None,
    max_docs: Optional[int] = None,
    score_threshold: Optional[float] = None,
    include_full_text: bool = False,
    include_all_chunks: bool = False,
    include_matched_chunks: bool = False,
    collections_path: Optional[str] = None,
    *,
    engine: Optional[str] = None,
    rerank: Optional[bool] = None,
    prerank: Optional[bool] = None,
    min_relevance: float | None = None,
    evidence_mode: EvidenceMode | None = None,
    ranking: Optional[str] = None,
    changed_since: Optional[str] = None,
    git_provenance: Optional[bool] = None,
    git_line_blame: Optional[bool] = None,
    git_rerank: Optional[bool] = None,
    include_freshness: bool = False,
    workspace: Path | None = None,
    shared: bool = False,
    read_foreign: bool = True,
) -> Dict[str, Any]:
    """Search eligible collections once and report unavailable sources by name."""
    from indexed.core.v2 import services

    _validate_engine(engine)
    if not query or not query.strip():
        raise EmptyQueryError()

    base = _collections_base(collections_path)
    if configs is None:
        names = _existing_collection_names(base)
    else:
        names = [getattr(cfg, "name", cfg) for cfg in configs]
        if names:
            _recover(base, names)
    active, _, failures = _partition(base, names)
    from indexed.config.checkout_generations import lease_checkout
    from indexed.config.developer import get_developer_config

    leased: dict[str, tuple[Path, CheckoutContext]] = {}
    with ExitStack() as stack:
        for name in dict.fromkeys(active):
            try:
                directory, context = stack.enter_context(
                    lease_checkout(workspace, base / name, read_foreign=read_foreign)
                )
                if context is not None:
                    _require_v2(directory)
                    leased[name] = directory, context
            except (
                ConfigurationError,
                OSError,
                CoreV2Error,
                LegacyCollectionError,
                UnknownEngineVersionError,
            ) as exc:
                failures[name] = str(exc)
        active = [name for name in active if name not in failures]
        active_configs = [
            SourceConfig(
                name=name, type="localFiles", base_url_or_path="", indexer=None
            )
            for name in active
        ]
        if configs is not None:
            wanted = set(active)
            active_configs = [
                cfg for cfg in configs if getattr(cfg, "name", cfg) in wanted
            ]
        result: Dict[str, Any] = {}
        if active_configs:
            options: Dict[str, Any] = dict(
                configs=active_configs,
                max_chunks=max_chunks,
                max_docs=max_docs,
                score_threshold=score_threshold,
                include_full_text=include_full_text,
                include_all_chunks=include_all_chunks,
                include_matched_chunks=include_matched_chunks,
                collections_path=collections_path,
                generation_bases={
                    name: path.parent for name, (path, _) in leased.items()
                },
                # Another repository's live tree says nothing about this caller.
                detached=frozenset(
                    name
                    for name, (_, context) in leased.items()
                    if context.freshness == "foreign"
                ),
                rerank=rerank,
                **({"prerank": prerank} if prerank is not None else {}),
                **(
                    {"min_relevance": min_relevance}
                    if min_relevance is not None
                    else {}
                ),
                **(
                    {"evidence_mode": evidence_mode}
                    if evidence_mode is not None
                    else {}
                ),
                ranking=ranking,
                changed_since=changed_since,
                git_provenance=git_provenance,
                git_line_blame=git_line_blame,
                git_rerank=_git_rerank_options(git_rerank),
            )
            response = None
            # The worker opens logical paths and cannot honor checkout leases.
            if shared and not leased:
                from indexed.core.runtime import runtime_model

                model = runtime_model()
                if model:
                    from indexed.core.runtime_search import try_search

                    response = try_search(base.absolute(), model, query, **options)
            result = services.search(query, **options) if response is None else response
        history = (
            bool(leased) and include_matched_chunks and get_developer_config().history
        )
        tracker_urls = [
            url
            for name, entry in result.items()
            if history and name not in leased
            for doc in entry.get("results", [])
            if isinstance((url := doc.get("url")), str)
        ]
        for name, (directory, context) in leased.items():
            entry = result.get(name)
            if entry is None or "error" in entry:
                continue
            entry["generation"] = context.generation
            if history and context.freshness != "foreign":
                _attach_history(context, directory, entry, tracker_urls)
            if include_freshness:
                _attach_freshness({name: entry}, str(directory.parent))
    result.update({name: {"error": message} for name, message in failures.items()})
    _surface_preserved(base, result, names if configs is not None else None)
    if include_freshness:
        _attach_freshness(
            {name: entry for name, entry in result.items() if name not in leased},
            collections_path,
        )
    return result


def expand(
    reference: str,
    *,
    before: int = 1,
    after: int = 1,
    max_chunks: Optional[int] = None,
    max_chars: Optional[int] = None,
    workspace: Path | None = None,
    collections_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Expand one result reference into a bounded window of its document.

    The reference is resolved against exactly one collection, whose on-disk
    engine version decides where its chunks are read from. Any way the
    reference can no longer name the text it was issued for is a
    :class:`~indexed.core.errors.StaleReferenceError` — this never substitutes
    whatever chunk sits at the old offset now.
    """
    try:
        ref = decode_reference(reference)
    except ValueError as exc:
        raise InvalidReferenceError(reference, str(exc)) from exc

    base = _collections_base(collections_path)
    collection_dir = base / ref.collection
    manifest_path = collection_dir / "manifest.json"

    preserved = _preserved(base, [ref.collection])
    if preserved:
        from indexed.core.recovery import QUARANTINE_DIRNAME

        raise StaleReferenceError(
            reason="collection-missing",
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
            detail=(
                "its data is preserved under "
                f"'{base / QUARANTINE_DIRNAME / ref.collection}'"
            ),
        )
    # The reference may hold any text: lock only what can be a collection.
    named = is_valid_collection_name(ref.collection)
    with reading(collection_dir) if named else nullcontext():
        present = collection_dir.is_dir() and manifest_path.is_file()
    if not present:
        raise StaleReferenceError(
            reason="collection-missing",
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
        )

    from indexed.core.v2 import services

    try:
        validate_collection_name(ref.collection)
        _require_v2(collection_dir)
    except (LegacyCollectionError, CoreV2Error, UnknownEngineVersionError) as exc:
        raise StaleReferenceError(
            reason="collection-unusable",
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
            detail=str(exc),
        ) from exc

    from indexed.config.checkout_generations import lease_checkout

    with ExitStack() as stack:
        try:
            directory, context = stack.enter_context(
                lease_checkout(workspace, collection_dir, read_foreign=True)
            )
            if ref.generation != (context.generation if context else None):
                raise ConfigurationError("Reference belongs to a different generation")
            if context is not None:
                _require_v2(directory)
        except (
            ConfigurationError,
            OSError,
            CoreV2Error,
            LegacyCollectionError,
            UnknownEngineVersionError,
        ) as exc:
            raise StaleReferenceError(
                reason="generation-unavailable",
                collection=ref.collection,
                reference=reference,
                document_id=ref.document_id,
                chunk=ref.chunk,
                detail=str(exc),
            ) from exc
        window = services.expand_document(
            ref.collection, ref.document_id, collections_path=str(directory.parent)
        )
        if window is None:
            raise StaleReferenceError(
                reason="document-missing",
                collection=ref.collection,
                reference=reference,
                document_id=ref.document_id,
                chunk=ref.chunk,
                detail=f"document {ref.document_id!r} is not in the collection",
            )

        payload = build_expand_payload(
            window,
            reference=reference,
            ref=ref,
            before=before,
            after=after,
            max_chunks=max_chunks,
            max_chars=max_chars,
        )
        if ref.generation is not None:
            payload["reference"]["generation"] = ref.generation
        return payload


def _inventory_names(base: Path, requested: list[str] | None) -> list[str]:
    if requested is None:
        return _existing_collection_names(base)
    if requested:
        _recover(base, requested, strict=True)
    return requested


def status(
    collection_names: Optional[List[str]] = None,
    *,
    include_index_size: bool = False,
    collections_path: Optional[str] = None,
    engine: Optional[str] = None,
    include_freshness: bool = False,
) -> list[CollectionStatus]:
    """Report manifest metadata, including legacy collection identity."""
    from indexed.core.v2 import services

    _validate_engine(engine)
    base = _collections_base(collections_path)
    names = _inventory_names(base, collection_names)
    active, legacy, _ = _partition(base, names)
    rows = (
        [
            CollectionStatus(**raw)
            for raw in services.status(
                active,
                collections_path=collections_path,
                include_index_size=include_index_size,
            )
        ]
        if active
        else []
    )
    for name in legacy:
        info = _legacy_info(base, name)
        if info is not None:
            rows.append(
                CollectionStatus(
                    name=name,
                    number_of_documents=info.number_of_documents,
                    number_of_chunks=info.number_of_chunks,
                    updated_time=info.updated_time or "",
                    last_modified_document_time=info.last_modified_document_time or "",
                    indexers=info.indexers or [],
                    source_type=info.source_type,
                    relative_path=info.relative_path,
                    disk_size_bytes=info.disk_size_bytes,
                    engine_version="1",
                )
            )
    for row in rows:
        row.managed = _is_managed(base / row.name)
        if include_freshness and row.engine_version == "2":
            row.freshness = _freshness_for(row.name, collections_path)
    return rows


def _is_managed(path: Path) -> bool:
    from indexed.config.checkout_generations import is_managed

    try:
        return is_managed(path)
    except ConfigurationError:  # an unsafe store; a search of it names the problem
        return True


def inspect(
    collection_names: Optional[List[str]] = None,
    *,
    include_index_size: bool = False,
    collections_path: Optional[str] = None,
    engine: Optional[str] = None,
) -> list[CollectionInfo]:
    """Report v2 details or read-only legacy metadata."""
    from indexed.core.v2 import services

    _validate_engine(engine)
    base = _collections_base(collections_path)
    active, legacy, _ = _partition(base, _inventory_names(base, collection_names))
    rows = (
        [
            CollectionInfo(**raw)
            for raw in services.inspect(
                active,
                collections_path=collections_path,
                include_index_size=include_index_size,
            )
        ]
        if active
        else []
    )
    for name in legacy:
        info = _legacy_info(base, name)
        if info is not None:
            rows.append(info)
    for row in rows:
        if row.engine_version == "2":
            row.freshness = _freshness_for(row.name, collections_path)
            row.refresh = refresh_state.history(base, row.name)
    return rows
