"""Descriptor-driven installers for the agent hosts `indexed` can wire into.

`spec` is the registry (one ``HostSpec`` per host, each with the citation that
states its config path and schema), `formats` splices one entry into a JSON,
JSONC or YAML config without touching the rest, `engine` is the one installer
and uninstaller, and `cli` turns a descriptor into a Typer command.

The three hosts that shipped before this package — `claude-code`, `codex`,
`opencode` — stay in their own modules for their host-specific extras (skill +
hook install, Codex hook trust, OpenCode's JSONC splice); they read their path
and citation from `spec` and a parity test pins their constants to it.
"""

from __future__ import annotations

from indexed.cli.installer.spec import HOSTS, HostSpec, names

GENERIC_HOSTS = tuple(
    name for name in names() if name not in ("claude-code", "codex", "opencode")
)

__all__ = ["GENERIC_HOSTS", "HOSTS", "HostSpec", "names"]
