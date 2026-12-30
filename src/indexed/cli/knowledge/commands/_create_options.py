"""Annotated typer option aliases for the ``create`` subcommands.

Factoring the per-option ``typer.Option`` metadata into reusable ``Annotated``
aliases keeps the four command signatures in ``_create_commands.py`` to one line
per parameter while preserving the exact flags, help text, and help panels.
"""

from typing import Annotated, List, Optional

import typer

_LOG = "Logging"
_STORE = "Storage"

# Shared across every source (identical help text) -------------------------- #
ForceOpt = Annotated[
    bool,
    typer.Option(
        "--force",
        help="Delete any existing collection with the same name before creating a new one.",
    ),
]
VerboseOpt = Annotated[
    bool,
    typer.Option(
        "--verbose",
        "-v",
        help="Enable verbose (INFO) logging",
        rich_help_panel=_LOG,
    ),
]
JsonLogsOpt = Annotated[
    bool,
    typer.Option(
        "--json-logs",
        help="Output logs as JSON (structured)",
        rich_help_panel=_LOG,
    ),
]
LogLevelOpt = Annotated[
    Optional[str],
    typer.Option(
        "--log-level",
        help="Set logging level (DEBUG, INFO, WARNING, ERROR)",
        rich_help_panel=_LOG,
    ),
]
LocalOpt = Annotated[
    bool,
    typer.Option(
        "--local",
        help="Save the collection to .indexed/ in the current directory instead of ~/.indexed/",
        rich_help_panel=_STORE,
    ),
]
EngineOpt = Annotated[
    Optional[str],
    typer.Option(
        "--engine",
        help="Confirm the collection engine (v2)",
        rich_help_panel=_STORE,
    ),
]
# Group-level twin for the ``create`` callback (``index create --engine v2
# files ...``). Same flag and wording as ``EngineOpt``; no help panel, so
# ``index create --help`` lists it in the main Options block — the group has no
# other Storage options for a panel to hold.
GroupEngineOpt = Annotated[
    Optional[str],
    typer.Option(
        "--engine",
        help="Confirm the collection engine (v2)",
    ),
]

# Files --------------------------------------------------------------------- #
CollectionFilesOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: files).",
    ),
]
PathOpt = Annotated[
    Optional[str],
    typer.Option(
        "--path",
        "-p",
        help="Path to the directory to index, or a single file (from config or prompt if not provided).",
    ),
]
IncludeOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--include",
        help="List of regex patterns for files/directories to include (can be specified multiple times).",
        show_default=False,
    ),
]
ExcludeOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--exclude",
        help="List of regex patterns for files/directories to exclude (can be specified multiple times).",
        show_default=False,
    ),
]
FailFastOpt = Annotated[
    bool,
    typer.Option(
        "--fail-fast/--no-fail-fast",
        help="Stop and abort if the first file read error occurs.",
    ),
]
UseCacheFilesOpt = Annotated[
    bool,
    typer.Option(
        "--use-cache/--no-cache",
        hidden=True,
    ),
]
RespectGitignoreOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--gitignore/--no-gitignore",
        help="Respect .gitignore files and skip noise directories (node_modules, .venv, etc.).",
    ),
]

# Jira ---------------------------------------------------------------------- #
CollectionJiraOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: jira).",
    ),
]
JiraUrlOpt = Annotated[
    Optional[str],
    typer.Option(
        "--url",
        "-u",
        help="Base URL of the Jira instance (from config or prompt if not provided).",
    ),
]
JqlOpt = Annotated[
    Optional[str],
    typer.Option(
        "--jql",
        "--query",
        "-q",
        help="JQL query (from config or prompt if not provided).",
    ),
]
AtlassianEmailOpt = Annotated[
    Optional[str],
    typer.Option(
        "--email",
        help="Atlassian account email (overrides config/env).",
    ),
]
AtlassianTokenOpt = Annotated[
    Optional[str],
    typer.Option(
        "--token",
        help="Atlassian API token (overrides env ATLASSIAN_TOKEN).",
    ),
]
UseCacheJiraOpt = Annotated[
    bool,
    typer.Option(
        "--use-cache/--no-cache",
        hidden=True,
    ),
]

# Confluence ---------------------------------------------------------------- #
CollectionConfluenceOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: confluence).",
    ),
]
ConfluenceUrlOpt = Annotated[
    Optional[str],
    typer.Option(
        "--url",
        "-u",
        help="Base URL of the Confluence instance (from config or prompt if not provided).",
    ),
]
CqlOpt = Annotated[
    Optional[str],
    typer.Option(
        "--cql",
        "--query",
        "-q",
        help="CQL query (from config or prompt if not provided).",
    ),
]
ReadAllCommentsOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--read-all-comments/--first-level-comments",
        help="Read all nested comments if enabled, otherwise include only first-level comments.",
    ),
]
UseCacheConfluenceOpt = Annotated[
    bool,
    typer.Option(
        "--use-cache/--no-cache",
        hidden=True,
    ),
]

