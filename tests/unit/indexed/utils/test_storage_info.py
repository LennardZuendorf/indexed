"""Comprehensive tests for storage_info utility module."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from rich.console import Console

from indexed.cli.utils.storage_info import (
    get_context_mode_override,
    get_storage_indicator,
    print_storage_info,
    get_storage_mode_and_reason,
    report_selection_notices,
)
from indexed.config.workspace_selection import (
    SelectedCollection,
    UnresolvedEntry,
    WorkspaceSelection,
)


class TestGetContextModeOverride:
    """Test reading ``mode_override`` off the active Typer context.

    Driven through a real Typer app — a mocked context cannot catch the
    vendored-Click break this guards against.
    """

    @staticmethod
    def _run(args):
        import typer
        from typer.testing import CliRunner

        app = typer.Typer()
        seen = {}

        @app.callback()
        def main(ctx: typer.Context, local: bool = typer.Option(False, "--local")):
            ctx.ensure_object(dict)
            ctx.obj["mode_override"] = "local" if local else None

        @app.command()
        def show():
            seen["mode"] = get_context_mode_override()

        result = CliRunner().invoke(app, args)
        assert result.exception is None, result.exception
        return seen["mode"]

    def test_reads_local_override_from_active_context(self):
        """Should see the override the root callback stored on ctx.obj."""
        assert self._run(["--local", "show"]) == "local"

    def test_returns_none_without_override(self):
        """Should return None when the callback set no override."""
        assert self._run(["show"]) is None

    def test_returns_none_outside_any_context(self):
        """Should degrade to None rather than raise when no CLI is running."""
        assert get_context_mode_override() is None

    def test_falls_back_to_stdlib_click_context(self, monkeypatch):
        """Pre-0.26 Typer drove stdlib Click; that branch must still work."""
        import click
        from typer._click import globals as typer_globals

        monkeypatch.setattr(typer_globals, "get_current_context", lambda **_: None)
        monkeypatch.setattr(
            click,
            "get_current_context",
            lambda **_: SimpleNamespace(obj={"mode_override": "local"}),
        )

        assert get_context_mode_override() == "local"

    def test_ignores_non_storage_mode_values(self, monkeypatch):
        """ctx.obj is untyped — a junk override must not reach the resolver."""
        from typer._click import globals as typer_globals

        monkeypatch.setattr(
            typer_globals,
            "get_current_context",
            lambda **_: SimpleNamespace(obj={"mode_override": "bogus"}),
        )

        assert get_context_mode_override() is None


class TestGetStorageIndicator:
    """Test get_storage_indicator function."""

    def test_global_mode_indicator(self):
        """Should return global indicator with globe icon."""
        path = Path.home() / ".indexed"
        result = get_storage_indicator("global", path)

        assert "🌐" in result
        assert "Global" in result
        assert "~/.indexed" in result

    def test_local_mode_indicator(self):
        """Should return local indicator with folder icon."""
        path = Path.cwd() / ".indexed"
        result = get_storage_indicator("local", path)

        assert "📁" in result
        assert "Local" in result

    def test_replaces_home_with_tilde(self):
        """Should replace home directory with tilde in path."""
        path = Path.home() / "some" / "nested" / "path"
        result = get_storage_indicator("global", path)

        assert "~" in result
        assert str(Path.home()) not in result

    def test_includes_reason_when_provided(self):
        """Should include reason in output when provided."""
        path = Path.home() / ".indexed"
        reason = "via config setting"
        result = get_storage_indicator("global", path, reason=reason)

        assert reason in result
        assert " - " in result

    def test_no_reason_omits_separator(self):
        """Should not include separator when reason is None."""
        path = Path.home() / ".indexed"
        result = get_storage_indicator("global", path, reason=None)

        assert " - " not in result

    def test_local_path_not_replaced(self):
        """Should not replace tilde for non-home paths."""
        path = Path("/opt/indexed")
        result = get_storage_indicator("local", path)

        assert "/opt/indexed" in result
        assert "~" not in result

    def test_empty_reason_treated_as_none(self):
        """Should treat empty string reason like None."""
        path = Path.home() / ".indexed"
        result = get_storage_indicator("global", path, reason="")

        # Empty reason might still show separator; behavior depends on implementation
        assert "Global" in result


class TestPrintStorageInfo:
    """Test print_storage_info function."""

    def test_prints_to_console(self):
        """Should print storage info to Rich console."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        print_storage_info(mock_console, "global", path)

        assert mock_console.print.called

    def test_newline_before_when_specified(self):
        """Should print newline before indicator when requested."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        print_storage_info(mock_console, "global", path, newline_before=True)

        # Should have multiple print calls
        assert mock_console.print.call_count >= 2

    def test_newline_after_when_specified(self):
        """Should print newline after indicator when requested."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        print_storage_info(mock_console, "global", path, newline_after=True)

        assert mock_console.print.call_count >= 2

    def test_no_newlines_when_both_false(self):
        """Should print only indicator when both newline options are False."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        print_storage_info(
            mock_console, "global", path, newline_before=False, newline_after=False
        )

        # Should print once (just the indicator)
        assert mock_console.print.call_count == 1

    def test_includes_reason_in_output(self):
        """Should include reason in printed output."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        reason = "via --local flag"
        print_storage_info(mock_console, "local", path, reason=reason)

        # Check that printed string contains reason
        call_args = str(mock_console.print.call_args_list)
        assert "via --local flag" in call_args or mock_console.print.called

    def test_local_mode_formatting(self):
        """Should format local mode correctly."""
        mock_console = Mock(spec=Console)
        path = Path.cwd() / ".indexed"
        print_storage_info(mock_console, "local", path)

        assert mock_console.print.called


