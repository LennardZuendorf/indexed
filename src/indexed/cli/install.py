"""`indexed install claude-code` — wire indexed into Claude Code, and take it out.

Installs four owned artifacts into the user's home, and removes exactly those
again on `--remove`:

===========================================  =================================
``~/.claude.json`` (``mcpServers.indexed``)  the stdio MCP server entry
``~/.claude/skills/index-use/SKILL.md``      the ``index-use`` skill
``~/.claude/hooks/indexed-suggest-mcp.sh``   the PreToolUse nudge hook
``~/.claude/settings.json`` (hook group)     registers that hook with Claude Code
===========================================  =================================

``~/.claude/indexed-install.json`` records what was installed and by which
package version, so an upgrade is a re-run (owned files are rewritten, the rest
of every file is preserved) and a removal is exact.

Idempotent — safe to run multiple times: an identical entry is reported as
already installed and left untouched, and the rest of each file (other servers,
other hooks, ``projects``, credentials) is preserved.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional, Sequence

import typer

from indexed.cli import install_report, output
from indexed.cli.utils.components import (
    get_dim_style,
    print_error,
    print_success,
    print_warning,
)
from indexed.cli.installer import spec as hosts
from indexed.cli.installer.formats import (
    FormatError,
    append_element,
    array_is_blank,
    drop_hook,
    entry_of,
    replace_element,
)
from indexed.cli.installer.formats import merge as merge_format
from indexed.cli.installer.formats import read as read_format
from indexed.cli.installer.formats import remove as remove_format
from indexed.cli.utils.console import can_encode, console, render_user_text
from indexed.cli.utils.components.theme import locator_heading
from rich.text import Text
from indexed.utils.version import installed_version

# Must stay "indexed": Claude Code exposes MCP tools as mcp__<server>__<tool>,
# and skills/index-use/SKILL.md documents mcp__indexed__search.
SERVER_NAME = "indexed"
SKILL_NAME = "index-use"
SKILL_PAYLOAD = f"skills/{SKILL_NAME}/SKILL.md"
HOOK_SCRIPT_NAME = "indexed-suggest-mcp.sh"
HOOK_PAYLOAD = f"installers/claude-code/{HOOK_SCRIPT_NAME}"
# Bumped when the shape of the hook/registry contract changes; the manifest
# carries it so a future installer can tell an old install from a current one.
INSTALL_SCHEMA = 1
# Written into the hook script's first line and matched on removal, so a file a
# user put there by hand is never deleted by `--remove`.
HOOK_MARKER = "indexed-install-hook"
HOOK_MATCHER = "Grep|Glob"
MANIFEST_NAME = "indexed-install.json"
# Replaced with the collections root at install time, so `--home` reaches the
# hook as well as the MCP server entry.
COLLECTIONS_PLACEHOLDER = "{{COLLECTIONS_ROOT}}"

app = typer.Typer(help="Install indexed integrations for coding agents")


@app.callback(invoke_without_command=True)
def _choose_hosts(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None and not ctx.resilient_parsing:
        from indexed.cli import wizards

        wizards.install_hosts(ctx)


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
def claude_dir() -> Path:
    """User-scope Claude Code directory (``~/.claude``).

    Not the config's parent: Claude Code keeps its MCP registration in
    ``~/.claude.json`` beside the directory, not inside it.
    """
    return Path.home() / ".claude"


def claude_config_path() -> Path:
    """User-scope MCP config Claude Code reads (`~/.claude.json`).

    The path lives in the host registry (`indexed.cli.installer.spec`), which
    also carries the documentation that states it — one place to look up "where
    does this host read its servers", for all nine hosts.
    """
    return hosts.config_path(hosts.get("claude-code"))


def claude_settings_path() -> Path:
    """User-scope settings file Claude Code reads (`~/.claude/settings.json`)."""
    return claude_dir() / "settings.json"


def claude_skill_path() -> Path:
    """Where Claude Code reads a personal skill."""
    return claude_dir() / "skills" / SKILL_NAME / "SKILL.md"


def claude_hook_path() -> Path:
    """The nudge hook this installer owns and Claude Code executes."""
    return claude_dir() / "hooks" / HOOK_SCRIPT_NAME


def claude_manifest_path() -> Path:
    """Record of what this installer owns in the user's Claude Code dir."""
    return claude_dir() / MANIFEST_NAME


# --------------------------------------------------------------------------- #
# Payloads (shipped in the wheel, readable from a source checkout)
# --------------------------------------------------------------------------- #
def resolve_cli_command() -> list[str]:
    """Absolute command that starts the MCP server.

    Prefers the console script beside the *running* interpreter (that is the
    install the user just invoked), then any `indexed` on PATH, then
    `python -m indexed.cli.app` — there is no `indexed/__main__.py`.
    """
    candidate = Path(sys.executable).parent / "indexed"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return [str(candidate), "mcp", "run"]
    found = shutil.which("indexed")
    if found:
        return [found, "mcp", "run"]
    return [sys.executable, "-m", "indexed.cli.app", "mcp", "run"]


