"""The non-MCP half of each agent plugin: skills and a session-start nudge.

The host installers own the MCP entry (and, for the first three hosts, their
earlier skill and search hook). This module adds what turns that into a whole
plugin, with one lifecycle for every host: plan, show, apply, remove.

A per-host manifest records a hash of every file written here, so an upgrade
rewrites only our own files and ``--remove`` never deletes one the user edited.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from indexed.cli import install as base
from indexed.cli.installer import engine, formats
from indexed.cli.installer.spec import (
    HOSTS,
    WORKSPACE_ENV,
    config_path,
    expand_path,
    install_workspace,
    workspace_requested,
)
from indexed.utils.version import installed_version

MANIFEST_NAME = "indexed-plugin.json"
SCRIPT_NAME = "indexed-session-start.sh"
NUDGE_ID = "indexed-nudge"
SESSION_MATCHER = "startup|resume|clear|compact"
ALL_SKILLS = ("index-use", "index-create", "index-update")

_NUDGE = (
    "indexed semantic search is set up here and has indexed collections. For "
    "questions about behaviour, ownership or intent, call the `search` tool of "
    "the `indexed` MCP server{hint} before grep/glob, then open the file at the "
    "hit's line span. Skills: index-use (search), index-create, index-update."
)


@dataclass(frozen=True)
class Plugin:
    """What one host needs beyond its MCP entry."""

    base: Callable[[], Path]
    binaries: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    skills_dir: str = "skills"
    hook: Optional[str] = None
    tool_hint: str = ""


def _env_dir(template: str) -> Callable[[], Path]:
    return lambda: expand_path(template)


def _agent_dir(host: str) -> Callable[[], Path]:
    return lambda: config_path(HOSTS[host]).parent


# claude/codex/opencode ship `index-use` from their own installer.
_REST = ("index-create", "index-update")

PLUGINS: dict[str, Plugin] = {
    "claude-code": Plugin(
        _env_dir("~/.claude"),
        ("claude",),
        _REST,
        hook="claude",
        tool_hint=" (`mcp__indexed__search`)",
    ),
    "codex": Plugin(
        _env_dir("${CODEX_HOME:-~/.codex}"),
        ("codex",),
        _REST,
        hook="codex",
        tool_hint=" (`mcp__indexed__search`)",
    ),
    "opencode": Plugin(
        _env_dir("${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-~/.config}/opencode}"),
        ("opencode",),
        _REST,
    ),
    "claude-desktop": Plugin(_agent_dir("claude-desktop")),
    "hermes": Plugin(
        _env_dir("${HERMES_HOME:-~/.hermes}"), ("hermes",), ALL_SKILLS, hook="hermes"
    ),
    "openclaw": Plugin(
        _env_dir("${OPENCLAW_STATE_DIR:-~/.openclaw}"),
        ("openclaw",),
        ALL_SKILLS,
        hook="openclaw",
    ),
    "droid": Plugin(_env_dir("~/.factory"), ("droid",), ALL_SKILLS, hook="droid"),
    "omp": Plugin(_agent_dir("omp"), ("omp",), ALL_SKILLS, hook="omp"),
    "pi": Plugin(_agent_dir("pi"), ("pi",), ALL_SKILLS, hook="pi"),
}


def detected(host: str) -> bool:
    """True when the agent's program is on PATH or it has a config directory."""
    try:
        return _present(host)
    except OSError:
        # Unreadable is not absent: let its install report why.
        return True


def _present(host: str) -> bool:
    plugin = PLUGINS[host]
    if any(shutil.which(binary) for binary in plugin.binaries):
        return True
    if host == "claude-code" and (Path.home() / ".claude.json").exists():
        return True
    if host in ("omp", "pi"):
        # PI_CODING_AGENT_DIR is shared by both, so it says nothing about either;
        # and ~/.omp/agent only appears once omp has run.
        name = "${PI_CONFIG_DIR:-.omp}" if host == "omp" else ".pi"
        directory = expand_path("~/" + name)
    else:
        directory = plugin.base()
    return directory != Path.home() and directory.is_dir()