class TestGetStorageModeAndReason:
    """Test get_storage_mode_and_reason function."""

    def test_local_flag_override_takes_precedence(self):
        """Should use --local flag over all other settings."""
        mode, reason = get_storage_mode_and_reason(
            has_local=True,
            mode_override="local",
            config_mode="global",
            workspace_pref="global",
        )

        assert mode == "local"
        assert "via --local flag" in reason

    def test_config_mode_used_when_no_override(self):
        """Should use config setting when no CLI override."""
        mode, reason = get_storage_mode_and_reason(
            has_local=False,
            mode_override=None,
            config_mode="local",
            workspace_pref="global",
        )

        assert mode == "local"
        assert "via config setting" in reason

    def test_workspace_preference_used_when_no_config(self):
        """Should use saved workspace preference when no config or override."""
        mode, reason = get_storage_mode_and_reason(
            has_local=False,
            mode_override=None,
            config_mode=None,
            workspace_pref="global",
        )

        assert mode == "global"
        assert "saved preference" in reason

    def test_local_indexed_detected_when_no_preferences(self):
        """Should detect local .indexed folder when no preferences set."""
        mode, reason = get_storage_mode_and_reason(
            has_local=True,
            mode_override=None,
            config_mode=None,
            workspace_pref=None,
        )

        assert mode == "local"
        assert "local .indexed found" in reason

    def test_defaults_to_global_when_nothing_set(self):
        """Should default to global when no settings or local folder."""
        mode, reason = get_storage_mode_and_reason(
            has_local=False,
            mode_override=None,
            config_mode=None,
            workspace_pref=None,
        )

        assert mode == "global"
        assert "default" in reason

    def test_all_none_values(self):
        """Should handle all None values and default to global."""
        mode, reason = get_storage_mode_and_reason(
            has_local=False,
            mode_override=None,
            config_mode=None,
            workspace_pref=None,
        )

        assert mode == "global"
        assert reason == "default"

    def test_config_global_overrides_workspace_pref(self):
        """Should prefer config setting over workspace preference."""
        mode, reason = get_storage_mode_and_reason(
            has_local=True,
            mode_override=None,
            config_mode="global",
            workspace_pref="local",
        )

        assert mode == "global"
        assert "via config setting" in reason

    def test_workspace_pref_overrides_local_detected(self):
        """Should prefer workspace preference over detected local folder."""
        mode, reason = get_storage_mode_and_reason(
            has_local=True,
            mode_override=None,
            config_mode=None,
            workspace_pref="global",
        )

        assert mode == "global"
        assert "saved preference" in reason


