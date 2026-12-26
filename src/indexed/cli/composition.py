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
from typing import Any, Callable, Mapping, Type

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

# --- config registration ------------------------------------------------------


def register_app_config(config_service: ConfigService) -> None:
    """Register all config specs — idempotent, raises on failure."""
    from indexed.core.facade_config import CoreEngineConfig, MCPConfig, RuntimeConfig
    from indexed.core.v2.config_models import (
        CoreV2EmbeddingConfig,
        CoreV2RankingConfig,
        CoreV2RerankConfig,
        CoreV2SearchConfig,
        CoreV2StorageConfig,
    )
    from indexed.connectors.confluence.schema import ConfluenceCloudConfig
    from indexed.connectors.files.schema import FileSystemConfig
    from indexed.connectors.jira.schema import JiraCloudConfig
    from indexed.connectors.notion.schema import NotionConfig
    from indexed.connectors.outline.schema import OutlineConfig
    from indexed.connectors.slack.schema import SlackConfig
    from indexed.connectors.github.schema import GitHubConfig
    from .watch_config import WatchConfig
    from indexed.config.developer import DeveloperConfig

    config_service.register(DeveloperConfig, path="developer")

    # ``[core] engine`` — default engine for NEW collections (R3). Registered at
    # path ``core``; the model ignores the ``core.v1.*``/``core.v2.*`` extras.
    config_service.register(CoreEngineConfig, path="core")
    config_service.register(CoreV2EmbeddingConfig, path="core.v2.embedding")
    config_service.register(CoreV2SearchConfig, path="core.v2.search")
    config_service.register_aliases(
        {
            f"core.v2.search.{field}": f"core.v1.search.{field}"
            for field in CoreV2SearchConfig.model_fields
            if field != "score_threshold"
        }
    )
    config_service.register(CoreV2StorageConfig, path="core.v2.storage")
    config_service.register(CoreV2RerankConfig, path="core.v2.rerank")
    config_service.register(CoreV2RankingConfig, path="core.v2.ranking")
    config_service.register(MCPConfig, path="mcp")
    config_service.register(RuntimeConfig, path="runtime")
    config_service.register(FileSystemConfig, path="sources.files")
    config_service.register(JiraCloudConfig, path="sources.jira")
    config_service.register(ConfluenceCloudConfig, path="sources.confluence")
    config_service.register(OutlineConfig, path="sources.outline")
    config_service.register(NotionConfig, path="sources.notion")
    config_service.register(SlackConfig, path="sources.slack")
    config_service.register(GitHubConfig, path="sources.github")
    # ``[watch]`` — opt-in foreground file watcher cadence for ``index watch``.
    config_service.register(WatchConfig, path="watch")


# --- engine selection (R3) ----------------------------------------------------


def normalize_engine_selector(value: str) -> str:
    """Validate an explicit flag or config write."""
    from indexed.core.facade_config import normalize_engine_selector as normalize

    return normalize(value)


