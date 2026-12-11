# AGENTS.md — indexed Engineering Guide

**indexed** · Python 3.11–3.14 single-package project (`uv`, one wheel `indexed-sh`) ·
local-first semantic search over files/Jira/Confluence/Outline, served by a Typer **CLI**
and a FastMCP **server**. This is the operating contract for any agent in this repo. The design
source of truth is `docs/spec/`; earned lessons are in `docs/spec/lessons.md` — read both at
session start.

## Context

Four layers, top calls down only: **CLI/MCP** (`indexed.cli` / `indexed.mcp`) →
**Services + core facade** (`indexed.core`) → **Engine** (FAISS, embeddings,
persistence) → **Infra** (config, connectors, parsing, utils, protocols).

```
src/indexed/           the single package (one wheel: indexed-sh)
  core/                engine facade + services + indexes
  connectors/          files/jira/confluence/outline readers + converters
  config/              ConfigService (singleton) + TOML/.env resolution + config CLI
  parsing/             Docling / tree-sitter chunking
  protocols/           typed contracts (models.py) + protocols — the leaf
  utils/               logging · retry · batching
  cli/                 Typer app · composition.py (the single wiring site)
  mcp/                 FastMCP server
tests/                 unit/ · system/ · characterization/ · benchmarks/
docs/spec/            design source of truth (root specs + features/<name>/)
```

Config priority (low→high): defaults → `~/.indexed/config.toml` →
`./.indexed/config.toml` → `INDEXED__*` env → CLI args. Secrets in `.env`, never TOML.
Collections persist under `~/.indexed/data/collections/<name>/`
(`manifest.json`/`documents.json`/`chunks.json`/`index.faiss`).

```bash
uv sync --all-groups
uv run indexed index create my-docs --source files --source-path ./docs
uv run indexed index search "query" --collection my-docs
uv run indexed-mcp run
```

## Rules

**MUST** — run the full Workflow cycle; read `docs/spec/` before coding and cite it; run
everything via `uv run` from the PROJECT ROOT; keep ty clean (0 diagnostics) and
ruff clean; hold coverage >85% and run the full suite before any push; commit
`uv.lock` with dependency changes; keep the four module edges (`core ↛ connectors`,
`connectors ↛ core`, and `config`/`utils`/`parsing`/`protocols` never import up); route
config through `ConfigService`; lazy-load heavy ML imports inside functions; bump
`updated:` on every spec you touch and COMPOUND lessons in the same cycle.

**NEVER** — use `pip`/`poetry` or activate a venv; proceed past a gate without
confirmation; skip tests/coverage/types before pushing; import heavy ML libs at module
top; hardcode config values; create a file when editing one works; exceed 50 chars in a
commit subject or add a body/footer; leave a spec drifting from the code; over-comment.

**Commit** (only when asked; one line, ≤50 chars, imperative):
`<type>(<scope>): <subject>` — feat/fix/refactor/perf/style/test/docs/build/ci/chore.

## Learnings

Earned defaults live in **`docs/spec/lessons.md`** — read it at session start, apply without
being asked, and add a lesson after every correction. Do not restate lessons here: this file is
the operating contract, that file is the ledger, and a copy here is the one that goes stale.

Load-bearing highlights, kept because they are the ones an agent breaks on day one: lazy ML
imports keep startup <1s; ty must be fully clean tree-wide (0 diagnostics, no baseline);
coverage is measured on installed packages (`--cov=src`); `ConfigService` is a singleton
(respect the priority chain); connectors are Protocol-based with `from_manifest`; core is
consumed only through the `indexed.core.engine` facade, with `composition.py` the single wiring
site; FAISS Flat is correct for <100k docs; spec drift is the main failure mode — fix the
spec in the same cycle; a comment is one line of *why*, never an essay; Rich silently drops
a bracketed `[dotted.key]` from any `typer.Option(help=...)` string (parsed as a markup
tag, not printed) — write config keys unbracketed in help text.

Agent skills are **not vendored** — they install from `skills-lock.json` via `npx skills`
(`npx skills list` shows the set). The root `CLAUDE.md`/`WARP.md` are symlinks to this
file (multi-tool compatibility).

## Commit authorship

Lennard is the author of this repository. Automated agents commit **as him** and credit
themselves as co-authors:

```bash
git -c user.name="Lennard Zündorf" -c user.email="l.p.zuendorf@gmail.com" commit \
  -m "type(scope): subject" \
  -m "Co-authored-by: Ignitr Agents <agents@ignitr.dev>"
```

Why it matters beyond tidiness: deploys attribute commits by author email. An agent-authored
commit from an unregistered address makes Vercel refuse the build — *"the git author must have
access to the repository"* — so a site can sit weeks behind `main` with every check green
(#36, #37 in `indexed-web`). `agents@ignitr.dev` must never be the commit author.

Configure it once per clone:

```bash
git config user.name "Lennard Zündorf"
git config user.email "l.p.zuendorf@gmail.com"
```

<!-- vibe:active-rules:start -->
<!-- Generated from the spec lessons.md by regen-active-rules.sh. Do not edit by hand;
     edit lessons.md and re-run during compound. Top 5, pinned first. -->

### Active Rules

- **A terminal renderer can change which stream carries an event** — when changing how a CLI event looks, keep its existing stream and log sinks. Exercise a real event through the installed command with stdout and stderr captured separately. Check the default, log flags and DEBUG file output for missing or duplicate events.
- **A zero-hit answer is not evidence of an empty corpus (2026-11-26)** — a payload that aggregates sources states the *intended* scope beside the answered one, and a source that indexes nothing is never `ok` with zero hits. Detect emptiness from the index the search actually opened (`ntotal`), not only from the manifest — a half-rebuilt collection still claims documents it cannot match. And a locator that knows a path must keep it, or a prose hit cannot be opened at its file.
- **One field, two producers, two spellings (2026-11-26)** — when two paths feed one contract field, the test asserts byte equality of their outputs, never a prefix — and the reference states the normalisation rule (here: zero offset is `Z`, exactly as `%cI`) instead of leaving it to whichever library runs last.
- **Process state is not a scope (2026-11-26)** — in a process that serves more than one client, request identity must travel with the request (MCP roots, a header, a session id) and everything derived from it — scope, store, credentials — is recomputed per request, never captured at startup. A surface that cannot be told who the caller is fails closed with a typed error instead of falling back to "everything"; and it may be stricter than the single-user CLI, provided it documents the divergence instead of sharing the lenient code path.
- **`ctx` is not an argument in FastMCP (2026-11-26)** — test a FastMCP resource by binding the fake context to `fastmcp.server.context._current_context` (carrying the attributes the dependency wrapper touches) and calling the resource's own function without `ctx`; assert what the server would compute, not what `read_resource` returns.
<!-- vibe:active-rules:end -->
