---
type: feature-tech
feature: knowledge-graph
sibling: product.md
parent: ../../tech.md
updated: 2026-12-31
---

# Feature: Knowledge Graph — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
**Contracts:** [design.md](design.md)


## Approaches

| Way | Trade-off |
|---|---|
| LlamaIndex `SimplePropertyGraphStore` per collection (**chosen**, owner prefers native) | No new dependency; loads whole graph; needs the wrapper below |
| SQLite file per collection | Fastest, loads nothing; our own store outside LlamaIndex |
| Server graph stores (Neo4j, Nebula, TiDB, FalkorDB) | Break local-first |
| One global graph | Drifts from collections; can leak across scopes |

Vector search is unchanged. Links come from our own readers: `ImplicitPathExtractor` only
reads node relationships, and LLM extractors are ruled out.

## Link model

A source states a **reference**; it is never rewritten when its target appears.

```python
NodeKey(kind, namespace, id)     # ("item", "github.com/o/r", "472")
Reference(source: NodeKey, relation, target: NodeKey, proof: Proof)
Proof(kind, field, locator, quote, truncated)   # kind: api | git | text
```

`relation`: `closes`, `merged_as`, `contains_commit`, `changes_path`, `mentions`, `imports`, `links` and `references`.
Each node also registers every key it answers to (**aliases**), so resolution is one join.

| `kind` | `namespace` | `id` | Written in text as |
|---|---|---|---|
| `item` (issue or PR) | `host/owner/repo` | number | `#12`, `owner/repo#12`, GitHub URL |
| `commit` | empty | 40-hex sha | commit URL (bare hex is not extracted) |
| `file` | `host/owner/repo` | path | blob URL with a 40-hex sha ref (unresolved until stage 2); other blob URLs are `url` |
| `ticket` | tracker host or empty | `ABC-123` | key, `/browse/ABC-123` URL |
| `slack_message` | `ws.slack.com/CHANNEL` | `1700000000.000200` | permalink, `<url\|label>` |
| `url` | empty | normalised URL | any other link |

- A `ticket` with an empty namespace matches that key on any tracker in scope; two
  matches are `ambiguous`. A `#12` with no repository never resolves.
- A `#N` directly after a file name (`cleanup.md #3`) is not a reference; `}` closes a
  Jira `{{a.md}}` the same way.
- Ticket shape also matches `UTF-8`. Such a token stays an unresolved reference and is
  listed with its quote; it is never presented as a link.
- Slack needs no new model: the #479 connector calls the same extractor per message and
  registers one alias per message `ts` in a thread document, so a reply permalink
  resolves to its thread. `thread_ts` in a permalink is kept in the quote.

Text extraction skips fenced code, inline code and HTML comments, as GitHub does. It
reads the **raw source body**, never chunks. Files sources read Markdown and HTML files
raw and every other format as its parsed parts; source code adds many key-shaped tokens.

Whether lines indented four or more spaces are code depends on the source:

| Source | Indented lines |
|---|---|
| GitHub, Notion, Outline, Markdown files | code, not read |
| Confluence (text taken from its storage HTML) | code, not read |
| Commit messages, Jira (wiki and ADF text), other non-HTML files | read as prose |

Where they are read, only the indented block changes: it opens no fence or HTML block,
and inline code inside one paragraph of it stays hidden. HTML files have no such rule.

In a Markdown link or `<a href>`, only the **target URL** counts; the link text is not
scanned. Dependency-update PRs here write `#472` as link text to another repository
(PR 170), which a text scan would wrongly tie to our #472.

## Does parsing keep link URLs? (checked 2026-12-24 at 2f09ac7)

`ParsingModule(max_tokens=512)` over Markdown keeps inline, reference-style, autolink,
bare, table-cell, list-item and relative URLs. It **drops** image URLs, the URL of a link
inside a heading, and `<a href>`. Pinned by a test in `knowledge-graph/1`. Jira and
Confluence converters drop hrefs before parsing; the link pass keeps an `http(s)` target
as a bare URL in the text it scans, so it is recorded, while chunks stay unchanged.

