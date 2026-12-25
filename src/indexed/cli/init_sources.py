"""The declared sources of ``indexed init``: compare with the store, build the missing.

One source at a time, through the core ``create`` path. A source that fails or
conflicts is reported and the others carry on; an existing collection is only
replaced when its declaration changed and the user says so.

Heavy imports stay inside functions, so ``indexed init --help`` stays fast.
"""

from __future__ import annotations

import json
import re
import traceback
from collections.abc import Collection, Mapping
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from loguru import logger

from indexed.cli import init_remote
from indexed.cli.utils import masking, prompts
from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.progress_bar import build_progress_title, create_phased_progress
from indexed.cli.utils.simple_output import is_simple_output

if TYPE_CHECKING:
    from indexed.cli.composition import CliContext
    from indexed.config.source_declarations import SourceDeclaration
    from indexed.core.engine import SourceConfig

#: Declared type -> manifest ``reader.type`` values that are the same source.
_READERS = {
    "files": ("localFiles", "files"),
    "github": ("github",),
    "jira": ("jira", "jiraCloud"),
    "confluence": ("confluence", "confluenceCloud"),
    "outline": ("outline",),
    "notion": ("notion",),
    "slack": ("slack",),
}

#: Notion selection: declaration key -> manifest reader key.
_NOTION_SELECTION = {
    "pages": "pageIds",
    "databases": "databaseIds",
    "exclude": "excludeIds",
}


@dataclass
class SourceReport:
    """One declared source.

    ``state`` is what the store held: missing, ready, changed, conflict or
    unusable. ``result`` is what this run did: built, rebuilt, unchanged, kept
    or failed.
    """

    name: str
    type: str
    state: str
    result: str = ""
    detail: str = ""
    #: This checkout has no version of a managed collection to fall back on.
    unbuilt: bool = False


@dataclass
class SourcesOutcome:
    definition: str | None = None
    sources: list[SourceReport] = field(default_factory=list)
    #: Entries the store does not hold that this run did not try to build.
    missing: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(report.result == "failed" for report in self.sources)

    def payload(self) -> dict[str, Any]:
        return asdict(self)


def build_sources(
    ctx: CliContext,
    *,
    rebuild_changed: bool,
    skip: bool = False,
    trust_hosts: Collection[str] = (),
) -> SourcesOutcome:
    """Build what the workspace definition declares and the store lacks."""
    selection = ctx.selection
    if selection is None:
        return SourcesOutcome()
    from indexed.config.workspace_selection import load_definition

    definition = load_definition(selection.path)
    declared = {source.name: source for source in definition.sources}
    base = definition.path.parent
    outcome = SourcesOutcome(definition=str(definition.path))

    for entry in selection.unresolved:
        if entry.name in declared and not skip:
            continue
        outcome.missing.append(entry.name)
        if entry.name in declared:
            _line(f"'{entry.name}' is declared but not built (--skip-sources).")
        elif entry.unknown_id:
            _line(entry.reason)
        else:
            _line(
                f"'{entry.name}' is listed under [collections] use but is not in the "
                "store. Run `indexed init` in the repository that declares it."
            )
    if skip:
        return outcome

    builds: list[tuple[SourceDeclaration, SourceReport]] = []
    for source in declared.values():
        report = _assess(source, base, str(ctx.collections_path))
        outcome.sources.append(report)
        if _wanted(report, source, rebuild_changed=rebuild_changed):
            builds.append((source, report))
        else:
            _show(report)

    if builds:
        console.print()
        console.print("Sources to build:")
        for source, _ in builds:
            location = masking.clean(_declared_location(source))
            _line(f"  {source.name}  {source.type}  {location}")
    gate = init_remote.TrustGate(trust_hosts, interactive=_interactive())
    for source, report in builds:
        _build(ctx, source, base, report, gate)
        _show(report)
    return outcome


