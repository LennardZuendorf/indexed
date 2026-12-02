#!/usr/bin/env bash
# Print the exports that make a card worktree use the repository's one environment.
#
#   eval "$(scripts/worktree-env.sh)"
#
# A linked worktree carries its own pyproject.toml, so uv gives it its own .venv — 5.4 GB of
# packages per card. Pointing UV_PROJECT_ENVIRONMENT at the main checkout's environment keeps
# one site-packages tree, and UV_NO_SYNC keeps a worktree from rewriting that environment's
# editable install to itself. PYTHONPATH puts the worktree's src ahead of the shared .pth, so
# tests run the worktree's code against the shared environment.
set -euo pipefail

if ! root=$(git rev-parse --show-toplevel 2>/dev/null); then
  printf 'worktree-env: not inside a git checkout\n' >&2
  exit 1
fi
common=$(git rev-parse --path-format=absolute --git-common-dir)
main=$(dirname "$common") # <repo>/.git -> <repo>, from the main checkout and from a worktree
venv="$main/.venv"

if [ ! -x "$venv/bin/python" ]; then
  printf 'worktree-env: no environment at %s; run `uv sync --all-groups` in %s first\n' \
    "$venv" "$main" >&2
  exit 2
fi

printf 'export UV_PROJECT_ENVIRONMENT=%q\n' "$venv"

if [ "$root" = "$main" ]; then
  # The main checkout owns the shared environment; it must keep the right to sync it.
  printf 'worktree-env: main checkout — sync allowed, worktree exports not set\n' >&2
  exit 0
fi

printf 'export UV_NO_SYNC=1\n'
printf 'export PYTHONPATH=%q\n' "$root/src"
