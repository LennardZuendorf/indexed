"""One installer driven by a host descriptor: plan, apply, remove, dry-run.

Every host registered for the generic path gets the same lifecycle, and the
only thing that differs is data — the path, the format, the key, the shape of
the entry. That is the whole point: nine installers that cannot drift because
there is one installer.

The invariants, in the order they matter:

* **Nothing is written that was not planned.** A plan is a list of
  ``Change`` objects; ``--dry-run`` prints it and stops.
* **A plan that changes nothing writes nothing.** Re-running an install leaves
  the file byte-for-byte identical, so an upgrade is the same command.
* **A user's entry is not ours to replace.** An ``indexed`` entry that points
  somewhere else is refused, with ``--force`` as the documented override.
* **Removal takes our entry, not the file.** Only a file that ends up holding
  nothing at all — not even a comment — is deleted, because then there is
  nothing left for the user to lose.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, Optional, Sequence

import typer

from indexed.cli import install as base
from indexed.cli.installer import formats
from indexed.cli.installer.spec import HostSpec, config_path, install_workspace
from indexed.cli.utils.components import (
    get_dim_style,
    get_heading_style,
    get_label_style,
    print_error,
    print_success,
    print_warning,
)
from indexed.cli.utils.console import console, render_user_text

SERVER_NAME = "indexed"
SERVER_ARGS = ("mcp", "run")


# --------------------------------------------------------------------------- #
# The server entry, in each host's spelling
# --------------------------------------------------------------------------- #
def server_env(
    spec: HostSpec,
    home: Optional[Path],
    workspace: Optional[Path],
) -> Optional[dict[str, str]]:
    """The environment this entry passes, or ``None`` when it passes none.

    ``HOME`` pins the store; the descriptor's own ``env`` entries carry the
    workspace, so a client that never answers ``roots/list`` still resolves the
    repository it was installed for. A `{workspace}` entry is omitted when no
    workspace was resolved rather than written with an empty value.
    """
    env: dict[str, str] = {}
    if home is not None:
        env["HOME"] = str(home)
    for key, value in spec.env:
        if "{workspace}" in value:
            if workspace is None:
                continue
            env[key] = value.format(workspace=str(workspace))
        else:
            env[key] = value
    return env or None


def build_server_entry(
    spec: HostSpec,
    command: Sequence[str],
    home: Optional[Path],
    workspace: Optional[Path] = None,
) -> dict[str, Any]:
    """One stdio server entry, spelled the way this host's schema spells it.

    `command` is the resolved `indexed …` argv. A `--home` rides along in the
    server's environment, because indexed resolves its collections from HOME —
    not from the config file, and not from the directory the editor was open in.
    `workspace` is the repository the install was scoped to; when it is known it
    is written as ``INDEXED_WORKSPACE`` so the server needs no MCP roots.
    """
    env = server_env(spec, home, workspace)
    if spec.entry_shape == "opencode-local":
        local_entry: dict[str, Any] = {
            "type": "local",
            "command": list(command),
            "enabled": True,
        }
        if env is not None:
            local_entry["environment"] = env
        return local_entry
    entry: dict[str, Any] = {"command": command[0], "args": list(command[1:])}
    if spec.entry_shape == "command+type":
        entry = {"type": "stdio", **entry}
    elif spec.entry_shape == "command+transport":
        entry = {"transport": "stdio", **entry}
    elif spec.entry_shape == "command+enabled":
        entry = {**entry, "enabled": True}
    if env is not None:
        entry["env"] = env
    return entry


def entry_is_ours(spec: HostSpec, entry: object) -> bool:
    """True when the entry at our key is the one this installer writes.

    Matched on the command, not on the name: a user who registered their own
    server called `indexed` (a different binary, or a different program that
    merely ends in "indexed") keeps it, and `--remove` leaves it alone.
    """
    if spec.entry_shape == "opencode-local":
        from indexed.cli import install_opencode

        return install_opencode.server_entry_is_ours(entry)
    return base.server_entry_is_ours(entry)


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def _read_text(path: Path) -> str:
    """The file's exact bytes as text, or "" when it does not exist yet."""
    if not path.is_file():
        return ""
    return base.read_text_raw(path)


