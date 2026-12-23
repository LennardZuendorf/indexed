"""Convert legacy persisted chunks through an explicit, guarded upgrade."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, List, Optional

from loguru import logger

from indexed.core.collection_guard import (
    MIGRATION_FIELD,
    assert_files_source_root,
    assert_relocation_inactive,
    collection_guard,
    migration_backup_path,
    migration_staging_path,
    path_exists,
    validate_collection_name,
)
from indexed.core.errors import CoreV2Error
from indexed.core.v2._common import collections_base, resolve_embedding_config
from indexed.core.v2.ingestion import (
    _document_hash,
    _json_dumps,
    _json_loads,
    _latest_modified_time,
    _read_documents,
)
from indexed.core.v2.migration_disk import (
    directory_fingerprint,
    files_scope_is_known,
    rename_exclusive,
    sync_directory,
    sync_tree,
    tracker_state,
)


def _purge_backup_dir(backup_dir: Path) -> bool:
    shutil.rmtree(backup_dir, ignore_errors=True)
    purged = not path_exists(backup_dir)
    if not purged:
        logger.warning(f"migration: residual backup directory at '{backup_dir}'")
    return purged


@dataclass(frozen=True)
class MigrationResult:
    """Outcome of a migration, read-only preview, or standalone backup purge."""

    name: str
    action: str
    dry_run: bool
    from_source: bool
    number_of_documents: int
    number_of_chunks: int
    embedding_model: str
    vector_store: str
    backup_path: Optional[str]
    backup_purged: bool
    validated: bool
    probe_query: Optional[str] = None


def migrate(
    name: str,
    *,
    collections_path: Optional[str] = None,
    dry_run: bool = False,
    from_source: bool = False,
    purge_backup: bool = False,
    manifest_factory: Optional[Callable[[Any, str], Any]] = None,
) -> MigrationResult:
    """Explicitly convert a legacy collection in its resolved store."""
    validate_collection_name(name)
    if (dry_run and from_source) or (purge_backup and (dry_run or from_source)):
        raise CoreV2Error("Use --dry-run, --from-source and --purge-backup separately.")
    if from_source and manifest_factory is None:
        raise CoreV2Error("--from-source requires a manifest_factory.")
    canonical = collections_base(collections_path) / name
    with nullcontext() if dry_run else collection_guard(canonical):
        return _migrate_locked(
            canonical,
            dry_run=dry_run,
            purge_backup=purge_backup,
            manifest_factory=manifest_factory if from_source else None,
        )


def _migrate_locked(
    canonical: Path,
    *,
    dry_run: bool,
    purge_backup: bool,
    manifest_factory: Optional[Callable[[Any, str], Any]],
) -> MigrationResult:
    from indexed.core.versioning import detect_engine_version

    name = canonical.name
    backup = migration_backup_path(canonical)
    staging = migration_staging_path(canonical)
    manifest_path = canonical / "manifest.json"
    if (
        staging.parent.is_symlink()
        or canonical.is_symlink()
        or manifest_path.is_symlink()
        or staging.is_symlink()
        or backup.is_symlink()
    ):
        raise CoreV2Error(f"Cannot migrate '{name}' through a symlink.")

    assert_relocation_inactive(canonical)
    if path_exists(staging) or (not path_exists(canonical) and path_exists(backup)):
        if manifest_factory is not None:
            raise _interrupted_migration(staging, canonical, backup)
        if not (dry_run or purge_backup or path_exists(canonical)):
            return _resume_publication(staging, canonical, backup)
        raise _interrupted_migration(staging, canonical, backup)
    if not manifest_path.is_file():
        raise CoreV2Error(
            f"Collection '{name}' does not exist or has no readable manifest."
        )
    version = detect_engine_version(canonical)
    if version == "2":
        if purge_backup:
            return _purge_verified(canonical, backup)
        raise CoreV2Error(
            f"Collection '{name}' is already a v2 collection; nothing to migrate."
        )
    if purge_backup:
        raise CoreV2Error("--purge-backup requires a completed migration.")
    if path_exists(backup):
        raise CoreV2Error(
            f"A backup already exists at '{backup}'. Keep it and move it aside "
            "only after verifying its ownership before retrying."
        )

    source_digest = None if dry_run else directory_fingerprint(canonical)
    raw = _json_loads(manifest_path.read_text(encoding="utf-8"))
    reader = raw.get("reader") or {}
    if not isinstance(reader, dict):
        raise CoreV2Error(f"Collection '{name}' has an invalid source manifest.")
    from_source = manifest_factory is not None
    if manifest_factory is None:
        documents = _load_v1_documents(canonical)
        _check_legacy_totals(raw, documents)
        state = tracker_state(canonical, {doc["id"] for doc in documents})
    else:
        if not files_scope_is_known(reader):
            raise CoreV2Error(
                "Cannot prove the recorded source scope for --from-source. "
                "Migrate the saved snapshot or rebuild under a new name with explicit filters."
            )
        assert_files_source_root(reader)
        documents, state = _read_documents_from_source(raw, manifest_factory)
    docs = len(documents)
    chunks = sum(len(doc["chunks"]) for doc in documents)
    embed_config = resolve_embedding_config()
    model = embed_config.model_name
    if not docs or not chunks:
        raise CoreV2Error(
            f"No documents with searchable chunks to migrate for '{name}'."
        )
    if dry_run:
        return MigrationResult(
            name=name,
            action="dry-run",
            dry_run=True,
            from_source=False,
            number_of_documents=docs,
            number_of_chunks=chunks,
            embedding_model=model,
            vector_store="simple",
            backup_path=str(backup),
            backup_purged=False,
            validated=False,
        )

    assert source_digest is not None
    staging.mkdir(parents=True, exist_ok=False)
    try:
        built_docs, built_chunks = _build_v2_staging(
            staging,
            name,
            documents,
            reader,
            raw.get("createdTime"),
            raw.get("lastModifiedDocumentTime"),
            embed_config,
        )
        if (built_docs, built_chunks) != (docs, chunks):
            raise CoreV2Error(
                "Migration validation failed: staged document or chunk count mismatch."
            )
        probe_query = _probe_query_from(documents)
        _validate_migration(staging, documents, probe_query)
        if state is not None and files_scope_is_known(reader):
            (staging / "state.json").write_bytes(state)
        built_manifest = staging / "manifest.json"
        built = _json_loads(built_manifest.read_text(encoding="utf-8"))
        built[MIGRATION_FIELD] = {
            "backupSha256": source_digest,
            "stagedSha256": directory_fingerprint(staging / "storage"),
            "trackerSha256": hashlib.sha256(state).hexdigest()
            if state is not None
            else None,
            "liveScope": (
                files_scope_is_known(reader)
                and reader.get("changeTracking") != "none"
                and state is not None
            ),
            "fromSource": from_source,
        }
        built_manifest.write_text(_json_dumps(built), encoding="utf-8")
        sync_tree(staging)
        if directory_fingerprint(canonical) != source_digest:
            raise CoreV2Error(
                f"Collection '{name}' changed during migration. Retry with other writers stopped."
            )
        rename_exclusive(canonical, backup)
    except Exception:
        if path_exists(canonical) and not path_exists(backup):
            shutil.rmtree(staging, ignore_errors=True)
        raise

    try:
        sync_directory(backup.parent)
        _swap(staging, canonical)
    except Exception as exc:
        # Keep a late destination collision and the verified backup intact.
        if not path_exists(canonical):
            try:
                rename_exclusive(backup, canonical)
                sync_directory(canonical.parent)
            except OSError as rollback_error:
                raise _interrupted_migration(
                    staging, canonical, backup
                ) from rollback_error
            shutil.rmtree(staging, ignore_errors=True)
            raise
        raise _interrupted_migration(staging, canonical, backup) from exc
    return MigrationResult(
        name=name,
        action="migrate",
        dry_run=False,
        from_source=from_source,
        number_of_documents=docs,
        number_of_chunks=chunks,
        embedding_model=model,
        vector_store="simple",
        backup_path=str(backup),
        backup_purged=False,
        validated=True,
        probe_query=probe_query,
    )


def _interrupted_migration(staging: Path, canonical: Path, backup: Path) -> CoreV2Error:
    if path_exists(canonical) and not path_exists(backup):
        return CoreV2Error(
            f"The original collection is still at '{canonical}'. With other "
            f"writers stopped, retain the unpublished staging directory '{staging}' "
            "under a separate path before retrying migration."
        )
    if not path_exists(canonical) and not path_exists(staging):
        return CoreV2Error(
            f"Only the backup at '{backup}' remains. Verify its contents, then "
            f"restore it to the vacant path '{canonical}' before retrying migration."
        )
    return CoreV2Error(
        f"Migration state for '{canonical.name}' requires review. Keep '{staging}' "
        f"and '{backup}'. If '{canonical}' is absent, retry the explicit offline "
        "migration. If ownership cannot be verified, preserve the staging and "
        "backup directories separately before restoring an independently verified copy."
    )


def _matching_backup(raw: dict, backup: Path) -> bool:
    record = raw.get(MIGRATION_FIELD)
    return (
        isinstance(record, dict)
        and isinstance(record.get("backupSha256"), str)
        and directory_fingerprint(backup) == record["backupSha256"]
    )


def _resume_publication(
    staging: Path, canonical: Path, backup: Path
) -> MigrationResult:
    from indexed.core.v2.manifest import V2Manifest

    try:
        manifest_path = staging / "manifest.json"
        if manifest_path.is_symlink():
            raise _interrupted_migration(staging, canonical, backup)
        raw = _json_loads(manifest_path.read_text(encoding="utf-8"))
        manifest = V2Manifest.from_disk(raw)
        if manifest.collection_name != canonical.name or not _matching_backup(
            raw, backup
        ):
            raise _interrupted_migration(staging, canonical, backup)
        if directory_fingerprint(staging / "storage") != raw[MIGRATION_FIELD].get(
            "stagedSha256"
        ):
            raise _interrupted_migration(staging, canonical, backup)
        if raw[MIGRATION_FIELD].get("liveScope"):
            state_path = staging / "state.json"
            if state_path.is_symlink() or hashlib.sha256(
                state_path.read_bytes()
            ).hexdigest() != raw[MIGRATION_FIELD].get("trackerSha256"):
                raise _interrupted_migration(staging, canonical, backup)
        context = _load_staged_context(staging, manifest)
        if len(context.docstore.docs) != manifest.number_of_chunks:
            raise _interrupted_migration(staging, canonical, backup)
        if not _probe_search(staging.parent, staging.name, "migration verification"):
            raise _interrupted_migration(staging, canonical, backup)
    except (OSError, ValueError, CoreV2Error) as exc:
        raise _interrupted_migration(staging, canonical, backup) from exc
    _swap(staging, canonical)
    return MigrationResult(
        name=canonical.name,
        action="migrate",
        dry_run=False,
        from_source=raw[MIGRATION_FIELD]["fromSource"],
        number_of_documents=manifest.number_of_documents,
        number_of_chunks=manifest.number_of_chunks,
        embedding_model=manifest.engine.embedding.model,
        vector_store=manifest.engine.vector_store,
        backup_path=str(backup),
        backup_purged=False,
        validated=True,
    )


def _purge_verified(canonical: Path, backup: Path) -> MigrationResult:
    from indexed.core.v2.manifest import V2Manifest

    if not path_exists(backup):
        raise CoreV2Error(
            f"No backup to purge for '{canonical.name}'; expected '{backup}'."
        )
    raw = _json_loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    manifest = V2Manifest.from_disk(raw)
    if manifest.collection_name != canonical.name or not _matching_backup(raw, backup):
        raise CoreV2Error(
            f"Cannot verify '{backup}' belongs to this v2 collection. "
            "Keep the backup for manual review."
        )
    try:
        _verify_current_index(canonical, manifest)
    except Exception as exc:
        raise CoreV2Error(
            f"Cannot verify the current v2 index at '{canonical}'. "
            f"The backup at '{backup}' was kept."
        ) from exc
    purged = _purge_backup_dir(backup)
    return MigrationResult(
        name=canonical.name,
        action="purge-backup",
        dry_run=False,
        from_source=False,
        number_of_documents=0,
        number_of_chunks=0,
        embedding_model=manifest.engine.embedding.model,
        vector_store=manifest.engine.vector_store,
        backup_path=None if purged else str(backup),
        backup_purged=purged,
        validated=False,
    )


def _verify_current_index(canonical: Path, manifest: Any) -> None:
    from llama_index.core.data_structs import IndexDict
    from llama_index.core.vector_stores.simple import SimpleVectorStore

    storage = canonical / "storage"
    if storage.is_symlink() or any(path.is_symlink() for path in storage.iterdir()):
        raise CoreV2Error("A v2 storage component is a symlink.")
    context = _load_staged_context(canonical, manifest)
    structures = context.index_store.index_structs()
    vector_store = context.vector_store
    if (
        len(structures) != 1
        or not isinstance(structures[0], IndexDict)
        or not isinstance(vector_store, SimpleVectorStore)
    ):
        raise CoreV2Error("The v2 index structure or vector store is invalid.")
    documents = set(context.docstore.docs)
    nodes = structures[0].nodes_dict
    vectors = vector_store.data.embedding_dict
    if (
        len(documents) != manifest.number_of_chunks
        or set(nodes.values()) != documents
        or nodes.keys() != vectors.keys()
        or any(
            len(vector) != manifest.engine.embedding.dimension
            for vector in vectors.values()
        )
    ):
        raise CoreV2Error("The v2 index, document and vector stores disagree.")


def _swap(staging: Path, dest: Path) -> None:
    rename_exclusive(staging, dest)
    sync_directory(dest.parent)
    sync_directory(staging.parent)


def _load_v1_documents(collection_dir: Path) -> List[dict[str, Any]]:
    """Read the saved document/chunk records without skipping malformed data."""
    from indexed.protocols.models import ConvertedDocument

    docs_dir = collection_dir / "documents"
    if docs_dir.is_symlink() or not docs_dir.is_dir():
        raise CoreV2Error(f"Stored documents are missing from '{collection_dir}'.")
    documents: List[dict[str, Any]] = []
    ids: set[str] = set()
    for doc_file in sorted(docs_dir.glob("*.json")):
        try:
            if doc_file.is_symlink() or not doc_file.is_file():
                raise ValueError("expected a stored document file")
            raw = ConvertedDocument.model_validate_json(doc_file.read_bytes()).to_disk()
            if not raw["id"] or raw["id"] in ids:
                raise ValueError("missing or duplicate document ID")
        except (OSError, ValueError) as exc:
            raise CoreV2Error(
                f"Could not read stored document '{doc_file.name}' while migrating: {exc}"
            ) from exc
        ids.add(raw["id"])
        documents.append(raw)
    return documents


def _check_legacy_totals(raw: dict, documents: list[dict]) -> None:
    for label, recorded, actual in (
        ("document", raw.get("numberOfDocuments"), len(documents)),
        (
            "chunk",
            raw.get("numberOfChunks"),
            sum(len(doc["chunks"]) for doc in documents),
        ),
    ):
        if recorded is not None and (type(recorded) is not int or recorded != actual):
            raise CoreV2Error(
                f"Migration validation failed: {label} count mismatch "
                f"(v1 recorded {recorded}, saved {actual})."
            )


def _read_documents_from_source(
    v1_raw: dict[str, Any], manifest_factory: Callable[[Any, str], Any]
) -> tuple[List[dict[str, Any]], bytes | None]:
    from indexed.protocols import Manifest

    manifest = Manifest.from_disk(v1_raw)
    # A files reader with no tracker opens the full recorded scope.
    with tempfile.TemporaryDirectory(prefix="indexed-migrate-") as tmp_state:
        run = manifest_factory(manifest, tmp_state)
        documents = _read_documents(run.reader, run.converter)
        if run.post_run is not None:
            run.post_run()
        return documents, tracker_state(
            Path(tmp_state), {doc["id"] for doc in documents}
        )


def _build_v2_staging(
    staging: Path,
    name: str,
    documents: List[dict[str, Any]],
    reader_block: dict[str, Any],
    created_time: Optional[str],
    last_modified_default: Optional[str],
    embed_config: Any,
) -> tuple[int, int]:
    """Embed ``documents`` and persist a complete v2 collection into ``staging``.

    Mirrors ``ingestion._create_one`` (explicit embed model,
    ``transformations=[embed_model]`` only so pre-chunked nodes are never
    re-split, per-doc content hashes recorded as the upsert basis) but sources
    documents from the caller instead of a live connector. The v1 ``reader``
    block is REUSED verbatim so a future v2 ``update``'s ``from_manifest``
    dispatch keeps working; ``createdTime`` is preserved. Returns
    ``(number_of_documents, number_of_chunks)``.
    """
    from llama_index.core import VectorStoreIndex

    from indexed.core.v2.adapter import to_nodes
    from indexed.core.v2.embedding.local import (
        build_embed_model,
        embed_content_only,
        probe_dimension,
    )
    from indexed.core.v2.manifest import V2Manifest
    from indexed.core.v2.stores import new_storage_context, persist
    from indexed.protocols.models import ReaderDetails

    nodes: list[Any] = []
    for doc in documents:
        nodes.extend(to_nodes(doc, name))

    embed_model = build_embed_model(embed_config)
    dimension = probe_dimension(embed_model)

    # Content-only vectors: node text is the migrated payload, so the leading
    # source path stays in ``text`` and only the vector changes (#403).
    embed_content_only(nodes, embed_model)

    storage_context = new_storage_context()
    VectorStoreIndex(
        nodes,
        storage_context=storage_context,
        embed_model=embed_model,
        transformations=[embed_model],
    )
    for doc in documents:
        storage_context.docstore.set_document_hash(doc["id"], _document_hash(doc))

    now = datetime.now(timezone.utc).isoformat()
    last_modified = _latest_modified_time(
        documents, default=last_modified_default or now
    )

    manifest = V2Manifest.new(
        collection_name=name,
        reader=ReaderDetails.model_validate(reader_block or {"type": "unknown"}),
        embedding_model=embed_config.model_name,
        dimension=dimension,
        created_time=created_time or now,
        updated_time=now,
        last_modified_document_time=last_modified,
        number_of_documents=len(documents),
        number_of_chunks=len(nodes),
    )

    persist(storage_context, staging / "storage")
    (staging / "manifest.json").write_text(
        _json_dumps(manifest.to_disk()), encoding="utf-8"
    )
    return len(documents), len(nodes)


def _load_staged_context(staging: Path, manifest: Any):
    from indexed.core.v2.stores import load_storage_context

    return load_storage_context(staging / "storage", manifest)


def _validate_migration(staging: Path, documents: List[dict], probe_query: str) -> None:
    from indexed.core.v2.adapter import to_nodes
    from indexed.core.v2.manifest import V2Manifest

    manifest = V2Manifest.from_disk(
        _json_loads((staging / "manifest.json").read_text(encoding="utf-8"))
    )
    context = _load_staged_context(staging, manifest)
    expected = {
        node.node_id: node.text
        for document in documents
        for node in to_nodes(document, manifest.collection_name)
    }
    recorded = {
        key: getattr(node, "text", None) for key, node in context.docstore.docs.items()
    }
    if expected != recorded:
        raise CoreV2Error("Migration validation failed: saved document chunks changed.")
    if not _probe_search(staging.parent, staging.name, probe_query):
        raise CoreV2Error(
            "Migration validation failed: probe search returned no results."
        )


def _probe_search(base: Path, staged_name: str, query: str) -> bool:
    """Retriever-only probe against the staged collection (loads + retrieves).

    Reuses the tested ``retrieval.search`` path with an EXPLICIT config naming
    the staging dir (explicit configs bypass tmp/trash discovery exclusion), so
    the probe exercises the real load-from-manifest + store-dispatch + retriever
    flow. A load failure surfaces as a per-collection ``{"error": ...}`` entry,
    which is raised as a validation failure.
    """
    from indexed.core.v2 import retrieval
    from indexed.protocols import SourceConfig

    cfg = SourceConfig(name=staged_name, type="localFiles", base_url_or_path="")
    result = retrieval.search(query, configs=[cfg], collections_path=str(base))
    entry = result.get(staged_name) or {}
    if "error" in entry:
        raise CoreV2Error(f"Migration validation probe search failed: {entry['error']}")
    return bool(entry.get("results"))


def _probe_query_from(documents: List[dict[str, Any]]) -> str:
    """Derive a probe query from the corpus (first non-empty chunk text).

    The retriever returns up to k nodes regardless of similarity, so any query
    over a non-empty collection yields results; deriving it from real content
    keeps the probe meaningful. Falls back to a constant if no chunk text exists.
    """
    for doc in documents:
        for chunk in doc.get("chunks") or []:
            text = str(chunk.get("indexedData", "")).strip()
            if text:
                return text[:200]
    return "probe"


__all__ = ["MigrationResult", "migrate"]
