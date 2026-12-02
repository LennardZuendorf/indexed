---
type: feature-tech
feature: project-search
sibling: product.md
parent: ../../tech.md
updated: 2026-12-02
---

# Feature: Project Search — Tech

**Sibling:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#340](https://github.com/LennardZuendorf/indexed/issues/340).

## Where the source list comes from

A search knows two things: the **intended scope** (the workspace selection's
names, or the one name `--collection` asked for) and the **answered scope** (the
dict the engine returned for this query). Until now only the second reached the
payload.

`resolve_collections_context` already resolves `indexed.toml` into
`CliContext.selection` for every surface (CLI, LSP, MCP). The change is to keep
the entries that no longer resolve as *data* instead of aborting the whole
command:

- `WorkspaceSelection.unresolved: tuple[UnresolvedEntry, ...]` — one record per
  entry whose collection (or its data directory) is gone, carrying the entry,
  its name and the reason naming the file and the remedy.
- `resolve_entries(..., strict=...)`: malformed TOML, a missing or unsupported
  `version`, an empty `[collections].use` and a duplicate entry stay fatal
  (`WorkspaceSelectionError`) — those are broken files, not broken stores. With
  `strict=False` (CLI search, and the MCP context built at server start) an
  unresolvable entry lands in `unresolved`; with `strict=True` (LSP, storage,
  migration, every other CLI command) it raises exactly as before. MCP resolves
  non-strictly at lifespan because a dead collection must not stop the server
  from starting — otherwise its search could never degrade per source; the
  resources read the store and ignore the selection, so they are unaffected.

## The payload

`build_search_payload(raw_results, query, *, sources=None)` gains one optional
argument: the intended scope, already resolved into declarations by the caller
(`indexed.cli.search_sources.declare_sources`, shared by CLI and MCP, because
it needs `status()` and cannot live in the presentation layer):

```json
"sources": [
  {"collection": "indexed-issues", "source_type": "github",
   "status": "ok", "documents": 42, "hits": 3},
  {"collection": "indexed-wiki", "source_type": "localFiles",
   "status": "empty", "documents": 0,
   "error": "Collection 'indexed-wiki' indexes no documents ..."},
  {"collection": "indexed-code", "status": "missing",
   "error": "Workspace definition '/repo/indexed.toml' selects collection
             'indexed-code', which is not in the store at '...' ..."}
]
```

`status` precedence per declared source:

| observed | status |
|---|---|
| the engine returned `{"error": ...}` for it | `failed` (error = engine text) |
| an unresolved selection entry | `missing` |
| present but no indexers / unreadable manifest (`status()` omits it) | `unusable` |
| `status().number_of_documents == 0`, or the engine opened an index holding zero vectors | `empty` (error added, `documents` stated as 0) |
| otherwise answered | `ok` |

The empty verdict is not a property of the declaration loop: a source the caller
never declared (`--collection`, or any caller handing the engine a scope without
declarations) is judged by the index the engine opened (`indexSize == 0`), so it
becomes `empty` too — never `ok` with zero hits. `hits` is stated only for `ok`;
a non-`ok` source carries `error` instead, because a hit count on a source that
answered nothing invites the zero-hit misreading this field exists to stop.

`hits` counts only what this query matched; `documents` is what the collection
indexes. Collections the engine returned but the caller never declared (e.g. an
explicit `--collection`) are appended as `ok`/`empty`/`failed`, so `sources` is
always a superset of `collections`.

Every non-`ok` status also produces a `collection_errors` entry with the same
wording, so consumers that predate `sources` and both renderers (`index search`
human text, `--json`) keep naming the failure. `SEARCH_SCHEMA` stays
`indexed.search/1`: new key, no changed key, no changed meaning.

## Abstention: one relevance floor over two engines

