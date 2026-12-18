"""Version-dispatching core engine facade (core-v2/1).

The app (CLI/MCP) imports collection/search/inspect operations and the shared
models from ``indexed.core.engine`` — never from ``core.v1.engine`` (or a future
``core.v2.engine``) directly. This facade re-exports the exact 13-name v1 surface
with identical signatures and adds a thin per-collection routing layer:

- **create** chooses the engine from an already-resolved selector (R3) for a
  genuinely new collection name.
- **any op touching an existing collection** — ``create`` included — resolves
  the engine FROM the collection's on-disk ``version`` marker (R2); an explicit
  conflicting ``engine`` raises ``EngineMismatchError`` before any I/O.

Only v1 exists today: unmarked and ``version: "1"`` collections route to v1;
``--engine v2`` (``engine="2"``) is detected and fails cleanly until a later unit
implements it. Resolution stays lazy — no heavy imports at module top, mirroring
the v1 facade — so CLI startup stays <1s and no LlamaIndex import happens here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from loguru import logger

from indexed.config.errors import ConfigurationError
from indexed.core.expand import build_expand_payload
from indexed.core.errors import (
    CollectionRecoveryError,
    EmptyQueryError,
    EngineMismatchError,
    InvalidReferenceError,
    StaleReferenceError,
    UnknownEngineVersionError,
)
from indexed.core.versioning import EngineVersion, detect_engine_version
from indexed.protocols.reference import decode_reference
from indexed.utils import freshness

# Shared types/classes re-exported unchanged from v1 (no routing) — resolved
# lazily so importing the facade stays cheap. v2 will reuse the same types.
_SHARED_TYPES = frozenset(
    {
        "SourceConfig",
        "CollectionStatus",
        "CollectionInfo",
        "PhasedProgressCallback",
        "SearchService",
        "InspectService",
    }
)

# Routed callables — defined as real functions below (each adds version dispatch).
_ROUTED = frozenset(
    {
        "create",
        "update",
        "clear",
        "collection_exists",
        "search",
        "status",
        "inspect",
        "expand",
    }
)

# Same 13-name surface as ``core.v1.engine._EXPORTS`` (asserted equal in tests).
_EXPORTS = _SHARED_TYPES | _ROUTED

_DEFAULT_ENGINE: EngineVersion = "1"
_SUPPORTED_ENGINES = ("1", "2")

# Non-collection dirs excluded from discovery: transient build-aside/rollback
# dirs the durable-create path leaves on disk (``.tmp-``/``.trash-``, exactly as
# v1 does) AND a migration's retained ``<name>.v1-backup`` (a complete v1
# collection kept until ``--purge-backup``) — otherwise the backup would surface
# as a phantom, duplicating the migrated collection's hits. Kept byte-identical
# to ``core.v2._common._INTERNAL_COLLECTION_DIR_RE`` so both discovery sites agree.
_INTERNAL_COLLECTION_DIR_RE = re.compile(r"\.(?:tmp|trash)-\d+|\.v1-backup$")


def _validate_engine(engine: str) -> EngineVersion:
    """Coerce an engine selector to a supported ``EngineVersion`` or fail clearly."""
    if engine == "1":
        return "1"
    if engine == "2":
        return "2"
    raise ConfigurationError(
        f"Unknown engine {engine!r}; supported engines: {', '.join(_SUPPORTED_ENGINES)}"
    )


def _engine_impl(version: EngineVersion) -> Any:
    """Return the engine services module for a version.

    The single indirection every routed op dispatches through. core-v2/2c makes
    the ``"2"`` branch real by importing the v2 engine services here (a
    function-local import — the v2 services module itself keeps LlamaIndex
    imports function-local, so this stays cheap and CLI startup stays <1s).
    """
    if version == "1":
        from indexed.core.v1.engine import services as _v1_services

        return _v1_services
    if version == "2":
        from indexed.core.v2 import services as _v2_services

        return _v2_services
    # ``version`` is a validated ``EngineVersion`` before it reaches here, so this
    # branch is unreachable — raise an explicit error rather than ``raise <str>``
    # (which would itself be a ``TypeError``) to make the invariant obvious.
    raise ConfigurationError(  # pragma: no cover - unreachable, kept explicit
        f"No engine implementation registered for version {version!r}"
    )


def _collections_base(collections_path: Optional[str]) -> Path:
    """Resolve the collections directory exactly as the v1 services do."""
    if collections_path:
        return Path(collections_path)
    from indexed.core.v1.config_models import get_default_collections_path

    return Path(get_default_collections_path())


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
            if name in located:
                raise CollectionRecoveryError(
                    name,
                    reason=reason,
                    quarantine_path=base / QUARANTINE_DIRNAME / name,
                )
            canonical = base / name
            raise CollectionRecoveryError(
                name,
                reason=reason,
                canonical_path=canonical if canonical.is_dir() else None,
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


def _existing_collection_names(collections_path: Optional[str]) -> List[str]:
    """List existing collection names for engine detection.

    This intentionally mirrors v1's manifest-based discovery + the
    ``_INTERNAL_COLLECTION_DIR_RE`` tmp/trash exclusion (see
    ``search_service``/``inspect_service._discover_collections``). v1 exposes
    only *private* ``_discover_collections`` methods on the service classes, so
    there is no public helper to delegate to without instantiating a service; the
    small reimplementation here is a deliberate residual for a future
    consolidation, not a new cross-layer dependency.
    """
    base = _collections_base(collections_path)
    _recover(base)
    if not base.is_dir():
        return []
    names: List[str] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        if _INTERNAL_COLLECTION_DIR_RE.search(child.name):
            continue
        if (child / "manifest.json").is_file():
            names.append(child.name)
    return names


def _resolve_existing_engine(
    engine: Optional[str],
    collection_names: List[str],
    collections_path: Optional[str],
) -> EngineVersion:
    """Resolve the engine for an existing-collection op — manifest-authoritative
    on BOTH the default and the explicit path (R2).

    For every touched collection whose ``manifest.json`` exists, the on-disk
    ``version`` marker is read:

    - A readable manifest with an *unknown* marker raises
      ``UnknownEngineVersionError`` (R1: fail loud — default OR explicit path,
      never a silent v1 fallback), leaving the collection untouched.
    - A missing/corrupt/unreadable manifest is *tolerated*: detection raises a
      collection-level ``ValueError`` which is swallowed here so v1's own
      handling of corrupt collections is preserved byte-for-byte (status/inspect
      omit them; remove deletes them) — the R6 concern, handled without
      sacrificing R1.

    With an explicit ``engine`` a readable marker that disagrees raises
    ``EngineMismatchError`` before any op I/O. On the default path the detected
    version is returned when the readable collections agree, else the default
    engine when none carry a readable marker.
    """
    requested: Optional[EngineVersion] = (
        _validate_engine(engine) if engine is not None else None
    )
    base = _collections_base(collections_path)
    _recover(base, collection_names)
    detected_versions: set[EngineVersion] = set()
    for name in collection_names:
        collection_path = base / name
        if not (collection_path / "manifest.json").exists():
            # Non-existent collection: nothing to detect/conflict with. The op's
            # own not-found handling still applies once we route.
            continue
        try:
            detected = detect_engine_version(collection_path)
        except UnknownEngineVersionError:
            # Readable manifest, unsupported marker → fail loud on either path.
            raise
        except ValueError:
            # Missing/corrupt/unreadable manifest → fall through to v1's own
            # corrupt-collection handling. Do not raise from the facade (R6).
            continue
        if requested is not None and detected != requested:
            raise EngineMismatchError(name, found=detected, requested=requested)
        detected_versions.add(detected)

    if requested is not None:
        return requested
    if len(detected_versions) == 1:
        return next(iter(detected_versions))
    # No readable marker among the touched collections, or (unreachable while
    # only v1 exists) a mixed v1/v2 set — the multi-engine split/merge lands in
    # core-v2/2. Route to the default engine for now.
    return _DEFAULT_ENGINE


# --- per-engine grouping for list-all / mixed-engine ops (core-v2/2c) ---------


def _group_names_by_engine(
    collection_names: List[str],
    collections_path: Optional[str],
) -> "tuple[dict[EngineVersion, List[str]], dict[str, str]]":
    """Split requested names by their on-disk engine, preserving request order.

    Same per-name detection semantics as ``_resolve_existing_engine`` on the
    default path (R2/R6/R1):

    - readable ``version`` marker → that engine's group;
    - missing/corrupt/unreadable manifest → the DEFAULT engine's group (so v1's
      own not-found/corrupt handling still applies — status/inspect omit them,
      clear deletes them);
    - readable *unknown* marker → OMITTED from every group, with a warning
      logged — matches ``engine_descriptors()``'s omission pattern rather than
      aborting the whole batch (issue #186). The name and the error's message
      are also returned in ``omitted`` so a caller that CAN surface a
      per-collection error (``search()``, which returns a dict keyed by
      collection name) does so instead of the name silently vanishing;
      ``status()``/``inspect()`` return plain lists with no per-item error slot,
      so they still just omit — they discard the ``omitted`` half.

    Group insertion order follows first appearance in ``collection_names`` — this
    function's own dict order is NOT a stable/deterministic key (it depends on
    caller-supplied order, e.g. alphabetical discovery). Callers that expose
    grouped output to a user (``status``/``inspect``) MUST iterate
    ``sorted(groups.items())`` themselves for a deterministic ascending-version
    order (rendering-fixes/5 R8) — this function does not do that sorting.

    Returns:
        ``(groups, omitted)`` — ``omitted`` maps collection name to the
        ``UnknownEngineVersionError`` message for every name skipped above.
    """
    base = _collections_base(collections_path)
    _recover(base, collection_names)
    groups: "dict[EngineVersion, List[str]]" = {}
    omitted: dict[str, str] = {}
    for name in collection_names:
        collection_path = base / name
        if not (collection_path / "manifest.json").exists():
            version: EngineVersion = _DEFAULT_ENGINE
        else:
            try:
                version = detect_engine_version(collection_path)
            except UnknownEngineVersionError as exc:
                logger.warning(
                    f"Collection '{name}' has an unrecognized manifest "
                    f"version {exc.found!r}; omitting it from this batch."
                )
                omitted[name] = str(exc)
                continue
            except ValueError:
                version = _DEFAULT_ENGINE
        groups.setdefault(version, []).append(name)
    return groups, omitted


def _coerce_status(version: EngineVersion, raw: Any) -> Any:
    """v1 returns ``CollectionStatus`` objects already; v2 returns field-keyed
    dicts — build the shared dataclass from them (the facade may import v1)."""
    if version != "2":
        return raw
    from indexed.core.v1.engine.services import CollectionStatus

    return [CollectionStatus(**d) for d in raw]


def _coerce_info(version: EngineVersion, raw: Any) -> Any:
    """As ``_coerce_status`` but for the detailed ``CollectionInfo`` surface."""
    if version != "2":
        return raw
    from indexed.core.v1.engine.services import CollectionInfo

    return [CollectionInfo(**d) for d in raw]


def _reader_block(collection_dir: Path) -> Optional[Dict[str, Any]]:
    """The manifest's ``reader`` block, or ``None`` when it can't be read.

    Read as plain JSON so the facade needs neither engine's models; the two
    engines' manifests share this block byte-for-byte (see ``V2Manifest``).
    """
    try:
        raw = json.loads((collection_dir / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    reader = raw.get("reader") if isinstance(raw, dict) else None
    return reader if isinstance(reader, dict) else None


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
    reader = _reader_block(collection_dir)
    if reader is None:
        return None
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


def _configs_for_group(
    configs: Optional[List[Any]], group_names: List[str]
) -> List[Any]:
    """The per-engine subset of ``configs`` for a search group.

    With explicit ``configs`` → the configs whose collection is in this group.
    With ``configs is None`` (all collections) → minimal stub configs (as v1's
    own auto-discovery builds), so each engine searches ONLY its own group and
    never auto-discovers the other engine's collections.
    """
    if configs is not None:
        wanted = set(group_names)
        return [cfg for cfg in configs if getattr(cfg, "name", cfg) in wanted]
    from indexed.core.v1.engine.services import SourceConfig

    return [
        SourceConfig(name=name, type="localFiles", base_url_or_path="", indexer=None)
        for name in group_names
    ]


# --- engine-aware diagnostics (R13) -------------------------------------------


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
    names = collection_names or _existing_collection_names(collections_path)
    out: List[EngineDescriptor] = []
    for name in names:
        collection_path = base / name
        if not (collection_path / "manifest.json").exists():
            continue
        try:
            version = detect_engine_version(collection_path)
        except (ValueError, UnknownEngineVersionError):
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
        raw = json.loads(
            (collection_path / "manifest.json").read_text(encoding="utf-8")
        )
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
        raw = json.loads(
            (collection_path / "manifest.json").read_text(encoding="utf-8")
        )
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


# --- migration (v1 -> v2; facade-exposed so the CLI never imports core.v2) ----


def migrate(
    name: str,
    *,
    collections_path: Optional[str] = None,
    dry_run: bool = False,
    from_source: bool = False,
    purge_backup: bool = False,
    manifest_factory: Any = None,
) -> Any:
    """Migrate a v1 collection to v2 (R7).

    Exposed THROUGH the facade so the CLI ``migrate`` command imports only
    ``indexed.core.engine`` (above-facade rule) — the service impl lives in
    ``indexed.core.v2.migration`` (import-legal under ``core/v2``). Migration is
    always a v1->v2 build operation (offline by default, or ``--from-source`` via
    the supplied ``manifest_factory``); the service confirms the source IS a v1
    collection and fails loud otherwise (``CoreV2Error``). Returns a
    ``MigrationResult`` the CLI renders (counts, target model/store, backup path).
    """
    from indexed.core.v2 import migration

    return migration.migrate(
        name,
        collections_path=collections_path,
        dry_run=dry_run,
        from_source=from_source,
        purge_backup=purge_backup,
        manifest_factory=manifest_factory,
    )


# --- routed callables (byte-identical v1 signatures + ``engine``) -------------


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
) -> None:
    """Create collections with the selector-chosen engine (R3/R2). A name that
    already exists on disk is resolved like the other routed ops: the manifest
    ``version`` is authoritative, and an explicit conflicting ``engine`` raises
    ``EngineMismatchError`` before any I/O. ``engine=None`` defaults to ``"1"``
    only for names with no existing collection."""
    names = [getattr(cfg, "name", cfg) for cfg in configs]
    version = _resolve_existing_engine(engine, names, collections_path)
    _engine_impl(version).create(
        configs,
        use_cache=use_cache,
        force=force,
        phased_progress=phased_progress,
        collections_path=collections_path,
        caches_path=caches_path,
        connector_factory=connector_factory,
        cache_decorator_factory=cache_decorator_factory,
    )


def update(
    configs: List[Any],
    phased_progress: Any = None,
    collections_path: Optional[str] = None,
    *,
    manifest_factory: Any,
    engine: Optional[str] = None,
) -> None:
    """Update collections, routing per the collection's engine (R2)."""
    names = [getattr(cfg, "name", cfg) for cfg in configs]
    version = _resolve_existing_engine(engine, names, collections_path)
    _engine_impl(version).update(
        configs,
        phased_progress=phased_progress,
        collections_path=collections_path,
        manifest_factory=manifest_factory,
    )