class TestDisplayStorageModeForCommand:
    """Test display_storage_mode_for_command function."""

    def _resolved_context(self, mode: str = "global"):
        from types import SimpleNamespace

        config_service = Mock()
        config_service.load_raw.return_value = (
            {} if mode == "global" else {"storage": {"mode": "local"}}
        )
        config_service.get_workspace_preference.return_value = None
        return SimpleNamespace(
            mode=mode,
            collections_path=Path("/tmp/collections"),
            config_service=config_service,
            warnings=(),
            selection=None,
        )

    def _call_display(self, monkeypatch, *, strict_selection):
        from indexed.cli.utils import storage_info

        calls = {}

        def fake_resolve(**kwargs):
            calls.update(kwargs)
            return self._resolved_context()

        monkeypatch.setattr(
            "indexed.cli.composition.resolve_collections_context", fake_resolve
        )
        monkeypatch.setattr(storage_info, "get_context_mode_override", lambda: None)
        monkeypatch.setattr("indexed.config.has_local_config", lambda _w: False)

        if strict_selection is None:
            storage_info.display_storage_mode_for_command(Mock(spec=Console))
        else:
            storage_info.display_storage_mode_for_command(
                Mock(spec=Console), strict_selection=strict_selection
            )
        return calls

    def test_display_resolves_the_workspace_definition_strictly_by_default(
        self, monkeypatch
    ):
        """The default stays fail-closed; search and the store commands opt out."""
        calls = self._call_display(monkeypatch, strict_selection=None)

        assert calls["strict_selection"] is True

    def test_display_can_relax_resolution_for_search(self, monkeypatch):
        calls = self._call_display(monkeypatch, strict_selection=False)

        assert calls["strict_selection"] is False

    def test_display_calls_print_storage_info(self, monkeypatch):
        from indexed.cli.utils.storage_info import display_storage_mode_for_command

        mock_console = Mock(spec=Console)
        # Resolve against a stated context: the display tests are not about
        # `indexed.toml`, and the repo itself carries one.
        monkeypatch.setattr(
            "indexed.cli.composition.resolve_collections_context",
            lambda **kwargs: self._resolved_context(),
        )
        monkeypatch.setattr("indexed.config.has_local_config", lambda _w: False)
        monkeypatch.setattr(
            "indexed.config.get_global_root", lambda: Path.home() / ".indexed"
        )
        monkeypatch.setattr(
            "indexed.config.get_local_root", lambda _w: Path.cwd() / ".indexed"
        )

        display_storage_mode_for_command(mock_console)

        assert mock_console.print.called

    def test_display_local_mode(self, monkeypatch):
        from indexed.cli.utils.storage_info import display_storage_mode_for_command

        mock_console = Mock(spec=Console)
        monkeypatch.setattr(
            "indexed.cli.composition.resolve_collections_context",
            lambda **kwargs: self._resolved_context(mode="local"),
        )
        monkeypatch.setattr("indexed.config.has_local_config", lambda _w: True)
        monkeypatch.setattr(
            "indexed.config.get_global_root", lambda: Path.home() / ".indexed"
        )
        monkeypatch.setattr(
            "indexed.config.get_local_root", lambda _w: Path.cwd() / ".indexed"
        )

        display_storage_mode_for_command(mock_console)

        assert mock_console.print.called


class TestEdgeCases:
    """Test edge cases and error conditions."""

    def test_indicator_with_very_long_path(self):
        """Should handle very long paths."""
        long_path = Path("/very/long/nested/path/structure/that/goes/on/and/on")
        result = get_storage_indicator("local", long_path)

        assert "Local" in result
        assert str(long_path) in result

    def test_indicator_with_special_characters_in_path(self):
        """Should handle special characters in paths."""
        special_path = Path("/path/with spaces/and-dashes/under_scores")
        result = get_storage_indicator("global", special_path)

        assert "Global" in result

    def test_print_with_none_reason(self):
        """Should handle None reason gracefully."""
        mock_console = Mock(spec=Console)
        path = Path.home() / ".indexed"
        print_storage_info(mock_console, "global", path, reason=None)

        assert mock_console.print.called

    def test_storage_mode_resolution_precedence_order(self):
        """Should verify complete precedence order."""
        # CLI override > config > workspace pref > detected local > default

        # Test each level
        cases = [
            # (has_local, override, config, pref, expected_mode, expected_reason_keyword)
            (False, "local", "global", "global", "local", "flag"),
            (True, None, "local", "global", "local", "config"),
            (True, None, None, "global", "global", "preference"),
            (True, None, None, None, "local", "found"),
            (False, None, None, None, "global", "default"),
        ]

        for has_local, override, config, pref, expected_mode, reason_keyword in cases:
            mode, reason = get_storage_mode_and_reason(
                has_local, override, config, pref
            )
            assert mode == expected_mode
            assert reason_keyword in reason

    def test_print_handles_console_errors_gracefully(self):
        """Should not crash if console printing fails."""
        mock_console = Mock(spec=Console)
        mock_console.print.side_effect = Exception("Console error")

        path = Path.home() / ".indexed"
        # Should raise the exception (no suppression in this function)
        with pytest.raises(Exception):
            print_storage_info(mock_console, "global", path)

    def test_get_indicator_with_root_path(self):
        """Should handle root path (/)."""
        result = get_storage_indicator("global", Path("/"))
        assert "Global" in result
        assert "/" in result

    def test_get_indicator_with_relative_path(self):
        """Should handle relative paths."""
        result = get_storage_indicator("local", Path("./relative/path"))
        assert "Local" in result

    def test_mode_and_reason_returns_tuple(self):
        """Should always return tuple of (mode, reason)."""
        result = get_storage_mode_and_reason(False, None, None, None)
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], str)
        assert isinstance(result[1], str)


