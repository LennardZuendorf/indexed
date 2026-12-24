# LennardZuendorf/indexed#432 — fix(search): a blank query is refused, not answered

https://github.com/LennardZuendorf/indexed/pull/432
Updated 2026-12-07T08:02:57Z

## What

A search query with no non-whitespace character is now a **failed request** with one wording on every surface. Before this change both engines answered it, differently, at exit 0:

| surface / engine | `indexed index search ""` before | after |
| --- | --- | --- |
| v1 collection (CLI `--json`) | exit 0, `schema indexed.search/1`, `counts {documents: 20, hits: 48}`, `abstained: false` | exit 1, `{"error": "Search query is empty: …"}` |
| v1 collection (human card) | "Best Matched Search Result" with `# /path/file.py:` as the excerpt | the error sentence, no result card |
| v2 collection | exit 0 with `collection_errors: [{error: "unsupported operand type(s) for *: 'NoneType' and 'float'"}]` — an internal TypeError reported as the *source* failing | exit 1, the same error sentence |
| MCP `search` / `search_collection` | (same v1/v2 split over the wire) | `{error, type: "EmptyQueryError"}` envelope, no scope resolution, no store access |

The v1 answer was 20 nearest neighbours to nothing — every document is equally far from an empty string, so the order is arbitrary but presented as ranked. The v2 answer blamed the collection for what was the request's fault.

## Where the rule lives

- `indexed.core.errors.EmptyQueryError` — one message, one type.
- `indexed.core.engine.search` — refuses before any collection is enumerated or read, so CLI, MCP and any later caller inherit it (a guard in the Typer command alone would have left the MCP tool answering).
- Each surface keeps only its own *shape*: a bare `{"error"}` on stdout plus a non-zero exit for `--json` (never a Rich panel a parser chokes on), the tool's `{error, type}` envelope for MCP, a sentence for humans.
- Spec: `docs/spec/tech/app/app-search-result-contract.md` gains the rule + `updated:` bump; `docs/reference/search-output.md` documents the envelope; `docs/spec/lessons.md` records the lesson.

## Evidence (re-run against head `5cacf1d2` and the live store)

**CLI — v1 collection (`wiki`, 187 docs) and v2 collection (`empty-query-demo`, 1 doc)**
```
$ indexed index search "" -c wiki --json
{"error": "Search query is empty: pass at least one non-whitespace character. A blank query has nothing to match against, so it is an error rather than an empty result."}
exit=1
$ indexed index search "" -c empty-query-demo --json
{"error": "Search query is empty: …"}
exit=1
$ indexed index search "   "            # whitespace-only, human mode
Rich error panel, exit=1, no "Best Matched Search Result"

$ indexed index search "how are cache entries dropped" -c empty-query-demo --json
{"schema": "indexed.search/1", "counts": {"documents": 1, "hits": 1}, …}   exit=0
```

**MCP — both tools called with `ctx=None`** (so no request scope exists at all; returning the blank-query envelope rather than `NoRequestScopeError` proves the refusal runs before scope resolution and store access):
```
search            {"query": ""}                    → {"error": "Search query is empty: …", "type": "EmptyQueryError"}
search_collection {"collection": "anything", "query": "   "} → same envelope
```

## Gates (local, worktree on `origin/main` with the merged main tip, shared env)

```
ruff check                All checks passed!
ruff format --check       2 files would be reformatted (eval/m2 corpus fixtures) — identical on main, pre-existing
ty check src/indexed      All checks passed!
check_imports.py          Import graph OK
check_spec_root.py        spec root OK
check_sizes.py            Size gate OK
pytest tests/unit/        3635 passed, 6 skipped in 152.65s
```

CI on `5cacf1d2`: every job passes — Full Test Suite with Coverage (3.14), Build and System Tests 3.11–3.14, Retrieval Baseline, Performance Benchmarks, codecov patch/project, baseline-guard, spec-root.

## Baseline note

`tests/unit/indexed/test_plugin_manifest.py` was red on `main` (tag `v0.3.0` on `a0b7ee93`, wheel reports 0.3.0, `.claude-plugin/plugin.json` said 0.2.0), which is why the required coverage job was red on the first push. PR #433 landed the same one-line bump on `main` while this branch was open; the branch then merged `main`. The branch's own copy of that bump is therefore redundant and is **not part of the diff against `main`** — it disappears at squash-merge.

## Scope

No behaviour change for a query with any non-whitespace character. The abstention floor, payload fields and ordering are untouched.