# --------------------------------------------------------------------------- #
# Payloads
# --------------------------------------------------------------------------- #
def skill_text(host: str, name: str) -> str:
    """A skill as this host should read it.

    Claude Code gets the file as authored. Other hosts do not expand its
    ``!`command``` lines, ``$ARGUMENTS`` or tool allow-list.
    """
    if name == "index-use":
        return base.read_payload("installers/common/index-use.SKILL.md")
    text = base.read_payload(f"skills/{name}/SKILL.md")
    if host == "claude-code":
        return text
    _, front, body = text.split("---\n", 2)
    kept = [
        line
        for line in front.splitlines()
        if line.startswith(("name:", "description:"))
    ]
    lines = []
    for line in body.splitlines():
        if line.startswith("!`"):
            command = line[2:].split(" 2>/dev/null")[0].rstrip("`")
            line = f"Run `{command}` to list them."
        line = line.replace("$ARGUMENTS", "<collection-name>")
        # Each agent prefixes MCP tool names its own way.
        lines.append(
            line.replace("`mcp__indexed__search`", "the indexed `search` tool")
        )
    return "---\n" + "\n".join(kept) + "\n---\n" + "\n".join(lines) + "\n"


def nudge_text(host: str) -> str:
    return _NUDGE.format(hint=PLUGINS[host].tool_hint)


def _our_env(host: str) -> Optional[dict[str, Any]]:
    """The env of this host's MCP entry, or None when the entry is not ours."""
    entry_spec = HOSTS[host]
    path = config_path(entry_spec)
    if entry_spec.config_format == "toml":
        from indexed.cli import install_codex

        document = install_codex.read_toml(path)
    else:
        text = _read(path) or ""
        document = formats.read(entry_spec.config_format, text, path)
    entry = formats.entry_of(document, entry_spec.server_key)
    if not engine.entry_is_ours(entry_spec, entry):
        return None
    key = "environment" if entry_spec.entry_shape == "opencode-local" else "env"
    env = entry.get(key)
    return env if isinstance(env, dict) else {}


def pinned_workspace(host: str, explicit: Optional[str] = None) -> Optional[str]:
    """The INDEXED_WORKSPACE this host's entry carries, or will once installed."""
    if not workspace_requested(explicit):
        # An existing entry of ours keeps its pin, or its lack of one.
        env = _our_env(host)
        if env is not None:
            pin = env.get(WORKSPACE_ENV)
            return str(pin) if pin else None
    found = install_workspace(explicit)
    return str(found) if found else None


def session_script(
    host: str, home: Optional[Path], workspace: Optional[str] = None
) -> str:
    """The shell hook, with this host's output format, collections root and pin."""
    text = nudge_text(host)
    gate = ""
    if PLUGINS[host].hook == "hermes":
        # Hermes drops on_session_start output; the first pre_llm_call is the start.
        output: dict[str, Any] = {"context": text}
        gate = 'printf %s "$payload" | grep -Eq \'"is_first_turn": *true\' || exit 0'
    else:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": text,
            }
        }
    root = shlex.quote(str(base.collections_root(home)))
    return (
        base.read_payload(f"installers/common/{SCRIPT_NAME}")
        .replace("{{GATE}}", gate)
        .replace("{{OUTPUT}}", shlex.quote(json.dumps(output)))
        .replace("{{COLLECTIONS_ROOT}}", root)
        .replace("{{WORKSPACE}}", shlex.quote(workspace or ""))
    )


