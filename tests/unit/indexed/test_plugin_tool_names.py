"""A plugin install names this server differently, and the shipped text must say so.

Claude Code namespaces an MCP server that a plugin declares:
`mcp__plugin_<plugin-name>_<server-key>__<tool>`. This repository ships the same
server two ways — `indexed install claude-code` registers it under the bare key
`indexed` (`mcp__indexed__search`), while `.claude-plugin/plugin.json` declares
`./.mcp.json` and Claude Code presents it as `plugin:indexed:indexed`
(`mcp__plugin_indexed_indexed__search`).

The bundled skill and the PreToolUse nudge both named only the bare tool, so on a
plugin install the nudge pointed at a tool that does not exist, `allowed-tools`
pre-approved one that does not exist, and the real search tool was left
un-approved.

These checks derive the scoped name from the two manifests rather than repeating
it, so renaming the plugin or the server key fails here — in CI — instead of in a
user's first search.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_MANIFEST = REPO_ROOT / ".claude-plugin" / "plugin.json"
PLUGIN_MCP = REPO_ROOT / ".mcp.json"
SKILL = REPO_ROOT / "skills" / "index-use" / "SKILL.md"
CREATE_SKILL = REPO_ROOT / "skills" / "index-create" / "SKILL.md"
HOOK = REPO_ROOT / ".claude" / "hooks" / "suggest-mcp.sh"

#: Measured with `claude --plugin-dir . mcp list` (claude 2.1.283): the plugin's
#: server is `plugin:indexed:indexed`. Kept literal so a rename is a review
#: decision, not a silent regression.
MEASURED_SERVER = "plugin:indexed:indexed"


def plugin_identity() -> tuple[str, str]:
    plugin_name = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))["name"]
    servers = json.loads(PLUGIN_MCP.read_text(encoding="utf-8"))["mcpServers"]
    assert len(servers) == 1, f"expected one plugin MCP server, found {sorted(servers)}"
    return plugin_name, next(iter(servers))


def scoped_tool_name(suffix: str) -> str:
    plugin_name, server_key = plugin_identity()
    return f"mcp__plugin_{plugin_name}_{server_key}__{suffix}"


def test_the_manifests_still_describe_the_measured_plugin_server():
    plugin_name, server_key = plugin_identity()
    assert f"plugin:{plugin_name}:{server_key}" == MEASURED_SERVER, (
        "the plugin's MCP server identity changed. Re-measure with "
        "`claude --plugin-dir . mcp list` and update the shipped skill and hook, "
        "or Claude Code will name the tools something this plugin never mentions."
    )


def test_the_skill_names_the_tool_a_plugin_install_provides():
    text = SKILL.read_text(encoding="utf-8")
    scoped = scoped_tool_name("search")
    assert scoped in text, (
        f"`skills/index-use/SKILL.md` never mentions {scoped}. A plugin install "
        "names this server after the plugin, so the bare `mcp__indexed__search` "
        "it documents does not exist there."
    )
    assert scoped_tool_name("search_collection") in text, (
        "the collection-scoped search is namespaced too; name it beside the other"
    )
    assert "mcp__indexed__search" in text, (
        "the bare name is what `indexed install claude-code` and a project "
        "`.mcp.json` provide; keep both documented rather than swapping one for "
        "the other"
    )


def test_the_skill_pre_approves_both_names():
    text = SKILL.read_text(encoding="utf-8")
    header = text.split("---", 2)[1]
    allowed = next(
        line.split(":", 1)[1]
        for line in header.splitlines()
        if line.startswith("allowed-tools:")
    )
    for tool in ("search", "search_collection"):
        assert scoped_tool_name(tool) in allowed, (
            f"`allowed-tools` omits {scoped_tool_name(tool)}; on a plugin install "
            "the tool the skill tells Claude to call is then not pre-approved, so "
            "every search stops for a permission prompt"
        )


def test_the_create_skill_says_which_name_a_plugin_install_uses():
    text = CREATE_SKILL.read_text(encoding="utf-8")
    assert scoped_tool_name("search") in text, (
        "`skills/index-create/SKILL.md` sends the user to a tool name that a "
        "plugin install does not provide"
    )


def test_the_hook_nudge_names_the_scoped_tool_pair():
    """The emitted context, not the source text: that is what reaches Claude."""
    result = subprocess.run(
        [str(HOOK)],
        input='{"tool_name": "Grep"}',
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"hook failed: {result.stderr}"
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    for tool in ("search", "search_collection"):
        assert scoped_tool_name(tool) in context, (
            f"the nudge says {context!r}, but a plugin install only has "
            f"{scoped_tool_name(tool)} — the model is being sent to a missing tool"
        )
    for tool in ("search", "search_collection"):
        assert f"mcp__indexed__{tool}" in context, (
            "the bare names are what `indexed install claude-code` provides; "
            "keep both pairs"
        )