R3 keeps "empty" from reading as "no match"; R7 (issue #397) keeps "no match"
from reading as "an answer". The engine's own threshold cannot do it: v1 keeps
`score <= threshold` on a squared-L2 distance, v2 keeps `score >= threshold` on
a cosine, and `core.v2.search.score_threshold` is never read by the search path.
One configured number would mean two different things in a mixed scope.

So the floor lives where the engines converge: `indexed.utils.relevance`
already maps both units into unified relevance (l2_squared → `1 - s/2`, cosine
and hybrid as-is), and `apply_relevance_floor(raw_results, min_relevance)` prunes
every hit below it **before** the payload builder and the human renderers run —
one implementation, so `index search` and `index search --json` cannot disagree.
It runs before `build_search_payload`, so `counts`, `sources[].hits` and the
reference tokens are all computed on what survives.

- `[core.v1.search] min_relevance` (default `0.45`, range 0–1, `0` disables)
  carries it. The value is measured on a **real** corpus
  ([the abstention-floor report](../../eval/abstention-floor-2026-12-02.md)):
  ten answerable queries against the dogfood scope landed at 0.4714–0.5931 and
  nine of ten unanswerable ones at ≤ 0.4202, so `0.45` — the midpoint of that
  gap — keeps every answer while admitting the same single lexical false
  positive that `0.60` admitted anyway. Until 2026-12-02 the default was `0.60`,
  pinned to `eval/m2/cases.json`'s `abstention_floor`; on a real corpus that
  number abstained on **ten of ten** answers, because it was frozen on a
  synthetic set whose bands sit ~0.05–0.13 higher. The harness keeps its frozen
  `0.60` and applies it explicitly, so every published M2 number stays
  comparable with itself; the pin between the two numbers is now a documented
  divergence instead (`tests/unit/indexed/mcp/test_search_abstention.py`).
- **What the number is, measured.** With the floor off, the 27-case golden set's
  best unified relevance is 0.5121–1.0828 for the 22 answerable cases and
  0.2472–0.5938 for the 5 unanswerable ones (hybrid, engine 2, re-measured
  2026-12-02 after both engines stopped embedding the source path).
  The two ranges **overlap** (0.5938 > 0.5121), so no single absolute floor is a
  classifier: `0.60` — the pre-registered two-decimal value just above the
  unanswerable ceiling (0.5938) — is the lowest floor that leaks no unanswerable
  case *on that corpus*, and it pays for that by abstaining on one answerable
  case (`code-fail-on-empty`, 0.5121) — exactly the 21/22 = 0.9545 MRR the M2
  report publishes. It is a pre-registered harness policy, not a fitted
  separator, and the cost is visible here rather than hidden. The shipped
  product floor is a separate, lower number, because the same policy applied to
  real corpora hides their answers instead of their false ones.
- **The path-dilution limit, fixed in both engines (#397 follow-up, #403).** v1
  files chunks used to reach the embedder with their leading absolute source
  path (plaintext `<path>\n`, code `# <path>\n`), so a short document's vector
  described where the file lived: the same planted needle measured 0.9135 under
  a 26-character corpus path and 0.5846 under an 80-character one, and the
  then-default `0.60` abstained on a literal match. The embed call now uses
  `indexed.utils.provenance.embedding_text(indexedData, metadata)` — the chunk
  **content** with that one leading path line removed. The stored payload is
  untouched: `indexedData` (and therefore `locator`/`text`/`path`) still carries
  the path for consumers, and only the vector changes.
  `tests/system/test_path_independent_relevance.py` pins it end to end through
  the real CLI + FAISS + model on **both engines**: same content, one query, a
  21-character corpus path vs a 151-character nested one — v1 0.8462 / 0.8462,
  v2 0.8604 / 0.6852 before its fix and 0.8662 / 0.8662 after. Chunks with no
  path (a file's relative-path chunk, heading-only Docling chunks) are embedded
  unchanged, so filename queries still work.
- **Re-index to benefit, there is no marker.** A collection built before this
  change keeps the vectors it already has — on either engine: v1 skips
  unchanged documents on `indexed update`, and v2 skips them on the per-document
  content hash, so `update` will not repair a stale vector. Run
  `indexed create <connector> --force` (or `remove` + `create`) to rebuild with
  content-only vectors. Nothing detects the stale vectors for you: the manifest
  describes what was indexed, not how each vector was built, and a rebuild is
  cheap next to a schema version nobody else reads.
- **v2 embeds the same content-only text, and its payload is unchanged.**
  `core/v2/adapter.py` still builds each `TextNode` from the path-prefixed
  `indexedData` — that string *is* v2's persisted chunk text — so the fix could
  not simply rewrite it. `core/v2/embedding/local.py`'s `embed_content_only`
  presets `node.embedding` from `utils.provenance.embedding_text(...)` before the
  index sees the node; `VectorStoreIndex` embeds only nodes whose `embedding is
  None` (`indices.utils.embed_nodes`), so the pipeline keeps that vector. It runs
  on create, on the incremental-update path (only changed/new documents are
  embedded) and on v1→v2 migration. Stored `text`, `allChunks`, matched-chunk
  `indexedData` and `locator` keep the path byte for byte, and only the vector
  changes — the same bargain v1 struck. Because the M2 golden set measures
  engine 2, every published M2 number moved with it — see
  [`eval/m2-baseline.md`](../../eval/m2-baseline.md).
- The payload says what happened. When a floor is configured,
  `build_search_payload(..., min_relevance=..., abstained=...)` adds
  `min_relevance` and `abstained` after `documents`. `abstained: true` means
  candidates existed and none cleared the floor; `abstained: false` with
  `documents: []` means nothing matched at all. A failed collection stays
  `failed` in `sources` with a `collection_errors` entry — an error is never
  re-labelled as an abstention. Both keys are absent when no floor is
  configured, so the eval harness and any direct builder caller keep the
  pre-#397 shape byte for byte.
- CLI `--min-relevance` overrides the configured value for one search, and the
  MCP `search`/`search_collection` tools take the same override as a
  `min_relevance` argument (`0` disables, omitted means the config key), so a
  client can loosen or tighten the floor for one call instead of restarting the
  server with a different config. A per-call value outside 0–1 returns the
  documented error envelope without searching, mirroring the CLI's
  `BadParameter`. The reported `min_relevance` is the effective floor, so a
  consumer cannot tell a CLI floor from an MCP floor. The CLI prints one line
  naming the floor when it abstains, because an empty list with no explanation
  is the silence this change removes.

## CLI and MCP

- `index search` (no `--collection`) no longer exits 1 when a selected
  collection vanished: the resolvable statuses are searched, the dead entries
  become source declarations, exit stays 0. `--collection NAME` that cannot be
  searched keeps exiting 1 — an unanswered *request* is a failure.
- MCP `search` stops passing `configs=None`: it resolves the same
  `CliContext.selection`, searches the selected names (falling back to the whole
  store when there is no definition) and builds declarations the same way, so
  CLI and MCP answer the same scope with the same `sources`.
- `search_collection` declares its one collection, so a single-collection
  search also states whether it answered.

## Bounded detail and citable comments

The GitHub converter's `_comment_chunks` put each comment body into one
`indexedData` string — a 60 KB comment is one unbounded hit, which R5 forbids.
Comments now go through the same 512-token parser as issue bodies, and the
reader's GraphQL selection gains the comment `id` and `url`, carried as
`commentId`/`commentUrl` metadata. The payload then states, on each hit derived
from a comment, `url` = the comment's own URL, so a comment hit resolves to the
comment rather than to the issue. `Hit.url` is optional and only present when a
hit resolves to something narrower than its document.

R1's other half is the locator: `build_locator` now keeps a resolvable `path` on
`headings` and `document` locators, not only on `line_span`/`page`. Without it a
Markdown wiki hit carried only a heading path and the document kept its `file://`
url, so there was no `path` to hoist and a consumer had to parse the url; with it
the payload hoists `path` to the document and drops the url that only restated it.

The parser is the only component that bounds a chunk, so its failure paths must
not undo the bound: `_fallback_chunks` splits the raw body or comment by the same
4-characters-per-token window (with no character dropped) whenever the parser
raises **or** returns no chunks. A no-chunks result is a parser failure, not an
empty body — dropping it would index the title and call the document complete.

## Failure accounting, strictness, and `collections`

Three rules keep the two views (`sources` and `collection_errors`) from drifting:

- A failure is written **once**. `sources` is the record of every intended
  source, and `collection_errors` is derived from it — including a collection
  the engine failed that the caller never declared (MCP `search` without a
  selection, CLI `--collection`). `sources` stays a superset of `collections`.
- `collections` lists sources that were searched **and answered**. Every
  non-`ok` status is absent from it and named in `sources`; a source that
  indexes nothing must never look like a corpus that matched nothing. The same
  filter applies to the optional `freshness` list.
- Only `index search` resolves `indexed.toml` non-strictly. The storage-mode
  indicator keeps the strict default, so every other command (`init`, `create`,
  `update`, `remove`, `migrate`, LSP, storage) still fails closed on a vanished
  selected collection; search opts out at its own call site.

## Evidence

`tests/unit/indexed/mcp/test_source_status_payload.py` (builder contract, failure
accounted exactly once, undeclared failure, empty never in `collections`),
`tests/unit/indexed/connectors/github/test_converter.py` (bounded fallbacks for
both parser failure modes, payload budget),
`tests/unit/indexed/utils/test_storage_info.py` (strict default, search opt-out),
`tests/unit/indexed/knowledge/commands/test_search.py::TestWorkspaceSelectionScope`
(degrade, exit code), `tests/system/test_project_search_sources.py` (three real
seeded collections, one deleted, one emptied, non-search command still strict,
byte budget) and `tests/unit/indexed/mcp/test_search_payload_golden.py` (shape,
both surfaces).