def clear(
    collection_names: List[str],
    collections_path: Optional[str] = None,
    *,
    engine: Optional[str] = None,
) -> None:
    """Clear (delete) collections, routing per the collection's engine (R2)."""
    version = _resolve_existing_engine(engine, collection_names, collections_path)
    _engine_impl(version).clear(collection_names, collections_path=collections_path)


def collection_exists(
    name: str,
    collections_path: Optional[str] = None,
    *,
    engine: Optional[str] = None,
) -> bool:
    """Raw on-disk existence probe — engine-agnostic on the default path.

    Existence is a filesystem question answered identically by either engine, so
    ``engine=None`` routes straight to the default engine WITHOUT detection: it
    must never fail loud (e.g. on a readable unknown marker) — a corrupt or
    future-versioned collection still "exists". An explicit ``engine`` is still
    validated against the collection's marker for consistency with the other ops.
    """
    if engine is None:
        version: EngineVersion = _DEFAULT_ENGINE
    else:
        version = _resolve_existing_engine(engine, [name], collections_path)
    result: bool = _engine_impl(version).collection_exists(
        name, collections_path=collections_path
    )
    return result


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

    for name, reason in _preserved(base, list(names) if names else None).items():
        if name in result:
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


def _git_rerank_options(enabled: Optional[bool]) -> Any:
    """v2 git-signal re-rank options from ``[core.v1.search]`` (``None`` = off).

    The weights live in ``[core.v1.search]`` — one search config both the CLI
    and MCP already bind — so the facade reads them here and neither surface
    has to reach for a core.v2 type. Defaults apply when the section is not
    registered, exactly like ``_load_search_config``.
    """
    if not enabled:
        return None
    from indexed.core.v1.config_models import CoreV1SearchConfig
    from indexed.core.v2.retrieval import GitRerankOptions

    try:
        from indexed.config import get_config

        cfg = get_config().bind().get(CoreV1SearchConfig)
    except Exception:
        cfg = CoreV1SearchConfig()
    return GitRerankOptions(
        recency_weight=cfg.git_rerank_recency_weight,
        churn_weight=cfg.git_rerank_churn_weight,
        author=cfg.git_rerank_author,
        author_weight=cfg.git_rerank_author_weight,
    )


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
    ranking: Optional[str] = None,
    presentation_floor: Optional[float] = None,
    changed_since: Optional[str] = None,
    git_provenance: Optional[bool] = None,
    git_line_blame: Optional[bool] = None,
    git_rerank: Optional[bool] = None,
    include_freshness: bool = False,
) -> Dict[str, Any]:
    """Search collections, routing per the collection's engine (R2).

    ``configs=None`` (all collections) enumerates on-disk collections. A mixed
    v1/v2 set is split per engine and the per-collection result dicts are MERGED
    (union of collection-keyed dicts, each in its engine's native score units;
    cross-engine ranking is core-v2/6). An explicit conflicting ``engine`` still
    raises ``EngineMismatchError`` before any I/O. ``rerank`` overrides
    ``[core.v2.rerank] enabled`` for this call; it is forwarded only when
    routing to the v2 impl — v1 has no rerank concept and no such param.
    ``ranking`` names the cross-source rank order (``dense``/``hybrid``) for this
    call, overriding ``[core.v2.ranking] mode``; it is likewise v2-only, and a v1
    collection answers it with a ``ranking`` block saying the mode was not
    applied rather than letting cosine-ordered rows read as fused ones.
    ``presentation_floor`` guides v2 hybrid admission and rerank protection.
    Public callers still apply their own floor to the returned scores.
    ``changed_since``/``git_provenance``/``git_line_blame`` are v2-only for the
    same reason (v1 ignores them entirely, so its behaviour is unchanged).
    ``git_rerank`` is their scoring counterpart — a bool here, converted to the
    v2 re-rank options from ``[core.v1.search]`` only when it is on.

    A collection with an unrecognized manifest ``version`` marker is dropped
    from ``_group_names_by_engine``'s per-engine groups (a warning is logged),
    but unlike ``status()``/``inspect()`` — which return plain lists with no
    per-item error slot and so purely omit it — this function's return type is
    a dict keyed by collection name, so it surfaces the collection back as a
    ``{"error": <message>}`` entry instead of letting it vanish with no key at
    all.
    """

    # Refuse a blank query before any engine sees it. Both engines used to
    # answer one: v1 returned its 20 nearest neighbours (nothing is nearer than
    # anything else), v2 raised on the empty text's missing vector and reported
    # it as a collection failure. One predicate here covers CLI, MCP and any
    # later caller — a guard in one surface would leave the others answering.
    if not query or not query.strip():
        raise EmptyQueryError()

    def _run(version: EngineVersion, cfgs: Optional[List[Any]]) -> Dict[str, Any]:
        rerank_kwargs = (
            {"rerank": rerank} if version == "2" and rerank is not None else {}
        )
        ranking_kwargs: Dict[str, Any] = {}
        if version == "2":
            if ranking is not None:
                ranking_kwargs["ranking"] = ranking
            if presentation_floor is not None:
                ranking_kwargs["presentation_floor"] = presentation_floor
        git_kwargs = (
            {
                "changed_since": changed_since,
                "git_provenance": git_provenance,
                "git_line_blame": git_line_blame,
                "git_rerank": _git_rerank_options(git_rerank),
            }
            if version == "2"
            else {}
        )
        out: Dict[str, Any] = _engine_impl(version).search(
            query,
            configs=cfgs,
            max_chunks=max_chunks,
            max_docs=max_docs,
            score_threshold=score_threshold,
            include_full_text=include_full_text,
            include_all_chunks=include_all_chunks,
            include_matched_chunks=include_matched_chunks,
            collections_path=collections_path,
            **rerank_kwargs,
            **ranking_kwargs,
            **git_kwargs,
        )
        if changed_since is not None and version != "2":
            # v1 ignores the git options (documented) — say so per collection
            # instead of handing back silently unfiltered rows (#279 review).
            for entry in out.values():
                if isinstance(entry, dict) and "error" not in entry:
                    entry.setdefault(
                        "gitFilter",
                        {
                            "ref": changed_since,
                            "applied": False,
                            "reason": "v1-engine",
                        },
                    )
        if git_rerank and version != "2":
            # Same rule for the re-rank: an unranked v1 result set under a
            # requested re-rank says so rather than looking ranked (#144).
            for entry in out.values():
                if isinstance(entry, dict) and "error" not in entry:
                    entry.setdefault(
                        "gitRerank",
                        {"applied": False, "reason": "v1-engine"},
                    )
        if ranking is not None and version != "2":
            # A v1 collection has no fused order: its rows are distance-ordered,
            # so a caller who asked for hybrid must not read them as fused.
            for entry in out.values():
                if isinstance(entry, dict) and "error" not in entry:
                    entry.setdefault(
                        "ranking",
                        {"mode": ranking, "applied": False, "reason": "v1-engine"},
                    )
        if version != "2":
            # And for the two annotations: v1 has no git blocks at all, so a
            # requested provenance/blame that silently produced none reads as
            # "this file has no commit" rather than "this engine cannot tell"
            # (dogfood M7).
            for key, requested in (
                ("gitProvenance", git_provenance),
                ("gitLineBlame", git_line_blame),
            ):
                if not requested:
                    continue
                for entry in out.values():
                    if isinstance(entry, dict) and "error" not in entry:
                        entry.setdefault(key, {"applied": False, "reason": "v1-engine"})
        return out

    names = (
        [getattr(cfg, "name", cfg) for cfg in configs]
        if configs
        else _existing_collection_names(collections_path)
    )
    if configs:
        # An explicitly requested collection that could not be recovered must
        # fail loud rather than come back as a bare "not found".
        _recover(_collections_base(collections_path), names, strict=True)
    # An unfiltered read reports every quarantined collection; an explicit one
    # only explains the names it was asked for.
    preserved_scope = names if configs else None
    if engine is not None:
        result = _run(
            _resolve_existing_engine(engine, names, collections_path), configs
        )
        _surface_preserved(_collections_base(collections_path), result, preserved_scope)
        if include_freshness:
            _attach_freshness(result, collections_path)
        return result

    groups, omitted = _group_names_by_engine(names, collections_path)
    if len(groups) <= 1:
        # Use the survivor group's OWN names (defaulting to [], not the raw
        # `configs`/`names`) — an omitted name must never reach v1 this way.
        version, grp_names = next(iter(groups.items()), (_DEFAULT_ENGINE, []))
        result = _run(version, _configs_for_group(configs, grp_names))
        result.update({name: {"error": msg} for name, msg in omitted.items()})
        _surface_preserved(_collections_base(collections_path), result, preserved_scope)
        if include_freshness:
            _attach_freshness(result, collections_path)
        return result

    merged: Dict[str, Any] = {}
    for grp_version, grp_names in sorted(groups.items()):
        merged.update(_run(grp_version, _configs_for_group(configs, grp_names)))
    merged.update({name: {"error": msg} for name, msg in omitted.items()})
    _surface_preserved(_collections_base(collections_path), merged, preserved_scope)
    if include_freshness:
        _attach_freshness(merged, collections_path)
    return merged


