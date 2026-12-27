"""Tests for knowledge create commands."""

import json
import re
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch
import pytest
import typer
from typer.testing import CliRunner

from indexed.cli.utils import prompts
from indexed.cli.app import app
from indexed.config.service import get_config, reload
from indexed.connectors.notion import connector as notion_connector
from indexed.connectors.notion.notion_document_reader import NotionDocumentReader
from tests.unit.indexed.connectors.notion.fake_notion import FakeNotion
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding
from indexed.cli.knowledge.commands.create import (
    _is_cloud,
    create_files,
    create_jira,
    create_confluence,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def text_prompt(monkeypatch):
    """A person at a terminal whose typed answers the test sets."""
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    text = Mock(return_value="")
    monkeypatch.setattr(prompts, "text", text)
    return text


@pytest.fixture
def declined(monkeypatch):
    """A person at a terminal who answers no."""
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    confirm = Mock(return_value=False)
    monkeypatch.setattr(prompts, "confirm", confirm)
    return confirm


def test_files_prompt_shows_compact_workspace_context(tmp_path):
    import os
    import subprocess
    import sys

    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "work[space]"
    workspace.mkdir()
    selection = workspace / "indexed.toml"
    definition = 'version = 1\n\n[collections]\nuse = ["wiki", "issues", "code"]\n'
    selection.write_text(definition, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "indexed.cli.app", "create", "files"],
        cwd=workspace,
        env={**os.environ, "HOME": str(home), "COLUMNS": "80", "TERM": "dumb"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1, result.stdout
    assert result.stdout.splitlines()[:6] == [
        "⌜▪⌟ Files  Create collection",
        "  Storage    Global (~/.indexed)",
        "  Workspace  indexed.toml",
        "! Missing    wiki, issues, code",
        "",
        "✗ Error  Missing path: pass --path.",
    ]
    assert not (home / ".indexed" / "data" / "collections").exists()
    assert selection.read_text(encoding="utf-8") == definition


def test_declined_overwrite_keeps_index_and_skips_credential_setup(
    tmp_path, monkeypatch, seed_v2_collection, declined
):
    from typer.testing import CliRunner

    from indexed.cli.app import app
    from indexed.config import reload

    workspace = tmp_path / "workspace[archive]"
    collection = workspace / ".indexed" / "data" / "collections" / "jira"
    seed_v2_collection(
        collection.parent, collection.name, reader_type="jiraCloud", documents=[]
    )
    manifest = collection / "manifest.json"
    before = manifest.read_bytes()
    env_file = workspace / ".indexed" / ".env"
    env_file.write_text("OTHER_KEY=keep-this\n", encoding="utf-8")
    # Echo the question so its place in the output can be checked.
    declined.side_effect = lambda message: print(message) or False
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("OTHER_KEY", "existing")
    monkeypatch.delenv("ATLASSIAN_TOKEN", raising=False)
    monkeypatch.delenv("ATLASSIAN_EMAIL", raising=False)

    reload()
    try:
        result = CliRunner(env={"COLUMNS": "48"}).invoke(
            app,
            ["--local", "index", "create", "jira", "--url", "https://x.atlassian.net"],
        )
    finally:
        reload()

    assert result.exit_code == 0, result.output
    declined.assert_called_once_with("Overwrite?")
    assert result.output.index(str(collection)) < result.output.index("Overwrite?")
    assert "Cancelled" in result.output
    assert "Credentials Required" not in result.output
    assert manifest.read_bytes() == before
    assert env_file.read_text(encoding="utf-8") == "OTHER_KEY=keep-this\n"


def test_force_create_cannot_replace_legacy_collection(tmp_path, monkeypatch):
    from indexed.cli.app import app
    from indexed.core.errors import LegacyCollectionError
    from typer.testing import CliRunner

    monkeypatch.chdir(tmp_path)
    collection = tmp_path / ".indexed" / "data" / "collections" / "legacy"
    collection.mkdir(parents=True)
    original = b'{"reader":{"type":"localFiles"}}'
    (collection / "manifest.json").write_bytes(original)
    result = CliRunner().invoke(
        app,
        [
            "--local",
            "index",
            "create",
            "files",
            "-c",
            "legacy",
            "--path",
            ".",
            "--force",
        ],
    )
    assert result.exit_code == 1
    assert isinstance(result.exception, LegacyCollectionError)
    assert "indexed --local index create" in str(result.exception)
    assert (collection / "manifest.json").read_bytes() == original


class TestIsCloud:
    """Test _is_cloud function."""

    def test_cloud_url_returns_true(self):
        """Should return True for cloud URLs ending with .atlassian.net."""
        assert _is_cloud("https://company.atlassian.net") is True
        assert _is_cloud("https://mycompany.atlassian.net") is True
        assert _is_cloud("http://test.atlassian.net") is True

    def test_server_url_returns_false(self):
        """Should return False for server URLs."""
        assert _is_cloud("https://jira.company.com") is False
        assert _is_cloud("http://localhost:8080") is False
        assert _is_cloud("https://confluence.example.org") is False

    def test_empty_url_returns_false(self):
        """Should return False for empty string."""
        assert _is_cloud("") is False

    def test_partial_match_returns_false(self):
        """Should return False if .atlassian.net is not at the end."""
        assert _is_cloud("https://atlassian.net.example.com") is False
        assert _is_cloud("atlassian.net") is False

    def test_trailing_slash_and_whitespace_still_detected_as_cloud(self):
        """E6: normalize whitespace + trailing slash; detect on parsed host."""
        assert _is_cloud("https://x.atlassian.net/ ") is True
        assert _is_cloud("  https://company.atlassian.net  ") is True
        assert _is_cloud("https://company.atlassian.net/") is True

    def test_case_insensitive_host_detected_as_cloud(self):
        """Host comparison must not be case-sensitive."""
        assert _is_cloud("https://COMPANY.ATLASSIAN.NET") is True


class TestCreateFiles:
    """Test create_files command."""

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_calls_execute_with_correct_params(
        self, mock_config_service, mock_execute
    ):
        """Should call execute_create_command with Files-specific parameters."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        # Call the command function directly (bypassing typer)
        create_files(
            collection="test-files",
            path="/test/path",
            include=["*.md"],
            exclude=["*.tmp"],
            fail_fast=True,
            use_cache=False,
            force=True,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        # Verify execute_create_command was called
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs

        assert call_kwargs["collection"] == "test-files"
        assert call_kwargs["source_type"] == "localFiles"
        assert call_kwargs["use_cache"] is False
        assert call_kwargs["force"] is True

        # Verify CLI overrides were passed correctly
        cli_overrides = call_kwargs["cli_overrides"]
        assert cli_overrides["path"] == "/test/path"
        assert cli_overrides["include_patterns"] == ["*.md"]
        assert cli_overrides["exclude_patterns"] == ["*.tmp"]
        assert cli_overrides["fail_fast"] is True

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_with_defaults(self, mock_config_service, mock_execute):
        """Should work with default parameters."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        create_files(
            collection="files",
            path=None,
            include=None,
            exclude=None,
            fail_fast=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        # Should only have empty dict or minimal overrides
        assert "path" not in cli_overrides or cli_overrides["path"] is None

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_omits_respect_gitignore_when_flag_unset(
        self, mock_config_service, mock_execute
    ):
        """R9: when --gitignore/--no-gitignore is not passed
        on the CLI, cli_overrides must not contain respect_gitignore at all —
        otherwise it always beats config.toml's sources.files.respect_gitignore."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        create_files(
            collection="files",
            path=None,
            include=None,
            exclude=None,
            fail_fast=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert "respect_gitignore" not in cli_overrides

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_threads_engine_flag(self, mock_config_service, mock_execute):
        """core-v2-discoverability/1: --engine on `create files` reaches
        execute_create_command unchanged (raw) — _create_helpers normalizes it."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        create_files(
            collection="test-files",
            path="/test/path",
            include=None,
            exclude=None,
            fail_fast=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
            engine="v2",
        )

        mock_execute.assert_called_once()
        assert mock_execute.call_args.kwargs["engine"] == "v2"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_engine_defaults_to_none(
        self, mock_config_service, mock_execute
    ):
        """When --engine is not passed, the flag threads through as None
        (root-level context resolution is unaffected)."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        create_files(
            collection="test-files",
            path="/test/path",
            include=None,
            exclude=None,
            fail_fast=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        assert mock_execute.call_args.kwargs["engine"] is None

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_files_explicit_no_respect_gitignore_is_honored(
        self, mock_config_service, mock_execute
    ):
        """R9: an explicit --no-gitignore (False) is a legitimate
        choice and must still reach cli_overrides — the guard must be
        `is not None`, not truthiness."""
        mock_config = Mock()
        mock_config_service.return_value = mock_config

        create_files(
            collection="files",
            path=None,
            include=None,
            exclude=None,
            fail_fast=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
            respect_gitignore=False,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert cli_overrides["respect_gitignore"] is False


class TestCreateJira:
    """Test create_jira command."""

    @pytest.mark.parametrize(
        "url,expected_source_type",
        [
            ("https://company.atlassian.net", "jiraCloud"),
            ("https://jira.company.com", "jira"),
        ],
        ids=["cloud_detection", "server_detection"],
    )
    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_jira_detects_cloud_vs_server(
        self,
        mock_console,
        mock_verbose,
        mock_config_service,
        mock_execute,
        url,
        expected_source_type,
    ):
        """Should detect cloud vs server based on URL."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_jira(
            collection="test-jira",
            url=url,
            jql="project = TEST",
            email=None,
            token=None,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["source_type"] == expected_source_type

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_jira_prompts_for_url_when_missing(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should prompt for URL when not provided."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = "https://company.atlassian.net"

        create_jira(
            collection="test-jira",
            url=None,
            jql=None,
            email=None,
            token=None,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        # Should have prompted for URL
        text_prompt.assert_called()
        mock_execute.assert_called_once()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.print_error")
    def test_create_jira_exits_on_empty_url(
        self,
        mock_print_error,
        mock_console,
        mock_verbose,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        """Should exit with error when URL is empty after prompt."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = ""  # Empty URL

        with pytest.raises(typer.Exit):
            create_jira(
                collection="test-jira",
                url=None,
                jql=None,
                email=None,
                token=None,
                use_cache=True,
                force=False,
                verbose=False,
                json_logs=False,
                log_level=None,
            )

        mock_print_error.assert_called()
        mock_execute.assert_not_called()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_jira_threads_engine_flag(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """core-v2-discoverability/1: --engine on `create jira` reaches
        execute_create_command unchanged (raw)."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_jira(
            collection="test-jira",
            url="https://company.atlassian.net",
            jql="project = TEST",
            email=None,
            token=None,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
            engine="v2",
        )

        mock_execute.assert_called_once()
        assert mock_execute.call_args.kwargs["engine"] == "v2"


class TestCreateConfluence:
    """Test create_confluence command."""

    @pytest.mark.parametrize(
        "url,expected_source_type",
        [
            ("https://company.atlassian.net", "confluenceCloud"),
            ("https://confluence.company.com", "confluence"),
        ],
        ids=["cloud_detection", "server_detection"],
    )
    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_confluence_detects_cloud_vs_server(
        self,
        mock_console,
        mock_verbose,
        mock_config_service,
        mock_execute,
        url,
        expected_source_type,
    ):
        """Should detect cloud vs server based on URL."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_confluence(
            collection="test-confluence",
            url=url,
            cql="type=page",
            email=None,
            token=None,
            read_all_comments=True,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["source_type"] == expected_source_type

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.print_error")
    def test_create_confluence_exits_on_empty_url(
        self,
        mock_print_error,
        mock_console,
        mock_verbose,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        """Should exit with error when URL is empty after prompt."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = ""

        with pytest.raises(typer.Exit):
            create_confluence(
                collection="test-confluence",
                url=None,
                cql=None,
                email=None,
                token=None,
                read_all_comments=True,
                use_cache=True,
                force=False,
                verbose=False,
                json_logs=False,
                log_level=None,
            )

        mock_print_error.assert_called()
        mock_execute.assert_not_called()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_confluence_omits_read_all_comments_when_flag_unset(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """R9: when --read-all-comments/--first-level-comments is not passed,
        cli_overrides must not contain read_all_comments — otherwise it
        always beats config.toml's sources.confluence.read_all_comments."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_confluence(
            collection="test-confluence",
            url="https://company.atlassian.net",
            cql="type=page",
            email=None,
            token=None,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert "read_all_comments" not in cli_overrides

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_confluence_explicit_first_level_comments_is_honored(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """R9: explicit --first-level-comments (False) is a legitimate
        choice and must still reach cli_overrides."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_confluence(
            collection="test-confluence",
            url="https://company.atlassian.net",
            cql="type=page",
            email=None,
            token=None,
            read_all_comments=False,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert cli_overrides["read_all_comments"] is False

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_confluence_threads_engine_flag(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """core-v2-discoverability/1: --engine on `create confluence` reaches
        execute_create_command unchanged (raw)."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_confluence(
            collection="test-confluence",
            url="https://company.atlassian.net",
            cql="type=page",
            email=None,
            token=None,
            read_all_comments=True,
            use_cache=True,
            force=False,
            verbose=False,
            json_logs=False,
            log_level=None,
            engine="v2",
        )

        mock_execute.assert_called_once()
        assert mock_execute.call_args.kwargs["engine"] == "v2"


def _capture_prompt_fn(create_fn, create_kwargs, mock_config_service, mock_execute):
    """Helper: call a create command, capture the prompt_missing_fields callback."""
    captured = {}

    def capture_kwargs(**kwargs):
        captured.update(kwargs)

    mock_execute.side_effect = capture_kwargs
    mock_config = Mock()
    mock_config_service.return_value = mock_config
    create_fn(**create_kwargs)
    return captured.get("prompt_missing_fields"), mock_config


class TestPromptMissingFilesFields:
    """Test the prompt_missing_files_fields callback's output behaviour.

    The function receives a validation object with .missing fields and
    populates validation.present with user-supplied values. We test what
    ends up in validation.present for various field types — that is the
    observable contract: given the user types X, the result is Y.
    """

    _default_kwargs = dict(
        collection="test",
        path=None,
        include=None,
        exclude=None,
        fail_fast=False,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_no_missing_fields_leaves_present_unchanged(
        self, mock_console, mock_config_service, mock_execute
    ):
        """When validation.missing is empty, present stays empty."""
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(missing=[], field_info={}, present={})
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present == {}

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_user_input_for_path_stored_in_present(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "/my/path"
        validation = SimpleNamespace(
            missing=["path"], field_info={"path": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["path"] == "/my/path"

        # E4: the prompted value goes to the in-memory overlay only — never
        # persisted to config.toml.
        mock_config.set_overlay.assert_called_once_with(
            "sources.files.path", "/my/path"
        )
        mock_config.set_value.assert_not_called()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.print_error")
    def test_empty_path_input_is_rejected(
        self,
        mock_print_error,
        mock_console,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        """E5: pressing Enter at the path prompt must be rejected, not
        silently accepted as '' (which equals Path('.') and would index the
        CWD)."""
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = ""
        validation = SimpleNamespace(
            missing=["path"], field_info={"path": {}}, present={}
        )
        with pytest.raises(typer.Exit):
            prompt_fn(validation, mock_config, "sources.files")

        mock_print_error.assert_called()
        assert "path" not in validation.present

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_relative_path_input_normalized_to_absolute(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        """E7: the prompted path is normalized (expanduser + resolve) via the
        shared helper, so it is stored absolute."""
        import os
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "./relative/docs"
        validation = SimpleNamespace(
            missing=["path"], field_info={"path": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert os.path.isabs(validation.present["path"])

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_include_patterns_split_by_comma(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "*.md, *.py"
        validation = SimpleNamespace(
            missing=["include_patterns"],
            field_info={"include_patterns": {}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["include_patterns"] == ["*.md", "*.py"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_empty_include_patterns_defaults_to_match_all(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = ""
        validation = SimpleNamespace(
            missing=["include_patterns"],
            field_info={"include_patterns": {}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["include_patterns"] == ["*"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_exclude_patterns_split_by_comma(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "*.log, *.tmp"
        validation = SimpleNamespace(
            missing=["exclude_patterns"],
            field_info={"exclude_patterns": {}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["exclude_patterns"] == ["*.log", "*.tmp"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_empty_exclude_patterns_defaults_to_empty_list(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = ""
        validation = SimpleNamespace(
            missing=["exclude_patterns"],
            field_info={"exclude_patterns": {}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["exclude_patterns"] == []

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_yes_input_for_fail_fast_sets_true(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "yes"
        validation = SimpleNamespace(
            missing=["fail_fast"], field_info={"fail_fast": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["fail_fast"] is True

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_no_input_for_fail_fast_sets_false(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "no"
        validation = SimpleNamespace(
            missing=["fail_fast"], field_info={"fail_fast": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["fail_fast"] is False

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_unknown_field_uses_generic_prompt(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "custom_value"
        validation = SimpleNamespace(
            missing=["some_field"], field_info={"some_field": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["some_field"] == "custom_value"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    def test_verbose_mode_still_populates_present(
        self, mock_verbose, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from types import SimpleNamespace

        mock_verbose.return_value = True
        prompt_fn, mock_config = _capture_prompt_fn(
            create_files, self._default_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "/verbose/path"
        validation = SimpleNamespace(
            missing=["path"], field_info={"path": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.files")
        assert validation.present["path"] == "/verbose/path"


class TestPromptMissingJiraFields:
    """Test prompt_missing_jira_fields callback: given user input, result is stored correctly."""

    _jira_kwargs = dict(
        collection="test-jira",
        url="https://company.atlassian.net",
        jql=None,
        email=None,
        token=None,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_only_url_missing_leaves_present_empty(
        self, mock_console, mock_config_service, mock_execute
    ):
        """url is handled separately; if it's the only missing field, nothing is prompted."""
        from types import SimpleNamespace

        prompt_fn, mock_config = _capture_prompt_fn(
            create_jira, self._jira_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(missing=["url"], field_info={}, present={})
        prompt_fn(validation, mock_config, "sources.jira")
        assert validation.present == {}

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.is_credential_field")
    def test_jql_query_input_stored_in_present(
        self,
        mock_is_credential,
        mock_console,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        from types import SimpleNamespace

        mock_is_credential.return_value = False
        prompt_fn, mock_config = _capture_prompt_fn(
            create_jira, self._jira_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "project = PROJ"
        validation = SimpleNamespace(
            missing=["query"], field_info={"query": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.jira")
        assert validation.present["query"] == "project = PROJ"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.is_credential_field")
    def test_unknown_field_uses_generic_prompt(
        self,
        mock_is_credential,
        mock_console,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        from types import SimpleNamespace

        mock_is_credential.return_value = False
        prompt_fn, mock_config = _capture_prompt_fn(
            create_jira, self._jira_kwargs, mock_config_service, mock_execute
        )
        text_prompt.return_value = "some_value"
        validation = SimpleNamespace(
            missing=["custom_field"], field_info={"custom_field": {}}, present={}
        )
        prompt_fn(validation, mock_config, "sources.jira")
        assert validation.present["custom_field"] == "some_value"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.is_credential_field")
    @patch("indexed.cli.knowledge.commands.create.prompt_credential_field")
    def test_credential_field_value_stored_in_present(
        self,
        mock_prompt_cred,
        mock_is_credential,
        mock_console,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        from types import SimpleNamespace

        mock_is_credential.return_value = True
        mock_prompt_cred.return_value = "secret-token"
        prompt_fn, mock_config = _capture_prompt_fn(
            create_jira, self._jira_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(
            missing=["api_token"],
            field_info={"api_token": {"sensitive": True}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.jira")
        assert validation.present["api_token"] == "secret-token"


class TestCreateModuleGetattr:
    """Lazy __getattr__ in create module returns the correctly loaded object."""

    def test_source_config_lazy_load_returns_class(self):
        import indexed.core.engine as engine_facade
        import indexed.cli.knowledge.commands.create as create_mod

        MockSourceConfig = Mock()
        # create.py resolves SourceConfig through the core facade (core.engine).
        with patch.object(engine_facade, "SourceConfig", MockSourceConfig, create=True):
            result = create_mod.__getattr__("SourceConfig")
        assert result is MockSourceConfig


@pytest.mark.unit
class TestCreateOutline:
    """Test create_outline command."""

    _default_kwargs = dict(
        collection="outline",
        url=None,
        token=None,
        collection_id=None,
        include_attachments=True,
        ocr=True,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
        local=False,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_with_explicit_url(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should call execute_create_command with outline source type."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(**{**self._default_kwargs, "url": "https://app.getoutline.com"})

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["source_type"] == "outline"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_prompts_for_url_when_missing(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should prompt for URL and default to Cloud if Enter is pressed."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = ""  # User presses Enter → use default Cloud URL

        create_outline(**self._default_kwargs)

        text_prompt.assert_called()
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert (
            call_kwargs["progress_message"]
            == "Connecting to https://app.getoutline.com"
        )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_uses_provided_url(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should use self-hosted URL without prompting."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(
            **{**self._default_kwargs, "url": "https://outline.mycompany.com"}
        )

        text_prompt.assert_not_called()
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert (
            call_kwargs["progress_message"]
            == "Connecting to https://outline.mycompany.com"
        )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_token_added_to_cli_overrides(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should include api_token in cli_overrides when token is provided."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(
            **{
                **self._default_kwargs,
                "url": "https://app.getoutline.com",
                "token": "my-token",
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["api_token"] == "my-token"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_collection_ids_passed(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should convert tuple of collection IDs to list in cli_overrides."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(
            **{
                **self._default_kwargs,
                "url": "https://app.getoutline.com",
                "collection_id": ["col-1", "col-2"],
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["collection_ids"] == ["col-1", "col-2"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_url_from_config(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should use URL from config when CLI URL not provided."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = "https://outline.configured.com"
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(**self._default_kwargs)

        text_prompt.assert_not_called()
        mock_execute.assert_called_once()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_custom_url_prompts(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should use user-entered custom URL when provided at prompt."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = "https://wiki.myorg.com"

        create_outline(**self._default_kwargs)

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["progress_message"] == "Connecting to https://wiki.myorg.com"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_omits_attachments_and_ocr_when_flags_unset(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """R9: when --include-attachments/--no-include-attachments and
        --ocr/--no-ocr are not passed, cli_overrides must not contain
        include_attachments/ocr_enabled — otherwise they always beat
        config.toml's sources.outline values."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        kwargs = {
            k: v
            for k, v in self._default_kwargs.items()
            if k not in ("include_attachments", "ocr")
        }
        kwargs["url"] = "https://app.getoutline.com"

        create_outline(**kwargs)

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert "include_attachments" not in cli_overrides
        assert "ocr_enabled" not in cli_overrides

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_explicit_false_flags_are_honored(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """R9: explicit --no-include-attachments/--no-ocr (False) are
        legitimate choices and must still reach cli_overrides."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(
            **{
                **self._default_kwargs,
                "url": "https://app.getoutline.com",
                "include_attachments": False,
                "ocr": False,
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        cli_overrides = call_kwargs.get("cli_overrides", {})
        assert cli_overrides["include_attachments"] is False
        assert cli_overrides["ocr_enabled"] is False

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_outline_threads_engine_flag(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """core-v2-discoverability/1: --engine on `create outline` reaches
        execute_create_command unchanged (raw)."""
        from indexed.cli.knowledge.commands.create import create_outline

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_outline(
            **{
                **self._default_kwargs,
                "url": "https://app.getoutline.com",
                "engine": "v2",
            }
        )

        mock_execute.assert_called_once()
        assert mock_execute.call_args.kwargs["engine"] == "v2"


@pytest.mark.unit
class TestCreateGithub:
    """Test create_github command."""

    _default_kwargs = dict(
        collection="github",
        host=None,
        repo=None,
        project=None,
        token=None,
        state=None,
        label=None,
        include_pull_requests=None,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
        local=False,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_with_explicit_host(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should call execute_create_command with github source type."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(**{**self._default_kwargs, "host": "github.example.com"})

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["source_type"] == "github"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_single_repo_passed_through(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should convert single --repo into a one-item list in cli_overrides."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{
                **self._default_kwargs,
                "host": "github.com",
                "repo": ["octo/hello"],
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["repos"] == ["octo/hello"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_multiple_repos_passed_through(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should convert repeated --repo into a list in cli_overrides."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{
                **self._default_kwargs,
                "host": "github.com",
                "repo": ["octo/hello", "octo/world"],
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["repos"] == ["octo/hello", "octo/world"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_project_passed_through(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should include project in cli_overrides when provided."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{**self._default_kwargs, "host": "github.com", "project": "octo/12"}
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["project"] == "octo/12"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_token_passed_through(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should include token in cli_overrides when provided."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{**self._default_kwargs, "host": "github.com", "token": "ghp_test"}
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["token"] == "ghp_test"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_default_host_is_github_com(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should prompt for host and default to github.com if Enter is pressed."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = (
            ""  # User presses Enter -> use default github.com host
        )

        create_github(**self._default_kwargs)

        text_prompt.assert_called()
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["host"] == "github.com"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_explicit_host_used_without_prompting(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should use an explicit self-hosted/GHE host without prompting."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(**{**self._default_kwargs, "host": "github.mycompany.com"})

        text_prompt.assert_not_called()
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["host"] == "github.mycompany.com"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_state_override(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should include state in cli_overrides when provided."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{**self._default_kwargs, "host": "github.com", "state": "closed"}
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["state"] == "closed"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_label_override(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should convert repeated --label into a list in cli_overrides."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{
                **self._default_kwargs,
                "host": "github.com",
                "label": ["bug", "urgent"],
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["labels"] == ["bug", "urgent"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_include_pull_requests_override(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should include include_pull_requests in cli_overrides when explicitly set."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{
                **self._default_kwargs,
                "host": "github.com",
                "include_pull_requests": True,
            }
        )

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["include_pull_requests"] is True

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_omits_include_pull_requests_when_unset(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """When --include-pull-requests/--no-include-pull-requests is not passed,
        cli_overrides must not contain include_pull_requests — otherwise it
        always beats config.toml's sources.github value."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(**{**self._default_kwargs, "host": "github.com"})

        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert "include_pull_requests" not in call_kwargs["cli_overrides"]

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_host_from_config_not_prompted(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """task-8 review finding 2 regression: a configured
        [sources.github] host must be read via source_path_key ("host"), not
        a hardcoded "url" key — else it's silently dropped, the CLI falls
        through to a prompt, and pressing Enter overwrites it with
        github.com."""
        from indexed.cli.knowledge.commands._create_commands import create_github

        mock_config = Mock()
        mock_config.get.side_effect = lambda key: (
            "github.mycompany.com" if key == "sources.github.host" else None
        )
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(**self._default_kwargs)  # host=None on the CLI

        text_prompt.assert_not_called()
        mock_execute.assert_called_once()
        call_kwargs = mock_execute.call_args.kwargs
        assert call_kwargs["cli_overrides"]["host"] == "github.mycompany.com"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_github_token_reaches_credential_env_var(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """task-8 review finding 1 regression: --token must reach GITHUB_TOKEN
        via apply_cli_credential_overrides. execute_create_command is mocked
        out here (as in the rest of this class), so drive the real
        credential-override seam it would otherwise call, proving --token
        does not get silently discarded before GitHubConnector sees it."""
        import os

        from indexed.cli.knowledge.commands._create_commands import create_github
        from indexed.cli.utils.credentials import apply_cli_credential_overrides

        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        create_github(
            **{
                **self._default_kwargs,
                "host": "github.com",
                "token": "ghp_test",
            }
        )

        mock_execute.assert_called_once()
        cli_overrides = mock_execute.call_args.kwargs["cli_overrides"]
        assert cli_overrides["token"] == "ghp_test"

        # patch.dict restores os.environ exactly on exit, so the token written
        # below cannot leak into later tests in this process.
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GITHUB_TOKEN", None)
            apply_cli_credential_overrides("github", cli_overrides)
            assert os.environ["GITHUB_TOKEN"] == "ghp_test"


@pytest.mark.unit
class TestPromptMissingOutlineFields:
    """Test the prompt_missing_outline_fields callback captured from create_outline."""

    _default_kwargs = dict(
        collection="outline",
        url="https://app.getoutline.com",
        token=None,
        collection_id=None,
        include_attachments=True,
        ocr=True,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
        local=False,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_no_missing_fields_is_noop(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should return immediately when no fields are missing."""
        from types import SimpleNamespace
        from indexed.cli.knowledge.commands.create import create_outline

        prompt_fn, mock_config = _capture_prompt_fn(
            create_outline, self._default_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(missing=[], field_info={}, present={})
        prompt_fn(validation, mock_config, "sources.outline")

        text_prompt.assert_not_called()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_url_excluded_from_missing_fields(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should skip 'url' even if listed in missing fields."""
        from types import SimpleNamespace
        from indexed.cli.knowledge.commands.create import create_outline

        prompt_fn, mock_config = _capture_prompt_fn(
            create_outline, self._default_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(missing=["url"], field_info={}, present={})
        prompt_fn(validation, mock_config, "sources.outline")

        text_prompt.assert_not_called()

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    @patch("indexed.cli.knowledge.commands.create.prompt_credential_field")
    def test_credential_field_delegates_to_prompt_credential_field(
        self,
        mock_prompt_cred,
        mock_console,
        mock_verbose,
        mock_config_service,
        mock_execute,
        text_prompt,
    ):
        """Should call prompt_credential_field for credential fields like api_token."""
        from types import SimpleNamespace
        from indexed.cli.knowledge.commands.create import create_outline

        mock_prompt_cred.return_value = "secret-token"
        prompt_fn, mock_config = _capture_prompt_fn(
            create_outline, self._default_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(
            missing=["api_token"],
            field_info={"api_token": {"sensitive": True}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.outline")

        mock_prompt_cred.assert_called_once()
        assert validation.present["api_token"] == "secret-token"

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_non_credential_field_uses_console_input(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Should prompt for non-credential fields."""
        from types import SimpleNamespace
        from indexed.cli.knowledge.commands.create import create_outline

        text_prompt.return_value = "some-value"
        prompt_fn, mock_config = _capture_prompt_fn(
            create_outline, self._default_kwargs, mock_config_service, mock_execute
        )
        validation = SimpleNamespace(
            missing=["custom_field"],
            field_info={"custom_field": {}},
            present={},
        )
        prompt_fn(validation, mock_config, "sources.outline")

        text_prompt.assert_called()
        assert validation.present["custom_field"] == "some-value"


@pytest.mark.unit
class TestBuildOutlineSourceConfig:
    """Test the build_outline_source_config callback captured from create_outline."""

    _default_kwargs = dict(
        collection="outline",
        url="https://app.getoutline.com",
        token=None,
        collection_id=None,
        include_attachments=True,
        ocr=True,
        use_cache=True,
        force=False,
        verbose=False,
        json_logs=False,
        log_level=None,
        local=False,
    )

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_build_source_config_creates_outline_config(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Should build SourceConfig with outline type and correct URL."""
        from indexed.cli.knowledge.commands.create import create_outline

        captured: dict = {}

        def capture_kwargs(**kwargs: object) -> None:
            captured.update(kwargs)

        mock_execute.side_effect = capture_kwargs
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        MockSourceConfig = Mock(return_value=Mock())
        import indexed.core.engine as engine_facade

        with patch.object(engine_facade, "SourceConfig", MockSourceConfig, create=True):
            create_outline(**self._default_kwargs)

        build_fn = captured.get("build_source_config")
        assert build_fn is not None

        present = {"url": "https://app.getoutline.com", "collection_ids": ["col-1"]}
        with patch.object(engine_facade, "SourceConfig", MockSourceConfig, create=True):
            build_fn(present, "my-outline")

        MockSourceConfig.assert_called_once()
        call_kwargs = MockSourceConfig.call_args.kwargs
        assert call_kwargs["name"] == "my-outline"
        assert call_kwargs["base_url_or_path"] == "https://app.getoutline.com"


class TestStorageIndicatorOrdering:
    """Verify indicator prints before connector header/prompts (critical-bugs/4)."""

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_jira_indicator_before_configuration_heading(
        self, mock_console, mock_verbose, mock_config_service, mock_execute, text_prompt
    ):
        """Indicator must appear before the Jira create heading."""
        mock_config = Mock()
        mock_config.get.return_value = None
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False
        text_prompt.return_value = "https://jira.example.com"

        call_order: list[str] = []

        def track_display(console_arg, **kwargs):
            call_order.append("indicator")

        def track_print(*args, **kwargs):
            if args and "Jira  Create collection" in str(args[0]):
                call_order.append("heading")

        mock_console.print.side_effect = track_print

        with patch(
            "indexed.cli.utils.storage_info.display_storage_mode_for_command",
            side_effect=track_display,
        ):
            create_jira(
                collection="test-jira",
                url=None,
                jql=None,
                email=None,
                token=None,
                use_cache=True,
                force=False,
                verbose=False,
                json_logs=False,
                log_level=None,
            )

        assert "indicator" in call_order, "indicator never printed"
        assert "heading" in call_order, "heading never printed"
        assert call_order.index("indicator") < call_order.index("heading")

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.is_verbose_mode")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_indicator_printed_exactly_once(
        self, mock_console, mock_verbose, mock_config_service, mock_execute
    ):
        """Indicator not duplicated — execute_create_command no longer calls it."""
        mock_config = Mock()
        mock_config.get.return_value = "https://jira.example.com"
        mock_config_service.return_value = mock_config
        mock_verbose.return_value = False

        with patch(
            "indexed.cli.utils.storage_info.display_storage_mode_for_command"
        ) as mock_display:
            create_jira(
                collection="test-jira",
                url="https://jira.example.com",
                jql="project = TEST",
                email=None,
                token=None,
                use_cache=True,
                force=False,
                verbose=False,
                json_logs=False,
                log_level=None,
            )

        mock_display.assert_called_once()


class TestCreateFailureConfigRestore:
    """Review Finding 1 (foundation/6b): a failed create must leave
    config.toml byte-identical to before the run, even when a credential
    (Jira Cloud email) was interactively prompted and persisted to disk
    (``ensure_atlassian_cloud_credentials`` writes it via
    ``set_value(..., sensitive=False)``) before the create itself failed.

    This is distinct from bug E4 (CLI-override overlay, e.g. --path/--url):
    E4 already keeps those in-memory-only. This covers the credential-prompt
    write path, which goes straight to config.toml regardless of the E4 fix.
    """

    @patch("indexed.cli.knowledge.commands._create_helpers.svc_create")
    def test_failed_jira_create_restores_config_toml(
        self, mock_svc_create, local_workspace, text_prompt
    ):
        from typer.testing import CliRunner

        from indexed.cli.app import app

        mock_svc_create.side_effect = RuntimeError("simulated create failure")
        text_prompt.return_value = "prompted-email@example.com"

        config_toml = local_workspace.local_root / "config.toml"
        before = config_toml.read_bytes() if config_toml.exists() else None

        runner = CliRunner()
        result = runner.invoke(
            app,
            [
                "--local",
                "--log-level",
                "ERROR",
                "create",
                "jira",
                "--collection",
                "f1-jira",
                "--url",
                "https://f1.atlassian.net",
                "--jql",
                "project = F1",
                "--token",
                "fake-token",
            ],
        )

        assert result.exit_code != 0, result.stdout

        after = config_toml.read_bytes() if config_toml.exists() else None
        assert after == before, (
            "a failed create must leave config.toml byte-identical to "
            "before the command ran, including any prompted email"
        )
        text = after.decode() if after else ""
        assert "prompted-email@example.com" not in text, (
            "a failed create must not leave the prompted email in config.toml"
        )
        assert "f1.atlassian.net" not in text
        assert "project = F1" not in text


class TestCreateGroupEngineOption:
    """core-v2-discoverability/1 (R1): `--engine` on the `index create`
    GROUP itself (`index create --engine v2 files ...`), not only on the four
    leaf subcommands. R1's requirement text names both surfaces; the group one
    was missing, so the flag was invisible exactly where issue #188 says a
    user looks for it — one level up the command tree.

    The group callback is a second writer of the SAME normalized
    ``ctx.obj["engine"]`` slot the root callback owns, which
    ``execute_create_command`` already reads back through
    ``get_context_value``. These tests pin that plumbing (the real
    create-a-v2-collection proof lives in the system suite)."""

    @staticmethod
    def _invoke(argv):
        """Run `create.app` with the real callback but a stubbed executor,
        capturing what the context and the leaf kwarg each carried."""
        from typer.testing import CliRunner

        from indexed.cli.knowledge.commands import create as create_mod
        from indexed.cli.utils.storage_info import get_context_value

        seen = {}

        def fake_execute(*args, **kwargs):
            seen["context_engine"] = get_context_value("engine")
            seen["leaf_engine"] = kwargs.get("engine")

        with (
            patch.object(create_mod, "execute_create_command", fake_execute),
            patch.object(create_mod, "get_config", Mock()),
        ):
            result = CliRunner().invoke(create_mod.app, argv)
        return result, seen

    def test_group_help_lists_engine(self):
        """`index create --help` shows --engine among its own options."""
        from typer.testing import CliRunner

        from indexed.cli.knowledge.commands import create as create_mod

        result = CliRunner().invoke(create_mod.app, ["--help"])

        assert result.exit_code == 0
        # The rich highlighter can style "-" and "-engine" as two adjacent
        # spans (observed on CI's runners, not locally) — strip ANSI so the
        # assertion checks logical content, not exact byte-level styling.
        assert "--engine" in re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

    def test_group_engine_normalized_onto_context(self):
        """A group-level `--engine v2` lands on ctx.obj["engine"] already
        normalized to "2" — the same invariant the root callback holds — and
        leaves the leaf kwarg untouched at None."""
        result, seen = self._invoke(
            ["--engine", "v2", "files", "--collection", "c", "--path", "/test/path"]
        )

        assert result.exit_code == 0, result.output
        assert seen["context_engine"] == "2"
        assert seen["leaf_engine"] is None

    def test_group_engine_unset_leaves_context_untouched(self):
        """No group flag → nothing written, so a root-level `--engine`
        already on the context is never clobbered with None."""
        result, seen = self._invoke(
            ["files", "--collection", "c", "--path", "/test/path"]
        )

        assert result.exit_code == 0, result.output
        assert seen["context_engine"] is None
        assert seen["leaf_engine"] is None

    def test_leaf_engine_still_reaches_executor_alongside_group_flag(self):
        """The leaf flag is unaffected by the new group tier: it still
        arrives raw as its own kwarg (where `_create_helpers` gives it
        precedence over the context value)."""
        result, seen = self._invoke(
            [
                "--engine",
                "v2",
                "files",
                "--engine",
                "v2",
                "--collection",
                "c",
                "--path",
                "/test/path",
            ]
        )

        assert result.exit_code == 0, result.output
        assert seen["context_engine"] == "2"
        assert seen["leaf_engine"] == "v2"

    def test_invalid_group_engine_fails_loud(self):
        """A bad value fails with the same clean message as the root/leaf
        surfaces rather than being silently ignored."""
        from indexed.config.errors import ConfigurationError

        result, _ = self._invoke(
            ["--engine", "v9", "files", "--collection", "c", "--path", "/test/path"]
        )

        assert result.exit_code != 0
        assert isinstance(result.exception, ConfigurationError)
        assert "Invalid engine 'v9'" in str(result.exception)


class TestCreateFilesHelpRendering:
    """Verify --help output renders correctly without truncation (R4)."""

    def test_create_files_help_no_gitignore_flag_truncation_at_80_columns(self):
        """rendering-fixes/3: `index create files --help` at 80 columns must
        show full --gitignore/--no-gitignore flag text without ellipsis (…)
        truncation.

        Runs the real CLI as a subprocess (matching how this was manually
        verified: ``COLUMNS=80 uv run indexed index create files --help``)
        rather than through in-process ``typer.testing.CliRunner``. Typer's
        own ``--help`` renderer determines its Console's width from process
        state that a per-invocation ``CliRunner(env=...)`` override doesn't
        reliably reach when the test runs under coverage instrumentation —
        confirmed non-reproducible via the app's OWN width-aware code (which
        reads ``console.width`` per-call, see ``test_inspect.py``'s
        equivalent COLUMNS-driven tests), so this is a Typer/test-harness
        interaction, not an application bug. A subprocess sidesteps it
        entirely and exercises the actual user-facing entry point.
        """
        import os
        import subprocess
        import sys

        env = {**os.environ, "COLUMNS": "80", "TERM": "dumb"}
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "indexed.cli.app",
                "index",
                "create",
                "files",
                "--help",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        # Verify the full flag text appears without truncation
        assert "--gitignore" in result.stdout
        assert "--no-gitignore" in result.stdout
        # Ensure no mid-word truncation (the bug was "--no-respect-gitign…")
        assert "--no-gitign…" not in result.stdout
        # Verify help text is present
        assert "Respect .gitignore files" in result.stdout


class TestCreateCliAcquisitionFailure:
    """A model-acquisition failure exits nonzero with no success output."""

    def test_create_files_failure_exits_nonzero_without_success(
        self, tmp_path, monkeypatch
    ):
        from typer.testing import CliRunner

        import indexed.core.engine as engine
        from indexed.cli.app import app
        from indexed.core.errors import ModelAcquisitionError

        src = tmp_path / "src"
        src.mkdir()
        (src / "doc.txt").write_text("semantic search content")

        err = ModelAcquisitionError(
            "all-MiniLM-L6-v2",
            action="download",
            category="network",
            cache_dir="/tmp/hf",
            cache_state="not cached",
            attempts=3,
            cause="unreachable",
        )

        def _fail(*args, phased_progress, **kwargs):
            phased_progress.start_phase("Generating Embeddings", total=256)
            phased_progress.advance("Generating Embeddings", 160)
            raise err

        monkeypatch.setattr(engine, "create", _fail)

        result = CliRunner().invoke(
            app,
            [
                "index",
                "create",
                "files",
                "--collection",
                "c1",
                "--path",
                str(src),
                "--local",
            ],
        )

        assert result.exit_code == 1
        assert "created with" not in result.output.lower()
        assert result.exception is err
        assert "160 / 256 chunks" in result.output


def test_create_files_reports_measured_counts_and_effective_inspect_scope(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from typer.testing import CliRunner

    import indexed.core.engine as engine
    from indexed.cli.app import app

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source files"
    source.mkdir()
    name = "docs[one]"
    monkeypatch.setattr(engine, "create", lambda *a, **kw: None)
    monkeypatch.setattr(
        engine,
        "status",
        lambda *a, **kw: [
            SimpleNamespace(
                number_of_documents=3,
                number_of_chunks=11,
                updated_time="2026-12-10T00:00:00Z",
            )
        ],
    )

    result = CliRunner().invoke(
        app,
        [
            "--local",
            "index",
            "create",
            "files",
            "--collection",
            name,
            "--path",
            str(source),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "3 documents" in result.output
    assert "11 chunks" in result.output
    assert "indexed --local index inspect 'docs[one]'" in result.output
    assert "Preparing" not in result.output


def test_create_default_no_preserves_existing_index(
    tmp_path, monkeypatch, seed_v2_collection, declined
):
    from typer.testing import CliRunner

    from indexed.cli.app import app
    from indexed.config import get_collections_path, get_local_root

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source files"
    source.mkdir()
    collection = get_collections_path(get_local_root(tmp_path)) / "my-docs"
    seed_v2_collection(collection.parent, collection.name, documents=[])
    data = collection / "manifest.json"
    before = data.read_bytes()

    result = CliRunner().invoke(
        app,
        [
            "--local",
            "index",
            "create",
            "files",
            "--collection",
            "my-docs",
            "--path",
            str(source),
        ],
    )

    assert result.exit_code == 0, result.output
    assert data.read_bytes() == before
    assert str(collection) in result.output
    assert "replaces its stored index" in result.output
    declined.assert_called_once_with("Overwrite?")
    assert "Cancelled" in result.output


@pytest.mark.unit
class TestCreateNotion:
    """Test create_notion command."""

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_notion_passes_selection(
        self, mock_console, mock_config_service, mock_execute, text_prompt
    ):
        from indexed.cli.knowledge.commands.create import create_notion

        create_notion(
            token="secret",
            page_id=["p1", "p2"],
            database_id=["d1"],
            exclude_id=["x1"],
        )

        text_prompt.assert_not_called()
        call = mock_execute.call_args.kwargs
        assert call["collection"] == "notion"
        assert call["source_type"] == "notion"
        assert call["namespace"] == "sources.notion"
        assert call["cli_overrides"] == {
            "token": "secret",
            "pages": ["p1", "p2"],
            "databases": ["d1"],
            "exclude": ["x1"],
        }
        cfg = call["build_source_config"]({}, "wiki")
        assert (cfg.name, cfg.type, cfg.base_url_or_path) == ("wiki", "notion", "")

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_notion_without_flags_overrides_nothing(
        self, mock_config_service, mock_execute
    ):
        from indexed.cli.knowledge.commands.create import create_notion

        create_notion()

        assert mock_execute.call_args.kwargs["cli_overrides"] == {}


@pytest.mark.unit
class TestCreateSlack:
    """Test create_slack command."""

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    @patch("indexed.cli.knowledge.commands.create.console")
    def test_create_slack_passes_channels(
        self, mock_console, mock_config_service, mock_execute
    ):
        from indexed.cli.knowledge.commands.create import create_slack

        create_slack(channel=["general", "C123"], max_age_days=0, max_threads=5)

        mock_console.input.assert_not_called()
        call = mock_execute.call_args.kwargs
        assert call["collection"] == "slack"
        assert call["source_type"] == "slack"
        assert call["namespace"] == "sources.slack"
        assert call["cli_overrides"] == {
            "channels": ["general", "C123"],
            "max_age_days": 0,
            "max_threads": 5,
        }
        cfg = call["build_source_config"]({}, "chat")
        assert (cfg.name, cfg.type, cfg.base_url_or_path) == ("chat", "slack", "")

    @patch("indexed.cli.knowledge.commands.create.execute_create_command")
    @patch("indexed.cli.knowledge.commands.create.get_config")
    def test_create_slack_without_flags_overrides_nothing(
        self, mock_config_service, mock_execute
    ):
        from indexed.cli.knowledge.commands.create import create_slack

        create_slack()

        assert mock_execute.call_args.kwargs["cli_overrides"] == {}


@pytest.fixture
def embedding():
    with mock_embedding():
        yield


@pytest.mark.usefixtures("embedding")
def test_filters_from_config_toml_reach_the_reader(tmp_path, monkeypatch):
    fake, database = _notion_workspace(tmp_path, monkeypatch)
    config = tmp_path / ".indexed" / "config.toml"
    config.parent.mkdir()
    config.write_text(
        f"[sources.notion.database_filters.{database}]\n"
        'property = "State"\nstatus = { equals = "Done" }\n'
    )

    result = CliRunner().invoke(
        app, ["index", "create", "notion", "--force"], catch_exceptions=False
    )

    assert result.exit_code == 0, result.output
    queries = [
        json.loads(r.content)
        for r in fake.requests
        if r.url.path.endswith("/query") and r.content
    ]
    assert {"property": "State", "status": {"equals": "Done"}} in [
        q.get("filter") for q in queries
    ]
    manifest = tmp_path / ".indexed/data/collections/notion/manifest.json"
    assert database in json.loads(manifest.read_text())["reader"]["databaseFilters"]


def test_bad_id_exits_with_message(tmp_path, monkeypatch):
    _notion_workspace(tmp_path, monkeypatch)

    result = CliRunner().invoke(
        app, ["index", "create", "notion", "--page-id", "not-an-id"]
    )

    assert result.exit_code != 0
    assert "Not a Notion id or URL" in result.output + str(result.exception)
    assert not (tmp_path / ".indexed/data/collections/notion").exists()


@pytest.mark.usefixtures("embedding")
def test_token_flag_wins_over_config(tmp_path, monkeypatch, caplog):
    fake, _ = _notion_workspace(tmp_path, monkeypatch)
    monkeypatch.delenv("NOTION_TOKEN")
    monkeypatch.setenv("INDEXED__sources__notion__token", "ntn_from_config")

    result = CliRunner().invoke(
        app,
        ["index", "create", "notion", "--token", "ntn_from_flag", "--verbose"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    sent = {
        r.headers["authorization"]
        for r in fake.requests
        if r.url.host != "files.notion.test"
    }
    assert sent == {"Bearer ntn_from_flag"}
    assert "ntn_from_flag" not in result.output + caplog.text
    for path in tmp_path.rglob("*"):
        assert path.is_dir() or b"ntn_from_flag" not in path.read_bytes(), path
    assert get_config().get("sources.notion.token") == "ntn_from_config"


def _notion_workspace(tmp_path, monkeypatch):
    """A fake workspace with one filterable database, under a throwaway home."""
    fake = FakeNotion()
    database, source = fake.add_database("Tasks")
    for state in ("Done", "Open"):
        status = {"id": "s", "type": "status", "status": {"name": state}}
        fake.add_page(state, parent=source, properties={"State": status})
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOTION_TOKEN", "secret-token")
    monkeypatch.setattr(
        notion_connector,
        "NotionDocumentReader",
        partial(NotionDocumentReader, transport=fake.transport),
    )
    reload()
    return fake, database