def _wanted(
    report: SourceReport, source: SourceDeclaration, *, rebuild_changed: bool
) -> bool:
    """Whether to build ``source``; fills in the result of one that is left alone."""
    if report.state == "missing":
        return True
    if report.state == "ready":
        report.result = "unchanged"
    elif report.state == "changed":
        report.result = "kept"
        if rebuild_changed or (
            _interactive()
            and prompts.confirm(
                f"'{source.name}' changed ({report.detail}). Rebuild it?",
                default=False,
            )
        ):
            return True
        if report.unbuilt:
            report.result = "failed"
            report.detail += (
                "; this checkout has no version yet. `indexed init --rebuild-changed` "
                "builds it and changes the options for every checkout"
            )
        else:
            report.detail += "; rebuild with `indexed init --rebuild-changed`"
    else:
        report.result = "failed"
    return False


def _interactive() -> bool:
    return prompts.can_prompt()


def _line(text: str) -> None:
    console.print(render_user_text(text, target=console), soft_wrap=True)


def _show(report: SourceReport) -> None:
    # Masked once, for the terminal and for both machine payloads.
    report.detail = masking.clean_external(report.detail)
    _line(f"{report.name}: {_summary(report)}")


def _summary(report: SourceReport) -> str:
    words = {"unchanged": "up to date", "kept": "changed, left as it is"}
    head = words.get(report.result, report.result)
    if report.unbuilt and report.result == "failed":
        head = "not built"
    if report.state == "conflict":
        head = "conflict"
    return f"{head}. {report.detail}" if report.detail else head


def _cause(name: str, exc: Exception) -> str:
    # Formatted here: loguru's own traceback prints local values, tokens included.
    trace = "".join(traceback.format_exception(exc))
    logger.debug("Declared source {!r} failed\n{}", name, trace)
    message = str(exc).strip()
    if message and not message.endswith(":"):
        return message
    # The core wraps a cause that may carry no text of its own.
    root: BaseException = exc
    while root.__cause__ is not None:
        root = root.__cause__
    return f"{message} {type(root).__name__}".strip()


# --- notion selection ----------------------------------------------------------


def _notion_id(value: str) -> str:
    from indexed.connectors.notion.schema import normalize_id

    try:
        return normalize_id(value)
    except ValueError:  # `index create` names it
        return value


def _notion_selection(
    ids: Mapping[str, Any], filters: Mapping[str, Any] | None
) -> dict[str, Any]:
    """One comparable form: ids normalized and ordered, unset as empty."""
    selection: dict[str, Any] = {
        key: sorted({_notion_id(id) for id in ids.get(key) or ()})
        for key in _NOTION_SELECTION
    }
    selection["database_filters"] = {
        _notion_id(id): item for id, item in (filters or {}).items()
    }
    return selection


def _declared_notion(source: SourceDeclaration) -> dict[str, Any]:
    return _notion_selection(source.options, source.options.get("database_filters"))


def _built_notion(reader: dict[str, Any]) -> dict[str, Any]:
    ids = {key: reader.get(stored) for key, stored in _NOTION_SELECTION.items()}
    return _notion_selection(ids, reader.get("databaseFilters"))


def _notion_location(selection: dict[str, Any]) -> str:
    parts = [
        f"{key} {', '.join(selection[key])}"
        for key in _NOTION_SELECTION
        if selection[key]
    ]
    if not selection["pages"] and not selection["databases"]:
        parts.insert(0, "everything shared with the integration")
    if filters := selection["database_filters"]:
        # TOML dates are not JSON.
        parts.append(f"filters {json.dumps(filters, sort_keys=True, default=str)}")
    return "; ".join(parts)


# --- slack selection -----------------------------------------------------------


def _channel_key(value: str) -> str:
    """A name or ID as compared: names are lower case, IDs are not."""
    channel = value.strip().lstrip("#").strip()
    return channel if re.fullmatch(r"[CG][A-Z0-9]+", channel) else channel.lower()


def _same_channels(declared: list[str], reader: dict[str, Any]) -> bool:
    built = list(zip(reader.get("channelIds") or (), reader.get("channels") or ()))
    found = set()
    for wanted in map(_channel_key, declared):
        match = [id for id, name in built if wanted in (id, name)]
        if not match:
            return False
        found.update(match)
    return found == {id for id, _ in built}


