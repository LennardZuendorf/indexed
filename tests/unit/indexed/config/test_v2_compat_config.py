import json

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.composition import register_app_config
from indexed.config.service import ConfigService
from indexed.core.v2.config_models import CoreV2SearchConfig


def test_v2_search_aliases_keep_layer_precedence(tmp_path, monkeypatch):
    root = tmp_path / ".indexed"
    root.mkdir()
    path = root / "config.toml"
    path.write_text(
        "[core.v1.search]\nmax_docs = 4\nmax_chunks = 11\n"
        "score_threshold = 3.2\n[core.v2.search]\nmax_docs = 7\n"
    )
    before = path.read_bytes()
    config = ConfigService(workspace=tmp_path, mode_override="local")
    register_app_config(config)

    def search():
        return config.bind().get(CoreV2SearchConfig)

    assert search().max_docs == 7
    assert search().max_chunks == 11
    assert search().score_threshold == 0
    monkeypatch.setenv("INDEXED__CORE__V1__SEARCH__MAX_DOCS", "9")
    assert search().max_docs == 9
    monkeypatch.setenv("INDEXED__CORE__V2__SEARCH__MAX_DOCS", "12")
    assert search().max_docs == 12
    config.set_overlay("core.v1.search.max_docs", 15)
    assert search().max_docs == 15
    assert path.read_bytes() == before


@pytest.mark.parametrize("configured", [None, "v1"])
def test_config_get_shows_effective_engine_in_json(tmp_path, monkeypatch, configured):
    monkeypatch.chdir(tmp_path)
    if configured is None:
        monkeypatch.delenv("INDEXED__CORE__ENGINE", raising=False)
    else:
        monkeypatch.setenv("INDEXED__CORE__ENGINE", configured)

    result = CliRunner().invoke(
        app, ["--simple-output", "config", "get", "core.engine"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"core.engine": "2"}
