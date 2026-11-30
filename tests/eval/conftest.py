"""Pin one offline model cache before the session fixture redirects HOME."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Capture the intended cache at import time: tests/conftest.py redirects
# ``Path.home`` for the whole session, so a later lookup would miss it.
MODEL_CACHE = (
    Path(
        os.environ.get("HF_HUB_CACHE")
        or Path(os.environ.get("HF_HOME", str(Path.home() / ".cache/huggingface")))
        / "hub"
    )
    .expanduser()
    .resolve()
)


@pytest.fixture(scope="session", autouse=True)
def pin_m2_model_cache() -> None:
    """Use the one cache for both availability checks and model loading."""
    os.environ["HF_HUB_CACHE"] = str(MODEL_CACHE)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
