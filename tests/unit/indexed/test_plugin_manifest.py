"""The Claude plugin manifest must name components that Claude Code can load.

`.claude-plugin/plugin.json` is a static file Claude Code reads when the plugin is
installed from this repository, and its component paths are resolved **relative to
the plugin root** (the directory holding `.claude-plugin/`), must start with `./`
and must stay inside that root. The manifest used to spell them `../skills/` and
`../.mcp.json`, as if they were relative to `.claude-plugin/`; `claude plugin
validate` rejects every one of them as a path traversal, so the published plugin
loaded no skills, no MCP server and no hook.

The manifest also used to carry a static `version`, a second source of truth beside
the git tag hatch-vcs turns into the wheel's version. It cannot be kept in step by
hand: v0.3.0 left it at 0.2.0, v0.3.1 at 0.3.0, and each release turned the coverage
job red on every unrelated PR. Claude Code's documented answer for a plugin
installed from a git repository is to omit `version` and track the commit SHA,
which is also what lets a fix merged to `main` reach plugin users without a release.

These checks mirror the two rules `claude plugin validate` enforces, so the
regression is caught by the test suite rather than by a release.

A plugin also needs a **marketplace** to be installable, and that is a second
file: `.claude-plugin/marketplace.json` at the marketplace root, listing each
plugin and where to fetch it. Without it `claude plugin marketplace add
LennardZuendorf/indexed` fails with "Marketplace file not found", so the plugin
this repo maintains — and the nudge its hook ships — could not be installed at
all. The checks below keep the entry name, the plugin name and the entry's
`source` pointing at this same root, because the nudge spells the install's tool
names as `mcp__plugin_<plugin>_<server>__*`.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

PLUGIN_MANIFEST = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"
PLUGIN_ROOT = PLUGIN_MANIFEST.parent.parent

# Component key -> the path Claude Code would read when the key is absent
# (standard layout). `skills` adds to the default scan, `mcpServers` merges with
# the default file, so an absent key still ships whatever lives at the default.
COMPONENT_DEFAULTS = {
    "skills": "./skills/",
    "hooks": "./hooks/hooks.json",
    "mcpServers": "./.mcp.json",
}


def _manifest() -> dict:
    return json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))


def _path_strings(value: object) -> list[str]:
    """Path entries of a component value; inline config declares nothing on disk."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, str)]
    return []


def test_plugin_manifest_does_not_pin_a_release_version():
    assert "version" not in _manifest(), (
        "`.claude-plugin/plugin.json` carries a static `version`. It cannot be kept "
        "in step with the git tag the wheel is built from, so it drifts on every "
        "release and pins plugin users to an old commit. Delete the key; Claude Code "
        "then updates the plugin by repository commit."
    )


def test_plugin_manifest_component_paths_stay_inside_the_plugin_root():
    """`../` is a path traversal to the validator: the plugin loads nothing."""
    manifest = _manifest()
    for key, default in COMPONENT_DEFAULTS.items():
        paths = _path_strings(manifest.get(key, default)) or [default]
        for raw in paths:
            assert raw.startswith("./"), (
                f"`{key}` path {raw!r} must be relative to the plugin root and start "
                f"with `./`; Claude Code resolves it from {PLUGIN_ROOT}, not from "
                f"`.claude-plugin/`"
            )
            # Raw segments, before `resolve()` folds them away: the validator
            # rejects `..` outright, so `./skills/../skills/` must not pass here.
            assert ".." not in PurePosixPath(raw).parts, (
                f"`{key}` path {raw!r} contains `..`; the validator reports it as a "
                f"traversal attempt even when it resolves back inside the root"
            )
            resolved = (PLUGIN_ROOT / raw).resolve()
            assert resolved.is_relative_to(PLUGIN_ROOT), (
                f"`{key}` path {raw!r} escapes the plugin root ({resolved})"
            )
            assert resolved.exists(), f"{key} -> {raw} does not exist"


def test_plugin_manifest_points_at_files_that_exist():
    """A manifest naming a missing payload installs a plugin with no tools."""
    manifest = _manifest()
    for key in ("skills", "hooks", "mcpServers"):
        if key not in manifest:
            continue
        target = (PLUGIN_ROOT / manifest[key]).resolve()
        assert target.exists(), f"{key} -> {manifest[key]} does not exist"


def _hook_commands(document: dict) -> list[str]:
    return [
        hook["command"]
        for groups in document.get("hooks", {}).values()
        for group in groups
        for hook in group.get("hooks", [])
        if isinstance(hook.get("command"), str)
    ]


def test_plugin_hook_commands_point_inside_the_plugin_root():
    """The hook used to reach outside it: `${CLAUDE_PLUGIN_ROOT}/../.claude/...`."""
    hooks_decl = _manifest().get("hooks", COMPONENT_DEFAULTS["hooks"])
    hooks_file = (
        PLUGIN_ROOT / (_path_strings(hooks_decl) or [COMPONENT_DEFAULTS["hooks"]])[0]
    )
    commands = _hook_commands(json.loads(hooks_file.read_text(encoding="utf-8")))
    assert commands, f"{hooks_file.name} registers no hook command"

    for command in commands:
        prefix, _, suffix = command.partition("${CLAUDE_PLUGIN_ROOT}")
        assert prefix.strip('" ') == "" and suffix, (
            f"hook command {command!r} must be resolved from ${{CLAUDE_PLUGIN_ROOT}}; "
            "a path relative to the working directory points anywhere the user "
            "happens to be"
        )
        relative = suffix.strip('"')
        assert ".." not in PurePosixPath(relative).parts, (
            f"hook command {command!r} climbs out of the plugin root, which is "
            "installed as an isolated plugin directory"
        )
        target = (PLUGIN_ROOT / relative.lstrip("/")).resolve()
        assert target.is_relative_to(PLUGIN_ROOT), f"{command!r} escapes {PLUGIN_ROOT}"
        assert target.exists(), f"hook command {command!r} names a missing script"