def _extension_text(
    host: str, home: Optional[Path], name: str, workspace: Optional[str]
) -> str:
    return (
        base.read_payload(f"installers/{host}/{name}")
        .replace("{{COLLECTIONS_ROOT}}", json.dumps(str(base.collections_root(home))))
        .replace("{{NUDGE}}", json.dumps(nudge_text(host)))
        .replace("{{WORKSPACE}}", json.dumps(workspace or ""))
    )


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #
@dataclass
class Plan:
    host: str
    changes: list[base.Change] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)
    hooked: bool = False
    edited: bool = False  # our nudge program, changed by the user and kept
    approved: bool = False
    approving: bool = False
    owner: Optional[str] = None
    force: bool = False


def manifest_path(host: str) -> Path:
    return PLUGINS[host].base() / MANIFEST_NAME


def other_owner(host: str) -> Optional[str]:
    """The other host whose plugin already holds this host's directory."""
    try:
        owner = base.read_config(manifest_path(host)).get("host")
    except base.ConfigFileError:
        return None
    return owner if owner != host else None


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: Path) -> Optional[str]:
    return base.read_optional(path)


def _owned_files(
    host: str, home: Optional[Path], workspace: Optional[str]
) -> list[tuple[str, Path, str, bool]]:
    """(label, path, text, executable) for every file this module writes."""
    plugin = PLUGINS[host]
    root = plugin.base()
    files = [
        (
            f"Skill {name}",
            root / plugin.skills_dir / name / "SKILL.md",
            skill_text(host, name),
            False,
        )
        for name in plugin.skills
    ]
    script = _script_path(host)
    if script is not None:
        text = session_script(host, home, workspace)
        files.append(("Session hook", script, text, True))
    elif plugin.hook in ("pi", "omp"):
        files.append(
            (
                "Session extension",
                root / "extensions" / "indexed-nudge.ts",
                _extension_text(host, home, "indexed-nudge.ts", workspace),
                False,
            )
        )
    elif plugin.hook == "openclaw":
        files += [
            (
                "Plugin file",
                root / "extensions" / NUDGE_ID / name,
                _extension_text(host, home, name, workspace),
                False,
            )
            for name in ("openclaw.plugin.json", "package.json", "index.js")
        ]
    return files


def _script_path(host: str) -> Optional[Path]:
    hook = PLUGINS[host].hook
    if hook not in ("claude", "codex", "droid", "hermes"):
        return None
    folder = "agent-hooks" if hook == "hermes" else "hooks"
    return PLUGINS[host].base() / folder / SCRIPT_NAME


def _command(host: str) -> str:
    return shlex.quote(str(_script_path(host)))


def _text_change(label: str, path: Path, new: str) -> base.Change:
    current = _read(path)
    if current == new:
        return base.Change(label, path, "unchanged", new)
    if current is None:
        return base.Change(label, path, "created", new)
    return base.Change(label, path, "updated", new)


# --- JSON hook files ------------------------------------------------------- #
def _group(host: str) -> dict[str, Any]:
    return {
        "matcher": SESSION_MATCHER,
        "hooks": [{"type": "command", "command": _command(host), "timeout": 10}],
    }


def _positions(group: object, command: str) -> list[int]:
    """Where our command sits among a group's hooks."""
    hooks = group.get("hooks") if isinstance(group, dict) else None
    if not isinstance(hooks, list):
        return []
    return [
        i
        for i, hook in enumerate(hooks)
        if isinstance(hook, dict) and hook.get("command") == command
    ]


def _is_our_group(group: object, command: str) -> bool:
    return bool(_positions(group, command))


def _groups(path: Path, key: tuple[str, ...]) -> list[Any]:
    data = formats.read("jsonc", _read(path) or "", path)
    value = formats.entry_of(data, key)
    if value is not None and not isinstance(value, list):
        raise formats.FormatError(path, "cannot take a hook", "event is not a list")
    return list(value or [])