def _looks_empty(config_format: str, text: str, path: Path) -> bool:
    """True when nothing a human wrote is left in the document.

    A comment counts as content: a file whose only remaining line is a note is
    still the user's file, and deleting it would be destructive in a way
    `--remove` must never be.
    """
    if config_format == "jsonc":
        from indexed.cli import install_opencode

        return install_opencode.document_is_empty(text)
    try:
        return not formats.read(config_format, text, path)
    except formats.FormatError:  # pragma: no cover - defensive
        return False


def _plan_install(
    spec: HostSpec,
    *,
    command: Sequence[str],
    home: Optional[Path],
    workspace: Optional[Path] = None,
) -> list[base.Change]:
    """One planned write: the config with our entry merged in."""
    path = config_path(spec)
    text = _read_text(path)
    entry = build_server_entry(spec, command, home, workspace)
    if not text.strip():
        merged = formats.fresh(spec.config_format, spec.server_key, entry)
    else:
        merged = formats.merge(spec.config_format, text, spec.server_key, entry, path)
    if not path.is_file():
        action = "created"
    elif merged != text:
        action = "updated"
    else:
        action = "unchanged"
    return [base.Change("Config", path, action, merged)]


def _plan_removal(spec: HostSpec) -> list[base.Change]:
    """One planned change: the config without our entry, or a deletion."""
    path = config_path(spec)
    text = _read_text(path)
    if not text.strip():
        return [base.Change("Config", path, "unchanged")]
    existing = formats.entry_of(
        formats.read(spec.config_format, text, path), spec.server_key
    )
    if existing is None:
        return [base.Change("Config", path, "unchanged")]
    if not entry_is_ours(spec, existing):
        return [base.Change("Config", path, "skipped")]
    remaining = formats.remove(spec.config_format, text, spec.server_key, path)
    if _looks_empty(spec.config_format, remaining, path):
        return [base._deletion("Config", path)]
    return [
        base.Change(
            "Config", path, "updated" if remaining != text else "unchanged", remaining
        )
    ]


def _apply(spec: HostSpec, changes: Sequence[base.Change]) -> None:
    """Write the planned config, keeping its exact newline bytes."""
    base.apply_changes([change for change in changes if change.label != "Config"])
    for change in changes:
        if change.label != "Config" or change.action in ("unchanged", "skipped"):
            continue
        if change.action == "removed":
            if change.keep_backup:
                base.backup_file(change.path)
            with contextlib.suppress(FileNotFoundError):
                change.path.unlink()
            _prune_emptied(change.path.parent)
            continue
        if change.text is None:  # pragma: no cover - defensive
            continue
        base.backup_file(change.path)
        base.write_text_raw_atomic(change.path, change.text)


def _prune_emptied(directory: Path) -> None:
    """Remove a directory this command emptied, never past the host's config dir."""
    # Each host keeps its own tree; walking up one level at a time and stopping
    # at the first non-empty directory is enough and cannot climb out of HOME
    # because a directory that still holds anything refuses to be removed.
    current = directory
    for _ in range(3):
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def _print_path(label: str, value: object) -> None:
    console.print(f"  [{get_label_style()}]{label}[/{get_label_style()}]")
    console.print(render_user_text(value, style=get_dim_style()), soft_wrap=True)


def _print_plan(changes: Sequence[base.Change]) -> None:
    for change in changes:
        if change.action == "unchanged":
            _print_path(change.label, f"{change.path} (already current)")
        elif change.action == "skipped":
            _print_path(change.label, f"{change.path} (not ours - left alone)")
        else:
            _print_path(change.label, f"{change.path} ({change.action})")


def _print_entry(spec: HostSpec, entry: dict[str, Any]) -> None:
    """The line a user can check: what the host will run, under which key."""
    if spec.entry_shape == "opencode-local":
        line = " ".join(entry.get("command") or [])
    else:
        line = " ".join([str(entry.get("command", "")), *entry.get("args", [])])
    _print_path(f"Server ({spec.server_key_label})", line.strip())


def _fail_format(exc: formats.FormatError) -> "typer.Exit":
    """Report a config refusal the way a user should see it."""
    print_error(f"{exc.path.name} {exc.headline}")
    _print_path("File", exc.path)
    _print_path("Reason", exc.reason)
    return typer.Exit(1)


