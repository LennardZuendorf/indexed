---
type: tech
updated: 2026-12-23
applies: "src/indexed/core/v2/retrieval.py, src/indexed/core/v2/lexical.py, src/indexed/core/v2/evidence.py, src/indexed/core/v2/loaded.py"
---

# Cross-source search ranking (#205)

How one search turns per-collection candidates into **one** rank order that means
the same thing for a GitHub issue, a wiki page and a source file — and why the
default is what it is.

## The switch

```toml
[core.v2.ranking]
mode = "hybrid"   # default; "dense" restores the pre-#205 cosine order
```

- Resolved once per search by `resolve_ranking_config()` (`core/v2/_common.py`),
  next to `[core.v2.rerank]` and `[core.v2.search]`.
- `engine.search(..., ranking="dense" | "hybrid")` overrides it for one call —
  the same shape as the existing `rerank` override, and the only way the eval
  harness pins a variant. There is no new CLI flag: the product switch is the
  config key, and `indexed-eval` records the mode it measured in its report.
- A v1 collection has no order at all: it must be
  [built again](../app/app-engine-selection.md) before it can be searched.

## One path, six signals

`_prepare()` gathers each collection's dense candidates (retrieval, threshold,
git filter, git re-rank) without grouping them. `_fuse_candidates()`
(`core/v2/retrieval.py`, arithmetic in `core/v2/lexical.py`, question parsing
and evidence in `core/v2/evidence.py`) then fuses the whole scope:

| Signal | What it contributes | Why |
|---|---|---|
| cosine | the base relevance, in absolute units | the only signal a fixed floor can judge; bounded by the model, not by the query |
| `LEXICAL_TIE_BREAK · rrf_share` | bounded re-order from a pooled BM25 list | rewards agreement between two independent retrievers without letting a rank score impersonate a similarity |
| `IDENTIFIER_BONUS` (verbatim quoted identifier) | lifts a chunk that contains a token the user quoted, as a whole word (`` `id` `` is not in "video"; `` `--flag` `` and `` `foo()` `` are bounded only where they end in a word character); if the token is the id of a document in scope (`` `#356` ``), that document earns the full share, even if its text lacks the id, and a mention earns half | the one lexical signal that is evidence about the *question*, not a statistical side effect |
| `IDENTIFIER_BONUS · literal_share` (a literal the query names) | lifts *every chunk of a document* by how strongly that document carries a dotted-numeric literal | a version is an identity, not a meaning: the densest semantic cluster in any corpus is a release history, and the only term that separates it is the one no vector can hold |
| `IDENTIFIER_BONUS · identifier_share` (an unquoted `OPS-152`, `#356`, `MAX_OVERBOOKING`, `UN3480`, `formatEta`) | the document the identifier *names* earns the full share; one that mentions it earns its share of the mentions × rarity, halved when the named document is in scope | people type ticket keys without backticks, and the embedder ranks them by their prefix |
| `COVERAGE_WEIGHT · (coverage − COVERAGE_NEUTRAL)` | −0.04 to +0.06 by the IDF-weighted share of the question's words the chunk uses (English stop words removed, light stemming) | absolute, unlike a rank: a word the scope never uses has the highest IDF, so a question about something absent stays low everywhere |

