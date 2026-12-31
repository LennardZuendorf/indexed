---
type: feature-design
feature: knowledge-graph
parent: ../../design.md
updated: 2026-12-31
---

# Feature: Knowledge Graph — Contracts

[Tech](tech.md) · [Plan](plan.md). Every unit uses these names and shapes exactly.

## Node ids

`kind|namespace|id`, built and parsed only by `format_node_id(kind, namespace, id)` and
`parse_node_id(text)` in `protocols/links.py`. `%`, `|`, `"` and whitespace are
percent-encoded in `namespace` and `id` (LlamaIndex rewrites `"` in node names but not in
relation ids, which raises `KeyError`). Host, owner and repository are lowercased; paths,
ticket keys and Slack channel ids keep their case.

| Source | Node id |
|---|---|
| Local file, and the start of every trail | `file\|local\|<absolute path>` |
| File in a PR's `changes_path` | `file\|host/owner/repo\|<path>` |
| Named import without a unique indexed file | `module\|<language family>\|<specifier>` |
| Confluence, Outline | `url\|\|<document url>` |
| Notion | `url\|\|<page url>`; alias `url\|\|https://www.notion.so/<page id, no dashes>` |
| GitHub draft | `url\|\|project:<id>` |
| GitHub issue or PR | `item\|host/owner/repo\|<number>` |
| Jira | `ticket\|host\|KEY` |

The trail compares the blamed path with a PR's files only after a sha match, and shows a
match as an extra `api` proof with field `files` on that hop. A commit found by blame has
status `resolved`, its subject as title, and a URL built from the claiming PR's repository;
without a claiming PR `url` is null.

The `last_changed` proof is `kind: git`, `field: blame`, `locator`
`<sha>:<original path>#L<a>-L<b>`, the excerpt as `quote`, and one extra key `blob`: the
object id of that file at that commit.

## What a converter adds: `document["links"]`

```json
{"node": {"id": "item|github.com/o/r|472", "title": "…", "state": "merged",
          "url": "https://…", "updated_at": "2026-12-01T00:00:00Z"},
 "keys": ["url||https://github.com/o/r/pull/472"],
 "refs": [{"source": "item|github.com/o/r|472", "relation": "closes",
           "target": "item|github.com/o/r|470",
           "proof": {"kind": "api", "field": "closingIssuesReferences",
                     "locator": "https://…/pull/472", "quote": "", "truncated": false}}],
 "truncated": []}
```

`state`: `open`, `closed`, `merged`, `unknown`. Stored relations: `closes`, `merged_as`,
`contains_commit`, `changes_path`, `mentions`, `imports`, `links`, `references`. `would_close` is derived, never stored: a
`closes` whose source state is not `merged`.

Reference rules the converter must keep:

- A `/blob/<ref>/<path>` URL is a `file` key only when `<ref>` is a 40-hex sha; any other
  blob URL is a `url` key, because a branch name may hold `/` and cannot be split from the path.
- A `#N` directly after a file name (`cleanup.md #3`; spaces, `*`, `)`, a backtick or `}`
  may sit between them) is not an item reference. A newline between them still makes one.
- When GitHub fails a PR or project query that asks for the link fields (a GraphQL error or
  a timeout, not a rate limit or a missing organization), the query is sent again without
  `mergeCommit`, `closingIssuesReferences`, `commits` and `files`. Those names then appear in
  `links.truncated`, and a warning is logged.

## Persisted graph