# --------------------------------------------------------------------------- #
# The command body
# --------------------------------------------------------------------------- #
def run(
    spec: HostSpec,
    *,
    dry_run: bool = False,
    home: Optional[str] = None,
    force: bool = False,
    remove: bool = False,
    workspace: Optional[str] = None,
) -> None:
    """Install (or remove) the indexed MCP server for one host.

    ``workspace`` is the repository the server is scoped to. Omitted, it is the
    nearest ``indexed.toml`` at or above the working directory (or an
    ``INDEXED_WORKSPACE`` already exported), so running the install inside a
    repository produces a server that answers clients with no MCP roots.
    """
    console.print()
    console.print(f"[{get_heading_style()}]{spec.title} Setup[/{get_heading_style()}]")
    console.print()

    command = base.resolve_cli_command()
    home_override = Path(home).expanduser().resolve() if home else None
    workspace_path = None if remove else install_workspace(workspace)
    entry = build_server_entry(spec, command, home_override, workspace_path)
    path = config_path(spec)

    try:
        if remove:
            changes = _plan_removal(spec)
        else:
            text = _read_text(path)
            if text.strip():
                existing = formats.entry_of(
                    formats.read(spec.config_format, text, path), spec.server_key
                )
                if (
                    existing is not None
                    and not entry_is_ours(spec, existing)
                    and not force
                ):
                    print_error(
                        f"{path} already registers a {spec.server_key_label} entry "
                        "that points somewhere else."
                    )
                    _print_path("Existing", json.dumps(existing))
                    _print_path("Wanted", json.dumps(entry))
                    print_warning(
                        "Refusing to overwrite it. Re-run with --force to replace "
                        "it (a .bak copy of the file is kept)."
                    )
                    raise typer.Exit(1)
            changes = _plan_install(
                spec,
                command=command,
                home=home_override,
                workspace=workspace_path,
            )
    except formats.FormatError as exc:
        raise _fail_format(exc) from exc

    if remove and not any(change.action != "unchanged" for change in changes):
        print_success(f"indexed is not installed in {spec.title} - nothing to remove")
        return

    verb = "remove" if remove else "write"
    if dry_run:
        console.print(f"[{get_dim_style()}]Would {verb}:[/{get_dim_style()}]")
        _print_entry(spec, entry)
        _print_plan(changes)
        if not remove:
            console.print(
                f"[{get_dim_style()}]Other keys in that file are preserved and are "
                f"deliberately not printed here (it may hold credentials)."
                f"[/{get_dim_style()}]"
            )
        console.print(
            f"[{get_dim_style()}]Preview only - nothing was written "
            f"(drop --dry-run to apply).[/{get_dim_style()}]"
        )
        return

    try:
        _apply(spec, changes)
    except OSError as exc:
        print_error(f"Could not update {spec.title} configuration: {exc}")
        raise typer.Exit(1) from exc

    if remove:
        print_success(f"Removed indexed from {spec.title}")
        console.print()
        _print_plan(changes)
        console.print()
        console.print(
            f"[{get_dim_style()}]Kept everything else in {path.name} "
            f"(a .bak copy of a written file is beside it).[/{get_dim_style()}]"
        )
        return

    print_success(f"{spec.title} is set up for indexed")
    console.print()
    _print_path("Config", path)
    _print_entry(spec, entry)
    if workspace_path is not None:
        _print_path("Workspace", workspace_path)
    _print_path(
        "Collections",
        (home_override or Path.home()) / ".indexed" / "data" / "collections",
    )
    console.print()
    if changes[0].writes:
        console.print(
            f"[dim]Registered MCP server '{SERVER_NAME}' as {spec.server_key_label}.[/dim]"
        )
    else:
        print_warning(
            f"MCP server '{SERVER_NAME}' already registered - left unchanged."
        )
    console.print()
    console.print(
        f"[{get_dim_style()}]Restart {spec.title} to pick the server up. "
        f"Source: {spec.docs}[/{get_dim_style()}]"
    )


__all__ = ["build_server_entry", "entry_is_ours", "run"]
