---
type: hub
updated: 2026-12-24
---

# Tech

High-level architecture summary: cross-cutting concerns plus one spec per `src/indexed/` subpackage. Product decisions (what/why) are in [product.md](product.md).

## Components

- [App](tech/app/README.md): `cli/`, `mcp/`, `lsp/`. CLI architecture, storage-mode, Rich UI, logging, MCP and LSP servers, search result contract.
- [Core](tech/core/README.md): `core/`. Engine, embedding, vector search, persistence, git awareness, freshness, performance.
- [Config](tech/config/README.md): `config/`. Config resolution, `.env` hierarchy, storage layout, schema versioning.
- [Connectors](tech/connectors/README.md): `connectors/`. Connector protocol, implemented connectors, change tracking.
- [Parsing](tech/parsing/README.md): `parsing/`. ParsingModule, Docling, tree-sitter, token window.
- `utils/` (logging, retry, batching, provenance) is a thin shared foundation with no spec of its own. `protocols/` (typed contracts, the leaf) is covered by [Protocols subpackage](tech/protocols-subpackage.md) and the core and connectors specs.

## Architecture

- [Architecture overview](tech/architecture-overview.md)
- [Tech stack](tech/tech-stack.md)
- [Package structure](tech/package-structure.md)
- [Data flow](tech/data-flow.md): indexing and search pipelines.

## Shared search runtime

- On macOS and Linux, CLI, MCP and LSP share a local worker by default. `indexed init`
  prepares the model and starts warming it asynchronously. `--skip-model` skips both.
  MCP and LSP startup and eligible searches can start the worker from a cached ONNX
  snapshot. The worker runs offline and stays up across clients. There is no login service.
- A private Unix socket serves one user, home, Python executable, collection store and
  model cache. The worker holds one model. A search with a changed model or snapshot
  replaces the worker. Failed warm-up delays retries for that generation by 60 seconds.
- Callers resolve scope and pass readable file descriptors. The worker verifies the
  files and serializes dense and hybrid searches. Requests cover up to 40 collections
  and messages up to 16 MiB. Git features, reranking, unsupported environments,
  oversized requests and unavailable workers use the caller's normal search path.
- `indexed runtime status --json` reports readiness, PID and search count.
  `indexed runtime stop` stops the worker until the next eligible invocation.
  Set `enabled = false` under `[runtime]` or `INDEXED__RUNTIME__ENABLED=false`
  to disable sharing. Stop an existing worker separately.

## Rules

- [Architectural rules](tech/architectural-rules.md): hard constraints across all code; the notes below refine it.
- [Dependency direction](tech/dependency-direction.md) and [Import-graph CI](tech/import-graph-ci.md).
- [Core facade and composition root](tech/core-facade-composition-root.md)
- [Error handling](tech/error-handling.md) and [HTTP retry policy](tech/http-retry-policy.md).
- [All tech notes](tech/README.md): structural rules, file size limits, config registration, protocols.

## Testing, CI and release

- [Testing strategy](tech/testing-strategy.md) and [System tests in CI](tech/system-tests-ci.md).
- [CI benchmarking](tech/ci-benchmarking/README.md): the same-job A/B gate and refresh lane.
- [Retrieval evaluation gate](tech/retrieval-eval-gate/README.md)
- [Size-gate CI](tech/size-gate-ci.md) and [Spec-root CI](tech/spec-root-ci.md).
- [Wheel build](tech/wheel-build.md) and [Release](tech/release/README.md).

## Open

- [Open technical questions](questions/open-technical-questions.md)
- [Spec ledger merging](tech/spec-ledger-merging.md)