Indexed nodes carry `doc`, `title`, `state`, `url`, `updated_at`, `aliases`, `truncated`
(the document's `links.truncated`, returned by `.node()`; it does not change `complete`);
targets that are not indexed carry nothing. Each proof also carries `doc`. `storage/links_meta.json`:
`{"schema": 1, "extractor": 1, "file_extractor": 4, "complete": true}`.

## Store API (`core/v2/links_store.py`)

```python
write_links(storage: Path, previous: Path | None, documents: list[dict],
            deletions: list[str], *, created: bool, reader: dict | None = None,
            directory: Path | None = None) -> None
LinksStore.open(storage: Path) -> LinksStore | None        # None: no links_meta.json
.complete -> bool
.node(node_id: str) -> dict | None                         # by id or alias
.aliases(node_id: str) -> set[str]
.out(node_id: str, relations: set[str] | None = None) -> list[Edge]
.into(node_id: str, relations: set[str] | None = None) -> list[Edge]
Edge = {"source": str, "relation": str, "target": str, "proofs": list[dict]}
```

- `write_links` runs **after** `persist(storage_context, …)`, which writes an old copy.
- Update loads the storage context with an empty `property_graph_store`, so a corrupt graph
  file cannot fail the vector update; `write_links` then marks links incomplete.
- A document without `links` makes the collection `complete: false`, as do an unreadable
  previous graph and another extractor version. `.complete` is also false on read when the
  stored extractor version differs, since an update with no changed documents writes nothing.
- `LinksStore.open` returns a shared, read-only object while the graph and meta files keep
  their inode, mtime and size (16 directories at most).
- A walk first unions `aliases` over all stores, then queries each store per alias. A
  `ticket` with empty namespace matches that key under any namespace; two nodes are
  `ambiguous`.

## Opening stores (`core/link_scope.py`, exported by `core/engine.py`)

```python
@contextmanager
def open_link_stores(names: Sequence[str], collections_path: str,
                     workspace: Path | None) -> Iterator[LinkScope]
LinkScope(stores: dict[str, LinksStore], code: dict[str, tuple[Path, CheckoutContext]],
          problems: dict[str, str])   # collection -> gap code
```

Managed collections are read from their leased generation directory, never the logical one.
A stale checkout becomes `index_behind_checkout` for that collection only; others still
answer.

`cli/links_wiring.py` is the one place that injects `read_blame` and `read_messages`. CLI,
MCP and both LSP servers call it; the servers receive `trail_for(uri: str, line: int) ->
dict | None`.

**The wiring never resolves scope.** It takes `names`, `collections_path` and `workspace`
as arguments. MCP passes `scope.selection.scope`, `scope.collections_path` and
`scope.selection.path.parent` from `resolve_request_scope`, never the server's directory.
CLI passes its `CliContext` values. LSP passes the backend's selection. With no selection,
CLI and LSP pass every collection in the store.

`trail_for`, `history_markdown(line=)` and `indexed.openGraph` take **one-based** lines; the
LSP handlers add 1 to `position.line`. The wiring finds a file's collection with
`resolve_checkout`, which still knows a stale checkout, so `_hover` must not return early.

A manifest that is not a JSON object makes its collection `unavailable`. With no
selection, CLI and LSP take `engine.link_collection_names` (every directory with a
`manifest.json`), not `status`, which drops unreadable ones.

## Commands in gaps (`core/link_remedies.py`)

Every command in a gap detail is a code span that parses against the CLI.

| Gap | Commands |
|---|---|
| `links_not_built`, `links_incomplete` | `indexed index create <type> --collection <name>` with the source options from the manifest; managed code: `index remove <name>`, then `create files --path <source> --checkout-index` |
| `history_disabled` | `indexed config set developer.history true`, `indexed index update <name>` |
| `not_managed` | `indexed index create files --collection <name>-code --path . --checkout-index` |
| `index_behind_checkout` | `indexed index update <name>` |

A workspace `.indexed` store adds `--local`. An unknown source type, or a value holding a
backtick or control character, gives `indexed index inspect <name>` instead. `create`
asks before it replaces an existing collection.

## Proof in text (`core/proof_text.py`)

CLI `trail` and `links` and the LSP hover show proof on every hop: the proof field (or,
in the hover, the quote of a text proof), then the source URL or `commit <sha>`. CLI also
prints the quote of any proof that has one. Quotes are one line, at most 120 characters,
escaped per surface. CLI labels an unmerged `closes` "would close", as `links` does.

## `indexed.trail/1`

```json
{"schema": "indexed.trail/1",
 "start": {"collection": "code", "path": "src/a.py", "line_start": 3, "line_end": 3,
           "head": "<40 hex>"},
 "nodes": {"<id>": {"id": "<id>", "kind": "item", "title": "…", "url": "…",
                    "state": "closed", "updated_at": "…", "status": "resolved"}},
 "hops": [{"from": "<id>", "relation": "closes", "to": "<id>", "proofs": [],
           "lines": [[3, 3]]}],
 "gaps": [{"at": "<id or null>", "code": "no_issue_recorded", "detail": "…",
           "collection": null}],
 "omitted": 0}
```

`path` is repository-relative; the blame adapter strips `source_path`. Hops keep the
recorded direction (`merged_as` runs PR to commit); list order is walk order. Hop 1 is
`from` the file node, relation `last_changed`. `status`: `resolved`, `unresolved`,
`ambiguous`. Gap codes, closed: `not_managed`, `history_disabled`, `uncommitted`,
`excluded`, `shallow`, `index_behind_checkout`, `no_pr_recorded`, `no_issue_recorded`,
`unresolved_target`, `ambiguous_target`, `links_not_built`, `links_incomplete`,
`truncated`, `unavailable`. A blame gap is reported only for lines
that got no range, even when the reader lists `shallow` for the whole call.

## `indexed.links/1`

```json
{"schema": "indexed.links/1", "center": "<id>", "nodes": {}, "truncated": false,
 "edges": [{"from": "<id>", "relation": "mentions", "to": "<id>", "proofs": []}],
 "gaps": []}
```

A walk may start at an unresolved or ambiguous node but never expands through one, so
`item||12` or a key-shaped word cannot join unrelated documents.

## Inputs

- A node: an id, a GitHub URL, `owner/repo#12` or a ticket key.
- A trail target: `path:line` (one-based, repository-root-relative) or a search reference.
  Stored chunk metadata is zero-based and `expand`'s locator already adds 1. A reference to
  a chunk without lines is an input error.
- A commit message has no repository of its own. Use that of the PR claiming the sha by
  `merged_as`; otherwise `repo=None` and `#12` stays unresolved. `contains_commit` is not
  enough: a fork's sync PR lists upstream commits.
  Never take `origin`: in a fork it would tie upstream's `#12` to the fork's.

## Collection overview

`indexed graph open` reads the same leased link stores as `links` and `trail`.
Its offline `indexed.overview/1` snapshot uses the links node map and edge shape
with a null center. Each node maps contributing collection names to reader types
in `collections`. Include connected nodes first, then isolated documents, up to
3,000 nodes and 12,000 edges. Report cuts in `truncated` and store problems in
`gaps`. Hiding unused nodes runs after all node and relation filters.

A walk accepts a node or a collection and relative file, with direction
`in`, `out` or `both`, depth 1–3 and a budget of 1–100 nodes including
the seed. MCP `links(overview=true)` takes no seed, direction or depth.
It defaults to 100 nodes. CLI overviews default to 3,000.

Each indexed node exposes its scoped `memberships` with collection, reader
type, relative path and group. Apply positive membership conditions to one
row, exclusions across all rows, and relation and kind filters before
traversal or truncation. Preserve the seed. Local viewer filters only
narrow the embedded selection. Retain only matching memberships, metadata
and proof contributors. Where copies overlap, proofs may list their owning
`collections` so offline filtering can remove evidence with its last owner.
Report capped source lists as per-collection `truncated` gaps independently
of the snapshot budget. Collection warnings carry the reader `type` when known
so offline filters can omit unrelated rebuild instructions. Keep warnings for
unreadable collections of unknown type unless excluded by name. File paths
and proof quotes can be private.

File nodes retain declarations with text proofs and one-based source
locators. File collections missing the current file extractor version stay
incomplete through partial updates. Rebuild them for full coverage.
