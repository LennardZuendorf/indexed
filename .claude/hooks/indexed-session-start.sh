#!/usr/bin/env bash
# Session-start nudge for the Claude Code plugin in this repository: when indexed
# has collections, say once to search by meaning. Silent otherwise.
# `indexed install` writes its own copy from installers/common/.
set -uo pipefail

payload=$(cat 2>/dev/null || true)

INDEXED_COLLECTIONS_DEFAULT="$HOME/.indexed/data/collections"
INDEXED_COLLECTIONS_HOME="${INDEXED_COLLECTIONS_HOME:-$INDEXED_COLLECTIONS_DEFAULT}"

project="${CLAUDE_PROJECT_DIR:-${PWD:-}}"

indexed=false
[ -n "$project" ] && [ -f "$project/.indexed/collections.json" ] && indexed=true
if [ "$indexed" = false ]; then
  for candidate in "$INDEXED_COLLECTIONS_HOME"/*; do
    if [ -e "$candidate" ]; then
      indexed=true
      break
    fi
  done
fi
[ "$indexed" = true ] || exit 0

printf '%s\n' '{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "indexed semantic search is set up here and has indexed collections. For questions about behaviour, ownership or intent, call the `search` tool of the `indexed` MCP server (`mcp__plugin_indexed_indexed__search`) before grep/glob, then open the file at the hit'"'"'s line span. Skills: index-use (search), index-create, index-update."}}'