The three evidence rows are the same signal at different granularity — "the text
contains the thing that was asked about" — which is why they share one bounded constant
rather than getting one each. `literal_share` is `count / top` over the scope: a
document that names the literal in every chunk earns the full bonus and one that
names it nowhere earns nothing, so evidence can never exceed the constant the
floor margin was measured against. A literal counts only as a **whole dotted
run**, using the same tokenizer the query went through: `v0.3.20` is not evidence
for a `0.3.2` query, because crediting a neighbouring release is precisely the
failure the signal exists to fix. Document-scoped rather than chunk-scoped so a
document still ranks by its best chunk and no row displays a score that
contradicts its place (#451). Measured in
[the version-literal report](../../eval/version-literal-2026-12-16.md).

**A question that is only an identifier** (`OPS-152`, `issue #356`, `` `pg_dump` ``,
`v0.3.2`, `_RESPACEABLE`, `--changed-since`) gives the embedder nothing to compare;
its cosine there is noise around 0.1–0.4. Only shapes no ordinary word takes count:
`#N`, `KEY-N`, snake_case — including a name that is *only* a leading underscore and
letters (`_RESPACEABLE`, `_OVERRIDE`) — letters followed by digits, a command-line
flag, a quoted token, a dotted version. A flag is read off the raw query, before the
word splitter (which starts at a word character) can drop its `--`. Mixed case alone
does not:
`PostgreSQL` and `GitHub` are words the embedder knows, so they (and `formatEta`)
earn `identifier_share` but are otherwise scored like any other word.
Such a *bare* question starts every document that carries the
identifier, or that it names by id, at `BARE_IDENTIFIER_COSINE = 0.45`, skips coverage (it would count the
same words twice), and, when nothing in the scope carries it or has it as its id, lowers every hit by
one `IDENTIFIER_BONUS` so the search abstains instead of offering `OPS-171` for
`OPS-999`.

Before a bare identifier counts as absent, `spelling_share` looks for another
spelling: the same letter and digit parts in order, with a space, hyphen, underscore
or nothing between them (two numbers need a separator, so `P1-23` is not `P12-3`).
`ISO-27001` finds "ISO 27001" and `SHA256` finds "SHA-256". A mention in such a
spelling earns half a share × rarity, and with it the 0.45 base; a document whose id
is one earns the full share. Lifting the penalty alone was not enough: the embedder
puts `SHA-256` at 0.28 from a page about "SHA256", still under the floor. If the scope
has the exact spelling anywhere, other spellings earn nothing. The parts are looked up
in the postings, so only chunks that can match are read.

Rarity exists because product names have identifier shapes too: a
`GitHub` half the scope mentions is worth almost nothing.

No step looks at a source type. The BM25 index is built over **every chunk of
every collection in the scope**, so the two ranked lists are global and the
fusion is one cross-source order; per-source treatment is what #205 exists to
rule out.

That also means a caller must ask for the scope **once**. The CLI used to loop
one `svc_search` call per collection (for its per-collection progress line) and
merge the results afterwards — three separate fusions, which is not one order and
which made the CLI disagree with the MCP server on near ties. It now issues a
single search over all selected collections with one progress phase
(`build_search_scope_label`), and the two surfaces are byte-identical on the same
scope: same documents, same order, same scores, same citations.

Ties are broken canonically (by collection then node id) in both retrievers and
in the fused list, so equal scores cannot order differently in two processes.

Reported as `scoreKind: "hybrid"`; `unified_relevance` passes it through because
the fused score stays on the cosine scale.

## The pool is the scope, never the answer

`_fusion_depth()` fuses as deep as the scope's chunk pool itself
(`len(documents)`), so every caller ranks the same two lists. The output caps —
`max_docs`, and `max_chunks`, which the CLI derives as `--limit × 3` — truncate
the fused list **after** it is scored (each collection keeps its top
`max_chunks`): they decide what a caller is shown, never what a hit is worth.

That is what makes `unified_relevance`, and with it the abstention floor's
verdict, a property of (query, scope) instead of (query, scope, limit). The pool
used to be `max_chunks × collections`, so asking for more results admitted more
rivals into the RRF lists and could lift a document across the floor. Measured
on this repo's `docs/` collection (206 documents, hybrid default) against the
harness's frozen `0.60` floor:

| query | document | at `--limit 1` | at `--limit 2` |
|---|---|---:|---:|
| `pre-commit hooks` | `spec/lessons.md` | 0.5910 (abstains) | 0.6005 (answers) |
| `abstention floor relevance` | `spec/features/project-search/tech.md` | 0.5921 at `--limit 4` (abstains) | 0.6002 at `--limit 5` (answers) |

Both documents report the deeper value at every limit once the pool is the
scope. BM25 scores every chunk of the scope either way (`Bm25Index.scores`
sorts them all; the depth only slices the result), so the deeper pool costs one
RRF entry per candidate on the same two lists, not a second retrieval. On the
27 frozen M2 cases the published numbers are unchanged at both depths (hybrid
MRR 0.9545, hit@5 0.9545, zero unanswerable leaks; no case's relevant rank,
hit, or abstention moved) at +1.4 ms p50.

That guarantee is the **fused score's**. With `[core.v2.rerank] enabled=true`
the cross-encoder only rescores the same per-collection `max_chunks` survivors,
so a larger `--limit` still widens the reranker's input window; sizing that
window independently of the output cap is a separate rerank-policy decision, not
something the fusion depth decides.

## Bounds, not knobs

Both constants are published with the measurement that bounds them
([M2 ranking report](../../eval/m2-ranking.md)): `LEXICAL_TIE_BREAK = 0.02` is the
largest round value that leaves the closest negative probe under the harness's
`0.60` floor (0.03 already leaks), and `IDENTIFIER_BONUS = 0.15` is the smallest
value with a margin wider than that probe's. Changing either without re-running
`scripts/measure_m2_ranking.py` moves the default on vibes, which is the failure
mode the report exists to prevent.

`IDENTIFIER_BONUS` funds three forms of evidence — a quoted identifier, a dotted
literal and an unquoted identifier's share — but as a **share of the one constant, never as a
second bonus**, so the maximum lift a chunk can receive from evidence is
unchanged and the bound above still holds. The same constant is subtracted from
every hit when a bare identifier question names nothing in the scope. Adding the literal signal re-ran the
M2 matrix, which no M2 query exercises (none contains a dotted numeric), and it
is inert there by construction — see
[the version-literal report](../../eval/version-literal-2026-12-16.md).

The *product* floor is a different number — `0.45`, measured on a real corpus
([abstention-floor report](../../eval/abstention-floor-2026-12-02.md)) — and these
two bounds are stated against the harness's `0.60` because that is the corpus
they were derived on. They keep doing their jobs at the product floor (the
tie-break still decides near-ties; the identifier bonus still rewards verbatim
evidence), but on an M2-shaped corpus the lower product floor admits negative
probes that the harness floor rejects. That trade is deliberate and is why the
published M2 numbers are labelled harness-only.

`COVERAGE_WEIGHT = 0.10`, `COVERAGE_NEUTRAL = 0.40` and `BARE_IDENTIFIER_COSINE`
were chosen on the connector suite's dev split together with M2, the version
suite and `eval/cases.json`
([connector-suite report](../../eval/connector-suite-2026-12-22.md)). Re-run
`scripts/measure_connectors.py` as well before changing any of them; its holdout
split is for reporting, not for choosing.

## Costs and limits

- Each collection's term statistics (`LexicalShard`) live with its cached vectors;
  IDF and average length are computed per search over exactly the scope asked for,
  so a shard gives the same scores as one pooled index
  ([core-performance](core-performance.md)).
- The dense candidate fetch is `max(max_chunks, min(chunks,
  _OVERFETCH_CEILING))` (#A5): below 10k chunks per
  collection it is the whole collection, so the fusion pool really is the scope.
  Above that ceiling a collection asked for more than 3333 chunks can still widen
  the dense candidate list with `--limit`; that bound is the engine's, not a
  ranking knob, and changing it is a separate decision.
- Lexical-only candidates are not admitted when a `changed_since` git filter is
  active: BM25 never saw that filter and must not smuggle an unchanged file back
  into a "changed only" answer.
- Hybrid refuses to fuse across collections built with different embedding models
  or score kinds (`ranking.applied=false`, reason `mixed-embedding-models`):
  two cosine spaces do not share a scale, so the "one order" would be a fiction.
- Reranking still applies on top when `[core.v2.rerank] enabled=true`; the
  benchmark measured that combination at the same MRR for thirteen times the
  latency plus one leak, so it stays opt-in.
