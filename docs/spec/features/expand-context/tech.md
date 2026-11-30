---
type: feature-tech
feature: expand-context
sibling: product.md
parent: ../../tech.md
updated: 2026-11-30
---

# Feature: Expand Context — Tech

**Sibling:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#219](https://github.com/LennardZuendorf/indexed/issues/219).

## Where the pieces live

| Layer | Module | Responsibility |
|---|---|---|
| contract (leaf) | `src/indexed/protocols/reference.py` | the reference token: encode, decode, chunk digest. Stdlib only. |
| contract (leaf) | `src/indexed/protocols/results.py` | `EXPAND_SCHEMA = "indexed.expand/1"`, `Hit.ref`/`Hit.chunk`, `ExpandPayload` |
| core (engine-neutral) | `src/indexed/core/expand.py` | window selection, caps, stale checks, payload builder, `DocumentWindow` |
| core (facade) | `src/indexed/core/engine.py` | routed `expand(...)`: resolve one collection, dispatch by on-disk version |
| core v1 | `src/indexed/core/v1/engine/services/expand_service.py` | read one document's chunks from `documents/` via the index mapping |
| core v2 | `src/indexed/core/v2/services/expand_service.py` | read one document's chunks from the docstore via `get_ref_doc_info` |
| presentation | `src/indexed/cli/knowledge/commands/expand.py`, `src/indexed/mcp/tools.py` | one facade call, print or return the payload |

Import rule obeyed: the app layer talks only to `indexed.core.engine`
(`scripts/check_imports.py`), and `core/v2` never imports `core/v1`.

## The reference (`indexed.ref/1`)

An opaque token, safe in a shell and in a stored file:

```
iref1.<base64url-nopad(utf-8({"v":1,"c":<collection>,"d":<document id>,
                              "n":<chunk index>,"h":<16 hex>}))>
```

- `n` is the engine's `chunkNumber` — the chunk's position in the document's
  ordered chunk list. It is 0-based in both engines and stable across re-index
  *only while the chunking of that document is unchanged*.
- `h` is `sha256(chunk_text.encode("utf-8")).hexdigest()[:16]`, computed over the
  **raw stored chunk text** (`indexedData`), before the payload's display-only
  `# <path>` prefix strip. Search and expand hash the same string.
- `v` is the reference format version. Decoding rejects anything else; unknown
  keys are ignored so a future additive field cannot break an old reader.

The token is deliberately opaque: it carries a document id that may contain
`/`, spaces or non-ASCII, and a readable form would need escaping that callers
would get wrong. The expand payload echoes the decoded fields.

## Why the digest, not a generation counter

Neither engine records a generation or revision at index time. Adding one means
writing a new field into every v1 manifest and every v2 docstore on the next
index — a persistence change in two engines for a read-only feature, and a field
that old collections do not have.

The chunk digest answers the question the contract actually asks — *is the text
at this anchor still the text the caller saw?* — with no persistence change:

| Situation | Digest |
|---|---|
| collection re-indexed, chunk text unchanged at `n` | matches → the reference still resolves |
| re-indexed, chunk text changed at `n` (or re-chunked, so `n` now holds other text) | differs → `chunk-changed` |
| `n` beyond the new chunk count | absent → `chunk-missing` |
| document no longer in the collection | absent → `document-missing` |
| collection renamed or deleted | unresolvable → `collection-missing` |

A false positive needs a re-index whose new chunk `n` hashes identically to the
old one — i.e. the same text — in which case the anchor is still correct.

## Caps

| Constant | Value | Meaning |
|---|---|---|
| `DEFAULT_BEFORE` / `DEFAULT_AFTER` | 1 / 1 | neighbouring chunks each side by default |
| `MAX_SPAN` | 5 | a request may ask at most five chunks each side |
| `DEFAULT_MAX_CHUNKS` / `MAX_CHUNKS_LIMIT` | 9 / 25 | chunks returned per call, anchor included |
| `DEFAULT_MAX_CHARS` / `MAX_CHARS_LIMIT` | 12000 / 50000 | characters of chunk text per call |

Requests are clamped to these values; the payload reports what was actually
used (`limits`) and whether it cut anything (`truncated`, `window.chunks_omitted`).
The anchor is always returned. Window growth is nearest-first, alternating
after/before, so a cap trims the far ends rather than one side.

## The payload

```json
{
  "schema": "indexed.expand/1",
  "reference": {"collection": "...", "document_id": "...", "chunk": 3, "digest": "..."},
  "document": {"collection": "...", "source_type": "...", "id": "...", "path": "...",
               "url": "...", "document_label": "...", "label_source": "...",
               "chunk_count": 12},
  "anchor": {"chunk": 3, "digest": "...", "returned": true},
  "window": {"first_chunk": 2, "last_chunk": 4, "returned_chunks": 3,
             "requested_before": 1, "requested_after": 1, "chunks_omitted": 0},
  "limits": {"max_chunks": 9, "max_chars": 12000},
  "truncated": {"chunks": false, "chars": false},
  "chunks": [{"chunk": 2, "role": "before", "locator": {"kind": "headings", "headings": ["…"]}, "text": "…"}]
}
```

- `document_label`/`label_source`/`path`/`url` come from
  `indexed.core.result_identity`, the projection `indexed.search/1` and the CLI
  already share (#109) — expand cannot invent a different name for a document
  than the search that led here.
- `locator` comes from `indexed.utils.provenance.build_locator`, the same
  normaliser the search payload uses.
- Neighbour text uses `strip_context_prefix`, the same display normalisation as
  `Hit.text`; the digest is computed on the raw text before it.

## Errors

Two new `CoreError` subclasses in `src/indexed/core/errors.py`:

| Class | Fields | When |
|---|---|---|
| `InvalidReferenceError` | `reference`, `detail` | the token is not an `iref1.` token, is not base64url, is not the expected JSON, or its fields fail validation |
| `StaleReferenceError` | `reason`, `collection`, `reference`, `document_id`, `chunk` | `collection-missing`, `collection-unusable`, `document-missing`, `chunk-missing`, `chunk-changed` |

`reason` is a closed set; the message names the collection and the reference
(`expand: reference <token> is stale for collection '<name>': <reason detail>`).
The CLI prints `{"error": <message>, "type": <class>}` and exits 1 under
`--json`; the MCP tool returns the same envelope. Neither ever returns a
success payload for a stale reference.

## Honest limits

- v2 has no stored full-document blob and no byte offsets; a window is a set of
  adjacent *chunks*, which is what both engines can answer identically.
- Prose and PDF chunks carry no line numbers (`plaintext_parser` stores only
  `file_path`; Docling stores `headings`/`page`), so the neighbour locator is
  only as precise as the parser was. `build_locator` already degrades to
  `document` rather than inventing a range.
