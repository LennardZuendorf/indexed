---
type: feature-tech
feature: git-history
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Git History — Architecture

A new `git` connector behind the existing `BaseConnector` seam: one commit is one
document, so the v2 engine's create, upsert, delete and swap apply unchanged but for one
hash input.

**Requirements:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

Reused, not rebuilt: the v2 create, upsert, delete and swap paths, result references and
`expand`, `utils/provenance.build_locator`, and `utils/git_meta`'s environment scrubbing.

## Files

```
connectors/git/{connector,schema}.py        # source type, selection, from_manifest
connectors/git/history_reader.py            # git subprocess, selection, state.json
connectors/git/git_document_converter.py    # commit -> chunks, bounds
utils/references.py                         # reference extraction, reusable by #148
utils/git_meta.py                           # share env scrubbing, availability check
utils/freshness.py                          # git-collection verdict
core/v2/ingestion.py                        # hash an optional document fingerprint
connectors/registry.py, protocols/models.py # register type "git"
cli/…, cli/composition.py                   # `index create git`, config
mcp/formatting.py, protocols/results.py     # revision fields
```

## Selection and reading

- `reader` block: `type: "git"`, `basePath`, `repository`, `refs` (full names, or `HEAD`),
  `floorDate`, `maxCommits`, `includeDiffs`, limits, `excludePatterns`.
- `repository` is `host/owner/name` from `origin` with userinfo, query and port dropped;
  without a remote it is the worktree path.
- Create: the newest `maxCommits` of `rev-list <refs>`, filtered by `--since` on committer
  date. The oldest selected date is stored as `floorDate`.
- Update: every commit of the recorded refs not older than `floorDate`. The count bounds
  only the first run, so history accumulates and never slides out. Filtering is done in
  Python (`rev-list --since` stops early on skewed clocks).
- Every call: argument list, `--end-of-options` before refs, `--no-ext-diff
  --no-textconv`, `-c core.fsmonitor=false`, scrubbed `GIT_*`, C locale, a timeout.
  Commits stream in batches; `git_meta`'s 5 s search-time timeout does not apply.

## Document shape

`id` = full sha; identity is `(repository, id)`. `modifiedTime` = committer date. `url` =
commit permalink for a recognised forge (github.com, `*.ghe.com`, gitlab.com) when a
remote-tracking ref contains the commit, else empty.

| Chunk | Text | Metadata |
|---|---|---|
| 0 | subject, body, author, date, changed paths | the link record below |
| 1..n | `path` + hunk header + patch window | `commit`, `repository`, `diff_path`, `old_path`, `headings: [path, hunk]`, `hitUrl` |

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
    diff_omitted: list[str]            # limit|binary|excluded|merge|shallow|disabled
```

- `kind`: `number` (`#12`), `repo_number` (`o/r#12`), `ticket` (`ABC-123`), `url`,
  `commit` (a sha in "reverts"/"cherry picked from"). `field`: `subject` or `body`.
  `closes` is set only for an explicit closing keyword. Tickets are candidates: `UTF-8`
  matches and stays unresolved in #148.
- Diff chunks set no `file_path`, `start_line` or `end_line`, so
  `utils/provenance.build_locator` yields a `headings` locator, never a current-file span.

## Bounds

| Limit | Default |
|---|---|
| commits at create | 1000 |
| changed paths per commit | 1000 |
| diff chunks per file / per commit | 2 / 20 (512 tokens each) |

Diff chunks are cut by hunk with an explicit window, not by the parser, so no parser
failure can lift a bound. Skipped: binary, merges (first-parent paths only), shallow
boundaries (no paths either), `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`,
`id_ed25519*`, and `excludePatterns`.

## Update

`state.json`: indexed tips, commit ids, boundary ids, converter version, the last run's
partial and retained counts. It is written from the snapshot the reader used.

- New = selected − indexed, plus former boundaries that now have parents, plus
  everything when the converter version changed.
- Deletions = indexed − selected. In a shallow repository, delete only commits whose
  object is present and unreachable; keep absent ones and count them as retained.
- Any failed Git call or unresolved ref raises before the engine swaps anything.

<!-- merge -->
- `_document_hash` covers chunk text only, so a metadata-only change (new link pattern,
  unshallowed parents) would be skipped. It additionally mixes in an optional
  `fingerprint` key on the converted document; documents without it hash as today.
<!-- /merge -->

## Results and navigation

- A hit of a `git` collection adds `revision: {repository, commit, path?, old_path?,
  available, reason?}`. Additive, so `indexed.search/1` stays. `url` comes from `hitUrl`
  (GitHub: `/commit/<sha>#diff-<sha256(path)>`).
- `available` is checked at search time with `cat-file -e` per returned commit.
  Reasons: `commit-not-found`, `repository-missing`, `git-unavailable`.
- Files-only options (`changed_since`, rerank, blame) keep reporting
  `not-a-files-collection`.
- Freshness: `fresh` when the recorded refs still point at the indexed tips, `stale` when
  they moved, `unknown` with the existing reason codes otherwise.

## Risks

- Diff chunks can crowd current-file hits out of an unscoped search. Measured in
  `git-history/2` before release.
- Nested metadata must survive the docstore and vector store round trip; test it first.
- History holds secrets that were later removed. File-name exclusion does not catch a
  secret pasted into code or a message.
