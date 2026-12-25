"""The workspace pin survives re-runs, and nudges fire only where search answers."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from indexed.cli import install_codex
from indexed.cli.installer import plugin

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[3]

ENTRIES = {
    "claude-code": (".claude.json", ("mcpServers", "indexed"), "env"),
    "codex": (".codex/config.toml", ("mcp_servers", "indexed"), "env"),
    "opencode": (
        ".config/opencode/opencode.json",
        ("mcp", "indexed"),
        "environment",
    ),
    "droid": (".factory/mcp.json", ("mcpServers", "indexed"), "env"),
    "hermes": (".hermes/config.yaml", ("mcp_servers", "indexed"), "env"),
}
SHELL_HOSTS = {
    "claude-code": ".claude/hooks/indexed-session-start.sh",
    "codex": ".codex/hooks/indexed-session-start.sh",
    "droid": ".factory/hooks/indexed-session-start.sh",
    "hermes": ".hermes/agent-hooks/indexed-session-start.sh",
}
JS_HOSTS = {
    "pi": ".pi/agent/extensions/indexed-nudge.ts",
    "omp": ".omp/agent/extensions/indexed-nudge.ts",
    "openclaw": ".openclaw/extensions/indexed-nudge/index.js",
    "opencode": ".config/opencode/plugins/indexed-nudge.js",
}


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
        "APPDATA",
        "INDEXED_WORKSPACE",
        "INDEXED_COLLECTIONS_HOME",
        "CLAUDE_PROJECT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)
    monkeypatch.setattr(install_codex, "harvest_hook_hash", lambda *a, **k: None)
    return home


def _run(*args: str) -> Any:
    from indexed.cli.app import app

    result = runner.invoke(app, ["install", *args])
    assert result.exit_code == 0, result.output
    return result


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["docs"]\n', encoding="utf-8"
    )
    return path.resolve()


def _env(home: Path, host: str) -> dict[str, str]:
    name, keys, env_key = ENTRIES[host]
    text = (home / name).read_text(encoding="utf-8")
    if name.endswith(".toml"):
        document = tomllib.loads(text)
    elif name.endswith(".yaml"):
        document = yaml.safe_load(text)
    else:
        document = json.loads(text)
    for key in keys:
        document = document[key]
    return document.get(env_key) or {}


# --- A re-run does not repin ------------------------------------------------- #
@pytest.mark.parametrize("host", ENTRIES)
def test_a_rerun_elsewhere_keeps_the_pin(
    host: str, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    first, second = _repo(tmp_path / "a"), _repo(tmp_path / "b")
    monkeypatch.chdir(first)
    _run(host)
    assert _env(home, host)["INDEXED_WORKSPACE"] == str(first)

    monkeypatch.chdir(second)
    output = _run(host).output

    assert _env(home, host)["INDEXED_WORKSPACE"] == str(first)
    assert str(second) not in output


@pytest.mark.parametrize("host", ENTRIES)
def test_a_rerun_adds_no_pin_to_an_unpinned_entry(
    host: str, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _run(host)
    monkeypatch.chdir(_repo(tmp_path / "a"))

    _run(host)

    assert "INDEXED_WORKSPACE" not in _env(home, host)


@pytest.mark.parametrize("source", ("flag", "exported"))
@pytest.mark.parametrize("host", ENTRIES)
def test_an_explicit_workspace_repins(
    host: str,
    source: str,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    first, second = _repo(tmp_path / "a"), _repo(tmp_path / "b")
    monkeypatch.chdir(first)
    _run(host)

    if source == "flag":
        _run(host, "--workspace", str(second))
    else:
        monkeypatch.setenv("INDEXED_WORKSPACE", str(second))
        _run(host)

    assert _env(home, host)["INDEXED_WORKSPACE"] == str(second)


# --- The nudge fires only where search can answer ---------------------------- #
def _collections(home: Path) -> None:
    (home / ".indexed/data/collections/demo").mkdir(parents=True)


def _hook(script: Path, home: Path, cwd: Path, **env: str) -> str:
    return subprocess.run(
        ["bash", str(script)],
        input='{"is_first_turn": true}',
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), **env},
    ).stdout


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@needs_bash
@pytest.mark.parametrize("host", SHELL_HOSTS)
def test_shell_nudge_needs_collections_and_a_scope(
    host: str, home: Path, tmp_path: Path
):
    _run(host)
    script = home / SHELL_HOSTS[host]
    repo = _repo(tmp_path / "repo")
    (repo / "src").mkdir()
    plain = tmp_path / "plain"
    (plain / ".indexed").mkdir(parents=True)
    (plain / ".indexed/collections.json").write_text("{}", encoding="utf-8")
    assert _hook(script, home, repo) == "", "no collections"

    _collections(home)

    assert _hook(script, home, plain) == "", "a pointer file is no scope"
    assert "indexed semantic search" in _hook(script, home, repo / "src")
    assert _hook(script, home, plain, INDEXED_WORKSPACE=str(repo))
    # A definition in HOME scopes nothing.
    (home / "indexed.toml").write_text("version = 1\n", encoding="utf-8")
    (home / "work").mkdir()
    assert _hook(script, home, home / "work") == ""


@needs_bash
@pytest.mark.parametrize("host", SHELL_HOSTS)
def test_shell_nudge_follows_the_installed_pin(
    host: str, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path / "it's $HOME `x`")
    other = _repo(tmp_path / "other")
    monkeypatch.chdir(repo)
    _run(host)
    monkeypatch.chdir(other)
    _run(host)
    _collections(home)

    script = home / SHELL_HOSTS[host]
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "indexed semantic search" in _hook(script, home, plain)

    # Only the pinned repository counts, not the one of the re-run.
    (repo / "indexed.toml").unlink()
    assert _hook(script, home, plain) == ""


@needs_bash
def test_marketplace_hook_needs_a_scope(home: Path, tmp_path: Path):
    script = REPO_ROOT / ".claude/hooks/indexed-session-start.sh"
    repo = _repo(tmp_path / "repo")
    plain = tmp_path / "plain"
    (plain / ".indexed").mkdir(parents=True)
    (plain / ".indexed/collections.json").write_text("{}", encoding="utf-8")
    _collections(home)

    assert _hook(script, home, plain) == ""
    assert _hook(script, home, repo)
    assert _hook(script, home, plain, CLAUDE_PROJECT_DIR=str(repo))
    assert _hook(script, home, plain, INDEXED_WORKSPACE=str(repo))


_DRIVER = """
const [file, host] = process.argv.slice(2)
const mod = (await import(file)).default
const out = []
if (host === "pi" || host === "omp") {
  let hook
  mod({ on: (_name, fn) => (hook = fn) })
  const event = { systemPrompt: [], systemPromptOptions: { sections: {} } }
  const result = hook(event)
  out.push(Boolean(event.systemPromptOptions.sections.indexed || result))
} else if (host === "openclaw") {
  let hook
  mod.register({ on: (_name, fn) => (hook = fn) })
  out.push(Boolean(await hook()))
} else {
  const hooks = await mod.server()
  const output = { system: [] }
  await hooks["experimental.chat.system.transform"]({}, output)
  out.push(output.system.length > 0)
  let context
  await mod.setup({ session: { hook: async (_name, fn) => (context = fn) } })
  const request = { system: [] }
  context(request)
  out.push(request.system.length > 0)
}
console.log(JSON.stringify(out))
"""


@pytest.fixture(scope="module")
def node() -> str:
    # Resolve version-manager shims before the home fixture isolates the environment.
    executable = shutil.which("node")
    if executable is None:
        pytest.skip("needs node")
    return subprocess.check_output(
        [executable, "-p", "process.execPath"], text=True
    ).strip()


def _fires(
    node: str, host: str, payload: Path, home: Path, cwd: Path, **env: str
) -> bool:
    suffix = ".ts" if payload.suffix == ".ts" else ".mjs"
    module = payload.parent.parent / f"under-test{suffix}"
    shutil.copy(payload, module)
    driver = payload.parent.parent / "driver.mjs"
    driver.write_text(_DRIVER, encoding="utf-8")
    flags = ["--experimental-strip-types"] if suffix == ".ts" else []
    out = subprocess.run(
        [node, *flags, str(driver), str(module), host],
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), **env},
    ).stdout
    results = set(json.loads(out))
    assert len(results) == 1, "server() and setup() must agree"
    return results.pop()


@pytest.mark.parametrize("host", JS_HOSTS)
def test_js_nudge_needs_collections_and_a_scope(
    host: str, home: Path, tmp_path: Path, node: str
):
    if host in ("pi", "omp"):
        probe = subprocess.run([node, "--experimental-strip-types", "-e", ""])
        if probe.returncode:
            pytest.skip("node cannot run TypeScript")
    _run(host)
    payload = home / JS_HOSTS[host]
    repo = _repo(tmp_path / "repo")
    plain = tmp_path / "plain"
    (plain / ".indexed").mkdir(parents=True)
    (plain / ".indexed/collections.json").write_text("{}", encoding="utf-8")

    def fires(cwd: Path, **env: str) -> bool:
        return _fires(node, host, payload, home, cwd, **env)

    assert not fires(repo), "no collections"
    _collections(home)
    assert not fires(plain), "a pointer file is no scope"
    assert fires(repo)
    assert fires(plain, INDEXED_WORKSPACE=str(repo))
    (home / "indexed.toml").write_text("version = 1\n", encoding="utf-8")
    (home / "work").mkdir()
    assert not fires(home / "work")

    pinned = _repo(tmp_path / 'pin "q" \\x $y')
    _run(host, "--workspace", str(pinned))
    assert fires(plain)


# --- The create skill says what MCP searches --------------------------------- #
@pytest.mark.parametrize("host", ("claude-code", "droid"))
def test_create_skill_explains_the_workspace_definition(host: str):
    text = plugin.skill_text(host, "index-create")
    block = text.split("```toml\n", 1)[1].split("```", 1)[0]

    assert "MCP server searches only" in text
    assert tomllib.loads(block) == {
        "version": 1,
        "collections": {"use": ["<collection-name>"]},
    }