def _json_hook_targets(host: str) -> list[tuple[Path, tuple[str, ...]]]:
    """Where the SessionStart group goes; the first entry is the install target."""
    root = PLUGINS[host].base()
    if host == "claude-code":
        return [(root / "settings.json", ("hooks", "SessionStart"))]
    if host == "codex":
        return [(root / "hooks.json", ("hooks", "SessionStart"))]
    # Droid: a SessionStart in hooks.json hides the one in settings.json.
    own = (root / "hooks.json", ("SessionStart",))
    settings = (root / "settings.json", ("hooks", "SessionStart"))
    others = [g for g in _groups(*own) if not _is_our_group(g, _command(host))]
    return [own, settings] if others else [settings, own]


def _plan_json_hook(plan: Plan, created: list[str], remove: bool) -> None:
    command = _command(plan.host)
    for index, (path, key) in enumerate(_json_hook_targets(plan.host)):
        groups = _groups(path, key)
        mine = [i for i, g in enumerate(groups) if _is_our_group(g, command)]
        wanted = index == 0 and not remove
        if wanted and mine and not plan.force:
            # The matcher, timeout and keys of an installed group are the user's.
            plan.changes.append(base.Change("Settings", path, "unchanged"))
            continue
        if not wanted and not mine:
            continue
        text = merged = _read(path) or ""
        if wanted and mine:
            for i in reversed(mine[1:]):
                positions = _positions(groups[i], command)
                merged = formats.drop_hook(merged, key, i, groups[i], positions, path)
            first, fresh = mine[0], _group(plan.host)
            if len(groups[first]["hooks"]) > 1:
                # Rebuild ours beside their hooks, never over them.
                positions = _positions(groups[first], command)
                merged = formats.drop_hook(
                    merged, key, first, groups[first], positions, path
                )
                merged = formats.append_element(merged, key, fresh, path)
            elif groups[first] != fresh:
                merged = formats.replace_element(merged, key, first, fresh, path)
        elif wanted:
            document = formats.read("jsonc", text, path)
            if formats.entry_of(document, key) is None:
                merged = formats.merge("jsonc", text, key, [_group(plan.host)], path)
            else:
                merged = formats.append_element(text, key, _group(plan.host), path)
        else:
            for i in reversed(mine):
                positions = _positions(groups[i], command)
                merged = formats.drop_hook(merged, key, i, groups[i], positions, path)
            if formats.array_is_blank(merged, key, path):
                merged = formats.remove("jsonc", merged, key, path)
                if str(path) in created and not formats.read("jsonc", merged, path):
                    plan.changes.append(base.Change("Settings", path, "removed", None))
                    continue
        if not path.is_file():
            created.append(str(path))
        plan.changes.append(_text_change("Settings", path, merged))


# --- Hermes ---------------------------------------------------------------- #
def _is_our_item(item: object, command: str) -> bool:
    # By command, so keys the user added to our item do not disown it.
    return isinstance(item, dict) and item.get("command") == command


def _item_spans(lines: list[str], start: int, end: int) -> list[tuple[int, int]]:
    """(first, past-last) lines of each `- ` item under the key at `start`."""
    spans: list[tuple[int, int]] = []
    index = start + 1
    while index < end:
        line = lines[index]
        if formats._is_noise(line):
            index += 1
            continue
        indent = formats._indent_of(line)
        if not line.lstrip().startswith("-"):
            if indent <= formats._indent_of(lines[start]):
                break
            index += 1
            continue
        last = follow = index + 1
        while follow < end:
            if not formats._is_noise(lines[follow]):
                if formats._indent_of(lines[follow]) <= indent:
                    break
                last = follow + 1
            follow += 1
        spans.append((index, last))
        index = follow
    return spans


def _yaml_item(lines: list[str]) -> object:
    """The value of one list item's lines, or None when it does not parse."""
    pad = formats._indent_of(lines[0])
    body = "".join(f"\n  {line[pad:]}" for line in lines)
    try:
        value = formats.read("yaml", "item:" + body, Path("-")).get("item")
    except formats.FormatError:
        return None
    return value[0] if isinstance(value, list) and value else None


