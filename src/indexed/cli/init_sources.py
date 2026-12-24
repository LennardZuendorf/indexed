"""The declared sources of ``indexed init``: compare with the store, build the missing.

One source at a time, through the core ``create`` path. A source that fails or
conflicts is reported and the others carry on; an existing collection is only
replaced when its declaration changed and the user says so.

Heavy imports stay inside functions, so ``indexed init --help`` stays fast.
"""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from loguru import logger

from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.progress_bar import build_progress_title, create_phased_progress
from indexed.cli.utils.simple_output import is_simple_output

if TYPE_CHECKING:
    from indexed.cli.composition import CliContext
    from indexed.config.source_declarations import SourceDeclaration

#: Source types ``init`` builds; the others are slice 3 of #476.
_BUILDS = frozenset({"files"})

#: Declared type -> manifest ``reader.type`` values that are the same source.
_READERS = {
    "files": ("localFiles", "files"),
    "github": ("github",),
    "jira": ("jira", "jiraCloud"),
    "confluence": ("confluence", "confluenceCloud"),
    "outline": ("outline",),
}

#: Results that make ``init`` exit non-zero.
_FAILURES = frozenset({"failed", "unsupported"})


@dataclass
class SourceReport:
    """One declared source.

    ``state`` is what the store held: missing, ready, changed, conflict or
    unusable. ``result`` is what this run did: built, rebuilt, unchanged, kept,
    failed or unsupported.
    """

    name: str
    type: str
    state: str
    result: str = ""
    detail: str = ""


@dataclass
class SourcesOutcome:
    definition: str | None = None
    sources: list[SourceReport] = field(default_factory=list)
    #: Entries the store does not hold that this run did not try to build.
    missing: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(report.result in _FAILURES for report in self.sources)

    def payload(self) -> dict[str, Any]:
        return asdict(self)