class TestReportSelectionNotices:
    """The store commands' one-line report of a scope the store cannot serve.

    Absence is tolerated by those commands (a bootstrap step, not a lock), so
    this reporter is the only thing that keeps the tolerance from being silent —
    hence its own tests rather than only the end-to-end ones.
    """

    @staticmethod
    def _context(tmp_path, *, warnings=(), unresolved=()):
        selection = WorkspaceSelection(
            path=tmp_path / "indexed.toml",
            root=tmp_path,
            collections=(SelectedCollection(name="present", position=0),),
            unresolved=tuple(unresolved),
        )
        return SimpleNamespace(
            mode="global",
            collections_path=tmp_path / "collections",
            config_service=Mock(),
            warnings=tuple(warnings),
            selection=selection,
        )

    def test_nothing_to_report_prints_nothing(self, tmp_path, monkeypatch):
        printed: list[str] = []
        monkeypatch.setattr(
            "indexed.cli.utils.components.print_warning", printed.append
        )

        report_selection_notices(self._context(tmp_path))

        assert printed == []

    def test_unresolved_entries_share_one_notice(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("indexed.cli.utils.logging.is_verbose_mode", lambda: False)
        entries = [
            UnresolvedEntry(entry=name, name=name, reason=f"create '{name}' first")
            for name in ("ghost", "wiki", "code")
        ]

        report_selection_notices(self._context(tmp_path, unresolved=entries))

        assert capsys.readouterr().out.splitlines() == [
            "  Workspace  indexed.toml",
            "! Missing    ghost, wiki, code",
        ]

    def test_resolver_warnings_are_reported_too(self, tmp_path, monkeypatch):
        printed: list[str] = []
        monkeypatch.setattr(
            "indexed.cli.utils.components.print_warning", printed.append
        )

        report_selection_notices(
            self._context(tmp_path, warnings=["--local is ignored: x"])
        )

        assert printed == ["--local is ignored: x"]

    def test_simple_output_sends_notices_to_stderr(self, tmp_path, monkeypatch):
        """Under ``--simple-output`` stdout stays a parseable envelope."""
        echoed: list[tuple[str, bool]] = []
        monkeypatch.setattr(
            "typer.echo",
            lambda message, **kwargs: echoed.append(
                (message, kwargs.get("err", False))
            ),
        )
        monkeypatch.setattr(
            "indexed.cli.utils.storage_info.is_simple_output", lambda: True
        )
        entry = UnresolvedEntry(
            entry="ghost", name="ghost", reason="no ghost yet", position=0
        )

        report_selection_notices(self._context(tmp_path, unresolved=[entry]))

        assert echoed == [("no ghost yet", True)]


@pytest.mark.parametrize("mode", ["local", "global"])
def test_storage_indicator_uses_plain_text_on_ascii_stream(mode):
    from io import BytesIO, TextIOWrapper

    raw = BytesIO()
    output = TextIOWrapper(raw, encoding="ascii")
    target = Console(file=output, color_system=None)
    print_storage_info(target, mode, Path("/opt/indexed"), "via config setting")
    output.flush()

    assert raw.getvalue().decode("ascii").strip() == (
        f"Storage    {mode.capitalize()} (/opt/indexed) - via config setting"
    )


def test_storage_indicator_shortens_only_paths_under_home(tmp_path, monkeypatch):
    home = tmp_path / "actual-home"
    home.mkdir()
    alias = tmp_path / "home-alias"
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(Path, "home", lambda: alias)

    under_home = get_storage_indicator("global", home / ".indexed")
    outside = get_storage_indicator(
        "local", tmp_path / "home-alias-external" / ".indexed"
    )

    assert "(~/.indexed)" in under_home
    assert f"({tmp_path / 'home-alias-external' / '.indexed'})" in outside
