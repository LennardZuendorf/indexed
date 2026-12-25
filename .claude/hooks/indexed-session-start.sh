#!/usr/bin/env bash
# Session-start nudge for the Claude Code plugin in this repository: when indexed
# has collections and the project has an indexed.toml, say once to search by
# meaning. Silent otherwise.
# `indexed install` writes its own copy from installers/common/.
set -uo pipefail

payload=$(cat 2>/dev/null || true)

INDEXED_COLLECTIONS_DEFAULT="$HOME/.indexed/data/collections"
INDEXED_COLLECTIONS_HOME="${INDEXED_COLLECTIONS_HOME:-$INDEXED_COLLECTIONS_DEFAULT}"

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
scoped "$project" || scoped "${INDEXED_WORKSPACE:-}" || exit 0

printf '%s\n' '{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "indexed semantic search is set up here and has indexed collections. For questions about behaviour, ownership or intent, call the `search` tool of the `indexed` MCP server (`mcp__plugin_indexed_indexed__search`) before grep/glob, then open the file at the hit'"'"'s line span. Skills: index-use (search), index-create, index-update."}}'
