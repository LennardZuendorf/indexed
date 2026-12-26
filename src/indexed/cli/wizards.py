"""Pickers and the create wizard (R4); without a person, today's usage error."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import typer

from indexed.config.collection_names import is_valid_collection_name
from indexed.config.errors import IndexedError

from .utils import prompts
from .utils.components import get_dim_style, print_error
from .utils.components.info_row import print_fact_rows
from .utils.console import console, render_user_text, strip_control
from .utils.format import format_size, format_time

if TYPE_CHECKING:  # pragma: no cover - typing only
    from indexed.config import ConfigService

    from .composition import CliContext
    from .knowledge.commands._create_schema import SourceSpec

_ALL = ""
#: What typed input can raise from path and name handling.
_UNUSABLE = (ValueError, RuntimeError, OSError)


def _context(ctx: typer.Context) -> "CliContext":
    from .composition import resolve_collections_context

    mode = ctx.obj.get("mode_override") if ctx.obj else None
    return resolve_collections_context(mode_override=mode, strict_selection=False)


def _can_ask(ctx: typer.Context) -> bool:
    """A person is there, and did not ask this command for JSON."""
    return prompts.can_prompt() and not ctx.params.get("json_output")


def require_terminal(ctx: typer.Context) -> None:
    if not prompts.can_prompt():
        ctx.fail("Missing command.")


def _no_collections(message: str) -> None:
    from .utils.storage_info import print_create_help

    console.print(f"\n[{get_dim_style()}]{message}[/{get_dim_style()}]")
    print_create_help(console)
    raise typer.Exit(0)


# --- Pickers ---
def ask_search(ctx: typer.Context, collection: str | None) -> tuple[str, str | None]:
    """The query, and the collection when more than one is in scope."""
    if not _can_ask(ctx):
        raise prompts.missing_argument(ctx, "query")
    names: list[str] = []
    if collection is None:
        from indexed.core.engine import status

        cli_ctx = _context(ctx)
        names = [s.name for s in status(collections_path=str(cli_ctx.collections_path))]
        if cli_ctx.selection is not None:
            names = [name for name in cli_ctx.selection.names if name in names]
        elif not names:
            _no_collections("No collections found to search")

    query = prompts.text("Search for:", required=True)
    if len(names) > 1:
        picked = prompts.select(
            "Which collection?",
            [(_ALL, "All collections"), *((name, name) for name in names)],
        )
        collection = picked or None
    return query, collection


def pick_collection(
    ctx: typer.Context,
    message: str,
    *,
    local_only: bool = False,
    include_unreadable: bool = False,
) -> str | None:
    """Pick one stored collection; ``None`` when nobody can be asked."""
    if not prompts.can_prompt():
        return None
    from indexed.core.engine import inspect

    collections_path = str(_context(ctx).collections_path)
    found = inspect(collections_path=collections_path)
    unreadable = []
    if include_unreadable:
        unreadable = _unreadable(collections_path, {c.name for c in found})
    if not found and not unreadable:
        _no_collections("No collections found")
    if local_only:
        found = [c for c in found if (c.source_type or "localFiles") == "localFiles"]
        if not found:
            print_error("No collection reads from a local directory")
            raise typer.Exit(1)

    choices = []
    for coll in found:
        facts = [coll.name, f"{coll.number_of_documents} documents"]
        if coll.disk_size_bytes:
            facts.append(format_size(coll.disk_size_bytes))
        if coll.updated_time:
            facts.append(f"updated {format_time(coll.updated_time)}")
        choices.append((coll.name, " · ".join(facts)))
    choices += [(name, f"{name} · unreadable") for name in unreadable]
    return prompts.select(message, choices)


def _unreadable(collections_path: str, readable: set[str]) -> list[str]:
    """Stored collections ``inspect`` leaves out because it cannot read them."""
    from indexed.core.engine import collection_exists

    base = Path(collections_path)
    if not base.is_dir():
        return []
    return sorted(
        entry.name
        for entry in base.iterdir()
        if entry.name not in readable
        and is_valid_collection_name(entry.name)
        and collection_exists(entry.name, collections_path=collections_path)
    )


def ask_reference(ctx: typer.Context) -> str:
    if not _can_ask(ctx):
        raise prompts.missing_argument(ctx, "reference")
    return prompts.text("Result reference:", required=True)


def ask_key(ctx: typer.Context, config: "ConfigService") -> str:
    """Pick one of the keys a registered config spec declares."""
    if not prompts.can_prompt():
        raise prompts.missing_argument(ctx, "key")
    from .composition import register_app_config

    register_app_config(config)
    return prompts.autocomplete(
        "Configuration key (tab to list):", config.registered_keys()
    )


def ask_setting(
    ctx: typer.Context, config: "ConfigService", key: str | None, value: str | None
) -> tuple[str, str]:
    """Fill in the key and value ``config set`` was not given."""
    if key is None:
        key = ask_key(ctx, config)
    if value is None:
        if not prompts.can_prompt():
            raise prompts.missing_argument(ctx, "value")
        from indexed.config.commands._helpers import _is_sensitive_key

        message = f"Value for {key}:"
        if _is_sensitive_key(key):
            value = prompts.secret(message)
        else:
            value = prompts.text(message, required=True)
    return key, value


# --- Install ---
def install_hosts(ctx: typer.Context) -> None:
    """Pick hosts, show each plan, confirm once, then install."""
    require_terminal(ctx)
    from .installer.spec import HOSTS

    picked = prompts.checkbox(
        "Connect which coding agents?",
        [(name, spec.title) for name, spec in HOSTS.items()],
    )
    failed = False

    def run(name: str, *, dry_run: bool) -> bool:
        nonlocal failed
        console.print()
        try:
            _run_subcommand(ctx, name, ["--dry-run"] if dry_run else [])
        except typer.Exit as exc:
            # The command already said why; the other hosts still run.
            failed = failed or exc.exit_code != 0
            return exc.exit_code == 0
        return True

    planned = [name for name in picked if run(name, dry_run=True)]
    if planned:
        console.print()
        if prompts.confirm(f"Install for {', '.join(planned)}?"):
            for name in planned:
                run(name, dry_run=False)
        else:
            console.print("Cancelled")
    if failed:
        raise typer.Exit(1)


# --- Create wizard ---
def create_collection(ctx: typer.Context) -> None:
    """Choose source, fields and name, review, then run the source's command."""
    require_terminal(ctx)
    from .knowledge.commands._create_schema import SOURCE_SPECS

    key = prompts.select(
        "Create a collection from:",
        [(name, spec.display_name) for name, spec in SOURCE_SPECS.items()],
    )
    spec = SOURCE_SPECS[key]
    cli_ctx = _context(ctx)
    values = _ask_fields(spec, cli_ctx.config_service)
    name, force = _ask_name(_default_name(key, values), str(cli_ctx.collections_path))

    rows = [("Source", spec.display_name)]
    for param, value in values.items():
        shown = ", ".join(value) if isinstance(value, list) else value
        rows.append((param, _without_userinfo(param, shown)))
    rows.append(("Collection", name))
    if force:
        rows.append(("Overwrite", "yes"))
    console.print()
    print_fact_rows(console, rows)
    if not prompts.confirm("Create this collection?", default=True):
        console.print("Cancelled")
        raise typer.Exit(0)

    arguments: dict[str, Any] = {"collection": name, **values}
    if force:
        arguments["force"] = True
    command: Any = ctx.command
    flags = {
        param.name: param.opts[0] for param in command.get_command(ctx, key).params
    }
    _run_subcommand(ctx, key, _argv(flags, arguments))

    if ctx.obj and ctx.obj.get("engine"):
        arguments["engine"] = ctx.obj["engine"]
    shown = {k: _without_userinfo(k, v) for k, v in arguments.items()}
    words = ["indexed"]
    if ctx.obj and ctx.obj.get("mode_override") == "local":
        words.append("--local")
    words += ["index", "create", key, *_argv(flags, shown)]
    console.print("Run this again with:")
    console.print(
        render_user_text(
            f"  {shlex.join(strip_control(word) for word in words)}", target=console
        ),
        soft_wrap=True,
    )


