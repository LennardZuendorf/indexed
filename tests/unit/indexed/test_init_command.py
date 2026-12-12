"""Tests for the `indexed init` CLI command."""

import re
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture(autouse=True)
def _outside_a_workspace_definition(tmp_path, monkeypatch):
    """Run each case from a directory with no ``indexed.toml``.

    This repository commits its own definition at the root (#405), and `init`
    deliberately resolves it strictly, so a test that inherits the developer's
    cwd would be testing that file instead of init's model handling.
    """
    monkeypatch.chdir(tmp_path)


def _get_app():
    from indexed.cli.app import app

    return app


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from text."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


class TestInitCommand:
    def test_appears_in_help(self):
        result = runner.invoke(_get_app(), ["--help"])
        assert result.exit_code == 0
        assert "init" in result.output

    def test_has_own_help(self):
        result = runner.invoke(_get_app(), ["init", "--help"])
        assert result.exit_code == 0
        clean = _strip_ansi(result.output)
        assert "--model" in clean
        assert "--force" in clean
        assert "--skip-model" in clean

    def test_skips_download_when_cached(self):
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
                return_value=True,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_onnx_export",
                return_value=True,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                return_value={
                    "cache_dir": "/tmp/hf",
                    "models": [{"name": "st/m", "size_mb": 80, "path": "/tmp/hf/m"}],
                    "total_size_mb": 80,
                },
            ),
        ):
            result = runner.invoke(_get_app(), ["init"])
            assert result.exit_code == 0
            assert "already" in result.output.lower()

    def test_downloads_when_not_cached(self):
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
            return_value=False,
        ):
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model"
            ) as mock_dl:
                mock_dl.return_value = "/tmp/hf/snapshot"
                with patch(
                    "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                    return_value={
                        "cache_dir": "/tmp/hf",
                        "models": [],
                        "total_size_mb": 0,
                    },
                ):
                    result = runner.invoke(_get_app(), ["init"])
                    assert result.exit_code == 0
                    mock_dl.assert_called_once()

    def test_force_redownloads(self):
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
            return_value=True,
        ):
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model"
            ) as mock_dl:
                mock_dl.return_value = "/tmp/hf/snapshot"
                with patch(
                    "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                    return_value={
                        "cache_dir": "/tmp/hf",
                        "models": [],
                        "total_size_mb": 0,
                    },
                ):
                    result = runner.invoke(_get_app(), ["init", "--force"])
                    assert result.exit_code == 0
                    mock_dl.assert_called_once()

    def test_skip_model(self):
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model"
        ) as mock_dl:
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                return_value={
                    "cache_dir": "/tmp/hf",
                    "models": [],
                    "total_size_mb": 0,
                },
            ):
                result = runner.invoke(_get_app(), ["init", "--skip-model"])
                assert result.exit_code == 0
                mock_dl.assert_not_called()

    def test_custom_model(self):
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
            return_value=False,
        ):
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model"
            ) as mock_dl:
                mock_dl.return_value = "/tmp/hf/snap"
                with patch(
                    "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                    return_value={
                        "cache_dir": "/tmp/hf",
                        "models": [],
                        "total_size_mb": 0,
                    },
                ):
                    result = runner.invoke(
                        _get_app(), ["init", "-m", "all-mpnet-base-v2"]
                    )
                    assert result.exit_code == 0
                    mock_dl.assert_called_once_with("all-mpnet-base-v2", force=False)

    def test_idempotent(self):
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
                return_value=True,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_onnx_export",
                return_value=True,
            ) as mock_export,
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                return_value={
                    "cache_dir": "/tmp/hf",
                    "models": [{"name": "st/m", "size_mb": 80, "path": "/p"}],
                    "total_size_mb": 80,
                },
            ),
        ):
            app = _get_app()
            r1 = runner.invoke(app, ["init"])
            r2 = runner.invoke(app, ["init"])
            assert r1.exit_code == 0
            assert r2.exit_code == 0
        # Cached, but still asked for the export top-up (no re-download).
        assert mock_export.call_count == 2

    def test_setup_complete_message_shown(self):
        """The success panel 'Setup complete!' should always appear."""
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
                return_value=True,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_onnx_export",
                return_value=True,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
                return_value={
                    "cache_dir": "/tmp/hf",
                    "models": [{"name": "st/m", "size_mb": 80, "path": "/tmp/hf/m"}],
                    "total_size_mb": 80,
                },
            ),
        ):
            result = runner.invoke(_get_app(), ["init"])
            assert result.exit_code == 0
            assert "Setup complete" in result.output

    def test_failure_exits_nonzero_without_setup_complete(self):
        """An acquisition failure must not print success or exit 0."""
        from indexed.core.errors import ModelAcquisitionError

        err = ModelAcquisitionError(
            "all-MiniLM-L6-v2",
            action="download",
            category="network",
            cache_dir="/tmp/hf",
            cache_state="not cached",
            attempts=3,
            cause="unreachable",
        )
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
            return_value=False,
        ):
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model",
                side_effect=err,
            ):
                result = runner.invoke(_get_app(), ["init"])
                assert result.exit_code == 1
                assert "Setup complete" not in result.output
                assert result.exception is err

    def test_skip_model_shows_skipped_message(self):
        """When --skip-model is used, 'skipped' should appear in output."""
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.get_cache_info",
            return_value={
                "cache_dir": "/tmp/hf",
                "models": [],
                "total_size_mb": 0,
            },
        ):
            result = runner.invoke(_get_app(), ["init", "--skip-model"])
            assert result.exit_code == 0
            assert "skipped" in result.output.lower()


def test_first_init_uses_root_state_before_startup_side_effects(tmp_path, monkeypatch):
    from indexed.cli import init as init_command

    home = tmp_path / "fresh-home"
    home.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setattr(init_command, "should_print_banner", lambda **kwargs: True)
    monkeypatch.setattr(init_command, "print_indexed_banner", lambda: print("WORDMARK"))

    first = runner.invoke(_get_app(), ["init", "--skip-model"])
    second = runner.invoke(_get_app(), ["init", "--skip-model"])

    assert first.exit_code == second.exit_code == 0
    assert first.output.count("WORDMARK") == 1
    assert "WORDMARK" not in second.output
    assert str(home / ".indexed") in first.output
    assert "Model download skipped" in first.output
    assert "Download embedding model" not in first.output
