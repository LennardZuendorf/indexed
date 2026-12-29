"""Without a terminal no command prompts; it names what supplies the value (R5)."""

import json
from unittest.mock import Mock

import pytest
import typer
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.utils import prompts
from indexed.cli.utils.credentials import (
    ensure_server_credentials,
    prompt_credential_field,
)

pytestmark = pytest.mark.unit

_CREDENTIAL_VARS = (
    "ATLASSIAN_TOKEN",
    "ATLASSIAN_EMAIL",
    "JIRA_TOKEN",
    "JIRA_LOGIN",
    "JIRA_PASSWORD",
    "CONF_TOKEN",
    "CONF_LOGIN",
    "CONF_PASSWORD",
    "OUTLINE_API_TOKEN",
    "NOTION_TOKEN",
)


@pytest.fixture
def workspace(local_workspace, monkeypatch):
    for name in _CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)
    return local_workspace


def _run(*args: str, input: str = "y\n"):
    return CliRunner(env={"COLUMNS": "200"}).invoke(
        app, ["--local", "--log-level", "ERROR", *args], input=input
    )


def _files(workspace) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes()
        for path in workspace.local_root.rglob("*")
        if path.is_file() and ".indexed-locks" not in path.parts  # a read locks
    }


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["create", "files"], ["--path"]),
        (["create", "jira"], ["--url"]),
        (["create", "confluence"], ["--url"]),
        (["create", "jira", "--url", "https://x.atlassian.net"], ["--jql"]),
        (["create", "confluence", "--url", "https://wiki.test"], ["--cql"]),
        (
            ["create", "jira", "--url", "https://x.atlassian.net", "--jql", "a=1"],
            ["ATLASSIAN_EMAIL", "ATLASSIAN_TOKEN"],
        ),
        (
            ["create", "jira", "--url", "https://jira.test", "--jql", "a=1"],
            ["JIRA_TOKEN", "JIRA_LOGIN", "JIRA_PASSWORD"],
        ),
        (
            ["create", "confluence", "--url", "https://wiki.test", "--cql", "a=1"],
            ["CONF_TOKEN"],
        ),
        (
            ["create", "outline", "--url", "https://app.getoutline.com"],
            ["OUTLINE_API_TOKEN"],
        ),
        (["create", "notion"], ["NOTION_TOKEN"]),
    ],
)
def test_create_names_what_is_missing_and_writes_nothing(workspace, args, named):
    before = _files(workspace)

    result = _run(*args, input="someone@example.com\ny\ntoken\n")

    assert result.exit_code == 1, result.output
    for name in named:
        assert name in result.output
    assert _files(workspace) == before
    assert not (workspace.local_root / "data" / "collections" / "jira").exists()


def test_create_over_a_collection_needs_force(workspace, seed_v2_collection, tmp_path):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, "files", documents=[])
    before = _files(workspace)

    result = _run("create", "files", "--path", str(tmp_path))

    assert result.exit_code == 1, result.output
    assert "--force" in result.output
    assert "Overwrite?" not in result.output
    assert _files(workspace) == before


@pytest.mark.parametrize("name", ["MY_DOCS", "my--docs"])
def test_a_collection_name_never_becomes_the_hint(
    workspace, seed_v2_collection, tmp_path, name
):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, name, documents=[])

    result = _run(
        "--output", "json", "create", "files", "-p", str(tmp_path), "-c", name
    )

    (error,) = json.loads(result.stdout)["errors"]
    assert (error["code"], error["hint"]) == ("confirmation_required", "--force")


def test_remove_needs_force(workspace, seed_v2_collection):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, "docs", documents=[])
    before = _files(workspace)

    result = _run("index", "remove", "docs")

    assert result.exit_code == 1, result.output
    assert "--force" in result.output
    assert _files(workspace) == before


def test_remove_of_a_corrupt_collection_needs_force(workspace):
    corrupt = workspace.local_root / "data" / "collections" / "broken"
    corrupt.mkdir(parents=True)
    (corrupt / "manifest.json").write_text("{ not json", encoding="utf-8")

    result = _run("index", "remove", "broken")

    assert result.exit_code == 1, result.output
    assert "--force" in result.output
    assert (corrupt / "manifest.json").read_text(encoding="utf-8") == "{ not json"


def test_simple_output_create_reports_on_stderr(workspace):
    result = _run("--simple-output", "create", "files")

    assert result.exit_code == 1
    assert "--path" in result.stderr
    assert "--path" not in result.stdout


