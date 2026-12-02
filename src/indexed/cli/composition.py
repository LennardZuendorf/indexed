"""App composition root — the single wiring site that binds connectors to core.

This module is the ONLY place the app assembles configuration, the connector
registry, and the two callables the core facade needs:

- ``connector_factory`` (create-time)  — build a connector from a SourceConfig
- ``manifest_factory``  (update-time)  — rebuild a connector from its manifest
  by dispatching to the connector's own ``from_manifest``.

It replaces the former ``bootstrap.py`` + ``runtime.py`` + ``connector_wiring.py``
trio. Connector/core imports stay lazy so CLI startup remains <1s.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Type

from indexed.config import (
    ConfigService,
    StorageMode,
    get_caches_path,
    get_collections_path,
    get_config,
    get_global_root,
    reload,
)
from indexed.config.collections_registry import CollectionRegistry, WorkspacePointers
from indexed.config.errors import ConfigurationError
from indexed.config.workspace_selection import (
    WorkspaceSelection,
    find_definition,
    load_selection,
)
from indexed.protocols import BaseConnector, ConnectorRun, Manifest, SourceConfig

from indexed.core.v1.engine.persisters.disk_persister import DiskPersister


# --- config registration ------------------------------------------------------


def register_app_config(config_service: ConfigService) -> None:
    """Register all config specs — idempotent, raises on failure."""
    from indexed.core.facade_config import CoreEngineConfig
    from indexed.core.v1.config_models import (
        CoreV1EmbeddingConfig,
        CoreV1IndexingConfig,
        CoreV1SearchConfig,
        CoreV1StorageConfig,
        MCPConfig,
    )
    from indexed.core.v2.config_models import (
        CoreV2EmbeddingConfig,
        CoreV2RankingConfig,
        CoreV2RerankConfig,
        CoreV2SearchConfig,
    )
    from indexed.connectors.confluence.schema import ConfluenceCloudConfig
    from indexed.connectors.files.schema import FileSystemConfig
    from indexed.connectors.jira.schema import JiraCloudConfig
    from indexed.connectors.outline.schema import OutlineConfig
    from indexed.connectors.github.schema import GitHubConfig
    from .watch_config import WatchConfig

    # ``[core] engine`` — default engine for NEW collections (R3). Registered at
    # path ``core``; the model ignores the ``core.v1.*``/``core.v2.*`` extras.
    config_service.register(CoreEngineConfig, path="core")
    config_service.register(CoreV1IndexingConfig, path="core.v1.indexing")
    config_service.register(CoreV1SearchConfig, path="core.v1.search")
    config_service.register(CoreV1StorageConfig, path="core.v1.storage")
    config_service.register(CoreV1EmbeddingConfig, path="core.v1.embedding")
    config_service.register(CoreV2EmbeddingConfig, path="core.v2.embedding")
    config_service.register(CoreV2SearchConfig, path="core.v2.search")
    config_service.register(CoreV2RerankConfig, path="core.v2.rerank")
    config_service.register(CoreV2RankingConfig, path="core.v2.ranking")
    config_service.register(MCPConfig, path="mcp")
    config_service.register(FileSystemConfig, path="sources.files")
    config_service.register(JiraCloudConfig, path="sources.jira")
    config_service.register(ConfluenceCloudConfig, path="sources.confluence")
    config_service.register(OutlineConfig, path="sources.outline")
    config_service.register(GitHubConfig, path="sources.github")
    # ``[watch]`` — opt-in foreground file watcher cadence for ``index watch``.
    config_service.register(WatchConfig, path="watch")


# --- engine selection (R3) ----------------------------------------------------

_DEFAULT_ENGINE = "1"
_ENGINE_ALIASES = {"1": "1", "v1": "1", "2": "2", "v2": "2"}


def normalize_engine_selector(value: str) -> str:
    """Map a user/config engine selector (``1``/``2``/``v1``/``v2``) to ``"1"``/``"2"``."""
    normalized = _ENGINE_ALIASES.get(str(value).strip().lower())
    if normalized is None:
        raise ConfigurationError(
            f"Invalid engine {value!r}; expected one of: 1, 2, v1, v2"
        )
    return normalized


def resolve_engine_selector(flag: str | None, config_service: ConfigService) -> str:
    """Resolve the engine for NEW collections (R3).

    Precedence: ``--engine`` flag > ``INDEXED__CORE__ENGINE`` env >
    ``[core] engine`` in config.toml > built-in default ``"1"``. Env is read
    explicitly (not only via the config merge) so the precedence is
    deterministic.

    A malformed ``[core] engine`` value fails loud (``normalize_engine_selector``
    raises ``ConfigurationError``) so it is NOT silently downgraded to the
    default — consistent with the env path, which validates the same way. The
    default fallback is reserved for the genuinely-absent / unregistered case.

    This reads the raw merged value via ``ConfigService.get`` (no pydantic
    binding) so a bad value produces the exact same clean single-line message
    as the flag/env paths — never a raw multi-line ``ConfigValidationError``
    dump (R6).
    """
    if flag is not None:
        return normalize_engine_selector(flag)

    import os

    env_value = os.environ.get("INDEXED__CORE__ENGINE")
    if env_value:
        return normalize_engine_selector(env_value)

    try:
        raw_value = config_service.get("core.engine")
    except Exception:
        # A malformed/unreadable config.toml must not crash resolution — same
        # tolerance ``mcp/server.py``'s ``_get_config`` already gives every
        # other config read (R2). This is infra-level ("can't read the file"),
        # not a bad value, so it degrades to the default rather than raising.
        return _DEFAULT_ENGINE
    if raw_value is None:
        return _DEFAULT_ENGINE
    return normalize_engine_selector(raw_value)


# --- connector construction ---------------------------------------------------


def build_connector_registry() -> dict[str, Type[Any]]:
    from indexed.connectors.registry import CONNECTOR_REGISTRY

    return dict(CONNECTOR_REGISTRY)


def build_connector(
    cfg: SourceConfig,
    config_service: ConfigService,
    registry: dict[str, Type[Any]] | None = None,
) -> BaseConnector:
    from indexed.connectors.registry import get_config_namespace, get_source_path_key

    registry = registry or build_connector_registry()
    cls = registry.get(cfg.type)
    if cls is None:
        available = ", ".join(sorted(registry))
        raise ConfigurationError(
            f"Unknown connector type: {cfg.type}. Available: {available}"
        )

    namespace = get_config_namespace(cfg.type)
    # In-memory overlay only (R3): a failed create must not leave the override
    # on disk (foundation/6b bug E4).
    if cfg.base_url_or_path:
        path_key = get_source_path_key(cfg.type)
        config_service.set_overlay(f"{namespace}.{path_key}", cfg.base_url_or_path)
    if cfg.query:
        config_service.set_overlay(f"{namespace}.query", cfg.query)

    connector: BaseConnector = cls.from_config(config_service)
    return connector


# --- runtime context ----------------------------------------------------------


@dataclass(frozen=True)
class CliContext:
    mode: str
    collections_path: Path
    caches_path: Path
    config_service: ConfigService
    #: The directory the resolved workspace definition belongs to (``Path.cwd()``
    #: for CLI commands). Kept so per-request scope (#345) and diagnostics can
    #: name it without re-walking the tree.
    workspace: Path = field(default_factory=Path.cwd)
    #: The resolved ``indexed.toml``, or ``None`` when the workspace has none.
    selection: WorkspaceSelection | None = None
    #: One-line notices this resolution produced (a deprecated pointer, or an
    #: ignored ``--local``). They are DATA, not prints: the resolver runs twice
    #: per human search (``search`` + ``display_storage_mode_for_command``) and
    #: ``indexed lsp`` must never write to stdout, so the command that owns the
    #: output stream decides where each line goes.
    warnings: tuple[str, ...] = ()
    # Built lazily on first access (see ``connector_registry``): constructing it
    # imports every connector module, so commands that never touch the registry
    # (search/update/inspect/remove — update dispatches through the
    # ``manifest_factory``/``get_connector_class`` seam instead) don't pay that
    # import cost, keeping CLI startup <1s. ``compare=False`` keeps the cached
    # value out of eq/hash.
    _connector_registry: dict[str, Any] | None = field(default=None, compare=False)

    @property
    def connector_registry(self) -> dict[str, Any]:
        """The connector registry, constructed on first use and then cached."""
        registry = self._connector_registry
        if registry is None:
            registry = build_connector_registry()
            object.__setattr__(self, "_connector_registry", registry)
        return registry


def resolve_collections_context(
    mode_override: StorageMode | None = None,
    *,
    workspace: Path | None = None,
    strict_selection: bool = True,
) -> CliContext:
    """The one storage resolver for CLI, LSP and MCP.

    ``strict_selection=False`` turns a definition entry the store cannot serve
    into ``selection.unresolved`` data instead of raising. Two kinds of caller
    pass it, for the same reason — an absent collection must be *named*, not
    fatal: the search surfaces, where a dead source is reported in the payload
    while the others answer (#340 R4), and the commands that act on the store
    itself (`index create`/`update`/`remove`/`watch`/`migrate`/`inspect`/`init`),
    where creating the collection is precisely the fix (#344 follow-up). Those
    commands then print the entry's reason via ``report_selection_notices``.
    The fail-closed default stays for the language server, which has no channel
    for a per-source notice.
    """
    # A non-None mode_override forces a fresh ConfigService (via reload()) so a
    # runtime global→local switch is honored; get_config() otherwise reuses the
    # cached instance.
    if mode_override is not None:
        reload()
    config_service = get_config(
        workspace=workspace,
        mode_override=mode_override,
    )
    # The reload() above replaces the singleton with a fresh ConfigRegistry
    # whenever a non-None mode_override is passed; re-register here (idempotent)
    # so every caller gets the specs back for free (foundation/6d E12).
    register_app_config(config_service)
    mode = config_service.resolve_storage_mode()
    resolver = config_service.resolver
    workspace_path = Path(workspace) if workspace is not None else Path.cwd()

    # Precedence (#344, one store): a committed ``indexed.toml`` at or above the
    # workspace selects collections from the GLOBAL store, never a per-repo one.
    # ``--local`` is therefore ignored when a definition exists — and says so.
    # The definition is resolved through the plain storage helpers, not the
    # resolver: ``StorageResolver`` replays its mode override first, so
    # ``get_collections_path("global")`` would still return the local path.
    global_collections = get_collections_path(get_global_root())
    selection: WorkspaceSelection | None = None
    if find_definition(workspace_path) is not None:
        selection = load_selection(
            workspace_path,
            registry=CollectionRegistry(),
            collections_path=global_collections,
            strict=strict_selection,
        )

    warnings: list[str] = []
    if selection is not None:
        collections_path = global_collections
        if mode_override == "local":
            warnings.append(
                f"--local is ignored: '{selection.path}' selects collections "
                f"from the global store at '{get_global_root()}'."
            )
    else:
        # A workspace that migrated under #346 holds a pointer file. Keep it
        # working (its collections would otherwise become unreachable), but it
        # is deprecated: the committed definition above replaces it, and nothing
        # writes a pointer any more. A pointer whose root has disappeared is
        # ignored — the workspace falls back to its own storage rather than
        # failing every command.
        pointers = WorkspacePointers(workspace_path)
        shared_root = pointers.shared_root()
        if shared_root is not None:
            collections_path = shared_root
            warnings.append(
                f"'{pointers.path}' is deprecated and read-only. Commit an "
                f"'indexed.toml' at the repository root instead "
                f"(see `indexed storage migrate`)."
            )
        else:
            collections_path = resolver.get_collections_path(mode)
    # A definition pins the whole store: collections AND document caches. Mixing
    # global collections with local caches would look for cache entries the
    # store never wrote.
    caches_path = (
        get_caches_path(get_global_root())
        if selection is not None
        else resolver.get_caches_path(mode)
    )
    # ``connector_registry`` is intentionally omitted: CliContext builds it
    # lazily on first access so commands that never need connectors skip the
    # import cost (startup <1s). Create-time wiring still gets it via the
    # ``connector_factory`` closure.
    return CliContext(
        mode=mode,
        collections_path=collections_path,
        caches_path=caches_path,
        config_service=config_service,
        workspace=workspace_path,
        selection=selection,
        warnings=tuple(warnings),
    )


# --- the two core-facade callables + wiring bundles ---------------------------


def make_connector_factory(ctx: CliContext) -> Callable[[SourceConfig], BaseConnector]:
    """Create-time seam: build a connector from a SourceConfig."""
    return lambda cfg: build_connector(cfg, ctx.config_service, ctx.connector_registry)


def make_cache_decorator_factory() -> Callable[[Any, DiskPersister], Any]:
    from indexed.connectors.document_cache_reader_decorator import CacheReaderDecorator

    def factory(reader: Any, persister: DiskPersister) -> Any:
        return CacheReaderDecorator(reader=reader, persister=persister)

    return factory


def make_manifest_factory(ctx: CliContext) -> Callable[[Manifest, str], ConnectorRun]:
    """Update-time seam: dispatch a manifest to its connector's ``from_manifest``.
    One path for every source — no per-type branches."""
    from indexed.connectors import get_connector_class

    def factory(manifest: Manifest, storage_path: str) -> ConnectorRun:
        connector_cls = get_connector_class(manifest.reader.type)
        run: ConnectorRun = connector_cls.from_manifest(
            manifest, ctx.config_service, storage_path=storage_path
        )
        return run

    return factory


def wiring_kwargs_for_create(ctx: CliContext) -> dict[str, Any]:
    return {
        "connector_factory": make_connector_factory(ctx),
        "cache_decorator_factory": make_cache_decorator_factory(),
    }


def wiring_kwargs_for_update(ctx: CliContext) -> dict[str, Any]:
    return {"manifest_factory": make_manifest_factory(ctx)}