## Hops: proof, gaps, errors, tests

Tests use a temporary git repository and the mocked GitHub wire.

### 1. Code line to commit (`last_changed`)

- **Proof:** `git blame` at the pinned HEAD: commit, original path and line, blob.
- **Missing:** uncommitted, untracked, excluded or ignored line; shallow boundary; index
  behind HEAD; unmanaged collection; history not enabled.
- **Wrong:** it is the last change, not the reason. A reformat or move takes the blame;
  a user's `blame.ignoreRevsFile` shifts it. The relation is never "introduced by".
- **Test:** two commits plus a reformat, a dirty line, a shallow clone, an excluded file:
  exact sha, or no sha and the named gap.

### 2. Commit to PR (`merged_as`, `contains_commit`)

- **Proof:** full sha equals the PR's `mergeCommit.oid`, or is in its `commits` list.
- **Missing:** direct push; PR not indexed or filtered; rebase merge (only the last commit
  matches); more than 100 PR commits; local commit amended or not pushed.
- **Wrong:** `merged_as` proves delivery, not authorship: in this repository #495 was
  stacked, so its lines lead to #494. An open PR may list a commit another PR merged;
  both are returned under their own relation, `merged_as` first.
- **Also:** when the blamed path is in the PR's files (`changes_path`), the hop says so.
- **Test:** squash, merge commit, rebase, stacked, unmerged and unindexed cases; a
  `(#12)` subject with no API record stays `mentions`.

### 3. PR to issue (`closes`)

- **Proof:** `closingIssuesReferences`, which covers keywords and manual links.
- **Missing:** no keyword or link (most PRs here); base is not the default branch; more
  than 50; issue not indexed or out of scope; open-only collection.
- **Wrong:** the author can close the wrong issue, and a PR with mixed work hands its
  issue to unrelated lines. The claim is "this PR closes it", not "this line exists for
  it". An unmerged PR reads "would close".
- **Test:** closing, cross-repository, truncated, unmerged; a link removed upstream is
  gone after update.

### 3b. PR or commit message to issue (`mentions`)

- **Proof:** the quoted sentence and its URL or commit. Commit messages are read from git
  when the trail runs; PR and issue text is stored.
- **Missing:** nobody wrote the number; written only inside code.
- **Wrong:** "unlike #12" is also a mention. Listed after `closes`, labelled, never chained.
- **Test:** quote matches source bytes; code, comments and `owner/repo#` forms.

### Any recorded reference (ticket key, Slack permalink)

- **Proof:** the quoted token and its message or document URL.
- **Missing:** target not indexed, or its connector does not exist yet: `unresolved`.
- **Wrong:** a key shared by two trackers (`ambiguous`); a key-shaped word (`UTF-8`).
- **Test:** stored before the target exists, resolves after indexing a stand-in target
  with the same alias, unchanged.

### Always

A resolved target may be deleted upstream: GitHub reports no deletions, so each node shows
its indexed update time. A trail shows at most 5 commits, ordered by lines covered, and
says how many it omitted.

## Storage

`<collection>/storage/property_graph_store.json`, written and read with the store's own
`persist` and `from_persist_path`, plus `storage/links_meta.json` (schema version,
extractor version, `complete`).

| Graph part | Holds |
|---|---|
| `EntityNode` named `kind\|namespace\|id` | properties: `doc`, `url`, `title`, `state`, `updated_at`, `aliases` |
| `Relation` labelled with the relation | properties: `proofs`, a list of `{doc, kind, field, locator, quote, truncated}` |

Three behaviours of 0.14.26 shape the wrapper `core/v2/links_store.py`:

| Store behaviour | Wrapper rule |
|---|---|
| One relation per source, label and target | Append to `proofs`; never upsert a second relation blind |
| `delete()` matches any property; `delete_triplet` removes both end nodes; `delete_relation` leaves a dangling triplet | Never delete: **rebuild** a new store from the kept proofs |
| `get_triplets` scans everything | Build one adjacency map per load, cached (below) |

- The parsed store is cached per storage directory, keyed on inode, mtime and size of the
  graph and meta files; at most 16 entries, thread-safe, damage never cached. Leases and
  freshness checks stay per request.
- Converters add a `links` object to each document; see design.md.
- Ingestion writes it for **every document read**, because the chunk hash that skips
  re-embedding would otherwise skip link-only changes. LlamaIndex's storage context
  already carries the old graph file into staging, so `write_links` overwrites it after
  `persist`; `links_meta.json` is ours and must be written too.
- `complete` is set by create, and kept by update only from a complete graph with the same
  extractor version.

Measured on synthetic graphs (2026-12-24): 3,000 nodes and 12,000 relations load in
0.06 s, 2.4 MB; 10,000 and 40,000 in 0.3 s, 8 MB. Importing `llama_index.core` adds about
1 s to a cold CLI call. If graphs outgrow this, a `PropertyGraphStore` subclass over
SQLite replaces the file without re-reading sources.

## Query and view

- `limit` counts nodes, the start included; each level admits edges as `closes`, `merged_as`,
  `mentions`, `contains_commit`, `changes_path`, `imports`, `links`, `references`, so a long file list cannot hide the others.
- `neighbourhood(node, depth=1, relations=None, limit=100)` returns
  `indexed.links/1` (design.md); depth 1 to 3. Natural
  language questions go through `search` first, then this.
- The walk is breadth first over the adjacency maps of the collections in scope, in both
  directions by default. Callers may select only incoming or outgoing edges. In all modes, every edge keeps its direction, so incoming ones answer "where is this
  mentioned".
- Every node in a `links` or `trail` payload carries an `id` that `links` accepts as input,
  from CLI and MCP. That serves the later step-by-step walk from a search result without a
  change to the graph; starting from a search reference is left to that stage.
- View: one HTML file with a bundled MIT graph library (Cytoscape.js), data embedded as
  escaped JSON, no remote URL, parallel edges kept, unresolved nodes marked.
  `save_networkx_graph` is not used: CDN scripts, one edge per pair, no proof.

## LSP

- **Hover** appends "This line" to the existing card: commit, PR, issues, mentions, each a
  link with its proof (field or short quote, then source URL or commit), or the named gap. It shows even when the index has no text hit. Unmanaged file or
  `developer.history` off: hover is byte-identical to today. No new capability.
- The section says "line N of the saved file"; blame already withholds lines that differ
  from `HEAD`. A stale index shows the `index_behind_checkout` gap, not an empty hover.
- With a language provider configured, `lsp/semantic.py` serves instead. It appends the
  section to the provider's hover, also when that is null, and skips it when the open
  buffer differs from disk. If the provider's hover fails, the section is still shown; with
  no section, or on cancel or a changed checkout, the error stands. In semantic mode a changed `HEAD` asks for a server restart
  before any hover, so the stale gap does not show there.
- Titles and quotes are untrusted: escaped in Markdown; only `http(s)` links.
- **Open graph** is a code action running `indexed.openGraph`: writes the HTML to the
  cache directory and calls `window/showDocument` with `external: true`. Advertised only
  when the client declares `window.showDocument`; merged with delegated code actions.
  `showDocument` is a server request: both servers keep pending ids, consume the reply
  silently and fall back to `window/showMessage` with the path.
- No code lens: it would run blame for every symbol on open.

## Reuse of #494 and #495

`BlameRange` and the hardened reader `connectors/git_history.read_blame` give hop 1, so
exclusion, ignore and redaction rules apply unchanged. It runs live on the requested lines
and needs `developer.history` and a managed checkout collection. The history companion's
100-commit window and `_attach_issues` (same search hits only) are not the trail's source.
`NavigationEdge` stays for language relations; a `Reference` carries proof, it does not.

