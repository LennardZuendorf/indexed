---
type: tech
updated: 2026-12-25
applies: "src/indexed/cli/**"
---

# Machine envelope and prompt gate

## `indexed.cli/1`

`--output json` (root option, wins over `INDEXED_OUTPUT=json`) prints one
envelope on stdout for success and failure; other stdout goes to stderr
(`config` text is dropped). Fields, error codes and per-command `data`:
[reference](../../../reference/cli-output.md).

- An incompatible change bumps the schema number; added keys do not.
- Types: `protocols/cli_output.py`. Reporting: `cli/output.py`. Capture and
  emit: `cli/output_runner.py`.
- A command is listed in `output_runner._COVERED` or is refused as
  `usage_error`. `mcp run`, `mcp dev` and `lsp` own stdout and are excluded.
- `index watch` prints one line per update pass.
- `index links` and `index trail` put their `indexed.links/1` and
  `indexed.trail/1` payloads in `data`.
- Search extras are added in the CLI after `build_search_payload`, so MCP
  payloads do not carry them.
- `index remove` needs `--force` here; `--simple-output` removes without it.

## Prompt gate

`prompts.can_prompt()` is true only with a terminal on stdin and stdout, no
machine output, and `CI` and `INDEXED_NO_INPUT` unset (or `0`, `false`, `no`).

- `cli/utils/prompts.py` is the only caller of `questionary`, imported on first
  use. Every question goes through it, after the gate.
- Without a person a command fails and names the flag or variable to set.
  Removing or overwriting needs `--force`; piped `y` is not read.
- Cancelling a prompt exits 130.
- `cli/wizards.py` holds the pickers and create wizard; sources come from
  `SOURCE_SPECS`.
