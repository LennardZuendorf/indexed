"""`indexed install` for every detected agent, and the whole-plugin wrapper."""

from __future__ import annotations

import functools
import inspect
from pathlib import Path
from typing import Any, Callable, Optional

import click
import typer

from indexed.cli import install as base
from indexed.cli import install_report
from indexed.cli.installer import plugin
from indexed.cli.installer.spec import HOSTS
from indexed.cli.utils.components import (
    get_dim_style,
    print_error,
    print_success,
    print_warning,
)
from indexed.cli.utils.console import console


# Hosts that run a hook only after the user approves it, and how they do that.
# Approving it for the user is opt-in (`--approve-hooks`).
_APPROVAL = {
    "codex": "Not approved yet: use /hooks in Codex, or re-run with --approve-hooks.",
    "hermes": "Not approved yet: accept it when `hermes` next asks in a terminal, "
    "or re-run with --approve-hooks.",
    "openclaw": "Not approved yet: set allowConversationAccess to true for "
    "indexed-nudge in openclaw.json, or re-run with --approve-hooks.",
}
_APPROVE_HELP = "Approve the indexed session hook for you."


def run_plugin(
    host: str,
    *,
    home: Optional[str] = None,
    dry_run: bool = False,
    remove: bool = False,
    force: bool = False,
    approve: bool = False,
    workspace: Optional[str] = None,
) -> None:
    """Install or remove one host's skills and session nudge, printing each file."""
    home_path = Path(home).expanduser().resolve() if home else None
    try:
        plan = plugin.plan_host(
            host,
            home=home_path,
            remove=remove,
            force=force,
            approve=approve,
            workspace=workspace,
        )
        if not plan.changes:
            return
        title = HOSTS[host].title
        console.print()
        verb = "remove" if remove else "write"
        heading = f"Would {verb}" if dry_run else "Skills and session nudge"
        console.print(f"[{get_dim_style()}]{heading}:[/{get_dim_style()}]")
        base.print_change_plan(plan.changes, preview=dry_run)
        if plan.owner:
            print_warning(
                f"Skipped: this directory holds the {plan.owner} plugin. Run "
                f"`indexed install {plan.owner} --remove` first."
            )
            return
        if host in _APPROVAL and plan.hooked and not remove:
            if plan.approving:
                note = f"Approving the indexed session hook in {title} for you."
                console.print(f"[{get_dim_style()}]{note}[/{get_dim_style()}]")
            elif not plan.approved:
                message = _APPROVAL[host]
                if approve:
                    message = message.partition(", or re-run")[0] + "."
                print_warning(message)
        if remove and host == "codex":
            plugin.warn_shifted_codex()
        if dry_run:
            return
        if not remove and plan.edited:
            print_warning("Session nudge kept as you edited it (--force replaces it).")
        elif not remove and not plan.hooked and plugin.PLUGINS[host].hook:
            print_warning(
                "Session nudge not registered: a file at its path is not ours "
                "(--force replaces it)."
            )
        if remove and host == "codex":
            plugin.untrust_codex(plan)
        plugin.apply(plan)
        trust = approve and host == "codex" and not remove and plan.hooked
        if trust and plugin.trust_codex(plan) != "trusted":
            print_warning("Approve the indexed hooks with /hooks in Codex.")
    except Exception as exc:
        report_failure(host, exc)
        raise typer.Exit(1) from exc


def report_failure(host: str, exc: Exception) -> None:
    """One error for a host, whatever stopped it, instead of a traceback."""
    title = HOSTS[host].title
    path = getattr(exc, "path", None)
    if path is not None:
        print_error(f"{path.name} {getattr(exc, 'headline', 'could not be used')}")
        base.print_install_fact("File", path)
        base.print_install_fact("Reason", getattr(exc, "reason", exc))
    elif isinstance(exc, OSError):
        print_error(f"Could not update {title}: {exc}")
    else:
        print_error(f"Could not update {title}: {type(exc).__name__}: {exc}")