def build_server_entry(
    command: list[str],
    home: Optional[Path],
    workspace: Optional[Path] = None,
) -> dict[str, Any]:
    """One stdio server entry, in the shape Claude Code writes itself."""
    entry: dict[str, Any] = {
        "type": "stdio",
        "command": command[0],
        "args": list(command[1:]),
    }
    env: dict[str, str] = {}
    # indexed resolves collections from HOME (~/.indexed/data/collections);
    # an override is carried to the server process as its HOME.
    if home is not None:
        env["HOME"] = str(home)
    # The repository this install is for: a client that never answers
    # `roots/list` (Claude Code included) still gets one scope.
    if workspace is not None:
        env["INDEXED_WORKSPACE"] = str(workspace)
    if env:
        entry["env"] = env
    return entry


def read_payload(relative: str) -> str:
    """Text of an installer payload: wheel package data, else a source checkout.

    Payloads ship inside the wheel (``pyproject.toml`` ``force-include``); the
    repo-relative branch only serves `uv run` from a checkout.
    """
    try:
        return resources.files("indexed").joinpath(relative).read_text(encoding="utf-8")
    except ModuleNotFoundError, FileNotFoundError, NotADirectoryError:
        pass
    source = Path(__file__).resolve().parents[3] / relative
    if source.is_file():
        return source.read_text(encoding="utf-8")
    raise FileNotFoundError(
        f"{relative} not found in the installed package or at {source}"
    )


def read_skill_text() -> str:
    """The `index-use` skill payload."""
    return read_payload(SKILL_PAYLOAD)


def read_hook_text() -> str:
    """The PreToolUse nudge hook payload, with the collections root unresolved."""
    return read_payload(HOOK_PAYLOAD)


def collections_root(home_override: Optional[Path]) -> Path:
    """Where the collections this install points at live."""
    return (home_override or Path.home()) / ".indexed" / "data" / "collections"


def installed_hook_text(home_override: Optional[Path]) -> str:
    """The hook script as installed, with its collections root baked in.

    The hook cannot read the MCP entry's env, so `--home` has to reach it in the
    file itself, or a `--home` install would nudge only where the *user's* HOME
    happens to have collections.
    """
    root = collections_root(home_override)
    return read_hook_text().replace(COLLECTIONS_PLACEHOLDER, str(root))


def foreign_hook_script(path: Path, ours: str) -> Optional[str]:
    """The text of an existing hook script this installer did not write, or None.

    A hand-written file sitting at our path belongs to the user: install refuses
    to replace it without ``--force`` (removal already leaves unmarked files
    alone), so installing never silently activates a file someone else owns.
    """
    if not path.is_file():
        return None
    existing = read_text(path)
    if HOOK_MARKER in existing or existing == ours:
        return None
    return existing


# --------------------------------------------------------------------------- #
# JSON files
# --------------------------------------------------------------------------- #
class ConfigFileError(ValueError):
    """An unreadable existing config, with the path and the reason kept apart.

    One flat message (``"<path> is not valid JSON: <reason>"``) is rendered as a
    single paragraph, so a long path folds the parser's reason across lines — at
    80 columns the only actionable part of the failure stops being readable and
    stops being greppable (#357). Carrying the parts separately lets the command
    print each one on its own unbroken line.
    """

    def __init__(self, path: Path, headline: str, reason: str) -> None:
        super().__init__(f"{path} {headline}: {reason}")
        self.path = path
        self.headline = headline
        self.reason = reason


def read_config(path: Path) -> dict[str, Any]:
    """Parse an existing config file, or return an empty one."""
    if not path.exists():
        return {}
    try:
        data = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise ConfigFileError(path, "is not valid JSON", str(exc)) from exc
    if not isinstance(data, dict):
        raise ConfigFileError(
            path,
            "does not hold a JSON object",
            f"the top-level value is a {type(data).__name__}",
        )
    return data


def dump_config(data: dict[str, Any]) -> str:
    """The on-disk form every config this command writes uses."""
    return json.dumps(data, indent=2) + "\n"


def replace_keeping_target(tmp_name: str, path: Path) -> None:
    """Move `tmp_name` over `path`, writing through a symlink and keeping the mode.

    A config linked into a dotfiles repository stays a link to it.
    """
    target = path.resolve() if path.is_symlink() else path
    if target.is_file():
        os.chmod(tmp_name, target.stat().st_mode & 0o7777)
    os.replace(tmp_name, target)


