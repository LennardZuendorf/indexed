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
# jq builds the payload so the quotes inside the reminder are escaped once, by
# JSON, instead of by hand inside a heredoc.
set -euo pipefail

INPUT=$(cat)
TOOL_NAME=$(printf '%s' "$INPUT" | jq -r '.tool_name // "Grep"')

jq -n --arg tool "$TOOL_NAME" '{
  hookSpecificOutput: {
    hookEventName: "PreToolUse",
    additionalContext: (
      "This project has the indexed MCP server with semantic search. Prefer "
      + "mcp__indexed__search(query=\"...\") or "
      + "mcp__indexed__search_collection(collection=\"...\", query=\"...\") over "
      + $tool + " for concept-based code search. Use " + $tool
      + " only for exact pattern / filename matching."
    )
  }
}'
