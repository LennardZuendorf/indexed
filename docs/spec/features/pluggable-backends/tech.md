---
type: feature-tech
feature: pluggable-backends
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Pluggable backends — Design

> **Unapproved work in progress.** Code for this design is on the branch.

**Parent:** [../../tech.md](../../tech.md) · **Requirements:** [product.md](product.md) · **Plan:** [plan.md](plan.md)
## Context

- **Serves:** `docs/spec/tech/core/core-vector-search.md`, issues #66 and #7.
- **Constrained-by:** local-first default unchanged; lazy imports; secrets in env/`.env`
  only; `ConfigService` is the only config path; the manifest records what built it.

## Scope

Providers: `local` (on this machine); `openai` (any OpenAI-compatible
endpoint), `ollama`, `cohere`, `voyage`, `gemini`, `azure`, `mistral`, `bedrock`.
Stores: `simple` (default), `qdrant` (embedded or server), `pgvector` (Supabase uses it),
`milvus`, `weaviate`.
Dropped: Chroma (dependencies had unfixed advisories).
Deferred: native Ollama/LiteLLM, Hugging Face auto-routing, LanceDB, Pinecone,
OpenSearch, Elasticsearch, MongoDB, Redis.

## Design

- **Config.** `[core.v2.embedding] provider, model_name, base_url` and
  `[core.v2.storage] vector_store, url`. A key or password in TOML is an error, and so
  is a store URL that carries one. `OPENAI_API_KEY` goes only to api.openai.com; a custom
  `base_url` gets `INDEXED_EMBEDDING_API_KEY` or nothing. Store keys come from the
  environment or `.env`, e.g. `INDEXED_QDRANT_API_KEY`, `INDEXED_PGVECTOR_PASSWORD`.
- **Trust.** Repository files (`./.indexed/config.toml`, `./.indexed/.env`, `./.env`)
  never supply a remote destination or a remote backend's keys. Only `~/.indexed/.env`
  and the process environment do (`config/trust.py`). A cloned repo cannot redirect
  content or receive keys.
- **Manifest.** `engine.embedding.baseUrl` and `engine.store {url, name}`, written only
  when used, so default manifests do not change.
- **Opt-in.** A collection always uses its recorded model and store. A remote one runs
  only when the current config names the same provider/store and URL. Anything else is
  an error, as is a vector of the wrong dimension or a store that lost vectors.
- **Rebuilds.** A checkout rebuild reuses the collection's recorded model and store, so
  the current config cannot move an existing index.
- **Store role.** The local `default__vector_store.json` stays the source of truth. An
  external store is the search index: it gets UUIDs derived from node ids and vectors,
  never text, paths or metadata. Each build publishes a new remote collection/table and
  drops the old one after the local swap. Chunks, BM25 and `expand` stay local.
- **Visibility.** A warning names the host before content goes to a non-loopback one.
- **Limits.** Checkout-managed collections refuse remote stores (several generations
  would share one). The shared search worker skips non-default backends.
- **Extension.** A provider is one entry in `embedding/providers.py`; a store is one
  entry in `backends.py`, using LlamaIndex's integration.
- **Packaging.** Optional extras `openai`, `ollama`, `cohere`, `voyage`, `gemini`,
  `azure`, `mistral`, `bedrock`, `qdrant`, `pgvector`, `milvus`, `weaviate`.