def _changed_slack_options(
    source: SourceDeclaration, reader: dict[str, Any]
) -> list[str]:
    from indexed.connectors.slack.schema import SlackConfig

    stored = {
        "max_age_days": "maxAgeDays",
        "max_threads": "maxThreads",
        "include_files": "includeFiles",
    }
    changed = []
    for key, built in stored.items():
        default = SlackConfig.model_fields[key].default
        if reader.get(built, default) != source.options.get(key, default):
            changed.append(key)
    return changed


def _slack_location(channels: list[str]) -> str:
    return f"channels {', '.join(sorted(map(_channel_key, channels)))}"


# --- comparing with the store --------------------------------------------------


def _assess(
    source: SourceDeclaration, base: Path, collections_path: str
) -> SourceReport:
    from indexed.config.checkout_generations import CheckoutRepositoryError
    from indexed.core.engine import checkout_source, source_reader

    report = SourceReport(source.name, source.type, state="missing")
    try:
        reader = source_reader(source.name, collections_path=collections_path)
        if reader is None:
            return report
        checkout = None
        if source.type == "files":
            checkout = checkout_source(
                source.name, collections_path=collections_path, workspace=base
            )
        if checkout is None:
            same, changed = _compare(source, base, reader)
        else:
            reader = checkout["reader"]
            same = checkout["source_path"] == _repo_relative(source, base)
            changed = _changed_files_options(source, reader) if same else []
    except CheckoutRepositoryError:
        same, changed, checkout = False, [], None
    except Exception as exc:  # one unreadable collection must not stop the others
        report.state, report.detail = "unusable", _cause(source.name, exc)
        return report
    if not same:
        report.state = "conflict"
        report.detail = (
            f"'{source.name}' is already built from {reader.get('type')} "
            f"{_built_location(reader)}; this file declares {source.type} "
            f"{_declared_location(source, base)}. Rename [sources.{source.name}] or "
            f"run `indexed index remove {source.name}`."
        )
    elif changed:
        report.state, report.detail = "changed", f"{', '.join(changed)} differs"
        report.unbuilt = checkout is not None and checkout["state"] == "missing"
    elif checkout is None or checkout["state"] == "active":
        report.state = "ready"
    elif checkout["state"] == "stale":
        report.state = "ready"
        report.detail = (
            "Files changed since it was built; refresh it with "
            f"`indexed index update {source.name}`."
        )
    return report  # otherwise "missing": this checkout has no version yet


def _compare(
    source: SourceDeclaration, base: Path, reader: dict[str, Any]
) -> tuple[bool, list[str]]:
    """``(same source, declared options that differ)``."""
    if reader.get("type") not in _READERS[source.type]:
        return False, []
    options = source.options
    if source.type == "files":
        stored = reader.get("basePath")
        if not stored or Path(stored).resolve() != _files_path(source, base):
            return False, []
        return True, _changed_files_options(source, reader)
    if source.type == "github":
        same = str(reader.get("host", "")).lower() == (
            init_remote.github_host(source).lower()
        )
        repos = {str(repo).lower() for repo in reader.get("repos") or ()}
        return same and repos == {repo.lower() for repo in options["repos"]}, []
    if source.type == "notion":
        return _built_notion(reader) == _declared_notion(source), []
    if source.type == "slack":
        same = _same_channels(options["channels"], reader)
        return same, _changed_slack_options(source, reader) if same else []
    stored_url = str(reader.get("baseUrl", ""))
    if _site(source, stored_url) != _site(source, init_remote.source_url(source)):
        return False, []
    query = options.get("query")
    if query and source.type == "confluence":
        query = _page_query(query)
    return True, ["query"] if query and reader.get("query") != query else []


def _site(source: SourceDeclaration, url: str) -> str:
    """A base URL as compared: Confluence Cloud is the same with or without /wiki."""
    url = url.rstrip("/")
    if source.type != "confluence":
        return url
    from indexed.cli.knowledge.commands._create_schema import _is_cloud

    return url.removesuffix("/wiki") if _is_cloud(url) else url


