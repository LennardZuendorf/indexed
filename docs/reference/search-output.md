# Search result reference (`indexed.search/1`)

Successful machine searches share one shape: `indexed index search --json`
and the MCP tools `search` / `search_collection` use the same payload builder.
Both tools take the same optional controls. See [MCP parameters](#mcp-parameters).
For CLI calls, check the exit code before parsing stdout: a non-zero exit may
contain a non-JSON Rich error panel. On exit 0, parse JSON and read `schema`;
MCP results have no process exit code, so read `schema` directly.

- `schema: "indexed.search/1"` → the success shape below.
- `schema` + `abstained: true` → nothing in the scope cleared the
  relevance floor. A healthy non-answer: `documents: []`, `counts.hits: 0`, every
  healthy source still `ok`, exit 0. `suppressed_hits` and its neighbours say how
  much the floor removed, so a near-miss refusal is visible as one. See
  [Abstention](#abstention--nothing-cleared-the-floor).
- no `schema`, an `error` string instead → the request failed. A failed request
  never reads as "nothing matched". A blank query (`""`, or whitespace only) is
  one of these: the CLI `--json` body is a bare `{"error": "Search query is empty: …"}`
  at a non-zero exit, because a request with no words has nothing to match
  against. The MCP tools return the `{error, type}` pair instead; the CLI error
  body carries no `type`.

## Example payload

Captured from a real run: two files (`cache.py` and `caching.md`) indexed into a
`files` collection, then searched. Paths are shortened to `/home/me`, and each
`ref` token is cut off with `...`.
`sources[].refreshed_at` was added later; its value is illustrative.

```bash
indexed index search "how is the cache keyed and invalidated" -c docs-demo --json
```

```json
{
  "schema": "indexed.search/1",
  "query": "how is the cache keyed and invalidated",
  "counts": {
    "documents": 2,
    "hits": 5
  },
  "collections": [
    "docs-demo"
  ],
  "collection_errors": [],
  "sources": [
    {
      "collection": "docs-demo",
      "source_type": "localFiles",
      "status": "ok",
      "refreshed_at": "2026-12-01T10:00:00+00:00",
      "hits": 5
    }
  ],
  "documents": [
    {
      "collection": "docs-demo",
      "source_type": "localFiles",
      "id": "cache.py",
      "path": "/home/me/docs-demo/cache.py",
      "document_label": "cache.py",
      "label_source": "path",
      "score_kind": "hybrid",
      "hits": [
        {
          "relevance": 0.5107,
          "score": 0.5107,
          "locator": {
            "kind": "line_span",
            "start_line": 4,
            "end_line": 6
          },
          "text": "def cache_key(collection, document_id):\n    \"\"\"Stable cache key for one document of a collection.\"\"\"\n    return f\"{collection}:{document_id}\"",
          "chunk": 2,
          "ref": "iref1.eyJjIjoiZG9jcy1kZW..."
        },
        {
          "relevance": 0.4899,
          "score": 0.4899,
          "locator": {
            "kind": "line_span",
            "start_line": 9,
            "end_line": 11
          },
          "text": "def cache_get(store, collection, document_id):\n    key = cache_key(collection, document_id)\n    return store.get(key)",
          "chunk": 3,
          "ref": "iref1.eyJjIjoiZG9jcy1kZW..."
        },
        {
          "relevance": 0.4787,
          "score": 0.4787,
          "locator": {
            "kind": "line_span",
            "start_line": 14,
            "end_line": 16
          },
          "text": "def cache_put(store, collection, document_id, value):\n    store[cache_key(collection, document_id)] = value\n    return value",
          "chunk": 4,
          "ref": "iref1.eyJjIjoiZG9jcy1kZW..."
        }
      ]
    },
    {
      "collection": "docs-demo",
      "source_type": "localFiles",
      "id": "caching.md",
      "path": "/home/me/docs-demo/caching.md",
      "document_label": "Invalidation",
      "label_source": "heading",
      "score_kind": "hybrid",
      "hits": [
        {
          "relevance": 0.5042,
          "score": 0.5042,
          "locator": {
            "kind": "headings",
            "headings": [
              "Caching notes",
              "Invalidation"
            ]
          },
          "text": "Caching notes > Invalidation\nEntries are dropped when the document's content hash changes. There is no time-based expiry.",
          "chunk": 2,
          "ref": "iref1.eyJjIjoiZG9jcy1kZW..."
        },
        {
          "relevance": 0.4584,
          "score": 0.4584,
          "locator": {
            "kind": "headings",
            "headings": [
              "Caching notes"
            ]
          },
          "text": "Caching notes\nThe cache is keyed by collection and document id, so a document never reads another collection's entry.",
          "chunk": 1,
          "ref": "iref1.eyJjIjoiZG9jcy1kZW..."
        }
      ]
    }
  ],
  "abstained": false,
  "min_relevance": 0.45,
  "suppressed_hits": 3,
  "suppressed_documents": 0,
  "top_suppressed_relevance": 0.4424
}
```

Read that payload once and the rest of this page is a field list: document facts
(`collection`, `source_type`, `id`, `path`/`url`, `document_label`/`label_source`,
`score_kind`) stated once per document, hits carrying `relevance`, `score`,
`locator`, `text`, `chunk` and `ref`, the [relevance floor](#abstention--nothing-cleared-the-floor)
keys, and the three opt-in extras — document `git`, hit `git` and
`freshness[]` — documented below.
The example above is a plain files search: git provenance, line blame, the git
re-rank and freshness are all off by default, so none of them appears in it.

## Top level

| Key | Type | Meaning |
|---|---|---|
| `schema` | string | Always `indexed.search/1` today. Branch on it; any incompatible change bumps it. |
| `query` | string | The query as submitted. |
| `counts.documents` | int | Number of entries in `documents`. |
| `counts.hits` | int | Total hits across all documents. |
| `refs` | object, optional | `{admitted, omitted}` — how many hits kept their `ref` handle and how many lost it to the payload's size ceiling. Present **only when at least one handle was dropped**; an answer that keeps every handle omits the key for byte-identical output. `omitted > 0` means `expand` cannot open those hits at this `--limit` — lower the limit or narrow the scope to get handles back. |
| `collections` | string[] | Collections that were **searched and answered**. Empty means nothing was searched or nothing answered, which is not the same as "searched and nothing matched". A source whose `sources.status` is not `ok` (`empty`, `missing`, `unusable`, `failed`) is **not** listed here — it answered nothing, and `sources` says why. A collection whose *requested option* was skipped is still listed here, because it was searched and its documents are in the payload; it then also appears in `collection_errors`. |
| `collection_errors` | object[] | Always present, `[]` when every request was carried out as asked. Each entry is `{"collection": "<name>", "error": "<message>"}` and means **something was not done as asked** — which is not the same as "this collection failed". Read `collections` to tell the two states apart: a collection that **failed** is absent from `collections` and contributes no documents; a collection whose requested Git option was **skipped** is in `collections` with its documents present, just unfiltered/unranked (see [Requests that were not carried out](#requests-that-were-not-carried-out)). Entries are per request-not-applied, so one collection can have more than one. CLI collections with readable status but no indexers also appear here when other collections are searched. The CLI resolves `collections` through status, so a collection with an unreadable manifest is omitted from both arrays. MCP `search` enumerates every collection directory, so a collection it cannot search is reported here; `search_collection` checks status first and returns a top-level error for a present but unusable named collection (see Failures). |
| `sources` | object[] | One entry per collection the request meant to search — the `indexed.toml` selection's scope, or the names given to `--collection` — in that order. It is always present and always a superset of `collections`. Each entry is `{collection, source_type?, status, documents?, refreshed_at?, hits?, error?}` — `hits` only on `ok`, `error` on every non-`ok` entry, naming the source and the remedy and mirrored into `collection_errors`. `status` is `ok`, `empty`, `missing`, `unusable` or `failed`, and the verdict does not depend on a workspace selection: an undeclared collection whose opened index holds no vectors is `empty` too. This is how "three sources were meant to answer, one did not" becomes visible; before it, a dead source was indistinguishable from a corpus that never had it. See [`sources[]`](#sources--did-every-source-answer). |
| `documents` | object[] | Matched documents, best first. A document's position reflects its **best** hit; full-precision ties keep discovery order. Ranking happens before output scores are rounded. |
| `min_relevance` | number, optional | The relevance floor this search applied, in unified relevance (`relevance`, 0–1). Present **only when a floor was configured**; omitted when it is disabled (`0`). Default `0.45` from `[core.v2.search] min_relevance` — measured on a real corpus, not on the synthetic M2 golden set (see [Abstention](#abstention--nothing-cleared-the-floor)). `--min-relevance` (CLI) and the `min_relevance` kwarg (MCP, see [MCP parameters](#mcp-parameters)) override it for one call; `0` disables it. The value is always the **effective** floor — the one applied — so a consumer cannot tell which surface set it, and does not need to. |
| `abstained` | bool, optional | Present exactly with `min_relevance`. `true` means candidates were retrieved but none cleared the floor — a healthy "nothing here answers this". `false` with `documents: []` means nothing matched at all, and a source that failed is still a `failed` source in `collection_errors`. |
| `suppressed_hits` | int, optional | Present exactly with `min_relevance`. How many hits this search's candidates lost to the floor. `0` means the floor removed nothing. Read together with `abstained`: it is the difference between a refusal that hid nothing and one that hid an answer. |
| `suppressed_documents` | int, optional | Present exactly with `min_relevance`. How many documents lost **every** hit and therefore vanished from `documents`. `suppressed_hits` can be larger; this is the count of whole documents lost. |
| `top_suppressed_relevance` | number, optional | Present exactly with `min_relevance`, and only when at least one hit was suppressed. The best `relevance` among the removed hits, rounded like any other relevance. A refusal at `0.44` against a `0.45` floor is a near miss; a refusal at `0.20` is a well-calibrated "this corpus does not answer this question". |
| `freshness` | object[], optional | One verdict per successfully searched collection, present **only** when freshness was requested (`include_freshness` / `--freshness`). Omitted — not `[]` — otherwise. See [`freshness[]`](#freshness). |

### `sources[]` — did every source answer?

One entry per collection the **request meant to search**: the names in the
workspace `indexed.toml` selection, or the names passed to `--collection` (`-c`).
The list is always present, follows declaration order, and is a superset of
`collections` (a collection the engine answered but the caller never declared is
appended as `ok`).

`-c` repeats (`-c a -c b`) and searches exactly those names, once each, in the
given order. A name not in the store fails the whole search. Each name outside an
`indexed.toml` selection raises its own `outside_selection` warning. With two or
more names, a collection that cannot carry `--changed-since` is reported for that
collection instead of failing the search, and the payload has no `scope`.

`refreshed_at` is how old the answer is: the collection manifest's
`updatedTime`, unchanged (ISO 8601). It is omitted — never `null` — when the
manifest states no parseable time, and on `missing` and `unusable` sources. A
collection with one index per checkout states the time of this checkout's index,
and omits the key when that index could not be searched.
`expand` states the same value as
[`document.refreshed_at`](expand-output.md#top-level).

| `status` | Meaning | `error` |
|---|---|---|
| `ok` | Searched. Zero hits means the corpus had nothing to match this query — a legitimate answer. | absent |
| `empty` | Indexes nothing: the manifest counts zero documents, or the index the engine opened holds no vectors. | present — never reported as a zero-hit `ok`, and never listed in `collections` |
| `missing` | Named by the workspace definition but absent from the store (deleted collection or data directory). | present, naming `indexed.toml` and the remedy |
| `unusable` | In the store but has no usable index (no indexers, unreadable manifest). | present |
| `failed` | The engine raised while searching it. The other sources still answer. | present, carrying the engine's message |

A non-`ok` source is never in `collections`, never states `hits` (it answered
nothing, so there is no count to report), always contributes a matching
`collection_errors` entry with the same wording, and does not stop the other
sources from answering. The same verdict applies whether or not the source was
declared by a workspace selection: an undeclared `--collection` name with an
emptied index is still `empty`. A search whose workspace selection names a vanished
collection therefore exits 0 with the remaining evidence and the dead source
named here. An unsearchable collection named with `--collection` still fails the
search when no named collection can be searched; next to a searchable one it is
reported here.

### `scope` — no `indexed.toml` applied

Present only when no `indexed.toml` places the request, so the whole global store
is in scope. A search naming one collection carries it too:

```json
"scope": {
  "kind": "global_store",
  "note": "No indexed.toml applies: the whole global store is in scope."
}
```

The MCP tools `search` and `search_collection` and `indexed index search --json`
carry it. A search under an `indexed.toml`, in local mode or through a legacy
pointer has no `scope` key. With an empty global store the MCP result is empty
and still carries it.

## Abstention — nothing cleared the floor

A search that finds candidates but none that clear the relevance floor returns
an **abstention**, not the nearest documents. That is a healthy answer, not an
error: `documents: []`, `counts.hits: 0`, every source that answered still `ok`,
no `collection_errors` when the whole scope is healthy, exit 0. The payload says
which floor decided it (`min_relevance`), whether candidates were rejected by it
(`abstained`), and — so the verdict can be judged rather than trusted —
**how much the floor removed** (`suppressed_hits`, `suppressed_documents`,
`top_suppressed_relevance`).

It is a threshold decision, not a verdict on the corpus: an abstention means
*no candidate cleared `min_relevance`*. The default is `0.45`, chosen from a
measurement over a real corpus — ten answerable and ten unanswerable queries
against the dogfood scope (a wiki, GitHub issues and this repository, 1 071
documents) — not from the synthetic M2 golden set, whose bands sit ~0.05–0.13
higher. The full distributions and the cost of every candidate floor are in
[the abstention-floor report](../spec/eval/abstention-floor-2026-12-02.md). Two
facts from it matter to a consumer:

- On that corpus every answerable query landed at `0.47–0.59` and nine of ten
  unanswerable ones at `≤ 0.42`; a floor of `0.60` therefore abstained on **ten
  of ten** real answers while still admitting the one unanswerable query that
  scored `0.64`. `0.45` is the midpoint of the measured gap.
- The distributions overlap, so the floor is a **policy knob, not a
  classifier**. A refusal is not proof that the answer is absent, and the three
  `suppressed_*` keys are how the payload says so.

Four readings are deliberately different:

| Payload | Meaning |
|---|---|
| `abstained: true` with `suppressed_hits` > 0 | Candidates existed; none cleared `min_relevance`. A threshold decision, not "the corpus is empty": the sources answered, the evidence was below the bar. `top_suppressed_relevance` says how far below — the closest thing the floor hid. |
| `abstained: false` + `documents: []` + `suppressed_hits: 0` | Nothing matched at all: no candidate reached the engine for this query, or every collection was empty. |
| `abstained: false` + documents, `suppressed_hits` > 0 | Answered, but the floor trimmed the tail. The kept rows are what cleared it; the count says how much of the retrieved evidence did not. |
| A source with `status: failed` / `empty` / `missing` / `unusable` | A source did not answer. It is never re-labelled as an abstention; it keeps its `error` and its `collection_errors` entry. |

Captured from a real three-source run (`github` issues, a Markdown wiki and
code — the dogfood scope, all three `ok`), not authored by hand — the floor and
its cost are the last four keys, after `documents`:

```bash
indexed index search "what is the refund policy for annual enterprise plans" --json
```

```json
{
  "schema": "indexed.search/1",
  "query": "what is the refund policy for annual enterprise plans",
  "counts": {
    "documents": 0,
    "hits": 0
  },
  "collections": [
    "wiki",
    "issues",
    "code"
  ],
  "collection_errors": [],
  "sources": [
    {
      "collection": "wiki",
      "source_type": "localFiles",
      "status": "ok",
      "documents": 182,
      "hits": 0
    },
    {
      "collection": "issues",
      "source_type": "github",
      "status": "ok",
      "documents": 35,
      "hits": 0
    },
    {
      "collection": "code",
      "source_type": "localFiles",
      "status": "ok",
      "documents": 854,
      "hits": 0
    }
  ],
  "documents": [],
  "abstained": true,
  "min_relevance": 0.45,
  "suppressed_hits": 90,
  "suppressed_documents": 30,
  "top_suppressed_relevance": 0.4026
}
```

Note that `collections` still lists all three sources, `sources[].documents`
still counts the documents each one holds, and `suppressed_hits: 90` names the
evidence the floor removed: the scope was searched, the corpus is not empty, and
nothing in it was close enough to answer (best `0.4026`, against a `0.45` floor —
a well-calibrated refusal). That is the difference between "I looked and found
nothing" and `{"error": ...}`, and now also between "the answer was far away"
and "the answer was one band down".

The same scope, the same command, a query with an answer in it:

```console
$ indexed index search "the out-of-process system test times out when watching is enabled" --json --limit 6
  counts:    {"documents": 13, "hits": 22}
  floor:     0.45, abstained: false, suppressed_hits: 34, suppressed_documents: 5
  issues    0.5885  #358            https://github.com/LennardZuendorf/indexed/issues/358
  code      0.5465  test_watch.py
  wiki      0.5269  #358's real racer was the tool thread
$ indexed index search "the out-of-process system test times out when watching is enabled" --json --limit 6 --min-relevance 0.6
  counts:    {"documents": 0, "hits": 0}
  floor:     0.6, abstained: true, suppressed_hits: 56, top_suppressed_relevance: 0.5885
```

With a floor of `0.6` the second call returns no
results over an issue, a test and a wiki page that all answer the question.

`min_relevance` is compared against each hit's `relevance` (unified relevance,
0–1 — see [What `score_kind` changes about `relevance`](#what-score_kind-changes-about-relevance)),
so one configured number applies across v2 collections. It defaults to `0.45`
from `[core.v2.search] min_relevance`. `--min-relevance` (CLI) and the
`min_relevance` kwarg (MCP `search`/`search_collection`) override it for one call.
Setting it to `0` disables the relevance floor. The engine's minimum cosine
`score_threshold` still applies if configured, so disabling the relevance
floor does not resurrect candidates that filter already removed. With no
engine-level floor either, `0` restores the pre-abstention shape: no
`min_relevance`, no `abstained`, no `suppressed_*`, and the nearest documents
returned again.
The human CLI view obeys the same floor and states the same cost — it prints one
line naming the floor and the hits the floor removed instead of listing the
rejected hits (`No result cleared the relevance floor (0.45); 90 hits from 30
documents were below it (best 0.4026). …`), so `index search` and
`index search --json` never disagree.

**The M2 benchmark's floor is a different number and stays where it was.**
`eval/m2/cases.json` keeps `abstention_floor: 0.6` and the harness applies it
explicitly, so the published ranking numbers remain comparable with themselves;
the product default is no longer pinned to it. See the report's
[divergence section](../spec/eval/abstention-floor-2026-12-02.md#one-constant-cannot-serve-both-corpora--so-the-two-constants-diverge)
for why one constant cannot serve both corpora.

## Document object

| Key | Type | Meaning |
|---|---|---|
| `collection` | string | Which collection the document came from. |
| `source_type` | string, optional | The collection's reader type: `localFiles`, `jira`/`jiraCloud`, `confluence`/`confluenceCloud`, `outline`, `notion`, `github` or `slack`. A collection is fed by one reader, so this is stated once. Omitted when the collection's manifest does not record it. |
| `id` | string | The document's identity inside its collection (a file name, a page id). |
| `path` | string, optional | Absolute source path. Present when the hit locators supply exactly one distinct path; that path is hoisted here and removed from the locators. With multiple distinct paths, document `path` is omitted and each located hit retains its own `locator.path`. |
| `url` | string, optional | Where a human or agent opens the whole document. A **relative** document url — including a root-relative reference such as `/browse/ABC-1` — is resolved against the collection reader's base URL when that reader records a valid http(s) one (`baseUrl`, else `graphqlUrl`, else `host` — the same reader projection `index inspect` shows); otherwise it is emitted exactly as the source stated it, so a consumer can tell it is relative instead of receiving a fabricated absolute link. A malformed base is treated as no base, never as a parse failure. Omitted when unknown, and dropped when it only restates `path` as `file://<path>`. |
| `document_label` | string, optional | A human name for the document (#109): the best hit's deepest heading, else the first non-empty line of the document text (Markdown heading/emphasis markers stripped), else the `path`/`url` basename, else `id`. Always present unless the document has no name *and* no id. Additive: `id` stays the store identity. |
| `label_source` | string, optional | Which input produced `document_label`: `title`, `heading`, `text`, `path` or `id`. Present exactly when `document_label` is, so the name is auditable rather than a guess. |
| `score_kind` | string | What `score` means for this document: `cosine` (v2 collections with `[core.v2.ranking] mode=dense`), `hybrid` (v2 with `mode=hybrid`, the default), `rerank` (v2 with `[core.v2.rerank]` enabled) or `git-rerank` (v2 files collection whose git-signal re-rank actually scored candidates). `git-rerank` is reported **on top of** the base kind: it says the raw score is a blended one, not a different engine. `rerank` wins when both apply — the git pass then only decides which candidates reach the cross-encoder. See [What `score_kind` changes about `relevance`](#what-score_kind-changes-about-relevance). |
| `git` | object, optional | Last commit touching this file, present only when `git_provenance` was requested and git answered for the indexed snapshot. See [Document `git` block](#document-git-block). |
| `hits` | object[] | The matched chunks of this document, best relevance first. |

### Document `git` block

Six keys, always all six together — a partial block is never emitted.

| Key | Type | Meaning |
|---|---|---|
| `commit` | string | Full commit SHA (`%H`): 40 hex characters in a SHA-1 repository. |
| `short` | string | Abbreviated SHA (`%h`), as `git log --oneline` prints it. |
| `author` | string | Author name of that commit. |
| `email` | string | Author email of that commit. |
| `committedAt` | string | Commit time as strict ISO-8601 with the commit's own UTC offset (`2026-11-15T09:22:52+01:00`), not a local rendering. A zero offset is always written `Z` (`2026-11-15T08:22:52Z`), whichever git version is installed. |
| `subject` | string | Commit subject, truncated to its first 200 characters. |

When git cannot answer, the **whole block is omitted** rather than carrying six
`null`s: no key inside `git` is ever null. That covers a non-repository source
directory, an untracked file, a path with no history, a non-files collection,
and — the case that matters most — a file whose indexed snapshot is no longer
current: a file **modified since it was indexed** gets no `git` block, because
`git log` answers for the file as it is *now* and crediting that commit would
attribute text the commit never contained. A file with uncommitted changes is
treated the same way.

Opt-in: `git` appears only when provenance was asked for (`git_provenance` on the
MCP tool, `--git-provenance` on the CLI) or enabled by
`[core.v2.search] git_provenance`.

## Hit object

| Key | Type | Meaning |
|---|---|---|
| `relevance` | float | Higher is better, **comparable across collections and engines**. Derived from the raw score per `score_kind`: `1 - score/2` for `l2_squared`, the score itself for `cosine` **and `git-rerank`**, a sigmoid of the logit for `rerank`. Normally 0–1, but it is not clamped: an `l2_squared` hit at a distance above 2 goes negative, and a `git-rerank` hit stays on the cosine scale it was blended from. Emitted values are rounded to 4 decimals after ranking; preserve payload order for near ties. Use relevance to compare hits across collections. |
| `score` | float | The raw engine score, rounded to 4 decimals. Only comparable **within one `score_kind`**. |
| `locator` | object | Where the hit sits. See below. |
| `text` | string | The matched chunk's text. Only an exact leading `# <metadata.file_path>\n` prefix is removed when that metadata path is present; other text stays unchanged. `kind: "document"` means position unknown: the text may still be a body fragment, not a title or whole-document chunk. A hit whose whole text is only the document's own name or path is a **name match** (filename search). It is still emitted, but always after that document's passages — a path never leads where a passage exists. |
| `chunk` | int, optional | The chunk's 0-based position in its document. Present when the engine recorded one; display only — persist `ref`, not this number. |
| `ref` | string, optional | An opaque `indexed.ref/1` token naming this exact chunk (collection + document + position + a digest of the stored text). Store it and pass it to `expand` to read the match with bounded neighbours. The format and the stale-reference contract are in [Expand a hit into context](expand-output.md). Present whenever `chunk` is **and** the payload had room for the handle; an answer that lost handles names them in [`refs`](#reference-handles-and-the-payload-ceiling). |
| `url` | string, optional | Where this hit opens, **only when that is narrower than its document** — a GitHub issue comment hit points at the comment, not the issue. Omitted otherwise; use the document's `url`/`path`. |
| `git` | object, optional | Line-level blame for this hit's own span, present only when line blame was requested and the chunk records a span. See [Hit `git` block](#hit-git-block). |

A reference costs about 33 bytes per hit, and one payload is held to
**50,000 bytes** of JSON. `ref` is therefore **admitted best-first**: hits are
given their token in rank order until the next one would push the payload past
the ceiling, so the hits a caller is most likely to follow are the ones that
keep a handle.

The ceiling bounds the **payload**, not the answer. A broad `--limit` returns
documents and excerpts that can already be past 50,000 bytes before the first
handle is offered — measured on this repository's own three-collection scope,
`--limit 50` returned 154 hits, every one carrying `chunk` and not one carrying
`ref` — and the result set is never trimmed to make room for handles. When that
happens the payload says so once, in `refs`:

```json
"refs": {"admitted": 0, "omitted": 154}
```

A hit without `ref` is still a valid result. To get its handle, **lower the
limit** (or search fewer collections) until the answer is small enough to carry
them; re-running the same search returns the same handle-less answer.

### Reference handles and the payload ceiling

The paragraph above is the whole contract; this heading exists so the `refs`
row and the hit table can link to it. Two rules follow for a consumer:

- Read `refs` before calling `expand`. `omitted > 0` means some hits in this
  payload cannot be expanded at all — not "expired", just never handed a token.
- `refs` is absent when every hit kept its handle, so a payload that does not
  mention it lost nothing.

Each hit also carries `chunk` and `ref` when the engine recorded a chunk
number. `ref` is the storable handle for that chunk: hand it to
`indexed index expand` or the MCP `expand` tool to read the match plus bounded
context. The reference format, the caps and the stale-refusal contract are
documented once in [Expand a hit into context](expand-output.md).

### Supporting passages and byte budgets

Use `--evidence-mode targeted` or MCP `evidence_mode="targeted"` to include whole
supporting chunks from the same authorized indexed document as the lead. Each
`documents[].supporting_passages` entry carries `text`, `locator`, `ref`, `chunk`,
and `reason` (`query_terms`, `same_section`, or `neighbor`). Issue-comment
passages also carry `url` when the comment has its own address. The locator
has the same semantics as a hit locator, and `expand` accepts its ref.
The relevance floor selects the matches that can anchor supporting passages.
A below-floor chunk can appear as supporting context for a surviving match.

`--max-response-bytes` or MCP `max_response_bytes` bounds the compact JSON
body encoded as UTF-8. Both surfaces count punctuation, escaping, refs and
metadata. With targeted evidence the default cap is 50,000 bytes. An explicit
cap also works with `lead` evidence mode. The settings live under
`core.v2.search.evidence_mode` and `core.v2.search.max_response_bytes`.

The packer gives each document a chance to keep its lead, then adds supporting
passages by document in rounds, then remaining matches. It omits whole entries
and keeps the supporting passages with an admitted lead. Read `evidence.status`
for `complete`, `truncated`, or `metadata_exceeds_budget`. The last outcome
returns the fixed source and request metadata with empty results when the
metadata alone exceeds the cap. The same object reports `admitted_hits`,
`omitted_hits`, `admitted_passages`, and `omitted_passages`. Source errors and
relevance-floor outcomes retain their existing fields. The human passage view
labels supporting excerpts separately.

### Ranking controls

`--prerank/--no-prerank` and MCP `prerank` override
`core.v2.search.prerank`. Pre-ranking promotes existing candidates that match
an explicit indexed file path, a qualified GitHub issue such as `owner/repo#42`,
a Jira key, or a code definition. It preserves their base scores and relevance
floor on exact witnesses before result limits so a weak exact match cannot
displace an otherwise reportable result. A bare GitHub issue number does not
identify a repository.

`--rerank/--no-rerank` and MCP `rerank` override
`core.v2.rerank.enabled`. The local cross-encoder scores one representative
chunk each for at most eight distinct documents across the scope. It keeps
up to the configured `core.v2.rerank.top_n` for each scored collection and
reports `score_kind: "rerank"` on the scored results. Equal neural scores
follow shortlist order. Using both controls gives exact matches priority in
the shortlist, and the cross-encoder then orders the scored results.

The `ranking` entries report `prerank` and `rerank` separately, plus the number
of documents delivered from each collection. Stages state whether they
applied, their candidate counts when available, and the promoted or scored
document IDs. Sources outside the shortlist keep their base results. If the
cross-encoder is unavailable or returns unusable scores, the response uses
the usable base or pre-ranked results and records `unavailable` or
`unusable_scores` in the neural stage. The source verdict describes retrieval.

### What `score_kind` changes about `relevance`

`relevance` is the one number you can sort across collections, so each kind maps
onto it deliberately:

| `score_kind` | `relevance` | Note |
|---|---|---|
| `l2_squared` | `1 - score/2` | Saved v1-engine payloads (v1 collections can no longer be searched): squared-L2 distance over unit vectors, so the formula recovers cosine. Can go negative above distance 2. |
| `cosine` | `score` unchanged | v2 with `[core.v2.ranking] mode=dense`: already a bounded similarity. |
| `hybrid` | `score` unchanged | v2 default: the fused relevance — cosine plus a bounded lexical re-order term, plus evidence that the document carries what you named (a quoted token, a version, an identifier such as `OPS-152`, or its own id), plus a small signed term for how many of your rare words the text uses. A query that is only an identifier starts matching documents at 0.45 and lowers every hit by 0.15 when nothing in scope carries it. Stays on the cosine scale and comparable with the other kinds, but can fall below the cosine, even below 0, and may exceed 1.0. |
| `rerank` | `1 / (1 + e^-score)` | v2 cross-encoder: the raw score is an unbounded logit, squashed into (0, 1). |
| `git-rerank` | `score` unchanged | The blended cosine is returned **as-is** (see below). |

For `git-rerank` the raw score is `cosine + recency_weight*recency +
churn_weight*churn + author_weight*author`, with every signal in `[0, 1]`, so the
result stays on the cosine scale and — having added only non-negative terms —
**may exceed 1.0**. It is never clamped and never re-based onto (0, 1): doing so
would make a re-ranked collection incomparable with the unranked one beside it.
A signal git cannot answer contributes nothing rather than a guessed value.

The kind is reported only when the re-rank actually scored something. A
requested `git_rerank` that a collection cannot serve leaves that collection's
`score_kind` at its base kind and names it in `collection_errors`, so unranked
rows never read as re-ranked.

### Hit `git` block

Blame for the hit's **own** line span, not the file's whole-file commit — so a
chunk can name a different commit than its document's `git` block.

| Key | Type | Meaning |
|---|---|---|
| `commit` | string | Full SHA of the commit that last touched the span. The newest commit among the span's lines wins; a tie resolves to the later line, so the answer is deterministic. |
| `short` | string | Abbreviated SHA. |
| `author` | string | Author name. |
| `email` | string | Author email. |
| `committedAt` | string | Commit time, strict ISO-8601 with the commit's own offset — byte-identical to the document-level `committedAt` when both name the same commit, `Z` included. |
| `subject` | string | Commit subject. |
| `startLine` | int | First line of the covered span, **1-based**. |
| `endLine` | int | Last line of the covered span, **1-based and inclusive**. |
| `uncommitted` | bool | Present instead of the six commit keys when any line of the span is a working-tree edit. |

`startLine`/`endLine` are the same 1-based inclusive convention as a
`line_span` locator, so a hit's `locator.start_line` and its `git.startLine`
describe the same lines. They are reported back on every attributed span so a
consumer can show exactly what the attribution covers.

Two shapes, never mixed:

- Committed span → the six commit keys **plus** `startLine` and `endLine`.
- Span containing any uncommitted line → `{"uncommitted": true, "startLine": n,
  "endLine": m}` and **no commit keys at all**. A working-tree edit is the last
  touch; naming a committed ancestor would be a whole-file guess wearing a
  line-level label.

Omitted entirely when line blame was not requested, when the chunk records no
line span (prose, PDFs, page-only locators), or when blame cannot answer for the
span — untracked file, binary file, non-repository. It is never borrowed from the
document's block.

Opt-in: `git_line_blame` on the MCP tool, `--git-line-blame` on the CLI, or
`[core.v2.search] git_line_blame`.

## Locator kinds

`locator.kind` is load-bearing: read only the keys that kind declares. Precision
order is `line_span` > `page` > `headings` > `document`; a chunk that has line
data *and* headings gets `line_span` — provided a path is resolvable too (from the
chunk's `file_path` or its `file://` url), otherwise it falls through to `page`,
`headings` or `document`. A range is never invented to fill the field
— a source with no position known gets `document`.

| `kind` | Keys | What it means |
|---|---|---|
| `line_span` | `start_line`, `end_line`, optional `path` | Code, from tree-sitter chunks. Lines are **1-based and inclusive** — what `grep -n` prints and what your editor shows. `path` stays on each located hit when multiple distinct paths prevent a document `path`. |
| `page` | `page`, optional `path` | Positive page metadata, when supplied by the producer. `page` is 1-based; a PDF/DOCX source alone does not guarantee this metadata. |
| `headings` | `headings`, optional `path` | Prose: Markdown, Jira, Confluence, Outline. The heading path down to the chunk, e.g. `["Caching notes", "Invalidation"]`. Never empty — a chunk with no real headings degrades to `document` rather than claiming a precision it does not have. `path` is carried whenever one is resolvable, so a prose hit can be opened at its file; it is hoisted to the document when every hit shares one path. |
| `document` | optional `path` | The chunk carries no usable position. Open the source for context; the chunk can be any body fragment, including one of many chunks. `path` is still stated when known. |

## `freshness[]`

An advisory: how far behind its source working tree is each collection's index.
Present **only** when asked for — `include_freshness` on an MCP search tool or
`--freshness` on the CLI — and omitted (not `[]`) otherwise. One element per
successfully searched collection; a collection that failed has no verdict
because it has no results here.

| Field | Type | Meaning |
|---|---|---|
| `collection` | string | The collection this verdict is about. |
| `status` | string | One of the three verdict words below. |
| `reason` | string, null | Reason code; `null` exactly when `status` is `fresh`, set whenever it is `stale` or `unknown`. |
| `baseline` | string, null | The 7-character commit the index was built from. `null` when no baseline could be read at all: a non-files collection, a source directory that is not recorded (or not readable), no git repository, no `HEAD`, or no baseline recorded. A baseline that *is* recorded is echoed even when the verdict is `unknown` because that commit is missing from history — that is how a caller sees which commit git could not place. |
| `head` | string, null | The 7-character current `HEAD`; `null` when git could not resolve one. |
| `filesChanged` | int, null | How many files lie between the index and the working tree. Populated only when the verdict is `stale`; `null` when git did not count them, never a plausible-looking `0`. |
| `commitsBehind` | int, null | Commits between `baseline` and `head`. `0` when the baseline *is* `HEAD`; `null` when git could not count. |
| `detachedHead` | bool | True when the source repository's `HEAD` is detached; a `fresh` summary then names the commit it points at. |
| `summary` | string | The one line every surface prints — same verdict, same words, never re-worded by a caller. |

### Verdicts

| `status` | Meaning |
|---|---|
| `fresh` | The index matches the working tree. Content the index already contains does not make a collection stale, even if it is uncommitted. |
| `stale` | The source changed since indexing. `reason` is `source-changed` and `filesChanged` carries the count. |
| `unknown` | Git cannot answer. `reason` says why — one of the codes below. |

### Reason codes

Each reason code belongs to one verdict.

| `reason` | Verdict | When |
|---|---|---|
| `source-changed` | `stale` | the source changed since it was indexed |
| `not-a-files-collection` | `unknown` | the collection has no files source to compare |
| `no-base-path` | `unknown` | the collection's source directory is not recorded in its manifest |
| `no-baseline` | `unknown` | no baseline recorded (indexed before change tracking) |
| `no-git-repository` | `unknown` | the source directory is not a git work tree |
| `no-head` | `unknown` | the repository has no commits yet |
| `history-missing` | `unknown` | the indexed commit is missing from this repository's history (shallow clone or pruned history) |
| `history-rewritten` | `unknown` | the indexed commit is no longer an ancestor of HEAD (history was rewritten) |
| `git-unavailable` | `unknown` | git could not answer |
| `unverified-source-scope` | `unknown` | the migrated collection is searchable, but its recorded source scope could not be verified for live freshness checks |

`unknown` plus `history-missing` means **git cannot tell** — a shallow clone, a
pruned or fetched-away baseline commit — not that indexing failed. Read the pair
as "unknown", never as an error report and never as `fresh`: the contract is that
a degraded answer stays visible instead of being rounded up to a fabricated
`fresh`.

The same verdict appears elsewhere with the same wording: as the `Freshness` row
of `index inspect`, in that command's JSON output, and by default in the MCP
status resources (`resource://collections/status` and
`resource://collection/{name}`), which request it unconditionally.

## MCP parameters

Both search tools accept these options and the
[`workspace`](../mcp-server.md#repository-scope-mcp-roots-env-or-flag) scope selector.

| kwarg | Type | Effect | Omitted means |
|---|---|---|---|
| `min_relevance` | `number` | Relevance floor for this call, in unified relevance (0–1). Overrides `[core.v2.search] min_relevance`; `0` disables it and returns every nearest neighbour. | The configured default, `[core.v2.search] min_relevance` (shipped as `0.45`). |
| `changed_since` | `string` | Keep only files changed since this git ref, tag or commit, including uncommitted and untracked changes. | **No filter** — the whole collection is searched. |
| `git_provenance` | `bool` | Adds the document [`git` block](#document-git-block). | The configured default, `[core.v2.search] git_provenance`. |
| `git_line_blame` | `bool` | Adds the hit [`git` block](#hit-git-block). | The configured default, `[core.v2.search] git_line_blame`. |
| `git_rerank` | `bool` | Re-ranks by git recency, churn and author signals; documents then report `score_kind: "git-rerank"`. | The configured default, `[core.v2.search] git_rerank`. |
| `include_freshness` | `bool` | Adds the [`freshness[]`](#freshness) array. | No `freshness` array — this kwarg has no configured default. |
| `evidence_mode` | `"lead"` or `"targeted"` | Selects matching chunks or matching chunks with supporting passages. | The configured mode, shipped as `lead`. |
| `max_response_bytes` | positive integer | Caps canonical compact UTF-8 bytes for the response body. | The configured cap, or 50,000 bytes for targeted evidence. |
| `prerank` | `bool` | Promotes scoped exact matches from the retrieved pool. | `core.v2.search.prerank`, shipped disabled. |
| `rerank` | `bool` | Applies the local cross-encoder to a bounded shortlist. | `core.v2.rerank.enabled`, shipped disabled. |

**Omitting a kwarg means "use the configured default", not `false`.** The three
git flags are `Optional[bool]` and start as `None`, so the tool can tell "the
caller said nothing" from "the caller said no". A config-enabled
`git_provenance`, `git_line_blame` or `git_rerank` therefore still applies when
the kwarg is left out, and an explicit `false` turns it off for that one call —
the same precedence the CLI flags have over the same config keys.

`min_relevance` follows that precedence for the floor: omitted means the
configured value, `0` disables it for this call. Its range is checked by the
tool, because a tool call has no argparse and no exit code to reject it: a value
outside 0–1 returns the documented error envelope —
`{"error": "min_relevance must be between 0 and 1", "type": "MCPError"}` — and
searches nothing. That is the MCP twin of the CLI's `--min-relevance` rule
(`--min-relevance must be between 0 and 1`).

`changed_since` has no "off" value: omit it to filter nothing. `include_freshness`
has no config key either, so it is purely per-call — `false` and omission are
indistinguishable, and neither yields a `freshness` array.

One more rule, because a requested option can degrade: **an option that cannot be
honoured is named, never silently ignored.** A `changed_since` a collection cannot
serve (`no-git-repository`, `not-a-files-collection`, `unknown-ref`) or a
`git_rerank` that could not run adds that collection to `collection_errors`
with its reason. The rows stay unfiltered or unranked. A legacy v1 collection
in scope reports that it must be built again and contributes no documents.

Scope note: the two tools search and report. Neither call watches files — a search answers
from whatever the server had already indexed, and cannot itself refresh a collection. The
server those tools run in **can** keep its collections fresh between calls, but only if it
was configured to. Both ways are opt-in and off by default: a watcher for `localFiles` collections
([Keeping an MCP server fresh](../mcp-server.md#keeping-an-mcp-server-fresh)) and a timed refresh of
remote ones, except Slack ([Refreshing remote sources](../mcp-server.md#refreshing-remote-sources)). What the
payload carries is unchanged either way: no answer-faithfulness or answer-quality score —
`relevance`, `score`, provenance and freshness are the whole of it.

## The human CLI view (same identity, same rules)

`indexed index search` without `--json` prints one ranked grid, built from the same
identity projection as the payload (`indexed.core.result_identity`):

- **Each passage** is titled by its heading path (else the file name or
  `document_label`), followed by the relevance, then the collection, the path
  relative to the collection's source (or the url), and a line or page range
  when known. A relative url that could not be resolved is marked `(relative)`.
  An excerpt of at most three lines around the first query word follows. Git
  rows appear when requested. `--verbose` shows four-decimal relevance, absolute
  paths, the raw `Score`, the `Document` id and `Match ID`.
- **The list-only views** (`--compact`, `--no-content`) print one row per
  document, titled and placed the same way, without excerpts.
- **The view ends with the next step**: in the passage view the `expand` command
  for hit 1, plus `-i to browse` and `-l N for more` when they apply. When the
  expand command and those flags do not fit on one line — they rarely do, since a
  reference is long — the wrapped line is the whole wider search
  (`or indexed index search … -l N`), never a bare `-l N`: copied under the
  expand command, a bare flag is read as one of its arguments and `expand` takes
  no `-l`. A list-only
  view prints a next step only when results were cut: the same search with a
  wider limit.
- **`--limit` counts different things in the two shapes.** The list-only views
  keep up to `--limit` **documents per collection**, so a three-collection search
  with `--limit 3` can list nine rows and every source keeps its quota; `--json`
  carries that same per-collection cap, so the payload and those views agree. The
  passage view keeps at most `--limit` **passages in total** across all
  collections — each hit is a passage with a locator and an excerpt, so the cap is
  on the page, not on a source — and its heading says `N of M hits` whenever the
  cap bit, which is what stops the shorter page from reading as a shorter answer.
  The default for every surface is `core.v2.search.max_docs`.
- **A filled quota is named, in both shapes.** Because the fetch is capped, the
  size of what came back is not the number of documents that matched: on the
  dogfood scope one query printed `9`, `22`, `62` and `68 documents` at
  `--limit 3/10/50/500`. So when any collection returns exactly `--limit`
  documents — the only evidence the cap may have bit — both headings carry
  `top N per collection, more may match` in the dim detail slot. It states the
  cap and never invents a total, because the CLI cannot see past the fetch it was
  given. A collection that matched fewer than `--limit` documents adds nothing,
  since nothing was cut. The notice names the **fetch**, so it still appears when
  the relevance floor later removed one of the fetched documents.

  ```console
  $ indexed index search "relevance meter" --limit 3 --compact
  ⌜▪⌟ "relevance meter" · a, b, c · 9 documents · top 3 per collection, more may match · 0.2s
  ```

Labels and previews are document content: ANSI escapes and control characters
are stripped before display, and values are printed as literal text, never
parsed as markup.

Under `indexed --output json` this payload is the envelope's `data`, with a few
added keys; see [CLI machine output](cli-output.md). `--json` is unchanged.

## Failures

Check CLI exit status **before** parsing stdout. A non-zero exit is a failed
request; stdout can contain a JSON error body or a non-JSON Rich error panel.
For example, a missing named collection returns JSON and exits 1:

```console
$ indexed index search "x" -c nope --json
{
  "error": "Collection 'nope' not found"
}
$ echo $?
1
```

An `IndexedError` escaping the command reaches the top-level CLI handler, which
prints its Rich panel to **stdout** and exits 1, 2 for configuration errors, or
3 for storage errors. Ordinary logs and search notices go to stderr. The JSON
stdout guarantee applies to normal command returns, not this escape path.

Exit 0 alone does not mean success. An empty CLI store returns
`{"error": "No collections found"}` with exit 0. After the exit check, parse the
JSON and branch on `schema`; an error body has no success schema. In a success
payload, inspect `collection_errors` for requests that were not carried out and
`collections` to see what was searched. Empty `documents` with non-empty
`collections` means nothing matched in those collections — and `abstained: true`
says *why*: candidates were retrieved and none cleared the relevance floor, with
`top_suppressed_relevance` saying how close the best of them was, as opposed to
`abstained: false` (or no marker, when the floor is disabled), which means the
search found nothing at all. Empty `collections`
means no collection was searched; inspect `collection_errors` to distinguish an
empty store from all searches failing. A collection that appears in **both**
arrays was searched — the entry says a requested option was not applied to it, so
its rows are a superset of what you asked for, not a failure.

MCP has no exit code. Read `schema` first. Both MCP search tools report skipped
Git options in `collection_errors`. Global `search` also puts a collection it
could not search — including one whose manifest cannot be read — in
`collection_errors`; such a collection is absent from `collections`. Named
`search_collection` resolves status first instead: a collection present on disk
with an unreadable manifest or no indexers returns a top-level `{"error": "…",
"type": "MCPError"}`; an unknown name returns `{"error": "Collection 'x' not
found or has no indexers"}` without `type`. Neither body has a success schema. If
a boundary catches an `IndexedError`, `type` preserves its concrete class name,
such as `StorageError`; unexpected search/status exceptions are wrapped as
`MCPError`.

`--json` ignores `--compact` / `--no-content`; those shape the human view only.
CLI JSON and both MCP search tools always request matched chunk content, even
when MCP search config sets `include_matched_chunks = false`. The canonical
payload retains matched text and provenance.

The full failure table is in
[`docs/spec/tech/app/app-search-result-contract.md`](../spec/tech/app/app-search-result-contract.md).

## The optional extras, in one paragraph

Everything git-aware here is opt-in and additive. A document may carry `git` with
its last-touching commit — six keys, [Document `git` block](#document-git-block).
A hit may independently carry `git` for its own recorded line span, adding
1-based inclusive `startLine`/`endLine`, or `uncommitted: true` with no commit
keys at all — [Hit `git` block](#hit-git-block). A requested freshness advisory
adds `freshness[]`, one verdict per collection, with the three verdict words and
ten reason codes above ([`freshness[]`](#freshness)). A git re-rank reports
`score_kind: "git-rerank"` only when it actually scored candidates, and its
`relevance` is the blended cosine returned as-is (so it may exceed 1.0). When
none of this is requested, the payload is exactly the core shape documented
above. When a requested `changed_since` or `git_rerank` cannot be honoured, the
degradation is named in `collection_errors`; a requested document or hit `git`
block that git cannot answer is simply absent, exactly as the two `git` block
sections describe; and a requested freshness advisory never disappears — it
degrades to `unknown` with a reason code.

## Requests that were not carried out

`collection_errors` answers "was everything I asked for actually done?", not just
"did a collection fail?" Two states share the field, and `collections` tells them
apart:

- **Failed** — the collection could not be searched. It is absent from
  `collections` and contributes no documents (see Failures).
- **Option skipped** — the collection *was* searched and its documents are in
  `documents`, but a per-collection Git option could not be applied to it: a
  `--changed-since` filter leaves its rows unfiltered, a `--git-rerank` leaves
  them ordered by similarity only. The collection stays in `collections`, and the
  entry names the ref and the reason.

Entries are per request that was not applied, not per collection: asking for both
options on a collection that can honour neither yields two entries for that name.
CLI and MCP `search` render the skip line identically; the CLI human view prints
the same line as a warning panel.

One asymmetry follows from where the check lives: the CLI resolves the ref before
searching and refuses the whole request when it does not resolve
(`{"error": "--changed-since '<ref>' is not a valid git ref in <repo>"}`, exit
`1`) — naming a collection does not change that. The MCP tools hand the ref to the
engine unvalidated, so the same request there returns a success payload with the
collection in both arrays and its rows unfiltered. A skipped filter therefore never
means "the ref was fine".

A selected legacy collection appears in `sources` and `collection_errors` with its
remedy: build it again. It is absent from `collections`. Eligible v2
collections still return results within the requested scope.
