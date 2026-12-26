---
type: tech
updated: 2026-12-24
applies: "src/indexed/core/**"
---

# Opt-in backends: remote embeddings and vector stores (#66, #7)

The default is unchanged: local embeddings, the `simple` store, no network, no new
imports. Optional extras add the rest.

- **Select.** `[core.v2.embedding] provider` and `[core.v2.storage] vector_store`, each
  with an optional URL. Stores: `simple`, `qdrant`, `pgvector` (Supabase uses it),
  `milvus`, `weaviate`. Providers: `local` (on this machine), and `openai`
  (any OpenAI-compatible endpoint), `ollama`, `cohere`, `voyage`, `gemini`, `azure`,
  `mistral`, `bedrock` (remote). Config affects new collections only.
- **Dropped.** Chroma: its dependencies had unfixed advisories.
- **Recorded.** The manifest holds provider, model, dimension, `baseUrl`, `vectorStore`
  and `engine.store`. A collection always uses these.
- **Opt-in** (`core/v2/egress.py`). A remote provider or store server is used only while
  the current config names the same one. A wrong dimension or a store missing vectors
  is an error, never a partial or re-embedded answer.
- **Trust** (`config/trust.py`). A repository's `./.indexed/config.toml`, `./.indexed/.env`
  and `./.env` never supply a remote destination or a remote backend's keys. Keys come
  from the environment or `~/.indexed/.env`. TOML keys are rejected, and `OPENAI_API_KEY`
  goes to api.openai.com only.
- **Explicit clients.** Each endpoint and key is passed to its SDK explicitly, and the
  OpenAI client drops `OPENAI_ORG_ID`/project settings (`core/v2/embedding/providers.py`).
- **The local collection is the source of truth** (`core/v2/backends.py`). A store is
  its search index and receives UUIDs and vectors only. Each build publishes a new
  remote collection and drops the replaced one after the local swap.
- **Checkout rebuilds** pass the existing collection, so the recorded model and store
  are reused (`cli/knowledge/commands/_checkout_index.py`).
- **Not supported:** a store server under checkout-managed collections, or the shared
  search worker for non-default backends. Git history search needs local embeddings.
- **Add one:** a builder in `core/v2/embedding/providers.py` or a `Backend` in
  `backends.py`, plus its name in `config_models.py` and an extra in `pyproject.toml`.