def _changed_files_options(
    source: SourceDeclaration, reader: dict[str, Any]
) -> list[str]:
    built = {
        "include": reader.get("includePatterns") or ["*"],
        "exclude": reader.get("excludePatterns") or [],
        "respect_gitignore": reader.get("respectGitignore", True),
    }
    want = _files_options(source)
    return [key for key in built if built[key] != want[key]]


def _repo_relative(source: SourceDeclaration, base: Path) -> str | None:
    """The declared path inside its repository, as a managed collection records it."""
    from indexed.config.workspace_selection import find_git_root

    root = find_git_root(base)
    path = _files_path(source, base)
    if root is None or not path.is_relative_to(root):
        return None
    return str(path.relative_to(root))


def _files_path(source: SourceDeclaration, base: Path) -> Path:
    # Resolved like the stored basePath, symlinks included.
    return (base / source.options["path"]).resolve()


def _files_options(source: SourceDeclaration) -> dict[str, Any]:
    """Every option a declaration decides, so user config cannot change the build."""
    return {
        "include": source.options.get("include") or ["*"],
        "exclude": source.options.get("exclude") or [],
        "respect_gitignore": source.options.get("respect_gitignore", True),
    }


def _page_query(query: str) -> str:
    """The query as the Confluence readers store it."""
    from indexed.connectors.confluence.confluence_document_reader import (
        ConfluenceDocumentReader,
    )

    return ConfluenceDocumentReader.build_page_query(query)


def _declared_location(source: SourceDeclaration, base: Path | None = None) -> str:
    options = source.options
    if source.type == "files":
        return str(_files_path(source, base) if base else options["path"])
    if source.type == "github":
        return f"{init_remote.github_host(source)} {', '.join(options['repos'])}"
    if source.type == "notion":
        return _notion_location(_declared_notion(source))
    if source.type == "slack":
        return _slack_location(options["channels"])
    return init_remote.source_url(source)


def _built_location(reader: dict[str, Any]) -> str:
    if reader.get("type") == "notion":
        return _notion_location(_built_notion(reader))
    if reader.get("type") == "slack":
        return _slack_location(reader.get("channels") or [])
    if reader.get("repos"):
        return f"{reader.get('host')} {', '.join(reader['repos'])}"
    location = reader.get("basePath") or reader.get("baseUrl")
    return str(location or "(no location recorded)")


# --- building ------------------------------------------------------------------


def _build(
    ctx: CliContext,
    source: SourceDeclaration,
    base: Path,
    report: SourceReport,
    gate: init_remote.TrustGate,
) -> None:
    """Build one source into ``report``; never raises."""
    collections_path = str(ctx.collections_path)
    # Another run may have built or changed it since the list was printed.
    now = _assess(source, base, collections_path)
    if now.state != report.state:
        report.state, report.detail = now.state, now.detail
        report.result = "unchanged" if now.state == "ready" else "failed"
        return
    if source.type != "files":
        _build_remote(ctx, source, report, gate)
        return
    path = _files_path(source, base)
    if not path.exists():
        report.result = "failed"
        report.detail = (
            f"'{path}' does not exist. Create it or fix 'path' in "
            f"[sources.{source.name}]."
        )
        return

    rebuild = report.state == "changed"
    report.detail = ""
    try:
        documents = _create(ctx, source, base, path, rebuild=rebuild)
    except Exception as exc:  # sources fail one at a time
        report.result, report.detail = "failed", _cause(source.name, exc)
        return
    report.result = "rebuilt" if rebuild else "built"
    report.detail = f"{documents} documents from {path}"


