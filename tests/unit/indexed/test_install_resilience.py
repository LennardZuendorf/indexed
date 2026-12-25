"""One broken host never stops the others, and a re-run keeps the user's edits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.cli import install as base
from indexed.cli.installer import plugin

from .test_install_plugin import _run, home, runner  # noqa: F401

# One per writer family: generic, claude-code, codex, opencode.
_CONFIGS = [
    ("droid", ".factory/mcp.json"),
    ("claude-code", ".claude.json"),
    ("claude-code", ".claude/settings.json"),
    ("claude-code", ".claude/indexed-plugin.json"),
    ("codex", ".codex/config.toml"),
    ("codex", ".codex/hooks.json"),
    ("opencode", ".config/opencode/opencode.json"),
]


def _break(path: Path, how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if how == "directory":
        path.mkdir()
    elif how == "encoding":
        path.write_bytes(b"\xff\xfe\x00")
    elif how == "parse":
        path.write_text("{[ not valid", encoding="utf-8")
    else:
        # Root ignores mode bits, so the refusal is faked.
        path.write_text("{}", encoding="utf-8")
        real = Path.open

        def deny(self: Path, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "Permission denied", str(self))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny)


@pytest.mark.parametrize("flags", [(), ("--remove",), ("--dry-run",)])
@pytest.mark.parametrize("how", ["directory", "encoding", "parse", "permission"])
@pytest.mark.parametrize(("host", "name"), _CONFIGS)
@pytest.mark.parametrize("bare", [True, False])
def test_a_broken_config_fails_only_its_host(
    bare: bool,
    host: str,
    name: str,
    how: str,
    flags: tuple[str, ...],
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
):
    from indexed.cli.app import app

    (home / ".pi/agent").mkdir(parents=True)
    if "--remove" in flags:
        _run("pi")
    _break(home / name, how, monkeypatch)

    args = ["install", *([] if bare else [host]), *flags]
    result = runner.invoke(app, args)

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output
    assert Path(name).name in "".join(result.output.splitlines())
    assert "Reason" in result.output or "denied" in result.output.lower()
    if bare:
        assert "Not completed:" in result.output
        if not flags:
            assert (home / ".pi/agent/mcp.json").is_file()


@pytest.mark.parametrize(
    ("host", "config"),
    [("claude-code", ".claude.json"), ("droid", ".factory/mcp.json")],
)
def test_the_nudge_follows_the_entrys_home(
    host: str,
    config: str,
    home: Path,  # noqa: F811
    tmp_path: Path,
):
    first, second = tmp_path / "a", tmp_path / "b"
    _run(host, "--home", str(first))
    path = home / config
    path.write_text(
        path.read_text("utf-8").replace(str(first), str(second)), encoding="utf-8"
    )

    _run(host)

    script = plugin._script_path(host)
    assert script is not None
    assert str(base.collections_root(second)) in script.read_text("utf-8")


_PRE = [("claude-code", ".claude/settings.json"), ("codex", ".codex/hooks.json")]
_THEIRS = {"type": "command", "command": "/mine.sh"}


def _edit_group(path: Path) -> str:
    document = json.loads(path.read_text("utf-8"))
    group = document["hooks"]["PreToolUse"][0]
    group["hooks"][0]["timeout"] = 99
    group["note"] = "mine"
    group["hooks"].insert(0, _THEIRS)
    text = "// my settings\n" + base.dump_config(document)
    path.write_text(text, encoding="utf-8")
    return text


@pytest.mark.parametrize(("host", "name"), _PRE)
def test_a_rerun_keeps_the_users_pre_tool_use_group(
    host: str,
    name: str,
    home: Path,  # noqa: F811
):
    _run(host)
    path = home / name
    edited = _edit_group(path)

    _run(host)
    assert path.read_text("utf-8") == edited

    _run(host, "--remove")
    left = path.read_text("utf-8")
    assert "// my settings" in left
    assert "indexed-" not in left
    assert "/mine.sh" in left


@pytest.mark.parametrize(("host", "name"), _PRE)
def test_force_rebuilds_the_pre_tool_use_group(
    host: str,
    name: str,
    home: Path,  # noqa: F811
):
    _run(host)
    path = home / name
    _edit_group(path)

    _run(host, "--force")

    text = path.read_text("utf-8")
    assert "// my settings" in text and "/mine.sh" in text
    assert '"timeout": 99' not in text
    assert (
        text.count("indexed-suggest" if host == "claude-code" else "indexed-nudge") == 1
    )


@pytest.mark.parametrize(
    ("host", "name", "document"),
    [
        ("claude-code", ".claude.json", {"mcpServers": ["mine"]}),
        ("claude-code", ".claude/settings.json", {"hooks": ["mine"]}),
        ("claude-code", ".claude/settings.json", {"hooks": {"PreToolUse": "mine"}}),
        ("codex", ".codex/hooks.json", {"hooks": {"PreToolUse": {"a": "mine"}}}),
        (
            "hermes",
            ".hermes/shell-hooks-allowlist.json",
            {"approvals": {"mine": True}},
        ),
    ],
)
def test_an_unexpected_shape_is_refused_not_replaced(
    host: str,
    name: str,
    document: dict,
    home: Path,  # noqa: F811
):
    from indexed.cli.app import app

    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    flags = ["--approve-hooks"] if host == "hermes" else []

    result = runner.invoke(app, ["install", host, *flags])

    assert result.exit_code == 1, result.output
    assert json.loads(path.read_text("utf-8")) == document


def test_reapproving_keeps_a_disabled_codex_hook_disabled(tmp_path: Path):
    from indexed.cli import install_codex

    path = tmp_path / "config.toml"
    text = '[hooks.state."k"]\nenabled = false # off\ntrusted_hash = "sha256:old"\n'

    updated = install_codex.merge_trust_block(text, "k", "sha256:new", path)

    assert updated == text.replace("old", "new")


@pytest.mark.parametrize(
    ("host", "name", "document"),
    [
        ("droid", ".factory/mcp.json", {"mcpServers": ["mine"]}),
        ("pi", ".pi/agent/mcp.json", {"mcpServers": "mine"}),
        ("openclaw", ".openclaw/openclaw.json", {"mcp": {"servers": "mine"}}),
    ],
)
def test_a_generic_writer_refuses_an_unexpected_container(
    host: str,
    name: str,
    document: dict,
    home: Path,  # noqa: F811
):
    test_an_unexpected_shape_is_refused_not_replaced(host, name, document, home)


@pytest.mark.parametrize("flags", [[], ["--home", "elsewhere"]])
def test_a_users_odd_env_value_is_kept(
    flags: list[str],
    home: Path,  # noqa: F811
):
    _run("droid")
    path = home / ".factory/mcp.json"
    document = json.loads(path.read_text("utf-8"))
    document["mcpServers"]["indexed"]["env"] = "mine"
    path.write_text(json.dumps(document), encoding="utf-8")

    _run("droid", *flags)

    kept = json.loads(path.read_text("utf-8"))["mcpServers"]["indexed"]["env"]
    assert kept == "mine"
