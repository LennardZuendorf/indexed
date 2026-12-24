---
type: feature-tech
feature: git-history
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Git History — Architecture

A new `git` connector behind the existing `BaseConnector` seam: one commit is one
document, so the v2 engine's create, upsert, delete and swap apply, with two additions
(a document fingerprint and a state hook).

**Requirements:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

Reused, not rebuilt: the v2 create, upsert, delete and swap paths, result references,
`utils/provenance.build_locator`, `parsing`'s token counter and `utils/git_meta`'s
environment scrubbing.

## Files

```
connectors/git/{connector,schema}.py       # source type, selection, from_manifest
connectors/git/history_reader.py           # git plumbing, selection, state.json
connectors/git/git_document_converter.py   # commit -> bounded chunks
utils/references.py                        # reference extraction, reusable by #148
utils/{git_meta,provenance,freshness}.py   # availability and links, embed text, verdict
core/v2/ingestion.py                       # fingerprint, state staged before the swap
core/v2/retrieval.py                       # per-hit revision
core/{engine,expand}.py, core/v2/services/ # coverage, freshness, expand
protocols/{connectors,models,results}.py, connectors/registry.py
cli/… (create, update, inspect, search_render), cli/composition.py, mcp/formatting.py
eval/connector_suite.py                    # every registered source needs judged cases
```

## Selection and reading

- `reader` block: `type: "git"`, `basePath`, `repository`, `refs` (full names, or `HEAD`),
  `since`, `maxCommits`, `includeDiffs`, limits, `excludePatterns`.
- `repository` is `host/owner/name` from `origin` with userinfo, query and port dropped;
  without a remote it is the worktree path.
- Create: `rev-list` over the refs, the `--since` filter applied in Python on committer date
  (`rev-list --since` stops early on skewed clocks), newest `maxCommits` kept. Recorded as `cut`:
  the parents of kept commits that the count left out, and every ref tip it left out.
- Update: a commit is new when it is reachable from the recorded refs, not from a `cut`
  commit, not already indexed and passes `since`. Selection is by ancestry, never by a
  derived date, so merged branches arrive and a bad clock cannot pull in all history.
- If no `cut` commit is reachable any more (history rewritten below the window), or the
  first run was cut short by shallowness and the repository is now deeper, the create
  selection is run again and added to what is indexed.
- Plumbing only: `rev-list`, `cat-file`, `diff-tree`, `for-each-ref`. Argument lists,
  `--end-of-options` before refs, `--no-ext-diff --no-textconv`, explicit `-M` and
  prefixes, `-c core.fsmonitor=false -c log.showSignature=false`, scrubbed `GIT_*`, C
  locale, a timeout; `git_meta`'s 5 s search-time timeout does not apply to reading.
- No network: `GIT_ALLOW_PROTOCOL=` (empty, blocks every transport on old and new Git),
  `GIT_NO_LAZY_FETCH=1`, `GIT_NO_REPLACE_OBJECTS=1`. A missing object is reported as
  `missing`: no patch, rename detection off for that commit, and no paths if trees are
  absent too.

## Document shape

`id` = full sha; identity is `(repository, id)`. `modifiedTime` = committer date. `url` is
empty on disk; links are made at search time.

| Chunks | Text | Metadata |
|---|---|---|
| 0 | short and full sha, author and email, date, parents, subject, `diff partial: …` line | the link record below |
| message | body | `commit`, `repository` |
| paths | changed paths, at most 20 chunks | `commit`, `repository` |
| diff | `path`, `@@ function context @@`, patch window | `commit`, `repository`, `diff_path`, `old_path`, `old_lines`, `new_lines`, `headings: [path, context]` |

Every chunk also carries `subject`, `author` and `authored_at`, so any hit can name its
commit without a second lookup.

Every chunk is at most 200 tokens, below the embedding model's 256, counted with the
parsing package's token counter. Windows are cut explicitly, so no parser failure can
lift the bound. Line ranges are never in chunk text. The embedding text drops the leading
path and `@@` lines (`utils/provenance.embedding_text`).

```python
# protocols: what #148 reads from chunk 0 metadata
class CommitLinks(TypedDict):
    repository: str
    commit: str
    parents: list[str]
    author_name: str
    author_email: str
    authored_at: str
    committed_at: str
    changed_paths: list[ChangedPath]   # {path, status: A|M|D|R|C|T, old_path?}
    paths_truncated: bool
    references: list[Reference]        # {kind, value, text, field, closes}
    diff_omitted: list[Omission]       # {reason, path?}
```

