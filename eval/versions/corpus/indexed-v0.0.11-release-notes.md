---
title: Indexed v0.0.11 — release body (ready to publish)
created: 2026-11-16
updated: 2026-11-19
type: note
tags: [indexed, release, marketing]
sources: ["repo LennardZuendorf/indexed @ origin/main b81b6f6b; git rev-list --count v0.0.10..b81b6f6 → 48; per-PR ancestry checks; gh run list --branch main; gh pr list --state open (2026-11-19)"]
confidence: high
---
# Indexed v0.0.11 — release body

**Status 2026-11-19:** `main` = `b81b6f6b`, **48 commits = 48 squash PRs** since v0.0.10
(`git rev-list --count v0.0.10..b81b6f6` → `48`, every subject ends `(#N)`; last three in: #325
README init sizes, #327 mail-parser CVE floor, #326 the MCP watch reference). Product gates are green
on that SHA — "Push on main", "Python Full Test Suite with Coverage", "Python Build and System Tests"
all `success`. **One non-product job is red**: the scheduled Dependabot run ("uv in /.") fails to
resolve, because it proposes `mcp` 2.x while `pyproject.toml:38` pins `mcp>=1.30.0,<2` (fastmcp 3.x
needs `<2`). Card `t_379ce37b` (filed 2026-11-19) makes Dependabot skip that major; it does not touch the
product and does not gate this release. **7 open PRs, none in this release**: #324 (pre-commit
autoupdate), #328 (benchmark refresh loud-fail), #329/#330/#331/#332/#333 (Dependabot round, all
`MERGEABLE`, all green). `v0.0.11` is **not tagged**; last release is v0.0.10 (2026-10-19,
pre-release). A tag is immutable and this body is measured at `b81b6f6b`, so publish on `b81b6f6b`
first — after any merge the count is 49 and the list below is one row short.

