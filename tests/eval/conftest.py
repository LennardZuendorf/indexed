"""Pin one offline model cache before the session fixture redirects HOME."""

from __future__ import annotations

import os
from collections.abc import Iterator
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


@pytest.fixture(scope="module", autouse=True)
def pin_m2_model_cache() -> Iterator[None]:
    """Use the one cache for both availability checks and model loading."""
    with pytest.MonkeyPatch.context() as settings:
        settings.setenv("HF_HUB_CACHE", str(MODEL_CACHE))
        settings.setenv("HF_HUB_OFFLINE", "1")
        settings.setenv("TRANSFORMERS_OFFLINE", "1")
        yield
