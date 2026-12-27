"""Hub cache resolution and the first-download notice (init-setup R7)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from indexed.core import model_acquisition
from indexed.core.errors import ModelAcquisitionError
from indexed.core.model_cache import _get_hf_cache_dir
from indexed.core.v2.config_models import CoreV2EmbeddingConfig
from indexed.core.v2.embedding import local
from indexed.eval.runner import _model_cache_hint

_CACHE_VARS = ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME", "XDG_CACHE_HOME")
_OFFLINE_VARS = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")
MODEL = CoreV2EmbeddingConfig().model_name


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in (*_CACHE_VARS, *_OFFLINE_VARS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    # The suite sandboxes Path.home(); point it where the subprocess HOME points.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("STORE", str(tmp_path / "store"))
    return tmp_path


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"XDG_CACHE_HOME": "/xdg"},
        {"XDG_CACHE_HOME": "~/xdg"},
        {"HF_HOME": "~/hf", "XDG_CACHE_HOME": "/xdg"},
        {"HF_HOME": "$STORE/hf"},
        {"HUGGINGFACE_HUB_CACHE": "/legacy", "HF_HOME": "/hf"},
        {"HUGGINGFACE_HUB_CACHE": "${STORE}/legacy"},
        {"HF_HUB_CACHE": "/new", "HUGGINGFACE_HUB_CACHE": "/legacy"},
        {"HF_HUB_CACHE": "~/$STORE"},
        {"HF_HUB_CACHE": ""},
        {"HF_HOME": ""},
    ],
)
def test_cache_dir_matches_huggingface_hub(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    code = (
        "import json; from huggingface_hub import constants as c; "
        "print(json.dumps(c.HF_HUB_CACHE))"
    )
    # A fresh process: huggingface_hub reads the environment once, at import.
    hub = subprocess.run(
        [sys.executable, "-c", code],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=True,
    )
    assert _get_hf_cache_dir() == Path(json.loads(hub.stdout))


def test_eval_report_reads_the_same_cache(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(clean_env / "xdg"))
    assert _model_cache_hint(MODEL)["cache_dir"] == str(_get_hf_cache_dir())


@pytest.fixture
def uncached(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """An empty cache and a model class that records loads without a network."""
    import llama_index.embeddings.huggingface as hf

    monkeypatch.setenv("HF_HUB_CACHE", str(clean_env / "hub"))
    loads: list[int] = []
    monkeypatch.setattr(hf, "HuggingFaceEmbedding", lambda **_: loads.append(1))
    return loads


def _notices(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in caplog.messages if m.startswith("Downloading embedding model")]


def test_first_download_is_announced_once_before_it_starts(
    uncached: list[int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import llama_index.embeddings.huggingface as hf

    seen_at_load: list[int] = []
    monkeypatch.setattr(
        hf,
        "HuggingFaceEmbedding",
        lambda **_: seen_at_load.append(len(_notices(caplog))),
    )
    with caplog.at_level(logging.WARNING):
        local.build_embed_model(CoreV2EmbeddingConfig())

    assert seen_at_load == [1]
    assert _notices(caplog) == [f"Downloading embedding model {MODEL} (first use)…"]
    assert capsys.readouterr().out == ""


def test_retries_do_not_repeat_the_notice(
    uncached: list[int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import llama_index.embeddings.huggingface as hf

    def broken(**_: object) -> None:
        raise OSError("connection reset")

    monkeypatch.setattr(hf, "HuggingFaceEmbedding", broken)
    monkeypatch.setattr(model_acquisition, "_sleep", lambda _: None)
    with caplog.at_level(logging.WARNING), pytest.raises(ModelAcquisitionError):
        local.build_embed_model(CoreV2EmbeddingConfig())

    assert len(_notices(caplog)) == 1


def test_cached_model_is_not_announced(
    uncached: list[int],
    clean_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = f"models--{MODEL.replace('/', '--')}"
    if "/" not in MODEL:
        repo = f"models--sentence-transformers--{MODEL}"
    snapshot = clean_env / "hub" / repo / "snapshots" / "rev"
    snapshot.mkdir(parents=True)
    (snapshot / "model.safetensors").write_bytes(b"\x00")
    monkeypatch.setattr(local, "_build_onnx_embed_model", lambda _: None)

    with caplog.at_level(logging.WARNING):
        local.build_embed_model(CoreV2EmbeddingConfig())

    assert uncached == [1]
    assert _notices(caplog) == []


@pytest.mark.parametrize("name", _OFFLINE_VARS)
@pytest.mark.parametrize("value", ["1", "ON"])
def test_offline_mode_announces_no_download(
    uncached: list[int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        local.build_embed_model(CoreV2EmbeddingConfig())

    assert _notices(caplog) == []