**How it ships (Lennard's click, ~2 min):** GitHub → Releases → *Draft a new release* → tag
`v0.0.11` on `main` → title `Indexed Alpha v0.0.11` → tick **pre-release** (same as v0.0.9/v0.0.10)
→ paste everything below the marker as the body → *Publish release*. The
`python-release-ci.yml` workflow then builds from the tag (hatch-vcs reads the version from the tag;
nothing is pre-bumped), asserts the dist filenames carry `0.0.11`, publishes to PyPI via OIDC, and
attaches wheel + sdist to the release.

**Post-publish check (5 min, read-only):** `uvx --from indexed-sh indexed --version` prints `0.0.11`
— this check is only runnable from this release on, because `--version` is new here (#319) and prints
the bare version with no prefix; `gh release view v0.0.11 --json assets` lists both
`indexed_sh-0.0.11-py3-none-any.whl` and `indexed_sh-0.0.11.tar.gz`; the publish run in Actions is
green.

---

## Release body — paste everything below this line

## Highlights

0.0.11 is the release where search learns where it is. Indexed now treats repository history as a first-class signal: restrict results to what changed since a ref, attribute hits to the commit and author that touched them, re-rank by recency and churn, and find out when the index has fallen behind the working tree. Freshness stops being a foreground-only idea — an opt-in switch gives an MCP server the same watcher for every local collection it serves, so an edit reaches `search` with no restart. `indexed lsp` serves the index to any editor, `indexed install claude-code` wires the server and a skill into Claude Code in one command, and the CI gates that guard all of it now measure a PR against its own merge base instead of a number someone else wrote.

### Search that knows the repository (#293, #314)
- `--changed-since <ref>` limits results to files changed since a git ref, tag or commit, including uncommitted and untracked changes
- `--git-provenance` shows the commit and author that last touched each result file; `--git-line-blame` attributes each matched chunk to the commit that last touched its own lines
- `--git-rerank` re-ranks by recency, churn and author signals, and the payload says so with `score_kind: "git-rerank"`
- `--freshness` warns when a collection's index is behind its source working tree
- A filter a collection cannot honour (a v1 collection, a connector with no local repo behind it) is reported per collection; a typo'd ref fails loud instead of rendering as "everything changed"
- All of it is opt-in and v2-only, with the exact semantics — the `freshness[]` verdicts, reason codes, and what `git-rerank` does to `score_kind` — written down in the search-result reference (#314)

### Freshness and watching (#278, #316, #315)
- `indexed index watch <collection>` catches up with one incremental update, then polls the source tree and updates once a burst of edits goes quiet
- `--once` runs that single update pass and exits instead of watching; a collection that cannot be watched is refused up front with exit 2 — a non-`files` source type, or a source path that is missing or not a directory, where an update would read as "every file was deleted"
- Opt-in by construction: nothing starts it except typing the command, it runs in the foreground, and Ctrl-C is the off switch — no daemon, no service
- Cadence is tunable with `--debounce` / `--poll-interval` (both default 2.0 s), or the `[watch]` config section
- If the watched directory disappears (unmounted drive, renamed folder), it keeps the last good index instead of updating against an empty tree, and resumes when the path returns; three consecutive failed updates end the command non-zero
- An MCP server gets the same loop behind `[mcp] watch_enabled = true` (default off): every `localFiles` collection that exists at startup gets one catch-up update, then one update per quiet period, so an edit shows up in `search` without a restart and without a manual `index update`
- The watch set is fixed at startup — a collection created while the server runs is watched after the next restart, and remote collections (Jira, Confluence, Outline, GitHub) are never watched
- With the switch off, the server pays one attribute read: no watcher import, no thread, so a default server's startup and behaviour are unchanged
- Each collection runs on its own thread, so a blocking update never stalls the event loop; server shutdown waits for an in-flight update instead of abandoning a half-written collection, and a loop that ends non-zero is logged while the server keeps serving the last good index
- `files` collections only — remote sources have no local change signal

### Editor integration (#303, #315)
- `indexed lsp` speaks the Language Server Protocol over stdio: search from the symbol palette (`workspace/symbol`), hover a file for what the index knows, jump to a definition, list references
- Diagnostics report only the two facts the index can prove — the file belongs to no collection, or the index holds a different version of it — at Information severity, with silence wherever the metadata cannot prove anything
- The server advertises only what is implemented and tested, holds no document buffer, and never prints on stdout, so a frame cannot be corrupted
- Positions come from the same locator normaliser as the CLI/MCP payload: a source that only knows a page or a heading is never upgraded to a line range
- Editor setup for VS Code, Neovim, Zed and Helix — the same `indexed lsp` command, the two diagnostic names and the no-per-keystroke-sync design — is written down in the README (#315)

### Contracts and crash safety (#293, #304, #244, #232, #269, #246, #321)
- `--json` and the MCP tools return one documented payload, `indexed.search/1`. `collection_errors` is always present, and `collections` tells the two shapes apart: a collection absent from `collections` failed and contributed nothing, while one that is listed *and* named in `collection_errors` was searched with a requested git option skipped — its documents are real, just unfiltered or unranked (#321)
- A named MCP collection that exists on disk but has no usable index now says exactly that — and how to fix it — instead of sending you hunting a typo
- Collections stranded by a process killed mid-swap are recovered on the next read: a `.trash-` sibling with the canonical directory missing means the newest complete generation is renamed back, and data that cannot be promoted is moved to `.recovery/` and reported, never deleted; a live writer's strand is left alone
- Files updates honour the settings the collection was created with (`changeTracking`, `codeChunking`, chunk sizes) instead of silently reverting to defaults
- Log records go to stderr, which keeps `--json` stdout and LSP frames clean

### Agents and tooling (#317, #319)
- `indexed install claude-code` registers the MCP server in `~/.claude.json` at user scope — every project sees it — using the absolute path of the running `indexed` executable, and installs the `index-use` skill into `~/.claude/skills/index-use/SKILL.md`
- Idempotent and non-destructive: an identical entry is reported as already installed, the rest of `~/.claude.json` (other servers, `projects`, credentials) is preserved, the file is replaced atomically, and a `.bak` copy is kept before any overwrite; an existing `mcpServers.indexed` that points elsewhere is refused unless `--force`
- `--dry-run` prints what would be written and writes nothing; `--home <dir>` points the registered server at a different collections root
- The skill ships inside the wheel (a hatch `force-include`), so the command works from a real install and not only from a checkout; CI unpacks the built wheel to assert the skill is in it and runs the installer twice against a temp `HOME`
- `indexed --version` prints the bare installed version (`0.0.11`, no prefix) and exits before the command tree resolves; the version comes from installed metadata because the source tree carries none, so a bare checkout prints `unknown`

### Setup and first run (#322, #318)
- `indexed init` now fetches only the files the embedder loads — weights, tokenizer, the sentence-transformers module payloads and the model configs, ~88 MB — instead of the repository's whole snapshot with the ONNX/OpenVINO/TF variants, ~890 MB
- The filter is a bandwidth optimisation, never a correctness gate: it falls back to the full snapshot when the filtered set has no weights or no tokenizer artifacts, fetches the module directories the repository's own `modules.json` names when the filter missed one, and still fails honestly when a download leaves no weights
- The tokenizer is loaded once per process and a cache miss downloads it once, so a clean machine no longer retries the load per chunk; an unavailable tokenizer is cached and logged once at WARNING — with the `indexed init` hint — and chunks fall back to the character-count estimate instead of printing a traceback per chunk
- **Known issue:** if a search arrives while the MCP server's startup catch-up is still running, that WARNING can appear spuriously even though the model is installed, and chunk sizing degrades for the rest of the process — search results are unaffected. Cause and fix are tracked in [#335](https://github.com/LennardZuendorf/indexed/issues/335)
- **Known issue:** the README says "Requires Python 3.11+" with no upper bound, but on **CPython 3.15** `uv tool install indexed-sh` cannot resolve at all — `onnxruntime` publishes no `cp315` wheel yet — so the install fails outright rather than degrading. Use **3.11–3.14**; tracked in [#336](https://github.com/LennardZuendorf/indexed/issues/336)

### Gates that measure something (#247, #254, #265, #268, #281, #297, #305, #310, #313)
- The benchmark gate measures base and head back-to-back in one job, so a PR is judged against its own merge base rather than a stale committed number
- A code PR may not move main's baseline: the benchmark job runs with read-only contents, and a guard fails any PR that changes code *and* rewrites `.benchmarks/baselines/main.json` — the baseline moves only through a dispatch-only refresh PR
- The retrieval gate applies the same shape to hit-rate@k and MRR over a pinned 16-file corpus with 23 judged probes
- The LOC gate measures growth against the base ref instead of a shared ceiling constant, so two branches no longer conflict over the same number
- A machine mismatch, missing fixture identity or single-round measurement exits "invalid" instead of passing green

### Not in this release
- Git-hook-triggered re-indexing — the other half of issue #67 — is still absent: nothing installs a hook or reacts to a commit, so freshness while you are away from a running watcher is the read-only `--freshness` advisory and nothing else. #67 stays open.
- No filesystem-notification backend: both watchers poll (2 s default). Inotify/FSEvents would be a new runtime dependency and is not here.
- The retrieval harness scores document ranking only. It does not evaluate generated answers, and faithfulness is not gated yet (#204 stays open).

### Dependency updates
- Security floors: `soupsieve` past two CVEs (#311), `dnspython` and `opentelemetry` (#312), `mail-parser` past two CVEs (#327), `authlib`/`joserfc`/`dnspython` (#270); all critical runtime alerts closed (#243), all 52 Dependabot alerts closed (#245)
- `pydantic` 2.14.3 (#307), `typer` 0.27.3 (#261), the ml-and-parsing group (#308), and consolidated Python bumps (#239, #263, #309)
- CI action bumps and pre-commit autoupdate (#231, #251, #256, #257, #277, #306); `ty` 0.0.89 with three deprecation diagnostics cleared (#240)

## Merged PRs
* docs(mcp): the reference says neither tool watches — the server can, opt-in by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/326
* build(deps): floor mail-parser past two CVEs by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/327
* docs(readme): correct what init downloads by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/325
* feat(cli): one-command Claude Code install (MCP + index-use skill) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/317
* feat(mcp): opt-in watcher in server lifespan by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/316
* feat(cli): add --version to the root command by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/319
* fix(parsing): prefetch tokenizer once, warn once by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/318
* docs(readme): lsp setup, watch exits, config fix by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/315
* docs(reference): document git and freshness by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/314
* perf(init): prefetch only the loaded model files by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/322
* docs(reference): document skipped git options by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/321
* ci(gate): derive the LOC ceiling from the base ref by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/313
* Add editor navigation and diagnostics by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/303
* Add safe collection watching by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/278
* Add Git-aware search and provenance by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/293
* Fix reader settings and model-backed CI by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/304
* fix(ci): make the benchmark gate deterministic by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/310
* build(deps): floor dnspython and opentelemetry by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/312
* build(deps): floor soupsieve past two CVEs (unblocks the OSV audit gate) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/311
* build(deps): bump the ml-and-parsing group across 1 directory with 2 updates by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/308
* build(deps): bump pydantic from 2.14.2 to 2.14.3 by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/307
* build(deps): consolidate Dependabot updates by @lennardzundorfdib in https://github.com/LennardZuendorf/indexed/pull/309
* chore(benchmark): refresh main baseline (new CPU) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/305
* [pre-commit.ci] pre-commit autoupdate by @pre-commit-ci[bot] in https://github.com/LennardZuendorf/indexed/pull/277
* ci(deps): bump softprops/action-gh-release from 3.0.3 to 3.0.4 by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/306
* Integrate canonical search and quality gates by @lennardzundorfdib in https://github.com/LennardZuendorf/indexed/pull/297
* fix(ci): preserve benchmark refresh identity by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/268
* fix(bench): pin the parsing benchmark corpus (spec growth reds the gate) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/281
* build(deps): bump typer from 0.26.8 to 0.27.3 by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/261
* fix(cli): route log records to stderr by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/269
* build(deps): floor authlib/joserfc/dnspython past 12 alerts by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/270
* feat(eval): pinned retrieval baseline + harness by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/265
* fix(core): recover collections stranded by a crashed swap (#126) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/244
* build(deps): consolidate the four open Python bumps by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/263
* ci(bench): gate on PR, refresh main's baseline by PR by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/254
* ci(deps): bump pypa/gh-action-pypi-publish from 1.14.2 to 1.14.3 by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/256
* ci(deps): bump actions/setup-python from 7.0.0 to 7.1.0 by @dependabot[bot] in https://github.com/LennardZuendorf/indexed/pull/257
* fix(deps): close all 52 Dependabot alerts by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/245
* ci(workflows): fail any PR whose benchmark baseline drifts from main's by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/247
* [pre-commit.ci] pre-commit autoupdate by @pre-commit-ci[bot] in https://github.com/LennardZuendorf/indexed/pull/251
* test(mcp): prove CLI/MCP parity over a mixed v1/v2 store (#112) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/246
* fix(deps): close all critical Dependabot alerts in runtime dependencies by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/243
* test(mcp): prove collection lifecycle freshness in one live process by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/242
* chore(types): clear the three ty deprecation diagnostics, bump ty to 0.0.89 by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/240
* build(deps): consolidate the five open Dependabot bumps (#233–#237) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/239
* [pre-commit.ci] pre-commit autoupdate by @pre-commit-ci[bot] in https://github.com/LennardZuendorf/indexed/pull/231
* ci: skip the Codecov upload when no token reaches the runner by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/238
* fix(mcp): report unusable collections as failures, not misses (#112) by @LennardZuendorf in https://github.com/LennardZuendorf/indexed/pull/232

**Full Changelog**: https://github.com/LennardZuendorf/indexed/compare/v0.0.10...v0.0.11

---

## Internal evidence appendix (do NOT paste into the release)

Every claim above, and where it is proved on `origin/main` (`b81b6f6b`). Line numbers are from
`git show origin/main:<path>`.

| Claim | Proof |
|---|---|
| `--changed-since <ref>` filters to files changed since a ref/tag/commit, including uncommitted and untracked changes | `src/indexed/cli/knowledge/commands/search.py:181` (option + help), `README.md:258` |
| `--git-provenance` shows commit and author per result file | `search.py:189`, `README.md:259` |
| `--git-line-blame` attributes each chunk to the commit that last touched its own lines | `search.py:198`, `README.md:260`, `docs/reference/search-output.md:265` |
| `--git-rerank` re-ranks by recency, churn and author signals | `search.py:207`, `README.md:261`; weights `src/indexed/core/engine.py:713-736` |
| A git rerank reports `score_kind: "git-rerank"` | `search-output.md:166`, `search-output.md:216-227` (blend + skip semantics) |
| `--freshness` warns when a collection's index is behind its working tree | `search.py:213`, `README.md:262`; verdict `engine.py:402` (`_freshness_for`), `src/indexed/utils/freshness.py:57`; documented `search-output.md:284` |
| A filter a collection cannot honour is reported per collection; a bad ref fails loud instead of "everything changed" | `search.py:96` (`_changed_since_problems`), `search.py:116-144` (per-collection + invalid-ref messages) |
| Git features are v2-only | `search.py:184` (“v2 files collections”), `engine.py:372,381` (`version != "2"`), `search-output.md:519` |
| Git and freshness semantics documented (docs PRs) | `docs/reference/search-output.md:284-300` (`freshness[]` section, #314), `:216-227` (git rerank blend), `:152-153` (skipped-option semantics, #321) |
| `indexed index watch <collection>` catches up once, then polls and updates after a burst of edits goes quiet | `README.md:301-315`, `src/indexed/cli/knowledge/commands/watch_service.py:219-260` (`run_watch_loop`, first pass updates immediately) |
| `--once` runs a single update pass; an unwatchable collection is refused with exit 2 | `watch.py:55-58,179` (`--once`), `watch.py:135-155` (exit 2 for non-`localFiles` and for a missing/non-directory source) |
| Cadence via `--debounce` / `--poll-interval` or `[watch]` config | `watch.py:34-51`, `src/indexed/cli/watch_config.py:20,25`, `README.md:323-325` |
| Opt-in, foreground, no daemon, no service | `watch_service.py:1-6`, `watch.py:1-10` |
| Disappeared source dir keeps the last good index and resumes on return; three failed updates exit non-zero | `watch_service.py:256-266`, `README.md:310-317`, `watch.py:204-205` |
| Only `files` (local) collections can be watched | `watch.py:135-141` |
| MCP server watches every `localFiles` collection that exists at startup, behind `[mcp] watch_enabled` (default off) | `src/indexed/mcp/server.py:73-95` (gate + `finally` stop), `src/indexed/mcp/watch.py:4-13` (docstring: scope fixed at startup), `src/indexed/core/v1/config_models.py:203-219` |
| MCP plan runs once at startup; a collection created later needs a restart; remote sources never watched | `mcp/watch.py:50-103` (`_plan_targets` enumerates once, skips non-`localFiles`), `mcp/watch.py:9-12`, `README.md:341-345` |
| Each collection on its own thread; shutdown waits; a failing loop is logged, server keeps last good index | `mcp/watch.py:105-153` (`_watch_one`, `apply_update`), `mcp/watch.py:38-47` (`WatcherHandle.stop`), `mcp/watch.py:149-153` (non-zero loop logged, server keeps serving) |
| Gate off costs one attribute read, no import, no thread | `mcp/server.py:71-74` (comment + `getattr`), `mcp/watch.py:168-169`, tests `tests/unit/indexed/mcp/test_watch.py` |
| `indexed install claude-code` writes user-scope `~/.claude.json` + `~/.claude/skills/index-use/SKILL.md` | `src/indexed/cli/install.py:195-215` (options), `install.py:45-53` (paths), `README.md:113-115` |
| Installer is idempotent, preserves other keys, backs up, refuses a differing entry without `--force`, `--dry-run` writes nothing | `install.py:245-256` (refusal), `install.py:110-125` (atomic write), `install.py:157-164` (`backup_file`), `install.py:260-262` (dry-run early return) |
| Skill ships inside the wheel; CI asserts it and runs the installer twice | `pyproject.toml:119-120` (force-include), `pyproject.toml:123` (sdist), `.github/workflows/python-ci.yml:122-147` |
| `indexed --version` prints the bare installed version and exits eagerly | `src/indexed/cli/app.py:63-78` (eager callback, bare echo), `app.py:91-97` (option), `src/indexed/utils/version.py:16` (`installed_version`, fallback `"unknown"`), `README.md:203` |
| `indexed init` fetches only the embedder's file set (~88 MB vs ~890 MB) with full-snapshot fallbacks | `src/indexed/core/v1/engine/indexes/embeddings/model_manager.py:78` (`_MODEL_ALLOW_PATTERNS`), `:225-300` (`ensure_model`: allow-pattern download, weights fallback, `_missing_module_dirs`, `_tokenizer_missing`), called from `src/indexed/cli/init.py:109` |
| Tokenizer loads once, downloads once on a cache miss, one WARNING on failure instead of a traceback per chunk | `src/indexed/parsing/_model_window.py:51-88` (`_load_tokenizer`, `lru_cache`d `_get_tokenizer` returning `None`), `:90-96` (`count_tokens` char-estimate fallback) |
| `collection_errors` carries skipped git options too; `collections` membership tells skipped from failed | `src/indexed/protocols/results.py:117-131` (docstrings for `collections`/`collection_errors`), `docs/reference/search-output.md:152-153`, `skills/index-use/SKILL.md:49-53` (#321) |
| A named MCP collection that exists but has no usable index says so and how to fix it | `src/indexed/mcp/collection_errors.py:4-30`, `search-output.md:153` |
| Collections stranded by a crashed swap are recovered on the next read; unpromotable data moves to `.recovery/`, never deleted; live writers untouched | `src/indexed/core/recovery.py:1-60`, surfacing `engine.py:124-191` |
| Files updates honour the collection's stored reader settings (`changeTracking`, `codeChunking`, chunk sizes) | `src/indexed/connectors/files/connector.py:250-272`, persisted at `src/indexed/connectors/files/files_document_reader.py:243-245` |
| Log records go to stderr, keeping `--json` stdout and LSP frames clean | `search-output.md:395`, `src/indexed/cli/lsp.py:6-9`, PR #269 |
| `indexed lsp` serves over stdio; hover / definition / references / workspace symbol | `src/indexed/cli/lsp.py:17`, registration `src/indexed/cli/_app_setup.py:148-151`, `src/indexed/lsp/server.py:303` (`workspace/symbol`), `README.md:286-297` |
| Capabilities advertise only what is implemented and tested; no document buffer | `src/indexed/lsp/server.py:340-356` (`textDocumentSync.change: 0`, `openClose`, the four providers) |
| Diagnostics: only “not in any collection” and “index holds a different version”, silence otherwise | `src/indexed/lsp/diagnostics.py:1-10`, `README.md:290-295` |
| LSP positions come from the same locator normaliser; no invented line ranges | `src/indexed/lsp/resolver.py:9-14` |
| One payload shape `indexed.search/1` for `--json` and MCP, with `collection_errors` | `docs/reference/search-output.md:152-153`, `README.md:63`, `README.md:360` |
| Benchmark gate measures base and head back-to-back in one job | `.github/workflows/python-benchmark.yml:128-133`, `scripts/benchmark_ab.py:1-25` |
| Benchmark job is read-only; a code PR may not move main's baseline; baseline moves via dispatch-only refresh PR | `python-benchmark.yml:51` (`contents: read`), `.github/workflows/baseline-guard.yml:1-20`, `python-benchmark.yml:288-292` |
| Retrieval gate applies the same A/B shape to hit-rate@k and MRR | `scripts/benchmark_ab.py:89`, `.github/workflows/python-eval.yml:272-290`, `eval/README.md:11,14` |
| LOC gate measures growth against the base ref, not a shared constant | `scripts/check_sizes.py:10-18`, `.github/workflows/python-ci.yml:85` |
| Machine mismatch / missing fixture identity / single round exits “invalid”, not pass | `scripts/benchmark_ab.py:19-24,44` |
| MCP-side watching IS in this release; git-hook-triggered re-indexing is NOT | `git grep -i watch origin/main -- src/indexed/mcp` → `src/indexed/mcp/watch.py` (200 lines) + `src/indexed/mcp/server.py:74`; no hook installer: `git grep -in "git hook" origin/main -- src/indexed` → only `src/indexed/utils/freshness.py:3` (“slice 1 — no git hooks”); `gh issue view 67 --json state` → `{"state":"OPEN"}` |
| Watching is polling, not inotify/FSEvents | `watch_service.py:219-260` (`time.sleep`/`clock` based loop), `mcp/watch.py:1-13` |
| Faithfulness is not gated; issue #204 still open | `gh issue view 204 --json state` → `{"state":"OPEN"}`; `eval/README.md:4` (“does not evaluate generated answers”) |
| Security/dependency floors | `origin/main:pyproject.toml:151,156,158,163,166` (`soupsieve>=4.1`, `authlib>=1.9.1`, `dnspython>=2.9.2`, `joserfc>=1.7.6`, `opentelemetry-api>=1.45.2`); PRs #311, #312, #270, #243, #245 |
| Locked bumps: pydantic 2.14.3, typer 0.27.3 | `origin/main:uv.lock` (`name = "pydantic"` → `version = "2.14.3"`; `name = "typer"` → `version = "0.27.3"`); PRs #307, #261 |
| Release scope: 48 commits = 48 squash PRs, none of the 7 open PRs included | `git rev-list --count v0.0.10..b81b6f6` → `48`; `git log v0.0.10..b81b6f6 --pretty=%s \| grep -vc "(#[0-9]\+)$"` → `0`; `gh pr list --state open` → #324, #328, #329, #330, #331, #332, #333 |

## See also
- [[entities/indexed]] — the project page whose 2026-11-17 Now entry is the decision this body serves.
- [[entities/indexed-v0.0.11-dogfood]] — the clean-install report that found the `--version` gap the body had assumed away.
- [[concepts/lessons]] — the rule this document is an instance of: a release body is a claim about one SHA.