MARKETPLACE_MANIFEST = PLUGIN_ROOT / ".claude-plugin" / "marketplace.json"


def _marketplace() -> dict:
    assert MARKETPLACE_MANIFEST.is_file(), (
        f"{MARKETPLACE_MANIFEST} is missing; without a marketplace manifest the "
        "plugin cannot be installed at all"
    )
    return json.loads(MARKETPLACE_MANIFEST.read_text(encoding="utf-8"))


def test_a_marketplace_manifest_makes_the_plugin_installable():
    """Without it `claude plugin marketplace add <repo>` fails: nothing to install."""
    assert MARKETPLACE_MANIFEST.is_file(), (
        "`.claude-plugin/marketplace.json` is missing. The plugin manifest alone is "
        "not installable: `claude plugin marketplace add LennardZuendorf/indexed` "
        "stops with `Marketplace file not found at .claude-plugin/marketplace.json`."
    )
    marketplace = _marketplace()
    for key in ("name", "owner", "plugins"):
        assert marketplace.get(key), f"`marketplace.json` has no `{key}`"
    assert marketplace["owner"].get("name"), "`marketplace.json` has no `owner.name`"
    assert isinstance(marketplace["plugins"], list) and marketplace["plugins"], (
        "`marketplace.json` lists no plugins, so installing from it finds nothing"
    )


def test_marketplace_entry_installs_this_plugin_from_this_root():
    """A wrong `source` passes validation and fails at install, on the user's machine."""
    entries = {entry.get("name"): entry for entry in _marketplace()["plugins"]}
    name = _manifest()["name"]
    assert name in entries, (
        f"`marketplace.json` lists {sorted(entries)} but the plugin manifest is "
        f"named {name!r}; users install `<entry-name>@<marketplace>` and the entry's "
        "name is the namespace every component gets"
    )

    source = entries[name].get("source")
    assert isinstance(source, str) and source.startswith("./"), (
        f"`plugins.{name}.source` is {source!r}; a relative source must be a path "
        "from the marketplace root starting with `./`"
    )
    assert ".." not in PurePosixPath(source).parts, (
        f"`plugins.{name}.source` {source!r} escapes the marketplace root, which "
        "`claude plugin validate` reports as a path traversal"
    )
    resolved = (MARKETPLACE_MANIFEST.parent.parent / source).resolve()
    assert resolved == PLUGIN_ROOT.resolve(), (
        f"`plugins.{name}.source` {source!r} resolves to {resolved}, not to the "
        f"plugin root {PLUGIN_ROOT}; the entry would ship some other directory"
    )
    assert (resolved / ".claude-plugin" / "plugin.json").is_file(), (
        f"{resolved} has no `.claude-plugin/plugin.json`, so the entry installs a "
        "plugin with no manifest and none of this repo's components"
    )


def test_marketplace_name_is_a_legal_identifier():
    """`claude plugin validate` fails a name it cannot put in `plugin@marketplace`."""
    name = _marketplace()["name"]
    assert name[0].isalnum() and all(c.isalnum() or c in "._-" for c in name), (
        f"marketplace name {name!r} may only use letters, digits, `.`, `_` and `-`, "
        "starting with a letter or digit"
    )
    assert ".." not in name, f"marketplace name {name!r} contains `..`"


MCP_CONFIG = PLUGIN_ROOT / ".mcp.json"


def _plugin_server_entry() -> dict:
    """The MCP server entry the plugin registers, by the name the skills use."""
    servers = json.loads(MCP_CONFIG.read_text(encoding="utf-8"))["mcpServers"]
    assert "indexed" in servers, (
        f"{MCP_CONFIG} registers {sorted(servers)}; the skills call the "
        "`indexed` server"
    )
    return servers["indexed"]


def test_the_plugin_server_workspace_is_the_client_project():
    """A plugin install must search the user's project, never this repository.

    Without a workspace the server falls through to the nearest `indexed.toml`,
    and the bundle ships this repository's own — the plugin's server started
    from the cache answered "where is the rate limiter" with hits from indexed's
    changelog. `CLAUDE_PROJECT_DIR` is the client's project directory; Claude
    Code substitutes it in a plugin `.mcp.json` env (verified on 2.1.283).
    """
    env = _plugin_server_entry().get("env", {})
    assert env.get("INDEXED_WORKSPACE") == "${CLAUDE_PROJECT_DIR}", (
        f"`.mcp.json` sets no INDEXED_WORKSPACE for the plugin's server (env: "
        f"{env}). Point it at `${{CLAUDE_PROJECT_DIR}}` so the plugin scopes to "
        "the project the client opened, not to the directory this bundle was "
        "installed into."
    )


def test_the_plugin_server_entry_hardcodes_no_paths_or_versions():
    """A committed absolute path or a pinned release is wrong on every other machine."""
    entry = _plugin_server_entry()
    assert entry.get("args"), "the plugin's server entry runs no command arguments"

    strings = [entry.get("command", ""), *entry["args"], *entry.get("env", {}).values()]
    for value in strings:
        assert not str(value).startswith("/"), (
            f"the plugin's server entry carries the absolute path {value!r}; it "
            "cannot exist on the user's machine"
        )