def yaml_hook(
    text: str, command: str, path: Path, *, remove: bool, keep_empty: bool = False
) -> str:
    """Add or drop our `hooks.pre_llm_call` list item, keeping comments."""
    before = formats.read("yaml", text, path)
    hooks = before.get("hooks") or {}
    items = (hooks.get("pre_llm_call") if isinstance(hooks, dict) else None) or []
    if not isinstance(hooks, dict) or not isinstance(items, list):
        raise formats.FormatError(path, "cannot take a hook", "unexpected `hooks`")
    ours = {"command": command}
    present = any(_is_our_item(entry, command) for entry in items)
    if present != remove:
        return text

    expected = json.loads(json.dumps(before))
    lines = text.splitlines()
    eol = "\r\n" if "\r\n" in text else "\n"
    item = f"- command: {json.dumps(command)}"
    block = formats._block_bounds(lines, "hooks", 0)
    child = None
    if block is not None:
        first, end = block
        indents = [
            formats._indent_of(line)
            for line in lines[first + 1 : end]
            if not formats._is_noise(line)
        ]
        indent = indents[0] if indents else 2
        child = formats._block_bounds(
            lines, "pre_llm_call", indent, start=first + 1, stop=end
        )

    if not remove:
        expected.setdefault("hooks", {})
        expected["hooks"] = expected["hooks"] or {}
        expected["hooks"]["pre_llm_call"] = items + [ours]
        if block is None:
            body = text.rstrip("\r\n") + eol if text.strip() else ""
            updated = (
                body + eol.join(["hooks:", "  pre_llm_call:", "    " + item]) + eol
            )
            lines = []
        elif child is None:
            first, end = block
            if lines[first].split("#")[0].strip() == "hooks: {}":
                lines[first] = "hooks:"
            pad = " " * indent
            lines[end:end] = [f"{pad}pre_llm_call:", f"{pad}  {item}"]
        else:
            start, stop = child
            dashes = [
                formats._indent_of(line)
                for line in lines[start + 1 : stop]
                if line.lstrip().startswith("- ")
            ]
            if lines[start].split("#")[0].strip() == "pre_llm_call: []":
                lines[start] = " " * indent + "pre_llm_call:"
            dash = dashes[0] if dashes else indent + 2
            # `- ` items may sit at the key's own indent; the block stops early then.
            cursor = stop
            while cursor < len(lines):
                line = lines[cursor]
                if not formats._is_noise(line):
                    depth = formats._indent_of(line)
                    listed = line.lstrip().startswith("- ")
                    if depth < indent or (depth == indent and not listed):
                        break
                    dash = indent if depth == indent else dash
                    stop = cursor + 1
                cursor += 1
            lines.insert(stop, " " * dash + item)
        if lines:
            updated = eol.join(lines) + eol
    else:
        # Parsed, not matched as text: a re-serialised file drops our quotes.
        spans = [
            (first, last)
            for first, last in (
                _item_spans(lines, child[0], block[1]) if block and child else []
            )
            if _is_our_item(_yaml_item(lines[first:last]), command)
        ]
        if not spans or block is None or child is None:
            raise formats.FormatError(path, "was edited", "remove the hook by hand")
        for first, last in reversed(spans):
            del lines[first:last]
        rest = [entry for entry in items if not _is_our_item(entry, command)]
        if rest:
            expected["hooks"]["pre_llm_call"] = rest
        else:
            del lines[child[0]]
            del expected["hooks"]["pre_llm_call"]
            if not expected["hooks"] and keep_empty:
                lines[block[0]] = "hooks: {}"
            elif not expected["hooks"]:
                del lines[block[0]]
                del expected["hooks"]
        updated = eol.join(lines) + eol if any(line.strip() for line in lines) else ""

    if formats.read("yaml", updated, path) != expected:
        raise formats.FormatError(
            path, "could not be edited safely", "add or remove the hook by hand"
        )
    return updated