def _write_atomic(path: Path, text: str, newline: Optional[str]) -> None:
    # The temp file sits beside the link's target: a rename cannot cross devices.
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as handle:
            handle.write(text)
        replace_keeping_target(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(tmp_name).unlink()
        raise


def write_text_atomic(path: Path, text: str) -> None:
    """Write a file atomically (temp file beside it, then os.replace)."""
    _write_atomic(path, text, None)


def read_text(path: Path, newline: Optional[str] = None) -> str:
    """A file's text; a refusal names the file, which a bare decode error does not."""
    try:
        with path.open("r", encoding="utf-8", newline=newline) as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigFileError(path, "could not be read", str(exc)) from exc


def read_text_raw(path: Path) -> str:
    """Read a file without newline translation, so CRLF stays CRLF."""
    return read_text(path, "")


def read_optional(path: Path) -> Optional[str]:
    """`read_text_raw`, or None when there is no file at `path`."""
    # A directory here is not an absent file: writing over it would fail halfway.
    if path.is_dir():
        raise ConfigFileError(path, "could not be read", "it is a directory")
    return read_text_raw(path) if path.is_file() else None


def checked_mapping(path: Path, key: str, value: object) -> None:
    """Refuse a value we would otherwise replace with our own object."""
    if value is not None and not isinstance(value, dict):
        raise ConfigFileError(path, "was not changed", f"`{key}` is not an object")


def write_text_raw_atomic(path: Path, text: str) -> None:
    """`write_text_atomic`, but the bytes written are exactly `text`.

    Text mode would translate every ``\\n`` to the platform's newline, turning a
    CRLF config into CRCRLF on Windows; the contract for a file the user also
    edits is that it comes back unchanged.
    """
    _write_atomic(path, text, "")


# --------------------------------------------------------------------------- #
# Merging our entries into files the user also owns
# --------------------------------------------------------------------------- #
def merge_server_entry(
    existing: dict[str, Any], name: str, entry: dict[str, Any]
) -> dict[str, Any]:
    """Return `existing` with `mcpServers[name]` set, every other key intact."""
    merged = dict(existing)
    servers = merged.get("mcpServers")
    servers = dict(servers) if isinstance(servers, dict) else {}
    servers[name] = entry
    merged["mcpServers"] = servers
    return merged


def remove_server_entry(existing: dict[str, Any], name: str) -> dict[str, Any]:
    """Return `existing` without `mcpServers[name]`; empty containers are dropped.

    ``mcpServers`` disappearing once its last server is gone keeps a removal from
    leaving an empty object behind as a trace of us.
    """
    merged = dict(existing)
    servers = merged.get("mcpServers")
    if not isinstance(servers, dict) or name not in servers:
        return merged
    servers = {key: value for key, value in servers.items() if key != name}
    if servers:
        merged["mcpServers"] = servers
    else:
        merged.pop("mcpServers", None)
    return merged


def server_entry_is_ours(entry: object) -> bool:
    """True when an ``mcpServers.indexed`` entry points at this CLI.

    Used by ``--remove``: a user who registered *their own* server named
    ``indexed`` (a different command, or a different program that merely ends in
    "indexed") keeps it. Both shapes ``resolve_cli_command`` can produce are
    recognised — the console script and the ``python -m`` fallback — so a
    removal never leaves a registration behind that an install created.
    """
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    args = entry.get("args")
    if not isinstance(command, str) or not isinstance(args, list):
        return False
    if args == ["mcp", "run"] and Path(command).name == "indexed":
        return True
    return args == ["-m", "indexed.cli.app", "mcp", "run"] and (
        Path(command).name.startswith("python")
    )


def build_hook_group(hook_path: Path) -> dict[str, Any]:
    """The PreToolUse group that runs our nudge hook for Grep/Glob.

    Commands go through ``shlex.quote``: Claude Code runs them in a shell, so a
    home directory with a space in it would otherwise be split into a broken
    command (and would stop matching as ours on the next run).
    """
    return {
        "matcher": HOOK_MATCHER,
        "hooks": [
            {"type": "command", "command": shlex.quote(str(hook_path)), "timeout": 10}
        ],
    }


def hook_positions(group: object, hook_path: Path) -> list[int]:
    """Where `hook_path` is run among a group's hooks (compared unquoted)."""
    hooks = group.get("hooks") if isinstance(group, dict) else None
    found: list[int] = []
    for index, hook in enumerate(hooks if isinstance(hooks, list) else []):
        command = hook.get("command") if isinstance(hook, dict) else None
        if not isinstance(command, str):
            continue
        try:
            parts = shlex.split(command)
        except ValueError:
            continue
        if len(parts) == 1 and Path(parts[0]).expanduser() == hook_path:
            found.append(index)
    return found


def hook_group_is_ours(group: object) -> bool:
    """True when a PreToolUse group runs the script *this* install owns.

    Matched on the full installed path plus our matcher, not on the script's
    basename: a same-named script, or a re-scoped group, is left for the user.
    """
    if not isinstance(group, dict) or group.get("matcher") != HOOK_MATCHER:
        return False
    return bool(hook_positions(group, claude_hook_path()))


def keep_env(
    entry: dict[str, Any],
    existing: object,
    key: str = "env",
    *,
    repin: bool = False,
) -> dict[str, Any]:
    """Our existing entry with only what we own updated from `entry`."""
    current = existing if isinstance(existing, dict) else {}
    old = current.get(key)
    new = dict(entry.get(key) or {})
    # A workspace found from the cwd pins a first install only.
    if not repin:
        new.pop(hosts.WORKSPACE_ENV, None)
    # A value that is not a table is the user's to fix, not ours to replace.
    odd = old is not None and not isinstance(old, dict)
    env = {} if odd else {**(old or {}), **new}
    merged = dict(current)
    for name, value in entry.items():
        if name in ("command", "args"):
            merged[name] = value
        elif name != key:
            # The user's `enabled: false` (or own type) stays.
            merged.setdefault(name, value)
    if env:
        merged[key] = env
    return merged


def kept_home(
    home: Optional[Path], entry: dict[str, Any], key: str = "env"
) -> Optional[Path]:
    """`--home`, else the HOME an earlier install pinned in the entry."""
    env = entry.get(key)
    pinned = env.get("HOME") if isinstance(env, dict) else None
    return home or (Path(pinned) if isinstance(pinned, str) and pinned else None)


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# `index-use` payloads shipped before manifests recorded a hash.
_RELEASED_SKILLS = frozenset(
    {
        "08d1a36a08e12eac76f601b6b973456b5e17c7f20039a9adbfc8b81f38e3ed88",
        "2dfcb772f3023e46e64b3dfd7dc49c6545283b214a1090f43cf7c0309f276dc1",
        "8bfb7e5e404b3431dea715ab33b6d68b989274085d3ab727a509d60741419a65",
        "9f84f07e4a0a5cecf8067bded84089666232233dbe38a239217433c7dda9b258",
        "e9f054f9c4bb794d6e3197f50230059fe1b66422736615afa401fd2fa61555d1",
        "e1fe81a2ef1bd91d225b633ab3f6b0906a8ea4a5bdd59dcdf8247d67129cd916",
        "23a8bf7023e3be9012a8038770d33e4339b42dea5963415f868aef66f7aea69c",
    }
)


# Hook scripts shipped before manifests recorded a hash, collections root unbaked.
RELEASED_HOOKS = frozenset(
    {
        "4a9dc7e32934c732caa43a7ae01aa9a6c237b9f0a6eb77e552e4e7c3216d56d2",
        "3b2a5d2fbf4e99bab36f1ee4bbd1b2077d589f189e04cbf22ef1627b1d962229",
    }
)

# The line of each payload that holds the install-time collections root.
_BAKED_ROOT = re.compile(
    r'^(?:INDEXED_COLLECTIONS_HOME="\$\{INDEXED_COLLECTIONS_HOME:-(?P<claude>.*)\}"'
    r"|INDEXED_COLLECTIONS_DEFAULT=(?P<codex>.*)"
    r"|const COLLECTIONS_ROOT = (?P<opencode>.*))$",
    re.MULTILINE,
)


def _unbaked(text: str) -> str:
    match = _BAKED_ROOT.search(text)
    if match is None or match.lastgroup is None:
        return text
    return text.replace(match[match.lastgroup], COLLECTIONS_PLACEHOLDER)


def file_is_ours(
    path: Path,
    text: str,
    ours: Optional[str],
    *,
    sha: Optional[str],
    recorded: object,
    released: frozenset[str],
) -> bool:
    """True when the file at `path` is one this installer wrote, unedited.

    A manifest from before hashes were recorded vouches for the path it names,
    but only for a payload a release actually shipped.
    """
    if text == ours:
        return True
    if sha is not None:
        return text_digest(text) == sha
    return recorded == str(path) and text_digest(_unbaked(text)) in released


def skill_is_ours(
    path: Path, text: str, ours: Optional[str], manifest: dict[str, Any]
) -> bool:
    """`file_is_ours` for the `index-use` skill."""
    return file_is_ours(
        path,
        text,
        ours,
        sha=manifest.get("skill_sha256"),
        recorded=manifest.get("skill"),
        released=_RELEASED_SKILLS,
    )


def warn_shifted_hooks(
    event: str, groups: Sequence[object], is_ours: Callable[[object], bool]
) -> None:
    """Codex keys trust by position, so removing our group unsettles later ones."""
    index = next((i for i, group in enumerate(groups) if is_ours(group)), None)
    if index is not None and index < len(groups) - 1:
        print_warning(
            f"Codex trusts hooks by position: it will ask you to approve the {event} "
            "hooks listed after the indexed one again (/hooks)."
        )


# --------------------------------------------------------------------------- #
# Change planning
# --------------------------------------------------------------------------- #
@dataclass
class Change:
    """One owned artifact the command will write, leave alone, or delete."""

    label: str
    path: Path
    action: str  # created | updated | unchanged | removed | skipped
    text: Optional[str] = None  # None on removals: delete the file
    executable: bool = False  # hook scripts are run by Claude Code, so +x
    # Generated payloads are regenerated on the next install, so a removal does
    # not litter the user's directory with .bak copies of them; a config the
    # user may have edited always keeps a backup.
    keep_backup: bool = True

    @property
    def writes(self) -> bool:
        return self.action in ("created", "updated")


def _file_change(
    label: str, path: Path, text: str, *, executable: bool = False
) -> Change:
    """Plan a whole-file write, reporting whether anything actually changes."""
    if not path.is_file():
        return Change(label, path, "created", text, executable)
    try:
        current = read_text(path)
        mode = path.stat().st_mode
    except OSError, ConfigFileError:
        return Change(label, path, "updated", text, executable)
    if current != text:
        return Change(label, path, "updated", text, executable)
    # A script Claude Code executes must stay executable; a copy that lost its
    # mode is not "already current" even though the bytes match.
    if executable and not mode & 0o100:
        return Change(label, path, "updated", text, executable)
    return Change(label, path, "unchanged", text, executable)


def _json_change(
    label: str,
    path: Path,
    data: dict[str, Any],
    existing: dict[str, Any],
    had_file: bool,
) -> Change:
    """Plan a config write, comparing documents so key order cannot churn."""
    if had_file and data == existing:
        return Change(label, path, "unchanged", dump_config(data))
    return Change(
        label, path, "created" if not had_file else "updated", dump_config(data)
    )


def _deletion(label: str, path: Path, *, keep_backup: bool = True) -> Change:
    return Change(label, path, "removed", None, keep_backup=keep_backup)


# Files already backed up by the running command: a second write to one must not
# replace the user's original in the `.bak` with our own first write.
_backed_up: set[Path] = set()


def reset_backups() -> None:
    """Start a new command: the next write of each file takes a fresh backup."""
    _backed_up.clear()


def backup_file(path: Path) -> Optional[Path]:
    """Copy `path` beside itself as `<name>.bak` before it is overwritten."""
    if not path.exists():
        return None
    backup = path.with_name(path.name + ".bak")
    if path not in _backed_up:
        shutil.copy2(path, backup)
        _backed_up.add(path)
    return backup


def apply_changes(changes: Sequence[Change]) -> None:
    """Write or delete every non-unchanged artifact, keeping a .bak of each."""
    for change in changes:
        if change.action == "unchanged" or change.action == "skipped":
            continue
        if change.action == "removed":
            if change.keep_backup:
                backup_file(change.path)
            with contextlib.suppress(FileNotFoundError):
                change.path.unlink()
            _prune_empty_dirs(change.path.parent)
            continue
        if change.text is None:  # pragma: no cover - defensive
            continue
        backup_file(change.path)
        # Spliced CRLF text must not be translated a second time.
        if "\r\n" in change.text:
            write_text_raw_atomic(change.path, change.text)
        else:
            write_text_atomic(change.path, change.text)
        if change.executable:
            change.path.chmod(0o755)


def _prune_empty_dirs(directory: Path) -> None:
    """Remove `directory` (and its parent) when we emptied it, never further."""
    stop = claude_dir()
    current = directory
    while current != stop and stop in current.parents:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def print_install_fact(label: str, value: object) -> None:
    row = Text()
    row.append(label + "  ", style="dim")
    row.append_text(render_user_text(value, target=console))
    console.print(row, soft_wrap=True)


def refuse_foreign_registration(path: Path, key: str) -> NoReturn:
    output.error(
        "confirmation_required",
        f"MCP registration {key} in {path} belongs to another server",
        "--force",
    )
    print_error("MCP registration belongs to another server")
    print_install_fact("File", path)
    print_install_fact("Entry", key)
    print_warning(
        "Re-run with --force to replace it (a .bak copy of the file is kept)."
    )
    raise typer.Exit(1)


def refuse_foreign_file(path: Path, headline: str) -> NoReturn:
    """A file indexed did not write, which --force may replace."""
    output.error("confirmation_required", f"{headline}: {path}", "--force")
    print_error(headline)
    print_install_fact("File", path)

    print_warning(
        "Refusing to replace it. Re-run with --force to install over it "
        "(a .bak copy of the file is kept)."
    )
    raise typer.Exit(1)


def print_install_preview_scope(
    entry: dict[str, Any], *, home: str | None, workspace: str | None
) -> None:
    """Show only explicitly requested scope present in the planned registration."""
    env = entry.get("env") or entry.get("environment")
    env = env if isinstance(env, dict) else {}
    if home and (home_path := env.get("HOME")):
        print_install_fact("HOME", home_path)
    if hosts.workspace_requested(workspace):
        if workspace_path := env.get(hosts.WORKSPACE_ENV):
            print_install_fact(hosts.WORKSPACE_ENV, workspace_path)


def print_install_heading(host: str, *, remove: bool, dry_run: bool) -> None:
    action = "Remove" if remove else "Install"
    install_report.start(host, remove=remove, dry_run=dry_run)
    console.print(locator_heading(f"{action} · {host}", "preview" if dry_run else ""))


def print_change_plan(changes: Sequence[Change], *, preview: bool = False) -> None:
    install_report.changes(changes)
    for change in changes:
        action = change.action
        if action == "skipped":
            state, style = "skipped (not ours)", "yellow"
        elif action == "unchanged":
            state, style = "unchanged", "dim"
        elif preview:
            state = {
                "created": "would create",
                "updated": "would update",
                "removed": "would remove",
            }[action]
            style = "dim"
        else:
            state, style = action, "green"
        marker = {"green": "✓", "yellow": "!", "dim": "·"}[style]
        row = Text(marker + " " if can_encode(console, marker) else "", style=style)
        row.append(change.label + "  ", style="bold default")
        row.append(state, style=style)
        row.append("  ")
        row.append_text(render_user_text(change.path, style="dim"))
        console.print(row, soft_wrap=True)


def nothing_to_remove(host: str, changes: Sequence[Change]) -> bool:
    if any(change.writes or change.action == "removed" for change in changes):
        return False
    install_report.changes(changes)
    skipped = [change for change in changes if change.action == "skipped"]
    if skipped:
        print_warning(f"No owned artifacts to remove from {host}")
        print_change_plan(skipped)
    else:
        print_success(f"indexed is not installed in {host} - nothing to remove")
    return True


def _print_preview(
    config_path: Path,
    entry: dict[str, Any],
    changes: Sequence[Change],
    existing_server: Optional[dict[str, Any]],
    removing: bool,
    *,
    home: str | None = None,
    workspace: str | None = None,
) -> None:
    dim = get_dim_style()
    verb = "remove" if removing else "write"
    console.print(f"[{dim}]Would {verb}:[/{dim}]")
    if not removing:
        command = str(entry["command"])
        args = map(str, entry.get("args") or [])
        print_install_fact(f"Server ({SERVER_NAME})", shlex.join([command, *args]))
        print_install_preview_scope(entry, home=home, workspace=workspace)
    if existing_server is not None and existing_server != entry and not removing:
        print_warning(
            f"An existing mcpServers.{SERVER_NAME} entry would be replaced "
            f"(a .bak copy of {config_path.name} is kept)."
        )
    console.print(
        f"[{dim}]Other keys in that file - projects, credentials, other servers - "
        f"are preserved and are deliberately not printed here.[/{dim}]"
    )
    print_change_plan(changes, preview=True)
    console.print(
        f"[{dim}]Preview only - nothing was written (drop --dry-run to apply).[/{dim}]"
    )


# --------------------------------------------------------------------------- #
# Hook groups, spliced as text so the user's comments and edits survive
# --------------------------------------------------------------------------- #
def _event_groups(path: Path, text: str, event: str) -> list[Any]:
    hooks = read_format("jsonc", text, path).get("hooks")
    checked_mapping(path, "hooks", hooks)
    groups = (hooks or {}).get(event)
    if groups is not None and not isinstance(groups, list):
        raise ConfigFileError(path, "was not changed", f"`{event}` is not a list")
    return list(groups or [])


def _registered(
    path: Path, text: Optional[str], is_ours: Callable[[object], bool]
) -> bool:
    return any(map(is_ours, _event_groups(path, text or "", "PreToolUse")))


def plan_hook_change(
    label: str,
    path: Path,
    text: Optional[str],
    event: str,
    group: dict[str, Any],
    is_ours: Callable[[object], bool],
    hook_path: Path,
    *,
    remove: bool,
    force: bool,
) -> Change:
    """Add our hook group, or take our hook out; an installed one is the user's."""
    key = ("hooks", event)
    groups = _event_groups(path, text or "", event)
    mine = [i for i, candidate in enumerate(groups) if is_ours(candidate)]
    if (remove and not mine) or (mine and not remove and not force):
        return Change(label, path, "unchanged")
    merged = text or ""
    if not mine:
        if not merged.strip():
            merged = dump_config({"hooks": {event: [group]}})
        elif entry_of(read_format("jsonc", merged, path), key) is None:
            merged = merge_format("jsonc", merged, key, [group], path)
        else:
            merged = append_element(merged, key, group, path)
    else:
        for index in reversed(mine):
            # The first group holding only our hook is rebuilt where it stands.
            alone = len(groups[index]["hooks"]) == 1
            if not remove and alone and index == mine[0]:
                if groups[index] != group:
                    merged = replace_element(merged, key, index, group, path)
                continue
            positions = hook_positions(groups[index], hook_path)
            merged = drop_hook(merged, key, index, groups[index], positions, path)
        if not remove and len(groups[mine[0]]["hooks"]) > 1:
            merged = append_element(merged, key, group, path)
    if remove and array_is_blank(merged, key, path):
        merged = remove_format("jsonc", merged, key, path)
        if not read_format("jsonc", merged, path) and "//" not in merged:
            if "/*" not in merged:
                return _deletion(label, path)
    if merged == text:
        return Change(label, path, "unchanged")
    return Change(label, path, "created" if text is None else "updated", merged)


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #
@app.command("claude-code")
def claude_code(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print what would be written and change nothing.",
    ),
    home: Optional[str] = typer.Option(
        None,
        "--home",
        help="HOME the MCP server runs with; collections live in HOME/.indexed "
        "(default: your HOME).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Replace an existing mcpServers.indexed entry that points elsewhere.",
    ),
    remove: bool = typer.Option(
        False,
        "--remove",
        help="Remove everything this installer added, leaving the rest of your "
        "configuration untouched.",
    ),
    workspace: Optional[str] = typer.Option(
        None,
        "--workspace",
        "-w",
        help=(
            "Repository to scope this server to (the directory holding "
            "indexed.toml). A first install defaults to the repository you run "
            "this from; a re-run keeps the existing one. Written as "
            "INDEXED_WORKSPACE so clients without MCP roots work."
        ),
    ),
) -> None:
    """Register the indexed MCP server, skill and search hook with Claude Code.

    Writes the user-scope MCP registration into ~/.claude.json, the index-use
    skill into ~/.claude/skills, and a PreToolUse nudge hook into
    ~/.claude/settings.json (other servers, hooks and settings are preserved).
    The index-create and index-update skills and a session nudge come with it.
    Safe to run again: an existing install is upgraded in place, never
    duplicated. --remove undoes exactly what was installed.

    \b
    Examples:
        indexed install claude-code            # Register server + skill + hook
        indexed install claude-code --dry-run  # Show the plan first
        indexed install claude-code --remove   # Undo, keep everything else
        indexed install claude-code --home /data --dry-run
    """
    print_install_heading("Claude Code", remove=remove, dry_run=dry_run)
    console.print()

    command = resolve_cli_command()
    home_override = Path(home).expanduser().resolve() if home else None
    workspace_path = None if remove else hosts.install_workspace(workspace)
    entry = build_server_entry(command, home_override, workspace_path)
    config_path = claude_config_path()
    settings_path = claude_settings_path()
    skill_path = claude_skill_path()
    hook_path = claude_hook_path()
    manifest_path = claude_manifest_path()

    try:
        existing = read_config(config_path)
        checked_mapping(config_path, "mcpServers", existing.get("mcpServers"))
        settings_text = read_optional(settings_path)
        skill_text = "" if remove else read_skill_text()
        hook_text = "" if remove else installed_hook_text(home_override)
        foreign_hook = foreign_hook_script(hook_path, hook_text)
        record = read_config(manifest_path)
        settings_change = plan_hook_change(
            "Settings",
            settings_path,
            settings_text,
            "PreToolUse",
            build_hook_group(hook_path),
            hook_group_is_ours,
            hook_path,
            remove=remove,
            force=force,
        )
    except (ConfigFileError, FormatError) as exc:
        # The reason is the only actionable part of this failure: print it (and
        # the path) on their own unbroken lines rather than folding both into the
        # panel paragraph, where an 80-column terminal used to split the reason
        # mid-phrase (#357).
        print_error(f"Claude Code config {exc.headline}")
        print_install_fact("File", exc.path)
        print_install_fact("Reason", exc.reason)
        raise typer.Exit(1) from exc
    except (FileNotFoundError, OSError) as exc:
        print_error(str(exc))
        raise typer.Exit(1) from exc

    servers = existing.get("mcpServers")
    existing_server = servers.get(SERVER_NAME) if isinstance(servers, dict) else None

    if remove:
        changes = _plan_removal(
            existing=existing,
            settings_change=settings_change,
            config_path=config_path,
            skill_path=skill_path,
            hook_path=hook_path,
            manifest_path=manifest_path,
        )
        if nothing_to_remove("Claude Code", changes):
            return
        if dry_run:
            _print_preview(config_path, entry, changes, existing_server, removing=True)
            return
        try:
            apply_changes(changes)
        except OSError as exc:
            print_error(f"Could not update Claude Code configuration: {exc}")
            raise typer.Exit(1) from exc
        print_success("Removed indexed from Claude Code")
        console.print()
        print_change_plan(changes)
        console.print()
        console.print(
            f"[{get_dim_style()}]Kept everything else in {config_path.name} and "
            f"{settings_path.name} (a .bak copy of each written file is beside it)."
            f"[/{get_dim_style()}]"
        )
        return

    if (
        existing_server is not None
        and not server_entry_is_ours(existing_server)
        and not force
    ):
        refuse_foreign_registration(config_path, f"mcpServers.{SERVER_NAME}")

    if not remove and server_entry_is_ours(existing_server):
        repin = hosts.workspace_requested(workspace)
        entry = keep_env(entry, existing_server, repin=repin)
        kept = kept_home(home_override, entry)
        if kept != home_override:
            home_override, hook_text = kept, installed_hook_text(kept)

    if foreign_hook is not None and not force:
        refuse_foreign_file(
            hook_path, "Hook script already exists and was not written by indexed"
        )

    edited_hook = (
        not force
        and hook_path.is_file()
        and not file_is_ours(
            hook_path,
            read_text(hook_path),
            hook_text,
            sha=record.get("hook_sha256"),
            recorded=record.get("hook"),
            released=RELEASED_HOOKS,
        )
    )
    foreign_skill = (
        skill_path.is_file()
        and not force
        and not skill_is_ours(skill_path, read_text(skill_path), skill_text, record)
    )

    changes = _plan_install(
        foreign_skill=foreign_skill,
        previous_sha=record.get("skill_sha256", ""),
        edited_hook=edited_hook,
        previous_hook_sha=record.get("hook_sha256", ""),
        existing=existing,
        settings_change=settings_change,
        registered=_registered(settings_path, settings_text, hook_group_is_ours),
        entry=entry,
        config_path=config_path,
        settings_path=settings_path,
        skill_path=skill_path,
        hook_path=hook_path,
        manifest_path=manifest_path,
        skill_text=skill_text,
        hook_text=hook_text,
    )

    if dry_run:
        _print_preview(
            config_path,
            entry,
            changes,
            existing_server,
            removing=False,
            home=home,
            workspace=workspace,
        )
        return

    try:
        apply_changes(changes)
    except OSError as exc:
        print_error(f"Could not write Claude Code configuration: {exc}")
        raise typer.Exit(1) from exc

    print_success("Claude Code is set up for indexed")
    console.print()
    print_install_fact("Server", shlex.join(command))
    collections = (home_override or Path.home()) / ".indexed" / "data" / "collections"
    print_install_fact("Collections", collections)
    console.print()
    print_change_plan(changes)
    console.print()
    console.print(
        f"[{get_dim_style()}]Restart Claude Code, then run /{SKILL_NAME}.[/{get_dim_style()}]"
    )