def resolve_engine_selector(flag: str | None, config_service: ConfigService) -> str:
    """Read the effective engine, warning when a persisted v1 selector survives."""
    from indexed.core.facade_config import DEFAULT_ENGINE, normalize_engine_selector

    if flag is not None:
        return normalize_engine_selector(flag)
    value = config_service.get("core.engine")
    if value is None:
        return DEFAULT_ENGINE
    return normalize_engine_selector(value, persisted=True)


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
    itself (`index create`/`update`/`remove`/`watch`/`inspect`/`init`),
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
        # An older workspace may hold a pointer file (#346). Keep it working (its
        # collections would otherwise become unreachable), but it is deprecated:
        # the committed definition above replaces it, and nothing writes a
        # pointer any more. A pointer whose root has disappeared is
        # ignored — the workspace falls back to its own storage rather than
        # failing every command.
        pointers = WorkspacePointers(workspace_path)
        shared_root = pointers.shared_root()
        if shared_root is not None:
            collections_path = shared_root
            warnings.append(
                f"'{pointers.path}' is deprecated and read-only. Commit an "
                "'indexed.toml' at the repository root that lists the "
                "collections by name instead."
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


def link_scope_names(context: CliContext) -> tuple[str, ...]:
    """The collections a CLI or LSP link walk may read."""
    if context.selection is not None:
        return context.selection.scope
    from indexed.core import engine

    # No definition selects a subset, so the whole store is the scope.
    # Not ``status``: it drops a corrupt manifest, and the walk must name it.
    return tuple(engine.link_collection_names(context.collections_path))


# --- the two core-facade callables + wiring bundles ---------------------------


def make_connector_factory(ctx: CliContext) -> Callable[[SourceConfig], BaseConnector]:
    """Create-time seam: build a connector from a SourceConfig."""
    return lambda cfg: build_connector(cfg, ctx.config_service, ctx.connector_registry)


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
    return {"connector_factory": make_connector_factory(ctx)}


def wiring_kwargs_for_update(ctx: CliContext) -> dict[str, Any]:
    return {"manifest_factory": make_manifest_factory(ctx)}


def build_checkout_history(
    context: Any, directory: Path, previous: Path | None = None
) -> dict:
    from functools import partial
    from indexed.config.developer import get_developer_config

    settings = get_developer_config()
    if not settings.history:
        return {}
    from indexed.connectors.git_history import read_history, read_blame
    from indexed.core.engine import build_history

    reader = partial(read_history, manifest=directory / "manifest.json")
    return build_history(
        context,
        directory,
        reader,
        previous,
        blame_reader=read_blame if settings.semantic_history else None,
    )


def navigation_policy(context: Any, directory: Path) -> Callable[[Path], bool]:
    """Reuse the collection's file selection at every navigation hop."""
    import json
    from indexed.connectors.files.files_document_reader import FilesDocumentReader
    from indexed.connectors.git_history import _allowed, _git

    opts = json.loads((directory / "manifest.json").read_bytes())["reader"]
    reader = FilesDocumentReader(
        str(context.root / context.source_path),
        include_patterns=opts.get("includePatterns"),
        exclude_patterns=opts.get("excludePatterns"),
        excluded_dirs=opts.get("excludedDirs"),
        respect_gitignore=opts.get("respectGitignore", True),
    )

    def allowed(path: Path) -> bool:
        relative = path.relative_to(context.root).as_posix()
        if not path.is_file() or not _allowed(reader, context, relative):
            return False
        return not reader._respect_gitignore or not _git(
            context,
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
            paths=relative.encode() + b"\0",
        )

    return allowed


def refresh_blocker(
    name: str, collections_path: Path, reader: Mapping[str, Any]
) -> str | None:
    """Why the server cannot refresh a collection by itself; ``None`` when it can."""
    from indexed.config.checkout_generations import is_managed
    from indexed.connectors._incremental import incremental_blocker
    from indexed.core.engine import has_sync_state

    try:
        managed = is_managed(collections_path / name)
    except ConfigurationError:
        managed = True
    if managed:
        return "checkout-managed collections are updated from their checkout"
    reason = incremental_blocker(reader)
    if reason is None and not has_sync_state(name, str(collections_path)):
        # Without it an update reads everything, which may not fit the time limit.
        reason = f"run `indexed index update {name}` once, then it refreshes itself"
    return reason


def refresh_wiring() -> dict[str, Any]:
    """Update wiring of the refresh worker: global config, no workspace."""
    config_service = get_config(mode_override="global")
    register_app_config(config_service)
    # Loads the global and working-directory ``.env`` as any command does.
    config_service.load_raw()
    context = CliContext(
        mode="global",
        collections_path=config_service.resolver.get_collections_path("global"),
        caches_path=config_service.resolver.get_caches_path("global"),
        config_service=config_service,
    )
    return wiring_kwargs_for_update(context)
