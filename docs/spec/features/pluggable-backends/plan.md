---
type: feature-plan
feature: pluggable-backends
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Pluggable backends — Plan

> **Waiting for "approve plan".** The code was built before this gate was confirmed.
> Treat it as unapproved work in progress.

**Parent:** [../../plan.md](../../plan.md) · **Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md)

## Units

Check for every unit: `uv run pytest -q`, `uv run ruff check`, `uv run ty check`.

| Unit | Work | State |
|---|---|---|
| pluggable-backends/1 | Extras and lockfile | built |
| pluggable-backends/2 | Config rules, errors, manifest fields, tests | built |
| pluggable-backends/3 | Opt-in checks, `openai` provider, `qdrant` and `pgvector` stores | built |
| pluggable-backends/4 | Wire create, update, search, remove, init | built |
| pluggable-backends/5 | Live checks: Qdrant server, Postgres with pgvector | passed |
| pluggable-backends/6 | Spec, `.env.example`, README | built |
| pluggable-backends/7 | Critical 1: rebuild with the recorded model and store, or refuse | built |
| pluggable-backends/8 | Critical 2: a repository's own files never count as remote opt-in | built |
| pluggable-backends/9 | Stop `OPENAI_ORG_ID`/`OPENAI_CUSTOM_HEADERS` reaching a custom endpoint | built (org and project; headers not re-checked) |
| pluggable-backends/10 | Shared redirect test: plant env vars and `.env`, assert the destination | built |
| pluggable-backends/11 | Stores: Milvus/Zilliz, Weaviate; Supabase through `pgvector`; Chroma dropped | built |
| pluggable-backends/12 | Providers: Bedrock, Ollama, Cohere, Voyage, Gemini, Azure, Mistral | built |
| pluggable-backends/13 | Review findings 3-5 and the five tests that assume only `simple` | partly built (findings 3-5 in code; tests not re-checked) |
| pluggable-backends/14 | Review, verify, specs, merge `main` | proposed |

## Open

- Deferred: LanceDB, Pinecone, OpenSearch, Elasticsearch, MongoDB, Redis.
- Left out: the LiteLLM library (use its proxy), Jina, Hugging Face auto-routing.
- Dropped: Chroma. Its dependencies had unfixed advisories.
- Tension with #7: Weaviate's integration returns scores that cannot be converted to
  cosine, so it needs its own query.
- Found on `main`, not part of this feature: the engine fails to import on Python 3.12
  (`core/collection_guard.py:117`).
- Unverified: a real remote provider (only a fake OpenAI-compatible server was used).

## Review findings

Findings 1 to 5 were read from code. Findings 1 to 5 are fixed in code (units 7, 8, 13);
the fixes are not yet re-verified by unit 14.

1. **Critical.** A checkout rebuild with no previous generation used the current config,
   not the recorded model and store (`cli/knowledge/commands/_checkout_index.py`).
   Fixed: the rebuild passes the existing collection.
2. **Critical.** A repository's `./.indexed/config.toml` or `./.env` counted as opt-in.
   Fixed: `config/trust.py` filters repository dotenvs (`config/store.py`).
3. `eval` did not pin provider or store (`eval/runtime_config.py`). Fixed.
4. `config set` accepted a URL that holds a password (`config/commands/set.py`). Fixed.
5. Validation errors echoed the rejected key (`core/v2/config_models.py`). Fixed:
   `hide_input_in_errors` on the embedding and storage models.

The design claim "never silently sends content somewhere else" now depends on units 13
and 14 passing.

FastEmbed was dropped: its LlamaIndex integration needs Python below 3.13.