def with_plugin(host: str, command: Callable[..., None]) -> Callable[..., None]:
    """`command` (the MCP installer) followed by the rest of the host's plugin.

    Removal runs the plugin first: Codex restores its config byte for byte only
    once the tables appended after the server block are gone.
    """

    def install(**options: Any) -> None:
        approve = options.get("approve_hooks", False)
        if host != "codex":
            options.pop("approve_hooks", None)
        extra = {
            "approve": approve,
            "home": options.get("home"),
            "dry_run": options.get("dry_run", False),
            "remove": options.get("remove", False),
            "force": options.get("force", False),
            "workspace": options.get("workspace"),
        }
        base.reset_backups()
        if plugin.other_owner(host):
            # The MCP entry in a shared directory is the owner's too.
            install_report.start(host, remove=extra["remove"], dry_run=extra["dry_run"])
            run_plugin(host, **extra)
        elif extra["remove"]:
            run_plugin(host, **extra)
            command(**options)
        else:
            command(**options)
            run_plugin(host, **extra)

    @functools.wraps(command)
    def wrapped(**options: Any) -> None:
        try:
            install(**options)
        except typer.Exit, click.ClickException, click.Abort:
            raise
        except Exception as exc:
            report_failure(host, exc)
            raise typer.Exit(1) from exc

    if host in _APPROVAL and host != "codex":
        # Codex's own installer declares the option; add it for the other two.
        signature = inspect.signature(command)
        option = inspect.Parameter(
            "approve_hooks",
            inspect.Parameter.KEYWORD_ONLY,
            default=typer.Option(False, "--approve-hooks", help=_APPROVE_HELP),
            annotation=bool,
        )
        setattr(
            wrapped,
            "__signature__",
            signature.replace(parameters=[*signature.parameters.values(), option]),
        )
    return wrapped


def install_detected(
    commands: dict[str, Callable[..., None]],
    *,
    dry_run: bool = False,
    remove: bool = False,
    force: bool = False,
    home: Optional[str] = None,
    workspace: Optional[str] = None,
    approve_hooks: bool = False,
) -> None:
    """Install (or remove) the plugin for every agent found on this machine."""
    hosts = [host for host in commands if plugin.detected(host)]
    if not hosts:
        print_warning("No supported agent found on this machine.")
        console.print(f"Name one instead: indexed install <{'|'.join(commands)}>")
        raise typer.Exit(1)
    console.print("Detected: " + ", ".join(HOSTS[host].title for host in hosts))
    failed: list[str] = []
    for host in hosts:
        console.print()
        options: dict[str, Any] = {
            "dry_run": dry_run,
            "home": home,
            "force": force,
            "remove": remove,
            "workspace": workspace,
        }
        if host in _APPROVAL:
            options["approve_hooks"] = approve_hooks
        try:
            commands[host](**options)
        except (typer.Exit, click.exceptions.Exit) as exc:
            if exc.exit_code:
                failed.append(HOSTS[host].title)
    console.print()
    if failed:
        print_error("Not completed: " + ", ".join(failed))
        raise typer.Exit(1)
    if not dry_run:
        done = "Removed from" if remove else "Installed for"
        print_success(f"{done} {len(hosts)} agent(s)")


def install_all(commands: dict[str, Callable[..., None]]) -> Callable[..., None]:
    """The callback behind a bare `indexed install`."""

    def callback(
        ctx: typer.Context,
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Show what would change and change nothing."
        ),
        remove: bool = typer.Option(
            False, "--remove", help="Remove the indexed plugin from every agent."
        ),
        force: bool = typer.Option(
            False, "--force", help="Replace entries and files that are not ours."
        ),
        home: Optional[str] = typer.Option(
            None, "--home", help="HOME the MCP server runs with."
        ),
        workspace: Optional[str] = typer.Option(
            None, "--workspace", "-w", help="Repository to scope the server to."
        ),
        approve_hooks: bool = typer.Option(
            False,
            "--approve-hooks",
            help="Approve the indexed hooks in Codex, Hermes and OpenClaw for you.",
        ),
    ) -> None:
        if ctx.invoked_subcommand is not None:
            if dry_run or remove or force or home or workspace or approve_hooks:
                print_error("Put options after the agent name.")
                raise typer.Exit(2)
            return
        from indexed.cli import wizards
        from indexed.cli.utils import prompts

        # A person with no options picks hosts; scripts and flags act on detection.
        flags = (dry_run, remove, force, home, workspace, approve_hooks)
        if prompts.can_prompt() and not any(flags):
            wizards.install_hosts(ctx)
            return
        install_detected(
            commands,
            dry_run=dry_run,
            remove=remove,
            force=force,
            home=home,
            workspace=workspace,
            approve_hooks=approve_hooks,
        )

    return callback
