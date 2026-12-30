#!/usr/bin/env bash
# Build the wheel, install it the way a user gets it, and drive the installers.
set -euo pipefail
cd "$(dirname "$0")/../.."

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# hatch-vcs takes the version from git tags, so callers need a full clone.
uv build --out-dir "$work/dist"
wheel="$(ls "$work"/dist/*.whl)"
uv run python scripts/validate_wheel.py "$wheel"
uv run --with twine twine check --strict "$work"/dist/*

# A venv with only the wheel and its locked dependencies: a payload missing
# from the wheel fails here even though it exists in the checkout.
uv venv --quiet --python 3.14 "$work/venv"
uv export --quiet --frozen --no-dev --no-emit-project -o "$work/requirements.txt"
uv pip install --quiet --python "$work/venv/bin/python" -r "$work/requirements.txt"
uv pip install --quiet --python "$work/venv/bin/python" --no-deps "$wheel"
export WHEEL="$wheel" INDEXED="$work/venv/bin/indexed" PYTHON="$work/venv/bin/python"

"$PYTHON" -I tests/e2e/smoke_graph.py
tests/e2e/smoke_claude_code.sh
tests/e2e/smoke_codex.sh
# The OpenCode smoke drives the real host. CI installs it; a local run without
# it says so instead of passing silently.
if command -v opencode >/dev/null 2>&1; then
  tests/e2e/smoke_opencode.sh
elif [ -n "${CI:-}" ]; then
  echo "opencode is not installed, so the host smoke cannot run" >&2
  exit 1
else
  echo "SKIPPED: OpenCode host smoke (npm i -g @opencode/cli@2.3.2)"
fi
