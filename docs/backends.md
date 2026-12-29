# Remote embeddings and other vector stores (opt-in)

By default embedding, storage and search run on your machine; remote sources are still
fetched over the network. These choices are extras:

```bash
uv tool install "indexed-sh[openai,qdrant]"   # only the ones you need
# stores: qdrant, pgvector, milvus, weaviate
# providers: openai, ollama, cohere, voyage, gemini, azure, mistral, bedrock
```

```toml
[core.v2.embedding]
provider = "openai"                       # any OpenAI-compatible endpoint
model_name = "text-embedding-3-small"
# base_url = "http://localhost:11434/v1"  # Ollama, LiteLLM, vLLM, LM Studio

[core.v2.storage]
vector_store = "qdrant"                   # or "simple" (default), see the table
# url = "http://localhost:6333"
```

| `vector_store` | `url` | Secret |
|---|---|---|
| `qdrant` | server; unset runs inside the collection | `INDEXED_QDRANT_API_KEY` |
| `milvus` | Milvus or Zilliz Cloud; unset runs Milvus Lite (not on Windows) | `INDEXED_MILVUS_TOKEN` |
| `weaviate` | required, `http(s)://host:8080`; gRPC on 50051, or add `?grpc_port=N` | `INDEXED_WEAVIATE_API_KEY` |
| `pgvector` | required, `postgresql://user@host:5432/db` | `INDEXED_PGVECTOR_PASSWORD` |

Supabase is Postgres with pgvector: use `vector_store = "pgvector"` with the
project's session-pooler connection string without its password, such as
`postgresql://postgres.<ref>@aws-0-<region>.pooler.supabase.com:5432/postgres`,
and put the password in `INDEXED_PGVECTOR_PASSWORD`.

Each provider has an extra of the same name. Set `provider` and `model_name`, plus
the settings below. A key in `INDEXED_EMBEDDING_API_KEY` replaces the provider's own.

| `provider` | Settings | Key | Sends to |
|---|---|---|---|
| `openai` | `base_url` (optional) | `OPENAI_API_KEY` | api.openai.com or `base_url` |
| `ollama` | `base_url` (optional) | `INDEXED_EMBEDDING_API_KEY` (optional; `OLLAMA_API_KEY` is never sent) | `http://localhost:11434` or `base_url` |
| `cohere` | `base_url` (optional) | `COHERE_API_KEY` or `CO_API_KEY` | api.cohere.com or `base_url` |
| `voyage` | none | `VOYAGE_API_KEY` | api.voyageai.com, or ai.mongodb.com for `al-` keys |
| `gemini` | `project` and `location` for Vertex AI (optional) | `GEMINI_API_KEY` or `GOOGLE_API_KEY`; Vertex uses Google application default credentials | Google |
| `azure` | `base_url`, `deployment`, `api_version` | `AZURE_OPENAI_API_KEY` (Azure hosts only) | `base_url` |
| `mistral` | none | `MISTRAL_API_KEY` | api.mistral.ai |
| `bedrock` | `region` | AWS credentials: `AWS_*` variables, `~/.aws` or the machine's role | `bedrock-runtime.<region>.amazonaws.com` |

- **LiteLLM.** Run its proxy and use `provider = "openai"` with its `base_url`.
- **Bedrock.** Cohere models embed only the first 2048 characters of each text.
- **Voyage** also downloads the model's tokenizer from huggingface.co.

Put these settings in `~/.indexed/config.toml` (or `INDEXED__*` variables). Keys
go in the environment or `~/.indexed/.env`, never in `config.toml`:
the provider keys above (a provider's own key is sent only to that provider),
`INDEXED_EMBEDDING_API_KEY` and the store secrets in the table.

A repository's own `./.indexed/config.toml`, `./.indexed/.env` and `./.env` cannot
opt in. Indexed refuses remote settings there, and ignores remote keys, proxy and
TLS variables from those dotenv files.

- **What leaves your machine.** A remote provider receives document text and
  queries. A remote store receives vectors and opaque ids, not text or paths
  (vectors can still reveal something about the text). Indexed warns with the host.
- **A collection keeps what built it.** A remote one works only while your config
  names the same provider or store URL. Changing the model means rebuilding.
- **Limits.** `min_relevance` is calibrated on the default model; try
  `--min-relevance 0` with another. Git-checkout indexes cannot use a store server.
