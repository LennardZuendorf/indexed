---
type: tech
updated: 2026-11-29
applies: ["src/indexed/mcp/**", src/indexed/protocols/results.py, src/indexed/core/result_identity.py, src/indexed/cli/knowledge/commands/search_render.py]
---

# Search result contract (`indexed.search/1`)

**Source of truth for every machine consumer:** `indexed search --json` and the MCP
tools `search` / `search_collection`. One typed contract
(`src/indexed/protocols/results.py`), one builder
(`indexed.mcp.formatting.build_search_payload`), so the two surfaces cannot drift into
lookalikes (issues #108/#109). Downstream consumers — the eval harness (#204), the
`index-use` skill text (#222) — branch on `schema`, never on the presence of a key. The
LSP server (#241) reads the engine's results directly and reuses only this contract's
locator vocabulary (`indexed.utils.provenance`), so it cannot drift into a third
provenance shape.

```json
{
  "schema": "indexed.search/1",
  "query": "how is relevance unified",
  "counts": {"documents": 1, "hits": 1},
  "collections": ["indexed-src", "notes-v2"],
  "collection_errors": [{"collection": "jira", "error": "…"}],
  "sources": [
    {"collection": "indexed-src", "source_type": "localFiles", "status": "ok",
     "documents": 42, "hits": 3},
    {"collection": "jira", "status": "missing",
     "error": "Workspace definition '/repo/indexed.toml' selects collection 'jira', which is not in the store at '…'."}
  ],
  "documents": [
    {
      "collection": "indexed-src",
      "source_type": "localFiles",
      "id": "src/indexed/utils/relevance.py",
      "path": "/repo/src/indexed/utils/relevance.py",
      "url": "https://…",
      "score_kind": "l2_squared",
      "hits": [
        {
          "relevance": 0.625,
          "score": 0.75,
          "locator": {"kind": "line_span", "start_line": 18, "end_line": 19},
          "text": "HIGHER_IS_BETTER = frozenset({\"cosine\", \"rerank\"})"
        }
      ]
    }
  ]
}
```

Rules the shape encodes — each one exists because the old flat payload got it wrong:

- **Every document states its identity in human terms, auditable.** `document_label`
  is the best available name — the best hit's deepest heading, else the first
  non-empty line of the document text (Markdown heading/emphasis markers
  stripped), else the `path`/`url` basename, else `id` — and `label_source`
  records which input won (`title`/`heading`/`text`/`path`/`id`). A raw
  `source_id` is a store key: it names nothing and opens nothing. Both keys are
  additive; `id` is never removed or renamed.
- **One projection, both surfaces.** `indexed.core.result_identity` (framework
  neutral — no Rich, typer or fastmcp) is the only place that decides a label, a
  preview or URL resolution. The MCP builder (`indexed.mcp.formatting`) and the
  CLI renderer (`search_render`) both import it, so the human card and the
  machine payload cannot drift into lookalike rules. A document's raw `path` is a
  naming hint only; the payload's `path` stays the locator-derived field.
- **A relative document URL is resolved only against a real base.** The reader's
  projected base URL (`baseUrl`, else `graphqlUrl`, else `host`, via
  `core.source_metadata`) must be http(s); then the url is joined onto it —
  including a root-relative reference such as `/browse/ABC-1`. A malformed base
  is not a base, and URL parsing never raises on one. Otherwise the url is
  emitted unchanged — visibly relative, never a fabricated absolute link.
  Absolute URLs, `file://` urls and local paths pass through intact.
- **Untrusted names never reach the terminal raw.** Labels and previews come from
  indexed content: ANSI/control characters are stripped in the projection, and
  every value that enters a Rich *markup* string is escaped. Percent-decoding
  happens *before* the final control strip, so a `%1b` in a url cannot smuggle an
  escape sequence past it. Card rows render through a literal `Text` sink, so
  escaping there would print backslashes.
- **The `--simple-output` alias and `--json` emit the same payload.** New fields
  are additive only; existing keys keep their names, types and meaning, so a
  consumer that predates #109 keeps working unchanged.
