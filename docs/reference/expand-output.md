# Expand a hit into context (`indexed.expand/1`)

A search hit is a pointer. `indexed.search/1` names the matched chunk and gives
you a `ref` token for it; `expand` turns that token into the match plus its
bounded neighbours — enough code or prose to check the claim, never the whole
document.

Both surfaces call one facade function and emit one payload:

```bash
indexed index expand "<ref>" --before 1 --after 1 --json
```

```python
expand(reference="<ref>", before=1, after=1)   # MCP tool
```

The CLI prints the payload verbatim under `--json`; the MCP tool returns the
same dict. There is no second query and no second shape.

## The reference you store

Search hits and targeted `supporting_passages` use the same reference format.
A supporting passage reopens its own stored chunk and carries the same checkout
generation as the lead. If a refresh has published a replacement in the
meantime, it follows the [stale reference contract](#stale-references-are-an-explicit-outcome).

`indexed.ref/1` is an opaque, URL-safe token carried on every search hit:

```text
iref1.<base64url-no-padding(utf-8(
    {"v": 1, "c": <collection>, "d": <document id>, "n": <chunk index>, "h": <16 hex>}
))>
```

| Field | Meaning |
|---|---|
| `v` | Reference format version. Decoding rejects any other value. |
| `c` | The collection the hit came from. |
| `d` | The document id inside that collection — the same `document.id` search emits. |
| `n` | The chunk's 0-based position in the document's ordered chunk list. |
| `h` | `sha256(raw chunk text).hexdigest()[:16]`, taken over the stored chunk text before any display-only `# <path>` prefix is stripped. |

Two rules make it safe to store:

- **It is opaque.** Do not parse it. A document id may contain `/`, spaces or
  non-ASCII; decode only through the library, and pass the token back unchanged.
- **The digest is the freshness proof.** `n` alone is a position, and a
  position is not an identity: re-chunking a file moves the text under it.
  `h` says *this is the text you saw*. Expand hashes the chunk it read and
  refuses the reference when the two disagree.

A hit carries `chunk` (the number) beside `ref` for display only; the token is
the value to persist.

## Example payload

Captured from a real run against a three-collection project scope
(`expand-code`, `expand-wiki`, `expand-issues`), expanding the top hit of

```bash
indexed index search "how does retry budget exhaustion surface" --json
```

The token is shortened here; a real one is about 109 characters.
`document.refreshed_at` was added after the capture; its value is illustrative.

```json
{
  "schema": "indexed.expand/1",
  "reference": {
    "collection": "expand-wiki",
    "document_id": "retry-policy.md",
    "chunk": 2,
    "digest": "973d46cda41ebee6"
  },
  "document": {
    "collection": "expand-wiki",
    "source_type": "localFiles",
    "id": "retry-policy.md",
    "path": "/corpus/expand-live/wiki/retry-policy.md",
    "document_label": "The budget",
    "label_source": "heading",
    "chunk_count": 5,
    "refreshed_at": "2026-12-01T10:00:00+00:00"
  },
  "anchor": {
    "chunk": 2,
    "digest": "973d46cda41ebee6",
    "returned": true
  },
  "window": {
    "first_chunk": 1,
    "last_chunk": 3,
    "returned_chunks": 3,
    "requested_before": 1,
    "requested_after": 1,
    "chunks_omitted": 0
  },
  "limits": {
    "max_chunks": 9,
    "max_chars": 12000
  },
  "truncated": {
    "chunks": false,
    "chars": false
  },
  "chunks": [
    {
      "chunk": 1,
      "role": "before",
      "locator": {
        "kind": "headings",
        "headings": ["Retry policy"],
        "path": "/corpus/expand-live/wiki/retry-policy.md"
      },
      "text": "Retry policy\nEvery outbound call runs under one retry budget."
    },
    {
      "chunk": 2,
      "role": "match",
      "locator": {
        "kind": "headings",
        "headings": ["Retry policy", "The budget"],
        "path": "/corpus/expand-live/wiki/retry-policy.md"
      },
      "text": "Retry policy > The budget\nThe budget is the sum of the exponential backoff delays, capped at ten seconds per delay. A request that exhausts it fails with a named error rather than retrying forever."
    },
    {
      "chunk": 3,
      "role": "after",
      "locator": {
        "kind": "headings",
        "headings": ["Retry policy", "Why a budget"],
        "path": "/corpus/expand-live/wiki/retry-policy.md"
      },
      "text": "Retry policy > Why a budget\nAn unbounded retry loop hides a broken dependency behind latency. A budget turns that silence into one clear failure the caller can act on."
    }
  ]
}
```

## Top level

| Key | Type | Meaning |
|---|---|---|
| `schema` | string | Always `indexed.expand/1`. Branch on it. |
| `reference` | object | The decoded token: `collection`, `document_id`, `chunk`, `digest`. Echoed so a caller can log what it asked for. |
| `document` | object | The document, named exactly as `indexed.search/1` names it (`collection`, `source_type`, `id`, `path`/`url`, `document_label`, `label_source`) plus `chunk_count`, the document's total chunks, and `refreshed_at`, the collection manifest's `updatedTime` unchanged (omitted when it states no parseable time). |
| `anchor` | object | `chunk`, `digest` and `returned`. `returned` is always `true`: a refused anchor is an error, never a payload with `returned: false`. |
| `window` | object | What the window actually covers: `first_chunk`, `last_chunk`, `returned_chunks`, the clamped `requested_before`/`requested_after`, and `chunks_omitted` — chunks inside the request that a cap kept out. |
| `limits` | object | The caps in force for this call: `max_chunks`, `max_chars`. Always stated, never implicit. |
| `truncated` | object | `chunks: true` when `max_chunks` cut the window; `chars: true` when `max_chars` cut it. Both false means the request was answered whole. |
| `chunks` | object[] | The returned chunks in document order. |

## Chunk object

| Key | Type | Meaning |
|---|---|---|
| `chunk` | int | 0-based position in the document. |
| `role` | string | `match` for the anchored chunk, `before`/`after` for neighbours. Added context is never passed off as evidence. |
| `locator` | object | Same locator shape and kinds as a search hit (`line_span`, `page`, `headings`, `document`). |
| `text` | string | The stored chunk text, display-normalised the same way a search hit is (the exact leading `# <path>` prefix is removed; control characters and ANSI escapes are stripped by the human view only). |

## Bounds — it cannot return the whole document

| Knob | Default | Allowed | Overshoot |
|---|---|---|---|
| `before` | 1 | 0–5 | clamped to 5 |
| `after` | 1 | 0–5 | clamped to 5 |
| `max_chunks` | 9 | 1–25 | clamped to 25 |
| `max_chars` | 12000 | 1–50000 | clamped to 50000 |

The caps are deliberately independent of the document: a caller cannot ask for
the whole file through this surface. The window grows **nearest-first** — the
anchor, then `+1`, `-1`, `+2`, `-2` — so a chunk cap trims the far ends and
keeps the context closest to the match. A character cap stops the growth at the
first chunk that does not fit (it never skips a chunk and resumes, so the
returned window stays contiguous) and may shorten the anchor itself; the anchor
is always returned, and `truncated.chars` says when it was cut.

Clamped values are reported, not rejected: `window.requested_before` echoes what
the window actually honoured, so a caller can tell "asked for 1000, got 5".

## Stale references are an explicit outcome

`expand` refuses a reference it cannot prove still describes the same text. It
never returns "whatever chunk sits at that offset now".

| `reason` | When |
|---|---|
| `collection-missing` | The collection directory or its manifest is gone (deleted, renamed, or moved to recovery). |
| `collection-unusable` | The collection exists but its engine version cannot be opened. |
| `document-missing` | The collection answered, but no longer holds `document_id`. |
| `chunk-missing` | The document has fewer chunks than `n`; the anchored position no longer exists. |
| `chunk-changed` | The chunk at `n` exists but its text no longer hashes to `h` — the document was re-chunked or edited and re-indexed. |

The error names the collection and the reference, and says the remedy:

```console
$ indexed index expand "iref1...." --json
{
  "error": "expand: reference iref1.... is stale for collection 'docs-demo' (chunk-changed: the text at this chunk changed since the reference was issued); re-run the search and use a fresh reference",
  "type": "StaleReferenceError"
}
$ echo $?
1
```

The MCP tool returns the same `{error, type}` envelope without an exit code.
A caller should branch on `type == "StaleReferenceError"` and re-run the search;
`reason` is the machine-readable cause. An invalid token (wrong prefix, bad
base64, bad digest shape) is `InvalidReferenceError` instead — malformed input
is not a stale reference.

A deleted collection is never an empty success: exit `1` and a named error on
the CLI, an error envelope on MCP.

## What this surface is not

- Not a file reader. Whole documents, pages and files are out of scope; use
  `document.path` / `document.url` when you genuinely need the source.
- Not graph traversal. Following a reference to related symbols, issues or
  commits is what the MCP `navigate`, `trail`, `links` and history tools do; `expand` only reads
  the one document's own chunks.
- Not a refresh trigger. Expand reads the store as it is; it never re-indexes.
