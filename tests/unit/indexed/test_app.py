"""Tests for main app entry point and initialization."""

from importlib.metadata import PackageNotFoundError
from unittest.mock import Mock, patch
import re
import sys
import pytest
from typer.testing import CliRunner

from indexed.cli.app import (
    _init_app,
    app,
)

runner = CliRunner()


class TestInitApp:
    """Test _init_app callback."""

    @patch("indexed.cli.app.bootstrap_logging")
    def test_init_app_sets_up_logging(self, mock_setup_logger, mock_getenv_defaults):
        """Should set up logging with correct parameters."""

        ctx = Mock()
        ctx.invoked_subcommand = "search"
        ctx.resilient_parsing = False
        ctx.ensure_object = Mock()
        ctx.obj = {}

        _init_app(
            ctx,
            local=False,
            verbose=False,
            log_level=None,
            json_logs=False,
        )

        mock_setup_logger.assert_called_once()

    @patch("indexed.cli.app.bootstrap_logging")
    def test_init_app_verbose_mode(self, mock_setup_logger, mock_getenv_defaults):
        """Should set INFO logging level in verbose mode."""

        ctx = Mock()
        ctx.invoked_subcommand = "search"
        ctx.resilient_parsing = False
        ctx.ensure_object = Mock()
        ctx.obj = {}

        _init_app(
            ctx,
            local=False,
            verbose=True,
            log_level=None,
            json_logs=False,
        )

        call_kwargs = mock_setup_logger.call_args.kwargs
        assert call_kwargs["level"] == "INFO"

    @patch("indexed.cli.app.bootstrap_logging")
    def test_init_app_json_logs(self, mock_setup_logger, mock_getenv_defaults):
        """Should enable JSON logging when --json-logs flag provided."""

        ctx = Mock()
        ctx.invoked_subcommand = "search"
        ctx.resilient_parsing = False
        ctx.ensure_object = Mock()
        ctx.obj = {}

        _init_app(
            ctx,
            local=False,
            verbose=False,
            log_level=None,
            json_logs=True,
        )

        call_kwargs = mock_setup_logger.call_args.kwargs
        assert call_kwargs["json_mode"] is True

    @patch("indexed.cli.app.bootstrap_logging")
    def test_init_app_local_sets_mode_override(
        self, mock_setup_logger, mock_getenv_defaults
    ):
        """Should set mode_override to 'local' on ctx.obj when --local is passed."""
        ctx = Mock()
        ctx.invoked_subcommand = "search"
        ctx.resilient_parsing = False
        ctx.ensure_object = Mock()
        ctx.obj = {}

        with patch("indexed.config.has_local_config", return_value=True):
            _init_app(
                ctx,
                local=True,
                verbose=False,
                log_level=None,
                json_logs=False,
            )

        assert ctx.obj["mode_override"] == "local"

    @patch("indexed.cli.app.bootstrap_logging")
    def test_init_app_no_flags_sets_none(self, mock_setup_logger, mock_getenv_defaults):
        """Should set mode_override to None when no storage flags provided."""
        ctx = Mock()
        ctx.invoked_subcommand = "search"
        ctx.resilient_parsing = False
        ctx.ensure_object = Mock()
        ctx.obj = {}

        _init_app(
            ctx,
            local=False,
            verbose=False,
            log_level=None,
            json_logs=False,
        )

        assert ctx.obj["mode_override"] is None


