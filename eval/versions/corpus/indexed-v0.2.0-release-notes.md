---
title: Indexed v0.2.0 release notes
created: 2026-12-05
updated: 2026-12-05
type: entity
tags: [project, delivery]
sources:
  - "GitHub release LennardZuendorf/indexed v0.2.0, published 2026-12-05T22:39:49Z, stable, tag v0.2.0 — this page is the shipped body"
  - "repo LennardZuendorf/indexed tag v0.2.0"
confidence: high
---
# Indexed v0.2.0

## Highlights

A new identity, and two search fixes that change what you see.

The CLI, the README and the repository assets move to the v10 identity: the banner is plain white instead of a blue-to-cyan gradient, colours come from your terminal's own foreground, and the marks are the wordmark and the square logo — never both at once. The tagline is now "Context for coding agents."

Two claims are gone because they were not true: "zero cloud", which sat next to four cloud sources, and "40 files", which nobody had measured.

### A separator is not a chunk

Searching a code collection could return a comment rule — `# --- the floor itself ----` — as the top hit, above the documentation that answered the question. The chunker flushed a run of comments between two definitions as its own chunk, and a vector with no length term scores highly when the query's words are all it contains. Comments that introduce code are folded into the chunk they introduce, wordless rules are dropped, file headers stay.

On this repository's own source: 220 comment-only chunks became 53, with 163 folded and 4 dropped.

### A document's name no longer outranks its passages

Every collection carries a synthetic chunk whose text is the document's id. A query naming the file made that chunk a near-pure vector — 0.7676 against 0.4315 for the passage that actually explained the thing — so the file path was shown as the best excerpt and the answer sat below it. A name match is a real match and still ranks, but never where a passage should: hits are ordered so the document's own text leads, and when only the name matched, the card says "Matched by document name — no passage of this document contained the query" instead of printing a path.

Relevance numbers, document order, counts and the abstention verdict are unchanged.

### Re-chunking when the chunker changes

The chunker fix only reaches collections built afterwards, because the parsed-document cache carried no chunker version. `index update` now re-chunks when the chunker's rules change, so an upgrade reaches an existing store instead of requiring a rebuild.

## Other Changes

- The licence is stated once, as Sustainable Use, in `plugin.json` and `pyproject.toml`; `pyproject.toml` now embeds the licence text rather than deferring to a file. The terms did not change.
- New header and social images, rendered from the identity.

## Upgrading

Nothing to do. Existing collections are re-chunked by `index update`; no config changes, no migration, no new flags.

## Known issues

- Remote Git sources are not implemented. Git support is provenance, blame and recency re-ranking on local files.
- Install lifecycles exist for Claude Code, Codex and OpenCode. Droid, Hermes Agent and OpenClaw are untested.
- The rest of the search output redesign is not in this release: the top hit is still the same card as everything else, and there is no relevance meter ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).
- A document that matches only by name still clears the relevance floor, so a query naming a file answers with that file even when no passage matches.

[Full Changelog · `v0.1.1...v0.2.0`](https://github.com/LennardZuendorf/indexed/compare/v0.1.1...v0.2.0)

## See also

- [[entities/indexed]] — the project, its direction and its durable failure modes.
- [[entities/indexed-v0.1.1-release-notes]] — the previous release (the ONNX search path that ended the torch cold start).
