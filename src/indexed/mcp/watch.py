"""Ordinary local collections retain their opt-in startup watchers.

Managed checkout subscriptions start at session initialization and follow
client roots. Warm the shared stack once off the protocol thread before
serving requests or starting concurrent workers (#358).
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger


@dataclass
class WatcherHandle:
    """The watcher tasks of one running server, and their shared signals."""

    managed: ManagedSubscriptions | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)

    async def stop(self) -> None:
        """Stop every loop and wait for its in-flight update to finish.

        The loops poll with a short sleep and re-check the event, so this
        returns in roughly one poll interval plus at most one running update
        (plus, on startup, the single cold-stack warm-up holding the gate) —
        never a hard kill that would abandon a half-written collection.
        """
        self.stop_event.set()
        if self.managed is not None:
            await self.managed.stop()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)


def _plan_targets(
    collections_path: str | Path, config_service: Any
) -> list[tuple[Any, Any]]:
    """Return ``(WatchTarget, SourceConfig)`` for every local collection.

    Enumerates once, at startup. Non-``localFiles`` collections and collections
    whose source path is missing/unreadable are skipped with a warning: a
    missing source must never reach ``update``, because that would read as
    "every file was deleted" and empty the collection.
    """
    from indexed.cli.knowledge.commands import watch_service
    from indexed.core.engine import SourceConfig, require_live_source
    from indexed.config.checkout_generations import is_managed
    from indexed.core.engine import status as svc_status
    from indexed.core.errors import CoreError
    from indexed.config.errors import ConfigurationError

    try:
        statuses = svc_status(collections_path=str(collections_path))
    except Exception as exc:  # noqa: BLE001 — a broken store must not kill the server
        logger.warning(f"collection watch: could not list collections ({exc})")
        return []

    planned: list[tuple[Any, Any]] = []
    for coll in statuses:
        name = getattr(coll, "name", None)
        if not name:
            continue
        source_type = getattr(coll, "source_type", None) or "localFiles"
        if source_type != "localFiles":
            continue
        try:
            if is_managed(Path(collections_path) / name):
                continue
            require_live_source(name, collections_path=str(collections_path))
        except (CoreError, ConfigurationError, OSError) as exc:
            logger.warning("collection watch: {}", exc)
            continue
        indexers = getattr(coll, "indexers", None) or ()
        if not indexers:
            logger.warning(f"collection watch: '{name}' has no indexers — not watched")
            continue
        target = watch_service.resolve_watch_target(
            name, collections_path, config_service=config_service
        )
        if target is None:
            logger.warning(
                f"collection watch: source path of '{name}' is not a directory — "
                "not watched (an unreachable source would empty the collection)"
            )
            continue
        planned.append(
            (
                target,
                SourceConfig(
                    name=name,
                    type=source_type,
                    base_url_or_path="",
                    indexer=indexers[0],
                ),
            )
        )
    return planned


def warm_shared_stack() -> None:
    """Import the shared cold stack before watcher and search threads race."""
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding  # noqa: F401


def _watch_one(
    target: Any,
    source_config: Any,
    *,
    collections_path: str,
    config_service: Any,
    manifest_factory: Any,
    debounce_seconds: float,
    poll_interval_seconds: float,
    stop_event: threading.Event,
) -> None:
    """Run one collection's loop to completion (this is the thread body)."""
    from indexed.cli.knowledge.commands import watch_service
    from indexed.core.engine import update as run_update

    def run_pass() -> None:
        # Clean overlay per pass, mirroring ``index update``/``index watch``:
        # the manifest factory re-applies this collection's stored settings.
        config_service.clear_overlay()
        run_update(
            [source_config],
            collections_path=collections_path,
            manifest_factory=manifest_factory,
        )

    def info(message: str) -> None:
        logger.info(f"collection watch [{target.collection}]: {message}")

    def error(message: str) -> None:
        logger.error(f"collection watch [{target.collection}]: {message}")

    try:
        code = watch_service.run_watch_loop(
            scan=target.scan,
            apply_update=run_pass,
            debounce_seconds=debounce_seconds,
            poll_interval_seconds=poll_interval_seconds,
            log_info=info,
            log_error=error,
            stop=stop_event,
        )
    except Exception as exc:  # noqa: BLE001 — one collection must not kill the server
        logger.error(f"collection watch [{target.collection}] stopped: {exc}")
        return
    if code != 0:
        logger.error(
            f"collection watch [{target.collection}] ended with code {code}; "
            "the collection is no longer fresh until the server restarts"
        )


async def start_watchers_if_enabled(
    mcp_config: Any,
    *,
    collections_path: str | Path,
    config_service: Any,
    manifest_factory: Any,
) -> WatcherHandle | None:
    """When enabled, await shared warm-up before allowing any worker to run."""
    if not getattr(mcp_config, "watch_enabled", False):
        return None

    targets = await asyncio.to_thread(_plan_targets, collections_path, config_service)

    try:
        await asyncio.to_thread(warm_shared_stack)
    except Exception as exc:  # noqa: BLE001 — the pass reports it
        # The warm-up is an optimisation, never a new failure mode: each pass
        # below imports the same stack itself and is where a broken install has
        # to surface. One warning here beats N identical traces from threads.
        logger.warning(
            f"collection watch: stack warm-up failed ({exc}); "
            "each catch-up pass will import it itself"
        )

    handle = WatcherHandle(managed=ManagedSubscriptions(mcp_config, manifest_factory))
    for target, source_config in targets:
        handle.tasks.append(
            asyncio.create_task(
                asyncio.to_thread(
                    _watch_one,
                    target,
                    source_config,
                    collections_path=str(collections_path),
                    config_service=config_service,
                    manifest_factory=manifest_factory,
                    debounce_seconds=float(mcp_config.watch_debounce_seconds),
                    poll_interval_seconds=float(mcp_config.watch_poll_interval_seconds),
                    stop_event=handle.stop_event,
                )
            )
        )
    logger.info(
        "collection watch: watching "
        + ", ".join(target.collection for target, _ in targets)
    )
    return handle


