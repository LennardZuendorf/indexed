#!/usr/bin/env bash
# Build the wheel or use a prebuilt wheel, then drive the installed host smokes.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
wheel=""
python=""
host="all"
require_hosts="${CI:-}"
while (($#)); do
  case "$1" in
    --wheel) wheel="${2:?--wheel requires a path}"; shift 2 ;;
    --python) python="${2:?--python requires a path}"; shift 2 ;;
    --host) host="${2:?--host requires a name}"; shift 2 ;;
    --require-hosts) require_hosts=1; shift ;;
    -h|--help)
      echo "Usage: $0 [--wheel PATH [--python PATH]] [--host all|claude-code|codex|opencode] [--require-hosts]"
      exit 0 ;;
    *) echo "Unexpected argument: $1" >&2; exit 2 ;;
  esac
done
case "$host" in
  all|claude-code|codex|opencode) ;;
  *) echo "Unknown host: $host" >&2; exit 2 ;;
esac
if [[ -n "$python" && -z "$wheel" ]]; then
  echo "--python requires --wheel" >&2
  exit 2
fi
if [[ -n "$wheel" ]]; then
  wheel="$(cd "$(dirname "$wheel")" && pwd)/$(basename "$wheel")"
  test -f "$wheel"
fi
if [[ -n "$python" ]]; then
  python="$(cd "$(dirname "$python")" && pwd)/$(basename "$python")"
  test -x "$python"
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export TMPDIR="$work"

if [[ -z "$wheel" ]]; then
  # hatch-vcs takes the version from git tags, so callers need a full clone.
  (
    cd "$root"
    uv run --no-sync python scripts/release_check_steps.py --show-build-constraints > "$work/build-constraints.txt"
    uv build --build-constraints "$work/build-constraints.txt" --out-dir "$work/dist"
  )
  wheels=("$work"/dist/*.whl)
  [[ ${#wheels[@]} -eq 1 && -f "${wheels[0]}" ]]
  wheel="${wheels[0]}"
  (cd "$root" && uv run python scripts/validate_wheel.py "$wheel")
  (cd "$root" && uv run --with twine twine check --strict "$work"/dist/*)
fi

if [[ -z "$python" ]]; then
  # Keep the installed product isolated from the editable development install.
  uv venv --quiet --python 3.14 "$work/venv"
  (cd "$root" && uv export --quiet --frozen --no-dev --no-emit-project -o "$work/requirements.txt")
  uv pip install --quiet --python "$work/venv/bin/python" -r "$work/requirements.txt"
  uv pip install --quiet --python "$work/venv/bin/python" --no-deps "$wheel"
  python="$work/venv/bin/python"
fi

INDEXED="${python%/*}/indexed"
export WHEEL="$wheel" INDEXED PYTHON="$python"
export HOME="$work/home" XDG_CONFIG_HOME="$work/config" XDG_DATA_HOME="$work/data"
export XDG_CACHE_HOME="$work/cache" XDG_STATE_HOME="$work/state"
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME"
unset PYTHONPATH PYTHONHOME CODEX_HOME
mkdir "$work/workspace"
cd "$work/workspace"

"$PYTHON" -I "$root/scripts/release_check_install.py" "$WHEEL" "$INDEXED"
"$PYTHON" -I "$root/tests/e2e/smoke_graph.py"

if [[ "$host" == all || "$host" == claude-code ]]; then
  "$root/tests/e2e/smoke_claude_code.sh"
fi
if [[ "$host" == all || "$host" == codex ]]; then
  "$root/tests/e2e/smoke_codex.sh"
fi
if [[ "$host" == all || "$host" == opencode ]]; then
  if command -v opencode >/dev/null 2>&1; then
    "$root/tests/e2e/smoke_opencode.sh"
  elif [[ -n "$require_hosts" || "$host" == opencode ]]; then
    echo "opencode is not installed, so the host smoke cannot run" >&2
    exit 2
  else
    echo "SKIPPED: OpenCode host smoke (npm i -g @opencode/cli@2.3.2)"
  fi
fi
