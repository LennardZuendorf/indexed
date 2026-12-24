#!/usr/bin/env bash
# indexed-plugin v1 — installed by `indexed install`.
#
# Session-start nudge: when indexed has collections and this project (or the
# pinned workspace) has an indexed.toml, tell the agent once, at the start of a
# session, to search by meaning before reaching for grep. It only adds context
# (no decision, no permission change) and is silent otherwise.
#
# Remove with `indexed install --remove`.
set -uo pipefail

payload=$(cat 2>/dev/null || true)
{{GATE}}

# Baked in at install as shell-quoted data; the environment still wins.
INDEXED_COLLECTIONS_DEFAULT={{COLLECTIONS_ROOT}}
INDEXED_COLLECTIONS_HOME="${INDEXED_COLLECTIONS_HOME:-$INDEXED_COLLECTIONS_DEFAULT}"
INDEXED_WORKSPACE_PINNED={{WORKSPACE}}

project="${CLAUDE_PROJECT_DIR:-${PWD:-}}"

indexed=false
for candidate in "$INDEXED_COLLECTIONS_HOME"/*; do
  if [ -e "$candidate" ]; then
    indexed=true
    break
  fi
done
[ "$indexed" = true ] || exit 0

# Search answers only in a scope: an indexed.toml at or above a directory, below HOME.
scoped() {
  local dir boundary
  [ -n "${1:-}" ] || return 1
  dir=$(CDPATH='' cd -P -- "$1" 2>/dev/null && pwd) || return 1
  boundary=$(CDPATH='' cd -P -- "${HOME:-/}" 2>/dev/null && pwd)
  while [ "$dir" != "$boundary" ]; do
    [ -f "$dir/indexed.toml" ] && return 0
    [ "$dir" = / ] && return 1
    dir=${dir%/*}
    dir=${dir:-/}
  done
  return 1
}
scoped "$project" || scoped "${INDEXED_WORKSPACE:-}" || scoped "$INDEXED_WORKSPACE_PINNED" || exit 0

printf '%s\n' {{OUTPUT}}
