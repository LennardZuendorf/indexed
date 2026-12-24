"""The skills and session nudge each host gets, and the bare `indexed install`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from indexed.cli import install as base
from indexed.cli import install_codex
from indexed.cli.installer import formats, plugin, spec

runner = CliRunner()

SKILLS = ("index-use", "index-create", "index-update")
HOSTS_WITH_PLUGIN = tuple(h for h in spec.names() if h != "claude-desktop")
ENV_OVERRIDES = (
    "HERMES_HOME",
    "CODEX_HOME",
    "OPENCLAW_STATE_DIR",
    "OPENCODE_CONFIG_DIR",
    "PI_CONFIG_DIR",
    "PI_CODING_AGENT_DIR",
    "XDG_CONFIG_HOME",
    "APPDATA",
    "INDEXED_WORKSPACE",
    "INDEXED_COLLECTIONS_HOME",
    "CLAUDE_PROJECT_DIR",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway HOME on a machine with no agent programs at all."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(home)
    for name in ENV_OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)
    monkeypatch.setattr(install_codex, "harvest_hook_hash", lambda *a, **k: None)
    return home


def _run(*args: str) -> Any:
    from indexed.cli.app import app

    result = runner.invoke(app, ["install", *args])
    assert result.exit_code == 0, result.output
    return result


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and not p.name.endswith(".bak")
    }


def _skill_dir(host: str) -> Path:
    return plugin.PLUGINS[host].base() / "skills"


@pytest.mark.parametrize("host", HOSTS_WITH_PLUGIN)
def test_lifecycle_in_an_empty_home(host: str, home: Path):
    _run(host)
    for name in SKILLS:
        assert (_skill_dir(host) / name / "SKILL.md").is_file(), name
    first = _files(home)

    _run(host)
    assert _files(home) == first, "a second run must change nothing"

    _run(host, "--remove")
    assert _files(home) == {}, "removal leaves only .bak copies"


@pytest.mark.parametrize("host", HOSTS_WITH_PLUGIN)
def test_dry_run_writes_nothing(host: str, home: Path):
    output = _run(host, "--dry-run").output
    assert "would create" in output
    assert _files(home) == {}


@pytest.mark.parametrize("host", HOSTS_WITH_PLUGIN)
def test_an_edited_skill_is_kept(host: str, home: Path):
    _run(host)
    skill = _skill_dir(host) / "index-create" / "SKILL.md"
    skill.write_text("my own notes\n", encoding="utf-8")

    assert "skipped" in _run(host).output
    assert skill.read_text(encoding="utf-8") == "my own notes\n"
    _run(host, "--remove")
    assert skill.read_text(encoding="utf-8") == "my own notes\n"


def test_force_replaces_a_foreign_skill_and_backs_it_up(home: Path):
    skill = home / ".factory/skills/index-use/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("mine\n", encoding="utf-8")

    _run("droid", "--force")

    assert "index-use" in skill.read_text(encoding="utf-8")
    assert skill.with_name("SKILL.md.bak").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize(
    ("host", "settings"),
    [
        ("claude-code", ".claude/settings.json"),
        ("codex", ".codex/hooks.json"),
        ("droid", ".factory/settings.json"),
    ],
)
def test_session_hook_keeps_the_users_hooks(host: str, settings: str, home: Path):
    theirs = {"hooks": [{"type": "command", "command": "mine.sh"}]}
    seed = {"theme": "dark", "hooks": {"SessionStart": [theirs]}}
    path = home / settings
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")

    _run(host)
    document = json.loads(path.read_text(encoding="utf-8"))
    groups = document["hooks"]["SessionStart"]
    assert document["theme"] == "dark"
    assert groups[0] == theirs and len(groups) == 2
    assert groups[1]["matcher"] == plugin.SESSION_MATCHER
    # The backup holds the file as the user had it, not an intermediate write.
    backup = path.with_name(path.name + ".bak")
    assert json.loads(backup.read_text(encoding="utf-8")) == seed

    _run(host, "--remove")
    assert json.loads(path.read_text(encoding="utf-8")) == seed


def test_droid_uses_hooks_json_when_it_already_hides_settings(home: Path):
    hooks = home / ".factory/hooks.json"
    hooks.parent.mkdir(parents=True)
    theirs = {"hooks": [{"type": "command", "command": "mine.sh"}]}
    hooks.write_text(json.dumps({"SessionStart": [theirs]}), encoding="utf-8")

    _run("droid")

    assert len(json.loads(hooks.read_text(encoding="utf-8"))["SessionStart"]) == 2
    assert not (home / ".factory/settings.json").exists()


def test_codex_trusts_and_untrusts_the_session_hook(home: Path, monkeypatch):
    digest = "sha256:" + "cd" * 32
    monkeypatch.setattr(install_codex, "harvest_hook_hash", lambda *a, **k: digest)
    config = home / ".codex/config.toml"

    _run("codex", "--approve-hooks")
    assert "session_start:0:0" in config.read_text(encoding="utf-8")

    _run("codex", "--remove")
    assert not config.exists() or "hooks.state" not in config.read_text("utf-8")


HERMES_SEEDS = {
    "no hooks": "# mine\nmodel: x\n",
    "empty hooks": "# mine\nhooks: {}\nmodel: x\n",
    "other event": "hooks:\n  on_session_end:\n    - command: theirs\nmodel: x\n",
    "same event": "hooks:\n  pre_llm_call:\n    - command: theirs  # keep\nmodel: x\n",
    "flush list": "hooks:\n  pre_llm_call:\n  - command: theirs\nmodel: x\n",
}


@pytest.mark.parametrize("seed", HERMES_SEEDS.values(), ids=HERMES_SEEDS.keys())
def test_hermes_yaml_round_trips_byte_for_byte(seed: str, tmp_path: Path):
    path = tmp_path / "config.yaml"
    added = plugin.yaml_hook(seed, "/x/hook.sh", path, remove=False)

    commands = [h["command"] for h in yaml.safe_load(added)["hooks"]["pre_llm_call"]]
    assert commands[-1] == "/x/hook.sh"
    assert plugin.yaml_hook(added, "/x/hook.sh", path, remove=False) == added
    assert (
        plugin.yaml_hook(
            added, "/x/hook.sh", path, remove=True, keep_empty="hooks: {}" in seed
        )
        == seed
    )


def test_hermes_refuses_a_hook_list_it_cannot_edit(tmp_path: Path):
    with pytest.raises(formats.FormatError):
        plugin.yaml_hook(
            "hooks:\n  pre_llm_call: [{command: a}]\n",
            "/x/hook.sh",
            tmp_path / "config.yaml",
            remove=False,
        )


def test_hermes_keeps_other_approvals(home: Path):
    allow = home / ".hermes/shell-hooks-allowlist.json"
    allow.parent.mkdir(parents=True)
    theirs = {"approvals": [{"event": "pre_llm_call", "command": "theirs"}]}
    allow.write_text(base.dump_config(theirs), encoding="utf-8")

    _run("hermes", "--approve-hooks")
    assert len(json.loads(allow.read_text("utf-8"))["approvals"]) == 2
    _run("hermes", "--remove")
    assert json.loads(allow.read_text("utf-8")) == theirs


def test_openclaw_leaves_a_users_plugin_entry_alone(home: Path):
    config = home / ".openclaw/openclaw.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        '{"plugins": {"entries": {"indexed-nudge": {"enabled": false}}}}',
        encoding="utf-8",
    )

    _run("openclaw")
    _run("openclaw", "--remove")

    entries = json.loads(config.read_text("utf-8"))["plugins"]["entries"]
    assert entries == {"indexed-nudge": {"enabled": False}}


def test_bare_install_covers_every_detected_agent_and_only_those(home: Path):
    (home / ".factory").mkdir()
    (home / ".pi").mkdir()

    output = _run().output

    assert "Detected: Droid (Factory), pi" in output
    assert (home / ".factory/mcp.json").is_file()
    assert (home / ".pi/agent/mcp.json").is_file()
    assert not (home / ".codex").exists()

    _run("--remove")
    assert _files(home) == {}


def test_bare_install_reports_a_failed_host_and_continues(home: Path):
    (home / ".factory").mkdir()
    (home / ".pi").mkdir()
    (home / ".factory/mcp.json").write_text("not json", encoding="utf-8")

    from indexed.cli.app import app

    result = runner.invoke(app, ["install"])

    assert result.exit_code == 1
    assert "Not completed: Droid" in result.output
    assert (home / ".pi/agent/mcp.json").is_file()


def test_bare_install_with_no_agent_says_how_to_name_one(home: Path):
    from indexed.cli.app import app

    result = runner.invoke(app, ["install"])

    assert result.exit_code == 1
    assert "No supported agent" in result.output


def test_options_before_a_host_name_are_refused(home: Path):
    from indexed.cli.app import app

    result = runner.invoke(app, ["install", "--remove", "droid"])

    assert result.exit_code == 2


@pytest.mark.parametrize("host", spec.names())
def test_detection_by_program(host: str, home: Path, monkeypatch):
    binaries = plugin.PLUGINS[host].binaries
    if not binaries:
        assert not plugin.detected(host)
        return
    monkeypatch.setattr(plugin.shutil, "which", lambda name: "/bin/" + name)
    assert plugin.detected(host)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("host", ("claude-code", "hermes"))
def test_session_script_speaks_only_when_something_is_indexed(
    host: str, home: Path, tmp_path: Path
):
    script = tmp_path / "hook.sh"
    project = home / "project"
    project.mkdir()
    (project / "indexed.toml").write_text("version = 1\n", encoding="utf-8")
    script.write_text(plugin.session_script(host, None), encoding="utf-8")

    def run(payload: str) -> str:
        return subprocess.run(
            ["bash", str(script)],
            input=payload,
            capture_output=True,
            text=True,
            check=True,
            cwd=project,
            env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        ).stdout

    first_turn = '{"is_first_turn": true}'
    assert run(first_turn) == ""
    (home / ".indexed/data/collections/demo").mkdir(parents=True)
    output = json.loads(run(first_turn))
    if host == "hermes":
        assert "indexed semantic search" in output["context"]
        assert run('{"is_first_turn": false}') == ""
    else:
        assert output["hookSpecificOutput"]["hookEventName"] == "SessionStart"


@pytest.mark.parametrize(
    ("host", "script", "registry"),
    [
        ("droid", ".factory/hooks/indexed-session-start.sh", ".factory/settings.json"),
        (
            "hermes",
            ".hermes/agent-hooks/indexed-session-start.sh",
            ".hermes/shell-hooks-allowlist.json",
        ),
    ],
)
def test_a_foreign_hook_program_is_never_registered(
    host: str, script: str, registry: str, home: Path
):
    path = home / script
    path.parent.mkdir(parents=True)
    path.write_text("theirs\n", encoding="utf-8")

    output = _run(host).output

    assert "not registered" in output
    assert path.read_text(encoding="utf-8") == "theirs\n"
    assert not (home / registry).exists()


def test_a_foreign_openclaw_plugin_is_never_enabled(home: Path):
    path = home / ".openclaw/extensions/indexed-nudge/index.js"
    path.parent.mkdir(parents=True)
    path.write_text("theirs\n", encoding="utf-8")

    _run("openclaw")

    config = (home / ".openclaw/openclaw.json").read_text(encoding="utf-8")
    assert "allowConversationAccess" not in config


def test_a_half_finished_install_can_still_be_removed(home: Path):
    blocker = home / ".factory/skills/index-update"
    blocker.parent.mkdir(parents=True)
    blocker.write_text("a file where a directory belongs", encoding="utf-8")

    from indexed.cli.app import app

    assert runner.invoke(app, ["install", "droid"]).exit_code == 1
    _run("droid", "--remove")

    assert set(_files(home)) == {".factory/skills/index-update"}


def test_a_symlinked_config_stays_a_link(home: Path):
    target = home / "dotfiles/settings.json"
    target.parent.mkdir()
    target.write_text('{"theme": "dark"}\n', encoding="utf-8")
    link = home / ".factory/settings.json"
    link.parent.mkdir()
    link.symlink_to(target)

    _run("droid")

    assert link.is_symlink()
    assert "SessionStart" in target.read_text(encoding="utf-8")


def test_a_reindented_config_is_left_alone(home: Path):
    _run("droid")
    config = home / ".factory/mcp.json"
    compact = json.dumps(json.loads(config.read_text(encoding="utf-8")))
    config.write_text(compact, encoding="utf-8")

    _run("droid")

    assert config.read_text(encoding="utf-8") == compact


def test_hermes_removes_a_hook_a_tool_reformatted(tmp_path: Path):
    path = tmp_path / "config.yaml"
    text = "hooks:\n  pre_llm_call:\n  - command: /x/hook.sh\nmodel: x\n"

    assert plugin.yaml_hook(text, "/x/hook.sh", path, remove=True) == "model: x\n"


@pytest.mark.parametrize("host", ("codex", "hermes", "openclaw"))
def test_no_hook_is_approved_unless_asked(host: str, home: Path, monkeypatch):
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the trust hash must not even be asked for")

    monkeypatch.setattr(install_codex, "harvest_hook_hash", refuse)

    output = _run(host).output

    assert "--approve-hooks" in output
    written = b"".join(_files(home).values()).decode()
    assert "hooks.state" not in written
    assert "allowConversationAccess" not in written
    assert not (home / ".hermes/shell-hooks-allowlist.json").exists()


def test_openclaw_approval_is_granted_on_request_and_then_kept(home: Path):
    config = home / ".openclaw/openclaw.json"

    _run("openclaw")
    _run("openclaw", "--approve-hooks")
    assert "allowConversationAccess" in config.read_text("utf-8")

    _run("openclaw")
    assert "allowConversationAccess" in config.read_text("utf-8")
    _run("openclaw", "--remove")
    assert not config.exists()


def test_bare_install_passes_approval_on(home: Path):
    (home / ".hermes").mkdir()

    _run("--approve-hooks")

    assert (home / ".hermes/shell-hooks-allowlist.json").is_file()


@pytest.mark.parametrize(
    ("host", "config", "key"),
    [
        ("claude-code", ".claude.json", "env"),
        ("droid", ".factory/mcp.json", "env"),
        ("codex", ".codex/config.toml", "env"),
        ("opencode", ".config/opencode/opencode.json", "environment"),
    ],
)
def test_a_rerun_keeps_the_entrys_environment(
    host: str, config: str, key: str, home: Path, tmp_path: Path
):
    repo, store = tmp_path / "repo", tmp_path / "store"
    _run(host, "--workspace", str(repo), "--home", str(store))
    first = (home / config).read_bytes()

    _run(host)

    assert (home / config).read_bytes() == first
    assert key.encode() in first and str(repo).encode() in first
    script = plugin._script_path(host)
    if script is not None:
        assert str(store) in script.read_text("utf-8")


@pytest.mark.parametrize(
    ("host", "skill"),
    [
        ("claude-code", ".claude/skills/index-use/SKILL.md"),
        ("codex", ".codex/skills/index-use/SKILL.md"),
    ],
)
def test_a_users_own_index_use_skill_is_never_touched(
    host: str, skill: str, home: Path
):
    path = home / skill
    path.parent.mkdir(parents=True)
    mine = "---\nname: index-use\n---\nmine\n"
    path.write_text(mine, encoding="utf-8")

    from indexed.cli.app import app

    runner.invoke(app, ["install", host])
    runner.invoke(app, ["install", host])
    assert path.read_text(encoding="utf-8") == mine
    runner.invoke(app, ["install", host, "--remove"])
    assert path.read_text(encoding="utf-8") == mine


@pytest.mark.parametrize("host", ("claude-code", "codex"))
def test_an_edited_installed_skill_survives_upgrade_and_removal(host: str, home: Path):
    _run(host)
    path = _skill_dir(host) / "index-use" / "SKILL.md"
    edited = path.read_text("utf-8") + "my note\n"
    path.write_text(edited, encoding="utf-8")

    from indexed.cli.app import app

    runner.invoke(app, ["install", host])
    assert path.read_text(encoding="utf-8") == edited
    runner.invoke(app, ["install", host, "--remove"])
    assert path.read_text(encoding="utf-8") == edited


def test_removal_takes_back_codex_trust_however_it_was_given(home: Path):
    _run("codex")
    config = home / ".codex/config.toml"
    hooks = home / ".codex/hooks.json"
    with config.open("a", encoding="utf-8") as handle:
        for event in ("pre_tool_use", "session_start"):
            handle.write(f'\n[hooks.state."{hooks}:{event}:0:0"]\n')
            handle.write('trusted_hash = "sha256:aa"\n')
    text = config.read_text("utf-8")
    # The user drops the server entry by hand before uninstalling.
    start = text.index("# indexed: registered")
    config.write_text(text[text.index("\n[hooks.state", start) :], encoding="utf-8")

    _run("codex", "--remove")

    assert not config.exists() or "hooks.state" not in config.read_text("utf-8")


def test_removal_takes_back_openclaw_access_from_an_edited_entry(home: Path):
    config = home / ".openclaw/openclaw.json"
    _run("openclaw", "--approve-hooks")
    document = json.loads(config.read_text("utf-8"))
    document["plugins"]["entries"]["indexed-nudge"]["enabled"] = False
    config.write_text(base.dump_config(document), encoding="utf-8")

    _run("openclaw", "--remove")

    assert "allowConversationAccess" not in config.read_text("utf-8")


def test_an_old_manifest_does_not_vouch_for_an_edited_skill(tmp_path: Path):
    path = tmp_path / "SKILL.md"
    manifest = {"skill": str(path)}
    released = base.read_skill_text()

    assert base.skill_is_ours(path, released, None, manifest)
    assert not base.skill_is_ours(path, released + "my note\n", None, manifest)


@pytest.mark.parametrize("host", ("omp", "pi"))
def test_the_shared_agent_dir_is_not_evidence_of_either_host(
    host: str, home: Path, tmp_path: Path, monkeypatch
):
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(shared))

    assert not plugin.detected(host)
    (home / f".{host}").mkdir()
    assert plugin.detected(host)


@pytest.mark.parametrize(("first", "second"), [("omp", "pi"), ("pi", "omp")])
def test_omp_and_pi_never_overwrite_each_other_in_a_shared_dir(
    first: str, second: str, home: Path, tmp_path: Path, monkeypatch
):
    shared = tmp_path / "shared"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(shared))
    _run(first)
    extension = shared / "extensions/indexed-nudge.ts"
    before = extension.read_bytes()

    servers = (shared / "mcp.json").read_bytes()

    output = _run(second, "--force").output
    assert extension.read_bytes() == before
    assert (shared / "mcp.json").read_bytes() == servers
    assert f"indexed install {first} --remove" in " ".join(output.split())

    _run(second, "--remove")
    assert extension.read_bytes() == before
    assert (shared / "mcp.json").read_bytes() == servers
    _run(first, "--remove")
    assert not extension.exists()


def test_bare_install_in_a_shared_dir_leaves_omps_extension(
    home: Path, tmp_path: Path, monkeypatch
):
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(shared))
    monkeypatch.setattr(
        plugin.shutil, "which", lambda name: "/bin/omp" if name == "omp" else None
    )

    _run()

    text = (shared / "extensions/indexed-nudge.ts").read_text("utf-8")
    assert "indexed install omp" in text


def _edit_our_hermes_hook(home: Path) -> Path:
    config = home / ".hermes/config.yaml"
    config.write_text(
        config.read_text("utf-8").rstrip("\n") + "\n      timeout: 30\n", "utf-8"
    )
    return config


def test_hermes_keeps_the_keys_a_user_added_to_our_hook(home: Path):
    _run("hermes")
    config = _edit_our_hermes_hook(home)
    edited = config.read_text("utf-8")

    _run("hermes")
    assert config.read_text("utf-8") == edited

    _run("hermes", "--remove")
    assert not config.exists() or "indexed-session-start" not in config.read_text(
        "utf-8"
    )


@pytest.mark.parametrize(
    "text",
    [
        "hooks:\n  pre_llm_call:\n  - command: /x/h\n    timeout: 30\n  # keep\n"
        "  - command: /y\nmodel: x\n",
        "hooks:\n  pre_llm_call:\n    - timeout: 30\n      command: /x/h\n"
        "  # keep\n    - command: /y\nmodel: x\n",
    ],
)
def test_hermes_removes_the_whole_item(text: str, tmp_path: Path):
    path = tmp_path / "config.yaml"

    updated = plugin.yaml_hook(text, "/x/h", path, remove=True)

    assert "/x/h" not in updated and "timeout" not in updated
    assert "# keep" in updated
    assert yaml.safe_load(updated) == {
        "hooks": {"pre_llm_call": [{"command": "/y"}]},
        "model": "x",
    }


def test_an_edited_codex_skill_does_not_block_the_upgrade(home: Path):
    _run("codex")
    path = _skill_dir("codex") / "index-use" / "SKILL.md"
    path.write_text(path.read_text("utf-8") + "my note\n", encoding="utf-8")
    hook = home / ".codex/indexed/indexed-nudge.sh"
    hook.unlink()

    assert "skipped" in _run("codex").output
    assert hook.is_file()
    assert "my note" in path.read_text("utf-8")
    _run("codex", "--remove")
    assert "my note" in path.read_text("utf-8")


def test_codex_removal_backs_up_the_config_as_it_was(home: Path):
    _run("codex")
    config = home / ".codex/config.toml"
    with config.open("a", encoding="utf-8") as handle:
        handle.write(f'\n[hooks.state."{home}/.codex/hooks.json:session_start:0:0"]\n')
        handle.write('trusted_hash = "sha256:aa"\n')
    original = config.read_bytes()

    _run("codex", "--remove")

    assert config.with_name("config.toml.bak").read_bytes() == original


@pytest.mark.parametrize("remove", (False, True))
def test_an_interrupted_upgrade_is_still_ours(remove: bool, home: Path, monkeypatch):
    _run("droid")
    current = _files(home)
    record = plugin.manifest_path("droid")
    manifest = json.loads(record.read_text("utf-8"))
    for name in manifest["files"]:
        older = Path(name).read_text("utf-8") + "# older release\n"
        Path(name).write_text(older, encoding="utf-8")
        manifest["files"][name] = plugin._digest(older)
    record.write_text(base.dump_config(manifest), encoding="utf-8")
    write = base.write_text_raw_atomic

    def full_disk(path: Path, text: str) -> None:
        if path.name == "SKILL.md":
            raise OSError("disk full")
        write(path, text)

    from indexed.cli.app import app

    with monkeypatch.context() as patch:
        patch.setattr(base, "write_text_raw_atomic", full_disk)
        assert runner.invoke(app, ["install", "droid"]).exit_code == 1

    if remove:
        _run("droid", "--remove")
        assert _files(home) == {}
    else:
        assert "skipped" not in _run("droid").output
        assert _files(home) == current


def test_approving_on_a_rerun_backs_up_the_edited_config(home: Path, monkeypatch):
    _run("codex")
    config = home / ".codex/config.toml"
    with config.open("a", encoding="utf-8") as handle:
        handle.write("# mine\n")
    edited = config.read_bytes()
    monkeypatch.setattr(install_codex, "harvest_hook_hash", lambda *a, **k: "sha256:aa")

    _run("codex", "--approve-hooks")

    assert config.with_name("config.toml.bak").read_bytes() == edited


def test_a_rerun_prints_the_pinned_collections_path(home: Path, tmp_path: Path):
    store = tmp_path / "store"
    _run("droid", "--home", str(store))

    output = _run("droid").output.replace("\n", "")

    assert str(store / ".indexed/data/collections") in output


_HOOK_FILES = [
    ("claude-code", ".claude/settings.json"),
    ("codex", ".codex/hooks.json"),
    ("droid", ".factory/settings.json"),
]


@pytest.mark.parametrize(("host", "settings"), _HOOK_FILES)
def test_a_rerun_keeps_the_users_edits_to_our_group(
    host: str, settings: str, home: Path
):
    _run(host)
    path = home / settings
    document = json.loads(path.read_text("utf-8"))
    group = document["hooks"]["SessionStart"][-1]
    group["matcher"] = "startup"
    group["hooks"][0]["timeout"] = 99
    path.write_text(base.dump_config(document), encoding="utf-8")
    edited = path.read_bytes()

    _run(host)
    assert path.read_bytes() == edited

    _run(host, "--remove")
    assert not path.exists() or "indexed-session-start" not in path.read_text("utf-8")


def test_removal_takes_only_our_hook_from_a_shared_group(home: Path):
    _run("droid")
    path = home / ".factory/settings.json"
    document = json.loads(path.read_text("utf-8"))
    theirs = {"type": "command", "command": "/mine.sh"}
    document["hooks"]["SessionStart"][0]["hooks"].append(theirs)
    path.write_text(base.dump_config(document), encoding="utf-8")

    _run("droid")
    assert path.read_text("utf-8") == base.dump_config(document)
    _run("droid", "--remove")

    left = json.loads(path.read_text("utf-8"))["hooks"]["SessionStart"]
    assert [group["hooks"] for group in left] == [[theirs]]


_THEIRS = '{"hooks": [{"type": "command", "command": "/mine.sh"}]}'


@pytest.mark.parametrize(
    "array",
    [
        f"[\n      // mine\n      {_THEIRS}\n    ]",
        f"[\n      {_THEIRS} // mine\n    ]",
        f"[\n      // mine\n      {_THEIRS},\n    ]",
        f"[\n      {_THEIRS}, // mine\n      /* more */\n    ]",
        "[\n      // nothing yet\n    ]",
        f"[/* mine */ {_THEIRS}]",
    ],
)
def test_hook_edits_keep_the_comments_in_the_users_array(array: str, home: Path):
    path = home / ".factory/settings.json"
    path.parent.mkdir()
    original = f'{{\n  "hooks": {{\n    "SessionStart": {array}\n  }}\n}}\n'
    path.write_text(original, encoding="utf-8")

    _run("droid")
    installed = path.read_text("utf-8")
    assert "indexed-session-start" in installed
    for comment in ("// mine", "// nothing yet", "/* more */", "/* mine */"):
        assert (comment in installed) == (comment in original)
    _run("droid")
    assert path.read_text("utf-8") == installed

    _run("droid", "--remove")
    assert path.read_text("utf-8") == original


@pytest.mark.parametrize(
    "seed",
    [
        "hooks:\n  pre_llm_call:\n  - command: x\n    timeout: 5\nmodel: x\n",
        "hooks:\n  pre_llm_call:\n  - command: a\n    timeout: 5\n  - command: b\nmodel: x\n",
    ],
    ids=["one item, two keys", "multi-line item first"],
)
def test_hermes_appends_after_multiline_items_at_key_indent(seed: str, tmp_path: Path):
    path = tmp_path / "config.yaml"

    added = plugin.yaml_hook(seed, "/x/hook.sh", path, remove=False)

    items = yaml.safe_load(added)["hooks"]["pre_llm_call"]
    assert items[-1] == {"command": "/x/hook.sh"}
    assert plugin.yaml_hook(added, "/x/hook.sh", path, remove=True) == seed


@pytest.mark.parametrize(
    ("host", "program"),
    [
        ("droid", ".factory/hooks/indexed-session-start.sh"),
        ("pi", ".pi/agent/extensions/indexed-nudge.ts"),
    ],
)
def test_an_edited_nudge_is_reported_as_kept_not_foreign(
    host: str, program: str, home: Path
):
    _run(host)
    path = home / program
    path.write_text(path.read_text("utf-8") + "\n# mine\n", encoding="utf-8")

    output = " ".join(_run(host).output.split())

    assert "not registered" not in output
    assert "you edited it" in output
    assert path.read_text("utf-8").endswith("# mine\n")