## Paths

| Path | Holds |
|---|---|
| `protocols/links.py` | `NodeKey`, `Proof`, `Reference`, `indexed.trail/1` types |
| `utils/links.py` | `extract_references` (pure, stdlib) |
| `core/v2/links_store.py` | wrapper: merge, rebuild, adjacency |
| `core/trail.py` | resolution and the walk; blame reader injected |
| `connectors/github/links.py` | PR fields to keys and references |
| `cli/knowledge/commands/{trail,links}.py`, `mcp/tools.py` | `index trail`, `index links`, MCP tools |
| `lsp/history.py`, `lsp/server.py` | hover section, open-graph action |

`core/engine.py` is already over the size limit; only a facade export is added there.

## Risks

- An 8% closing-keyword rate here (21 of 266 merged PRs) means `closes` alone rarely
  reaches an issue; 82 of 266 mention one (counted by REST, 2026-12-24; manual links unseen).
- A `mentions` edge means "the text writes it". It can mean another repository's number:
  10 of a 7409-edge snapshot graph were false, so about 99% is the upper bound on the
  precision of resolved mentions.
- Link labels in `.docx`, `.pptx`, `.pdf` headings and in `.mdx` and `.rst` markup are not
  told apart from prose, so a label of a link elsewhere can read as a mention.
- `owner/repo#N` in a source other than GitHub assumes github.com. It resolves only if that
  repository is indexed, and is wrong if GHE and github.com hold the same name.
- Confluence readers fetch one comment batch, so later comments add no links.
- New nested PR connections raise GraphQL cost; caps are reported as `truncated`.
- A failed link-field query is retried without those fields (`mergeCommit`,
  `closingIssuesReferences`, `commits`, `files`), so those hops are listed as `truncated`
  rather than read as empty. A permission error on those fields is retried the same way:
  it only logs a warning and marks the pull request `truncated`; indexing does not fail.
- `include_pull_requests` is off by default; without it hop 2 is always a gap.

## Ticket resolution

Index ticket spellings by key when opening the store. A bare key can resolve
to documents on multiple trackers. Include referenced endpoints for walks
but count only documents and aliases as claimants.

## File declarations

The parser reads import syntax in all installed Tree-sitter grammars.
Resolve Python package paths, JS and TS relative paths, Java source roots,
Go package paths under a literal root go.mod, Rust modules and C/C++ includes.
Record unresolved named imports as module endpoints in the referring collections.
Use the language family as the module namespace. Retain the source gap,
including ambiguity for multi-file Go packages. A relative path alone never
creates an external package. Recheck go.mod alongside setuptools source roots.

Use the shared import registry for grammar aliases and text directives.
Keep search chunks unchanged. Use lexer-confirmed tokens for script and
namespace imports, and parse embedded JS and TS with the existing grammars.
Constrain literal paths to the collection inventory. Use one JVM index
across Java, Kotlin, Scala and Groovy. Only script loads resolve to files
for C# and F# because namespace imports can span multiple files.
See [language coverage](../../../knowledge-graph.md#which-imports-appear).

The parser also records links in Markdown and HTML, and
explicit file paths in comments and prose. The file converter carries these
declarations independently of embedded chunks. Each staged graph rebuilds
file edges from the complete inventory so unchanged sources can gain or
lose targets. Keep each distinct line proof. A change to declarations alone
must trigger an update. A relative import can reach an indexed package at
the collection root. Record package-only imports against the initializer
without inferring a submodule from an imported attribute. Resolve complete
path tokens and locate multiline proofs at the destination.

A pending local destination may resolve through the leased checkout of a
sibling collection with the same repository, worktree, root and head.
Keep that join in the request scope, searchable in both directions. Never
execute indexed modules or load a link target during a query.
