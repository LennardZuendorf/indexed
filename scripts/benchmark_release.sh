#!/usr/bin/env bash
# A/B benchmark: the last release tag against HEAD, back to back on one machine,
# so the committed tree never carries numbers. Needs tags and full history.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"

base="${1:-$(git describe --tags --abbrev=0 --match 'v*')}"
head="$(git rev-parse HEAD)"
work="$(mktemp -d)"
trap 'git worktree remove --force "$work/base" 2>/dev/null || true
      git worktree remove --force "$work/head" 2>/dev/null || true
      rm -rf "$work"' EXIT

tests=(
  "tests/benchmarks/test_parsing_performance.py::test_parse_markdown_docs"
  "tests/benchmarks/test_parsing_performance.py::test_parse_large_markdown"
  "tests/benchmarks/test_e2e_performance.py::test_e2e_v2_search"
)
expected=()
for node in "${tests[@]}"; do expected+=(--expected-benchmark "$node"); done

measure() {
  local directory="$work/$1" revision="$2" output="$work/$1.json"
  git worktree add --quiet --detach "$directory" "$revision"
  (
    cd "$directory"
    unset PYTHONPATH VIRTUAL_ENV
    export UV_PROJECT_ENVIRONMENT="$directory/.venv" UV_PYTHON=3.14
    uv sync --quiet --locked
    # Releases up to v0.3.x keep the model manager under core.v1.
    uv run --no-sync python - <<'PY'
from importlib.util import find_spec

if find_spec("indexed.core.model_cache") is None:
    from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model
else:
    from indexed.core.model_cache import ensure_model
ensure_model("all-MiniLM-L6-v2")
PY
    uv run --no-sync pytest "${tests[@]}" --benchmark-only --benchmark-json "$output"
  )
  # A corpus change is a different experiment; the comparator refuses it.
  uv run python "$root/scripts/benchmark_ab.py" \
    --stamp-corpus "$output" --corpus-root "$directory/tests/benchmarks/fixtures"
}
measure base "$base"
measure head "$head"

summary=()
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then summary=(--summary "$GITHUB_STEP_SUMMARY"); fi
uv run python scripts/benchmark_ab.py \
  --base "$work/base.json" --head "$work/head.json" \
  --tolerance "${AB_TOLERANCE:-20}" "${expected[@]}" \
  --base-label "last release $base" --head-label "$head" "${summary[@]}"
