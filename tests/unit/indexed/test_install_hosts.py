"""The host registry and the one installer that drives it.

Three things are being defended here, in this order:

1. **Every descriptor is researched.** Nine hosts, nine citations, one test that
   goes red when a descriptor loses the page that states its path and schema.
2. **The installer behaves the same for all of them.** Dry-run writes nothing,
   a second run is a byte-for-byte no-op, the user's own settings and comments
   survive, and `--remove` takes the indexed entry and nothing else.
3. **The three hosts that shipped first still agree with the registry.** Their
   modules keep their own writers, so the test pins their resolved paths to the
   descriptor — the drift this refactor exists to prevent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli import install as install_module
from indexed.cli import install_codex as codex_module
from indexed.cli import install_opencode as opencode_module
from indexed.cli.installer import formats
from indexed.cli.installer import spec
from indexed.cli.installer import engine

runner = CliRunner()

GENERIC_HOSTS = tuple(
    name for name in spec.names() if name not in ("claude-code", "codex", "opencode")
)
BESPOKE_HOSTS = ("claude-code", "codex", "opencode")

ENV_OVERRIDES = (
    "HERMES_HOME",
    "CODEX_HOME",
    "OPENCLAW_STATE_DIR",
    "OPENCODE_CONFIG_DIR",
    "PI_CONFIG_DIR",
    "PI_CODING_AGENT_DIR",
    "XDG_CONFIG_HOME",
    "APPDATA",
)


def _app() -> Any:
    from indexed.cli.app import app

    return app


def _clean(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@pytest.fixture
def host_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway HOME with every host's own override unset.

    `~` is resolved from `$HOME` by `os.path.expanduser`, and each descriptor
    may also read its own override (`$CODEX_HOME`, `$HERMES_HOME`, …), so both
    have to be moved for a test to be about the descriptor rather than about the
    machine it runs on.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    # Install from a directory with no indexed.toml: the shape tests below
    # assert an entry with no workspace, not one pinned to this repository.
    monkeypatch.chdir(home)
    for name in ENV_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    return home


def _host_file(host: str) -> Path:
    return spec.config_path(spec.get(host))


def _read_entry(host: str) -> Any:
    descriptor = spec.get(host)
    path = _host_file(host)
    if not path.is_file():
        return None
    return formats.entry_of(
        formats.read(descriptor.config_format, path.read_text(encoding="utf-8"), path),
        descriptor.server_key,
    )


@pytest.mark.parametrize("host", spec.names())
def test_foreign_only_removal_reports_skip_without_exposing_credentials(
    host: str, host_home: Path
) -> None:
    descriptor = spec.get(host)
    path = _host_file(host)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = "test-foreign-token"
    if descriptor.config_format == "toml":
        foreign = (
            '[mcp_servers.indexed]\ncommand = "/somebody/else"\nargs = ["serve"]\n'
            f'[mcp_servers.indexed.env]\nAPI_TOKEN = "{token}"\n'
        )
    else:
        entry = {
            "command": "/somebody/else",
            "args": ["serve"],
            "env": {"API_TOKEN": token},
        }
        if descriptor.entry_shape == "opencode-local":
            entry = {
                "type": "local",
                "command": ["/somebody/else", "serve"],
                "environment": {"API_TOKEN": token},
            }
        foreign = formats.fresh(descriptor.config_format, descriptor.server_key, entry)
    path.write_text(foreign, encoding="utf-8")

    conflict = CliRunner(env={"COLUMNS": "48"}).invoke(
        _app(), ["install", host, "--dry-run"]
    )
    assert conflict.exit_code == 1, conflict.output
    assert any(str(path) in line for line in conflict.output.splitlines()), (
        conflict.output
    )
    assert descriptor.server_key_label in conflict.output
    assert "--force" in conflict.output
    assert token not in conflict.output

    for flags in (["--dry-run"], []):
        removal = runner.invoke(_app(), ["install", host, "--remove", *flags])
        assert removal.exit_code == 0, removal.output
        output = _clean(removal.output)
        assert (
            descriptor.title in output and "skipped" in output and str(path) in output
        )
        assert "Removed indexed" not in output
        assert token not in output

    assert path.read_text(encoding="utf-8") == foreign
    assert not path.with_name(path.name + ".bak").exists()


@pytest.mark.parametrize("host", spec.names())
def test_preview_names_host_config_path_and_planned_action(host: str, host_home: Path):
    result = CliRunner(env={"COLUMNS": "48"}).invoke(
        _app(), ["install", host, "--dry-run"]
    )

    assert result.exit_code == 0, result.output
    output = _clean(result.output)
    assert spec.get(host).title in output
    assert any(
        "would create" in line and str(_host_file(host)) in line
        for line in output.splitlines()
    )
    config_lines = [line for line in output.splitlines() if "Config  " in line]
    assert sum(str(_host_file(host)) in line for line in config_lines) == 1
    assert "HOME  " not in output and "INDEXED_WORKSPACE  " not in output
    assert not _host_file(host).exists()


@pytest.mark.parametrize("host", spec.names())
def test_preview_prints_only_explicit_mcp_scope(
    host: str, host_home: Path, monkeypatch
):
    collection_home = host_home / "collections[archive]"
    workspace = host_home / "repo[scope]"
    monkeypatch.setenv("INDEXED_UNRELATED_TOKEN", "test-token-is-hidden")
    result = CliRunner(env={"COLUMNS": "48"}).invoke(
        _app(),
        [
            "install",
            host,
            "--dry-run",
            "--home",
            str(collection_home),
            "--workspace",
            str(workspace),
        ],
    )

    assert result.exit_code == 0, result.output
    assert _clean(result.output).splitlines().count(f"HOME  {collection_home}") == 1
    assert (
        _clean(result.output).splitlines().count(f"INDEXED_WORKSPACE  {workspace}") == 1
    )
    assert "test-token-is-hidden" not in result.output
    assert not _host_file(host).exists()


def test_preview_quotes_the_server_command(
    host_home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        install_module,
        "resolve_cli_command",
        lambda: ["/opt/my tools/indexed", "mcp", "run"],
    )

    result = runner.invoke(_app(), ["install", "claude-code", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "'/opt/my tools/indexed' mcp run" in _clean(result.output)


def _seed(host: str) -> str:
    """A config the user already had: another server, a setting, and a comment.

    The comment is the interesting part — a TOML/JSONC/YAML file that comes back
    re-serialised has lost it, and that is exactly what this installer must not
    do.
    """
    descriptor = spec.get(host)
    path = _host_file(host)
    path.parent.mkdir(parents=True, exist_ok=True)
    if descriptor.config_format == "json":
        text = (
            json.dumps(
                {
                    "unrelated": {"keep": True},
                    "mcpServers": {"other": {"command": "keep-me", "args": []}},
                },
                indent=2,
            )
            + "\n"
        )
    elif descriptor.config_format == "jsonc":
        # The shape openclaw users actually have: comments and a trailing comma.
        text = (
            "{\n"
            "  // keep me: a note the user wrote\n"
            '  "unrelated": {"keep": true},\n'
            '  "mcp": {"servers": {"other": {"command": "keep-me"}}},\n'
            "}\n"
        )
    elif descriptor.config_format == "yaml":
        text = (
            "# keep me: a note the user wrote\n"
            "unrelated:\n"
            "  keep: true\n"
            "mcp_servers:\n"
            "  other:\n"
            '    command: "keep-me"\n'
        )
    else:  # pragma: no cover - no generic host is TOML
        raise AssertionError(f"{host} has no seed")
    path.write_text(text, encoding="utf-8")
    return text


def _assert_untouched(host: str, before: str) -> None:
    """Everything the seed held is still there; only our entry was added."""
    descriptor = spec.get(host)
    path = _host_file(host)
    text = path.read_text(encoding="utf-8")
    document = formats.read(descriptor.config_format, text, path)
    seeded = formats.read(descriptor.config_format, before, path)
    # Compare the seed with the file minus our entry: identical means nothing
    # else moved, whatever the format does with whitespace.
    stripped = formats.remove(
        descriptor.config_format, text, descriptor.server_key, path
    )
    document = formats.read(descriptor.config_format, stripped, path)
    # The session nudge lives in the same file for these two hosts.
    for added in {"hermes": "hooks", "openclaw": "plugins"}.get(host, "").split():
        document.pop(added, None)
    assert document == seeded
    if "// keep me" in before:
        assert "// keep me" in text
    if "# keep me" in before:
        assert "# keep me" in text
    assert document is not None


# --------------------------------------------------------------------------- #
# 1. The registry is researched
# --------------------------------------------------------------------------- #
class TestRegistry:
    def test_registers_exactly_the_nine_supported_hosts(self):
        assert spec.names() == (
            "claude-code",
            "codex",
            "opencode",
            "claude-desktop",
            "hermes",
            "openclaw",
            "droid",
            "omp",
            "pi",
        )

    @pytest.mark.parametrize("host", spec.names())
    def test_descriptor_names_a_source_for_its_path_and_schema(self, host: str):
        """The guard against a descriptor nobody researched.

        A wrong config path silently writes a file the host never reads, which
        is worse than a missing command — so every descriptor has to carry the
        page (or the shipped file) that states both the path and the schema.
        """
        descriptor = spec.get(host)
        assert descriptor.docs.strip(), f"{host} has no citation"
        assert descriptor.docs.startswith(("http://", "https://", "shipped:")), (
            f"{host} cites something that is not a source: {descriptor.docs}"
        )
        assert len(descriptor.docs) > 20, f"{host}'s citation is too vague to check"

    @pytest.mark.parametrize("host", spec.names())
    def test_descriptor_is_complete(self, host: str):
        descriptor = spec.get(host)
        assert descriptor.name == host
        assert descriptor.title.strip()
        assert descriptor.config_paths
        assert all(template.strip() for template in descriptor.config_paths)
        assert descriptor.config_format in spec.FORMATS
        assert descriptor.server_key[-1] == "indexed"
        assert descriptor.entry_shape in spec.SHAPES

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_generic_hosts_use_a_format_the_engine_can_write(self, host: str):
        assert spec.get(host).config_format in formats.SUPPORTED

    def test_specs_are_immutable_data(self):
        descriptor = spec.get("codex")
        with pytest.raises(Exception):  # FrozenInstanceError, via dataclasses
            descriptor.config_paths = ("/somewhere/else",)  # type: ignore[misc]


class TestPathTemplates:
    def test_defaults_expand_when_the_variable_is_unset(self):
        assert spec.expand_path("${CODEX_HOME:-~/.codex}/config.toml", {}) == (
            Path.home() / ".codex" / "config.toml"
        )

    def test_a_set_variable_wins(self):
        assert spec.expand_path(
            "${CODEX_HOME:-~/.codex}/config.toml", {"CODEX_HOME": "/x"}
        ) == Path("/x/config.toml")

    def test_nested_defaults_expand_innermost_first(self):
        template = "${OPENCODE_CONFIG_DIR:-${XDG_CONFIG_HOME:-~/.config}/opencode}/opencode.json"
        assert spec.expand_path(template, {}) == (
            Path.home() / ".config" / "opencode" / "opencode.json"
        )
        assert spec.expand_path(template, {"XDG_CONFIG_HOME": "/xdg"}) == Path(
            "/xdg/opencode/opencode.json"
        )
        assert spec.expand_path(template, {"OPENCODE_CONFIG_DIR": "/oc"}) == Path(
            "/oc/opencode.json"
        )

    def test_a_lone_dollar_is_left_alone(self):
        """`$NAME` is a reference (an unset one expands to nothing, like a
        shell); a `$` with nothing behind it is just a character."""
        assert spec.expand_path("/a$", {}) == Path("/a$")
        assert spec.expand_path("/a${UNSET:-$}", {}) == Path("/a$")


# --------------------------------------------------------------------------- #
# 2. The installer: one lifecycle for every generic host
# --------------------------------------------------------------------------- #
class TestGenericInstall:
    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_dry_run_writes_nothing(self, host: str, host_home: Path):
        result = runner.invoke(_app(), ["install", host, "--dry-run"])

        output = _clean(result.output)
        assert result.exit_code == 0, output
        assert "nothing was written" in output
        assert spec.get(host).server_key_label in output
        assert not [path for path in host_home.rglob("*") if path.is_file()]

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_writes_a_valid_entry_under_the_hosts_own_key(
        self, host: str, host_home: Path
    ):
        result = runner.invoke(_app(), ["install", host])
        assert result.exit_code == 0, _clean(result.output)

        path = _host_file(host)
        assert path.is_file()
        # The file the host will read is still parseable …
        formats.read(
            spec.get(host).config_format, path.read_text(encoding="utf-8"), path
        )
        # … and our entry is where the descriptor says it is.
        entry = _read_entry(host)
        assert isinstance(entry, dict)
        assert entry["command"].endswith("indexed")
        assert entry["args"] == ["mcp", "run"]

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_second_run_is_a_no_op(self, host: str, host_home: Path):
        assert runner.invoke(_app(), ["install", host]).exit_code == 0
        path = _host_file(host)
        first = path.read_bytes()

        second = runner.invoke(_app(), ["install", host])

        assert second.exit_code == 0
        assert path.read_bytes() == first
        assert "Config  unchanged" in _clean(second.output)

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_preserves_the_users_own_settings(self, host: str, host_home: Path):
        before = _seed(host)

        result = runner.invoke(_app(), ["install", host])

        assert result.exit_code == 0, _clean(result.output)
        _assert_untouched(host, before)
        assert _read_entry(host) is not None

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_remove_takes_only_the_indexed_entry(self, host: str, host_home: Path):
        before = _seed(host)
        assert runner.invoke(_app(), ["install", host]).exit_code == 0

        result = runner.invoke(_app(), ["install", host, "--remove"])

        assert result.exit_code == 0, _clean(result.output)
        assert _read_entry(host) is None
        path = _host_file(host)
        assert path.is_file(), "a file holding other settings must not be deleted"
        document = formats.read(
            spec.get(host).config_format, path.read_text(encoding="utf-8"), path
        )
        seeded = formats.read(spec.get(host).config_format, before, path)
        assert document == seeded

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_remove_deletes_a_file_it_created(self, host: str, host_home: Path):
        assert runner.invoke(_app(), ["install", host]).exit_code == 0
        assert _host_file(host).is_file()

        assert runner.invoke(_app(), ["install", host, "--remove"]).exit_code == 0

        assert not _host_file(host).exists()

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_remove_on_a_fresh_home_says_nothing_to_remove(
        self, host: str, host_home: Path
    ):
        result = runner.invoke(_app(), ["install", host, "--remove"])

        assert result.exit_code == 0
        assert "nothing to remove" in _clean(result.output)

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_refuses_to_replace_someone_elses_entry(self, host: str, host_home: Path):
        descriptor = spec.get(host)
        path = _host_file(host)
        path.parent.mkdir(parents=True, exist_ok=True)
        foreign = formats.fresh(
            descriptor.config_format,
            descriptor.server_key,
            {"command": "/usr/local/bin/somebody-elses-indexed", "args": ["serve"]},
        )
        path.write_text(foreign, encoding="utf-8")

        result = runner.invoke(_app(), ["install", host])

        assert result.exit_code == 1
        assert "--force" in _clean(result.output)
        assert path.read_text(encoding="utf-8") == foreign

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_force_replaces_it_and_keeps_a_backup(self, host: str, host_home: Path):
        descriptor = spec.get(host)
        path = _host_file(host)
        path.parent.mkdir(parents=True, exist_ok=True)
        foreign = formats.fresh(
            descriptor.config_format,
            descriptor.server_key,
            {"command": "/usr/local/bin/somebody-elses-indexed", "args": ["serve"]},
        )
        path.write_text(foreign, encoding="utf-8")

        result = runner.invoke(_app(), ["install", host, "--force"])

        assert result.exit_code == 0, _clean(result.output)
        assert _read_entry(host)["args"] == ["mcp", "run"]
        assert path.with_name(path.name + ".bak").read_text(encoding="utf-8") == foreign

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_home_override_rides_in_the_server_environment(
        self, host: str, host_home: Path
    ):
        override = host_home / "elsewhere"

        result = runner.invoke(_app(), ["install", host, "--home", str(override)])

        assert result.exit_code == 0, _clean(result.output)
        entry = _read_entry(host)
        env = entry.get("env") or entry.get("environment")
        assert env == {"HOME": str(override.resolve())}

    @pytest.mark.parametrize("host", GENERIC_HOSTS)
    def test_an_unreadable_config_is_left_alone(self, host: str, host_home: Path):
        descriptor = spec.get(host)
        path = _host_file(host)
        path.parent.mkdir(parents=True, exist_ok=True)
        broken = "{not json" if descriptor.config_format != "yaml" else "key: [unclosed"
        path.write_text(broken, encoding="utf-8")

        result = runner.invoke(_app(), ["install", host])

        assert result.exit_code == 1
        assert path.read_text(encoding="utf-8") == broken


class TestServerEntryShapes:
    """One entry builder, each host's spelling — the whole point of the registry."""

    COMMAND = ["/usr/bin/indexed", "mcp", "run"]

    def _build(self, host: str, home: Path | None = None) -> dict[str, Any]:
        return engine.build_server_entry(spec.get(host), self.COMMAND, home)

    def test_claude_desktop_matches_the_documented_shape(self):
        assert self._build("claude-desktop") == {
            "command": "/usr/bin/indexed",
            "args": ["mcp", "run"],
        }

    def test_droid_is_typed_stdio(self):
        assert self._build("droid") == {
            "type": "stdio",
            "command": "/usr/bin/indexed",
            "args": ["mcp", "run"],
        }

    def test_hermes_is_enabled_by_default(self):
        assert self._build("hermes") == {
            "command": "/usr/bin/indexed",
            "args": ["mcp", "run"],
            "enabled": True,
        }

    def test_openclaw_uses_the_transport_field(self):
        assert self._build("openclaw") == {
            "transport": "stdio",
            "command": "/usr/bin/indexed",
            "args": ["mcp", "run"],
        }

    def test_pi_omits_type(self):
        assert self._build("pi") == {
            "command": "/usr/bin/indexed",
            "args": ["mcp", "run"],
            "exposure": "direct",
        }

    def test_omp_is_typed_stdio(self):
        assert self._build("omp")["type"] == "stdio"

    def test_home_override_reaches_every_shape(self, tmp_path: Path):
        for host in GENERIC_HOSTS:
            entry = self._build(host, tmp_path)
            assert (entry.get("env") or entry.get("environment")) == {
                "HOME": str(tmp_path)
            }