def _build_remote(
    ctx: CliContext,
    source: SourceDeclaration,
    report: SourceReport,
    gate: init_remote.TrustGate,
) -> None:
    rebuild = report.state == "changed"
    report.detail = ""
    try:
        documents = init_remote.build(
            ctx, source, rebuild=rebuild, gate=gate, interactive=_interactive()
        )
    except typer.Exit:  # a cancelled prompt stops the run
        raise
    except init_remote.BuildRefused as exc:
        report.result, report.detail = "failed", str(exc)
        return
    except Exception as exc:  # sources fail one at a time
        from indexed.cli.utils.credentials import auth_hint

        hint = auth_hint(init_remote.connector_type(source), exc)
        report.result = "failed"
        report.detail = f"{_cause(source.name, exc)} {hint}".rstrip()
        return
    report.result = "rebuilt" if rebuild else "built"
    report.detail = f"{documents} documents from {_declared_location(source)}"


def _create(
    ctx: CliContext,
    source: SourceDeclaration,
    base: Path,
    path: Path,
    *,
    rebuild: bool,
) -> int:
    """Create, rebuild or add this checkout's version; returns its document count."""
    from indexed.core.engine import SourceConfig, checkout_source, status

    options = _files_options(source)
    config = SourceConfig(
        name=source.name, type="localFiles", base_url_or_path=str(path)
    )
    collections_path = str(ctx.collections_path)
    managed = checkout_source(source.name, collections_path, workspace=base)
    # In memory only, and undone before the next source.
    with ctx.config_service.temporary_overlay(
        init_remote.isolation("files")
        | {
            "sources.files.path": str(path),
            "sources.files.include_patterns": options["include"],
            "sources.files.exclude_patterns": options["exclude"],
            "sources.files.respect_gitignore": options["respect_gitignore"],
        }
    ):
        title = (
            build_progress_title("Creating", source.name, "Files")
            if not is_simple_output()
            else locator_heading(source.name)
        )
        with create_phased_progress(title=title) as progress:
            if managed is None:
                _create_collection(ctx, config, base, progress, force=rebuild)
            else:
                changes = options if rebuild else None
                _refresh_checkout(ctx, config, base, progress, changes=changes)
    built = checkout_source(source.name, collections_path, workspace=base)
    if built is not None:
        return built["documents"]
    return status([source.name], collections_path=collections_path)[
        0
    ].number_of_documents


def _create_collection(
    ctx: CliContext,
    config: SourceConfig,
    base: Path,
    progress: Any,
    *,
    force: bool,
) -> None:
    from functools import partial

    from indexed.cli.composition import wiring_kwargs_for_create
    from indexed.cli.knowledge.commands._checkout_index import (
        checkout_enabled,
        create_checkout,
    )
    from indexed.config.workspace_selection import find_git_root
    from indexed.core.engine import create
    from indexed.utils.git_meta import head_commit

    build = create
    root = find_git_root(base)
    # Managed like `index create` would, once the repository has a commit to bind to.
    if not force and checkout_enabled(ctx, config, False) and head_commit(str(root)):
        build = partial(create_checkout, create=create)
    elif force:
        build = partial(create, rebuild_of=ctx.collections_path / config.name)
    build(
        [config],
        use_cache=False,
        force=force,
        phased_progress=progress,
        collections_path=str(ctx.collections_path),
        caches_path=str(ctx.caches_path),
        **wiring_kwargs_for_create(ctx),
    )


def _refresh_checkout(
    ctx: CliContext,
    config: SourceConfig,
    base: Path,
    progress: Any,
    *,
    changes: dict[str, Any] | None,
) -> None:
    """Build this checkout's version of a managed collection, with new options if set."""
    from indexed.cli.composition import wiring_kwargs_for_update
    from indexed.cli.knowledge.commands._checkout_index import update_checkout
    from indexed.core.engine import changed_reader

    collections_path = str(ctx.collections_path)
    changed: Any = nullcontext()
    if changes:
        reader = {
            "includePatterns": changes["include"],
            "excludePatterns": changes["exclude"],
            "respectGitignore": changes["respect_gitignore"],
        }
        changed = changed_reader(config.name, collections_path, reader)
    with changed:
        update_checkout(
            None,
            config,
            Path(collections_path) / config.name,
            wiring_kwargs_for_update(ctx),
            progress,
            workspace=base,
        )
