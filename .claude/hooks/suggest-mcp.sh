#!/usr/bin/env bash
# PreToolUse nudge: remind Claude about the indexed MCP server when
# Grep/Glob is used. Non-blocking — the tool still runs.
#
# Context only: no `permissionDecision`. Emitting "allow" here auto-approves
# every Grep/Glob, including one outside the project, and for "allow" the
# `permissionDecisionReason` is written to the debug log rather than to Claude,
# so the reminder never arrived. `additionalContext` is what Claude Code
# attaches to the tool result, and it leaves the permission flow untouched
# (same contract as installers/claude-code/indexed-suggest-mcp.sh).
#
# Nothing beyond bash is required: jq reads the payload when it is installed and
# a case match covers a machine without it. The reminder is escaped with bash
# substitutions — hand-escaping JSON in a heredoc is what the previous payload
# got wrong.
set -euo pipefail

payload=$(cat 2>/dev/null || true)

tool=""
if command -v jq >/dev/null 2>&1; then
  tool=$(printf '%s' "$payload" | jq -r '.tool_name // empty' 2>/dev/null || true)
fi
if [ -z "$tool" ]; then
  case "$payload" in
    *Grep*) tool="Grep" ;;
    *Glob*) tool="Glob" ;;
    *) tool="Grep/Glob" ;;
  esac
fi

context="This project has the indexed MCP server with semantic search. Prefer mcp__indexed__search(query=\"...\") over ${tool}, or mcp__plugin_indexed_indexed__search when the plugin provides the server. Narrow to one collection with mcp__indexed__search_collection(collection=\"...\", query=\"...\"), or mcp__plugin_indexed_indexed__search_collection on a plugin install. Follow a hit to its file:line before editing; use ${tool} only for exact patterns or filenames."

# Only quotes and backslashes can appear in the context; bash escapes both.
escaped=${context//\\/\\\\}
escaped=${escaped//\"/\\\"}
printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"%s"}}\n' "$escaped"