def expand(
    reference: str,
    *,
    before: int = 1,
    after: int = 1,
    max_chunks: Optional[int] = None,
    max_chars: Optional[int] = None,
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
    if not collection_dir.is_dir() or not manifest_path.is_file():
        raise StaleReferenceError(
            reason="collection-missing",
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
        )

    try:
        version = detect_engine_version(collection_dir)
    except UnknownEngineVersionError as exc:
        raise StaleReferenceError(
            reason="collection-unusable",
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        reason = (
            "collection-missing"
            if not manifest_path.is_file()
            else "collection-unusable"
        )
        raise StaleReferenceError(
            reason=reason,
            collection=ref.collection,
            reference=reference,
            document_id=ref.document_id,
            chunk=ref.chunk,
            detail=str(exc),
        ) from exc

    window = _engine_impl(version).expand_document(
        ref.collection, ref.document_id, collections_path=str(base)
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

    return build_expand_payload(
        window,
        reference=reference,
        ref=ref,
        before=before,
        after=after,
        max_chunks=max_chunks,
        max_chars=max_chars,
    )


def status(
    collection_names: Optional[List[str]] = None,
    *,
    include_index_size: bool = False,
    collections_path: Optional[str] = None,
    engine: Optional[str] = None,
    include_freshness: bool = False,
) -> List[Any]:
    """Collection status, routing/merging per the collection's engine (R2)."""

    def _run(version: EngineVersion, names: Optional[List[str]]) -> Any:
        statuses = _coerce_status(
            version,
            _engine_impl(version).status(
                collection_names=names,
                include_index_size=include_index_size,
                collections_path=collections_path,
            ),
        )
        if include_freshness:
            for entry in statuses:
                entry.freshness = _freshness_for(entry.name, collections_path)
        return statuses

    if collection_names:
        _recover(_collections_base(collections_path), collection_names, strict=True)
    resolved = collection_names or _existing_collection_names(collections_path)
    if engine is not None:
        return _run(
            _resolve_existing_engine(engine, resolved, collections_path),
            collection_names,
        )

    groups, _omitted = _group_names_by_engine(resolved, collections_path)
    if len(groups) <= 1:
        # Use the survivor group's OWN names (defaulting to [], not the raw
        # `collection_names`) — an omitted name must never reach v1 this way.
        version, names_for_group = next(iter(groups.items()), (_DEFAULT_ENGINE, []))
        return _run(version, names_for_group)

    out: List[Any] = []
    for grp_version, grp_names in sorted(groups.items()):
        out.extend(_run(grp_version, grp_names))
    return out


def inspect(
    collection_names: Optional[List[str]] = None,
    *,
    include_index_size: bool = False,
    collections_path: Optional[str] = None,
    engine: Optional[str] = None,
) -> List[Any]:
    """Detailed collection inspection, routing/merging per engine (R2)."""

    def _run(version: EngineVersion, names: Optional[List[str]]) -> Any:
        infos = _coerce_info(
            version,
            _engine_impl(version).inspect(
                collection_names=names,
                include_index_size=include_index_size,
                collections_path=collections_path,
            ),
        )
        for info in infos:
            # Freshness is engine-agnostic reporting, so it is attached HERE
            # rather than in either engine's inspect (#146 slice 1).
            info.freshness = _freshness_for(info.name, collections_path)
        return infos

    if collection_names:
        _recover(_collections_base(collections_path), collection_names, strict=True)
    resolved = collection_names or _existing_collection_names(collections_path)
    if engine is not None:
        return _run(
            _resolve_existing_engine(engine, resolved, collections_path),
            collection_names,
        )

    groups, _omitted = _group_names_by_engine(resolved, collections_path)
    if len(groups) <= 1:
        # Use the survivor group's OWN names (defaulting to [], not the raw
        # `collection_names`) — an omitted name must never reach v1 this way.
        version, names_for_group = next(iter(groups.items()), (_DEFAULT_ENGINE, []))
        return _run(version, names_for_group)

    out: List[Any] = []
    for grp_version, grp_names in sorted(groups.items()):
        out.extend(_run(grp_version, grp_names))
    return out


def __getattr__(name: str) -> Any:
    """Lazily re-export the shared v1 types (mirrors the v1 facade pattern)."""
    if name in _SHARED_TYPES:
        from indexed.core.v1.engine import services

        return getattr(services, name)
    raise AttributeError(f"module 'indexed.core.engine' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(_EXPORTS)


if TYPE_CHECKING:  # help type-checkers/IDEs see the re-exported names
    from indexed.core.v1.engine.services import (  # noqa: F401
        CollectionInfo,
        CollectionStatus,
        InspectService,
        PhasedProgressCallback,
        SearchService,
        SourceConfig,
    )


__all__ = sorted(_EXPORTS)
