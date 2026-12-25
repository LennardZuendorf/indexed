---
type: feature-plan
feature: expand-context
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-23
---

# Feature: Expand Context — Plan

**Issue:** [#219](https://github.com/LennardZuendorf/indexed/issues/219) ·
**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md).

## Slices

| # | Slice | Gate | Status |
|---|-------|------|--------|
| 1 | Reference token + `Hit.ref`/`Hit.chunk` on `indexed.search/1`; digest over the raw chunk text | a hit from a real search round-trips through `encode → decode` | ✅ DONE |
| 2 | Routed `expand` in the facade; v1 and v2 read one document's chunks; caps and roles in `indexed.expand/1` | bounded window on a seeded v1 collection and a built v2 collection | ✅ DONE |
| 3 | CLI `index expand` and MCP `expand` over that one facade call | identical payload from both surfaces | ✅ DONE |
| 4 | Stale outcomes: `collection-missing`, `document-missing`, `chunk-missing`, `chunk-changed` | re-index and delete tests, no empty success | ✅ DONE |
| 5 | `docs/reference/expand-output.md` + the `search-output.md` hit row | a caller can store a reference from docs alone | ✅ DONE |
| 6 | Graph traversal that links *from* a reference (M4) | out of scope here | M4 |

## Dependencies

- #109 (result identity) — shipped; the expand payload reuses
  `core.result_identity` so a document is named the same way as in search.
- #108 (store metadata) — shipped; `source_type`/`reader` come from the manifest
  projection.
- #340 slice 1–2 (workspace selection, `sources`) — shipped; the CLI and MCP
  resolve the same collections path.

## Evidence

| Requirement | Proof |
|---|---|
| R1 hit carries a storable reference | `tests/unit/indexed/protocols/test_reference.py`, `tests/unit/indexed/mcp/test_search_payload_golden.py` (golden gains `ref`/`chunk`) |
| R2 bounded window honours before/after | `tests/integration/test_expand_context.py::test_expand_returns_bounded_context_around_the_reference` |
| R3 match vs added context | same test: anchor `role == "match"`, neighbours `before`/`after` |
| R4 stale reference refused | `::test_expand_refuses_a_stale_reference` |
| R5 deleted collection named | `::test_expand_of_a_deleted_collection_names_the_collection` |
| R6 CLI/MCP parity | `::test_cli_and_mcp_expand_agree` |
| R7 v2 engine answers | `tests/unit/indexed/core/v2/test_expand_service.py` |

## Live proof

One workspace, three collections: `indexed index search --json` → take a hit's
`ref` → `indexed index expand <ref> --json` and the same reference through a
real `indexed-mcp` stdio session. Both payloads pasted in the PR body.
