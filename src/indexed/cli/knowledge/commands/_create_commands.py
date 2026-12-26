"""The six ``create`` subcommand shells.

Each shell only maps its own CLI options into ``cli_overrides`` and delegates to
the shared, schema-driven handler ``create._create``. The interface
(``indexed index create files|jira|confluence|outline|notion|github|slack``) is unchanged. These
shells reference none of the interactive-prompt seams the create tests patch, so
they live outside ``create.py`` and are re-exported from it via ``__getattr__``.
"""

from typing import Any, Dict

import typer

from . import _create_options as _opt
from .create import _create

app = typer.Typer(help="Create new collections")


@app.callback(invoke_without_command=True)
def create_group(
    ctx: typer.Context,
    engine: _opt.GroupEngineOpt = None,
) -> None:
    """Create new collections."""
    # `index create --engine v2 files ...`: the group tier of the same flag the
    # root callback owns (app.py's `_init_app`), so R1's "MUST show it in
    # `index create --help`" surface is real and not just documented. It writes
    # the SAME normalized `ctx.obj["engine"]` slot the root writes and
    # `execute_create_command` already reads back via `get_context_value`
    # (Click hands a child context its parent's `obj` object, so this mutates
    # the root's dict) — no new plumbing, and no effect on the leaf `--engine`,
    # which still wins because it arrives as an explicit kwarg.
    #
    # `isinstance` guards two paths at once: the flag genuinely unset (None),
    # and a direct call in tests where the unpassed default is still typer's
    # `OptionInfo`. Only an explicitly-passed value writes, so an unflagged
    # `create` never clobbers a root-level `--engine` with None.
    bare = ctx.invoked_subcommand is None and not ctx.resilient_parsing
    if bare:
        from ... import wizards

        # Before the engine check: a piped bare run keeps the parser's error.
        wizards.require_terminal(ctx)

    if isinstance(engine, str):
        from indexed.cli.composition import normalize_engine_selector

        ctx.ensure_object(dict)
        ctx.obj["engine"] = normalize_engine_selector(engine)

    if bare:
        wizards.create_collection(ctx)


@app.command("files", help="Create a new collection from local files or folders.")
def create_files(
    collection: _opt.CollectionFilesOpt = "files",
    path: _opt.PathOpt = None,
    include: _opt.IncludeOpt = None,
    exclude: _opt.ExcludeOpt = None,
    fail_fast: _opt.FailFastOpt = False,
    use_cache: _opt.UseCacheFilesOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    respect_gitignore: _opt.RespectGitignoreOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
    checkout_index: bool = typer.Option(
        False,
        "--checkout-index",
        help="Track a separate files index for each Git worktree and branch.",
    ),
) -> None:
    """Create a Files collection with parameter resolution and progress tracking."""
    cli_overrides: Dict[str, Any] = {}
    if path:
        cli_overrides["path"] = path
    if include:
        cli_overrides["include_patterns"] = include
    if exclude:
        cli_overrides["exclude_patterns"] = exclude
    if fail_fast:
        cli_overrides["fail_fast"] = fail_fast
    if respect_gitignore is not None:
        cli_overrides["respect_gitignore"] = respect_gitignore

    _create(
        "files",
        collection=collection,
        url=None,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
        checkout_index=checkout_index is True,
    )


