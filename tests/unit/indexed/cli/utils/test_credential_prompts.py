"""End of input at a credential prompt, and the hints that name a variable."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer

from indexed.cli.utils import credentials
from indexed.config import ConfigService


@pytest.fixture(autouse=True)
def _no_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    for names in credentials.SOURCE_CREDENTIAL_ENV_VARS.values():
        for name in names.values():
            monkeypatch.setenv(name, "unset")
            monkeypatch.delenv(name)


class _Ended:
    def unsafe_ask(self) -> str:
        raise EOFError


@pytest.fixture(autouse=True)
def _end_of_input(monkeypatch: pytest.MonkeyPatch):
    import questionary

    monkeypatch.setattr(credentials.prompts, "can_prompt", lambda: True)
    for kind in ("text", "password", "confirm"):
        monkeypatch.setattr(questionary, kind, lambda *a, **k: _Ended())


@pytest.mark.parametrize(
    "source_type, named",
    [
        ("jiraCloud", "ATLASSIAN_EMAIL"),
        ("confluenceCloud", "ATLASSIAN_EMAIL"),
        ("jira", "JIRA_TOKEN"),
        ("confluence", "CONF_TOKEN"),
        ("outline", "OUTLINE_API_TOKEN"),
        ("notion", "NOTION_TOKEN"),
        ("slack", "SLACK_TOKEN"),
    ],
)
def test_end_of_input_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source_type: str,
    named: str,
):
    errors: list[str] = []
    monkeypatch.setattr(credentials, "print_error", errors.append)

    with pytest.raises(typer.Exit) as stopped:
        credentials.ensure_credentials_for_source(
            source_type, ConfigService(), namespace=f"sources.{source_type}"
        )

    assert stopped.value.exit_code == 1
    assert named in errors[0]


@pytest.mark.parametrize(
    "field, named",
    [("token", "CONF_TOKEN"), ("login", "CONF_LOGIN"), ("password", "CONF_PASSWORD")],
)
def test_end_of_input_at_a_field_prompt_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, field: str, named: str
):
    errors: list[str] = []
    monkeypatch.setattr(credentials, "print_error", errors.append)

    with pytest.raises(typer.Exit):
        credentials.prompt_credential_field(
            field, {}, ConfigService(), "sources.confluence", "confluence"
        )

    assert named in errors[0]


def test_a_rejected_status_anywhere_in_the_chain_names_the_variable():
    class Rejected(Exception):
        status_code = 401

    try:
        try:
            raise Rejected
        except Rejected as cause:
            raise RuntimeError("create failed") from cause
    except RuntimeError as error:
        assert credentials.auth_hint("outline", error) == "Check OUTLINE_API_TOKEN."
    assert credentials.auth_hint("outline", RuntimeError("no")) == ""
