# ADR 007: local-first storage

## Decision

Orbit stores everything on the machine that runs it. Metadata lives in SQLite and
vectors live in a local FAISS index. There is no hosted backend, no Postgres and no
object store.

## Why

- A developer can search a private repository without uploading its content.
- The tool works on a plane and in air-gapped build environments.
- A single process can open the store; there is no service to deploy and no
  Kubernetes cluster to operate.

## Consequences

Backups are the user's responsibility: the store is a directory under `.orbit/`.
Horizontal scaling is out of scope. The embedding cache is local too; there is no
S3 bucket and no shared cache service, so each machine downloads the model once.
