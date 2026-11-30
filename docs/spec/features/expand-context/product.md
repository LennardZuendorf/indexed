---
type: feature-product
feature: expand-context
sibling: tech.md
parent: ../../product.md
updated: 2026-11-30
---

# Feature: Expand Context — Product

A hit is a pointer, not an answer. `indexed search` says *this chunk matched, and
here is the reference to it*; `indexed expand` turns that reference into the
smallest honest window of neighbouring evidence — enough to understand the code
or the decision around the match, never the whole document.

**Issue:** [#219](https://github.com/LennardZuendorf/indexed/issues/219) ·
**Milestone:** M2 Merged Project Search · **Plan:** [plan.md](plan.md) ·
**Architecture:** [tech.md](tech.md).

## The problem

Today a caller can find a hit and read its own chunk. It cannot ask *what is
immediately above and below this*, which is what makes a citation checkable:
a function body without its call site, or a decision paragraph without the
constraint stated above it, is evidence with the meaning cut off.

The obvious shortcut — "give me the file" — is the wrong answer twice over: it
is unbounded (a caller can ask a 300 KB file), and it hands back text that was
never indexed, so the caller cannot tell which part the search actually matched.

## The contract a caller can rely on

1. **A hit carries a reference it can store.** Every hit in `indexed.search/1`
   gains `ref`, an opaque token naming the collection, the document and the
   exact chunk, plus a digest of that chunk's text.
2. **Expanding is bounded in both directions.** A request names `before` and
   `after`; a hard cap on chunks and on characters bounds the answer anyway. The
   payload states the caps in force and whether they cut anything. A caller
   cannot ask for the whole document through this surface.
3. **The match stays distinguishable from the context.** Each returned chunk
   carries `role: "match"` for the anchored chunk and `"before"`/`"after"` for
   the neighbours, so added context is never passed off as evidence.
4. **A stale reference is an explicit outcome.** If the collection was deleted
   or renamed, the document vanished, the anchored chunk moved, or its text
   changed, `expand` refuses with a named reason. It never returns "whatever
   chunk sits at that offset now" — that silent substitution is the failure this
   feature exists to prevent.
5. **CLI and MCP cannot drift.** One facade call, one payload builder, one
   schema id (`indexed.expand/1`). The CLI prints it verbatim under `--json`;
   the MCP `expand` tool returns the same dict.

## Acceptance

- A reference taken from a real search expands to a window that honours
  `before`/`after` and the caps, on a real fixture.
- Re-indexing so the anchored chunk's text changes makes the old reference fail
  with a stale error that names the collection and the reference.
- A deleted collection produces a named error, never an empty success.
- One reference through the CLI and through the MCP tool yields identical
  payloads modulo formatting.
- The same reference format and stale contract are documented in
  `docs/reference/expand-output.md`, because callers will store it.

## Non-goals

- Graph traversal across documents or symbols — that is M4 and it links *from*
  a reference, not through this surface.
- Returning whole files, pages or documents.
- Refreshing or re-indexing a collection on read.