__all__ = ["WatcherHandle", "start_watchers_if_enabled"]


@dataclass
class ManagedSubscriptions:
    """The event loop owns membership. Workers only read cancellation events."""

    config: Any
    manifest_factory: Any
    subscriptions: dict[object, set[Path]] = field(default_factory=dict)
    workers: dict[Path, threading.Event] = field(default_factory=dict)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    discovery: set[asyncio.Task[None]] = field(default_factory=set)
    shutdown: asyncio.Event = field(default_factory=asyncio.Event)

    def _track(self, task: asyncio.Task[None]) -> None:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def connect(self, ctx: Any) -> None:
        # MCP 2 sessions are per request. Cleanup belongs to the connection.
        connection = getattr(ctx.session, "_connection", None)
        stack = getattr(connection, "exit_stack", None)
        if stack is None:
            logger.warning("collection watch: missing MCP session cleanup")
            return
        token = object()
        task = asyncio.create_task(self._discover(token, ctx, connection))
        self.discovery.add(task)
        task.add_done_callback(self.discovery.discard)
        stack.callback(self.subscribe, token, set())
        stack.callback(task.cancel)

    async def _discover(self, token: object, ctx: Any, connection: Any) -> None:
        from .scope import (
            watch_definitions,
            _client_advertises_roots,
            _explicit_workspace,
        )

        # A roots request is valid only after notifications/initialized.
        await connection.initialized.wait()
        while True:
            try:
                definitions = await watch_definitions(ctx)
            except Exception as exc:
                logger.warning("collection watch: scope unavailable ({})", exc)
                definitions = set()
            self.subscribe(token, definitions)
            if definitions and (
                _explicit_workspace is not None
                or not _client_advertises_roots(ctx.session)
            ):
                return
            await asyncio.sleep(self.config.watch_poll_interval_seconds)

    def subscribe(self, token: object, definitions: set[Path]) -> None:
        if definitions:
            self.subscriptions[token] = definitions
        else:
            self.subscriptions.pop(token, None)
        selected = set().union(*self.subscriptions.values())
        for path in self.workers.keys() - selected:
            self.workers.pop(path).set()
        for path in selected - self.workers.keys():
            stop = self.workers[path] = threading.Event()
            self._track(asyncio.create_task(self._run(path, stop)))

    async def _run(self, definition: Path, stop: threading.Event) -> None:
        watches: dict[Path, Any] = {}
        while not stop.is_set():
            try:
                await asyncio.to_thread(self._step, definition, stop, watches)
            except Exception as exc:
                watches.clear()
                logger.warning("collection watch: {} unavailable ({})", definition, exc)
            if not stop.is_set():
                try:
                    await asyncio.wait_for(
                        self.shutdown.wait(), self.config.watch_poll_interval_seconds
                    )
                except TimeoutError:
                    pass

    def _step(
        self, definition: Path, stop: threading.Event, watches: dict[Path, Any]
    ) -> None:
        from indexed.cli.knowledge.commands.watch_service import checkout_watch
        from indexed.config.checkout_generations import is_managed, reads_foreign
        from indexed.config.errors import ConfigurationError
        from .scope import _scope_from_definition

        def selected() -> set[Path]:
            scope = _scope_from_definition(definition, (definition.parent,))
            return {
                scope.collections_path / name
                for name in (scope.selection.names if scope.selection else ())
            }

        collections = selected()
        for collection in watches.keys() - collections:
            del watches[collection]
        for collection in collections:
            if stop.is_set():
                return
            try:
                if not is_managed(collection):
                    watches.pop(collection, None)
                    continue
                if collection not in watches:
                    foreign = False
                    # An unreadable store is reported by the watch itself.
                    with contextlib.suppress(ConfigurationError, OSError):
                        foreign = reads_foreign(definition.parent, collection)
                    if foreign:
                        continue

                    def active(path: Path = collection) -> bool:
                        return (
                            not stop.is_set()
                            and path in selected()
                            and not stop.is_set()
                        )

                    watches[collection] = checkout_watch(
                        definition.parent,
                        collection,
                        self.config.managed_debounce_seconds,
                        {"manifest_factory": self.manifest_factory},
                        active,
                    )
                watches[collection].step()
            except Exception as exc:
                watches.pop(collection, None)
                logger.warning("collection watch: {} unavailable ({})", collection, exc)

    async def stop(self) -> None:
        for stop in self.workers.values():
            stop.set()
        self.shutdown.set()
        for task in self.discovery:
            task.cancel()
        await asyncio.gather(*self.discovery, *self.tasks, return_exceptions=True)
        self.subscriptions.clear()
        self.workers.clear()