def _plan_hermes(
    plan: Plan,
    created: list[str],
    remove: bool,
    record: dict[str, Any],
    approve: bool,
) -> None:
    root = PLUGINS["hermes"].base()
    command = _command("hermes")

    config = root / "config.yaml"
    text = _read(config)
    if text is not None or not remove:
        # A `hooks: {}` we filled in is put back on removal.
        empty = bool(record.get("empty_hooks")) or any(
            line.split("#")[0].strip() == "hooks: {}"
            for line in (text or "").splitlines()
        )
        updated = yaml_hook(
            text or "", command, config, remove=remove, keep_empty=empty
        )
        if empty and not remove:
            plan.manifest["empty_hooks"] = True
        if remove and not updated and str(config) in created:
            plan.changes.append(base.Change("Settings", config, "removed", None))
        elif not remove or updated != (text or ""):
            if text is None:
                created.append(str(config))
            plan.changes.append(_text_change("Settings", config, updated))

    allow = root / "shell-hooks-allowlist.json"
    text = _read(allow)
    data = formats.read("json", text or "", allow)
    listed = data.get("approvals")
    if listed is not None and not isinstance(listed, list):
        raise formats.FormatError(allow, "was not changed", "`approvals` is not a list")
    approvals = list(listed or [])
    ours = {"event": "pre_llm_call", "command": command}
    kept = [
        a
        for a in approvals
        if not (isinstance(a, dict) and {k: a.get(k) for k in ours} == ours)
    ]
    present = len(kept) != len(approvals)
    plan.approved = present or approve
    if remove:
        wanted = kept
    elif present or not approve:
        wanted = approvals
    else:
        wanted = kept + [ours]
    if wanted == approvals:
        if not remove and present:
            plan.changes.append(base.Change("Hook approval", allow, "unchanged"))
        return
    data["approvals"] = wanted
    if not wanted and str(allow) in created and set(data) == {"approvals"}:
        plan.changes.append(base.Change("Hook approval", allow, "removed", None))
        return
    if text is None:
        created.append(str(allow))
    plan.changes.append(_text_change("Hook approval", allow, base.dump_config(data)))


# --- OpenClaw -------------------------------------------------------------- #
# Without `allowConversationAccess` OpenClaw blocks the hook while still listing
# the plugin as enabled.
_OPENCLAW_ENTRY = {"enabled": True}
_OPENCLAW_APPROVED = {"enabled": True, "hooks": {"allowConversationAccess": True}}


def _plan_openclaw(plan: Plan, created: list[str], remove: bool, approve: bool) -> None:
    path = config_path(HOSTS["openclaw"])
    key = ("plugins", "entries", NUDGE_ID)
    text = _read(path) or ""
    current = formats.entry_of(formats.read("jsonc", text, path), key)
    ours = current in (_OPENCLAW_ENTRY, _OPENCLAW_APPROVED)
    if current is not None and not ours:
        # An edited entry is left alone, so nothing gets approved for them.
        access = formats.entry_of(current, ("hooks", "allowConversationAccess"))
        plan.approved, plan.approving = access is True, False
    else:
        plan.approved = approve or current == _OPENCLAW_APPROVED
    wanted = _OPENCLAW_APPROVED if plan.approved else _OPENCLAW_ENTRY
    if remove:
        if not ours:
            # The entry was edited: leave it, but take back the access we allow.
            access = key + ("hooks", "allowConversationAccess")
            if formats.entry_of(formats.read("jsonc", text, path), access) is True:
                merged = formats.remove("jsonc", text, access, path)
                plan.changes.append(_text_change("Settings", path, merged))
            return
        merged = formats.remove("jsonc", text, key, path)
        if str(path) in created and not formats.read("jsonc", merged, path):
            plan.changes.append(base.Change("Settings", path, "removed", None))
            return
    else:
        if current == wanted or (current is not None and not ours):
            # Present already: ours is unchanged, anything else is the user's.
            state = "unchanged" if ours else "skipped"
            plan.changes.append(base.Change("Settings", path, state))
            return
        merged = formats.merge("jsonc", text, key, wanted, path)
        if not path.is_file():
            created.append(str(path))
    plan.changes.append(_text_change("Settings", path, merged))