def _run_subcommand(ctx: typer.Context, name: str, args: list[str]) -> None:
    """Run a sibling subcommand through its own parser, as if typed."""
    group: Any = ctx.command
    command = group.get_command(ctx, name)
    with command.make_context(name, args, parent=ctx) as child:
        command.invoke(child)


def _argv(flags: dict[str | None, str], arguments: dict[str, Any]) -> list[str]:
    """``--flag value`` words for the parameters; the wizard collects no secret."""
    words: list[str] = []
    for name, value in arguments.items():
        if value is True:
            words.append(flags[name])
            continue
        for item in value if isinstance(value, list) else [value]:
            words += [flags[name], item]
    return words


def _ask_fields(spec: "SourceSpec", config: "ConfigService") -> dict[str, Any]:
    values: dict[str, Any] = {}
    if spec.has_url:
        default = config.get(f"{spec.namespace}.{spec.source_path_key}") or (
            spec.url_default_fn() if spec.url_default_fn else ""
        )
        values[spec.url_flag.lstrip("-")] = _ask_url(spec.url_label, str(default))

    for field in spec.wizard_fields:
        if field.unless and values.get(field.unless):
            continue
        if field.path:
            values[field.param] = _ask_path(spec, field.param, field.label)
            continue
        raw = prompts.text(f"{field.label}:", required=field.required)
        if field.multiple:
            items = [item.strip() for item in raw.split(",") if item.strip()]
            if items:
                values[field.param] = items
        elif raw:
            values[field.param] = raw
    return values


