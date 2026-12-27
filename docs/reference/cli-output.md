# CLI machine output (`indexed.cli/1`)

`indexed --output json <command>` or `INDEXED_OUTPUT=json` prints one JSON document on
stdout, for success and failure alike. `--output` is a root option: it goes before the
command, and wins over the variable. Nothing prompts in this mode; logs go to stderr.

`--json` (search, expand, trail, links), `--simple-output` and the MCP tools keep their own payloads.

## Envelope

| Key | Type | Meaning |
|---|---|---|
| `schema` | string | `indexed.cli/1`. Added keys keep the number; an incompatible change bumps it. |
| `command` | string | The canonical route (`index search`), whichever alias was typed; `indexed` for the bare command. |
| `ok` | bool | True exactly when `exit_code` is 0. |
| `exit_code` | int | The process exit code. |
| `elapsed_ms` | int | Run time. |
| `version` | string | The installed version. |
| `store` | object, null | `{mode, path, definition}`: `global` or `local`, the collections directory, and the `indexed.toml` that scoped the command. Null when the command resolved no store. |
| `data` | object, null | Per command, below. Can be filled in even when `ok` is false. |
| `warnings` | object[] | `{code, message}`. Codes: `outside_selection`, `no_collections`, `store_notice`, `collection_unavailable`, `search_option_skipped`, `validation`, `read_only`. |
| `errors` | object[] | `{code, message, hint}`. `hint` is a command, flag or variable name, or null. |

## Error codes

| `code` | Meaning |
|---|---|
| `usage_error` | The command line or a value in it is not accepted. |
| `missing_argument` | A required argument or value is missing. |
| `confirmation_required` | Removing or overwriting needs `--force`. |
| `collection_not_found` | No collection by that name. |
| `collection_unavailable` | The collection exists but cannot be used. |
| `config_invalid` | Configuration, `indexed.toml` or an agent install problem. |
| `storage_error` | Reading or writing storage failed. |
| `source_failed` | A source or the model download could not be processed. |
| `internal_error` | Anything else. |
| `cancelled` | Ctrl+C or an aborted run. |

## `data` by command

| Command | `data` |
|---|---|
| `index search` | The [`indexed.search/1`](search-output.md) keys, plus `collection_details.<name>` = `{engine, embedding_model, updated_time, freshness}`, `limits` = `{max_docs, max_chunks, min_relevance, rerank}`, and per hit `rank` (1 is most relevant) and `matched_terms`. |
| `index expand` | The [`indexed.expand/1`](expand-output.md) payload. |
| `index inspect` | `collections[]` with the keys `--simple-output` prints, and `totals` = `{collections, documents, chunks, size_bytes}`. |
| `index create <type>`, `index update`, `index watch` | `collections[]` = `{name, source_type, status, documents, chunks, deltas: {documents, chunks}, size_bytes, duration_ms, error}`. `status` is `created`, `updated` or `failed`; `error` is null or the matching `errors[]` item. |
| `index remove` | `{name, path, documents, chunks, bytes_freed}`. Needs `--force`. |
| `config get` | `{key, value, source}`; `source` is a config file path, a layer name or `default`. |
| `config list` | `{values, sources}`; `sources` maps each dotted key to where it came from. A section argument keeps only that section; an unknown one leaves both empty. |
| `config set` | `{key, previous, value, applied, path}`. |
| `config validate` | `{valid, errors: [{path, message, source}], path}`. |
| `install <host>` | `{host, action, dry_run, changes: [{label, path, action}]}`; Codex may add `hook_trust`. A bare `install` over several agents reports `{hosts: [...]}` of these. |
| `init` | `{paths: {root, collections}, model: {name, action}, definition, sources, missing}`. |
| `index history search`, `index history open`, `index navigate`, `index links`, `index trail`, `runtime status`, `runtime stop`, `mcp inspect`, `debug` | The object the command returns as JSON without the envelope. |
| `index docs`, `info docs`, `mcp docs` | `{url, opened}`; no browser is opened. |
| `info license` | `{source, url, text}`. |
| `indexed` | `{commands: [{command, summary}]}` |
| `indexed --version` | `{version}` |
| any command with `--help` | `{help}` |

Secret config values are masked.

## Special cases

- `index watch` prints one compact envelope per update pass, one per line.
- `index update` adds `missing_collections`, `left_alone` and `read_only` to `data` when a
  run skipped something; each `read_only` name also raises a `read_only` warning.
- `init` never asks under this option: pass `--write-definition` or `--trust-host`. A source
  it cannot build is one `source_failed` error.
- `mcp run`, `mcp dev` and `lsp` own stdout for their protocol and ignore `--output json`
  (their `--help` still answers with an envelope).
- `index create` needs its source type here; the bare group is refused with
  `missing_argument` (an unknown source type is a `usage_error`).
- For a Git-checkout collection, `index update` and `index watch` count the current
  checkout's index; `deltas` compare with what that checkout had indexed before, or with
  nothing on its first pass.