class TestAppCommands:
    """Test app command registration."""

    def test_welcome_gives_a_short_entry_point(self):
        result = runner.invoke(app, [])
        assert result.exit_code == 0
        assert "index search" in result.stdout
        assert "indexed --help" in result.stdout
        assert len(result.stdout.splitlines()) < 15

    def test_help_and_welcome_preserve_first_init(self, tmp_path, monkeypatch):
        from indexed.cli import init as init_command
        from indexed.config import reload as reload_config

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr("pathlib.Path.home", lambda: home)
        monkeypatch.chdir(tmp_path)
        reload_config()
        mark = Mock()
        monkeypatch.setattr(init_command, "should_print_banner", lambda **kwargs: True)
        monkeypatch.setattr(init_command, "print_indexed_banner", mark)
        for args in (["--help"], [], ["--log-level", "DEBUG", "index", "--help"]):
            result = runner.invoke(app, args)
            assert result.exit_code == 0, result.output
        for _ in range(2):
            result = runner.invoke(app, ["init", "--skip-model"])
            assert result.exit_code == 0, result.output
        mark.assert_called_once()

    def test_help_shows_commands(self):
        """Should show help text with available commands."""
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "index create" in result.stdout or "INDEX" in result.stdout

    def test_index_command_exists(self):
        """Should have index command."""
        result = runner.invoke(app, ["index", "--help"])
        assert result.exit_code == 0

    def test_config_command_exists(self):
        """Should have config command."""
        result = runner.invoke(app, ["config", "--help"])
        assert result.exit_code == 0

    def test_mcp_command_exists(self):
        """Should have mcp command."""
        result = runner.invoke(app, ["mcp", "--help"])
        assert result.exit_code == 0


class TestVersionFlag:
    """`indexed --version` answers "which build am I running?".

    The release checklist's post-publish step parses this output verbatim, so
    the contract is: bare version on stdout, one line, exit 0.
    """

    def test_prints_installed_version(self):
        """Output is the installed distribution's version, not a hand-kept string."""
        from importlib.metadata import version as dist_version

        result = runner.invoke(app, ["--version"])

        assert result.exit_code == 0
        assert result.stdout.strip() == dist_version("indexed-sh")

    def test_prints_bare_version_on_one_line(self):
        """No `indexed, version X` prefix and no banner — scriptable as-is."""
        result = runner.invoke(app, ["--version"])

        lines = result.stdout.strip().splitlines()
        assert len(lines) == 1
        assert not lines[0].startswith("indexed")

    def test_help_lists_the_flag(self):
        """A user who does not know the flag exists must be able to find it."""
        result = runner.invoke(app, ["--help"])

        assert result.exit_code == 0
        # Rich styles each option's leading `--` as its own span, so a
        # colour-emitting run (CI, FORCE_COLOR) never contains the literal
        # flag name. Strip the escapes first, as the other help assertions do.
        clean = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        assert "--version" in clean
        assert "installed version" in clean

    def test_uninstalled_distribution_still_exits_zero(self):
        """A bare source tree answers 'unknown' instead of a traceback."""
        with patch(
            "importlib.metadata.version",
            side_effect=PackageNotFoundError("indexed-sh"),
        ):
            result = runner.invoke(app, ["--version"])

        assert result.exit_code == 0
        assert result.stdout.strip() == "unknown"

    def test_callback_is_a_noop_without_the_flag(self):
        """The eager callback must not print or exit on every other invocation."""
        from indexed.cli.app import _version_callback

        assert _version_callback(False) is None


class TestMainFunction:
    """Test main entry point function."""

    @patch("indexed.cli.app.app")
    @patch("indexed.cli.app.print_indexed_banner")
    def test_main_calls_app(self, mock_banner, mock_app):
        """Should call app() in main."""
        original_argv = sys.argv.copy()
        try:
            sys.argv = ["indexed", "--help"]
            from indexed.cli.app import main

            main()

            mock_app.assert_called_once()
        finally:
            sys.argv = original_argv

    @patch("indexed.cli.app.app")
    @patch("indexed.cli.app.bootstrap_logging")
    def test_main_renders_indexed_error_as_plain_diagnostic(
        self, mock_bootstrap, mock_app, capsys
    ):
        """A typed error gets a labeled diagnostic in normal scrollback."""
        from indexed.core.errors import EngineMismatchError

        mock_app.side_effect = EngineMismatchError("my-coll", found="1", requested="2")

        with pytest.raises(SystemExit):
            from indexed.cli.app import main

            main()

        captured = capsys.readouterr()
        assert "✗" in captured.out
        assert "Error" in captured.out and "my-coll" in captured.out
        assert "╭" not in captured.out