def test_cancel_at_a_credential_prompt_writes_nothing(workspace, monkeypatch, cancel):
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(prompts, "text", lambda *a, **k: "someone@example.com")
    cancel("password")
    config_toml = workspace.local_root / "config.toml"
    before = config_toml.read_bytes() if config_toml.exists() else None

    result = _run("create", "jira", "--url", "https://x.atlassian.net", "--jql", "a=1")

    assert result.exit_code == 130, result.output
    assert "Cancelled" in result.output
    after = config_toml.read_bytes() if config_toml.exists() else None
    assert after == before
    assert not (workspace.local_root / ".env").exists()


def test_cancel_at_remove_keeps_the_collection(
    workspace, seed_v2_collection, monkeypatch, cancel
):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, "docs", documents=[])
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    cancel("confirm")

    result = _run("index", "remove", "docs")

    assert result.exit_code == 130, result.output
    assert (collections / "docs" / "manifest.json").exists()


@pytest.mark.parametrize(
    ("field", "source_type", "named"),
    [
        ("token", "jira", "JIRA_TOKEN"),
        ("custom_key", None, "sources.custom.custom_key"),
    ],
)
def test_one_credential_field_is_not_asked_for(capsys, field, source_type, named):
    config = Mock()

    with pytest.raises(typer.Exit):
        prompt_credential_field(field, {}, config, "sources.custom", source_type)

    assert named in capsys.readouterr().out
    config.set_value.assert_not_called()


def test_server_username_and_password_are_saved(monkeypatch):
    for name in _CREDENTIAL_VARS:
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(prompts, "confirm", lambda *a, **k: False)
    monkeypatch.setattr(prompts, "text", lambda *a, **k: "me")
    monkeypatch.setattr(prompts, "secret", lambda *a, **k: "pw")
    config = Mock()
    config.get.return_value = None

    result = ensure_server_credentials(
        config, "sources.jira", "Jira", "JIRA_TOKEN", "JIRA_LOGIN", "JIRA_PASSWORD"
    )

    assert (result["login"], result["password"]) == ("me", "pw")
    config.set_value.assert_any_call(
        "sources.jira.password",
        "pw",
        field_info={"sensitive": True, "env_var": "JIRA_PASSWORD"},
    )


@pytest.mark.parametrize(
    ("args", "key", "default"),
    [
        (["create", "outline"], "url", "https://app.getoutline.com"),
        (["create", "github", "--repo", "a/b"], "host", "github.com"),
    ],
)
def test_a_url_with_a_default_needs_no_terminal(
    workspace, monkeypatch, args, key, default
):
    run = Mock()
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.create.execute_create_command", run
    )

    result = _run(*args)

    assert result.exit_code == 0, result.output
    assert run.call_args.kwargs["cli_overrides"][key] == default


@pytest.mark.parametrize("simple", [False, True])
def test_update_continues_past_a_collection_without_credentials(
    workspace, seed_v2_collection, monkeypatch, simple
):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, "a-jira", reader_type="jiraCloud", documents=[])
    seed_v2_collection(collections, "b-docs", documents=[])
    updated: list[str] = []
    monkeypatch.setattr("indexed.core.engine.require_live_source", lambda *a, **k: None)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands._checkout_index.update_checkout",
        lambda cmd, config, *a, **k: updated.append(config.name),
    )
    flags = ["--simple-output"] if simple else []

    result = _run(*flags, "index", "update")

    assert updated == ["b-docs"], result.output
    assert "ATLASSIAN_TOKEN" in (result.stderr if simple else result.stdout)
    if simple:
        payload = json.loads(result.stdout)
        assert payload["status"] == "error"
        assert payload["failed_collections"] == ["a-jira"]
        assert result.exit_code == 1
    else:
        assert "a-jira" in result.stdout


def test_cancel_during_update_stops_the_run(
    workspace, seed_v2_collection, monkeypatch, cancel
):
    collections = workspace.local_root / "data" / "collections"
    seed_v2_collection(collections, "a-jira", reader_type="jiraCloud", documents=[])
    seed_v2_collection(collections, "b-docs", documents=[])
    updated: list[str] = []
    monkeypatch.setattr("indexed.core.engine.require_live_source", lambda *a, **k: None)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands._checkout_index.update_checkout",
        lambda cmd, config, *a, **k: updated.append(config.name),
    )
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    cancel("text")

    result = _run("index", "update")

    assert result.exit_code == 130, result.output
    assert updated == []