@app.command(
    "jira", help="Create a new collection from Jira issues using a base JQL query."
)
def create_jira(
    collection: _opt.CollectionJiraOpt = "jira",
    url: _opt.JiraUrlOpt = None,
    jql: _opt.JqlOpt = None,
    email: _opt.AtlassianEmailOpt = None,
    token: _opt.AtlassianTokenOpt = None,
    use_cache: _opt.UseCacheJiraOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create a Jira collection with parameter resolution and progress tracking."""
    cli_overrides: Dict[str, Any] = {}
    if jql:
        cli_overrides["query"] = jql
    if email:
        cli_overrides["email"] = email
    if token:
        cli_overrides["api_token"] = token

    _create(
        "jira",
        collection=collection,
        url=url,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )


@app.command(
    "confluence",
    help="Create a new collection from Confluence pages using a base CQL query.",
)
def create_confluence(
    collection: _opt.CollectionConfluenceOpt = "confluence",
    url: _opt.ConfluenceUrlOpt = None,
    cql: _opt.CqlOpt = None,
    email: _opt.AtlassianEmailOpt = None,
    token: _opt.AtlassianTokenOpt = None,
    read_all_comments: _opt.ReadAllCommentsOpt = None,
    use_cache: _opt.UseCacheConfluenceOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create a Confluence collection with parameter resolution and progress tracking."""
    cli_overrides: Dict[str, Any] = {}
    if cql:
        cli_overrides["query"] = cql
    if email:
        cli_overrides["email"] = email
    if token:
        cli_overrides["api_token"] = token
    if read_all_comments is not None:
        cli_overrides["read_all_comments"] = read_all_comments

    _create(
        "confluence",
        collection=collection,
        url=url,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )


@app.command(
    "outline",
    help="Create a new collection from an Outline Wiki workspace (Cloud or self-hosted).",
)
def create_outline(
    collection: _opt.CollectionOutlineOpt = "outline",
    url: _opt.OutlineUrlOpt = None,
    token: _opt.OutlineTokenOpt = None,
    collection_id: _opt.CollectionIdOpt = None,
    include_attachments: _opt.IncludeAttachmentsOpt = None,
    ocr: _opt.OcrOpt = None,
    use_cache: _opt.UseCacheOutlineOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create an Outline Wiki collection (Cloud or any self-hosted deployment)."""
    cli_overrides: Dict[str, Any] = {}
    if token:
        cli_overrides["api_token"] = token
    if collection_id:
        cli_overrides["collection_ids"] = list(collection_id)
    if include_attachments is not None:
        cli_overrides["include_attachments"] = include_attachments
    if ocr is not None:
        cli_overrides["ocr_enabled"] = ocr

    _create(
        "outline",
        collection=collection,
        url=url,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )


@app.command("notion", help="Create a new collection from a Notion workspace.")
def create_notion(
    collection: _opt.CollectionNotionOpt = "notion",
    token: _opt.NotionTokenOpt = None,
    page_id: _opt.NotionPageIdOpt = None,
    database_id: _opt.NotionDatabaseIdOpt = None,
    exclude_id: _opt.NotionExcludeIdOpt = None,
    use_cache: _opt.UseCacheOutlineOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create a Notion collection: everything shared, or the selected subtrees."""
    cli_overrides: Dict[str, Any] = {}
    if token:
        cli_overrides["token"] = token
    if page_id:
        cli_overrides["pages"] = list(page_id)
    if database_id:
        cli_overrides["databases"] = list(database_id)
    if exclude_id:
        cli_overrides["exclude"] = list(exclude_id)

    _create(
        "notion",
        collection=collection,
        url=None,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )


@app.command(
    "github",
    help="Create a new collection from GitHub issues, pull requests, and/or a Projects v2 board.",
)
def create_github(
    collection: _opt.CollectionGithubOpt = "github",
    host: _opt.GithubHostOpt = None,
    repo: _opt.GithubRepoOpt = None,
    project: _opt.GithubProjectOpt = None,
    token: _opt.GithubTokenOpt = None,
    state: _opt.GithubStateOpt = None,
    label: _opt.GithubLabelOpt = None,
    include_pull_requests: _opt.GithubIncludePullRequestsOpt = None,
    use_cache: _opt.UseCacheOutlineOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create a GitHub collection from repos and/or a Projects v2 board."""
    cli_overrides: Dict[str, Any] = {}
    if repo:
        cli_overrides["repos"] = list(repo)
    if project:
        cli_overrides["project"] = project
    if token:
        cli_overrides["token"] = token
    if state:
        cli_overrides["state"] = state
    if label:
        cli_overrides["labels"] = list(label)
    if include_pull_requests is not None:
        cli_overrides["include_pull_requests"] = include_pull_requests

    _create(
        "github",
        collection=collection,
        url=host,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )


@app.command("slack", help="Create a new collection from Slack channels.")
def create_slack(
    collection: _opt.CollectionSlackOpt = "slack",
    channel: _opt.SlackChannelOpt = None,
    max_age_days: _opt.SlackMaxAgeDaysOpt = None,
    max_threads: _opt.SlackMaxThreadsOpt = None,
    include_files: _opt.SlackIncludeFilesOpt = None,
    use_cache: _opt.UseCacheOutlineOpt = True,
    force: _opt.ForceOpt = False,
    verbose: _opt.VerboseOpt = False,
    json_logs: _opt.JsonLogsOpt = False,
    log_level: _opt.LogLevelOpt = None,
    local: _opt.LocalOpt = False,
    engine: _opt.EngineOpt = None,
) -> None:
    """Create a Slack collection from the listed channels."""
    cli_overrides: Dict[str, Any] = {}
    if channel:
        cli_overrides["channels"] = list(channel)
    if max_age_days is not None:
        cli_overrides["max_age_days"] = max_age_days
    if max_threads is not None:
        cli_overrides["max_threads"] = max_threads
    if include_files is not None:
        cli_overrides["include_files"] = include_files

    _create(
        "slack",
        collection=collection,
        url=None,
        cli_overrides=cli_overrides,
        use_cache=use_cache,
        force=force,
        verbose=verbose,
        json_logs=json_logs,
        log_level=log_level,
        local=local,
        engine=engine,
    )