def _plan_install(
    *,
    existing: dict[str, Any],
    settings_change: Change,
    registered: bool,
    entry: dict[str, Any],
    config_path: Path,
    settings_path: Path,
    skill_path: Path,
    hook_path: Path,
    manifest_path: Path,
    skill_text: str,
    hook_text: str,
    foreign_skill: bool,
    previous_sha: str,
    edited_hook: bool,
    previous_hook_sha: str,
) -> list[Change]:
    """Every artifact an install writes, with what would change about each."""
    merged_servers = merge_server_entry(existing, SERVER_NAME, entry)
    manifest = {
        "schema": INSTALL_SCHEMA,
        "package_version": installed_version(),
        "server": {"file": str(config_path), "key": f"mcpServers.{SERVER_NAME}"},
        "skill": str(skill_path),
        "hook": str(hook_path),
        "settings": {"file": str(settings_path), "key": "hooks.PreToolUse"},
        "skill_sha256": previous_sha if foreign_skill else text_digest(skill_text),
        "hook_sha256": previous_hook_sha if edited_hook else text_digest(hook_text),
    }
    if edited_hook:
        # Never newly register a script we did not write.
        settings_change = Change(
            "Settings", settings_path, "unchanged" if registered else "skipped"
        )
    return [
        _json_change(
            "Config", config_path, merged_servers, existing, config_path.is_file()
        ),
        Change("Hook script", hook_path, "skipped")
        if edited_hook
        else _file_change("Hook script", hook_path, hook_text, executable=True),
        settings_change,
        Change("Skill", skill_path, "skipped")
        if foreign_skill
        else _file_change("Skill", skill_path, skill_text),
        _file_change("Manifest", manifest_path, dump_config(manifest)),
    ]


