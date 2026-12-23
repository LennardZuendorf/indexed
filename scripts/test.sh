#!/usr/bin/env bash
# Unit tests (parallel) and integration tests (serial: they are flaky in
# parallel), with one coverage gate over both.
set -euo pipefail
cd "$(dirname "$0")/.."

# .python-version outranks an interpreter set up for a matrix leg, so assert it.
uv run python -c 'import sys; assert sys.version_info[:2] == (3, 14), sys.version'

# Tests isolate HOME, so pin the model cache to an absolute path first. A model
# that cannot be fetched skips the live tests, unless CI demands them.
HF_HUB_CACHE="$(uv run python -c \
  'from indexed.core.model_cache import _get_hf_cache_dir as d; print(d().expanduser().resolve())')"
export HF_HUB_CACHE
if ! uv run python -c \
  'from indexed.core.model_cache import ensure_model; ensure_model("all-MiniLM-L6-v2")'; then
  [ -z "${INDEXED_REQUIRE_LIVE_MODEL:-}" ] || exit 1
  echo "WARNING: embedding model unavailable; live-model tests will skip" >&2
fi

uv run pytest tests/unit -n auto --cov=indexed --cov-branch \
  --cov-report= --cov-fail-under=0
uv run pytest tests/system tests/characterization -rs --cov=indexed --cov-branch \
  --cov-append --cov-report=term-missing --cov-fail-under=85
