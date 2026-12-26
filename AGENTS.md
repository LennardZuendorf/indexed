# AGENTS.md — indexed Engineering Guide

**indexed** · Python 3.14 single-package project (`uv`, one wheel `indexed-sh`) ·
local-first semantic search over files/Jira/Confluence/Outline, served by a Typer **CLI**
and a FastMCP **server**. This is the operating contract for any agent in this repo. The design
source of truth is `docs/spec/`; earned lessons are in `docs/spec/lessons.md` — read both at
session start.

## Context

Four layers, top calls down only: **CLI/MCP** (`indexed.cli` / `indexed.mcp`) →
**Services + core facade** (`indexed.core`) → **Engine** (LlamaIndex, embeddings,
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
tests/                 unit/ · integration/ · e2e/ · eval/ · benchmarks/
docs/spec/            design source of truth (root specs + features/<name>/)
```

Config priority (low→high): defaults → `~/.indexed/config.toml` →
`./.indexed/config.toml` → `INDEXED__*` env → CLI args. Secrets in `.env`, never TOML.
Collections persist under `~/.indexed/data/collections/<name>/`
(`manifest.json`/`state.json`/`storage/`).

```bash
uv sync --all-groups
uv run task check        # what a PR runs for your changes (`-- --all` for all)
uv run indexed index create my-docs --source files --source-path ./docs
uv run indexed index search "query" --collection my-docs
uv run indexed-mcp run
```

## Rules

**MUST** — run the full Workflow cycle; read `docs/spec/` before coding and cite it; run
everything via `uv run` from the PROJECT ROOT; keep ty clean (0 diagnostics) and
ruff clean; hold coverage >85% and run `task check` before any push; commit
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

## CI and tests

CI runs only what the changed files can affect. The contract is [docs/spec/tech/ci.md](docs/spec/tech/ci.md). Keep it that way:

- **One pull request workflow.** Add a step or job to `ci.yml`, never a second workflow for pull requests. Scheduled checks go in
  `weekly.yml`; `python-release-ci.yml` releases to PyPI.
- **Shared names only.** Jobs are `changes`, `spec`, `lint`, `audit`, `test`, `e2e`, `eval`, `bench` and `ci`. `ci` is the one check a ruleset requires.
- **The rules say what to skip.** They live in `scripts/changes.py`. When you add a top-level folder, add a
  rule and a case in `tests/unit/test_changes.py`. A path without a rule runs everything.
- **Tests have a place.** `tests/unit/` runs in parallel, `tests/integration/` serially, `tests/e2e/` against the installed
  wheel. Name a test after the behaviour it covers.
- **Test the product.** Do not add tests that pin docs wording, source text or the shape of CI.
- **Run `task check` before you push.** It picks the same checks as a pull request, except
  `bench`, which only CI can run.

## Learnings

Earned defaults live in **`docs/spec/lessons.md`** — read it at session start, apply without
being asked, and add a lesson after every correction. Do not restate lessons here: this file is
the operating contract, that file is the ledger, and a copy here is the one that goes stale.

Load-bearing highlights, kept because they are the ones an agent breaks on day one: lazy ML
imports keep startup <1s; ty must be fully clean tree-wide (0 diagnostics, no baseline);
coverage is measured on installed packages (`--cov=src`); `ConfigService` is a singleton
(respect the priority chain); connectors are Protocol-based with `from_manifest`; core is
consumed only through the `indexed.core.engine` facade, with `composition.py` the single wiring
site; exact vector search is correct for <100k docs; spec drift is the main failure mode — fix the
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