# --- The whole host -------------------------------------------------------- #
def plan_host(
    host: str,
    *,
    home: Optional[Path],
    remove: bool,
    force: bool = False,
    approve: bool = False,
    workspace: Optional[str] = None,
) -> Plan:
    plugin = PLUGINS[host]
    plan = Plan(host, force=force)
    if not plugin.skills and plugin.hook is None:
        return plan
    record_path = manifest_path(host)
    record = base.read_config(record_path)
    hashes: dict[str, str] = dict(record.get("files") or {})
    # An interrupted upgrade leaves some files at their `previous` text.
    earlier: dict[str, str] = dict(record.get("previous") or {})
    created: list[str] = list(record.get("created") or [])
    owner = other_owner(host)
    if owner:
        # omp and pi can share a directory but not an extension API.
        plan.owner = owner
        plan.changes.append(base.Change("Manifest", record_path, "skipped"))
        return plan
    if home is None and not remove:
        # The server runs with the entry's HOME, so the nudge must look there too.
        env = _our_env(host) if plugin.hook else None
        pinned = record.get("home") if env is None else env.get("HOME")
        home = Path(pinned) if pinned else None

    if remove:
        if not record:
            return plan
        for name, digest in hashes.items():
            path = Path(name)
            current = _read(path)
            if current is None:
                continue
            ours = _digest(current) in (digest, earlier.get(name))
            action = "removed" if ours else "skipped"
            plan.changes.append(
                base.Change("File", path, action, None, keep_backup=False)
            )
    else:
        kept: dict[str, str] = {}
        runnable = True
        pin = pinned_workspace(host, workspace) if plugin.hook else None
        for label, path, text, executable in _owned_files(host, home, pin):
            current = _read(path)
            ours = current is None or current == text
            accepted = (hashes.get(str(path)), earlier.get(str(path)))
            ours = ours or _digest(current) in accepted
            if not ours and not force:
                plan.changes.append(base.Change(label, path, "skipped"))
                if str(path) in hashes:
                    kept[str(path)] = hashes[str(path)]
                # Never register or approve a program we did not write.
                if not label.startswith("Skill"):
                    runnable = False
                    plan.edited = plan.edited or str(path) in hashes
                continue
            change = base._file_change(label, path, text, executable=executable)
            change.keep_backup = not ours
            plan.changes.append(change)
            kept[str(path)] = _digest(text)
        hashes = kept

    hook = plugin.hook if remove or runnable else None
    plan.hooked = hook is not None
    plan.approving = approve and plan.hooked
    if hook in ("claude", "codex", "droid"):
        _plan_json_hook(plan, created, remove)
    elif hook == "hermes":
        _plan_hermes(plan, created, remove, record, approve)
    elif hook == "openclaw":
        _plan_openclaw(plan, created, remove, approve)

    if remove:
        plan.changes.append(
            base.Change("Manifest", record_path, "removed", None, keep_backup=False)
        )
        plan.manifest = record
        return plan
    plan.manifest = {
        **plan.manifest,
        "schema": 1,
        "host": host,
        "package_version": installed_version(),
        "files": hashes,
        "created": created,
    }
    if home is not None:
        plan.manifest["home"] = str(home)
    if record.get("trust_state"):
        plan.approved = plan.approved or host == "codex"
        plan.manifest["trust_state"] = record["trust_state"]
    change = base._file_change("Manifest", record_path, base.dump_config(plan.manifest))
    change.keep_backup = False
    plan.changes.append(change)
    return plan


