"""A re-run or removal keeps whatever the user changed in what we installed."""

from __future__ import annotations

import errno
import json
import os
import shlex
import shutil
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from indexed.cli import install as base
from indexed.cli import install_codex, install_opencode
from indexed.cli.installer import plugin

runner = CliRunner()
pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(home)
    for name in (
        "HERMES_HOME",
        "CODEX_HOME",
        "OPENCLAW_STATE_DIR",
        "OPENCODE_CONFIG_DIR",
        "PI_CONFIG_DIR",
        "PI_CODING_AGENT_DIR",
        "XDG_CONFIG_HOME",
        "INDEXED_WORKSPACE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(install_codex, "harvest_hook_hash", lambda *a, **k: None)
    return home


def _run(*args: str) -> str:
    from indexed.cli.app import app

    result = runner.invoke(app, ["install", *args], env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    return result.output


def _load(path: Path) -> Any:
    return json.loads(path.read_text())


def _other(tmp_path: Path) -> str:
    return str(tmp_path / "other")


# --- the user's own keys in our MCP entry ---------------------------------- #
@pytest.mark.parametrize(
    "host, config, key",
    [
        ("droid", ".factory/mcp.json", "mcpServers"),
        ("claude-code", ".claude.json", "mcpServers"),
        ("pi", ".pi/agent/mcp.json", "mcpServers"),
    ],
)
def test_rerun_keeps_the_users_json_keys(
    host: str, config: str, key: str, home: Path, tmp_path: Path
):
    _run(host)
    path = home / config
    data = _load(path)
    data[key]["indexed"] |= {"disabled": True, "timeout": 7}
    path.write_text(json.dumps(data))

    _run(host, "--home", _other(tmp_path))

    entry = _load(path)[key]["indexed"]
    assert entry["disabled"] is True and entry["timeout"] == 7
    assert entry["env"]["HOME"] == _other(tmp_path)


@pytest.mark.parametrize(
    "host, config, env_key",
    [
        ("opencode", ".config/opencode/opencode.json", "environment"),
        ("openclaw", ".openclaw/openclaw.json", "env"),
    ],
)
def test_rerun_keeps_comments_and_keys_in_a_jsonc_entry(
    host: str, config: str, env_key: str, home: Path, tmp_path: Path
):
    _run(host)
    path = home / config
    text = path.read_text().replace(
        '"indexed": {',
        '"indexed": {\n        // mine\n        "timeout": 7,\n'
        '        "enabled": false,',
        1,
    )
    if host == "opencode":
        text = text.replace('"enabled": true', '"other": 1')
    path.write_text(text)

    _run(host, "--home", _other(tmp_path))

    updated = path.read_text()
    assert "// mine" in updated
    assert '"timeout": 7' in updated and '"enabled": false' in updated
    assert '"HOME": ' + json.dumps(_other(tmp_path)) in updated
    assert env_key in updated


def test_rerun_keeps_comments_and_keys_in_a_yaml_entry(home: Path, tmp_path: Path):
    _run("hermes", "--home", str(tmp_path / "first"))
    path = home / ".hermes" / "config.yaml"
    path.write_text(
        path.read_text().replace(
            "    enabled: true\n",
            "    # mine\n    enabled: false\n    timeout: 7\n"
            "    tools:\n      include: [search]\n",
        )
    )

    _run("hermes", "--home", _other(tmp_path))

    text = path.read_text()
    entry = yaml.safe_load(text)["mcp_servers"]["indexed"]
    assert "# mine" in text
    assert entry["enabled"] is False and entry["timeout"] == 7
    assert entry["tools"] == {"include": ["search"]}
    assert entry["env"]["HOME"] == _other(tmp_path)

    _run("hermes", "--remove")
    assert not path.is_file() or "indexed:" not in path.read_text()


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_rerun_edits_a_codex_entry_in_place(eol: str, home: Path, tmp_path: Path):
    config = home / ".codex" / "config.toml"
    config.parent.mkdir()
    foreign = eol.join(['model = "x"', "", "[tui]", "a = 1", ""])
    config.write_bytes(foreign.encode())
    _run("codex", "--home", str(tmp_path / "first"))
    text = config.read_bytes().decode()
    text = text.replace(
        "args = [", "# mine" + eol + "startup_timeout_sec = 30" + eol + "args = ["
    ).replace("HOME = ", "KEEP = 'me' # too" + eol + "HOME = ")
    text += eol.join(
        ["", "[mcp_servers.indexed.tools.search]", "enabled = false # off", ""]
    )
    text += eol.join(["", "[after]", "b = 2", ""])
    text += eol.join(["", "[mcp_servers.indexed.tools.expand]", "enabled = true", ""])
    config.write_bytes(text.encode())

    _run("codex", "--home", _other(tmp_path))

    updated = config.read_bytes().decode()
    assert updated == text.replace(str(tmp_path / "first"), _other(tmp_path))

    _run("codex", "--remove")
    left = config.read_bytes().decode()
    document = tomllib.loads(left)
    assert "mcp_servers" not in document
    assert document["tui"] == {"a": 1} and document["after"] == {"b": 2}


def test_codex_merge_handles_inline_and_multiline_values(tmp_path: Path):
    path = tmp_path / "config.toml"
    text = (
        "[mcp_servers.indexed]\n"
        'command = "/old/indexed"  # pinned\n'
        "args = [\n  'mcp',\n  'run',\n]\n"
        "env = { HOME = '/a' }\n"
        "enabled = false\n"
    )
    entry = tomllib.loads(text)["mcp_servers"]["indexed"]
    entry |= {"command": "/new/indexed", "env": {"HOME": "/b", "X": "1"}}

    updated = install_codex.merge_server_block(text, entry, path)

    assert tomllib.loads(updated)["mcp_servers"]["indexed"] == entry
    assert "# pinned" in updated and "enabled = false" in updated


def test_codex_merge_adds_a_missing_env_table(tmp_path: Path):
    text = '[mcp_servers.indexed]\ncommand = "indexed"\nargs = ["mcp", "run"]\n'
    entry = {"command": "indexed", "args": ["mcp", "run"], "env": {"HOME": "/b"}}

    updated = install_codex.merge_server_block(text, entry, tmp_path / "c.toml")

    assert updated.startswith(text)
    assert tomllib.loads(updated)["mcp_servers"]["indexed"] == entry


# --- files the older installers write ------------------------------------- #
_OLD_FILES = [
    ("claude-code", ".claude/hooks/indexed-suggest-mcp.sh"),
    ("codex", ".codex/indexed/indexed-nudge.sh"),
    ("opencode", ".config/opencode/skills/index-use/SKILL.md"),
    ("opencode", ".config/opencode/plugins/indexed-nudge.js"),
]


@pytest.mark.parametrize("host, name", _OLD_FILES)
def test_an_edited_file_survives_rerun_and_removal(host: str, name: str, home: Path):
    _run(host)
    path = home / name
    edited = path.read_text() + "\n// my edit\n"
    path.write_text(edited)

    assert "skipped (not ours)" in _run(host)
    assert path.read_text() == edited
    assert "skipped (not ours)" in _run(host)
    _run(host, "--remove")
    assert path.read_text() == edited


@pytest.mark.parametrize("host, name", _OLD_FILES)
def test_force_replaces_an_edited_file_keeping_a_backup(
    host: str, name: str, home: Path
):
    _run(host)
    path = home / name
    original = path.read_text()
    edited = original + "\n// my edit\n"
    path.write_text(edited)

    _run(host, "--force")

    assert path.read_text() == original
    assert path.with_name(path.name + ".bak").read_text() == edited


@pytest.mark.parametrize(
    "host, name, registry",
    [
        ("claude-code", _OLD_FILES[0][1], ".claude/settings.json"),
        ("codex", _OLD_FILES[1][1], ".codex/hooks.json"),
    ],
)
def test_an_edited_hook_script_is_not_registered_again(
    host: str, name: str, registry: str, home: Path, monkeypatch: pytest.MonkeyPatch
):
    _run(host)
    (home / name).write_text((home / name).read_text() + "\necho mine\n")
    (home / registry).unlink()
    asked: list[object] = []
    monkeypatch.setattr(
        install_codex, "harvest_hook_hash", lambda *a, **k: asked.append(a)
    )

    _run(host, *(["--approve-hooks"] if host == "codex" else []))

    registered = (home / registry).read_text() if (home / registry).is_file() else ""
    assert Path(name).name not in registered
    assert not [a for a in asked if ":pre_tool_use:" in a[1]]


@pytest.mark.parametrize(
    "host, name, manifest",
    [
        ("claude-code", _OLD_FILES[0][1], ".claude/indexed-install.json"),
        ("codex", _OLD_FILES[1][1], ".codex/indexed-install.json"),
    ],
)
def test_a_released_hook_without_a_hash_is_ours(
    host: str, name: str, manifest: str, home: Path, tmp_path: Path
):
    _run(host, "--home", str(tmp_path / "it's here"))
    record = _load(home / manifest)
    del record["hook_sha256"]
    (home / manifest).write_text(json.dumps(record))

    _run(host, "--home", _other(tmp_path))

    assert str(tmp_path / "other") in (home / name).read_text()


def test_released_digests_match_the_shipped_payloads():
    for payload in (base.HOOK_PAYLOAD, install_codex.HOOK_PAYLOAD):
        assert base.text_digest(base.read_payload(payload)) in base.RELEASED_HOOKS


# --- symlinked configs ----------------------------------------------------- #
@pytest.mark.parametrize(
    "write",
    [
        base.write_text_atomic,
        base.write_text_raw_atomic,
        install_codex.write_text_raw_atomic,
        install_opencode.write_text_raw_atomic,
    ],
)
def test_writing_through_a_link_to_another_filesystem(
    write: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    target = tmp_path / "dotfiles" / "config"
    target.parent.mkdir()
    target.write_text("old")
    link = tmp_path / "config"
    link.symlink_to(target)
    replace = os.replace

    def one_device_per_directory(source: str, destination: Any) -> None:
        if Path(source).parent != Path(destination).parent:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", one_device_per_directory)

    write(link, "new")

    assert link.is_symlink() and target.read_text() == "new"


# --- upgrading a --home install ------------------------------------------- #
def test_session_hook_takes_home_from_the_mcp_entry(home: Path, tmp_path: Path):
    _run("droid", "--home", _other(tmp_path))
    record_path = plugin.manifest_path("droid")
    record = _load(record_path)
    del record["home"]
    record_path.write_text(json.dumps(record))

    _run("droid")

    script = (home / ".factory" / "hooks" / plugin.SCRIPT_NAME).read_text()
    assert shlex.quote(str(base.collections_root(tmp_path / "other"))) in script


# --- approval messages ----------------------------------------------------- #
def test_no_approval_is_claimed_for_a_skipped_openclaw_entry(home: Path):
    path = home / ".openclaw" / "openclaw.json"
    path.parent.mkdir()
    path.write_text('{"plugins": {"entries": {"indexed-nudge": {"enabled": false}}}}\n')

    output = _run("openclaw", "--approve-hooks")

    assert "Approving the indexed session hook" not in output
    assert "allowConversationAccess" in output


# --- codex positional trust ------------------------------------------------ #
@pytest.mark.parametrize("event", ["SessionStart", "PreToolUse"])
def test_codex_removal_warns_when_later_hooks_move(event: str, home: Path):
    _run("codex")
    hooks = home / ".codex" / "hooks.json"
    data = _load(hooks)
    later = {"hooks": [{"type": "command", "command": "mine"}]}
    data["hooks"][event].append(later)
    hooks.write_text(json.dumps(data))
    config = home / ".codex" / "config.toml"
    trust = f'\n[hooks.state."{hooks}:session_start:1:0"]\ntrusted_hash = "sha256:u"\n'
    config.write_text(config.read_text() + trust)

    output = _run("codex", "--remove")

    assert "ask you to approve" in output and event in output
    assert trust.strip() in config.read_text()


def test_codex_removal_is_quiet_when_nothing_moves(home: Path):
    _run("codex")
    assert "ask you to approve" not in _run("codex", "--remove")
