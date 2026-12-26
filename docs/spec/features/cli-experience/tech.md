---
type: feature-tech
feature: cli-experience
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: CLI Experience — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

## Search view

```
⌜▪⌟ "where are secrets stored" · demo · 2 hits · top 5 per collection, more may match · 0.4s

 1  Workspace Selection › Non-goals                      0.51 ⣿⣿⣿⣿⣀⣀⣀⣀
    demo · features/workspace-selection/product.md
    │ Credential relocation. .env stays where it is; the definition adds
    │ no second path to secrets.

 2  Lessons Learned › Simplify (Feature 14)              0.47 ⣿⣿⣿⣿⣀⣀⣀⣀
    demo · lessons.md · L412–430
    │ Mask secrets on the returned VALUE, not just the queried key. …

Next  indexed index expand <ref of hit 1>  ·  -i to browse  ·  -l 10 for more
```

- Changes `cli/knowledge/commands/search_render.py` only. Relevance, floor, cap note,
  name-match note, advisories, `--verbose` rows and `--compact` / `--no-content` stay.
- The excerpt is a window of the passage around the first query word, still literal text.
- Query words are matched by a small stopword-free tokenizer in the CLI, for display only.
- A browser for `-i` lives in `cli/search_browser.py`.

## Machine envelope

**Not shipped in this branch** (plan units 5 and 6): the design below is built on
`claude/cli-experience`, stacked on top. `--output json` and `INDEXED_OUTPUT` do not exist here.

```json
{"schema": "indexed.cli/1", "command": "index search", "ok": true, "exit_code": 0,
 "elapsed_ms": 412, "version": "0.3.2",
 "store": {"mode": "global", "path": "…", "definition": "…/indexed.toml"},
 "data": {"schema": "indexed.search/1", "…": "…"},
 "warnings": [{"code": "outside_selection", "message": "…"}],
 "errors": []}
```

- Selected by the root option `--output json` or `INDEXED_OUTPUT=json`. It implies simple
  output, so nothing prompts and logs stay on stderr.
- Types live in `protocols/cli_output.py`; emit helpers in `cli/output.py`.
- `command` is the canonical route, whichever alias was typed.
- An incompatible change bumps the number. Added keys do not.
- Error `code` values: `usage_error`, `missing_argument`, `confirmation_required`,
  `collection_not_found`, `collection_unavailable`, `config_invalid`, `storage_error`,
  `source_failed`, `cancelled`, `internal_error`. `hint` is a command or a variable name.

| Command | `data` |
|---|---|
| `index search` | the `indexed.search/1` keys, plus per hit `rank` and `matched_terms`, per collection engine, model, `updated_time`, `freshness`, and the effective `limits` |
| `index expand` | the `indexed.expand/1` payload |
| `index inspect` | `collections[]` with today's keys, plus totals |
| `index create`, `index update` | per collection: source type, documents, chunks, deltas, bytes, duration, status |
| `index remove` | name, path, documents, chunks, bytes freed |
| `config *` | the values, masked as today, with the file or layer each came from |
| `install <host>`, `init` | planned or applied changes with paths |
| `index history`, `index navigate`, `info`, `runtime`, `mcp inspect` | today's object |

`index watch` prints one envelope per update pass, one per line. `mcp run`, `mcp dev` and
`lsp` own stdout as a protocol and are excluded. The search extras are added in the CLI,
after `build_search_payload`, so MCP keeps its 50,000 byte ceiling and golden payload.

## Prompts

- `cli/utils/prompts.py` is the only caller of `questionary`, imported on first use.
  `can_prompt()` is the single gate for R5.
- `questionary` is a new dependency. #174 asked for none; this departs from it. Replacing
  it means rewriting that one module.
- `cli/wizards.py` holds the create wizard and pickers. Sources come from `SOURCE_SPECS`,
  so a new connector appears without a wizard change.
- Every existing `console.input`, `Prompt.ask`, `Confirm.ask` and `typer.confirm` moves
  behind the gate.

| Bare command | On a terminal |
|---|---|
| `index create` | source, fields, name, review |
| `index search` | query, then collection when more than one |
| `index remove`, `index watch` | pick a collection |
| `index expand` | paste a reference |
| `config get`, `config set` | pick a key, then a value |
| `install` | pick hosts, preview, confirm |

`index update` and `index inspect` keep acting on all collections. `index history` and
`index navigate` take a handle, path or line and do not prompt. A source whose URL has a
default uses it without a terminal. The envelope field reference page ships with the
envelope branch.

## Risks

- Other work in flight edits `cli/`. New logic goes into new modules; command files get
  small calls.
- Questions reach stdout; `can_prompt()` requires a terminal there, so pipes stay clean.
