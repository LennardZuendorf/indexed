---
type: feature-plan
feature: notion-connector
sibling: product.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Notion Connector — Plan

**Goal:** Index Notion pages and database rows, update them incrementally, and drop removed ones (#91).

**Architecture:** A new `connectors/notion/` package behind the existing connector protocol. `from_manifest` diffs a fresh inventory against `notion_state.json` and returns the deletions. Core does not change.

**Tech Stack:** `notion-client` 3.x on `httpx`, `ParsingModule`, pytest with `httpx.MockTransport`.

**Spec:** [product.md](product.md), [tech.md](tech.md)

## Global Constraints

- `Notion-Version: 2026-03-11`; markdown is requested with `markdown_version=v2`.
- SDK retry off; `utils/retry.execute_with_retry` with 6 attempts; `429` and `529` honour `Retry-After`.
- Token: `NOTION_TOKEN`, never TOML, never in the manifest, state or logs.
- `notion_client` is imported inside functions only. No module is named `notion_client`.
- No `core` import in `connectors`, `utils` or `config`. `composition.py` changes by two lines.
- Delete only on `object_not_found`, `in_trash` or out of root scope. `401`/`403` abort.
- Growth over `main`: at most 2,500 source and 3,300 test lines.
- `uv run` everything; ty at 0 diagnostics; ruff clean; coverage above 85%.
- Commits: one line, at most 50 characters, authored as `AGENTS.md` says.

## Review Focus

- One page listed by search and by a data source, or one id written dashed and undashed: one document.
- A root given as a Notion URL or undashed id: resolves; anything else is a named configuration error.
- A parent block that answers `404` during an ancestry walk: the page keeps its stored parent and is not deleted for it.
- A page with no title and no body: one document titled `Untitled`, no crash.
- A property type the code does not know: skipped, the page still indexes.

---

### Task 1: Dependency and retry

**Files:** Modify `pyproject.toml`, `uv.lock`, `src/indexed/utils/retry.py`. Test: the existing retry tests under `tests/unit/indexed/utils/`.

**Interfaces:** Produces `529 in TRANSIENT_HTTP_STATUS`; `Retry-After` honoured for 429 and 529.

- [ ] Write `test_529_is_transient_and_waits_retry_after`: an error with `status_code=529` and `response.headers={"Retry-After": "7"}` fails once; assert `time.sleep` got `7.0`.
- [ ] Run it: FAIL. Implement. Run it: PASS.
- [ ] `uv add "notion-client>=3.1,<4"`. Run `uv run python -c "import notion_client"`: exit 0.
- [ ] Commit `build(deps): add notion-client, retry 529`.

### Task 2: Config and API client

**Files:** Create `connectors/notion/{__init__,schema,api}.py`, `tests/unit/indexed/connectors/notion/{fake_notion,test_api,test_schema}.py`.

**Interfaces:** Produces
- `NotionConfig(token: str | None, root_page_ids: list[str] | None, max_chunk_tokens: int = 512)`, `get_token() -> str`, `normalize_id(value: str) -> str` (dashed lowercase UUID, from id or URL; `ValueError` otherwise).
- `NotionAPI(token: str, *, transport: httpx.BaseTransport | None = None)` with `search_objects() -> Iterator[dict]`, `data_source_rows(id) -> Iterator[dict]`, `page(id) -> dict | None`, `database(id) -> dict | None`, `data_source(id) -> dict | None`, `block(id) -> dict | None`, `markdown(id) -> dict | None`, `relation_ids(page_id, property_id) -> list[str]`, `workspace() -> str`. `None` means `object_not_found`.
- `NotionAPIError(status_code: int, code: str, response)`.
- `FakeNotion`: an in-memory workspace serving these routes through `httpx.MockTransport`, with `add_page`, `edit`, `trash`, `unshare`, `hide_from_search` and a `requests` log. Later tasks test against it.

- [ ] Tests: `test_search_follows_cursors` (3 pages of results, all returned); `test_missing_page_is_none`; `test_forbidden_raises` (403 `restricted_resource`); `test_rate_limit_waits_and_retries`; `test_rate_limit_outlasting_retries_raises`; `test_requests_pin_version_and_markdown_v2`; `test_query_limit_reached_warns`; `test_normalize_id_accepts_url_and_undashed`; `test_token_from_env`.
- [ ] Run: FAIL. Implement. Call markdown through `client.request(path=..., method="GET", query=...)`: the SDK's `retrieve_markdown` drops `markdown_version`.
- [ ] `uv run pytest tests/unit/indexed/connectors/notion -q`: PASS. Commit `feat(notion): config and API client`.

### Task 3: Links and converter

**Files:** Create `connectors/notion/{links,notion_document_converter}.py`, `test_links.py`, `test_converter.py`.

**Interfaces:** Consumes `normalize_id`. Produces
- `rewrite_tags(markdown: str, titles: Mapping[str, str]) -> str`
- `extract_links(body: str, parent_url: str | None, properties: Mapping[str, list[str]]) -> list[dict]` with keys `url`, `via`, `kind`, `ref` as the table in tech.md.
- `page_url(id: str) -> str`: `https://www.notion.so/<32 hex>`.
- `NotionDocumentConverter(max_chunk_tokens=512).convert(doc)` yielding `{id, url, modifiedTime, text, chunks}`. Input `doc`: `{"page", "markdown", "parent_path": list[str], "parent_id", "relations": {name: [(id, title)]}}`.

- [ ] Tests: each of `<page>`, `<database>`, `<mention>` (paired and self-closing), `<bookmark>`, `<embed>`, `<unknown>` survives chunking as a URL in some `indexedData`; `test_link_kinds` (GitHub issue and PR give `ref="acme/api#12"`, Notion page gives its id); `test_every_link_is_in_indexed_text`; `test_links_only_on_header_chunk`; `test_unknown_property_type_is_skipped`; `test_untitled_empty_page`; `test_parser_failure_stays_bounded` (patched parser raises; no chunk above `max_chunk_tokens * 4` characters and no text lost).
- [ ] Run: FAIL. Implement. PASS. Commit `feat(notion): convert pages and record links`.

### Task 4: Inventory, scope, diff, state

**Files:** Create `connectors/notion/inventory.py`, `test_inventory.py`.

**Interfaces:** Consumes `NotionAPI`. Produces
- `PageRecord(id, last_edited_time, parent_id: str | None, children: list[str], shown_titles: dict[str, str])`
- `NotionState(synced_at: str, workspace: str, pages: dict[str, PageRecord])`, `load(dir) -> NotionState` (missing file: `ConfigurationError` naming `index create`), `save(dir)` atomic, file `notion_state.json`.
- `take_inventory(api, known: NotionState | None, roots: list[str] | None) -> Inventory(pages: dict[str, dict], titles: dict[str, str], parents: dict[str, str | None])`
- `diff(inventory, state) -> tuple[list[str], list[str]]` (changed, deleted).

- [ ] Tests: `test_rows_come_from_data_sources`; `test_page_hidden_from_search_is_kept`; `test_trashed_and_unshared_are_deleted`; `test_forbidden_aborts`; `test_roots_keep_descendants_only` (through page, data source and block parents); `test_moved_out_of_root_is_deleted`; `test_missing_root_aborts_and_names_it`; `test_all_gone_and_empty_inventory_aborts`; `test_duplicate_listing_is_one_page`; `test_unreadable_parent_block_keeps_stored_parent`; `test_unchanged_is_not_changed`; `test_edit_within_two_minutes_of_sync_is_changed`; `test_renamed_parent_changes_children`; `test_missing_state_is_an_error`.
- [ ] Run: FAIL. Implement. PASS. Commit `feat(notion): inventory, scope and diff`.

### Task 5: Reader, connector, registration

**Files:** Create `connectors/notion/{notion_document_reader,connector}.py`, `test_connector.py`. Modify `connectors/{__init__,registry}.py`, `protocols/models.py`, `cli/composition.py`, `config/source_declarations.py`, `tests/unit/indexed/config/test_source_declarations.py`.

**Interfaces:** Consumes Tasks 2–4. Produces
- `NotionDocumentReader(api, inventory, ids: list[str], roots)` with `read_all_documents`, `get_number_of_documents`, `get_reader_details() -> {"type": "notion", "rootPageIds": roots}`, and `fetched: dict[str, PageRecord]`.
- `NotionConnector` with `META`, `config_spec`, `from_config`, `from_manifest`, `save_state(storage_path)`.
- Registry key `notion`, namespace `sources.notion`, path key `url` (never written: the config has no URL). `SOURCE_KEYS["notion"] = (frozenset(), frozenset({"root_page_ids"}))`; `CREDENTIAL_ENV_VARS["notion"] = {"token": (("NOTION_TOKEN", ""),)}`, `root_page_ids` checked as a list of strings.

- [ ] Tests, the last through `indexed.core.engine` create and update against `FakeNotion`: `test_reader_details_hold_no_token`; `test_failed_page_keeps_old_entry_and_is_retried`; `test_truncated_markdown_fetches_subtrees`; `test_link_preview_url_is_resolved`; `test_update_fetches_only_the_edited_page` (markdown requests == that one id; trashed and unshared pages leave search results; a search-hidden page stays).
- [ ] Run: FAIL. Implement: `from_manifest` takes the inventory, returns `ConnectorRun(reader, converter, deleted, save)`; `save` keeps the old record for a page that failed.
- [ ] `uv run pytest tests/unit/indexed/connectors tests/unit/indexed/config -q`: PASS. `uv run python scripts/check_imports.py`: clean. Commit `feat(notion): connector and registration`.

### Task 6: CLI

**Files:** Modify `cli/knowledge/commands/{create,_create_commands,_create_options,_create_schema}.py`, `cli/utils/{credentials,format}.py`. Test: `tests/unit/indexed/knowledge/commands/test_create.py`, `tests/unit/indexed/utils/test_credentials.py`, `tests/system/test_connectors_e2e_cli.py`.

**Interfaces:** Consumes `NotionConfig`, `NotionConnector`. Produces `indexed index create notion [--collection NAME=notion] [--token T] [--root-page-id ID]...`, `ensure_notion_credentials(config_service, namespace)`.

- [ ] Tests: `test_create_notion_passes_roots`; `test_missing_notion_token_prompts_and_saves_to_env`; `test_bad_root_id_exits_with_message`; e2e create, search, update against the stub.
- [ ] Run: FAIL. Implement, mirroring Outline. Help text writes config keys unbracketed. PASS.
- [ ] `uv run indexed index create notion --help`: lists the three options. Commit `feat(notion): create command`.

### Task 7: Eval cases and gates

**Files:** Modify `src/indexed/eval/{connector_wire,connector_suite}.py`, `eval/connectors/cases.json`, `eval/connectors/report.json`, `README.md`.

- [ ] Run `uv run pytest tests/unit/indexed/eval/test_connector_suite.py -q`: FAIL naming `notion`.
- [ ] Add the wire mock, host and cases for `notion`. PASS. Regenerate the report with the command in `eval/README.md`; if it cannot run here, say so.
- [ ] README: add Notion to the source lists and the `indexed.toml` key table.
- [ ] `uv run pytest -q`, `uv run ty check`, `uv run ruff check . && uv run ruff format --check .`, `uv run python scripts/check_sizes.py --baseline-ref origin/main`: all clean.
- [ ] Commit `test(notion): eval cases and docs`.

## Wrap-up (in `feature.compound`, `these hubs are frozen until then)

Update `areas/indexing.md`, `tech/connectors/connectors-implemented.md`,
`connectors-change-tracking.md`, `tech/http-retry-policy.md`, the `indexed.toml` key table in
`features/project-init/tech.md`; bump `updated:`; add the lesson; open a follow-up issue for
comments and attachments only if Lennard asks.
