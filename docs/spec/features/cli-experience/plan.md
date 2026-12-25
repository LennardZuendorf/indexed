---
type: feature-plan
feature: cli-experience
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: CLI Experience — Plan

**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md)

Each unit below is one feature commit, plus review fixes,  on `claude/cli-experience`, written test first. Every unit also
passes `uv run ruff check`, `uv run ty check` and the CLI tests.

### cli-experience/1 — Prompt gate

- Status: ✅ · Requirements: R5
- Work: Add `questionary` and `prompts.py`; gate every existing prompt.
- Verification: Piped and CI runs of create, remove and credentials fail with the flag named; nothing is written.

### cli-experience/2 — Pickers and wizard

- Status: ✅ · Requirements: R4
- Work: Pickers for bare commands and the create wizard.
- Verification: Each row of the prompt table; cancel writes nothing; piped runs keep today's usage error.

### cli-experience/3 — Search view

- Status: ✅ · Requirements: R1
- Work: The new human search layout.
- Verification: Render tests at 60, 80 and 120 columns, ASCII stream, `NO_COLOR`; `--json` byte-identical.

### cli-experience/4 — Browser

- Status: ✅ · Requirements: R2
- Work: `search -i`.
- Verification: Each action with a scripted picker; exit 2 when piped.

### cli-experience/5 — Envelope core

- Status: not in this branch (built on `claude/cli-experience`, stacked on top) · Requirements: R3
- Work: `indexed.cli/1`, errors, search, expand, inspect.
- Verification: One JSON document for success, usage error and crash; MCP golden test unchanged.

### cli-experience/6 — Envelope everywhere

- Status: not in this branch (built on `claude/cli-experience`, stacked on top) · Requirements: R3
- Work: The envelope for the other commands.
- Verification: A test walks the command tree and fails for a command with no envelope.

### cli-experience/7 — Docs

- Status: ✅ · Requirements: R1, R3, R4
- Work: README, output-format notes, sample transcripts.
- Verification: `vibe-spec validate`; full suite before push. The envelope notes follow units 5 and 6.

## Requirements Trace

| Requirement | Units |
|---|---|
| R1 | 3, 7 |
| R2 | 4 |
| R3 | 5, 6, 7 |
| R4 | 2, 7 |
| R5 | 1 |
