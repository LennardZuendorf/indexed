---
type: feature-plan
feature: knowledge-graph
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-30
---

# Feature: Knowledge Graph — Plan

**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md)

**Goal:** a proven trail from a code line to its commit, PR and issue.
**Spec:** [product.md](product.md), [tech.md](tech.md) and
[design.md](design.md), whose contracts bind every unit.

Stages 0 and 1. Each unit: failing test, implement, pass, `uv run ruff check`,
`uv run ty check`, commit. The full suite with coverage runs before every push.

| Order | Unit | Does | Reqs | Depends |
|---|---|---|---|---|
| 1 | knowledge-graph/1 | Gold set, flat baseline, thresholds, parser pin | R1 | none |
| 2 | knowledge-graph/2 | Link types, node ids, text extractor | R2, R5 | 1 |
| 3 | knowledge-graph/3 | Property-graph wrapper in create and update | R6 | 2 |
| 4 | knowledge-graph/4 | GitHub keys and references | R2, R3 | 2 |
| 5 | knowledge-graph/11 | Jira, files, Confluence, Outline emit links | R5, R6 | 2 |
| 6 | knowledge-graph/5 | Store opening, resolution, trail walk | R2, R3, R4 | 3, 4, 11 |
| 7 | knowledge-graph/6 | `index trail` and MCP `trail` | R3, R4 | 5 |
| 8 | knowledge-graph/8 | Graph query and HTML export | R7, R8 | 5 |
| 9 | knowledge-graph/9 | LSP hover section, both servers | R9 | 5 |
| 10 | knowledge-graph/10 | LSP open-graph action | R9 | 8, 9 |
| 11 | knowledge-graph/7 | Measure against thresholds, go or no-go | R1, R6 | 6, 8, 10, token capture |

Size: `tools.py`, `server.py`, `ingestion.py`, `git_history.py`, `semantic.py` and the
GitHub reader are over 400 lines; new logic goes in new modules. CI allows +2,500 source and
+3,300 test lines per branch, so deliver orders 1–6 (units 1, 2, 3, 4, 11, 5) and the rest as two pull requests.

## Requirements Trace

| ID | Requirement | Units |
|---|---|---|
| R1 | Measure first | knowledge-graph/1, /7 |
| R2 | Proof on every link | knowledge-graph/2, /4, /5 |
| R3 | One trail across two collections | knowledge-graph/4, /5, /6 |
| R4 | Visible gaps | knowledge-graph/5, /6 |
| R5 | Any text is a reference source | knowledge-graph/2, /11 |
| R6 | Links follow updates | knowledge-graph/3, /11, /7 |
| R7 | Query the graph | knowledge-graph/8 |
| R8 | See the graph | knowledge-graph/8 |
| R9 | In the editor | knowledge-graph/9, /10 |

## Thresholds (approved 2026-12-24)

| Gate | Value |
|---|---|
| G1 correctness | no wrong recorded edge on the gold trails |
| G2 coverage | reaches the PR for 90% of gold lines that have one, the issue for 80% of those with a recorded `closes` or `mentions` |
| G3 value | the right issue for 20 points more questions than flat top-5 (indicative at 40 questions; stage 3 needs about 115 or more) |
| G4 cost | warm p95 at most 1 s in MCP, 300 ms added to LSP hover; cold CLI at most 2 s; graph file at most 10% of the collection; update at most 10% slower |
| G5 rebuild | updated graph equals a fresh build |

## Review focus

- A shallow clone or dirty file must give a gap, never a neighbouring commit.
- A link whose text is `#12` but points elsewhere must not become our #12.
- An out-of-scope target must look exactly like an unindexed one.
- An update must never leave a dangling relation or claim completeness it lacks.
- Titles and quotes are untrusted in terminal, HTML and hover Markdown.

## Units

### knowledge-graph/1 — measure
- Files: `eval/links/{snapshot/,gold.json,questions.json,thresholds.json,README.md}`,
  `scripts/capture_links_snapshot.py`, `src/indexed/eval/links.py`,
  `tests/unit/indexed/eval/test_links_gold.py`,
  `tests/unit/indexed/parsing/test_markdown_links.py`.
- Snapshot now: code at a pinned revision plus issue and PR title, body and comments read by
  REST. The script also captures the raw GraphQL pages (closing references, commits, files)
  and is run by the owner with a token before unit 7; GraphQL is refused in agent sessions.
- Run `git fetch --unshallow` first. Gold stores the blame result for each line, so no test
  depends on clone history.