- `kind`: `number` (`#12`), `repo_number` (`o/r#12`), `ticket` (`ABC-123`), `url`,
  `commit` (a sha in "reverts"/"cherry picked from"). `field`: `subject` or `body`.
  `closes` is set only for an explicit closing keyword. Tickets are candidates: `UTF-8`
  matches and stays unresolved in #148.
- Omission reasons: `limit`, `binary`, `excluded`, `merge`, `shallow`, `missing`,
  `disabled`.
- Diff chunks set no `file_path`, `start_line` or `end_line`, so `build_locator` yields a
  `headings` locator, never a current-file span.

## Bounds

| Limit | Default |
|---|---|
| commits at create | 1000 |
| changed paths per commit (metadata) | 1000 |
| searchable path chunks per commit | 20 |
| diff chunks per file / per commit | 4 / 40 |

Paths left out of the searchable text are stated on chunk 0 (`paths partial: …`) and as a
`limit` omission.

Skipped: binary, merges (first-parent paths only), shallow boundaries (no paths either),
and `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*` and
`excludePatterns`. Patterns match the basename at any depth, on both old and new path.

Exclusion follows renames: every path an excluded file was renamed or copied to, over the
whole reachable history and not only the indexed window, is excluded in every commit. The
set is kept in `state.json`; when it grows, commits touching those paths are re-read.

## Update and state

`state.json`: indexed ids with their parents, tips, `cut`, shallow boundaries, converter
version and the last run's added, removed, retained and partial counts.

<!-- merge -->
- A connector may implement `stage_state(dir)` (`ConnectorRun` gains it as an optional
  field). The engine calls it on the staging directory before the swap, so state and index
  change together. `post_run`, which runs after the swap, stays as it is for files. On a
  run with no documents and no deletions there is no swap: the engine calls `stage_state`
  on the live directory and the connector replaces `state.json` atomically.
- `_document_hash` covers chunk text only. It additionally mixes in an optional
  `fingerprint` on the converted document; documents without one hash as today.
<!-- /merge -->

- `fingerprint` = hash of all chunk metadata and the converter version.
- Re-read: new commits, former shallow boundaries that now have parents, and everything
  when the converter version changed. A commit whose object is gone (retained) is never
  re-read; it keeps its chunks, is counted as retained and does not fail the update.
- Deletions, complete repository: indexed commits not reachable from the recorded refs.
  Shallow repository: none; unreachable ones are counted as retained. A cut-off commit
  cannot be told from a rewritten one there.
- Any other failed Git call or an unresolved ref raises before the engine swaps anything.
- `inspect` and the `index update` summary read the counts through `core/engine.py`.

## Results and navigation

- A hit of a `git` collection adds `revision: {repository, commit, subject, author,
  authored_at, path?, old_path?, old_lines?, new_lines?, diff_omitted?, available?,
  reason?}`. Additive, so `indexed.search/1` stays. It is built in
  `core/v2/retrieval.py`; `mcp/formatting.py` stays a pure function and passes it on.
- `subject` is passed as the document title, so the label is never a hunk header.
- Every Git call at search time runs with the same no-network environment as reading.
- At search time, per returned commit: `cat-file -e` for `available` (reasons
  `commit-not-found`, `repository-missing`, `git-unavailable`) and, for a recognised forge
  (github.com, `*.ghe.com`, gitlab.com) with the commit on a remote-tracking ref, the hit
  `url` (GitHub: `/commit/<sha>#diff-<sha256(path)>`).
- `expand` returns the same `revision`.
- `changed_since` and rerank report `not-a-files-collection`; blame and provenance are
  silently absent, as for other non-files collections.
- Freshness: its own summary over several tips. `fresh` when the recorded refs still point
  at the indexed tips, `stale` when one moved, `unknown` with a reason code otherwise.

## Risks

- Diff chunks can crowd current-file hits out of an unscoped search. Measured in
  `git-history/2` before release.
- Nested metadata must survive the docstore and vector store round trip; tested first.
- History holds secrets that were later removed. Name-based exclusion misses a secret
  pasted into code or a message, a copy of an excluded file, and a rename changed so much
  that Git records a delete and an add.