# --------------------------------------------------------------------------- #
# Apply
# --------------------------------------------------------------------------- #
def _prune(directory: Path, stop: Path) -> None:
    while directory != stop and stop in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def apply(plan: Plan) -> None:
    root = PLUGINS[plan.host].base()
    # An install records what it is about to write first, with the hashes of the
    # text being replaced, so a failure halfway leaves every file still ours.
    record = next(
        (c for c in plan.changes if c.label == "Manifest" and c.action != "removed"),
        None,
    )
    pending = None
    if record is not None:
        previous = {
            str(c.path): _digest(base.read_text_raw(c.path))
            for c in plan.changes
            if c.action == "updated" and str(c.path) in plan.manifest["files"]
        }
        if previous or record.action != "unchanged":
            pending = base.dump_config({**plan.manifest, "previous": previous})
            base.write_text_raw_atomic(record.path, pending)
    for change in plan.changes:
        if change is record or change.action not in ("created", "updated", "removed"):
            continue
        if change.keep_backup:
            base.backup_file(change.path)
        if change.action == "removed":
            with contextlib.suppress(FileNotFoundError):
                change.path.unlink()
            _prune(change.path.parent, root)
            continue
        if change.text is None:  # pragma: no cover - defensive
            continue
        base.write_text_raw_atomic(change.path, change.text)
        if change.executable:
            os.chmod(change.path, 0o755)
    if record is not None and pending is not None and record.text is not None:
        base.write_text_raw_atomic(record.path, record.text)


def untrust_codex(plan: Plan) -> None:
    """Drop the trust for our SessionStart hook, however it was given."""
    from indexed.cli import install_codex

    path = install_codex.codex_config_path()
    if not path.is_file():
        return
    hooks = PLUGINS["codex"].base() / "hooks.json"
    command = _command("codex")
    groups = _groups(hooks, ("hooks", "SessionStart"))
    # `/hooks` in Codex records trust we never see: find it by our group's place.
    keys = {
        f"{hooks}:session_start:{i}:{j}"
        for i, group in enumerate(groups)
        for j in _positions(group, command)
    }
    if plan.manifest.get("trust_state"):
        keys.add(plan.manifest["trust_state"])
    text = base.read_text_raw(path)
    updated = text
    for key in sorted(keys):
        updated = install_codex.remove_trust_block(updated, key, path)
    if updated != text:
        base.backup_file(path)
        base.write_text_raw_atomic(path, updated)


def warn_shifted_codex() -> None:
    """Say which trust entries removing our SessionStart group unsettles."""
    command = _command("codex")
    groups = _groups(PLUGINS["codex"].base() / "hooks.json", ("hooks", "SessionStart"))
    base.warn_shifted_hooks(
        "SessionStart", groups, lambda group: _is_our_group(group, command)
    )


def trust_codex(plan: Plan) -> str:
    """Record Codex's own hash for our hook; Codex skips an untrusted one."""
    from indexed.cli import install_codex

    hooks = PLUGINS["codex"].base() / "hooks.json"
    command = _command("codex")
    groups = _groups(hooks, ("hooks", "SessionStart"))
    index = next((i for i, g in enumerate(groups) if _is_our_group(g, command)), None)
    if index is None:
        return "skipped"
    key = f"{hooks}:session_start:{index}:{_positions(groups[index], command)[0]}"
    cwd = Path.cwd() if Path.cwd().is_dir() else Path.home()
    digest = install_codex.harvest_hook_hash(hooks, key, cwd)
    if digest is None:
        return "unavailable"
    config = install_codex.codex_config_path()
    text = base.read_text_raw(config) if config.is_file() else ""
    updated = install_codex.merge_trust_block(text, key, digest, config)
    if updated != text:
        base.backup_file(config)
        base.write_text_raw_atomic(config, updated)
    base.write_text_atomic(
        manifest_path("codex"), base.dump_config({**plan.manifest, "trust_state": key})
    )
    return "trusted"