- Gold: at least 20 `file:line` trails labelled by hand from GitHub pages, never from the
  link under test; at least 15 with a PR, 10 with a recorded issue, 5 with a gap (no issue,
  direct commit, stacked #495, dirty line).
- Questions: 40 "why" questions, numbers and paths removed, only for PRs whose explaining
  issue was checked on its GitHub page; that issue is the answer. No unanswerable ones in G3.
- Each gold entry and question records `labelled_by`; an agent label is never called a
  person's. The owner checks a sample before unit 7.
- `thresholds.json` records the table above, approved by the owner on 2026-12-24.
- `score_flat(questions, results, k=5) -> Report`: hit@5, hybrid plus rerank.
- Tests: `test_gold_ids_exist_in_snapshot`, `test_questions_carry_no_ids_or_paths`,
  `test_gold_minimum_counts`, `test_link_urls_kept`.
- Verify: `uv run pytest tests/unit/indexed/eval tests/unit/indexed/parsing -q`; commit the
  baseline report before unit 2.

### knowledge-graph/2 — types and extractor
- Files: `protocols/links.py`, `utils/links.py`, `tests/unit/indexed/utils/test_links.py`.
- `extract_references(text: str, *, source: NodeKey, field: str, locator: str,
  repo: str | None) -> list[Reference]`; `EXTRACTOR_VERSION = 1`. ASCII digit classes.
  Also `format_node_id`, `parse_node_id` and `reference_to_dict(ref) -> dict` in
  `protocols/links.py`; every converter uses it.
- Tests: one row per key form; `test_link_text_is_not_scanned` (the PR 170 anchor),
  `test_code_and_comments_skipped`, `test_slack_permalink_and_wrapped_form`,
  `test_utf8_is_only_a_ticket_reference`, `test_quote_is_verbatim`,
  `test_node_id_round_trips_quotes_and_pipes`, `test_repository_case_is_folded`.

### knowledge-graph/3 — graph wrapper
- Files: `core/v2/links_store.py`, `core/v2/ingestion.py`, `core/v2/stores.py`,
  `tests/unit/indexed/core/v2/test_links_store.py`.
- API, call order and `complete` rules: design.md § Store API. LlamaIndex is imported
  inside functions. The update path's storage load is changed in `core/v2/stores.py`.
- Tests: `test_second_proof_is_kept`, `test_removed_doc_keeps_shared_nodes`,
  `test_no_dangling_triplet_after_update`, `test_unchanged_chunks_still_update_links`,
  `test_update_equals_fresh_build`, `test_old_collection_stays_incomplete`,
  `test_failed_swap_keeps_previous_graph`, `test_corrupt_graph_does_not_fail_update`,
  `test_extractor_change_clears_complete`, `test_managed_update_carries_graph`,
  `test_alias_edge_found_across_stores`.

### knowledge-graph/4 — GitHub
- Files: `connectors/github/{queries,github_graphql_reader,github_document_converter,links}.py`,
  `tests/unit/indexed/connectors/github/test_links.py`, `indexed/eval/connector_wire`.
- The reader puts `host` on each raw document; the converter builds `links` from it.
  Project-board queries get the same PR fields, including the string-built no-comments one.
  Check page size 100 with four nested lists against the live API before unit 7.
- PR query adds `merged baseRefName mergeCommit{oid}`, `commits(first:100)`,
  `files(first:100)`, `closingIssuesReferences(first:50)`, each with `pageInfo`.
- `document_links(document: dict, host: str) -> dict`, the full `links` object of
  design.md, `node` and `truncated` included.
- Tests: `test_api_fields_become_references`, `test_truncation_is_marked`,
  `test_duplicate_repo_and_project_documents_keep_links`; chunk text unchanged.

### knowledge-graph/11 — other sources
- Files: `connectors/{jira,files,confluence,outline}/*_document_converter.py`, one test file
  per connector.
- Jira registers `ticket|host|KEY` and its URL. All four add `links` with a node and the
  text references of the raw text they have. Files sources pass `repo=None`, so only ticket
  keys and URLs resolve. A Confluence or Jira href that the converter drops is kept
  as a bare URL in the link text only.
- Tests: `test_jira_key_resolves_from_a_pr_mention`, `test_converters_emit_links`,
  `test_files_bare_number_never_resolves`, `test_same_path_in_two_collections_stays_separate`;
  chunk text unchanged.

### knowledge-graph/5 — trail
- Files: `core/link_scope.py`, `core/trail.py`, `core/engine.py` (export),
  `cli/links_wiring.py`, `connectors/git_messages.py`
  (`read_messages(ctx, shas) -> dict[str, str]`, emails redacted),
  `tests/unit/indexed/core/{test_link_scope,test_trail}.py`.
- `trail(scope: LinkScope, collection: str, path: str, start: int, end: int, *, blame,
  messages) -> dict` in `indexed.trail/1`.
- Tests: every case in tech.md § Hops; `test_out_of_scope_equals_unindexed`,
  `test_edit_after_index_reports_behind_checkout`, `test_stale_code_does_not_block_others`,
  `test_managed_collection_reads_generation`, `test_fork_commit_number_unresolved`.

### knowledge-graph/6 — CLI and MCP
- Files: `cli/knowledge/commands/trail.py`, `cli/knowledge/cli.py`, `cli/composition.py`,
  `mcp/tools.py`, `docs/spec/areas/{search,mcp-integration}.md`, `README.md`,
  `tests/unit/indexed/knowledge/commands/test_trail.py`, `tests/integration/test_trail.py`.
- `indexed index trail <collection> <reference|path:line> [--json]`; MCP
  `trail(collection, target, workspace=None)`, scoped as `expand`.
- System test: two collections from the wire and a temp repository; CLI and MCP payloads
  equal; `test_mcp_trail_uses_request_scope`.

### knowledge-graph/9 — LSP hover
- Files: `lsp/history.py`, `lsp/server.py`, `lsp/semantic.py`, `cli/lsp.py` (inject
  `trail_for` into both servers),
  `tests/unit/indexed/lsp/test_history_hover.py`, `tests/integration/lsp_evidence/`.
- `history_markdown(trail: dict, *, line: int, content_format: str) -> str`.
- Tests: `test_complete_trail_links_each_hop`, `test_gap_is_named`,
  `test_hover_unchanged_without_history`, `test_history_shows_without_text_hit`,
  `test_title_markup_is_escaped`, `test_non_http_url_is_not_linked`,
  `test_provider_hover_keeps_section`, `test_dirty_buffer_skips_section`,
  `test_workspace_selection_limits_scope`, `test_stale_index_is_named`. In `tests/integration`,
  a real hover request on adjacent lines with different commits returns each its own.

### knowledge-graph/8 — query and view
- Files: `core/neighbourhood.py`, `core/links_html.py`, `core/assets/cytoscape.min.js`
  (with licence), `cli/knowledge/commands/links.py`, `mcp/tools.py`,
  `tests/unit/indexed/core/{test_neighbourhood,test_links_html}.py`.
- `render_html(payload: dict) -> str` in `core/links_html.py`, exported by the engine,
  takes `indexed.links/1` or `indexed.trail/1` (trail `hops` are edges).
- `neighbourhood(node_id: str, *, scope: LinkScope, depth: int = 1,
  relations: set[str] | None = None, limit: int = 100) -> dict`.
- `indexed index links <node> [--depth N] [--relation R] [--json] [--html FILE]`; MCP
  `links(node, depth, relations, workspace)` returns JSON only.
- Tests: `test_incoming_and_outgoing_edges_returned`, `test_returned_node_id_is_valid_input`,
  `test_depth_and_limit_mark_truncated`, `test_cycle_terminates`,
  `test_parallel_edges_kept`, `test_html_has_no_remote_url`,
  `test_script_in_title_is_inert`, `test_renders_a_trail_payload`,
  `test_no_walk_through_unresolved`, `test_mcp_links_uses_request_scope`; the wheel
  contains the asset and its licence.

### knowledge-graph/10 — open the graph from the editor
- Files: `lsp/open_graph.py`, `lsp/server.py`, `lsp/semantic.py`,
  `tests/unit/indexed/lsp/test_open_graph.py`.
- The command renders the trail that `trail_for` returns.
- Code action `indexed.openGraph(uri, line)`, line one-based; `executeCommandProvider` advertised only with
  `window.showDocument`. In `semantic.py`, handle `workspace/executeCommand` before the
  `METHODS` check; offer our action without `review_edits` and then do not forward code
  actions to the provider.
- Replies with `result` or `error` and no `method` are consumed; a failure sends
  `window/showMessage` with the path.
- Tests, both servers: `test_not_advertised_without_show_document`,
  `test_delegated_actions_are_kept`, `test_command_writes_html_and_shows_it`,
  `test_client_reply_produces_no_frame`.

### knowledge-graph/7 — decide
- Files: `eval/links/report.json`, `docs/spec/eval/links-trail-<date>.md`.
- Run gold trails, questions (top code hit, then trail), rebuild equality, latency per
  surface, graph size and update time against the same build without links, on the mocked
  wire. If a cold CLI trail misses 2 s (imports alone were about 1.7 s), read the graph
  JSON directly as `stores.load_search_data` does. State go or no-go for stage 3 against
  `thresholds.json`.

## Review notes per unit

Opus passed the plan on 2026-12-24 (db20de4). These bind the unit that they name.

- **1:** `labelled_by` names the agent when an agent labels.
- **2:** `repo` is `host/owner/repo`. With `repo=None`, `#12` still yields `item||12`.
- **3:** with the empty store, `persist` writes an empty graph file; still call `write_links`
  after it. Use the empty store only in the update path.
- **4:** GraphQL states in lowercase; a draft is `unknown`. Truncated `files` and `commits`
  also go in the top-level `truncated` list.
- **5:** match PR files against `BlameRange.old_path`. A scope name missing from the store is
  `unavailable`, not an error. `start.head` is null when stale. `trail_for` returns `None`
  for an unmanaged file or disabled history; CLI and MCP report the gap. The wiring turns a
  file URI into a repository-relative path. Build and test `trail_for` here.
- **8:** commits show as `unresolved` in `links`. Apply the ticket wildcard to the start node.
- **9:** an unmerged PR's `closes` reads "would close".
- **11:** its tests need units 3 and 4.

## File navigation follow-up

1. Capture import, local link and explicit path declarations with line evidence (R2, R5).
2. Regenerate file edges on update and join verified sibling checkouts (R3, R4, R6).
3. Apply path and membership predicates before walk budgets (R7).
4. Test overview and seed parity over CLI and the default MCP transport (R7).
5. Verify the bundled mobile viewer and JSON export against the same selection (R8).
