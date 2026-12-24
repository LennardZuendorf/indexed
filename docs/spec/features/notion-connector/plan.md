---
type: feature-plan
feature: notion-connector
sibling: product.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Notion Connector — Plan

**Goal:** Index Notion pages and database rows, update them incrementally, and drop removed ones (#91).

**Architecture:** A `connectors/notion/` package laid out like `connectors/outline/`, behind the existing connector protocol. `from_manifest` diffs a fresh inventory against `notion_state.json` and returns the deletions. Core does not change.

**Tech Stack:** `notion-client` 3.x on `httpx`, `ParsingModule`, pytest with `httpx.MockTransport`.

**Spec:** [product.md](product.md), [tech.md](tech.md)

## Global Constraints

- `Notion-Version: 2026-03-11`; markdown is requested with `markdown_version=v2`.
- SDK retry off; `utils/retry.execute_with_retry` with 6 attempts; `429` and `529` honour `Retry-After`.
- Token: `NOTION_TOKEN`, never TOML, never in the manifest, state or logs.
- `notion_client` is imported inside functions only. No module is named `notion_client`.
- No `core` import in `connectors`, `utils` or `config`. `composition.py` changes by two lines.
- Delete only on `object_not_found`, `in_trash`, out of scope or filtered out. `401`/`403` abort, except on comments.
- Defaults: `include_attachments`, `include_comments`, `ocr_enabled` true; `max_attachment_size_mb` 10; `max_chunk_tokens` 512; `batch_size` 100; `max_concurrent_requests` 3.
- Attachment downloads carry no token; signed URLs never enter indexed text.
- Growth over `main`: at most 2,500 source and 3,300 test lines.
- `uv run` everything; ty at 0 diagnostics; ruff clean; coverage above 85%.
- Commits: one line, at most 50 characters, authored as `AGENTS.md` says.

## Review Focus

- One page listed by search and by a data source, or one id written dashed and undashed: one document.
- A listed id given as a Notion URL or undashed id: resolves; anything else is a named configuration error.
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

### Task 2: Config and reader transport

**Files:** Create `connectors/notion/{__init__,schema,notion_document_reader}.py`, `tests/unit/indexed/connectors/notion/{fake_notion,test_reader,test_schema}.py`.

**Interfaces:** Produces
- `NotionConfig(token, pages: list[str] | None, databases: list[str] | None, exclude: list[str] | None, database_filters: dict[str, dict] | None, include_attachments, include_comments, ocr_enabled, max_attachment_size_mb, max_chunk_tokens, batch_size: int (1..100), max_concurrent_requests: int (1..10))`, `get_token()`, `normalize_id(value) -> str` (dashed UUID from id or URL; `ValueError` otherwise). Ids in all four selection fields are normalized.
- `NotionDocumentReader(token, *, selection fields, options, transport: httpx.BaseTransport | None = None)` with `search_objects()`, `data_source_rows(id, filter: dict | None) -> tuple[list[dict], bool]` (bool: complete), and `page/database/data_source/block/markdown(id) -> dict | None` (`None` is `object_not_found`), `relation_ids(page_id, property_id)`, `comments(page_id) -> list[dict]`.
- `NotionAPIError(status_code, code, response)`.
- `FakeNotion`: in-memory workspace behind `httpx.MockTransport`, with `add_page`, `add_database`, `add_comment`, `add_file`, `edit`, `trash`, `unshare`, `hide_from_search`, filter support for `status`/`select` equals and does_not_equal, and a `requests` log.

- [ ] Tests: `test_search_follows_cursors`; `test_missing_page_is_none`; `test_forbidden_raises`; `test_forbidden_comments_warn_once`; `test_rate_limit_waits_and_retries`; `test_rate_limit_outlasting_retries_raises`; `test_requests_pin_version_and_markdown_v2`; `test_query_passes_filter`; `test_query_limit_reports_incomplete`; `test_rejected_filter_names_database`; `test_normalize_id_accepts_url_and_undashed`; `test_token_from_env`.
- [ ] Run: FAIL. Implement. Call markdown through `client.request(...)`: the SDK's `retrieve_markdown` drops `markdown_version`. Concurrency is `asyncio.to_thread` under a semaphore, so `execute_with_retry` is reused.
- [ ] `uv run pytest tests/unit/indexed/connectors/notion -q`: PASS. Commit `feat(notion): config and reader transport`.

### Task 3: Links and converter

**Files:** Create `connectors/notion/notion_document_converter.py`, `test_converter.py`.

**Interfaces:** Consumes `normalize_id`. Produces
- `rewrite_tags(markdown: str, titles: Mapping[str, str]) -> str`
- `extract_links(body: str, parent_url: str | None, properties: Mapping[str, list[str]]) -> list[dict]` with keys `url`, `via`, `kind`, `ref` as the table in tech.md.
- `page_url(id: str) -> str`: `https://www.notion.so/<32 hex>`.
- `NotionDocumentConverter(*, max_chunk_tokens=512, ocr=True, include_attachments=True).convert(doc)` yielding `{id, url, modifiedTime, text, chunks}`. Input `doc`: `{"page", "markdown", "parent_path": list[str], "parent_id", "relations": {name: [(id, title)]}, "comments": list, "attachments": [{"filename", "bytes", "mimeType", "id"}]}`.

- [ ] Tests: `test_attachment_is_chunked_with_filename`; `test_signed_url_never_indexed`; `test_comments_are_chunks`; each of `<page>`, `<database>`, `<mention>` (paired and self-closing), `<bookmark>`, `<embed>`, `<unknown>` survives chunking as a URL in some `indexedData`; `test_link_kinds` (GitHub issue and PR give `ref="acme/api#12"`, Notion page gives its id); `test_every_link_is_in_indexed_text`; `test_links_only_on_header_chunk`; `test_unknown_property_type_is_skipped`; `test_untitled_empty_page`; `test_parser_failure_stays_bounded` (patched parser raises; no chunk above `max_chunk_tokens * 4` characters and no text lost).
- [ ] Run: FAIL. Implement. PASS. Commit `feat(notion): convert pages and record links`.

### Task 4: Selection, diff and state

**Files:** Create `connectors/notion/notion_state.py`, `test_state.py`; extend the reader with `take_inventory`.

**Interfaces:** Consumes the reader. Produces
- `PageRecord(id, last_edited_time, parent_id: str | None, children: list[str], shown_titles: dict[str, str])`
- `NotionState(synced_at: str, workspace: str, pages: dict[str, PageRecord])`, `load(dir)` (missing file: `ConfigurationError` naming `index create`), `save(dir)` atomic, file `notion_state.json`.
- `NotionDocumentReader.take_inventory(known: NotionState | None) -> Inventory(pages, titles, parents, unsure: set[str])`, already selected: includes minus excludes minus filtered rows. `unsure` holds ids of an incomplete filtered query.
- `diff(inventory, state) -> tuple[list[str], list[str]]` (changed, deleted); never deletes an `unsure` id.

- [ ] Tests: `test_no_selection_takes_everything`; `test_pages_and_databases_are_a_union`; `test_exclude_wins_at_any_depth`; `test_filter_drops_rows_and_their_subpages`; `test_filtered_row_found_by_search_stays_out`; `test_row_that_stops_matching_is_deleted`; `test_filter_outside_scope_is_an_error`; `test_missing_listed_id_aborts_and_names_it`; `test_incomplete_query_deletes_nothing`; `test_rows_come_from_data_sources`; `test_page_hidden_from_search_is_kept`; `test_trashed_and_unshared_are_deleted`; `test_forbidden_aborts`; `test_all_gone_and_empty_inventory_aborts`; `test_duplicate_listing_is_one_page`; `test_unreadable_parent_block_keeps_stored_parent`; `test_unchanged_is_not_changed`; `test_edit_within_two_minutes_of_sync_is_changed`; `test_renamed_parent_changes_children`; `test_missing_state_is_an_error`.
- [ ] Run: FAIL. Implement. PASS. Commit `feat(notion): selection, diff and state`.

### Task 5: Reader, connector, registration

**Files:** Create `connectors/notion/connector.py`, `test_connector.py`; extend the reader. Modify `connectors/{__init__,registry}.py`, `protocols/models.py`, `cli/composition.py`, `config/source_declarations.py`, `tests/unit/indexed/config/test_source_declarations.py`.

**Interfaces:** Consumes Tasks 2–4. Produces
- Reader gains `read_all_documents` (windows of 100), `get_number_of_documents`, `only_ids` for updates, `fetched: dict[str, PageRecord]`, and `get_reader_details() -> {"type": "notion", "pageIds", "databaseIds", "excludeIds", "databaseFilters", ...options in camelCase}`.
- `NotionConnector` with `META`, `config_spec`, `from_config`, `from_manifest`, `save_state(storage_path)`.
- Registry key `notion`, namespace `sources.notion`, path key `url` (never written: the config has no URL). `SOURCE_KEYS["notion"] = (frozenset(), frozenset({"pages", "databases", "exclude", "database_filters"}))`; `CREDENTIAL_ENV_VARS["notion"] = {"token": (("NOTION_TOKEN", ""),)}`, `pages`, `databases`, `exclude` checked as lists of strings and `database_filters` as a table of tables (`exclude` is already validated for files).

- [ ] Tests: `test_from_manifest_replays_selection_and_options`; `test_attachment_download_has_no_token_and_respects_size`. Also, the last through `indexed.core.engine` create and update against `FakeNotion`: `test_reader_details_hold_no_token`; `test_failed_page_keeps_old_entry_and_is_retried`; `test_truncated_markdown_fetches_subtrees`; `test_link_preview_url_is_resolved`; `test_update_fetches_only_the_edited_page` (markdown requests == that one id; trashed and unshared pages leave search results; a search-hidden page stays).
- [ ] Run: FAIL. Implement: `from_manifest` takes the inventory, returns `ConnectorRun(reader, converter, deleted, save)`; `save` keeps the old record for a page that failed.
- [ ] `uv run pytest tests/unit/indexed/connectors tests/unit/indexed/config -q`: PASS. `uv run python scripts/check_imports.py`: clean. Commit `feat(notion): connector and registration`.

### Task 6: CLI

**Files:** Modify `cli/knowledge/commands/{create,_create_commands,_create_options,_create_schema}.py`, `cli/utils/{credentials,format}.py`. Test: `tests/unit/indexed/knowledge/commands/test_create.py`, `tests/unit/indexed/utils/test_credentials.py`, `tests/system/test_connectors_e2e_cli.py`.

**Interfaces:** Consumes `NotionConfig`, `NotionConnector`. Produces `indexed index create notion [--collection NAME=notion] [--token T] [--page-id ID]... [--database-id ID]... [--exclude-id ID]...`, `ensure_notion_credentials(config_service, namespace)`.

- [ ] Tests: `test_create_notion_passes_selection`; `test_filters_from_config_toml_reach_the_reader`; `test_missing_notion_token_prompts_and_saves_to_env`; `test_bad_id_exits_with_message`; e2e create, search, update against the stub.
- [ ] Run: FAIL. Implement, mirroring Outline. Help text writes config keys unbracketed. PASS.
- [ ] `uv run indexed index create notion --help`: lists the five options. Commit `feat(notion): create command`.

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
inline comments only if Lennard asks.
