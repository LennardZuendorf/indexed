---
title: Indexed v0.1.0 — release body
created: 2026-12-02
updated: 2026-12-04
type: note
tags: [indexed, release, marketing]
sources: ["repo LennardZuendorf/indexed tag v0.1.0", "gh release list -R LennardZuendorf/indexed → v0.1.0, Pre-release, 2026-12-02T20:15:52Z (checked 2026-12-04)"]
confidence: high
---
# Indexed v0.1.0 — release body

**One local knowledge base per project, and one answer across sources.** `0.1.0` is the release where the two things indexed promised start being true: collections live in one shared store that any checkout can select from, and a single search returns issues, wiki pages and code together — with citations you can follow to the exact chunk.

```bash
uv tool install indexed-sh        # or: pip install indexed-sh
indexed index create files --collection code --path .
```

## Shared project workspace

Collections now live in **one global store** (`~/.indexed`), and each repository selects what it searches from a committed `indexed.toml`:

```toml
version = 1
[collections]
use = ["code", "docs", "issues"]
```

Clone a repo, run `indexed install`, and its searches work — no re-indexing per checkout, and worktrees share the same collections.

- `indexed storage migrate` moves existing project collections into the shared store, with `--verify=structural` (name and size) or `--verify=hash` (streaming content hash, refuses same-size mismatches). Every step is journalled and rolls back.
- A committed `indexed.toml` is a **declaration, not a lock**: creating a collection it names works even when the store doesn't have it yet. Malformed files stay fatal.

## One search across issues, wiki and code

- **Merged ranking.** Dense + BM25 fusion produces **one** cross-source rank order over the whole scope. It is now the default, chosen from a measurement, not a preference: `0.955` MRR at a **161 ms** median against `0.955` at 2,489 ms for the old rerank path — same quality, 14× faster, and with no unanswerable leak where reranking had one.
- **Hits are named, not numbered.** Results carry `document_label` and `label_source` (title, heading, matched text, path) plus a path or URL — not a UUID. The projection is shared by CLI and MCP, so both name a hit identically, and it no longer raises on a malformed URL or lets percent-escapes reach your terminal.
- **Honest outcomes.** A search distinguishes three cases: matched, partially failed (a broken collection is named in `collection_errors` while the healthy ones still answer) and refused. When nothing clears the relevance floor the payload says so instead of returning the nearest wrong answer.
- **Follow the evidence.** Every hit carries an `indexed.ref/1` token. `indexed expand <ref>` returns that chunk with bounded context around it — and **refuses** the reference if the anchored text changed since it was issued, rather than silently returning a different chunk.

## Agents

- **Per-request scope for MCP.** A long-lived server resolves each request to *that client's* repository roots, so two agents on one store never see each other's collections. Ambiguous or missing scope is refused, not guessed.
- **Install lifecycles** for **Claude Code**, **Codex** and **OpenCode**: MCP registration, skills and hooks, idempotent, with `--dry-run`.
- MCP `search` takes a per-call `min_relevance`; resources are enveloped so a failure is reported rather than crashing the call; issue threads paginate past 100 comments.

## Upgrade notes

Three behaviour changes worth knowing before you upgrade:

1. **Hybrid is the default ranking.** Override per call with `--rerank` or pin it in config if you need the old path.
2. **Searches abstain.** Results below `min_relevance` (default `0.45`, measured on a real three-source corpus) are filtered, and the payload reports the floor and what it removed. Set it to `0` for the previous unfiltered behaviour.
3. **Python 3.11.5–3.14.** `3.15` cannot resolve today because `onnxruntime` publishes no `cp315` wheel; the requirement now states the real range instead of "3.11+".

## Numbers behind it

The retrieval claims are measured, not asserted: a held-out golden set of 27 cases across recorded GitHub issues, a Markdown wiki and source code — including nine exact-identifier cases and five deliberately unanswerable ones — with the baseline and the variants published in the repo (`docs/spec/eval/`). The corpus is byte-locked; the loader fails on drift.

## Known limitations

- **Remote Git sources are not here.** Git awareness is provenance, blame and recency rerank on local files; there is no git connector yet (M3).
- **Three installers of six.** Droid, Hermes Agent and OpenClaw are unverified.
- **v1 is still supported**, unchanged in this release apart from no longer embedding the source path into chunk vectors. There is no deprecation date.

55 commits since `0.0.11`, and the first release where a new user's first search spans more than one source.

## See also
- [[entities/indexed]] — the project page this release body belongs to.
- [[entities/indexed-v0.1.1-release-notes]] — the follow-up release, cut the next day.
- [[concepts/dogfood-scope]] — the three-source scope the shared-store claims were proved on.