def _ask_url(label: str, default: str) -> str:
    while True:
        url = prompts.text(f"{label}:", default=default, required=True)
        try:
            urlsplit(url if "://" in url else f"//{url}")
        except ValueError as exc:
            print_error(f"Not a usable {label}: {exc}")
            continue
        return url


def _ask_path(spec: "SourceSpec", param: str, label: str) -> str:
    while True:
        raw = prompts.text(f"{label}:", required=True, path=True)
        try:
            path = spec.fields_by_name[param].parse(raw)
            if Path(path).exists():
                return path
        except _UNUSABLE as exc:
            print_error(strip_control(str(exc)))
            continue
        print_error(f"Path does not exist: {strip_control(path)}")


def _default_name(key: str, values: dict[str, Any]) -> str:
    """A name from the folder, repository or project; the source key otherwise."""
    name = ""
    if path := values.get("path"):
        target = Path(path)
        name = target.stem if target.is_file() else target.name
    elif repos := values.get("repo"):
        name = repos[0].rsplit("/", 1)[-1]
    elif project := values.get("project"):
        name = project.replace("/", "-")
    elif query := values.get("jql") or values.get("cql"):
        match = re.search(r"\b(?:project|space)\s*=\s*[\"']?([\w-]+)", query, re.I)
        name = match.group(1) if match else ""
    return re.sub(r"[^\w.-]+", "-", name).strip("-.") or key


def _ask_name(default: str, collections_path: str) -> tuple[str, bool]:
    """A usable name, and whether the person agreed to overwrite it."""
    from indexed.core.engine import collection_exists, preflight_create

    while True:
        name = prompts.text("Collection name:", default=default, required=True)
        # Path.exists() swallows ENAMETOOLONG on 3.14, so check the length here.
        if len(name.encode()) > 255:
            print_error("Collection name is too long")
            continue
        try:
            preflight_create(name, collections_path=collections_path)
            exists = collection_exists(name, collections_path=collections_path)
        except (IndexedError, *_UNUSABLE) as exc:
            print_error(strip_control(str(exc)))
            continue
        if not exists:
            return name, False
        if prompts.confirm(
            f"Collection '{strip_control(name)}' exists. Overwrite its index?"
        ):
            return name, True


def _without_userinfo(param: str, value: Any) -> Any:
    """Drop ``user:password@`` from a URL or host before it is shown."""
    if param not in ("url", "host"):
        return value
    parts = urlsplit(value if "://" in value else f"//{value}")
    if "@" not in parts.netloc:
        return value
    clean = urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))
    return clean if "://" in value else clean.removeprefix("//")
