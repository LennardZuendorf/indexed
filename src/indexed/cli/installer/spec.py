"""One registry of the agent hosts `indexed install` can wire itself into.

Every host is **data**: where its configuration lives, which format that file
is, which key the MCP server entry sits under, how that entry is spelled, and
the documentation that states both. The nine commands under `indexed install`
are generated from this table, so the set of hosts and the citations for each
one live in a single place instead of being rediscovered per module.

Two rules keep this honest:

* **Every descriptor cites a source.** ``docs`` points at the page (or the
  shipped file on the development box) that states the config path *and* the
  schema. A wrong path silently writes a file nothing reads, so a descriptor
  without a citation is a bug — ``tests/unit/indexed/test_install_hosts.py``
  fails on one.
* **Nothing here imports the CLI.** This module is the leaf the installers read
  from; keeping it free of ``typer``/``rich`` means a host can be looked up
  (and tested) without loading the command tree.

``entry_shape`` names how the stdio entry is spelled in that host's file; the
builders live in ``engine.py``. The three hosts that shipped before this
registry (`claude-code`, `codex`, `opencode`) keep their own writers — hook
trust, JSONC splicing, skill + hook installation — and read their *paths* and
*citation* from here. The parity test pins their module constants to the
descriptor so the two cannot drift.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

# Formats the installer knows how to read and write without destroying the rest
# of the file. Kept in sync with `formats.py` by a test, not by convention.
FORMATS = ("json", "jsonc", "toml", "yaml")

# How the stdio entry is spelled, per host. Names are data, not behaviour: the
# builder for each one is resolved in `engine.build_server_entry`.
SHAPES = (
    "command",  # {"command", "args"[, "env"]}
    "command+type",  # {"type": "stdio", "command", "args"[, "env"]}
    "command+enabled",  # {"command", "args"[, "env"], "enabled": true}
    "command+transport",  # {"transport": "stdio", "command", "args"[, "env"]}
    "command+exposure",  # {"command", "args", "exposure": "direct"[, "env"]}
    "opencode-local",  # {"type": "local", "command": [...], "enabled": true}
)


@dataclass(frozen=True)
class HostSpec:
    """Everything the installer needs to know about one agent host."""

    name: str
    title: str
    # Candidate config paths, first match wins. `~`, `$VAR` and `${VAR:-default}`
    # are expanded with `expand_path`. When `platforms` is set, the index of the
    # path matches the platform in that order instead of being a fallback chain.
    config_paths: tuple[str, ...]
    config_format: str
    # Where the server entry lives inside the document, as a key path.
    server_key: tuple[str, ...]
    entry_shape: str
    # The page that states the path and the schema — or `shipped: <path>` for a
    # host whose behaviour was read off the file it ships on the dev box.
    docs: str
    platforms: tuple[str, ...] = ()
    # Non-MCP artefacts this host also gets (skills, hooks, plugins). Empty for
    # a host that only reads an MCP server entry.
    extras: tuple[str, ...] = ()
    # What the PR could actually observe on the development box, verbatim, so
    # the claim travels with the code instead of living in a commit message.
    verified: str = ""
    notes: str = ""
    # Environment the host must pass to the server process, as (key, value)
    # pairs. `{workspace}` is replaced with the absolute repository the install
    # was scoped to; a pair that needs a workspace is omitted when none is known
    # (better no scope than a guess). This is how `indexed install <host>`
    # produces a server that answers a client with no MCP roots.
    env: tuple[tuple[str, str], ...] = (("INDEXED_WORKSPACE", "{workspace}"),)

    @property
    def server_key_label(self) -> str:
        """The key path as a user sees it (`mcpServers.indexed`)."""
        return ".".join(self.server_key)


def expand_path(template: str, env: Optional[Mapping[str, str]] = None) -> Path:
    """Expand `~`, `$VAR`, `${VAR}` and `${VAR:-default}` in a path template.

    ``os.path.expandvars`` handles the first three but leaves a ``:-`` default
    in place, and the hosts this registry describes really do depend on those
    defaults (``opencode`` moves to ``$XDG_CONFIG_HOME`` only when it is set).
    An unset variable with no default expands to the empty string, matching the
    shell — never to the literal ``$NAME``, which would name a real directory.
    """
    source = os.environ if env is None else env
    out: list[str] = []
    index = 0
    length = len(template)
    while index < length:
        char = template[index]
        if char != "$":
            out.append(char)
            index += 1
            continue
        if template.startswith("${", index):
            # `}` closes the reference, but a default may itself hold one
            # (`${A:-${B:-x}}`), so the match has to count braces.
            scan = index + 2
            depth = 0
            while scan < length:
                if template[scan] == "{":
                    depth += 1
                elif template[scan] == "}":
                    if depth == 0:
                        break
                    depth -= 1
                scan += 1
            close = scan
            if close >= length:  # pragma: no cover - malformed template
                out.append(template[index:])
                break
            body = template[index + 2 : close]
            name, separator, fallback = body.partition(":-")
            value = source.get(name)
            if value is None or (value == "" and separator):
                value = (
                    str(expand_path(fallback, source))
                    if separator and "${" in fallback
                    else fallback
                )
            out.append(value)
            index = close + 1
            continue
        # $NAME — the longest run of identifier characters after the $.
        end = index + 1
        while end < length and (template[end].isalnum() or template[end] == "_"):
            end += 1
        if end == index + 1:  # a lone `$`, left as written
            out.append(char)
            index += 1
            continue
        out.append(source.get(template[index + 1 : end], ""))
        index = end
    text = "".join(out)
    # `~` expands through `Path.home()`, not `os.path.expanduser`: the test
    # suite (and any embedding caller) sandboxes Home by patching `Path.home`,
    # and a template that read `$HOME` instead would write into the real one.
    if text == "~":
        text = str(Path.home())
    elif text.startswith("~/"):
        text = str(Path.home()) + text[1:]
    return Path(text)


def _platform_index(spec: HostSpec) -> int:
    """Which entry of `config_paths` belongs to the platform we are running on."""
    if not spec.platforms:  # pragma: no cover - defensive
        return 0
    try:
        return spec.platforms.index(sys.platform)
    except ValueError:
        # Every descriptor with `platforms` ends in `linux`, which is the
        # fallback for every other POSIX system too.
        return len(spec.platforms) - 1


def candidate_paths(
    spec: HostSpec, env: Optional[Mapping[str, str]] = None
) -> tuple[Path, ...]:
    """Every path the host may read, in the order the installer prefers them."""
    if spec.platforms:
        return (expand_path(spec.config_paths[_platform_index(spec)], env),)
    return tuple(expand_path(template, env) for template in spec.config_paths)


def config_path(spec: HostSpec, env: Optional[Mapping[str, str]] = None) -> Path:
    """The file an install writes: the first candidate the host already has."""
    paths = candidate_paths(spec, env)
    for path in paths:
        if path.is_file():
            return path
    return paths[0]


# --------------------------------------------------------------------------- #
# The nine hosts
# --------------------------------------------------------------------------- #
# Order is the order `indexed install --help` lists them in.
HOSTS: dict[str, HostSpec] = {
    "claude-code": HostSpec(
        name="claude-code",
        title="Claude Code",
        config_paths=("~/.claude.json",),
        config_format="json",
        server_key=("mcpServers", "indexed"),
        entry_shape="command+type",
        docs="https://code.claude.com/docs/en/mcp",
        extras=("skill:index-use", "hook:PreToolUse"),
        verified="installed on the dev box; end to end",
        notes=(
            "Also installs the index-use skill (~/.claude/skills/index-use) and "
            "the PreToolUse nudge hook registered in ~/.claude/settings.json."
        ),
    ),
    "codex": HostSpec(
        name="codex",
        title="Codex",
        config_paths=("${CODEX_HOME:-~/.codex}/config.toml",),
        config_format="toml",
        server_key=("mcp_servers", "indexed"),
        entry_shape="command",
        docs="https://developers.openai.com/codex/mcp",
        extras=("skill:index-use", "hook:PreToolUse"),
        verified="installed on the dev box; end to end",
        notes=(
            "Hooks live in $CODEX_HOME/hooks.json, not config.toml, and Codex "
            "runs none until it is trusted — the installer reads the hash back "
            "from `codex app-server` instead of inventing one."
        ),
    ),
    "opencode": HostSpec(
        name="opencode",
        title="OpenCode",
        config_paths=(
            "${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-~/.config}/opencode}/opencode.json",
            "${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-~/.config}/opencode}/opencode.jsonc",
        ),
        config_format="jsonc",
        server_key=("mcp", "indexed"),
        entry_shape="opencode-local",
        docs="https://opencode.ai/docs/mcp-servers/",
        extras=("skill:index-use", "plugin:indexed-nudge.js"),
        verified="installed on the dev box; end to end",
        notes=(
            "The server goes under the flat `mcp.indexed` key: public opencode "
            "1.x only understands that shape. The config may be JSONC, so it is "
            "spliced, never re-serialised."
        ),
    ),
    "claude-desktop": HostSpec(
        name="claude-desktop",
        title="Claude Desktop",
        config_paths=(
            "~/Library/Application Support/Claude/claude_desktop_config.json",
            "$APPDATA/Claude/claude_desktop_config.json",
            "${XDG_CONFIG_HOME:-~/.config}/Claude/claude_desktop_config.json",
        ),
        platforms=("darwin", "win32", "linux"),
        config_format="json",
        server_key=("mcpServers", "indexed"),
        entry_shape="command",
        docs="https://modelcontextprotocol.io/docs/2026-07-28/develop/connect-local-servers",
        verified="config written and validated; app not present to confirm it is read",
        notes=(
            "Desktop reads no skills and has no hooks, so the entry is the whole "
            "install. The documented example spells the entry without `type`."
        ),
    ),
    "hermes": HostSpec(
        name="hermes",
        title="Hermes Agent",
        config_paths=("${HERMES_HOME:-~/.hermes}/config.yaml",),
        config_format="yaml",
        server_key=("mcp_servers", "indexed"),
        entry_shape="command+enabled",
        docs="https://hermes-agent.nousresearch.com/docs/mcp",
        verified="installed on the dev box; `hermes mcp list` reads the entry back",
        notes=(
            "YAML with comments: the block is spliced and the result re-parsed, "
            "so `hermes config set` edits and the user's comments both survive. "
            "Shape read from the shipped loader (tools/mcp/config.py) and "
            "hermes_cli/mcp_config.py on this box."
        ),
    ),
    "openclaw": HostSpec(
        name="openclaw",
        title="OpenClaw",
        config_paths=("${OPENCLAW_STATE_DIR:-~/.openclaw}/openclaw.json",),
        config_format="jsonc",
        server_key=("mcp", "servers", "indexed"),
        entry_shape="command+transport",
        docs="https://github.com/openclaw/openclaw/blob/main/docs/cli/mcp/transports.md",
        verified="config written and validated; app not present to confirm it is read",
        notes=(
            "Operator-managed servers live under `mcp.servers` "
            "(docs/gateway/config-channels/commands.md). The file accepts "
            "JSON5; a file using syntax beyond comments and trailing commas "
            "(unquoted keys, single quotes) is refused instead of rewritten."
        ),
    ),
    "droid": HostSpec(
        name="droid",
        title="Droid (Factory)",
        config_paths=("~/.factory/mcp.json",),
        config_format="json",
        server_key=("mcpServers", "indexed"),
        entry_shape="command+type",
        docs="https://docs.factory.com/harness/mcp",
        verified="installed on the dev box; `droid mcp list` reads the entry back",
        notes="Shape matches the entries ~/.factory/mcp.json already holds.",
    ),
    "omp": HostSpec(
        name="omp",
        title="Oh My Pi (omp)",
        config_paths=(
            "${PI_CODING_AGENT_DIR:-~/${PI_CONFIG_DIR:-.omp}/agent}/mcp.json",
        ),
        config_format="json",
        server_key=("mcpServers", "indexed"),
        entry_shape="command+type",
        docs="https://github.com/can1357/oh-my-pi/blob/main/docs/mcp-config.md",
        verified="config written and validated; app not present to confirm it is read",
        notes=(
            "`PI_CONFIG_DIR` names the config directory under HOME and "
            "`PI_CODING_AGENT_DIR` the default-profile agent directory. A "
            "named profile keeps its own file and is not written to."
        ),
    ),
    "pi": HostSpec(
        name="pi",
        title="pi",
        config_paths=("${PI_CODING_AGENT_DIR:-~/.pi/agent}/mcp.json",),
        config_format="json",
        server_key=("mcpServers", "indexed"),
        entry_shape="command+exposure",
        docs="https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/mcp.md",
        verified="config written and validated; app not present to confirm it is read",
        notes=(
            "`exposure: direct` declares the tools to the model; pi's default "
            "does not. `PI_CODING_AGENT_DIR` moves the directory. Project-level `.pi/mcp.json` is "
            "read only in trusted projects and is never written to."
        ),
    ),
}


#: The environment key used to hand the server its workspace.
WORKSPACE_ENV = "INDEXED_WORKSPACE"


def install_workspace(
    explicit: Optional[str] = None,
    *,
    cwd: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[Path]:
    """The repository an install should pin the server to, or ``None``.

    ``--workspace`` wins, then an ``INDEXED_WORKSPACE`` already in the
    installer's environment, then the nearest ``indexed.toml`` at or above the
    working directory (the repository the user ran the install from). A
    directory with no definition resolves to ``None``: an install from ``$HOME``
    must not pin every later session to whatever happened to be current.
    """
    source = os.environ if env is None else env
    if explicit:
        return Path(explicit).expanduser().resolve()
    ambient = (source.get(WORKSPACE_ENV) or "").strip()
    if ambient:
        return Path(ambient).expanduser().resolve()
    from indexed.config.workspace_selection import find_definition

    definition = find_definition(Path.cwd() if cwd is None else Path(cwd))
    return definition.parent if definition is not None else None


def workspace_requested(
    explicit: Optional[str] = None, *, env: Optional[Mapping[str, str]] = None
) -> bool:
    """True when the user named a workspace, so an existing pin may move."""
    source = os.environ if env is None else env
    return bool(explicit or (source.get(WORKSPACE_ENV) or "").strip())


def get(name: str) -> HostSpec:
    """The descriptor called `name`, or KeyError with the list of real names."""
    try:
        return HOSTS[name]
    except KeyError:  # pragma: no cover - the CLI validates first
        raise KeyError(f"unknown host {name!r}; known: {', '.join(HOSTS)}") from None


def names() -> tuple[str, ...]:
    """Every host the installer supports, in the order help lists them."""
    return tuple(HOSTS)


__all__ = [
    "FORMATS",
    "HOSTS",
    "SHAPES",
    "HostSpec",
    "WORKSPACE_ENV",
    "candidate_paths",
    "config_path",
    "expand_path",
    "get",
    "install_workspace",
    "names",
    "workspace_requested",
]