class TestCommandSurface:
    def test_install_lists_exactly_nine_targets(self):
        registered = {
            command.name for command in install_module.app.registered_commands
        }
        assert len(registered) == 9
        assert registered == set(spec.names())

    def test_help_lists_all_nine(self):
        result = runner.invoke(_app(), ["install", "--help"])

        output = _clean(result.output)
        assert result.exit_code == 0
        for host in spec.names():
            assert host in output

    def test_every_command_help_cites_its_source(self):
        for host in GENERIC_HOSTS:
            result = runner.invoke(_app(), ["install", host, "--help"])
            output = "".join(_clean(result.output).split())
            assert result.exit_code == 0, output
            assert "".join(spec.get(host).docs.split()) in output

    def test_the_top_level_help_points_to_host_list(self):
        result = runner.invoke(_app(), ["--help"])
        output = _clean(result.output)
        assert "install --help" in output


# --------------------------------------------------------------------------- #
# 3. The three hosts that shipped first still agree with the registry
# --------------------------------------------------------------------------- #
class TestExistingHostsAgreeWithTheRegistry:
    """Their writers are host-specific; their paths are not.

    Each of these modules used to hard-code its own path. Now the path comes
    from the descriptor, and these assertions are what keep that true — a
    descriptor edited without the host in mind goes red here.
    """

    def test_claude_code(self, host_home: Path, monkeypatch: pytest.MonkeyPatch):
        assert install_module.claude_config_path() == _host_file("claude-code")
        assert install_module.claude_config_path() == host_home / ".claude.json"
        assert spec.get("claude-code").server_key == ("mcpServers", "indexed")
        assert install_module.claude_dir() == host_home / ".claude"

    def test_codex_honours_its_own_home_override(
        self, host_home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("CODEX_HOME", str(host_home / "codex-home"))
        assert (
            codex_module.codex_config_path() == host_home / "codex-home" / "config.toml"
        )
        assert codex_module.codex_dir() == host_home / "codex-home"
        assert spec.get("codex").server_key == ("mcp_servers", "indexed")

    def test_opencode_prefers_json_and_accepts_jsonc(
        self, host_home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(host_home / "oc"))
        directory = host_home / "oc"
        assert opencode_module.opencode_config_path() == directory / "opencode.json"
        (directory / "opencode.jsonc").parent.mkdir(parents=True, exist_ok=True)
        (directory / "opencode.jsonc").write_text("{}\n", encoding="utf-8")
        assert opencode_module.opencode_config_path() == directory / "opencode.jsonc"
        assert opencode_module.opencode_config_dir() == directory
        assert spec.get("opencode").server_key == ("mcp", "indexed")

    def test_opencode_still_writes_the_flat_key(
        self, host_home: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Public opencode 1.x only understands `mcp.indexed` (not `.servers`).

        The descriptor records that placement; this checks the file the command
        actually writes still agrees with it.
        """
        monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(host_home / "oc"))

        assert runner.invoke(_app(), ["install", "opencode"]).exit_code == 0

        path = host_home / "oc" / "opencode.json"
        assert json.loads(path.read_text())["mcp"]["indexed"]["type"] == "local"


class TestWorkspaceEnvironment:
    """`indexed install <host>` must leave the server able to answer without roots.

    The entry carries INDEXED_WORKSPACE: the repository the install was run from,
    or --workspace. A directory with no definition writes no workspace at all —
    an install from $HOME must not pin every later session to a guess.
    """

    def _repo(self, root: Path) -> Path:
        repo = root / "repo"
        repo.mkdir(parents=True)
        (repo / "indexed.toml").write_text(
            'version = 1\n\n[collections]\nuse = ["docs"]\n', encoding="utf-8"
        )
        return repo

    def test_installing_from_a_repository_writes_its_workspace(
        self, host_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = self._repo(tmp_path)
        monkeypatch.chdir(repo)

        result = runner.invoke(_app(), ["install", "hermes"])

        assert result.exit_code == 0, _clean(result.output)
        entry = _read_entry("hermes")
        assert entry["env"]["INDEXED_WORKSPACE"] == str(repo.resolve())
        assert "Workspace" in _clean(result.output)

    def test_the_workspace_flag_wins_over_the_working_directory(
        self, host_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = self._repo(tmp_path / "one")
        second = self._repo(tmp_path / "two")
        monkeypatch.chdir(first)

        result = runner.invoke(
            _app(), ["install", "hermes", "--workspace", str(second)]
        )

        assert result.exit_code == 0, _clean(result.output)
        assert _read_entry("hermes")["env"]["INDEXED_WORKSPACE"] == str(
            second.resolve()
        )

    def test_an_install_without_a_definition_writes_no_workspace(
        self, host_home: Path
    ) -> None:
        """host_home has no indexed.toml above it; keep the entry env-free."""
        result = runner.invoke(_app(), ["install", "hermes"])

        assert result.exit_code == 0, _clean(result.output)
        entry = _read_entry("hermes")
        assert "INDEXED_WORKSPACE" not in (entry.get("env") or {})

    def test_a_reinstall_updates_only_the_workspace(
        self, host_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = self._repo(tmp_path / "one")
        second = self._repo(tmp_path / "two")
        monkeypatch.chdir(first)
        assert runner.invoke(_app(), ["install", "hermes"]).exit_code == 0

        moved = runner.invoke(_app(), ["install", "hermes", "--workspace", str(second)])

        # Ours by command: moving the scope is an update, not a foreign entry.
        assert moved.exit_code == 0, _clean(moved.output)
        assert _read_entry("hermes")["env"]["INDEXED_WORKSPACE"] == str(
            second.resolve()
        )
