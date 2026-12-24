#!/usr/bin/env bash
# indexed-plugin v1 — installed by `indexed install`.
#
# Session-start nudge: when indexed has collections, tell the agent once, at the
# start of a session, to search by meaning before reaching for grep. It only
# adds context (no decision, no permission change) and is silent otherwise.
#
# Remove with `indexed install --remove`.
set -uo pipefail

payload=$(cat 2>/dev/null || true)
{{GATE}}

# Baked in at install as shell-quoted data; the environment still wins.
INDEXED_COLLECTIONS_DEFAULT={{COLLECTIONS_ROOT}}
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

printf '%s\n' {{OUTPUT}}
