---
type: tech
updated: 2026-12-27
applies: "src/indexed/config/**"
---

# Config Schema

```toml
[_meta]
schema_version = "1"

[general]
log_level = "INFO"

[workspace]
mode = "global"  # or "local"; stored in the global config
[developer]
history = false           # Git history search over files checkouts
semantic_history = false  # also vector search over blamed lines

[core.v2.embedding]
model_name = "sentence-transformers/all-MiniLM-L6-v2"
batch_size = 32

[core.v2.search]
max_docs = 10
max_chunks = 30
include_matched_chunks = true
score_threshold = 0.0        # minimum cosine similarity; 0 disables it
# Abstention floor (#397): hits below this unified relevance (0-1) are dropped.
# 0 disables it. The default is measured on a real corpus.
min_relevance = 0.45
git_provenance = false        # query-time only: last-touching commit per result file
git_line_blame = false        # the commit that last touched each chunk's lines
git_rerank = false            # re-rank by recency + churn (+ author, if set)
git_rerank_recency_weight = 0.10
git_rerank_churn_weight = 0.05
# git_rerank_author = "lennard@zuendorf.me"   # name/email substring; unset = off
git_rerank_author_weight = 0.05

[mcp]
log_level = "INFO"
json_logs = false
transport = "stdio"
host = "127.0.0.1"
port = 8000
# Opt-in freshness for localFiles collections while the server runs.
watch_enabled = false
watch_debounce_seconds = 2.0        # quiet period before one update runs
watch_poll_interval_seconds = 2.0   # seconds between scans of the source tree
# Opt-in remote refresh (off on Windows). Both keys come only from the global
# config.toml and the pre-`.env` environment: a repository cannot turn them on.
refresh_enabled = false
refresh_interval = "1h"             # "30m", "6h", "1d"; at least 5m

[watch]
debounce_seconds = 2.0     # quiet period before one update runs
poll_interval_seconds = 2.0  # seconds between scans of the watched tree
```
