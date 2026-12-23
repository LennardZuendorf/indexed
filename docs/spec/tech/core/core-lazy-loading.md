---
type: tech
updated: 2026-12-23
applies: "src/indexed/core/**"
---

# Lazy loading

Nothing imports an embedding library at module level. `core/v2/embedding/local.py` imports
`llama_index.embeddings.huggingface` (torch and sentence-transformers) inside
`build_embed_model`, and only when the ONNX export cannot be used. The same rule covers
LlamaIndex imports across `core/v2`, which keeps `indexed --help` fast.