def _plan_removal(
    *,
    existing: dict[str, Any],
    settings_change: Change,
    config_path: Path,
    skill_path: Path,
    hook_path: Path,
    manifest_path: Path,
) -> list[Change]:
    """Every artifact a removal touches, with what would change about each."""
    changes: list[Change] = []

    servers = existing.get("mcpServers")
    ours_server = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    if ours_server is None:
        changes.append(Change("Config", config_path, "unchanged"))
    elif not server_entry_is_ours(ours_server):
        changes.append(Change("Config", config_path, "skipped"))
    else:
        remaining = remove_server_entry(existing, SERVER_NAME)
        if remaining:
            changes.append(
                _json_change("Config", config_path, remaining, existing, True)
            )
        else:
            changes.append(_deletion("Config", config_path))

    changes.append(settings_change)

    record = read_config(manifest_path)
    changes.append(
        _owned_file_removal(
            "Hook script",
            hook_path,
            lambda text: file_is_ours(
                hook_path,
                text,
                installed_hook_text(None),
                sha=record.get("hook_sha256"),
                recorded=record.get("hook"),
                released=RELEASED_HOOKS,
            ),
            keep_backup=False,
        )
    )
    changes.append(
        _owned_file_removal(
            "Skill",
            skill_path,
            lambda text: skill_is_ours(skill_path, text, read_skill_text(), record),
            keep_backup=False,
        )
    )
    changes.append(
        _deletion("Manifest", manifest_path, keep_backup=False)
        if manifest_path.is_file()
        else Change("Manifest", manifest_path, "unchanged")
    )
    return changes


def _frontmatter_name(text: str) -> Optional[str]:
    """The ``name:`` value of a skill's YAML frontmatter, or None.

    Compared as a whole value: a skill called ``index-use-custom`` lives in its
    own directory and must survive a removal.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, separator, value = line.partition(":")
        if separator and key.strip() == "name":
            return value.strip().strip("\"'")
    return None


def _owned_file_removal(
    label: str,
    path: Path,
    is_ours: Callable[[str], bool],
    *,
    keep_backup: bool = True,
) -> Change:
    """Plan a file deletion only when its content says the file is ours."""
    if not path.is_file():
        return Change(label, path, "unchanged")
    try:
        text = read_text(path)
    except ConfigFileError:
        return Change(label, path, "skipped")
    if not is_ours(text):
        return Change(label, path, "skipped")
    return _deletion(label, path, keep_backup=keep_backup)
