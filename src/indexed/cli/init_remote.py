"""Building the declared remote sources of ``indexed init``.

A committed ``indexed.toml`` names the host that receives the user's token, so a
host is trusted before any credential is asked for or request made.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import typer

from indexed.cli.utils import prompts
from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.progress_bar import build_progress_title, create_phased_progress
from indexed.cli.utils.simple_output import is_simple_output

if TYPE_CHECKING:
    from indexed.cli.composition import CliContext
    from indexed.config.source_declarations import SourceDeclaration

_NAMESPACES = ("files", "github", "jira", "confluence", "outline", "notion", "slack")


class BuildRefused(Exception):
    """Why a source is not built, in words for the user."""


def isolation(kind: str) -> dict[str, None]:
    """Overlay that hides the other sources' tables while ``kind`` is built.

    Every registered table is validated on bind, so a partial one (a saved
    ``[sources.jira]`` email) would otherwise fail an unrelated build.
    """
    return {f"sources.{other}": None for other in _NAMESPACES if other != kind}


def github_host(source: SourceDeclaration) -> str:
    url = source.options.get("url") or "github.com"
    return url.removeprefix("https://").removeprefix("http://").strip("/")


def source_url(source: SourceDeclaration) -> str:
    """What ``index create`` takes as the URL (GitHub: the host); "" for Notion and Slack."""
    if source.type in ("notion", "slack"):
        return ""
    if source.type == "github":
        return github_host(source)
    if source.type == "outline":
        from indexed.connectors.outline.schema import OUTLINE_CLOUD_URL

        return (source.options.get("url") or OUTLINE_CLOUD_URL).rstrip("/")
    return source.options["url"].rstrip("/")


def connector_type(source: SourceDeclaration) -> str:
    """Cloud or Server, as ``index create`` detects it from the URL."""
    from indexed.cli.knowledge.commands._create_schema import (
        SOURCE_SPECS,
        resolve_source,
    )

    return resolve_source(SOURCE_SPECS[source.type], source_url(source))[0]


def _overlay(source: SourceDeclaration) -> dict[str, Any]:
    """Every option deciding what is read and from where, defaults included."""
    options = source.options
    if source.type == "github":
        from indexed.connectors.github.schema import GitHubConfig

        unset = ("project", "graphql_url", "state", "labels")
        unset += ("include_pull_requests",)
        values: dict[str, Any] = {
            key: GitHubConfig.model_fields[key].default for key in unset
        }
        values |= {"repos": list(options["repos"]), "host": github_host(source)}
    elif source.type == "slack":
        from indexed.connectors.slack.schema import SlackConfig

        unset = ("max_age_days", "max_threads", "include_files", "url")
        values = {key: SlackConfig.model_fields[key].default for key in unset}
        values |= options
    elif source.type == "notion":
        keys = ("pages", "databases", "exclude", "database_filters")
        values = {key: options.get(key) or None for key in keys}
    else:
        values = {"url": source_url(source)}
        if source.type == "outline":
            values |= {"collection_ids": None}
        else:
            values["query"] = options["query"]
    return isolation(source.type) | {
        f"sources.{source.type}.{key}": value for key, value in values.items()
    }


def _tls_overlay(kind: str) -> dict[str, bool]:
    """``verify_ssl`` as the user's global config says, never the repository's."""
    if kind not in ("github", "outline"):
        return {}
    from indexed.config.store import TomlStore

    data = TomlStore(mode_override="global").read_disk_only_for_mode("global")
    value = data.get("sources", {}).get(kind, {}).get("verify_ssl", True)
    return {f"sources.{kind}.verify_ssl": value}


# --- trust -------------------------------------------------------------------


def _endpoint(source: SourceDeclaration) -> str | None:
    """The URL the token goes to; ``None`` when the API address is fixed."""
    if source.type in ("notion", "slack"):
        return None
    if source.type != "github":
        return source_url(source)
    from indexed.connectors.github.schema import GitHubConfig

    return GitHubConfig(host=github_host(source)).resolve_graphql_url()


def _public_cloud(kind: str, origin: str) -> bool:
    parts = urlsplit(origin)
    if parts.scheme != "https" or parts.port is not None:
        return False
    host = parts.hostname or ""
    if kind == "github":
        return host in ("github.com", "api.github.com") or host.endswith(".ghe.com")
    if kind == "outline":
        return host == "app.getoutline.com"
    return host.endswith(".atlassian.net")


class TrustGate:
    """Asks once per new origin and remembers only an approval."""

    def __init__(self, approved: Collection[str], *, interactive: bool) -> None:
        self._flagged = frozenset(approved)
        self._declined: set[str] = set()
        self._interactive = interactive

    def check(
        self, source: SourceDeclaration, variables: str, built_url: str | None
    ) -> None:
        """Raise :class:`BuildRefused` unless the token may go to ``source``'s host.

        ``built_url`` is where the collection being rebuilt already reads from.
        """
        url = _endpoint(source)
        if url is None:
            return
        from indexed.config.trusted_hosts import TrustedHosts, origin_of

        try:
            origin = origin_of(url)
        except ValueError:
            raise BuildRefused(
                f"'url' in [sources.{source.name}] has no usable host."
            ) from None
        if _public_cloud(source.type, origin) or _same_origin(built_url, origin):
            return
        store = TrustedHosts()
        if origin in store.origins():
            return
        if origin not in self._flagged and not self._confirm(source, origin, variables):
            flag = origin.removeprefix("https://")
            raise BuildRefused(
                f"{origin} is not a trusted host, so {variables} was not sent. To "
                f"trust it, run `indexed init --trust-host {flag}`."
            )
        try:
            store.add(origin)
        except OSError as exc:
            _line(f"Could not remember {origin}: {exc}")

    def _confirm(self, source: SourceDeclaration, origin: str, variables: str) -> bool:
        if not self._interactive or origin in self._declined:
            return False
        approved = prompts.confirm(
            f"'{source.name}' sends {variables} to {origin}, a host you have not "
            "trusted yet. Trust it?",
            default=False,
        )
        if not approved:
            self._declined.add(origin)
        return approved


def _same_origin(url: str | None, origin: str) -> bool:
    from indexed.config.trusted_hosts import origin_of

    try:
        return bool(url) and origin_of(str(url)) == origin
    except ValueError:
        return False


# --- building ----------------------------------------------------------------


def build(
    ctx: CliContext,
    source: SourceDeclaration,
    *,
    rebuild: bool,
    gate: TrustGate,
    interactive: bool,
) -> int:
    """Create or rebuild one remote collection; returns its document count."""
    from indexed.cli.knowledge.commands._create_helpers import (
        _restore_config_toml,
        _snapshot_config_toml,
    )
    from indexed.cli.utils.credentials import credential_variables
    from indexed.core.engine import source_reader

    source_type = connector_type(source)
    built_url = None
    if rebuild:
        reader = source_reader(source.name, str(ctx.collections_path)) or {}
        built_url = reader.get("graphqlUrl") or reader.get("baseUrl")
    gate.check(source, credential_variables(source_type), built_url)

    # A failed build leaves no prompted email or login behind.
    config_path = ctx.config_service.store.resolved_config_path()
    snapshot = _snapshot_config_toml(config_path)
    done = False
    try:
        with ctx.config_service.temporary_overlay(
            _overlay(source) | _tls_overlay(source.type),
            replace=(f"sources.{source.type}.database_filters",),
        ):
            _credentials(ctx, source, source_type, interactive=interactive)
            documents = _create(ctx, source, source_type, rebuild=rebuild)
        done = True
        return documents
    finally:
        if not done:
            _restore_config_toml(config_path, snapshot)


def _credentials(
    ctx: CliContext,
    source: SourceDeclaration,
    source_type: str,
    *,
    interactive: bool,
) -> None:
    from indexed.cli.utils.credentials import (
        ensure_credentials_for_source,
        missing_credentials,
    )

    namespace = f"sources.{source.type}"
    host = github_host(source) if source.type == "github" else None

    def missing() -> str:
        return missing_credentials(source_type, ctx.config_service, namespace, host)

    needed = missing()
    if needed and interactive and source.type != "github":
        try:
            ensure_credentials_for_source(
                source_type, ctx.config_service, namespace=namespace
            )
        except typer.Exit as exc:
            if exc.exit_code == prompts.CANCEL_EXIT_CODE:
                raise
        except EOFError:
            pass
        needed = missing()
    if needed:
        raise BuildRefused(
            f"No credential. Set {needed} (environment or .env), then run "
            "`indexed init` again."
        )


def _create(
    ctx: CliContext, source: SourceDeclaration, source_type: str, *, rebuild: bool
) -> int:
    from indexed.cli.composition import wiring_kwargs_for_create
    from indexed.cli.utils.format import format_source_type
    from indexed.core.engine import SourceConfig, create, status

    config = SourceConfig.model_validate(
        {
            "name": source.name,
            "type": source_type,
            "base_url_or_path": source_url(source),
            "query": source.options.get("query"),
        }
    )
    collections_path = str(ctx.collections_path)
    title = (
        build_progress_title("Creating", source.name, format_source_type(source_type))
        if not is_simple_output()
        else locator_heading(source.name)
    )
    with create_phased_progress(title=title) as progress:
        create(
            [config],
            use_cache=False,
            force=rebuild,
            # The current config must not move an existing index elsewhere.
            rebuild_of=ctx.collections_path / source.name if rebuild else None,
            phased_progress=progress,
            collections_path=collections_path,
            caches_path=str(ctx.caches_path),
            **wiring_kwargs_for_create(ctx),
        )
    return status([source.name], collections_path=collections_path)[
        0
    ].number_of_documents


def _line(text: str) -> None:
    console.print(render_user_text(text, target=console), soft_wrap=True)