# Outline ------------------------------------------------------------------- #
CollectionOutlineOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: outline).",
    ),
]
OutlineUrlOpt = Annotated[
    Optional[str],
    typer.Option(
        "--url",
        "-u",
        help="Outline base URL. Defaults to https://app.getoutline.com (Cloud). Provide your own domain for self-hosted Outline.",
    ),
]
OutlineTokenOpt = Annotated[
    Optional[str],
    typer.Option(
        "--token",
        help="Outline API token (overrides env OUTLINE_API_TOKEN).",
    ),
]
CollectionIdOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--collection-id",
        help="Restrict to specific Outline collection IDs (can be specified multiple times). Defaults to all collections.",
        show_default=False,
    ),
]
IncludeAttachmentsOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--include-attachments/--no-include-attachments",
        help="Download and OCR inline images and file attachments.",
    ),
]
OcrOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--ocr/--no-ocr",
        help="Enable OCR for image attachments.",
    ),
]
UseCacheOutlineOpt = Annotated[
    bool,
    typer.Option(
        "--use-cache/--no-cache",
        hidden=True,
    ),
]

# Notion -------------------------------------------------------------------- #
CollectionNotionOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: notion).",
    ),
]
NotionTokenOpt = Annotated[
    Optional[str],
    typer.Option(
        "--token",
        help="Notion integration token (overrides env NOTION_TOKEN).",
    ),
]
NotionPageIdOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--page-id",
        help="Page id or URL to index with everything under it (repeatable).",
        show_default=False,
    ),
]
NotionDatabaseIdOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--database-id",
        help="Database id or URL to index with every row (repeatable). Row filters come from sources.notion.database_filters in config.toml.",
        show_default=False,
    ),
]
NotionExcludeIdOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--exclude-id",
        help="Page tree or database to leave out (repeatable).",
        show_default=False,
    ),
]

# GitHub ---------------------------------------------------------------------- #
CollectionGithubOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: github).",
    ),
]
GithubHostOpt = Annotated[
    Optional[str],
    typer.Option(
        "--host",
        help="GitHub host: github.com (default), SUBDOMAIN.ghe.com, or a GHES hostname.",
    ),
]
GithubRepoOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--repo",
        help="owner/repo to index (can be specified multiple times).",
        show_default=False,
    ),
]
GithubProjectOpt = Annotated[
    Optional[str],
    typer.Option(
        "--project",
        help="owner/number Projects v2 board to index across its linked repos.",
    ),
]
GithubTokenOpt = Annotated[
    Optional[str],
    typer.Option(
        "--token",
        help="GitHub access token (overrides env GITHUB_TOKEN and `gh auth token`).",
    ),
]
GithubStateOpt = Annotated[
    Optional[str],
    typer.Option(
        "--state",
        help="Issue/PR state filter: open, closed, or all (default: all).",
    ),
]
GithubLabelOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--label",
        help="Restrict to issues/PRs carrying this label (can be specified multiple times).",
        show_default=False,
    ),
]
GithubIncludePullRequestsOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--include-pull-requests/--no-include-pull-requests",
        help="Include pull request threads in addition to issues.",
    ),
]

# Slack --------------------------------------------------------------------- #
CollectionSlackOpt = Annotated[
    str,
    typer.Option(
        "--collection",
        "-c",
        help="Name of the collection (default: slack).",
    ),
]
SlackChannelOpt = Annotated[
    Optional[List[str]],
    typer.Option(
        "--channel",
        "-ch",
        help="Channel name or ID to index (repeatable).",
        show_default=False,
    ),
]
SlackMaxAgeDaysOpt = Annotated[
    Optional[int],
    typer.Option(
        "--max-age-days",
        min=0,
        help="Index only the last N days; 0 for no limit (default: 365).",
        show_default=False,
    ),
]
SlackMaxThreadsOpt = Annotated[
    Optional[int],
    typer.Option(
        "--max-threads",
        min=0,
        help="Newest threads kept per channel; 0 for no limit (default: 500).",
        show_default=False,
    ),
]
SlackIncludeFilesOpt = Annotated[
    Optional[bool],
    typer.Option(
        "--include-files/--no-include-files",
        help="Index canvases and file contents; needs files:read (default: on).",
        show_default=False,
    ),
]
