"""Shared path + config resolution for the v2 engine (core-v2/2c).

Small helpers used by ingestion / retrieval / services. Imports only
``config``/``config_models`` (+ stdlib) — never ``core.v1`` and never
LlamaIndex — so it stays import-cheap and obeys the core/v2 import rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from loguru import logger

from indexed.config.collection_names import internal_collection_name
from indexed.config.errors import ConfigValidationError
from indexed.config.path_utils import get_by_path

if TYPE_CHECKING:
    from indexed.config import ConfigService
    from indexed.core.v2.config_models import (
        CoreV2EmbeddingConfig,
        CoreV2RankingConfig,
        CoreV2RerankConfig,
        CoreV2SearchConfig,
        CoreV2StorageConfig,
    )


def collections_base(collections_path: Optional[str]) -> Path:
    """Resolve the collections directory (mirrors v1's default resolution).

    An explicit ``collections_path`` wins; otherwise the active storage
    resolver decides — the same source v1's ``get_default_collections_path``
    uses, reached through ``indexed.config`` (allowed) rather than importing
    ``core.v1``.
    """
    if collections_path:
        return Path(collections_path)
    try:
        from indexed.config import get_config

        return Path(get_config().resolver.get_collections_path())
    except Exception:
        return Path.home() / ".indexed" / "data" / "collections"


def resolve_embedding_config() -> "CoreV2EmbeddingConfig":
    """The bound ``[core.v2.embedding]`` config, or its defaults.

    Mirrors the MCP ``_get_config`` fallback: a direct service/test call that
    never registered the spec still gets a valid default config.
    """
    from indexed.core.v2.config_models import CoreV2EmbeddingConfig

    try:
        from indexed.config import get_config

        return get_config().bind().get(CoreV2EmbeddingConfig)
    except ConfigValidationError as exc:
        if exc.path == "core.v2.embedding":
            raise
        return CoreV2EmbeddingConfig()
    except Exception:
        return CoreV2EmbeddingConfig()


def resolve_storage_config() -> "CoreV2StorageConfig":
    """The bound ``[core.v2.storage]`` config, or its default (``simple``)."""
    from indexed.core.v2.config_models import CoreV2StorageConfig

    try:
        from indexed.config import get_config

        return get_config().bind().get(CoreV2StorageConfig)
    except ConfigValidationError as exc:
        if exc.path == "core.v2.storage":
            raise
        return CoreV2StorageConfig()
    except Exception:
        return CoreV2StorageConfig()


def resolve_search_config(
    config_service: "ConfigService | None" = None,
) -> "CoreV2SearchConfig":
    """The bound ``[core.v2.search]`` config, or its defaults."""
    from indexed.core.v2.config_models import CoreV2SearchConfig

    try:
        from indexed.config import get_config

        config = config_service if config_service is not None else get_config()
        provider = config.bind()
        if get_by_path(provider.raw, "core.v1.search.score_threshold") is not None:
            logger.warning(
                "core.v1.search.score_threshold is retired. "
                "Set core.v2.search.score_threshold to a minimum cosine similarity."
            )
        return provider.get(CoreV2SearchConfig)
    except ConfigValidationError as exc:
        if exc.path == "core.v2.search":
            raise
        return CoreV2SearchConfig()
    except Exception:
        return CoreV2SearchConfig()


def resolve_rerank_config() -> "CoreV2RerankConfig":
    """The bound ``[core.v2.rerank]`` config, or its defaults (disabled).

    A direct service/test call that never registered the spec still gets the
    default (``enabled=False``) — so the zero-cost, no-CrossEncoder path holds.
    """
    from indexed.core.v2.config_models import CoreV2RerankConfig

    try:
        from indexed.config import get_config

        return get_config().bind().get(CoreV2RerankConfig)
    except ConfigValidationError as exc:
        if exc.path == "core.v2.rerank":
            raise
        return CoreV2RerankConfig()
    except Exception:
        return CoreV2RerankConfig()


def resolve_ranking_config() -> "CoreV2RankingConfig":
    """The bound ``[core.v2.ranking]`` config, or its default (``hybrid``)."""
    from indexed.core.v2.config_models import CoreV2RankingConfig

    try:
        from indexed.config import get_config

        return get_config().bind().get(CoreV2RankingConfig)
    except ConfigValidationError as exc:
        if exc.path == "core.v2.ranking":
            raise
        return CoreV2RankingConfig()
    except Exception:
        return CoreV2RankingConfig()


def is_v2_collection(collection_dir: Path) -> bool:
    """True when ``collection_dir`` holds a readable v2 manifest (``version:"2"``)."""
    manifest_path = collection_dir / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return isinstance(raw, dict) and raw.get("version") == "2"


def discover_v2_collections(base: Path) -> list[str]:
    """Names of on-disk v2 collections under ``base`` (sorted, tmp/trash excluded).

    Also the v2 engine's recovery gate: generations stranded by an interrupted
    swap are resolved first (:mod:`indexed.core.recovery`), so a collection
    whose canonical directory a crash left missing is restored — and therefore
    discoverable — instead of staying invisible forever.
    """
    if not base.is_dir():
        return []
    from indexed.core.recovery import recover_stranded

    recover_stranded(base)
    names: list[str] = []
    for child in sorted(base.iterdir()):
        if (
            child.is_symlink()
            or not child.is_dir()
            or internal_collection_name(child.name)
        ):
            continue
        if is_v2_collection(child):
            names.append(child.name)
    return names


__all__ = [
    "collections_base",
    "discover_v2_collections",
    "is_v2_collection",
    "resolve_embedding_config",
    "resolve_ranking_config",
    "resolve_rerank_config",
    "resolve_search_config",
    "resolve_storage_config",
]
