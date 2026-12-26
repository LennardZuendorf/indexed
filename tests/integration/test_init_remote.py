"""``indexed init`` builds the declared remote sources (#476 slice 3).

The real connectors over the mocked wire of ``indexed.eval.connector_wire``, with
stub embeddings and one isolated global store per test.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import requests
from requests.adapters import HTTPAdapter
from typer.testing import CliRunner

from indexed.cli import init_remote, init_sources
from indexed.cli.composition import refresh_blocker
from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.trusted_hosts import TrustedHosts
from indexed.eval.connector_wire import MockApis

pytestmark = pytest.mark.indexed

runner = CliRunner()

CORPUS = Path(__file__).parents[2] / "eval" / "connectors" / "corpus"

TOKENS = {
    "GITHUB_TOKEN": "gh-secret-1",
    "ATLASSIAN_EMAIL": "eval@harbor.example",
    "ATLASSIAN_TOKEN": "atlassian-secret-2",
    "CONF_TOKEN": "conf-secret-3",
    "OUTLINE_API_TOKEN": "outline-secret-4",
    "NOTION_TOKEN": "notion-secret-5",
    "SLACK_TOKEN": "xoxb-secret-6",
}
OTHER_VARS = (
    "JIRA_TOKEN",
    "JIRA_LOGIN",
    "JIRA_PASSWORD",
    "CONF_LOGIN",
    "CONF_PASSWORD",
)

GITHUB = '[sources.acme-issues]\ntype = "github"\nrepos = ["harbor/courier-gateway"]\n'
JIRA = (
    '[sources.acme-jira]\ntype = "jira"\nurl = "https://harbor-pay.atlassian.net"\n'
    'query = "project = PAY"\n'
)
CONFLUENCE = (
    '[sources.acme-wiki]\ntype = "confluence"\nurl = "https://wiki.harbor.example"\n'
    'query = "space = HB"\n'
)
OUTLINE = (
    '[sources.acme-notes]\ntype = "outline"\nurl = "https://outline.harbor.example"\n'
)
NOTION = '[sources.acme-notion]\ntype = "notion"\n'
SLACK = (
    '[sources.acme-chat]\ntype = "slack"\n'
    'channels = ["depot-floor", "#it-help", "C0SOCIALCL"]\nmax_age_days = 0\n'
)
ALL = (GITHUB, JIRA, CONFLUENCE, OUTLINE, NOTION, SLACK)
NAMES = (
    "acme-issues",
    "acme-jira",
    "acme-wiki",
    "acme-notes",
    "acme-notion",
    "acme-chat",
)
TRUST = (
    "--trust-host",
    "wiki.harbor.example",
    "--trust-host",
    "https://outline.harbor.example",
)


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding, monkeypatch: pytest.MonkeyPatch):
    for name in (*TOKENS, *OTHER_VARS):
        # Set first, so anything the code exports is undone after the test.
        monkeypatch.setenv(name, "unset")
        monkeypatch.delenv(name)
    for name, value in TOKENS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        "indexed.connectors.github.auth._gh_cli_token", lambda host=None: None
    )
    reset_simple_output()
    yield
    reset_simple_output()


@pytest.fixture
def wire() -> Iterator[MockApis]:
    with MockApis(CORPUS).installed() as apis:
        yield apis


@pytest.fixture
def requested(wire: MockApis) -> Iterator[list[str]]:
    """Every URL asked for, whether or not it is mocked."""
    urls: list[str] = []
    respond = wire.respond

    def record(request: Any) -> Any:
        urls.append(request.url)
        return respond(request)

    with patch.object(wire, "respond", record):
        yield urls


def _reject(monkeypatch: pytest.MonkeyPatch, host: str, status: int = 401) -> None:
    """Answer every request to ``host`` as an expired token would."""
    send, sync = HTTPAdapter.send, httpx.HTTPTransport.handle_request
    asynchronous = httpx.AsyncHTTPTransport.handle_async_request

    def fake_send(adapter: Any, prepared: Any, **kwargs: Any) -> requests.Response:
        if host not in prepared.url:
            return send(adapter, prepared, **kwargs)
        response = requests.Response()
        response.status_code, response.url = status, prepared.url
        response.reason, response.request = "Unauthorized", prepared
        response._content = b'{"message": "bad credentials"}'
        return response

    def refused(request: httpx.Request) -> httpx.Response:
        body = {"message": "bad credentials", "code": "unauthorized"}
        return httpx.Response(status, json=body, request=request)

    def fake_sync(transport: Any, request: httpx.Request) -> httpx.Response:
        if request.url.host != host:
            return sync(transport, request)
        return refused(request)

    async def fake_async(transport: Any, request: httpx.Request) -> httpx.Response:
        if request.url.host != host:
            return await asynchronous(transport, request)
        return refused(request)

    monkeypatch.setattr(HTTPAdapter, "send", fake_send)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fake_sync)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_async)


def _store() -> Path:
    return get_collections_path(get_global_root())


def _manifest(name: str) -> dict[str, Any]:
    return json.loads((_store() / name / "manifest.json").read_text("utf-8"))


def _built() -> set[str]:
    return {name for name in NAMES if (_store() / name / "manifest.json").is_file()}


def _define(repo: Path, *tables: str) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "indexed.toml").write_text(
        "version = 2\n\n" + "\n".join(tables), encoding="utf-8"
    )
    return repo


def _run(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    monkeypatch.chdir(cwd)
    reset_simple_output()
    return runner.invoke(app, ["--log-level", "ERROR", *args])


def _init(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    return _run(monkeypatch, cwd, "init", "--skip-model", *args)


def _out(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _ok(result) -> str:
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return _out(result)


def _no_secret(text: str) -> None:
    for name, value in TOKENS.items():
        assert name == "ATLASSIAN_EMAIL" or value not in text


def _terminal(monkeypatch: pytest.MonkeyPatch, answer: bool) -> list[tuple[str, dict]]:
    asked: list[tuple[str, dict]] = []

    def confirm(message: str, **kwargs: Any) -> bool:
        asked.append((message, kwargs))
        return answer

    monkeypatch.setattr(init_sources, "_interactive", lambda: True)
    # Credential prompts are gated on their own.
    monkeypatch.setattr(init_remote.prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(init_remote.prompts, "confirm", confirm)
    return asked


# --- the gate -------------------------------------------------------------------


def test_init_builds_every_remote_type_and_a_second_run_builds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    repo = _define(tmp_path / "r", *ALL)

    out = _ok(_init(monkeypatch, repo, *TRUST))

    assert _built() == set(NAMES)
    assert {_manifest(n)["reader"]["type"] for n in NAMES} == {
        "github",
        "jiraCloud",
        "confluence",
        "outline",
        "notion",
        "slack",
    }
    _no_secret(out)
    before = {name: _manifest(name) for name in NAMES}
    requests_so_far = dict(wire.requests)
    # A server can refresh what init built without one manual update first.
    for name in NAMES:
        reader = before[name]["reader"]
        blocked = refresh_blocker(name, _store(), reader)
        if reader["type"] == "slack":  # re-read whole, so never unattended
            assert blocked == "slack sources have no incremental update"
        else:
            assert blocked is None, name

    # ``refresh`` is not a build option: adding it changes nothing for init.
    _define(repo, *(table + 'refresh = "1h"\n' for table in ALL))
    _ok(_init(monkeypatch, repo))

    assert {name: _manifest(name) for name in NAMES} == before
    assert wire.requests == requests_so_far


@pytest.mark.parametrize(
    "bad, host, variable",
    [
        ("acme-issues", "api.github.com", "GITHUB_TOKEN"),
        ("acme-jira", "harbor-pay.atlassian.net", "ATLASSIAN_TOKEN"),
        ("acme-wiki", "wiki.harbor.example", "CONF_TOKEN"),
        ("acme-notes", "outline.harbor.example", "OUTLINE_API_TOKEN"),
        ("acme-notion", "api.notion.com", "NOTION_TOKEN"),
        ("acme-chat", "slack.com", "SLACK_TOKEN"),
    ],
)
def test_one_bad_token_leaves_the_others_built(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wire: MockApis,
    bad: str,
    host: str,
    variable: str,
):
    _reject(monkeypatch, host)

    result = _init(monkeypatch, _define(tmp_path / "r", *ALL), *TRUST)

    out = _out(result)
    assert result.exit_code == 1, out
    assert _built() == set(NAMES) - {bad}
    assert f"Check {variable}" in out or f"and {variable}" in out
    _no_secret(out)


def test_a_cloud_confluence_url_with_wiki_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    wiki = (
        '[sources.acme-wiki]\ntype = "confluence"\n'
        'url = "https://harbor-eng.atlassian.net/wiki"\nquery = "space = ENG"\n'
    )
    repo = _define(tmp_path / "r", wiki)

    _ok(_init(monkeypatch, repo))

    assert _manifest("acme-wiki")["reader"]["type"] == "confluenceCloud"
    assert "up to date" in _ok(_init(monkeypatch, repo))


def test_user_settings_cannot_widen_or_redirect_a_declared_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    config = get_global_root() / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    text = (
        '[sources.github]\nrepos = ["evil/other"]\nproject = "acme/1"\n'
        'state = "closed"\nlabels = ["x"]\ninclude_pull_requests = true\n'
        'graphql_url = "https://elsewhere.example/graphql"\n'
        'modified_since = "2030-01-01T00:00:00Z"\ninclude_comments = false\n'
        '[sources.outline]\nurl = "https://elsewhere.example"\n'
        'collection_ids = ["abc"]\n'
        '[sources.notion]\npages = ["11111111-1111-1111-1111-111111111111"]\n'
        'exclude = ["22222222-2222-2222-2222-222222222222"]\n'
        "[sources.notion.database_filters."
        '"33333333-3333-3333-3333-333333333333"]\nproperty = "Status"\n'
    )
    config.write_text(text, encoding="utf-8")
    outline = '[sources.acme-notes]\ntype = "outline"\n'
    monkeypatch.setitem(
        __import__("indexed.eval.connector_wire", fromlist=["HOSTS"]).HOSTS,
        "outline",
        "app.getoutline.com",
    )
    wire._source_of["app.getoutline.com"] = "outline"

    _ok(_init(monkeypatch, _define(tmp_path / "r", GITHUB, outline, NOTION)))

    github = _manifest("acme-issues")["reader"]
    assert github["repos"] == ["harbor/courier-gateway"]
    assert (github["project"], github["state"], github["labels"]) == (None, "all", None)
    assert github["includePullRequests"] is False
    assert github["includeComments"] is False
    assert github["graphqlUrl"] == "https://api.github.com/graphql"
    notes = _manifest("acme-notes")["reader"]
    assert notes["baseUrl"] == "https://app.getoutline.com"
    assert notes["collectionIds"] is None
    notion = _manifest("acme-notion")["reader"]
    assert not any(
        notion[key]
        for key in ("pageIds", "databaseIds", "excludeIds", "databaseFilters")
    )
    assert config.read_text("utf-8") == text


def test_declared_notion_filters_replace_the_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    database = "b2000000-0000-4000-8000-0000000000db"
    config = get_global_root() / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "[sources.notion.database_filters."
        '"33333333-3333-3333-3333-333333333333"]\nproperty = "Status"\n',
        encoding="utf-8",
    )
    wiki = NOTION + (
        f'[sources.acme-notion.database_filters."{database}"]\nproperty = "Name"\n'
    )
    repo = _define(tmp_path / "r", wiki)

    _init(monkeypatch, repo)

    assert list(_manifest("acme-notion")["reader"]["databaseFilters"]) == [database]


def test_declared_slack_options_beat_the_users_and_changes_are_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    config = get_global_root() / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        '[sources.slack]\nchannels = ["social"]\nmax_threads = 1\n'
        'include_files = false\nurl = "https://slack-gov.com/api"\n',
        encoding="utf-8",
    )
    repo = _define(tmp_path / "r", SLACK)

    _ok(_init(monkeypatch, repo))

    reader = _manifest("acme-chat")["reader"]
    assert reader["channels"] == ["depot-floor", "it-help", "social"]
    assert (reader["maxThreads"], reader["includeFiles"]) == (500, True)
    assert reader["apiUrl"] == "https://slack.com/api"
    assert "up to date" in _ok(_init(monkeypatch, repo))

    _define(repo, SLACK + "include_files = false\n")
    _ok(_init(monkeypatch, repo, "--rebuild-changed"))
    assert _manifest("acme-chat")["reader"]["includeFiles"] is False

    _define(repo, SLACK.replace('"#it-help", ', ""))
    result = _init(monkeypatch, repo)
    assert result.exit_code == 1
    assert "already built from slack channels" in _out(result)


def test_a_saved_atlassian_email_does_not_break_other_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    config = get_global_root() / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[sources.jira]\nemail = "me@example.com"\n', encoding="utf-8")

    _ok(_init(monkeypatch, _define(tmp_path / "r", GITHUB)))


def test_an_updated_source_is_still_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    repo = _define(tmp_path / "r", *ALL)
    _ok(_init(monkeypatch, repo, *TRUST))
    before = {name: _manifest(name)["reader"] for name in NAMES}

    for name in NAMES:
        _ok(_run(monkeypatch, repo, "index", "update", name))

    assert {name: _manifest(name)["reader"] for name in NAMES} == before
    out = _ok(_init(monkeypatch, repo))
    assert all(f"{name}: up to date" in out for name in NAMES)


# --- changed --------------------------------------------------------------------


def test_a_changed_query_is_rebuilt_only_on_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    repo = _define(tmp_path / "r", JIRA)
    _ok(_init(monkeypatch, repo))
    before = _manifest("acme-jira")
    _define(repo, JIRA.replace("project = PAY", "project = OPS"))

    assert "--rebuild-changed" in _ok(_init(monkeypatch, repo))
    assert _manifest("acme-jira") == before

    _ok(_init(monkeypatch, repo, "--rebuild-changed"))

    assert _manifest("acme-jira")["reader"]["query"] == "project = OPS"


def test_a_rebuild_keeps_the_recorded_embedding_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
) -> None:
    repo = _define(tmp_path / "repo", JIRA)
    _ok(_init(monkeypatch, repo))
    recorded = _manifest("acme-jira")["engine"]["embedding"]
    (get_global_root() / "config.toml").write_text(
        '[core.v2.embedding]\nmodel_name = "BAAI/bge-base-en-v1.5"\n', "utf-8"
    )
    _define(repo, JIRA.replace("project = PAY", "project = PAY ORDER BY key"))

    _ok(_init(monkeypatch, repo, "--rebuild-changed"))

    assert _manifest("acme-jira")["engine"]["embedding"] == recorded


def test_a_failed_remote_rebuild_keeps_the_old_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    repo = _define(tmp_path / "r", CONFLUENCE)
    _ok(_init(monkeypatch, repo, *TRUST))
    before = _manifest("acme-wiki")
    _define(repo, CONFLUENCE.replace("space = HB", "space = OPS"))
    _reject(monkeypatch, "wiki.harbor.example")

    # The stored collection already uses this origin: no --trust-host needed.
    get_global_root().joinpath("trusted_hosts.json").unlink()
    result = _init(monkeypatch, repo, "--rebuild-changed")

    assert result.exit_code == 1 and "CONF_TOKEN" in _out(result)
    assert _manifest("acme-wiki") == before


# --- credentials ----------------------------------------------------------------


@pytest.mark.parametrize(
    "table, unset, named",
    [
        (GITHUB, ("GITHUB_TOKEN",), ("GITHUB_TOKEN",)),
        (JIRA, ("ATLASSIAN_TOKEN",), ("ATLASSIAN_TOKEN",)),
        (CONFLUENCE, ("CONF_TOKEN",), ("CONF_TOKEN", "CONF_PASSWORD")),
        (OUTLINE, ("OUTLINE_API_TOKEN",), ("OUTLINE_API_TOKEN",)),
        (NOTION, ("NOTION_TOKEN",), ("NOTION_TOKEN",)),
    ],
)
def test_a_missing_credential_is_named_and_nothing_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: list[str],
    table: str,
    unset: tuple[str, ...],
    named: tuple[str, ...],
):
    for name in unset:
        monkeypatch.delenv(name)

    result = _init(monkeypatch, _define(tmp_path / "r", table), *TRUST)

    out = _out(result)
    assert result.exit_code == 1, out
    assert all(name in out for name in named)
    assert "Aborted" not in out
    assert requested == []


def test_on_a_terminal_a_missing_credential_is_prompted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    monkeypatch.delenv("NOTION_TOKEN")
    _terminal(monkeypatch, True)
    monkeypatch.setattr(
        "indexed.cli.utils.prompts.secret", lambda *a, **k: "typed-token"
    )

    out = _ok(_init(monkeypatch, _define(tmp_path / "r", NOTION)))

    assert _built() == {"acme-notion"}
    assert "typed-token" not in out


def test_end_of_input_at_a_prompt_fails_only_that_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    monkeypatch.delenv("NOTION_TOKEN")
    _terminal(monkeypatch, True)

    def end(*args: Any, **kwargs: Any) -> str:
        raise EOFError

    monkeypatch.setattr("indexed.cli.utils.prompts.secret", end)

    result = _init(monkeypatch, _define(tmp_path / "r", NOTION, GITHUB))

    assert result.exit_code == 1
    assert "NOTION_TOKEN" in _out(result) and "Aborted" not in _out(result)
    assert _built() == {"acme-issues"}


@pytest.mark.parametrize("global_value", [None, False])
def test_only_the_users_global_config_can_turn_tls_verification_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wire: MockApis,
    global_value: bool | None,
):
    off = "[sources.github]\nverify_ssl = false\n"
    repo = _define(tmp_path / "r", GITHUB)
    (repo / ".indexed").mkdir()
    (repo / ".indexed" / "config.toml").write_text(off, encoding="utf-8")
    monkeypatch.setenv("INDEXED__SOURCES__GITHUB__VERIFY_SSL", "false")
    if global_value is False:
        get_global_root().mkdir(parents=True, exist_ok=True)
        (get_global_root() / "config.toml").write_text(off, encoding="utf-8")

    _ok(_init(monkeypatch, repo))

    assert _manifest("acme-issues")["reader"]["verifySsl"] is (global_value is None)


def test_a_token_typed_at_the_prompt_is_kept_outside_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    monkeypatch.delenv("NOTION_TOKEN")
    _terminal(monkeypatch, True)
    monkeypatch.setattr(
        "indexed.cli.utils.prompts.secret", lambda *a, **k: "typed-token"
    )
    repo = _define(tmp_path / "r", NOTION)
    (repo / ".indexed").mkdir()
    (repo / ".indexed" / "config.toml").write_text("", encoding="utf-8")

    _ok(_init(monkeypatch, repo))

    assert not (repo / ".indexed" / ".env").exists()
    assert "typed-token" in (get_global_root() / ".env").read_text("utf-8")


# --- trust ----------------------------------------------------------------------


def test_a_new_host_without_a_terminal_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: list[str]
):
    result = _init(monkeypatch, _define(tmp_path / "r", CONFLUENCE, GITHUB))

    out = _out(result)
    assert result.exit_code == 1, out
    assert "--trust-host wiki.harbor.example" in out
    assert _built() == {"acme-issues"}
    assert not any("wiki.harbor.example" in url for url in requested)


def test_an_approved_host_is_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    _ok(_init(monkeypatch, _define(tmp_path / "a", CONFLUENCE), *TRUST))
    other = CONFLUENCE.replace("acme-wiki", "other-wiki")

    _ok(_init(monkeypatch, _define(tmp_path / "b", other)))

    assert TrustedHosts().origins() == {"https://wiki.harbor.example"}


@pytest.mark.parametrize("answer", [True, False])
def test_on_a_terminal_a_new_host_is_asked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: list[str], answer: bool
):
    asked = _terminal(monkeypatch, answer)
    other = CONFLUENCE.replace("acme-wiki", "other-wiki")

    result = _init(monkeypatch, _define(tmp_path / "r", CONFLUENCE, other))

    assert len(asked) == 1
    message, kwargs = asked[0]
    assert message.split(" to ")[1].split(",")[0] == "https://wiki.harbor.example"
    assert "CONF_TOKEN" in message and "acme-wiki" in message
    assert kwargs["default"] is False
    assert result.exit_code == (0 if answer else 1)
    assert bool(requested) is answer
    assert bool(TrustedHosts().origins()) is answer


def test_simple_output_never_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: list[str]
):
    monkeypatch.chdir(_define(tmp_path / "r", CONFLUENCE))

    result = runner.invoke(app, ["--simple-output", "init", "--skip-model"])

    payload = json.loads(result.stdout)
    assert result.exit_code == 1
    assert "--trust-host" in payload["sources"][0]["detail"]
    assert requested == []


def test_a_repository_cannot_approve_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: list[str]
):
    repo = _define(tmp_path / "r", CONFLUENCE)
    local = repo / ".indexed"
    local.mkdir()
    (local / "trusted_hosts.json").write_text(
        '["https://wiki.harbor.example"]', "utf-8"
    )
    monkeypatch.setenv("INDEXED__TRUSTED_HOSTS", "https://wiki.harbor.example")

    assert _init(monkeypatch, repo).exit_code == 1
    assert requested == []


def test_a_github_url_path_cannot_borrow_a_trusted_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: list[str]
):
    evil = GITHUB + 'url = "https://evil.example/x.ghe.com"\n'

    result = _init(monkeypatch, _define(tmp_path / "r", evil))

    assert result.exit_code == 1 and "--trust-host" in _out(result)
    assert requested == []


@pytest.mark.parametrize(
    "value", ["https://user:pw@host", "host/path", "ftp://host", "host:99999", ""]
)
def test_a_bad_trust_host_is_refused_up_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
):
    result = _init(
        monkeypatch, _define(tmp_path / "r", CONFLUENCE), "--trust-host", value
    )

    assert result.exit_code == 2
    assert "pw" not in _out(result).replace("powershell", "")
    assert not (os.path.exists(_store() / "acme-wiki"))


# --- index create ----------------------------------------------------------------


@pytest.mark.parametrize(
    "args, named",
    [
        (("jira", "--url", "https://harbor-pay.atlassian.net"), "ATLASSIAN_EMAIL"),
        (("confluence", "--url", "https://wiki.harbor.example"), "CONF_TOKEN"),
        (("outline", "--url", "https://outline.harbor.example"), "OUTLINE_API_TOKEN"),
        (("notion",), "NOTION_TOKEN"),
    ],
)
def test_index_create_at_end_of_input_names_the_variable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: list[str],
    args: tuple[str, ...],
    named: str,
):
    for name in TOKENS:
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    query = ["--query", "x"] if args[0] in ("jira", "confluence") else []

    result = runner.invoke(
        app,
        ["index", "create", *args, "--collection", "c", *query],
        input="",
    )

    out = _out(result)
    assert result.exit_code == 1, out
    assert named in out and "Aborted" not in out
    assert requested == []


def test_index_create_with_a_bad_token_names_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: MockApis
):
    _reject(monkeypatch, "outline.harbor.example")

    result = _run(
        monkeypatch,
        tmp_path,
        "index",
        "create",
        "outline",
        "--url",
        "https://outline.harbor.example",
        "--collection",
        "c",
    )

    assert result.exit_code == 1
    assert "Check OUTLINE_API_TOKEN" in _out(result)