def build_sources(
    ctx: CliContext, *, rebuild_changed: bool, skip: bool = False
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
            _line(f"{report.name}: {_summary(report)}")

    if builds:
        console.print()
        console.print("Sources to build:")
        for source, _ in builds:
            _line(f"  {source.name}  {source.type}  {_declared_location(source)}")
    for source, report in builds:
        _build(ctx, source, base, report)
        _line(f"{report.name}: {_summary(report)}")
    return outcome


def _wanted(
    report: SourceReport, source: SourceDeclaration, *, rebuild_changed: bool
) -> bool:
    """Whether to build ``source``; fills in the result of one that is left alone."""
    if report.state == "missing":
        if source.type in _BUILDS:
            return True
        report.result = "unsupported"
        report.detail = (
            f"`indexed init` does not build {source.type} sources yet. Create it "
            f"with `indexed index create {source.type} --collection {source.name}` "
            f"using the settings under [sources.{source.name}]."
        )
    elif report.state == "ready":
        report.result = "unchanged"
    elif report.state == "changed":
        report.result = "kept"
        if source.type not in _BUILDS:
            report.detail += f"; `indexed init` does not rebuild {source.type} yet"
            if rebuild_changed:
                report.result = "unsupported"
        elif rebuild_changed or (
            _interactive()
            and typer.confirm(
                f"'{source.name}' changed ({report.detail}). Rebuild it?",
                default=False,
            )
        ):
            return True
        else:
            report.detail += "; rebuild with `indexed init --rebuild-changed`"
    else:
        report.result = "failed"
    return False


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and not is_simple_output()


def _line(text: str) -> None:
    console.print(render_user_text(text, target=console), soft_wrap=True)


def _summary(report: SourceReport) -> str:
    words = {
        "unchanged": "up to date",
        "kept": "changed, left as it is",
        "unsupported": "not built",
    }
    head = words.get(report.result, report.result)
    if report.state == "conflict":
        head = "conflict"
    return f"{head}. {report.detail}" if report.detail else head


def _cause(name: str, exc: Exception) -> str:
    logger.opt(exception=exc).debug("Declared source {!r} failed", name)
    message = str(exc).strip()
    if message and not message.endswith(":"):
        return message
    # The core wraps a cause that may carry no text of its own.
    root: BaseException = exc
    while root.__cause__ is not None:
        root = root.__cause__
    return f"{message} {type(root).__name__}".strip()


# --- comparing with the store --------------------------------------------------


def _assess(
    source: SourceDeclaration, base: Path, collections_path: str
) -> SourceReport:
    from indexed.core.engine import source_reader

    report = SourceReport(source.name, source.type, state="missing")
    try:
        reader = source_reader(source.name, collections_path=collections_path)
        if reader is None:
            return report
        same, changed = _compare(source, base, reader)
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
    else:
        report.state = "ready"
    return report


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
        built = {
            "include": reader.get("includePatterns") or ["*"],
            "exclude": reader.get("excludePatterns") or [],
            "respect_gitignore": reader.get("respectGitignore", True),
        }
        want = _files_options(source)
        return True, [key for key in built if built[key] != want[key]]
    if source.type == "github":
        same = str(reader.get("host", "")).lower() == _github_host(source).lower()
        repos = {str(repo).lower() for repo in reader.get("repos") or ()}
        return same and repos == {repo.lower() for repo in options["repos"]}, []
    url = options.get("url") or _outline_url()
    if str(reader.get("baseUrl", "")).rstrip("/") != url.rstrip("/"):
        return False, []
    query = options.get("query")
    if query and source.type == "confluence":
        query = _page_query(query)
    return True, ["query"] if query and reader.get("query") != query else []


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


def _github_host(source: SourceDeclaration) -> str:
    url = source.options.get("url") or "github.com"
    return url.removeprefix("https://").removeprefix("http://").strip("/")


def _outline_url() -> str:
    from indexed.connectors.outline.schema import OUTLINE_CLOUD_URL

    return OUTLINE_CLOUD_URL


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
        return f"{_github_host(source)} {', '.join(options['repos'])}"
    return options.get("url") or _outline_url()


def _built_location(reader: dict[str, Any]) -> str:
    if reader.get("repos"):
        return f"{reader.get('host')} {', '.join(reader['repos'])}"
    location = reader.get("basePath") or reader.get("baseUrl")
    return str(location or "(no location recorded)")


# --- building ------------------------------------------------------------------


def _build(
    ctx: CliContext, source: SourceDeclaration, base: Path, report: SourceReport
) -> None:
    """Build one ``files`` source into ``report``; never raises."""
    collections_path = str(ctx.collections_path)
    # Another run may have built or changed it since the list was printed.
    now = _assess(source, base, collections_path)
    if now.state != report.state:
        report.state, report.detail = now.state, now.detail
        report.result = "unchanged" if now.state == "ready" else "failed"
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
        documents = _create(ctx, source, path, force=rebuild)
    except Exception as exc:  # sources fail one at a time
        report.result, report.detail = "failed", _cause(source.name, exc)
        return
    report.result = "rebuilt" if rebuild else "built"
    report.detail = f"{documents} documents from {path}"


def _create(
    ctx: CliContext, source: SourceDeclaration, path: Path, *, force: bool
) -> int:
    from indexed.cli.composition import wiring_kwargs_for_create
    from indexed.core.engine import SourceConfig, create, status

    options = _files_options(source)
    config = SourceConfig(
        name=source.name, type="localFiles", base_url_or_path=str(path)
    )
    collections_path = str(ctx.collections_path)
    # In memory only, and undone before the next source.
    with ctx.config_service.temporary_overlay(
        {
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
            create(
                [config],
                use_cache=False,
                force=force,
                phased_progress=progress,
                collections_path=collections_path,
                caches_path=str(ctx.caches_path),
                **wiring_kwargs_for_create(ctx),
            )
    return status([source.name], collections_path=collections_path)[
        0
    ].number_of_documents
