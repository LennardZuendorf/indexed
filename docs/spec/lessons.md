---
type: lessons
scope: project
updated: 2026-12-31
---

# Lessons Learned

Accumulated mistakes and earned defaults. Read at session start.

## Keep model tests independent of runner connectivity (2026-12-31)

The offline release profile skips optional export downloads. Tests that simulate
a missing export must pair the fake Hub call with an explicit online decision.
For cold search, populate the model cache first and measure a fresh offline
process. Keep the same latency budget and check for real hits.

## Separate import support from search chunking (2026-12-31)

Check every code extension the router accepts, including files with line-based
chunks. Preserve the chunking strategy when adding import extraction. Test
comment handling on the last line both with and without a final newline.

## Test graph coverage against the grammar registry (2026-12-31)

One language passing the graph smoke test can hide missing extraction for
every other supported language. Cover each grammar in the installed wheel and
compare the benchmark fixture suffixes with the parser registry. Check false
matches where a package name resembles a local file.

## Keep connector routing in user-controlled settings (2026-12-31)

The host approval in `indexed init` protects declared sources. Ordinary connector
creation also reads `.indexed/config.toml`, so drop workspace routing and TLS keys
before merging trusted settings. Verify the resolved endpoint and TLS policy at
connector binding, alongside an ordinary workspace setting that must still apply.

## Keep evidence tied to its source during filtering (2026-12-30)

When two collections contain the same document, filtering only the endpoints
can leave a quote from the excluded copy. Test with two snapshots that disagree
and verify the evidence in the exported file as well as the visible nodes.

## Reuse the recorded links for new graph views (2026-12-30)

A separate workspace scan gave the browser different links and collection types
from the agent tools. Start each view from the same link scope so alias resolution,
proofs and missing collections agree across the CLI, MCP and browser.

## Keep test fixtures independent of the offline release profile (2026-12-30)

The release profile sets Hugging Face offline flags and gives tests a private
temporary tree. Simulated download tests must select the fetch branch while
stubbing both the Hub probe and the downloader. Tests of locator identity
should account for the renderer folding long temporary paths across lines.

**Tags:** testing, release, offline, rendering

## An empty `.git` directory is not a worktree boundary (2026-12-30)

**Pattern:** The Cloud runner exposes an empty `.git` directory at a mount boundary.
Recognizing the directory alone let a plain workspace declaration resolve a source
above its own root. Real worktrees and ordinary clones have different metadata.

**Rule:** Check for the normal checkout's `HEAD` file or the linked-worktree marker
before applying the wider source boundary. Give workspace fixtures valid markers.

**Tags:** configuration, worktrees, scope, testing

## Verify the source interval before counting delivered evidence (2026-12-30)

**Pattern:** A matching passage can recur in an archived document or multiple issue
comments. A heading locator and a ref identify a chunk, but do not by themselves prove
its line range or issue part. A snippet match alone can credit the wrong source.

**Rule:** Pin the full source bytes and verify the delivered interval and issue-part
identity independently. Keep absent or ambiguous verification visible in the report.

**Tags:** retrieval, eval, provenance, github

## Tests that pin a protocol mode test only that mode (2026-12-27)

**Pattern:** every MCP scope test used `mode="legacy"`. A client in its default mode has no
back-channel, so `roots/list` could not be sent and a root's `indexed.toml` was ignored.
**Rule:** drive a protocol feature with the client's default mode too; pin a mode only for
the test that is about that mode.
**Tags:** mcp, testing, protocol

## A fallback must tell "nothing there" from "could not tell" (2026-12-27)

**Pattern:** letting MCP search the whole store when no `indexed.toml` applies made every
way of *failing* to find one a candidate for widening: a `roots/list` timeout, a mistyped
`INDEXED_WORKSPACE`, a collection the status scan could not read and so left out.
**Rule:** widen only on a positive answer that there is no definition. A timeout, a bad
path or an unreadable entry is named, never treated as absence.
**Tags:** mcp, security, scope

## A guard no PR runs has never been right (2026-12-27)

**Pattern:** the `v0.4.0` release failed in `Build Distribution` with
`dist/ holds artifacts beyond the expected wheel + sdist` and then printed the
wheel and sdist it had just demanded. `uv build` writes a one-byte
`dist/.gitignore` beside the artifacts; the guard counted the directory with
`find` and described it with `ls -1`, which hides dotfiles. Nothing in a pull
request ever executes the release job, so this step ran for the first time on a
real tag, with a real `uv build`.
**Rule:** copy any step that only fires on `release`/`schedule` into something a
PR runs — a script with unit tests, ideally — and make a refusal list what it
actually saw (dotfiles included) rather than a view that hides the cause.
**Tags:** ci, release, testing

## Try a CI lookup on the real history, not on a guess (2026-12-26)

**Pattern:** the weekly benchmark found its base with `git describe`, but the release tags
sit on release branches, so on `main` it finds nothing. The job had never run, so nobody
saw it. The last release also names its tests without `tests/`, so the sides did not match.
**Rule:** before merging a job that no PR runs, run its commands on a full clone of `main`
and on the oldest revision it measures.
**Tags:** ci, benchmarks, release

## actionlint runs whatever shellcheck is on PATH (2026-12-26)

**Pattern:** actionlint silently adds shellcheck when it finds one. GitHub runners have it,
a dev machine often does not, so `task lint` could pass locally and fail in CI.
**Rule:** pin the optional tools a linter picks up from PATH next to the linter itself.
**Tags:** ci, lint, tooling

## Drive a terminal feature through a real terminal and a real checkout (2026-12-24)

**Pattern:** unit tests were green while `search -i` could not expand hits in Git-checkout
collections, a wizard raised tracebacks on ordinary input, and a secret reached stderr
under the JSON mode. Each was found by running the real CLI.

- **Run new interactive and machine paths as a subprocess or pseudo-terminal**, with a
  built collection of each kind, including a managed checkout.
- **A redaction rule has one implementation**, used by every surface and both streams.
**Tags:** cli, testing, security

## Move the race to every gap between two locks (2026-12-24)

**Pattern:** retry designs for reads during an index swap each missed a path, because their
tests started the read only once the swap was already paused.

- **Test "before" as well as "during"**: begin the swap after the read's first lock, then
  after its second, until the read ends. This finds each unlocked read in between.
- **Remove each lock in turn** and expect a red test. A survivor is a missing test or a lock
  that is not needed.
- **Look at what is written after the swap.** The index was complete, but its freshness
  baseline came later, so readers lost it for a moment.

**Tags:** concurrency, testing, locks

## Under deletion-by-absence, a swallowed failure destroys data (2026-12-25)

**Pattern:** the Slack reader passed its tests but could drop live replies (a short `replies`
answer), and a swallowed parser error replaced indexed file text with a file name.
**Rule:** when an update deletes or replaces what a run did not yield, every fallback in the
read path must either prove the item is gone or unreadable for good, or raise.
**Tags:** connectors, incremental-update, data-safety

## An integration fills unset arguments from the environment (2026-12-24)

**Pattern:** LlamaIndex's OpenAI embedding reads `OPENAI_API_KEY` and `OPENAI_BASE_URL`
when `api_key` or `api_base` is unset, so a custom endpoint could receive the OpenAI key,
or text could go to a host no config named.
**Rule:** pass every endpoint and credential to a third-party client explicitly, and test
that a key never reaches a host it was not issued for.
**Tags:** core, security, config

## Temporary XDG roots still share the OpenCode service port (2026-12-25)

**Pattern:** a test with temporary XDG directories can connect to the user's running
OpenCode service on the default port.
**Rule:** start the test service on a separate loopback port and stop it on exit.
**Tags:** testing, opencode, isolation

## A repository's `.env` is input from its author (2026-12-24)

**Pattern:** the token-host gate checked the URL, while a committed `.env` could set
`HTTPS_PROXY` and a CA bundle and receive the token sent to a trusted host.
A deny list of such names still missed `LD_PRELOAD`, `PATH` and `PYTHONPATH`, which run code
in a later `git` or `gh` subprocess.
**Rule:** load repository-local `.env` files through an allow list (credentials and
`INDEXED__*` outside `sources`), never a deny list.
**Tags:** security, config, dotenv

## One partial config table fails every connector (2026-12-24)

**Pattern:** `ConfigService.bind()` validates all registered tables, so the email that
`index create jira` saves alone under `[sources.jira]` made an unrelated source fail.
Overlays also merge tables, so a `None` replaces a value but a dict keeps the user's keys.
**Rule:** when building one declared source, hide the other sources' tables and replace,
not merge, any table that decides what is read.
**Tags:** config, overlay, connectors

## A committed file that names a host is a credential request (2026-12-24)

**Pattern:** `indexed.toml` chooses where a token goes, and the host string is not the
endpoint: `evil.example/x.ghe.com` ends in a trusted suffix.
**Rule:** judge trust on the parsed origin of the URL the client will call, store the
approval outside anything a repository controls, and ask before prompting or requesting.
Never pass an exception to loguru on a credential path: its traceback prints locals.
**Tags:** security, credentials, config

## An update that deletes by absence must prove absence per item (2026-12-24)

**Pattern:** The Notion update treats a page it no longer finds as removed. Search lags and
is incomplete, a query can stop at its result limit, and an ancestor can become unreadable,
so "not listed" deleted pages that still existed.

**Rule:** Before deleting, ask for the item itself. Delete only on a positive answer (not
found, trashed, out of scope). Keep it when the listing was partial or the way up to it
cannot be read, and abort on a failure that would hit every item.

**Tags:** connectors, incremental-update, data-safety

## A guard that skips some items must skip them on both sides (2026-12-24)

**Pattern:** The deletion guard left candidates kept by an earlier run out of the count of
vanishing documents, but not out of the total or the container size, so a mass deletion passed
in two halves.

**Rule:** When a threshold ignores some items, decide for each term of the comparison whether
they belong in it, and test the threshold across several runs, not one call.

**Tags:** connectors, data-safety, testing

## Hand-written configs need an edit, not a rebuild (2026-12-24)

**Pattern:** green tests asserted that other entries survived, not the user's keys
inside our own entry. A re-run dropped `disabled`, timeouts and tool approvals,
and re-pinned every agent to whatever repository it was run from.

**Rule:** For a file the user also edits, test the second run with their edits in
it: inside our entry, from another directory, with a file we wrote modified.

**Tags:** installers, idempotency, data-safety

## Run the host before trusting its installer (2026-12-24)

**Pattern:** the shipped OpenCode nudge never loaded on a released OpenCode, and the pi
and omp config paths honoured the wrong variables. Every unit test passed: they checked
our file, not whether the host reads it. Most hosts install from npm or PyPI in minutes.

**Rule:** For a host adapter, install the real host in a temp HOME and drive one turn
against a fake model server. Assert on the request: nudge text, skill names, tool names.

**Also:** a second writer of the same file must not take a second `.bak` — it replaces
the user's original with our own output.

**Tags:** installers, verification, agents, data-safety

## Check open PRs before building a spec's behaviour (2026-12-24)

**Pattern:** a slice required that a second worktree reuse the first one's index while an
open PR gave every checkout its own version. The clash was found after tests and code for
reuse had been started.

**Rule:** Before building, list the open PRs that touch the same command or data and read
how they change the behaviour. Raise a clash as a choice before writing code for it.

**Tags:** planning, specs, git, worktrees

## Measure MCP startup through the first answer (2026-12-24)

**Pattern:** Starting the search worker in the MCP lifespan made model loading wait
for FastMCP imports. Timing only the first search hid the cost of server startup.

**Rule:** Validate the transport, then start warming the worker before importing
FastMCP so the two can overlap. Time each launch through initialization, tool
listing and the first answer. Separate fresh and resident workers, verify reuse
with the PID and search count, and check repeated and varied query p95 separately.

**Tags:** mcp, startup, performance, testing

## Test a data move by killing it at every step (2026-12-23)

**Pattern:** `storage migrate` had tests for finished and interrupted runs, yet its rollback
could delete a collection another workspace used, or report success with an incomplete copy.
Killing the run before and after every write found these cases; single examples did not.

- **Script the kills**: every write of the move and of the undo, each action, old journals,
  and two workspaces on one store.
- **Give deletion one rule**, written down: undo removes only what this run created and
  nobody else uses. If ownership is unknown, keep the data and say so.

**Tags:** migration, rollback, testing, data-safety

## Run a security check on the oldest supported Python too (2026-12-23)

**Pattern:** the check that keeps a declared `path` inside the repository passed on Python
3.13, while on 3.11 and 3.12 a symlink loop escaped it. `Path.resolve()` treats loops
differently across versions.

- **Test path, parsing and permission boundaries on the oldest supported Python**, not only
  the default one.
- **Test the hostile shapes of a path**, loops included, not only `..` and an outside link.
**Tags:** security, paths, python-versions

## Verify the MCP session API during a major upgrade (2026-12-23)

FastMCP 4 exposes `roots/list` through the MCP session. Keep the capability check
and timeout on that session so MCP 2 can still serve clients that send roots and
the server can fall back when a client sends none. Exercise both cases over
stdio as well as in mocked scope tests. Use FastMCP's legacy negotiation mode
for HTTP test clients that advertise roots, and pass SDK timeouts as seconds.

## Keep model acquisition enabled for mocked tests (2026-12-23)

Run the unit coverage gate without `HF_HUB_OFFLINE` or `TRANSFORMERS_OFFLINE`.
The acquisition code checks those flags before calling the mocked downloader,
so setting them for the whole suite turns download assertions into skips or
failures. If the runner cannot download real model weights, report that limit
for the live tests and use the integration tests in CI to verify those paths.

## A version matrix can run one interpreter four times (2026-12-23)

**Pattern:** the workflow set up 3.11 to 3.14, but `uv` followed `.python-version`,
so every leg ran 3.13. `main` crashed at import on 3.11 and 3.12 with CI green.

- **Assert the running interpreter inside the test command.**
- **Support one version unless something proves the others.**
**Tags:** ci, python, packaging

## Derive a test limit from the product, not from one engine's score (2026-12-23)

**Pattern:** two system tests froze numbers measured on v1 (a 0.60 floor, a 40,000 character
answer). Both broke when v2 took over, though search was working.

- **Take the limit from the product constant or from the score measured in the same test.**
- **Compare the rows before explaining a size change.** The answer had not grown per hit; a
  tie had picked different chunks.
**Tags:** tests, relevance, migration

## Check both benchmark revisions when retiring an engine (2026-12-23)

The same-job A/B workflow selects the same pytest nodes on the base and the
merge result. When a retired engine takes a selected test with it, choose a
test that exercises the supported path on both revisions. Check that each
revision can prepare the model it needs before measuring.

## Extend the command people already run before adding one (2026-12-23)

**Pattern:** a spec proposed `indexed sync` to build and refresh a repository's sources.
`index update` already refreshed them and `init` was the natural place to build them, so
the new command only added a third thing to learn.

- **List what each existing command already covers before naming a new one.**
- **Fetch `main` again before writing measured gaps down.** #482 had fixed two of them.
**Tags:** spec, cli, planning

## A shape that ordinary words share cannot prove absence (2026-12-22)

**Pattern:** `PostgreSQL` has the shape of `formatEta`, so a scope that says
"Postgres" was judged not to contain it and every hit was lowered. `` `#356` `` was
judged absent too, because only chunk text was checked, never document ids.

- **Reward on a loose shape, penalise only on a strict one.** A wrong lift is
  bounded by rarity; a wrong "absent" makes the whole search abstain.
- **Before calling something absent, check every place it can live**, ids included.
- **A shortcut must not skip a rewrite its longer forms still get.** `stem` returned
  "key" untouched but made "keys" into "kei", so the two never matched.
**Tags:** search, ranking, identifiers

## Test a text rule with text its tokenizer cannot see (2026-12-22)

**Pattern:** `#１２３` crashed every hybrid search and `почему OPS-999 не работает`
was judged a bare identifier. In both, one regex accepted Unicode while
`tokenize()` keeps ASCII only, and no test asked for an identifier in a question
that was not English.

- **`\d` and `\w` are Unicode in Python.** Write `[0-9]` when the next step is
  ASCII-only, and guard any `set.intersection(*parts)` against empty parts.
- **"Nothing left" may mean "nothing I can read".** Before concluding a question
  has no other words, check for words the tokenizer dropped.
**Tags:** search, regex, unicode, testing

## Profile the load before tuning the ranking, and judge every source before trusting either (2026-12-22)

**Pattern:** v2 search took ~610 ms over 197 chunks and 16 s over 10,000. Neither
number came from retrieval: ~80% was LlamaIndex decoding stored vectors float by
float, on every query. The evals stayed green because they covered files and a
fixture reader, never the five other remote connectors, and none of them typed a
ticket key without backticks.

- **An eval covers what goes through it.** Mock the transport, not the reader, or
  pagination, auth and conversion stay unmeasured. Tie the suite to
  `CONNECTOR_REGISTRY` so a new connector cannot arrive unjudged.
- **Ship the speed-up as a proven no-op first.** Diff old and new payloads on real
  queries before touching a score, or a ranking change hides inside a refactor.
- **Write near-miss negatives.** Off-topic probes leaked 0 of 14; on-topic
  questions the corpus does not answer leaked 12 of 21.
- **Only absolute signals may cross a floor.** A rank always has a winner; IDF
  coverage with unseen words at full weight does not.
- **Key a process cache by file identity, not only mtime and size.** An atomic
  swap can land inside one clock tick; the inode still changes.
**Tags:** eval, search, performance, caching

## An unpatched advisory needs a version-keyed, expiring exemption — never a package-level ignore (2026-12-12)

**Outcome (2026-12-12):** Indexed removed `orjson` from its direct and
transitive dependencies and restored the strict OSV audit. The V1 hot path
uses `meteorjson`. Its maintainer security commitment ends 2027-05-31.
The exemption below describes the earlier workaround.

**Pattern:** the OSV step inside `Full Test Suite with Coverage` reds every PR
on four `orjson 3.13.0` advisories that have no published fix: 3.13.0 is the
newest PyPI release and all four ranges end at `last_affected 3.13.0` with no
`fixed` event. The floor-bump that closed the filelock cluster twice has no
target here, so the choice is between a permanently red gate and an exemption.
The dangerous version of that exemption is the easy one — `pip-audit
--ignore-vuln` for the four IDs, written into the workflow, where it also
suppresses the same IDs on any future orjson release that still carries the bug.

- **Key the exemption to the exact installed version, not the package.**
  `scripts/osv_audit_ignores.py` holds `{version: (ids,)}` and returns nothing
  for any other version, so a downgrade, a re-published wheel or a later release
  audits clean and the exemption dies with the version it was written for.
- **An exemption with no expiry is a policy change nobody voted for.** The
  review date lives beside the table, and a unit test fails once it passes, so
  the gate asks for a decision instead of silently keeping the hole.
- **Keep one copy of the IDs, next to the version.** The workflow calls the
  script and holds none of the advisory IDs; a test asserts that, because the
  copy in the workflow is the one that survives the fix.
- **Reproduce both directions before claiming the gate works.** On the real
  environment: `pip-audit --vulnerability-service osv --path <site-packages>` →
  `Found 4 known vulnerabilities in 1 package`; with the script's flags for
  3.13.0 → `No known vulnerabilities found, 4 ignored`; with any other version
  string the flags are empty. A green audit alone does not prove the exemption
  is narrow.
**Tags:** security, dependencies, ci

**Second use (2026-12-22, card t_03da2b77):** #449 dropped `orjson` by
removing the script and the workflow wiring along with it, and ten days
later a different package landed in the same spot: `pillow 13.0.0` carries
`CVE-2026-137940` (ImageMath integer division and modulo can trigger a
hardware exception), `introduced 0` through `last_affected 13.0.0` with no
`fixed` event, and 13.0.0 is still the newest PyPI release — so every PR
went red at the OSV step on an unchanged lock. The mechanism came back
restored, not reinvented: the same `IGNORES_BY_VERSION` keyed to the exact
version, the same `REVIEW_BY` with a test that fails after it, the workflow
still holding no advisory ID. The two fixable advisories found in the same
sweep (`docutils` 0.23.1, `transformers` 5.25.0) went to `constraint-dependencies`
instead, which is where a fixable advisory always goes. Before writing the
entry, the "a null `first_patched_version` can be a snapshot artefact" rule
was honoured the only way it can be: PyPI's newest release and the OSV range
were fetched again that day rather than trusted from the alert text.

## A hand-maintained copy of a release-computed value drifts, so delete the copy (2026-12-08)

**Pattern:** `.claude-plugin/plugin.json` carried a static `version`. The wheel's
version is computed by hatch-vcs from the git tag at build time, so the only
thing keeping the two equal was a human remembering to bump the JSON in the same
change that cuts the release. v0.3.0 shipped with the manifest at 0.2.0, v0.3.1
with it at 0.3.0 — both left `main` red on every PR (a guard test comparing the
two) and, worse, pinned everyone who installed the plugin to that release's
commit: `claude plugin update` reported "already at the latest version" while
merged fixes sat on `main`.

- **Two spellings of one version is a defect, not a chore.** A guard that
  compares them turns every release into a follow-up PR, and a guard that only
  warns lets the pin persist invisibly. Remove the second source.
- **Ask the consumer's documented contract before inventing a mechanism.** For a
  plugin installed from a git repository Claude Code documents omitting
  `version` and tracking the commit SHA — which is also what a project that ships
  from `main` wants. The "guard" only existed because the field did.
- **A test that depends on installed metadata hides the failure locally.** The
  stale shared venv said 0.3.0, so the suite passed on the developer machine and
  failed in CI (where `uv sync` reads the new tag). Reproduce by building the
  wheel from the tree (`uv build`) and installing it with `--no-deps --target`;
  that gives the real dist metadata without a second venv.

**Tags:** release, versioning, plugin, ci, packaging

## An artifact no test executes is the copy that ships broken (2026-12-08)

**Pattern:** the repo held two copies of the Claude Code nudge hook —
`installers/claude-code/indexed-suggest-mcp.sh`, exercised by the wheel smoke
job, and `.claude/hooks/suggest-mcp.sh`, which the plugin manifest ships and
nothing ran. The untested copy had drifted into emitting `permissionDecision:
"allow"` (auto-approving every Grep/Glob, including outside the project) and
into requiring `jq` where the reference copy needs only bash. Correcting the
manifest path is what made Claude Code finally load it — a latent fault became
live the moment the component was wired correctly.

- **Wire a shipped artifact to a test in the same change that ships it.** The
  manifest test named the hook file and checked that it existed; existing is not
  working, and a JSON-emitting script is cheap to execute in a unit test.
- **A copy without a test drifts toward the copy's own author's belief, not the
  reference.** Diff a duplicated script against its reference before shipping it,
  and pin the contract the test asserts (here: `additionalContext` only, exit 0,
  no external tool required).
- **Check the CI path filter when you add the test.** A test only runs on changes
  the workflow watches; `.claude-plugin/**` was watched, `.claude/hooks/**` was
  not, so a hook-only change ran no suite at all.

**Tags:** plugin, hooks, testing, ci, drift

## A process-wide default must never outrank per-request identity (2026-12-07)

**Pattern:** the scope resolver read `INDEXED_WORKSPACE` before the client's
MCP roots, and `indexed install <host>` writes that env into **every** host
entry — so a roots-capable client opened in another repository was pinned to
the repository the install happened to run in, and `roots/list` was never even
asked. The #345 invariant ("scope is a function of the request") broke not in
the protocol code but in the *precedence* between a process-wide default and
per-request identity.

- **The default and the instruction are different ranks.** `--workspace` is an
  instruction and wins over the protocol; an installer-written env is a
  default for clients the protocol cannot place and must sit *below* an
  answered roots list. "Authoritative when present" is only true once the
  source is actually reached.
- **A fallback that is always written stops being a fallback.** Once every
  installed entry carries the env line, any precedence that puts the env first
  is indistinguishable from deleting the roots path — pin the regression with
  a client that answers roots *while* the env names a different repository.
- **"Answered with nothing useful" is not an error.** Roots that answer but
  carry no definition continue to the next source; only *no source at all* is
  the named error. The fall-through moved the named-error tests: each needs a
  working directory without a definition, or the repo's own `indexed.toml`
  silently scopes them.

**Tags:** mcp, config, precedence, regression

## A chunk is a retrieval unit, so the chunker decides what can be found (2026-12-04)

**Pattern:** the dogfood scope (a wiki, the issue list, this repository) answered
"abstention floor" with `# --- the floor itself --------`, a three-line rule inside a
test file, at relevance 0.6857 — above every wiki paragraph (best 0.4458) and above the
document that explains the floor. The rule was emitted as its own chunk because the
walker flushes the non-semantic accumulator whenever a semantic node starts, so a
separator between two `def`s became a first-class vector. Mean-pooled cosine has no
length term: a text whose only content words are the query terms is a near-pure
matching vector, and a 250-token paragraph that *explains* the same thing is diluted by
the other 240 tokens.

- **Chunk boundaries are a retrieval contract, not a formatting detail.** Whatever the
  chunker emits competes for top-1 with equal standing; a fragment that carries no
  assertion of its own (a section rule, a banner) is context for what follows and
  belongs inside that chunk, not beside it. Folding is not tuning — no threshold, no
  score arithmetic, no knob.
- **A synthetic eval set cannot see the shape of a real corpus.** M2 is prose cases; it
  has no comment banners, no `# ---` rules, no path-only chunk 0. Measure the *chunk
  shape distribution* of the corpus the product is used on (here: 220 of 9 108 code
  chunks over 507 Python files in `src/` and `tests/` were comment-only, 2.4 %), not
  just its size.
- **Fix the definition before the number.** The floor (0.45) was innocent in this
  incident: the correct document scored 0.4458 because a *different* chunk outscored it,
  so lowering the floor would have admitted the banner too. When a top hit is junk, ask
  what produced the chunk before asking what threshold let it through.
- **Say what the fix does not do.** This removes 167 of those 220 separator vectors (163
  folded into the chunk they introduce, 4 punctuation-only rules dropped) and the junk
  top-1 on the affected query, but it does not lift a long prose chunk over the floor —
  the wiki still abstains on question-shaped queries. That is a separate, measured look
  at cross-collection score comparability, and it stays open.

**Tags:** search, chunking, retrieval, evaluation, honesty

## The document node is a hit until you decide it is not (2026-12-05)

**Pattern:** the same dogfood scope, a different synthetic node. Every document carries
a `chunk 0` whose entire text is its own path. Ask a question that names the file —
"abstention floor is not applied" — and that node is a near-pure vector (the query terms
*are* the name): relevance 0.7676, while the chunk that explains the floor scored
0.4315. Three results, three file paths, no text; the 52 chunks that could have answered
were all below the floor the path node cleared. The CLI already knew the shape
(`_is_content_free`, UX finding M1) but only demoted it in the *human top card* —
`--json`, MCP and the floor itself still counted a path as a hit.

- **A filter in one surface is a bug in the others.** The M1 fix made the human card look
  right and left the machine payload wrong; the first consumer to read `hits[0].text` gets
  a path. When a rule says "this is not evidence", it belongs in the shared projection
  (`core/result_identity`), called by the builder and the renderer, not in one of them.
- **Check what a test already promises before calling it a bug.** The first attempt
  removed the name node from the candidate set. That is a *regression*:
  `tests/system/test_path_independent_relevance.py` pins "filename search still works",
  and all four Build-and-System jobs failed on it. A synthetic node can be both a defect
  (it leads where a passage should) and a feature (it is how a name is searchable). Fix
  the position, not the existence.
- **Ordering is a product surface.** `hits[0]` is what a reader — and an agent — reads
  first, so "which hit leads" is worth a rule and a test of its own, separate from the
  ranking score. The fix is a stable per-document sort (passages first, name last), which
  leaves every relevance number, the document order and the floor untouched.

**Tags:** search, retrieval, payload-contract, honesty

## The process model decides where the latency lives (2026-12-03)

- **A benchmark that loops in-process cannot see a per-invocation cost, so a
  green board says nothing about a one-process CLI.** Every search test and the
  published benchmark paid `import sentence_transformers` once and then measured
  ~100 ms calls; the CLI pays it on *every* `indexed search`, and the product's
  real first search was 2.8 s warm-cache and 16.4 s cold. Before optimising or
  trusting a latency number, name the process model (long-lived server vs one
  process per call) — the same code is fine in one and 40× the work in the other.
- **A lazy import is not an optimisation for the command that always takes that
  path.** `load_model` already imported inside the function; `search` is exactly
  the caller that reaches it. Deferring the import only helps commands that never
  embed, so it cannot fix a cold *search*. Measure where the time goes before
  picking a mechanism: here 95% of the first search was one import.
- **An "optimisation attempt that always fails" is a defect, not a safety net.**
  `SentenceTransformer(backend="onnx")` was tried on every load, could not work
  (no `optimum`, and torch is imported by `sentence_transformers` regardless),
  and swallowed its own exception at DEBUG. A fallback must (a) not be on the
  path when it cannot work, or (b) log the reason at INFO for the ordinary
  absence and WARNING with the exception for a real fault. Silent is the one
  option that costs every user and tells nobody.
- **Replacing a runtime needs a parity net, not a speed net.** The ONNX backend
  reproduces the torch vectors to 1.8e-7 and ranks every pair identically, so the
  swap touches stored and query vectors; pin that in a test that compares the two
  runtimes on real texts, otherwise "faster" can drift into "different" with
  nothing red. A faster embedding is only a win if it is the *same* embedding.
- **A backend that reproduces half the model is a backend for half the models.**
  The ONNX export carries the Transformer only; pooling, a Dense head and
  Normalize are the repository's `modules.json`. Assuming mean pooling looked
  safe — every supported model pools by mean — and quietly excluded every
  Dense-head model (distiluse, LaBSE) from the fast path, where nobody notices
  because the torch fallback works and only the stopwatch suffers. Reproduce the
  declared modules in numpy, refuse what cannot be reproduced *exactly*
  (weighted-mean pooling, a GELU head, a `.bin`-only head), and put the parity
  net on the interesting shape: the head, not the graph.
- **A drop-in runtime must copy the caller's defaults, not just the arithmetic.**
  `SentenceTransformer.encode(normalize_embeddings=False)` and
  `HuggingFaceEmbedding(normalize=True)` are two different contracts over the
  same snapshot; one shared runtime served both with its own `True` default,
  which is invisible on models that ship a `Normalize` module and wrong on every
  model that does not — a vector space the parity net only catches if it runs on
  a pipeline without that module.
- **A dependency shared by two engines both of which are forbidden to import the
  other belongs in the lowest layer, not in whichever engine needed it first.**
  v1's embedder could not host the ONNX runtime without violating
  `core.v2 ↛ core.v1`, so it lives in `utils/` (`onnx_embedding.py`) and both
  load it; the alternative — duplicating ~120 lines of model plumbing — is how
  two engines drift apart.
- **A file added to the pre-fetch list reaches fresh installs only.** The export
  went into `_MODEL_ALLOW_PATTERNS`, so `indexed init` on a clean machine got it —
  and every existing cache kept the 3.2 s torch search, because `is_model_cached`
  short-circuits `ensure_model` and `--force` (a 178 MB re-download) was the only
  way out. When a pre-fetch becomes a dependency, ship the *upgrade* with it:
  detect the missing file and fetch just that one, from the command users already
  run, and let offline / corrupt / repo-publishes-none keep the old backend with
  an INFO line instead of failing.
- **A repair that only one command can reach leaves the user slow anyway.** The
  top-up in `indexed init` fixes the cache only for people who re-run `init`;
  the search path is where the cost is actually paid, so `load_model` /
  `build_embed_model` must be able to heal it too. Test it from a weights-only
  cache — a clean install never exercises the upgrade path.
- **A best-effort fetch on a per-call path needs a pin, a budget and a memory.**
  It runs inside a one-process search, so it (a) passes the cached snapshot's
  revision — an unpinned `snapshot_download` writes `main`'s file into a NEW
  snapshot and moves `refs/main` there, where the weights the cache predicate
  needs are missing, turning a 90 MB repair into a full re-download; (b) probes
  the endpoint with one bounded TCP connect first — the Hub client retried a
  refused connection five times and cost a search **27 s** on a dead network;
  and (c) records a miss next to the snapshot (TTL) because nothing in memory
  survives to the next invocation. Stub the fetch in every synthetic-cache test:
  an unstubbed one downloads 90 MB from the real Hub and still passes.
**Tags:** performance, embeddings, downloads

## A cache owned by a per-call object does not exist (2026-12-02)

- **A wrapper that builds a new service per call discards that service's cache inside one
  query.** `engine.search` → the functional wrapper → `SearchService(...)` per call meant the
  `_searcher_cache` (mmapped FAISS index + parsed document mapping) was created and thrown away
  inside a single search: 3 `faiss.read_index` calls per query on a 3-collection scope, and the
  MCP server re-read the whole index on *every* request while `mcp/server.py` said the cache
  "already provides the latency win". When a docstring claims a cache is load-bearing, count the
  constructions.
- **Wall clock cannot tell you whether a cache is alive; count the work.** At 25k chunks the OS
  page cache made the redundant reload look like a 0.12 s search, and a 2 s bound passed on
  broken code. Assert on `read_index` / constructor counts (2 searches must not be 2 reads) and
  keep a loose wall-clock bound as the coarse guard — a timing test on a small corpus is a test
  that cannot go red.
- **When a process-lifetime cache holds an index, invalidate on the manifest, not on time.** The
  searcher is keyed on `(collection, index, manifest.json mtime_ns + size)` — one `stat` per
  collection per query instead of a full reload, and `index update` can never be served stale.
- **A `--json` payload answers "is this source silent?" without guessing.** `sources[]` with
  `status: ok`, `hits: 0` and `top_suppressed_relevance` means *ranked and floored*, not
  *not ranked*; `issues` surfaced on 3 of 6 dogfood queries and its best hit missed the 0.45
  floor by 0.0012. Print the payload before blaming the collection.
- **A benchmark on authored documents does not price the command a user runs.** M2's 161 ms is a
  24-document warm-process *query*; the same scope as a user's cold CLI call is 3.4-6.3 s on
  1 075 documents, of which **~80-87 % is `import sentence_transformers`** (2.4 s of a 3.0 s
  process quiet, 6.4 s of 7.3 s at load 11) and 0.1-0.2 s is the weights. The weights are cheap;
  `torch` is not. Quote both numbers or neither.
- **Measure the scope the CLI resolves, not the facade's default.** `core.engine.search(configs=None)`
  enumerates *every* collection on disk — 14 here, including test fixtures — while the CLI resolves
  the three named in `indexed.toml`. A phase split through the facade timed 14 collections and
  looked like a slow search (1.4 s) when the CLI's first search is 0.28 s. Go through the entry
  point the user runs (or pass the same configs), and say which one you measured.
- **A cold-start reading made under load is not a retrieval measurement.** A reported 75 s search
  overlapped a background `index update`; the same search is 3.4-3.9 s cold on a quiet box, 4.8 s
  with all four vCPUs saturated, and 13-16 s with a cold page cache (13 s while an `index update`
  ran), with the retrieval itself ~0.04 s. Before
  optimising a slow search, split import / model / retrieve — and check what else was running.

## One environment per repo, and never sync it from a worktree (2026-12-02)

- **A card worktree is a project root, so `uv` gives it its own 5.4 GB venv.** Nothing runs
  `uv sync` for it; `uv run` in `.worktrees/<card>/` materialises `.venv` there on first use
  (`uv sync --dry-run` in a fresh worktree prints `Would create project environment at: .venv`).
  In a worktree, `exports="$(scripts/worktree-env.sh)" && eval "$exports"` first (capture, then
  eval: a bare `eval "$(…)"` swallows the helper's exit status): it exports `UV_PROJECT_ENVIRONMENT`
  pointing at the main checkout's `.venv`, `UV_NO_SYNC=1`, and `PYTHONPATH=<worktree>/src`, so
  `uv run --no-sync pytest` runs your source against the one environment.
- **Sharing an environment means any `uv sync` mutates it for every worker.** From a worktree,
  `UV_PROJECT_ENVIRONMENT=<main>/.venv uv sync` rewrites `_editable_impl_indexed_sh.pth` to that
  worktree (reproduced on a throwaway project: the path flipped to the worktree's `src`), and
  `uv sync --no-install-project` **uninstalls** the project outright — `--inexact` is what keeps
  it. Sync dependencies only in the main checkout; a dependency-changing branch uses
  `uv sync --no-install-project --inexact` and says so on its card.
- **A multi-GB worktree venv is mostly hardlinks, so `du` lies about what deleting it frees.**
  Measured 2026-12-02: three worktree venvs deduped 6.1 G, `~/.cache/uv` alone 5.6 G, both together
  6.4 G (the venvs add ~0.8 G), while the main checkout's `.venv` has link count 1 and is a real
  5.5 G copy of the cache — 12 G for the three parts together. `stat -c %h` on the biggest file
  answers "is this shared?"; `df` before and after, or one `du` over cache+venv together, is the
  only honest size.

## A default-config claim needs a clean environment (2026-12-01)

- **An exported `INDEXED__*` key silently replaces the default, so a
  "the default never reaches this path" report is only a defect until the
  environment is checked.** A report claimed the 0.60 abstention floor does not
  apply on a v2 collection; every surface abstained on `main`, and the reported
  payload came back byte for byte with
  `INDEXED__CORE__V1__SEARCH__MIN_RELEVANCE=0` exported in the shell (a build
  before #398 reproduces it too). Print the payload's own `min_relevance`, or
  read the resolved config, before concluding a model default never binds — and
  a default-config test must unset the override instead of inheriting the shell.
- **"Works at the shipped defaults" needs its own net, on the engine that is
  measured.** Every real v2 test ran with the floor switched off
  (`no_relevance_floor`), and the floor's own tests fed fake engine results, so
  nothing asserted that a default reaches a real v2 search. Pin the shipped
  configuration end to end, not only the argument-driven path.

## One knob, every surface (2026-12-01)

- **A config key plus one flag is not a per-call setting on the other surface.**
  The relevance floor shipped as `[core.v1.search] min_relevance` with a CLI
  `--min-relevance`, and MCP read only the config — so an MCP client that wanted
  the pre-floor behaviour for one query had to restart the server with a
  different env var. When a search knob decides what a caller *sees*, give every
  entry point the same override (the config key is the default, not the only
  input); a caller's need to loosen a floor for one call is a per-call need by
  definition.
- **Resolve the override once and report the value you applied.** `min_relevance
  is not None` (never truthiness — `0` is a real per-call opt-out) in a single
  helper used by every branch, and the payload carries that effective number, so
  a consumer cannot tell which surface set it. A branch that never searched
  (every selected source unusable) still reports the effective floor, not the
  configured one. Range checks at the tool boundary return the documented
  `{error, type}` envelope with the CLI's own sentence, because a tool call has
  no argparse and no exit code to reject a bad argument.

## Held-out retrieval evaluation (2026-11-30)

- **A gate that refuses because the change is the experiment needs the missing
  experiment, not a lower bar.** `Retrieval Baseline` was right to refuse a
  retrieval-configuration difference — comparing two revisions then measures
  two eras — but being right left a benchmarked default flip unmergeable. The
  fix is the measurement the gate lacked (the head's code under *both*
  configurations, same job, same machine), never turning the refusal into a
  warning. When a check blocks the only way to ship its own subject, add the
  comparison it is missing and keep the refusal for every case that still lacks
  it — including a "previous configuration" that the new code cannot express.
- **An abstention floor is a policy only after it is measured against both
  sides of the judgment.** On the 24-document M2 corpus, MiniLM scored an
  unrelated SAML question at 0.49 while a correct code answer scored 0.51 —
  no cosine floor separates those. The floor was raised to 0.60 and the report
  now states the recall it costs (three dense code answers) instead of
  presenting abstention as a free property of the model. Freeze the floor
  before comparing variants, then publish its cost with its protection.
- **An unanswerable probe must not name the absent thing where a document
  denies it.** "Which PostgreSQL version…" ranked the ADR that says "there is
  no Postgres" as a top hit under reranking: the negative case measured lexical
  overlap, not absence. Keep denial sentences out of the corpus, or the probe
  tests the retriever's ability to read negation, which a dense or cross-encoder
  ranker does not have.
- **A fusion score that is query-relative cannot abstain, so fusion must not own
  the floor.** RRF, min-max or z-score normalisation always gives the best
  candidate ~1.0, which is what makes the unanswerable probes score as high as
  the answerable ones. Keep the reported relevance on the absolute scale the
  floor was frozen on (cosine) and let the lexical list in as a *bounded* re-order
  term; measure that bound by finding the weight at which the closest negative
  probe crosses the floor (0.03 on the M2 set) and stay under it.
- **Before blaming the ranker, check whether the answer already ranks first.**
  On the M2 set dense put the answer at rank 1 in 22 of 22 slices with the floor
  off; every point of its 0.909-vs-0.955 gap came from the abstention floor, not
  from ordering. A benchmark that reports only pooled MRR would have produced
  the wrong fix (a better ranker) for the wrong problem (calibration).
- **A floor the evaluator applies is not a floor the product applies.** The M2
  harness post-filtered every payload by its frozen 0.60 floor and published
  "zero unanswerable leaks"; the shipped search applied no floor, so the same
  command returned all nine documents for a question nothing answered — and the
  published table described a configuration nobody ran. Rule: when a gate,
  threshold or filter lives in the evaluation layer, either ship the identical
  thing in the product path or label the number as harness-only. Pin the
  equality in a test (product default vs frozen golden constant), because two
  copies of one constant drift at the first re-measurement.
- **An absolute relevance floor is a policy, not a classifier — measure the band
  before shipping one.** On the 27-case golden set the answerable and
  unanswerable best-relevance ranges overlap (0.5121 vs 0.5938 with hybrid,
  re-measured after #403), so any value that leaks nothing also abstains on a
  real answer. Say which side the default picks and report the cost. Also
  measure the *input*: files chunks *used to* embed the absolute source path, so
  for a short document relevance moved with the temp-directory length (0.91
  short path, 0.58 long path for the same planted needle). A threshold
  calibrated on long documents then abstained on literal matches in short ones —
  check the engine's chunk text, not just the score, before blaming the model.
  **The input side is fixed on both engines** (#397 follow-up for v1, #403 for
  v2): each chunk is embedded from its content without the leading source-path
  line (`utils.provenance.embedding_text`, payload untouched), pinned end to end
  by a two-depth fixture on each engine (v1 0.8462/0.8462; v2 0.8604/0.6852 →
  0.8662/0.8662). Two habits survive that fix: when a floor suppresses a literal
  match, inspect the string you embed before re-fitting the floor; and know which
  engine the calibration corpus runs on — M2 measures engine 2, so a v1-only
  embedding fix leaves its numbers legitimately unchanged, and "re-measured,
  unchanged" there is evidence of scope, not of no effect.
- **When the node text *is* the payload, move the embedding, not the text.** v2's
  `TextNode.text` is what the product returns (`text`, `allChunks`, matched-chunk
  `indexedData`), so rewriting it to drop a source path would have been a
  user-visible payload change in a fix that is about vectors. Presetting
  `node.embedding` from the content-only string before the index sees the node
  keeps the payload byte-identical: LlamaIndex embeds only nodes whose
  `embedding is None` (`indices.utils.embed_nodes`). Do the same in the create
  *and* the incremental-update path *and* migration — a fix that only covers
  create leaves every later `update` re-embedding the old way.

## Model-acquisition failure surface (issue #210, 2026-10-19)

- **A failed model download must produce ONE typed diagnostic, never the
  dependency's own retry chatter.** `huggingface_hub` logs a WARNING per
  internal retry ("Retrying in Xs [Retry n/5]") and transformers' "does not
  appear to have a file named pytorch_model.bin" fires for ANY swallowed lookup
  (offline, unreachable hub, gated, or genuinely absent) — both are noise that
  misdirects the user. The fix is two-sided: floor `huggingface_hub` at ERROR in
  `utils/logger.py` (so default output is clean, `--debug` restores the
  timeline), and run our OWN bounded retry (`core/model_acquisition.py`,
  `MAX_ATTEMPTS = 3`) around the acquisition seam, wrapping the final failure in
  `ModelAcquisitionError` naming model, cache state, and a category-specific
  remedy. Retry only transient categories (network, 429); 401/403/gated and 404
  raise immediately — retrying an auth failure just delays the honest answer.
- **"Cached" must mean "loadable", so the cache predicate and the path the
  loader uses must be ONE function.** A weights-aware predicate
  (`is_model_cached`) that agreed with `_is_model_cached` still wasn't enough:
  `_resolve_snapshot_path` returned the FIRST non-empty snapshot, so a
  config-only residue (alphabetically first) was reported as a cached success
  while the weights lived in a later snapshot. `_select_cached_snapshot` is now
  the single source for both, and `load_model` loads that exact snapshot path
  offline. Test snapshot SELECTION, not just predicate parity.
- **`--force` must not delete the prior collection up front.** The v1 creator
  already builds aside and rename-swaps only on success, so the extra
  `clear([name])` in the force path destroyed a healthy index before the new
  build was known to succeed — a failed acquisition (or any failure) then lost
  the previously usable collection. Removed; the swap alone gives force its
  overwrite semantics atomically.

## Dependabot alert-cluster sweep (2026-10-26)

- **Group alerts by whether the package reaches the wheel, not by the
  `dependency.scope` GitHub reports.** Dependabot labelled `virtualenv`
  `scope=runtime` on every one of its 19 alerts even though it is dev-only and
  ships in no wheel; triaging by that field over-rates a dev tool above
  `aiohttp`. Resolve the actual dependency class from `uv.lock`/`pyproject.toml`
  before ranking by severity.
- **A single lock refresh plus `[tool.uv] constraint-dependencies` floors closes
  a whole cluster at once — and the floors are what stop it reopening.** One
  `uv lock` resolution moved 20 alerting packages past their first-patched
  versions; adding each floor alongside it means the next routine resolution
  cannot silently walk back below the fix. Without the floor the bump is a
  one-off that regresses on the next lock churn.
- **`first_patched_version: null` is a snapshot of the advisory, not a verdict
  on the range — re-check PyPI before writing accepted risk.** A null value means
  "no patched release existed when the advisory was published". Read the
  vulnerable range instead: if it is bounded above (`accelerate <=1.14.0`,
  `nltk <=3.10.3`), any later release above the bound clears the alert — both
  got one within days (1.15.0, 3.10.4) and resolved under the same constraints.
  Only an advisory whose range stays open above every published release is a
  genuine accepted-risk item, and that claim needs a version check, not a
  memory of the earlier null.
- **`pip-audit --vulnerability-service osv` is the cheap end-to-end proof that
  the lock sweep worked**, independent of Dependabot's alert state (which
  re-evaluates on its own schedule and can lag a merged fix by hours).

## Dependency lock reconciliation (2026-10-19)

- **Removing temporary resolver constraints can leave `uv.lock` metadata
  stale even when every selected package version is still valid.** After
  resolving with temporary entries in `tool.uv.constraint-dependencies`, run
  `uv lock` against the final `pyproject.toml` before `uv lock --check` or
  `uv sync`; the check correctly failed until that regeneration.
- **Use the repository's declared Python launcher for lockfile inspection.**
  A bare `python` is not available in this environment, and workspace lock
  entries have no `version` field; use `uv run python` and handle editable
  workspace packages explicitly.

---

## Core v2 rendering fixes (issue #187, 2026-09-03)

- **A `Text(...)` sink renders literally; a `console.print(msg, style=...)` sink
  parses markup — swapping which sink an error message flows through
  silently flips whether `rich.markup.escape()` is correct or actively
  wrong.** `print_error()` (`cli/utils/components/alerts.py`) builds a
  `Text(f"{icon} {message}")` and is markup-safe by construction — it never
  needs `escape()`. Routing `app.py`'s top-level `IndexedError` handler
  through it while *keeping* the pre-existing `escape()` call (correct for
  the old, markup-parsed `console.print` sink it replaced) produced visible
  `\[` in any message containing a bracket. Whenever a print call moves
  between a `Text()`-based helper and a raw markup-parsed `console.print`,
  re-derive whether `escape()` belongs there — don't carry it across
  unchanged. No test caught this because every existing case used
  bracket-free messages, making `escape()` a no-op; a markup-safety
  regression test needs bracket-bearing input to be worth anything.
- **A config-schema validator that eagerly transforms a value for internal
  use (e.g. glob → compiled-regex string) destroys the human-legible
  original if nothing else keeps it.** `FileSystemConfig.normalize_patterns`
  translated `"*"` to `fnmatch.translate("*")` at parse time so a later
  `_compile()` wouldn't need to; the translated string is what got persisted
  to the manifest and displayed. If a downstream consumer (`_compile()`
  here) can already re-derive the working form from raw text via the same
  try/except-translate fallback, the validator should validate and pass the
  original through unchanged — eager transformation for an internal
  consumer's convenience is a display-layer landmine when the same value is
  also user-facing.
- **A fixed-width label column (`ratio=1` against a `ratio=2` value column,
  or a flat `get_info_row_label_width()` constant) breaks two different ways
  depending on which side is fixed and which grows** — a short label
  (`"Engine"`) still eats disproportionate ratio-based width, starving a
  long value; a label longer than a flat padding constant
  (`"Included Patterns"` vs. the existing 10-char budget) jams straight
  against its value with no separator. Both surfaced in this feature (R2,
  R3) as two different instances of the same root problem: label/value
  column sizing needs to be either min-width-and-auto-grow (label) or
  terminal-derived-with-a-sane-cap (overall card), never a value picked to
  fit one observed case.
- **A helper-level unit test (asserts `get_detail_card_width()`'s return
  value, or a substring appears in output) can pass while the actual
  rendered scenario in `product.md` still fails.** R2's and R3's planned
  test scenarios ("renders on one line at a wide terminal", "aligned
  consistently with the rows around it") were never written as rendered-
  output assertions — only the width helper and substring presence were
  tested, which is exactly why CI stayed green while both requirements'
  literal acceptance criteria failed. When a requirement describes a visual
  outcome, the regression test must render the actual output and assert on
  its shape, not proxy through a helper's return value.
- **A full-suite run between units (not just each unit's scoped tests) is
  load-bearing, not a formality.** Task 2's fix changed `include_patterns`'
  persisted form; a sibling test in a file outside Task 2's stated scope
  (`tests/unit/indexed/connectors/test_from_manifest.py`) asserted the old
  form and only broke on the controller's own post-unit full run — every
  task-scoped review and test pass had missed it by construction (it wasn't
  in the brief's file list). Subagent-driven development's per-task reviews
  are necessary but not sufficient; run the full gate between units, not
  just at the very end.
- **The final whole-branch review's value is specifically catching
  requirement-vs-implementation gaps and cross-unit seams, not re-litigating
  what per-task reviews already approved.** All 4 Important findings here
  were things no single task's scoped diff could reveal: a fix that was
  locally correct but interacted wrong with a sibling function the task
  brief listed as "don't touch" (R2's width bump vs. R7's row layout, same
  file, different functions); a written acceptance scenario nobody had
  actually rendered end-to-end. Budget for this pass as mandatory, not
  optional polish, on any multi-unit feature.

## Version-dispatching facade seam (core-v2/1, 2026-07-19)

- **The default (`engine=None`) path IS manifest-authoritative — it detects, but
  tolerates corrupt/missing manifests.** Existing-collection ops (`update/clear/
  search/status/inspect`) call `detect_engine_version` on BOTH the default and
  the explicit path. `_resolve_existing_engine` wraps detection so that a
  readable manifest with an *unknown* marker raises `UnknownEngineVersionError`
  (fail loud, R1 — never a silent v1 fallback on either path), while a
  missing/corrupt/unreadable manifest is *swallowed* (`ValueError` → `continue`),
  falling through to the default engine so v1's own corrupt-collection handling
  is preserved byte-for-byte (status/inspect omit them; remove deletes them —
  the R6 concern, handled without sacrificing R1). This was the review fix: the
  first cut skipped detection when `engine is None`, which silently routed a
  `version:"3"` collection to v1. `status`/`inspect`/`search` enumerate on-disk
  collections when no names/configs are given so list-all is authoritative too.
- **`collection_exists` is the ONE exception — it stays engine-agnostic.** A
  filesystem existence probe is answered identically by either engine, so
  `engine=None` routes straight to the default WITHOUT detection: it must never
  fail loud (a corrupt or future-versioned collection still "exists"), or the
  create-gate/remove-fallback existence checks would break.
- **Retarget EVERY app-layer engine seam to the facade, not just the obvious
  ones.** The `update` command's lazy `__getattr__` still resolved
  `update_service`/`svc_status`/`inspect` from `core.v1.engine`; since the loop
  injects `engine=` into `update_wiring`, `update --engine` crashed with
  `TypeError` (v1's `update()` has no `engine` param). Grep every
  `from indexed.core.v1.engine import` above the facade when adding a selector.
- **Engine-routing errors must SURFACE, not be collapsed.** `run_update_loop`
  swallows per-collection failures (foundation/6 E8) — but `CoreError` subtypes
  (`EngineMismatchError`/`UnknownEngineVersionError`) are precondition failures
  whose messages carry the migrate remedy, so re-raise `CoreError` past the
  generic `except` to reach the CLI top-level handler (mirrors search/inspect).
- **A bad `[core] engine` value must fail loud, like the env path.**
  `resolve_engine_selector`'s `except Exception → default` silently downgraded a
  `[core] engine = "9"` typo to `"1"`. Narrow it: re-raise `ConfigValidationError`
  whose `.path == "core"`; keep the default fallback only for the genuinely
  absent/unregistered case (provider `KeyError`).
- **Route every op through one `_engine_impl(version)` indirection.** v1 returns
  `core.v1.engine.services`; v2 becomes a one-line import there. Keep it lazy
  (no heavy/LlamaIndex import at facade module top; facade import ≈ 0.17s).
- **CLI passes `engine=` only when the flag is set** (`**{"engine": flag} if
  flag else {}`). Existing command tests use fixed-signature fakes (e.g.
  `fake_svc_search`) that don't accept `engine=`; passing `engine=None`
  unconditionally would `TypeError` them. `engine=None` == not passing.
- **OQ-T1 resolved:** a scalar model (`CoreEngineConfig`, `engine: str`)
  registered at parent path `core` coexists with `core.v1.*`/`core.v2.*`
  subtables with no registry change — the flat `ConfigRegistry` + pydantic
  default `extra="ignore"` drops the sibling tables. Never set `extra="forbid"`
  on a parent-path model. Validate the value with a `field_validator`, not a
  `Literal` (a `Literal` field is fine too, but the extras must still be
  ignored at the model level).
- **Routing a lazy facade turns re-exported types into `Any` for ty.** After
  `mcp/tools.py` imported `SourceConfig` from `indexed.core.engine` (module
  `__getattr__ -> Any`), a previously-needed `# ty: ignore[invalid-argument-type]`
  became *unused* — remove such stale ignores to keep ty at 0 diagnostics.

---

## Architecture audit (2026-07-03)

- **Graph before polish.** Fix `core→connectors` and extract `indexed-protocols`
  before refactoring services or splitting command files. v2 depends on this.
- **App is the composition root.** Config registration, logging, connector wiring
  belong in `bootstrap.py` + `runtime.py`, never at library import time.
- **`resolve_collections_context()` is the only storage API.** Do not revive
  heuristics like “prefer local if non-empty collections dir”.
- **Singleton `mode_override` must rebuild.** `ConfigService.instance()` recreates
  when `mode_override` changes on a subsequent call; use `reset=True` in tests.
- **Migrate before delete.** Jira Server must use `UnifiedJiraDocumentReader`
  before removing deprecated wrapper modules in `/8`.
- **Registry lookup uses `cfg.type` verbatim.** Do not normalize `jiraCloud` → `jira`
  when resolving connector class — cloud and server connectors differ.
- **`localFiles` sets `sources.files.path`, not `.url`.** in `build_connector()`.
- **Lazy imports after `/5`.** Config classes live in `connectors.*.schema`; package
  `__init__.py` no longer re-exports them — update `create.py` `__getattr__` paths.
- **Empty dict is falsy for registry injection.** `build_connector(..., registry={})`
  falls back to full registry — pass a partial dict with a dummy entry to test unknown types.

---

## Audit remediation (2026-07-05)

- **Verify a gate actually runs.** The documented `uv run mypy src/` never
  executed (no root `src/`), so a branch's mypy debt shipped unguarded — including
  2 real bugs. Gate is `uv run mypy apps/indexed/src packages/*/src`; scope success
  to **0-new on touched files**, never tree-wide green (mypy isn't strict; ~230
  pre-existing untyped-def errors). Baseline the count before editing.
- **One `missing_wiring_error(component)` for DI gaps** (`indexed_config.errors`) →
  `"<component> must be injected by the app layer; see indexed.bootstrap"`. Never
  hand-roll the string; it was copied across 4 core sites + a dead app copy.
- **Factory type aliases live in leaf `factories/_types.py`** (imports only
  `DiskPersister` + protocols — downward). In `services/models` they'd re-introduce
  a services↔factories cycle. Real reader/converter element types (not `Any`)
  cleared 15 mypy errors for free.
- **Keep `update_collection_factory` lazy in `_update_one`.** `collection_service`
  ← `create_collection_factory` ← `documents_collection_creator` ← `services/__init__`
  is a cold-import cycle; hoisting the factory to module load re-enters it. "Trim
  the stale comment" meant fix the comment, keep the lazy import.
- **A public API whose only callers are its mocks is dead.** `core.v1.Index.update()`
  raised on every real call (DI made its factories required, never injected); its
  one prod caller discarded the result. Removed from `__all__`.
- **Assert behaviour, not existence.** `__name__ == 'X'`, `hasattr`, `assert x is
  not None`, `assert mock.set.called`, CWD-relative paths prove nothing. Use `is`,
  `isinstance` vs `@runtime_checkable` protocols, `assert_called_once_with`, and
  anchor test roots to `Path(__file__).resolve().parents[N]` + a zero-files guard.
- **A CI guardrail needs a negative test.** The import-graph gate's `FORBIDDEN`
  omitted `indexed` (so `core→indexed` passed silently) and `_package_for_path`
  ignored its `root` (inert under fixtures). Test that a synthetic bad edge IS caught.

---

## General (from AGENTS.md)

- Lazy-load heavy ML imports inside functions, never at module top level.
- Coverage is measured on installed packages — run `uv run pytest -q --cov=src`
  from project root.
- Spec drift is the main failure mode — update `docs/spec/` in the same cycle as code.

---

## `is_verbose_mode()` is unreliable at command-function top

**Context:** `create.py` connector commands hoisted the storage indicator to the top
of each function. The original check (`if not is_verbose_mode():`) always returned
`False` there because `setup_root_logger` (which sets the global log level) only runs
inside `execute_create_command`, later in the flow.

**Lesson:** At command-function top, check `verbose` and `log_level` params directly.
`is_verbose_mode()` is only reliable after `setup_root_logger` runs. Tests that mock
`is_verbose_mode` directly pass regardless of timing — they don't expose this bug.

**Fix pattern:** Extract one predicate over the params and reuse it for *every*
pre-setup gate — the storage indicator *and* the connector-heading guards — so they
stay consistent (an `--log-level=INFO` run must suppress both, or neither):
```python
def _is_pre_setup_verbose(verbose: bool, log_level: Optional[str]) -> bool:
    return verbose or (log_level or "").upper() in ("INFO", "DEBUG")

# indicator + `if not _is_pre_setup_verbose(verbose, log_level):` heading guards
```
Pre-setup `logger.info(...)` lines stay gated on `is_verbose_mode()` — they genuinely
cannot fire before `setup_root_logger`, so that check is correct, not a bug.

---

## Share credential-guard helpers, never duplicate them

**Context:** The origin guard block (`is_same_origin` + warning + `return None`) was
added identically to 3 separate reader methods. Any future change to the warning
string or return contract requires touching all three in sync.

**Lesson:** Extract a `warn_if_off_origin(url, base_url) -> bool` helper in the
shared module (`_url_guard.py`). Call sites reduce to a single-line guard:
```python
if not warn_if_off_origin(url, self.base_url):
    return None
```

---

## Loguru module-level import is fine; the lazy-import rule is ML-only

**Context:** Review flagged that loguru was imported at module level in some files
and lazily in others, questioning consistency.

**Lesson:** CLAUDE.md's lazy-import rule targets `sentence-transformers`/`torch` only
(500ms+ penalty). Loguru is a lightweight logger — module-level import is correct and
consistent with `apps/indexed` usage. Lazy-import loguru only inside isolated
connector methods where the import itself is fine either way (no performance cost).

---

## Jira Cloud attachment URLs are intentionally off-origin

**Context:** Applying the origin guard to `AsyncJiraCloudDocumentReader` silently
dropped all Cloud attachments. Jira Cloud serves `att["content"]` from
`api.media.atlassian.com` — off-origin relative to `*.atlassian.net` base URLs.

**Lesson:** When applying a credential-guard to a family of readers, audit each for
CDN/proxy patterns. Cloud APIs often serve content from off-origin CDNs; the threat
model there is different (URLs come from the API, not user-controlled). Exclude
deliberately and document why.

---

## Same-origin checks must compare port, not just scheme + host

**Context:** `is_same_origin` originally ignored the port entirely, so
`https://host:8443/...` matched a `https://host` base and credentials would still be
sent to a different service on the same host. The permissive behavior was justified as
"base URLs rarely store a port."

**Lesson:** Compare the **effective** port — normalize a missing port to the scheme
default (443/80) — instead of dropping it. That keeps `https://host` ≡ `https://host:443`
(the reason ports were skipped) while correctly rejecting non-default ports. A different
port is a different origin for credential purposes; fail closed.

---

## Behavior-net harness (foundation/1, 2026-07-07)

- **Warm the engine via `import core.v1.engine.services` first.** The engine has a
  cold-import cycle (`documents_collection_creator` imports `services.models` →
  `services/__init__` → `collection_service` → `create_collection_factory` → back to
  the creator). In a fresh process, importing a factory / creator / searcher
  **directly** fails cold; importing the `services` **package** first resolves it.
  Any test that touches the engine outside the CLI must warm that import first
  (`tests/characterization/test_lifecycle_cloud.py`, `test_known_bugs.py`). This is
  the same cycle foundation/7 removes by breaking the engine→services upward import.
- **Stub HTTP at the `read_documents` boundary; run FAISS + embeddings for real.**
  The cloud lifecycle nets build the real reader+converter and patch only the HTTP
  client (`jira…Jira`, `confluence…requests.get`, `outline…requests.post` +
  `httpx.AsyncClient`). Drive create via `create_collection_creator`, update via
  `create_collection_updater(manifest_connector_factory=…)`, inspect via
  `InspectService.status`, remove via `collection_service.clear`. A shared mutable
  doc-list backs the stub so `add_update()` grows the source for the update leg.
- **Known-hit, not "no error".** Assert a *specific* document is the top hit and that
  a *different* query ranks a *different* document first. That is what proves recall
  and is exactly what the pruned mechanism tests could not assert.
- **Config isolation patches `Path.home()`**, so the default HF model cache can
  change unless an unchanged `HF_HUB_CACHE` or `HF_HOME` takes precedence. Pin the
  resolved absolute `HF_HUB_CACHE` before model setup and tests that isolate HOME.
- **Verify red bug-specs fail for the RIGHT reason.** Run them with
  `pytest --runxfail --tb=line` and confirm each fails on a genuine assertion about
  the desired behavior (or the bug's own exception) — never a spurious
  `AttributeError`/`ImportError`. A spec that xfails on a typo never flips to xpass
  when the bug is fixed, so it silently stops guarding.
- **Prune only net-covered mechanism tests; promote when unsure.** Registry-membership
  `test_init.py` clones were replaced by one behavior-focused
  `test_connector_registry.py` (public `get_connector_class`/`list_connector_types`)
  before deleting them — "promote into the net, then delete", never delete-first.

---

## Search recall fixes (foundation/2, 2026-07-07)

- **A cross-package layering rule can be honored without duplicating the model.**
  `indexed-parsing` must not import `indexed-core` (its own `CLAUDE.md`), but the
  chunkers still need the embedder's real token window. Resolution: the embedder
  (`SentenceEmbedder.max_seq_length`) stays the single **dynamic** source of truth
  (reads `self.model.max_seq_length` live); `indexed-parsing` gets its own
  `_model_window.py` with a **documented, hardcoded** `DEFAULT_MODEL_MAX_SEQ_LENGTH
  = 256` that must track the embedder's default model. It loads a `transformers`
  tokenizer directly (a third-party ML lib, not "core engine") for real token
  counting/splitting — lazy-loaded exactly like the existing Docling/tree-sitter
  imports in that package. Two numbers, one documented link between them, no
  forbidden import.
- **`HybridChunker` was already the right token-aware chunker** — the
  `DoclingParser` docstring claimed it, the code used `HierarchicalChunker`
  (heading-only, no size bound) instead. Docling's default tokenizer for
  `HybridChunker`/`get_default_tokenizer()` is `sentence-transformers/all-MiniLM-L6-v2`
  itself, so it lines up with this project's default embedding model out of the
  box — build a `HuggingFaceTokenizer(tokenizer=..., max_tokens=...)` explicitly
  with `local_files_only=True` rather than relying on the library default, which
  calls `hf_hub_download`/`AutoTokenizer.from_pretrained` without it (an
  unnecessary network attempt even when cached). Needs the `docling-core[chunking]`
  extra (`transformers` + `semchunk`) — add it to the owning package's
  `pyproject.toml` even if the workspace venv already has it transitively.
- **Real token-bounded splitting beats char-per-token heuristics.** A
  `chars ≈ tokens * 4` estimate is not a safe upper bound for punctuation/number-
  heavy text (logs, code, CSV) — it can undercount tokens and still emit an
  oversize chunk. Split (paragraphs → lines → words → hard char slices) using the
  real tokenizer's count at each level; only fall back to a char-based slice for a
  single unsplittable run with no whitespace at all.
- **FAISS `IndexFlatL2` over-fetching is nearly free.** Its search cost is
  dominated by the O(N·d) distance computation against every vector; asking for
  `k=N` instead of `k=15` barely changes wall time (confirmed against a 10k-vector
  benchmark fixture). This makes "over-fetch the whole index, group, then cap" a
  cheap and robust fix for top-k starvation — no tuning a multiplier constant, no
  risk of an unlucky corpus defeating it — at the documented <100k-doc scale;
  bound it with a ceiling constant for the pathological large-index case.
- **Filter-before-truncate needs the truncation moved, not just reordered.** The
  searcher enforces `max_docs` internally (needed to fix starvation); to let
  `_filter_by_score` backfill filtered-out slots, the caller must ask the searcher
  for `max_docs * OVERFETCH_FACTOR` candidates when a threshold is active, filter
  that wider set, THEN slice to the real `max_docs` — truncating to the final
  count before filtering discards the very candidates that would have backfilled.

## MCP freshness/errors & dead config sections (foundation/6d, 2026-07-07)

- **`resolve_collections_context(mode_override=...)` used to silently wipe
  registered config specs — now fixed at the root.** It calls
  `ConfigService.instance(mode_override=..., reset=mode_override is not None)`
  — `reset=True` unconditionally replaces the singleton (fresh, empty
  `ConfigRegistry`) any time a non-None override is passed, even when the
  override is identical to what's already active. Every knowledge command
  calls this *after* the app callback's `register_app_config`, so a bare
  reset silently dropped every registered spec for the rest of that command —
  including `FaissIndexer._resolve_embedding_batch_size()`, which fell back to
  its hardcoded 128 default in `--local` mode (the mode create/update/tests
  actually use) instead of honoring `core.v1.embedding.batch_size`.
  **Root-cause fix (this task):** `resolve_collections_context` now calls
  `register_app_config(config_service)` itself, right after obtaining/resetting
  the singleton and before returning the `CliContext` — `register_app_config`
  is idempotent (plain dict registration), so this is free for the already-hot
  path and restores the specs for **every** caller (create/update/search/
  inspect/remove/MCP) in one place instead of leaving each caller to guess it
  needs a defensive re-register. `search.py::_load_search_config`'s per-call
  `register_app_config` re-register (the original 6d workaround) has been
  removed as redundant — it now just binds directly, relying on the runtime
  fix. **Do not reintroduce the per-caller defensive re-register pattern**
  for callers that go through `resolve_collections_context`; only call sites
  that build their own `ConfigService.instance()` *without* going through
  `resolve_collections_context` (e.g. `mcp/cli.py::run_impl`, which resolves
  config before any storage-mode override) still need their own explicit
  `register_app_config` call. The remaining "is this settable-but-unread
  knob truly dead" audit for `core.v1.indexing` / the rest of
  `core.v1.embedding` is unchanged — still deferred to foundation/7-9.
- **Two console-output test patterns coexist in `search.py` and don't compose.**
  Some tests monkeypatch `search_cmd.console` (a module-local rebinding) and
  capture via a fake `.print`; but `print_error`/`print_warning` (from
  `utils.components.alerts`) hold their own reference to the *real* shared
  console, so patching `search_cmd.console` never captures their output. To
  assert on `print_error`/`print_warning` calls, patch the name in the calling
  module's namespace instead — `patch.object(search_cmd, "print_error")` — not
  the console object.
- **A settable-but-unread config knob isn't automatically "dead" everywhere.**
  E12 named three sections (`core.v1.indexing`, `core.v1.embedding`,
  `core.v1.storage`) as registered-but-unread. Only `embedding.batch_size` was
  wired into the engine (`FaissIndexer.index_texts`, replacing the hardcoded
  64) because the brief scoped it explicitly and it's a single, low-risk read.
  `core.v1.indexing` (chunk_size/chunk_overlap) and the rest of
  `core.v1.embedding` (model_name/provider/dimension/device) remain registered
  but unread by design — wiring chunk_size risks colliding with foundation/2's
  token-window chunking (which now sizes off the model directly, not this
  config), and wiring model_name is a bigger factory-selection change outside
  this unit's remit. Left as a known residual for whoever does the
  config-architecture pass (foundation/7-9): delete or wire them then, backed
  by the full picture rather than a narrow bugfix task.
- **`ConfigService.set_overlay()` is the right tool for config-dependent unit
  tests.** It's in-memory only (never touches disk), so a test can register a
  spec and set a value without a `tmp_path`/`monkeypatch.chdir` dance — just
  `svc.register(Model, path=...)` then `svc.set_overlay("path.key", value)`.

## Foundation bug-batch closeout (2026-07-07)

- **Additive manifest keys keep old collections loadable (F2).** To add
  `createdTime` without breaking byte-compat: write the new key ONLY in the
  brand-new-collection branch of `__create_manifest_content`; the update branch
  spreads `**existing_manifest` first, so an old manifest without the key
  round-trips untouched and readers use `manifest.get("createdTime")` → `None`.
  Never add a key on the update path (it would rewrite every existing manifest).
- **Guard zero-padded / non-finite words before numeric coercion (F5).**
  `_coerce_value` must not mangle string-typed config values: reject leading-zero
  runs (`^[+-]?0\d`) and non-finite words (`nan`/`inf`) BEFORE `json.loads`/
  `float()`, so `"001"`→`"001"` and `"nan"`→`"nan"` while genuine numerics still
  coerce. Report the real index FILE byte size via `os.path.getsize()` (not the
  FAISS `ntotal` vector count) and compute `avg_doc_size` from the `documents/`
  folder only, excluding the index (F1/F3).
- **Loguru config leaks across CliRunner invocations in one test process.** The
  CLI configures loguru once per process (guarded by `_LOGGING_CONFIGURED`); in a
  test process many `CliRunner` invokes share it, so a command that installs a
  stdout log sink (`create`) leaks it into a later command whose diagnostic logs
  then corrupt stdout (an inspect-error line prepended to `--simple-output`
  JSON), making output assertions order-dependent. Production runs one process
  per command, so it only bites tests. Fix: an autouse conftest fixture that
  `loguru.remove()`s sinks and resets `utils.logger._LOGGING_CONFIGURED = False`
  after each test. Same class of leak as the `simple_output` module global —
  reset both.
- **`url.endswith(".domain")` on a full URL is incomplete-substring sanitization
  (CodeQL `py/incomplete-url-substring-sanitization`, HIGH).** The Atlassian
  Cloud discriminators in the Jira/Confluence readers did
  `base_url.endswith(".atlassian.net")` on the raw URL, so
  `https://evil.com/x.atlassian.net` was misclassified as Cloud (would route
  credentialed requests off-host). Fix: a shared `is_cloud_host(url)` in
  `connectors/_url_guard.py` that extracts the host via the existing
  `_client_host` (the urllib3-accurate authority parse) BEFORE the `.endswith`
  check, with a scheme-less bare-host fallback for back-compat. Always parse the
  host first — the parsed-host form is both correct and what the scanner
  recognizes as sanitized; a bare-string `endswith`/`in` on a URL is not. Mirrors
  `create.py::_is_cloud`. Editing a line CodeQL already (heuristically) flags
  re-fingerprints it as a *new* PR alert even when the edit makes it safer —
  expect the "1 new alert" to be the line you just touched.

---

## Typed data contracts live in the `protocols` leaf, not `core` (foundation/7, 2026-07-08)

- **The typed models (`Manifest`/`ConvertedDocument`/`Chunk`/`CollectionSearchResult`/…)
  belong in `packages/indexed-protocols/src/protocols/models.py`, NOT
  `core/v1/models.py`.** The feature spec's overview (tech.md §1) originally
  placed them under `core.v1`, but that contradicts its own edge list (§5):
  `connectors`/`config`/`protocols` may not import `core`, yet
  `protocols/connectors.py` must reference `ConvertedDocument`/`Manifest` (the
  converter returns `ConvertedDocument`) and readers/converters live in
  `connectors`. `scripts/check_import_graph.py` encodes exactly this
  (`"protocols": {"core", "connectors", "indexed"}` forbidden). The leaf is the
  ONLY import-legal home. `SourceConfig` already lived there — fold the rest in.
  Spec corrected in the same cycle (tech.md §1, tech-core.md).
- **Byte-stability = declare fields in on-disk key order + `by_alias=True`.**
  Pydantic `model_dump(by_alias=True)` emits declared fields in definition order,
  then `extra="allow"` extras in insertion order. Match the writer's key order
  field-for-field and the re-serialized JSON is byte-identical. Assert it with
  `json.dumps(model.to_disk()) == json.dumps(raw)` (order-sensitive), not just
  dict `==`.
- **Optional-key round-trip: pop, don't `exclude_none`.** The manifest's
  `createdTime` is CREATE-only (absent on older collections). A global
  `exclude_none=True` would also drop a legitimately-null *reader* field and
  break byte-stability. Instead dump normally and `pop("createdTime")` only when
  it's `None`. (For `Chunk.metadata`, where no null-valued sibling exists,
  `exclude_none=True` is safe and keeps chunk 0 metadata-free.)
- **Corrected protocols make a mismatch a mypy error.** `DocumentReader` now
  declares `get_number_of_documents`/`read_all_documents`/`get_reader_details`
  (what the creator actually calls) instead of the fictional `read_documents`
  (zero callers). Verify the property with `MYPYPATH=packages/indexed-protocols/src`
  — a standalone `mypy` run on a file outside the configured path silently treats
  `protocols` as `Any` and reports a false "Success".
- **Break the engine→services cycle at the import, not with a lazy import.**
  `documents_collection_creator.py` imported progress types upward from
  `core.v1.engine.services.models`; point it straight at `protocols` (the leaf)
  instead. That removes the cycle the old lazy imports worked around.

---

## Facade + composition switchover (foundation/8, 2026-07-08)

- **One `from_manifest` per connector kills core's per-type branches.** The
  update path was two injected factories + an `if connector_type == "localFiles"`
  branch in core + a 180-line app-layer `_populate_*`/`os.environ` apparatus. It
  collapses to a single `ManifestFactory = Callable[[Manifest, str], ConnectorRun]`
  that dispatches to `registry[m.reader.type].from_manifest(...)`. Core calls it
  once for every source. The empty-query R6.5 fix and the Outline cutoff (an
  in-memory overlay now, not an `os.environ` side-channel) live inside each
  connector's `from_manifest`.
- **The core facade at `core/v1/engine/__init__.py` uses lazy `__getattr__`, not
  eager re-exports.** Eager `from .services import ...` in the package `__init__`
  would fire the full services import on ANY `core.v1.engine.*` submodule import
  and can reintroduce cold-import cycles. A `__getattr__` that imports `services`
  on first attribute access keeps submodule imports cheap and warms in the right
  order. The app imports core ONLY through `core.v1.engine` (never
  `services`/`factories`/`core`), so a v2 engine is a drop-in behind the same
  names over the same disk format (R2).
- **`composition.py` is the single wiring site** — it folds in the old
  `bootstrap.py` + `runtime.py` + `connector_wiring.py` and hands the facade two
  REQUIRED callables (`connector_factory` create-time, `manifest_factory`
  update-time). No `Callable | None` + `missing_wiring_error` on the happy path;
  omission is a `TypeError` at the call site. Keep connector/core imports lazy in
  it for <1s startup.
- **Mocking `sys.modules["core.v1.engine.services"]` no longer intercepts app
  imports that go through the facade.** `from core.v1.engine import X` resolves
  via the engine package's `services` attribute (set once the real module is
  imported), so a sys.modules patch is order-dependent and false-passes in
  isolation. Patch the facade attribute instead:
  `patch.object(core.v1.engine, "X", mock, create=True)`.

---

## Read-mostly config was already achieved; verify before refactoring (foundation/9, 2026-07-08)

- **R3 (config.toml is user-owned) was already true before foundation/9 started.**
  The overlay work in foundation/4/6/8 (`set_overlay` for create-time CLI args,
  `from_manifest` for update-time queries) means create/update/search issue ZERO
  runtime `config_service.set()`/`save_raw()` calls — grep confirms it. ASSESS
  before refactoring: the win here was locking the behavior in with a regression
  test (`tests/system/test_read_mostly_config.py`: `sha256(config.toml)` byte-
  stable across the update seam), not new code.
- **The two functional-wrapper singletons (`search_service`/`inspect_service`
  `_default_service`) re-created on every `collections_path`-bearing call**, so
  the CLI/MCP never reused them anyway. Removing them and building a per-call
  `SearchService`/`InspectService` is behavior-preserving (the real cache is
  per-instance searcher reuse; a long-lived server holds its own instance). Tests
  that `@patch(..._default_service)` become `@patch(...SearchService)` +
  `mock_cls.return_value`.
- **Scoped, not skipped: the `ConfigService.instance()` → `get_config()/reload()`
  rename + path/mode resolver consolidation were deferred.** The self-replacing
  singleton's actual harm (dropping registered specs on `reset`) was already
  fixed at the root in foundation/6d; what remains is a cosmetic API rename across
  ~86 call sites (63 in tests) and structural resolver de-duplication. An 86-site
  refactor with no behavioral payoff is the wrong thing to attempt unattended as
  the last unit — R3's requirement is met without it. Documented as a follow-up.

## Simplify (Feature 14, 2026-07-10)

- **Mask secrets on the returned VALUE, not just the queried key.** `config get
  --simple-output <section>` leaked nested `api_token` in cleartext because masking
  checked `_is_sensitive_key(key)` on the queried dot-path (a section like
  `sources.jira` isn't itself "sensitive") and then dumped the whole dict. A
  machine-readable dump must recurse into nested dicts and mask each sensitive leaf
  (`_mask_sensitive_raw`), exactly as `config list` does — reuse the recursive masker,
  never a flat leaf-key check, for any command that can emit a subtree.
- **Verify a symbol is actually dead before deleting; "phantom generality" premises
  go stale.** The audit's simplify/2 DELETE-LIST called the indexer registry/factory
  phantom generality, but post-Foundation `get_indexer_config`/`indexer_factory` are
  the live path that resolves the embedding model (3 supported models) from the
  persisted indexer name, and `manifest.indexers[]` is a byte-stable on-disk contract.
  Deleting the factory would inline duplicated construction at four call sites (an
  anti-simplification) and risk collection-load compat. Recon each delete-list item
  against the CURRENT tree; defer with a documented rationale when the premise is wrong.
- **Aspirational LOC targets can be unreachable under a feature's own non-goals;
  extraction ≠ deletion.** Simplify's "~6k src / ~8k tests" clashed with its
  "no v2 rewrite, no functionality removal" non-goals — the app/connector/config
  layers are real functionality, and most of the CLI shrink was extraction into
  services (better structure, same total LOC). Gate on the real measured baseline
  (`check_sizes.py`: src ≤23k, tests ≤29k) to prevent regrowth, and report the gap
  honestly rather than assert a number only a rewrite could hit.
- **Collapsing to one package surfaces namespace collisions.** The app's CLI
  `config/` command and the `indexed_config` package both wanted `indexed.config`;
  resolved by merging them (config package modules + `config/cli.py` coexist under
  `indexed.config`, with the CLI file exempted from the config-package purity edge).

## mypy → ty migration (2026-07-12)

- **A stricter type checker earns its keep by finding real bugs, not just noise.**
  Full replacement (mypy → `ty`, pinned exact version, no baseline-carry) surfaced
  47 diagnostics; most were genuine — `List[str] = None` on a dataclass field,
  `.get()` on an `atlassian.Jira.jql()` call whose own stub declares `Optional[dict]`,
  `isinstance(result, Exception)` after `asyncio.gather(return_exceptions=True)`
  missing `BaseException` subclasses like `CancelledError`, and `typer.get_current_context`
  — a function that doesn't exist on the installed typer version, silently swallowed
  by a bare `except Exception: pass` at both call sites (should have been `click.get_current_context`).
- **Protocol structural conformance needs positional-only params when implementations
  rename them.** `DocumentConverter.convert(self, doc: Any)` failed to match every real
  converter (which use `document`) until `doc` was marked positional-only (`/`) —
  without it, structural matching requires the parameter name to match too.
- **Don't fight an intentionally dynamic pattern with a static duplicate.** `mcp/tools.py`
  derives its source-type whitelist from `SourceConfig`'s own Literal via `get_args()`
  specifically so it can't drift from the model; a static checker can't see through
  that indirection. Suppressed with `# ty: ignore[...]` and a comment, not a second
  hardcoded literal list that could itself drift.
- **A stub declaring a name doesn't mean the runtime module exports it.** `loguru`'s
  `.pyi` declares `Message`, but `loguru/__init__.py`'s `__all__` is just `["logger"]`
  — importing `Message` at runtime raises `ImportError`. Stub-only names must be
  imported under `TYPE_CHECKING` (safe here because the file already has
  `from __future__ import annotations`), never at module top level.
- **ty has no baseline/diff mode** — every touched *and* untouched file must pass,
  unlike mypy's 0-new-on-touched-files/~206-baseline policy this project used before.
  Third-party SWIG/no-stub gaps (faiss, docling's `format_options` dict key, requests
  needing a `types-requests` dev dependency it never had under mypy) still need
  per-line judgment: fix the real ones, suppress the library-stub ones with a reason.

## Release versioning is tag-driven (2026-07-12)

**Lesson:** The GitHub Release **tag** is the version. Nothing is pre-bumped in a
PR. `pyproject.toml` carries `dynamic = ["version"]` + `[tool.hatch.version]
source = "vcs"`, so hatch-vcs reads the tag at build time and the repo stores no
version string at all. There is no `sync_version.py` and no "tag == pyproject
version" guard — the tag is the only source of truth.

**Why:** The maintainer doesn't know at PR-merge time whether a merge will be
released, so pre-bumping the version in the PR (Model A) is impractical.

**Superseded (2026-08-13):** the original design tagged at release time and then
*backmerged* the bump — a job that ran `uv version --no-sync <tag>` on a fresh
`main` checkout and pushed `chore: release <tag> [skip ci]` straight to `main`.
It never worked once. Its first execution (v0.0.7, run 11) was rejected with
`GH013: - Changes must be made through a pull request` — the `main` ruleset
forbids direct pushes, and `secrets.GITHUB_TOKEN` is not a bypass actor and
cannot be made one by any `permissions:` block. `main` sat at `0.0.5` while PyPI
served `0.0.7`.

**Rule:** *don't write state back to a protected branch from CI.* Derive it
instead. Every workaround (PR-per-release + auto-merge, App-token ruleset bypass)
adds a secret or a hole in branch protection to maintain a value that a build can
compute from the tag it already has. If CI wants to push to `main`, that is the
signal the value shouldn't live in `main`.

**Corollary — a derived version needs the git history it derives from.** Any job
that builds or installs the package checks out at `fetch-depth: 0`. Measured on a
depth-1 tagless checkout: hatch-vcs resolves to `0.0.0.postN+g<sha>` with only a
`UserWarning: … is shallow`, and both `validate_wheel.py` and
`twine check --strict` still pass. A wrong version that goes green is worse than
a build that breaks, so the release job also asserts the built dist filenames
carry the tag version. A tree with no `.git` at all is a separate case: it raises
`LookupError` and needs an explicit `fallback_version`, or building from GitHub's
source tarball breaks.

**And a measured figure is only true for the config it was measured under.** The
number above was first recorded as `0.1.dev1+g<sha>` — correct under the default
`guess-next-dev`, stale the moment the scheme changed to `post-release` one
commit later. Re-measure before restating, and treat "Measured:" in this file as
a claim that has to survive the next config change, not a fact that ages well.

**Scheme:** `version_scheme = "post-release"`, so off-tag builds read
`0.0.7.post4+g5d98c95` — anchored on the last tag. The setuptools-scm default
(`guess-next-dev`) invents `0.0.8.devN`, which lies whenever the next release
isn't a patch bump — and since the version is chosen at release time here, it
cannot know. Don't let the version scheme predict a decision the maintainer
hasn't made yet.

---

## `test_e2e_search_collection` is order-dependent, not deterministic

**Context:** Full-suite run (`pytest -q --cov=src`) failed this test with
`IndexError('list index out of range')` inside a CLI search call; the same test passed
standalone. Deleting unrelated `.benchmarks/*.py` scripts was ruled out as the cause
(no import references, files never on the `--cov=src` path).

**Lesson:** `tests/benchmarks/test_e2e_performance.py::test_e2e_search_collection` leaks
shared state from an earlier test in the full run (likely collection/FAISS index state).
Treat a full-suite-only failure here as this known flake before assuming a real
regression — but still confirm by running the test standalone before shrugging it off.

---

## `!dir/` doesn't un-ignore files inside it — need `!dir/**`

**Context:** `.benchmarks/.gitignore` had `*.json` / `!baselines/`, meant to keep
`.benchmarks/baselines/*.json` trackable. Once the benchmark action started staging
a baseline commit on the PR branch itself (see tech.md § CI Benchmarking), every run
failed to stage it: `git add` errored "paths are ignored by one of your .gitignore
files" — the job still passed (push failures are non-fatal) but baselines silently
never updated.

**Lesson:** Negating a directory (`!baselines/`) only un-ignores the directory entry;
files inside are still matched by an earlier broad pattern (`*.json`) unless the
negation also covers them (`!baselines/**`). `git check-ignore -v <path>` shows the
matching rule for untracked paths and catches this directly; still confirm end-to-end
with `git add`/`git status`, since that's what CI actually runs.

## Core V2 build via subagent-driven development (2026-07-19)

- **One agent per task — never re-dispatch a "dead" agent without confirming death.** Transcript
  file size/mtime is NOT a liveness signal (three agents showed a frozen 118-byte transcript while
  two were actively editing 250k+ tokens of work). Reliable liveness = `SendMessage` result:
  "Message queued … at its next tool round" = ALIVE; "had no active task; resumed from transcript"
  = was DORMANT (now revived). Or watch the working-tree diff hash over ~70s (changed = editing;
  but a pure *reading* phase changes neither tree nor runs a build, so a tree-diff "stall" can be a
  false positive — confirm with SendMessage). A false-death re-dispatch put 3 agents on one tree; the
  cooperative agents self-detected and stood down, and the full gate arbitrated a clean merge — but
  it cost ~1.5h. Stand down / kill the prior dispatch BEFORE re-dispatching.
- **Subagents that launch the verify gate with `run_in_background` and end their turn go DORMANT** —
  work committed-or-not, report unwritten, no auto-resume. Brief every implementer: "run the gate in
  the FOREGROUND; do NOT end your turn until you have committed AND written the report." Revive a
  dormant one with `SendMessage`.
- **The CI benchmark action pushes baseline commits (`chore(benchmark): update baseline … [skip ci]`)
  onto the PR branch itself**, so the next push is a non-fast-forward. `git fetch && git rebase
  origin/<branch>` before each push (the baseline JSON touches disjoint files — clean rebase).
  *(Superseded 2026-10-27: a PR benchmark run holds `contents: read` and cannot push at all — see
  tech.md § CI Benchmarking. Local rebases are still needed for ordinary concurrent pushes.)*
- **The whole-branch review catches cross-UNIT gaps no per-unit review can.** Migration created the
  `<name>.v1-backup` convention (unit 4) but collection-discovery lives in units 1/2, so the default
  `migrate` left the backup as a discoverable + searchable phantom v1 collection (duplicate hits)
  until `--purge-backup`. Lesson: the discovery-exclusion regex must exclude EVERY reserved sibling
  dir, not just `.tmp`/`.trash` — it is now `\.(?:tmp|trash)-\d+|\.v1-backup$` at BOTH sites
  (`core/engine.py`, `core/v2/_common.py`). Keep the two sites byte-identical.
- **Manifest-authoritative routing must detect on the DEFAULT (no-`--engine`) path too**, or an
  unknown `version` marker silently falls back to v1 (R1 violation). Detect per collection; let
  `UnknownEngineVersionError` propagate (fail loud), but catch the collection-level `ValueError`
  (corrupt/missing manifest) and fall through to the default engine so v1's own omit/handle behavior
  is byte-preserved.
- **Build-aside staging dirs must be named pid-FIRST** (`<name>.tmp-<pid>-<hex>`), not bare-uuid-hex —
  the `\.(?:tmp|trash)-\d+` discovery-exclusion needs a DIGIT right after `-`; a hex prefix starting
  with a–f (≈37.5%) escapes it, so a create/update killed mid-build could leave a phantom collection.
- **v2 incremental update must embed with the collection's RECORDED model** (`manifest.engine.
  embedding.model`), never the configured default — else new vectors land in a different embedding
  space than the existing index. `create` uses the configured model (new collection); `update`/
  `migrate` reuse the recorded one.
- **LlamaIndex `TextNode.ref_doc_id` is read-only** — set the upsert/delete linkage via
  `node.relationships[NodeRelationship.SOURCE] = RelatedNodeInfo(node_id=doc_id)`; `delete_ref_doc`
  keys on the SOURCE relationship (proven by a real `SimpleDocumentStore` round-trip). Docstore
  per-doc content-hash upsert (skip unchanged, delete+re-embed changed) gives R5 incrementality.
- **Native `HuggingFaceEmbedding` was ADOPTED** (not an own BaseEmbedding adapter): same
  SentenceTransformer + HF cache as v1 → 1:1 relevance, zero re-download. Import it FUNCTION-LOCALLY
  (the integration imports torch at module top). For zero-network-when-cached, pass `cache_folder` +
  `local_files_only=True` when the model is cached (no `HF_HUB_OFFLINE` env mutation).
- **R6 for formatters**: gate the cross-engine cosine unification (`sim = 1 − d²/2` for v1) on "a v2
  collection is present" — v1 results carry no `scoreKind` key, so a v1-only search's output stays
  byte-identical (no new `relevance` field, unchanged ascending sort). Cross-engine value comparison
  only kicks in for mixed views.
- **MCP v2 e2e must run OUT-OF-PROCESS** (spawn the server as a real stdio subprocess) — the in-process
  FastMCP client + llama-index + torch segfaults (exit 139).
- **The repo's `spec` skill (`validate.sh`) is a private-repo skill unavailable in an unauthorized
  session** — a `spec_check.py` frontmatter+link proxy was used; the real validator must be run by
  the maintainer in an authorized env. Commit signing is also impossible here (no key) → the stop-hook
  "Unverified" nag is cosmetic; authorship is already `Claude <noreply@anthropic.com>`.

## Core-v2 e2e testing (2026-07-19)

- **LlamaIndex embeds `node.get_content(metadata_mode=EMBED)`, which PREPENDS all
  `node.metadata` to the text before embedding.** The v2 adapter set engine-owned
  metadata (`source_id`, the full file `url`, `modified_time`, `chunk_number`,
  `collection`) but never `excluded_embed_metadata_keys`, so every v2 vector was
  the embedding of `"source_id: …\nurl: file:///…\n…\n\n<chunk text>"` — NOT the
  chunk text. Measured: true cosine("authentication","auth.py")=0.5791 (v1 recovers
  it exactly via `1−d²/2`), but v2 returned 0.2430 = cosine of the metadata-prefixed
  text. This broke R8 (v2 relevance ≠ v1) and R11 (mixed ranking systematically
  favored v1) while every unit test stayed GREEN and CodeRabbit approved the scoring
  logic — only an end-to-end score comparison against ground truth caught it. Fix:
  `node.excluded_embed_metadata_keys = list(node.metadata.keys())` in `adapter.to_nodes`
  (metadata still available for retrieval; embed text = chunk content alone). Lesson:
  any adapter that sets node metadata MUST exclude it from the embed text, and vector
  quality needs an e2e relevance check, not just green unit tests.
- **Normalize the engine selector (`1/2/v1/v2`) at EVERY entry point, not just the
  CLI flag.** `--engine v2` worked, but `INDEXED__CORE__ENGINE=v2` and
  `config set core.engine v2` both crashed create ("engine must be '1' or '2'") —
  the `v1/v2→1/2` normalizer ran only on the flag path, while `CoreEngineConfig`'s
  validator (which the env/config paths hit at construction) rejected the friendly
  forms. Fix: normalize inside `CoreEngineConfig._check_engine_value` (accept
  `1/2/v1/v2` case-insensitively, store canonical `"1"`/`"2"`), so flag, env, and
  config all agree. Replicate the mapping inline (config must not import the CLI layer).
- **`config set` writes values unvalidated** — `config set core.engine v2` persisted
  `engine = "v2"` and then every later command crashed on load. Validate model-backed
  keys at write time (`config/commands/` is import-exempt, so it can construct the
  model to validate) so a bad value is rejected before it bricks the tool.
- **`config get <key>` for a defaulted key should show the effective default, not
  "Key not found"** — but resolve it WITHOUT `ConfigService.bind()`, which validates
  the ENTIRE config and would make a single-key read fail on any unrelated bad section.
  Read the model's field default directly (`CoreEngineConfig().engine`).

## `create` skipped the existing-engine check the other routed ops share (#185, 2026-08-29)

- `core.engine.create()` validated only the *requested* selector
  (`_validate_engine(engine or _DEFAULT_ENGINE)`) instead of resolving against the
  target's on-disk manifest like `update`/`clear` do via `_resolve_existing_engine`.
  Re-running `create` on an existing collection with no (or a conflicting) `--engine`
  silently dispatched to the default/requested engine, build-aside-and-swapped the
  whole collection directory, and destroyed the other engine's index — no error, no
  warning beyond a generic "already exists, overwrite?" prompt that never mentions
  engines. `docs/spec/tech.md` already documented the correct contract ("an explicit
  selector may only confirm [the manifest] or fail with `EngineMismatchError`");
  the code just didn't implement it for `create`, and no test exercised `create`
  against an *existing* collection with a conflicting/absent engine to catch it.
  Fix: `create` now extracts names from `configs` and calls the same
  `_resolve_existing_engine(engine, names, collections_path)` the other routed ops
  use — manifest wins for existing names, selector still picks the engine for
  genuinely new ones. Lesson: every routed op in a version-dispatching facade needs
  its own existing-collection regression test, even when the pattern is "obviously"
  shared — a facade with N routed callables needs N call sites verified, not just
  the ones that happen to already have tests.

## Consolidated 8 Dependabot/pre-commit dependency PRs (2026-08-30)

- **`.pre-commit-config.yaml`'s `ty` hook rev had already drifted from the
  `ty==` pin in `pyproject.toml`** (config at `v0.0.58`, pyproject pinned
  `0.0.69`) before any of this round's bumps — the "keep this rev in step"
  comment next to the hook was not enforced anywhere. When bumping an
  exact-pinned dev tool, grep for every OTHER place that pins the same
  version (pre-commit hook revs are the usual suspect) and update them
  together; a comment asserting two files stay in sync is not a guarantee.
- **`sentence-transformers` 6.0.0 renamed `get_sentence_embedding_dimension()`
  to `get_embedding_dimension()`** (old name kept as a deprecated shim,
  `FutureWarning` only — not a hard break). It doesn't fail tests, so a
  green suite can still ship a newly-introduced deprecation warning from a
  dependency bump. Grep test output for new warnings after any ML-library
  bump, not just the pass/fail count.
- Dependabot leaves range-constrained deps (`>=` floors) untouched in
  `pyproject.toml` and bumps only `uv.lock`; it only touches `pyproject.toml`
  for exact pins (here: `ty==`). Replicating N dependabot PRs by hand is
  `uv lock --upgrade-package <name>` for each package plus the one exact-pin
  edit — no floor bumps needed to reproduce the same resolution.

## Core v2 discoverability, issue #188 (2026-09-01)

- **Rich silently swallows bracketed `[...]` text inside a Typer `help=`
  string.** `--rerank`'s help text named its config key as `[core.v2.rerank]`;
  Rich's console markup parser treats `[core.v2.rerank]` as a style tag and
  drops it from rendered `--help` output entirely — no warning, no error, the
  text just vanishes. The codebase already defends against this on the
  *print* side (`rich.markup.escape` calls in `app.py`, `search_render.py`,
  `inspect.py`), but the *option-declaration* side (`typer.Option(help=...)`
  strings) had no equivalent guard, and no existing test asserted the
  rendered text contained the config key — only that the flag name did. A
  neighboring option (`--limit`) had already worked around this by writing
  its config key unbracketed (`core.v1.search.max_docs`); that's the
  established convention now. **Rule: never write a bracketed
  `[dotted.config.key]` inside a `typer.Option(help=...)` string — either
  drop the brackets or escape them (`\[...]`), and any test for a `--help`
  string that names a config key should assert the key text itself appears
  in rendered output, not just the flag name.**
- **Click gives a child `Context` its parent's `ctx.obj` by identity, not a
  copy** — confirmed empirically, not just by reading Click's source.
  Adding a `--engine` option to a Typer *group* callback (`index create`,
  sitting between the root app and its 4 leaf subcommands) and having it do
  `ctx.ensure_object(dict); ctx.obj["engine"] = normalize_engine_selector(v)`
  writes into the exact same dict the root app's own `--engine` callback
  populates — so a downstream reader that already does
  `get_context_value("engine")` picks up the group-level write with **zero**
  other code changes. This makes "add a flag at an intermediate level of a
  Typer app tree" cheap: mirror the root callback's write pattern exactly
  (guard on `isinstance(value, str)` so an unset flag never clobbers a value
  set at an outer level with `None`), and the existing read-side plumbing
  just works. Don't invent a new resolution tier or thread a new parameter
  through every intermediate function — the shared `ctx.obj` slot is already
  the mechanism.
- **A CONFIRMed unit's tech.md fix shape can under-cover its own product.md
  requirement's literal text.** R1's binding requirement prose said
  `--engine` MUST show in *both* `index create --help` (the group) and
  `index create files --help` (the leaf); the unit's Given/When/Then
  scenarios only spelled out the leaf case, and the CONFIRMed tech.md fix
  shape implemented only the leaf. Five per-unit reviews (each correctly
  checking the diff against its own brief) couldn't catch this — the gap
  only showed up at the final whole-branch review, reading product.md's
  requirement prose directly rather than the narrower scenario blocks.
  Lesson: a final whole-branch review should re-check implementation against
  the *requirement text*, not just re-verify each unit's own scenario
  blocks — a scenario can under-specify its own MUST statement.
- **Subagents repeatedly backgrounded the full `pytest` run and ended their
  turn instead of waiting for it, despite explicit instructions not to.**
  3 of 5 unit implementers and once during the final fix wave did this in
  this session, even with the dormancy lesson already documented below
  (Core V2 build, 2026-07-19) and repeated explicitly in every dispatch
  prompt. Detecting it is cheap (`git status` for uncommitted work + a
  missing report file), and `SendMessage` to the same agent ID reliably
  resumes it with full context — no work was lost across 4 revivals. Given
  how often this recurs, treat it as an expected step in every dispatch's
  handling, not an anomaly: check for dormancy before assuming a "DONE" or a
  suspiciously terse completion message is real.

## GitHub connector build via subagent-driven development (2026-09-05/07)

- **A spec written before a package-layout collapse drifts in specific,
  checkable ways — verify each claim against the real tree instead of
  trusting the file list.** `docs/spec/features/github-connector/{plan,tech}.md`
  (authored pre-Simplify, 2026-06-24) still pointed at
  `packages/indexed-connectors/...`/`packages/indexed-core/...` (single
  package `src/indexed/` since Feature 14), instructed adding `github` to a
  `CONFIG_REGISTRY` that Feature 14 deleted, and told implementers to add
  `github` branches to `collection_service.py`/`update_collection_factory.py`
  — neither file has ever had per-connector branches for **any** source; both
  are fully registry/protocol-driven (`CONNECTOR_REGISTRY`/`NAMESPACE_REGISTRY`
  + each connector's own `from_manifest`). Two research passes against the
  real tree caught this before implementation started, corrected it in the
  plan document's own "Corrections to the spec" table, and this task (Task 9)
  propagated the fix back into `docs/spec/` itself — a spec correction is only
  real once it lands in `docs/spec/`, not just in a superseding plan file.
- **The same "path-key defaults to `url`" assumption was hardcoded in three
  separate places, and got caught one site at a time instead of all at
  once.** `create.py:210` (the CLI's config-override write) was the only site
  this plan's own brief flagged going in; task-level review (Task 8) found a
  second, independent hardcoded `"url"` lookup at `create.py:86` (reading a
  configured host back out of `config.toml`) that the brief never mentioned;
  the final whole-branch review found a third at
  `composition.py::build_connector` (writing `sources.github.url`
  unconditionally, "currently inert" but the same bug class). All three
  existed because every other connector's `base_url_or_path` really does
  write to a `.url` config key — GitHub is the first connector to break that
  pattern (it writes `.host`) and files already had (`.path`), so the
  assumption was baked in three times over before anything forced a second
  connector-family review. Fixed generically: one `PATH_KEY_REGISTRY: dict[str,
  str]` in `connectors/registry.py` (`get_source_path_key(connector_type)`),
  read at all three sites instead of the string literal. Lesson: when a
  hardcoded assumption is found and fixed at one call site, grep for the same
  literal (`"url"` string writes/reads keyed by connector type) across the
  whole layer before calling the bug closed — the brief itself only caught
  one of three.
- **Subagent dormancy recurred in a new shape: an implementer that correctly
  ran the full gate in the foreground still went dormant afterward.** During
  Task 6 (registry/composition wiring — the highest-blast-radius task in this
  plan), the implementer finished its verification run and ended its turn
  saying it would "wait for a Monitor notification" before reporting done —
  but no Monitor notification is ever delivered to a subagent in this
  environment, so it never resumed on its own. This is the same dormancy
  pattern already documented above (Core V2 build, 2026-07-19) — an agent
  ending its turn expecting an event that only a top-level session receives —
  just triggered by a different rationalization (an unfulfillable
  wait-on-notification instead of a backgrounded pytest run). Detected and
  resolved the same way: `SendMessage` to the same agent resumed it with full
  context, no work lost, one revival. Reinforces the existing lesson rather
  than adding a new mechanism — check for dormancy on ANY subagent that ends
  its turn expecting to be woken by something this environment doesn't
  deliver to subagents, not just the backgrounded-pytest case already named.

## Core v2 engine routing fixes (issue #186, 2026-09-06)

- **A resolver's bare `except Exception: return Default()` conflates two
  failure modes that need opposite handling.** `resolve_engine_selector`
  already established the split; `core/v2/_common.py`'s three config
  resolvers (`resolve_embedding_config`/`resolve_search_config`/
  `resolve_rerank_config`) did not — an out-of-range value that `config set`
  accepts (it only warns, e.g. `core.v2.search.score_threshold = 5.0`) fails
  `ConfigService.bind()`'s pydantic validation and surfaces as
  `ConfigValidationError`, but the bare `except Exception` swallowed it and
  silently returned the default on every search, with zero signal that the
  configured value was never applied. Only a genuinely unregistered spec
  (`Provider.get()`'s plain `KeyError`, a legitimate case for direct/test
  callers that never called `register_app_config`) should degrade to the
  default. Fix: catch `ConfigValidationError` first and `raise`, keep the
  broad `except Exception: return Default()` beneath it for the true
  "can't read" case. Any resolver shaped `try: ... except Exception: return
  Default()` is a candidate for this same split — read fine but invalid
  must fail loud; can't read/unregistered may still degrade.
- **A verbatim-duplicated helper is best fixed by extraction, not by
  patching one copy.** `_unified_relevance`/`_HIGHER_IS_BETTER` existed
  identically in both `mcp/formatting.py` and
  `cli/knowledge/commands/search_render.py`. By the time the actual bug
  (an unbounded rerank logit bypassing the `[0,1]` cosine scale) was found,
  the two copies' docstrings had already drifted apart independently —
  different comment style, one citing a PR review the other didn't — even
  though the arithmetic itself was still byte-identical, proof a duplicated
  pair starts drifting before anyone notices, not only after. Since the
  logic was pure arithmetic with no `core.v1`/`core.v2` dependency, the fix
  extracted it to a new leaf module (`utils/relevance.py`) that both `cli`
  and `mcp` import, rather than fixing the bug in one copy and leaving the
  other to diverge further. When duplicated logic has no layer-specific
  dependency, prefer extraction to a shared leaf module over a matched pair
  of edits.

## Final-review fix pass on issue #186 (2026-09-07)

- **"Fail loud" and "re-raise on `ConfigValidationError`" are not the same
  contract — a re-raise needs its own scope check too.** The 2026-09-06 fix
  above (catch `ConfigValidationError` first and `raise`) was itself too
  broad: `ConfigService.bind()` validates the WHOLE registered config in one
  pass, so a bad `[mcp]` value made all three `core/v2/_common.py` resolvers
  raise even though none of them touch `[mcp]`. The narrower fix checks
  `exc.path` against the resolver's OWN registered path (`"core.v2.
  embedding"`/`"core.v2.search"`/`"core.v2.rerank"`) before re-raising, and
  falls through to the default for anyone else's section — matching the
  existing `config get`-on-a-single-key precedent
  (`config/commands/get.py`). The lesson generalizes: whenever a re-raise is
  keyed off an exception TYPE alone but the underlying validator can fail for
  reasons unrelated to the caller's own concern, key the re-raise off the
  exception's own identifying field too, not just its type.
- **The old "an unknown version always fails loud" contract (2026-07-19
  entry above) has SPLIT, not been overturned.** `create`/`update`/`clear`
  (via `_resolve_existing_engine`) still fail loud on an unrecognized
  manifest `version` — that guidance still applies to them unchanged. But
  `search`/`status`/`inspect` (via `_group_names_by_engine`, added
  2026-09-06 for this same issue) now OMIT an unrecognized-version
  collection from its batch instead of aborting the call. Read-path
  batch ops and mutating single/multi-collection ops earned different
  contracts here — check which family an op belongs to before assuming
  "fails loud" still holds branch-wide.
- **A dict-returning batch op should surface a per-item failure as data, a
  list-returning one can't.** `search()` returns `Dict[str, Any]` keyed by
  collection name, so an omitted collection is now merged back in as
  `{"error": <message>}` — the same convention already used by
  `core/v2/retrieval.py` and v1's `search_service.py` for a per-collection
  failure inside a batch. `status()`/`inspect()` return plain `List[...]`
  with no per-item slot to carry that in, so they still purely omit (logged
  warning only) — this is a real, deliberate asymmetry the return type
  forces, not oversight.

## Weights-blind model-cache check bricked embedding (2026-09-25)

- **A "model is cached" check that counts any file in a snapshot dir as
  cached bricks every embedding op after ONE interrupted download — the
  check must require the weights file.** HuggingFace hub only symlinks a
  snapshot file once its blob completes, so an interrupted download leaves
  config/tokenizer files in the snapshot with NO
  `model.safetensors`/`pytorch_model.bin` (the weights sit in `blobs/` as
  `.incomplete` forever). The old `is_model_cached`/`_is_model_cached`
  ("any snapshot dir with any entry") read that residue as cached, pinned
  `local_files_only=True`, and the offline load then died on the missing
  weights — reproduced deterministically against a fixture cache
  (`fix/embedding-cache-check`). Both engines' checks now require an
  existing `model.safetensors`/`pytorch_model.bin` in a snapshot (v1
  `model_manager.is_model_cached`, v2 `embedding/local._is_model_cached`;
  the parity test keeps them in lockstep), so a partial cache now goes
  online and hub resumes the download instead.
- **transformers' "does not appear to have a file named
  pytorch_model.bin or model.safetensors" is a lie about the cause — never
  surface it raw or debug from it literally.** `modeling_utils` raises it
  whenever `cached_file` returns None with
  `_raise_exceptions_for_missing_entries=False` — which happens for
  offline mode, an unreachable hub, a gated repo, OR a genuinely absent
  file; the message always says "no file named". In the 2026-09-25 incident
  the network was fine and the repo had the weights — the hub lookup was
  swallowed during a tool-reinstall window and the message sent the debug
  hunt in the wrong direction. Wrap model-load failures at the boundary
  with actionable context (model name, cache dir, `indexed init` remedy) —
  v2's `build_embed_model` now wraps OSError/ValueError into `CoreV2Error`
  for exactly this reason.

## Env-fragile unit tests behind the pre-push gate (2026-09-25)

- **FORCE_COLOR in the environment flips Rich recording consoles into
  forced-terminal mode, which auto-detects width and DISCARDS an explicit
  `width=` — pin `force_terminal=False` on any width-pinned recording
  console.** Rich's `Console` reads `FORCE_COLOR` (rich/console.py:964;
  WaveTerm sets it) and treats the console as a forced terminal; a forced
  terminal auto-detects its size and the explicit `width=` never applies, so
  `RichConsole(record=True, width=100)` rendered at 80 on captured stdout
  and the card's engine descriptor wrapped to a second line.
  `TestDetailCardDescriptorFitsOnOneLine` failed exactly this way locally
  while passing on CI (no FORCE_COLOR) — 22/22 pass with
  `env -u FORCE_COLOR`. Width-sensitive tests must pass
  `force_terminal=False`; content-only tests that already pass
  `force_terminal=True` are unaffected (width detection doesn't change what
  text renders).
- **`ConfigService` resolves its workspace from `Path.cwd()`, so any test
  that writes the session-sandboxed HOME config must also chdir to a clean
  cwd — a repo-root `./.indexed/config.toml` otherwise flips storage mode
  to LOCAL and shadows it.** `load_raw()` reads exactly ONE config.toml for
  the resolved mode, and the conftest sandbox only patches `Path.home()`,
  not the cwd; with a real gitignored `./.indexed/config.toml` in the repo
  root, `TestResolverValidationFailsLoud`'s invalid TOML in the sandboxed
  HOME config was never read (no raise) — passing on CI (no local config)
  and failing on any machine that has one. `monkeypatch.chdir(tmp_path)`
  (an autouse class fixture) is the hermetic pattern; the local-config-wins
  behavior itself is the correct config priority chain, not a bug.

## Evidence that is asserted, not checked (2026-10-29)

- **A line reference in a judgement is not evidence until something resolves
  it.** The eval case set records an `answered_by` anchor per judgement, but the
  tests only asserted the field was non-empty, so six `lessons.md` references sat
  +27 lines stale — pointing at blank lines and unrelated lessons — with every
  gate green and a review selling them as the justification. Resolve the anchor
  mechanically (file in the pinned corpus, line in range, line non-blank, file
  one the case judges relevant); a parser in the test suite is cheaper than the
  review that eventually finds it.
- **A run knob with an `Optional` default of `None` is recorded as "unset", and
  "unset" never compares equal to the explicit default.** One otherwise identical
  run then reports `incomparable` against its own baseline. Pin the type to the
  value it means (`bool`, not `Optional[bool]`) and assert the whole recorded
  config in the reproduction test, not just the model name.

## CI-only gates are not in the pre-push hooks (2026-09-26)

- **`scripts/check_imports.py` and `scripts/check_sizes.py` run only in CI —
  they are absent from `.pre-commit-config.yaml` and the pre-push hooks, so a
  branch can pass every local gate the hooks run and still open a red PR.**
  The pre-push gate runs pytest + ty + ruff + wheel build; the size gate
  (`TEST_LOC_MAX`/`SRC_LOC_MAX` in `check_sizes.py`) and the import-graph gate
  are separate CI steps, so a test-heavy branch silently breaches a LOC
  ceiling and only learns it from the PR's "Check size gates" step. Run BOTH
  scripts explicitly in every local gate matrix (and every dispatched task
  brief) alongside the hook-covered gates; a "green locally" claim that omits
  them is not evidence the PR is green. The fix shape when a ceiling is
  breached is trim boilerplate first (one-line docstrings, a shared layout
  helper, inlined scenario comments — never weaken an assertion or drop a
  scenario), then bump with a precedent comment last.

## Neutralise a bot's write with the token, not with its own knob (2026-10-27)

- **Grant the CI job `contents: read` and a commit-pushing action simply cannot
  move the file; every in-action switch that looks like a disable is only a
  heuristic.** `pytest-bench-action` exposes `update-tolerance` (drift % that
  triggers a baseline commit), but the same `should_update` path also fires when
  the comparison is skipped for a hardware mismatch (exit 3) and when the base
  branch has no baseline yet — cases no tolerance value reaches. Meanwhile the
  push itself needed `contents: write`, so dropping that scope is the guarantee
  and the tolerance is only log hygiene. Prefer the permission boundary over the
  tool's own off-switch; state in the workflow comment which one is the
  guarantee so nobody re-grants write "because the action needs it". (Since
  2026-12-26 the `bench` job has write on purpose: saved results decide nothing.)
- **A composite action owns the job's git checkout, so a later step inherits
  whatever it left behind.** The benchmark action does its own `checkout` at a
  hardcoded `fetch-depth: 2`; a step after it can still branch, commit and
  force-push (`git checkout -B <branch>` works from its detached HEAD) but must
  not assume tags or history. That also makes the action's non-PR "Save
  baseline" step usable as a refresh primitive: on `workflow_dispatch` it
  rewrites `baselines/main.json` in the workspace and (its update path being
  `pull_request`-only) never pushes it — the following step just has to land
  that one file through a reviewed PR, since a branch-protected `main` rejects a
  bot push even for a bot's own commit.
- **A guard that forbids a change outright needs one sanctioned door, or its
  remedy cannot converge.** `baseline-guard` forbids a code PR from rewriting
  `main.json`; once the benchmark job lost write scope, the guard's "restore the
  file and re-run" advice became satisfiable for the first time — but the
  baseline then had no way to move at all. The door is "a PR that changes
  nothing but that file": the invariant worth keeping is that no gate decision
  is made against numbers the same PR writes, and a baseline-only PR cannot
  violate it. Keep the door narrow (paths other than the one file still fail)
  and say in the message which door is sanctioned. Then close the second hole a
  "nothing but that file" rule leaves open: a DELETION also changes nothing
  else, passes the empty-`others` test, and lands main with no baseline — after
  which every run logs "No baseline found ... skipping cross-branch comparison"
  and passes, so the gate is disarmed while all its checks are green. Require
  the file to exist at HEAD before opening the door; a refresh *rewrites*, it
  never removes.

## Retrieval evaluation review (#265, 2026-10-30)

- [workflow] Discover optional paths and JSON keys before reading them. Repeated
  guessed filenames, absent worktree environments and assumed review-envelope
  keys caused avoidable failed commands. Inspect anchors and the working diff
  after a failed multi-file patch; insert tests at complete function boundaries.
- [testing] Temporary Git fixtures must disable inherited signing and hooks.
  Clear Git's repository-local environment before fixture setup. Pre-push hooks
  export GIT_DIR; git init can otherwise reinitialize the caller's repository
  and set core.bare=true despite a temporary cwd. Verify the caller's config
  remains unchanged in a disposable hook-environment regression.
  Sandbox runs may forbid pytest-rerunfailures' loopback listener before any
  test collects; record that environment failure and use an appropriate scoped
  retry. Full service/socket checks need their actual execution permissions.
- [environment] Provision the locked worktree environment; an offline uv cache
  can lack a wheel. Use an explicit writable cache for sandboxed read-only
  probes. Do not count a failed setup as a product test failure.
  When process inventory is unavailable, use the tool session and advancing log
  instead of retrying unsupported OS process services.
- [models] A cached filename can be a dangling weight symlink. Confirm regular
  usable weights and the same selected snapshot that the loader resolves.
  Repo-ID v2/reranker loads require their active ref; a v1 direct-path fallback
  must not be advertised as a snapshot selected by a repo-ID loader.
- [testing] Resolve the intended model cache before HOME isolation, then use
  that exact cache for both availability and loading. Validate structural/config
  evidence before gating exact metrics on Python, platform, numerical libraries
  and model identity. A module unit marker also selects integration-decorated
  tests; classify mixed files per test and check marker intersections.
- [config] Whole-app binding can reject unrelated connector/MCP settings during
  evaluation. Scope the measured namespaces, pin effective settings, and restore
  preexisting overrides after success, failure and nested scopes. Deep-copy the
  overlay before mutation so earlier snapshots cannot alias the new values.
- [validation] Reject falsey wrong types before truthiness checks. Otherwise
  malformed error arrays/booleans and case-label fields become healthy misses.
  Reject ambiguous scheme-like basenames and every unpinned/nested input byte.
- [reports] Reconcile query IDs, immutable judgments, saved rankings, derived
  ranks/RR/hits/leakage, counts and failures before deciding a verdict. Compare
  all effective config fields, reject recursive nonfinite values, and recompute
  leakage at the requested cut. Missing IDs or equal missing hashes are not
  evidence of a comparable experiment.
- [errors] JSON's integer digit limit raises plain ValueError; finite checks on
  enormous integers can raise OverflowError. Translate malformed input at the
  read boundary to exit 2. Preserve the producer's valid unknown-chunk sentinel
  rather than rejecting reports the runner itself emits.
- [fixtures] Nonblank anchors do not prove relevance. Independent semantic
  review found real answers labeled distractors, omitted code/docs and an error
  identifier used to justify the wrong boundary. Re-audit labels after corpus
  expansion, pin direct evidence when available, and freeze labels before scores.
- [provenance] Git snapshots and authored sanitized extracts need different
  provenance. Hash local extracts and capture their upstream identity separately.
  Record dirty-worktree status and a source fingerprint when measurements precede
  a commit gate; a Git head alone cannot identify uncommitted measured code.
  Include new files in whitespace checks before freezing evidence. Preserve
  intentional snapshot bytes and report any trailing-blank-line exceptions.
  Exclude byte-pinned inputs from whitespace-rewriting hooks, as for benchmark
  baselines; a commit hook otherwise invalidates their recorded content hashes.
- [integration] Rebase size caps must retain both legitimate branches' deltas.
  Measure the combined tree and final review tests; do not restore an older cap
  or stale benchmark baseline. Distinguish local repairs from published PR/CI state.
- [spec] Validate scenario syntax with explicit WHEN/THEN bullets. Keep
  spec dates current at publication when a repair crosses calendar days; the
  validator compares updated dates against the final commit date.
  Keep structural validation separate from the pre-merge drift audit: legacy
  historical evidence
  and active local plan artifacts can fail the latter. Report both results and
  baseline the flagged lines instead of calling an unrelated cleanup a PR fix.

## Evaluation PR comments (2026-10-31)

- [tools] Check optional directories before searching them, quote API endpoints
  containing query strings, and fall back to dedicated connectors on transient
  CLI network errors. Use `uv run --no-sync --no-cache` or a writable task cache
  for checks when the global uv cache is unavailable.
- [ci] An informative compare step can exit successfully after a failed command.
  Render the saved verdict and explicit report availability, not the step's green
  state. Preserve environment differences and failed harness tests in summaries.
- [reporting] Budget comment size after Markdown escaping; character entities
  expand raw text. Omit whole details with an artifact link when the budget is
  reached. Preserve block separators and keep environment warnings above details.

## Quality gates must measure both sides on one machine (2026-11-02)

- **A committed cross-machine baseline can only be a drift alarm; a PR verdict
  needs both sides in one job.** Retrieval floats are a function of the machine:
  the same tree measured 0.8351 MRR on this workstation and 0.8088 on the
  baseline's arm64 host, and CI's x86_64 run moved hit@5 from 0.818 to 0.909
  with no code change. No tolerance width survives a 9-point swing — wide enough
  to absorb it hides a real regression, narrow enough to catch one reds every
  run. Measure the captured event base and corresponding merge result on one runner;
  verify parents and keep their frozen environments separate.
- **Historical tolerance evidence is bounded, not a diagnosed cause.** Three same-tree runs in one job produced spread 0.000 on
  hit-rate@5 and MRR (identical per-case ranks), within those repeats. The
  base/head boundary is not: the base runs in its own worktree and venv, and on
  a diff that cannot move retrieval MRR moved 0.0307 with hit@5 unchanged. A
  tolerance must cover what the harness does to *unchanged* code across the two
  sides, not just repeats of one side — write the observed number next to the
  constant.
- **The report must name the machine, in the comparator's own shape.** Adding
  `environment.machine` (`cpu.brand_raw`/arch/count + `system`) in
  pytest-benchmark's layout lets one `fingerprint()` read both gates' files;
  `platform.processor()` alone returns the arch on Linux and cannot tell the
  hosted fleet's CPU models apart.
- **A schema the gate needs cannot gate its own bootstrap.** The merge base for
  the PR that adds `environment.machine` was written before the field existed,
  so strict report-to-report comparison would have exited 2 on the very PR that
  introduced the guard. The job names its own host once and adopts that
  fingerprint for a legacy report *only* after the report's `platform` string
  matches this machine; recorded blocks are validated, never overwritten. Any
  schema the gate depends on needs a bootstrap path, or the first PR is red for
  a reason unrelated to its diff.
- **Two verdicts in one job is the defect to avoid.** The gate's verdict comes
  from one comparator; the PR comment renders that verdict file and nothing
  else. A second comparison may still produce the per-case table, but it must
  not name an outcome, and a missing verdict file renders "unavailable" rather
  than falling back to a green-sounding line.
- **Invalid is red, and it says so.** Machine, interpreter, corpus, case-set or
  configuration mismatch exits 2 with "Same-job measurement invalid — this is a
  harness bug, not a verdict". Silently passing it is how the old informative
  job let a halved relevance land; calling it a regression sends someone
  hunting a diff that never caused it.

## stdout purity: log records are not payload (2026-11-01)

- **A log sink and a user-output sink are two different streams.** The CLI's
  shared Rich `console` is stdout-backed (it carries results, cards, progress),
  so wiring `bootstrap_logging(rich_console=console)` made every record at the
  default WARNING level print *into* the machine payload — `index search
  --simple-output` emitted `WARNING  | …\n{…}` and `json.loads(stdout)` failed.
  Give logging its own stderr-backed console (`cli/utils/console.py::log_console`)
  and keep stdout for what the command was asked to produce. Rich resolves
  `sys.stdout`/`sys.stderr` lazily per write, so both consoles stay capturable
  by `CliRunner`.
- **A contract test must own the wiring it claims to pin.** The payload golden
  test stubs `setup_root_logger`/`is_verbose_mode`, so it cannot see the sink at
  all and stayed green while stdout was polluted. A stdout-purity test has to
  drive the real app callback (real `bootstrap_logging`, unstubbed) and emit a
  record mid-command, then assert both halves: the record is *present on
  stderr* (relocated, not swallowed) and stdout still parses.

## Accepted-but-dropped config keys (2026-11-03)

- **A constructor parameter stops at the object that accepts it until something
  consumes it.** `code_chunking` was a `FileSystemConnector`/`FileSystemConfig`
  field, passed to nobody, so `--no-code-chunking`-equivalent config did nothing.
  When adding an option, trace it to the component that *acts* on it (here
  `ParsingModule`) and assert the behavioural difference — chunk count and
  `source_type` — not that the value reached an attribute.
- **`x.get(key, default)` is a promise that somebody writes `key`.** `from_manifest`
  read `changeTracking` with an `auto` fallback while `get_reader_details()` never
  wrote it: two halves of one contract, each locally reasonable, silently
  discarding user intent. For any persisted settings block, test the whole block
  round-trips (create → manifest → rebuild) rather than the keys individually;
  per-key tests pass forever once someone hand-writes the fixture.
- **A fallback that matches the default hides the bug.** Because the missing key
  defaulted to `auto`, and `auto` is the usual choice, the loss was invisible
  until a non-default strategy (`mtime`/`none`) was used.

## One builder for both surfaces (2026-10-26)

- **A payload the CLI and the MCP server both emit must be built by ONE function,
  typed by ONE contract module, and pinned by ONE hand-written golden file.**
  #108/#109 had two lookalike shapes (`format_search_results_for_llm` fed both,
  but the CLI's human view and MCP's dict had already drifted, and v2 dropped
  chunk `metadata` so a v2 hit could not say where it sits at all). Three
  surfaces → one test file (`tests/unit/indexed/mcp/test_search_payload_golden.py`)
  that asserts the builder, the MCP tool and `search --json` all equal the same
  golden JSON, key order included. Hand-write the golden: a generated fixture
  cannot disagree with the implementation, which is the only reason to have one.
- **Provenance is a payload job, not a formatting afterthought.** Locators come
  from chunk `metadata`; a shape that omits it (v2's `{indexedData}`-only chunk
  content) silently degrades every hit to "somewhere in this document". When a
  contract needs a field, check that every engine still CARRIES it before the
  formatter is written, and assert an honest `kind: "document"` fallback rather
  than an invented range.
- **Never trust a converter's field for truthiness: clean before you branch.** The
  Markdown converter emits `headings: [""]` for whole-file chunks, so `if headings:`
  chose `kind: "headings"` and then emitted `{"kind": "headings", "headings": []}` —
  9 of 351 chunks on a real collection. A non-empty INPUT is not a non-empty OUTPUT:
  trim, drop blanks, and decide the kind from the cleaned list, with unit tests for
  the degenerate inputs (`[""]`, `["", " Real "]`), not just the happy path.
- **Document-level facts go on the document.** Grouping hits under their source
  document and stating collection/type/id/url/score semantics once cuts per-hit
  keys from seven to four, none of which a consumer must strip. Do not sell it as
  a token win though: measured on a 16-document/62-hit code corpus the payload
  went 57_132 B -> 57_526 B (+0.7%), because stripping the `# <path>\n` chunk
  prefix (-2_363 B) and dropping the repeated `collection`/`document_id`/
  `document_url` per hit is offset by the per-hit `locator` and the second
  (raw) score. The value is provenance and actionability; claim size only after
  measuring, and state the corpus.
- **A doc that says "branch on `schema`" must document the bodies that lack it.**
  The contract named `schema` as the key consumers branch on, while the failure
  body the CLI actually printed (`{"error": …}`) and the escape path (Rich panel on
  stdout, exit 1/2/3) were undocumented, so a harness had to guess.
  Write the failure side of every contract in the same section as the success
  shape, pin each body with a test, and state what the exit code means — including
  which empty states are exits 0 because an empty store is not a failure.


## Canonical search repair (2026-11-02)

- Preserve skipped collection failures in machine results before filtering search
  configs. The mixed good/broken regression failed with empty `collection_errors`.
- Fixed machine payloads must request matched chunk content. Respecting a false
  config value erased known matches; the golden regression exposed zero counts.
- Rank on full precision, then round emitted scores. Cosine .50004 must precede
  .50001 even when both display as .5; the regression exposed discovery-order ties.
- Run entrypoint failures before documenting output streams. A real `StorageError`
  exits 3 and writes its Rich panel to stdout, so check exit status before JSON.
- Check optional workflow paths exist before reading them. Direct `cat`/`ls` on
  the absent `.agents/skills/vibe` cursor returned exit 1 during this repair.
- For isolated worktree verification, pin the usable HF cache and offline mode;
  use an external pytest cache, disable rerunfailures when socket access is denied,
  and use Ruff `--no-cache` on read-only worktrees.

## Search consumer documentation (#255, 2026-11-02)

- Check CLI exit status before JSON parsing. Ordinary logs use stderr, but an
  escaping typed error prints a Rich panel to stdout. Exit 0 can carry an error.
- Document each MCP tool's failure boundary separately. Global search reports
  collection errors; named search checks status first. Typed exceptions retain
  their concrete class name in the top-level envelope.
- Resolve a local source from hit locator path, then document path, then a decoded
  local file URL. Remote URLs require a source/fetch tool, not filesystem Read.
- A document locator means unknown position, not a title or whole-document chunk.
  Preserve source-type optionality and describe context stripping conditionally.
- Discover exact source and test filenames before multi-file reads or check runs.
  Guessed result, envelope, engine and stdout-test filenames caused avoidable
  failed commands in this cycle; use `rg --files` before constructing paths.

- Empty `collections` means no collection was searched. Inspect
  `collection_errors` to distinguish an empty store from all searches failing;
  preserve concrete exception types when documenting boundary envelopes.

- Run each branch's pinned pre-commit formatter before freezing publication
  hashes. The shared venv can use a different Ruff version. Accept layout
  changes only after proving Python AST equivalence; read the owning config.

## A skipped gate is a red gate (2026-10-31)

- **`enforce-same-node: false` makes a hardware mismatch silently PASS.** The
  action logs `::warning::` and sets `regression-detected=false`, so the job is
  green having compared nothing — `comparison-skipped=true` next to
  `conclusion: success` in the same log is the tell. GitHub rotated the
  `ubuntu-latest` CPU (EPYC 7763 → 9V74) and every PR's benchmark check became a
  rubber stamp. A gate that CAN skip must fail on the skip, and the failure has
  to be decided from the two fingerprints: run the guard step whenever the
  benchmark step succeeded, read the action-captured target baseline and
  compare its full CPU/system fingerprint (`machine_info.cpu.brand_raw`,
  `arch`, `count`, and `machine_info.system`) with this run's, then name both
  fingerprints and the repair. Never gate that step on the action's
  `comparison-skipped` flag — it is written only inside the compare steps, so
  keying on it makes the no-baseline branch unreachable (see below), and it is
  also set by the sequential comparison, which is not a missing verdict. Do
  not reach for the action's own hard-fail mode — on a mixed
  fleet it reds at random and teaches people to ignore the check, which is the
  same end state by a louder road.
- **A guard that refuses a state change needs a named override in the same PR,
  or a rotation becomes unrepairable.** The refresh lane rightly refused to
  adopt another machine's numbers, and that left no path at all to a valid
  baseline: every PR compared against a machine that no longer exists. The
  override belongs on the trigger (`workflow_dispatch` input
  `accept_cpu_change`), must force the reviewed PR even when the numbers happen
  not to move, and must print old vs new fingerprint in the job summary AND the
  PR body — an override nobody can see in review is just a quieter gate. Check
  too that the repair lane is not gated by the check it repairs: a baseline-only
  PR must trigger no benchmark run, or the fix deadlocks behind its own red.
- **A gate must not read its own numbers back out of the workspace it graded.**
  Reading the reference baseline with `git show HEAD:…` inside the benchmark job
  looked immutable and was not: the action's update path ends in
  `EndBug/add-and-commit`, which COMMITS its numbers locally even when the push
  is denied by `contents: read`. By the time the guard ran, HEAD held this run's
  measurement, the fingerprints matched by construction, and the gate went green
  on a mismatched machine — the same self-referential defect as the original
  one, one layer up. Read the action-captured base ref (`origin/<base_ref>`)
  with the action's sanitized target filename; do not fetch a newer baseline
  after measurement. Treat "the check agreed with itself" as the first hypothesis when a gate you
  just wrote passes on a case you expected to fail.
- **A gate gated on an output that only exists on the happy path never runs.**
  The fail-on-skip step was keyed on the action's `comparison-skipped == 'true'`,
  but that output is written only inside the compare steps — when main has no
  committed baseline the compare step is itself skipped, the flag stays `false`,
  and the guard's own bootstrap branch was dead code while the spec and PR body
  described it as live. Gate on the prerequisite that actually holds ("the
  benchmark step succeeded"), let the guard's own inputs decide, and for every
  branch in a guard ask which run can ever reach it — an unreachable `::error::`
  reads exactly like a green check.
- **A matching CPU fingerprint is not the same machine.** Three consecutive runs
  of PR #268 reported the same node (`runnervm48cm3`) and the same
  `AMD EPYC 7763 64-Core Processor`, and still disagreed: everything within
  tolerance once (`test_parse_large_markdown` +10.4 %), then
  `test_parse_large_markdown` +36.6 % (943 ms vs a 690 ms baseline recorded on
  `runnervmtai0g`), then `test_cli_license` +47.6 % — one green and two reds from
  an unchanged diff. Shared-vCPU tenancy, not code, and not even the CPU model:
  the variance is *run-to-run*. So a committed cross-run baseline cannot gate on
  a single sample at any tolerance; only measuring both sides in the same job
  cancels it. Corollary: when a gate reds on one benchmark while every other row
  sits within a few percent, suspect the machine before the diff — and when it
  reds on a *different* benchmark after a re-run, you already have your answer.
- **A benchmark delta is a measurement until you have checked what recorded it.**
  Run 40835797220's 27–44 % shift (incl. `test_cli_license` +44.0 % on code the
  PR never touched) was not the diff, and not a CPU rotation either: same CPU
  model both sides, shared-vCPU hosted runners. The rotation shows up
  separately as three fingerprints in three days — `AMD EPYC 7763`,
  `AMD EPYC 9V74`, `INTEL(R) XEON(R) PLATINUM 8573C`. So before quoting any
  benchmark delta, compare `machine_info.cpu.brand_raw` of the two files *and*
  treat a single run-to-run delta as noise to re-measure; only a repeated,
  same-fingerprint shift is a regression.

## A benchmark gate must measure both sides in one job (2026-11-02)

- **Two numbers from two machines are not a comparison, at any tolerance.** The
  hosted fleet alternates CPU models within a day (`AMD EPYC 7763`, `AMD EPYC
  9V74`, `INTEL XEON 8573C` — three fingerprints in three days), so a PR
  compared against a committed baseline reds or greens by which runner it
  landed on: #252 succeeded and #268 failed minutes apart on 2026-11-01. The
  repair is structural, not statistical — measure the captured event base and
  its corresponding merge result back to back on one runner, and compare those two
  files (since 2026-12-26 `pytest-bench-action` with `compare: base`). A committed baseline can then only be a
  drift report. Make its failure advisory, and independently enforce setup and
  complete measurements in the hard A/B; a finite report tolerance is not a boundary.
- **Same fingerprint is still not same machine, so compare the best round, not
  the mean.** Three consecutive runs reported the same node and CPU and
  disagreed (`test_parse_large_markdown` 690/762/943 ms on an unchanged diff):
  shared-vCPU tenancy adds time but never removes it. On unchanged code
  measured both ways locally, means disagreed by 20 % (one slow round in a
  3-round benchmark), medians by 12 %, minimums by 0.7 % — so the gate compares
  the minimum. A real regression moves
  the minimum too; noise does not.
- **A harness bug must not spend the verdict.** A machine mismatch inside a
  same-job A/B, a different interpreter, or two files with no shared rows is
  not a red PR and not a green one: exit with its own code (2), name it
  `same-job measurement invalid`, and say it is a bug. Keeping "no verdict"
  separate from "regressed" is what makes the red mean something — and a
  unit test over two result files proves it without a runner.
- **A guard around a comparison that no longer decides anything is dead weight
  with a red exit.** #268's fail-on-skip step was right while a cross-run
  comparison was the gate and became a random red generator once the A/B took
  over, so this PR deletes it rather than leaving two gates disagreeing. When
  superseding a gate, remove the machinery that only enforced honesty about the
  old one, and say in the spec which issue's step went where.

## Baseline-refresh repair verification (2026-11-02)

- [ci] A downstream guard must read the same target filename and captured ref
  as the action it verifies. Re-fetching after measurement can turn a skipped
  comparison against A into a false verdict against newer baseline B.
- [tests] Shell fixtures must admit each legitimate Git read before judging a
  regression. A git stub that only admitted `origin/<base>` falsely failed the
  refresh job's valid `HEAD` read; model those reads separately and keep writes
  stubbed.
- [workflow] Check a referenced file exists before reading it; optional missing
  paths must not become unrelated command failures during task setup.

## Model-gated system tests in CI (2026-11-10)

- **A green suite with skips is not coverage; read the skip reason.** `tests/system` on
  CI skipped model-gated tests per version — run 42809825236, the head of PR
  #303, which collects 119 tests including its 6 LSP-evidence ones. Every skip was
  `tests/conftest.py::model_available()` with no `all-MiniLM-L6-v2` in the job: the
  lifecycle, parity and out-of-process tests — the ones that assert the committed
  goldens — were review-only in CI, so a server change that broke one stayed green.
  Name the tree when quoting a skip count: the same gate covers 18 of the 113 tests a
  `main`-based branch collects, so "24 → 0" is right only for #303's tree.
- **The gate is cheap enough to pay on every version; measure before deciding
  otherwise.** Local, Python 3.13.5: model-gated tests skipped in 79.97 s with the model
  hidden (wall 83.9 s) vs all system tests running in 109.77 s with it present (wall 111.6 s) —
  ~30 s of suite time for 18 tests. In CI the four jobs landed at 2m19s–3m18s across the
  head runs of this change (e.g. 42821304362, 42822900060, 42823813619, 42829265736,
  42830239136, 42831876685) with every version still gating, against a 10-minute ceiling;
  one version alone would have saved ~90 s of matrix and re-opened the hole on the other
  three.
- **Give the model an explicit `ensure_model` step, and do not `actions/cache` its Hub
  directory.** A Hub snapshot can be weightless: `is_model_cached()` requires a weight
  file precisely because an interrupted download leaves configs and tokenizer behind
  without them (`model_manager.py:43-46`). An actions/cache entry is immutable once
  saved, so one such weightless save — 354,894 B on `refs/heads/main`, 2026-11-08,
  against 87 MB of weights — kept restoring "successfully" on every later run while
  each job re-downloaded (`Fetching 30 files`); and since the next interrupted download
  would re-poison a bumped key, the step is gone rather than re-keyed. The honest
  alternative costs one `ensure_model` step per job — the order of ten seconds, a ~90 MB
  download on a cold cache (e.g. runs 42823813619, 42831876685, 42833818596). A stale key
  costs a step whose name lies. Download once per job in an explicit step, before any
  test asserts.
- **The collection-time gate and the runtime cache resolve `home` differently.**
  `model_available()` runs at import against the real `Path.home()`, but the session
  fixture patches `Path.home()` for the tests, so `is_model_cached()` inside a test
  looks at the sandbox; loading still works because `huggingface_hub` resolved its
  cache constants from `$HOME` at import. Do not "fix" the predicate to follow the
  patched home — the gate answers "is this worth running", not "is the loader warm".

## Dependabot consolidation (2026-11-06)

- [dependencies][verification] Compare the final lockfile with the exact union
  of captured PR package records, including hashes and metadata; retain source
  heads as ancestors and synchronize Ruff/ty hook pins with the resolved tools.
- [verification] Record existing assertion failures before integration. A saved
  retrieval baseline can fail on unchanged main even when Python/platform match;
  preserve the observed values and corpus instead of refreshing numbers to pass.
- [tools] Managed worktrees can need separate write permission for Git and tool
  caches. Keep UV_CACHE_DIR and RUFF_CACHE_DIR writable; retry permission errors
  separately from test failures. Use SIGTERM when a CLI harness catches SIGINT.

## Benchmark gate repair verification (2026-11-02)

- [validation] Require every selected row on both sides before a verdict. Equal
  omissions, duplicate normalized IDs and nonfinite values can hide regressions.
- [ci] Capture the event base and its corresponding merge result before a
  composite changes HEAD. Fetch exact objects, verify merge parents, and measure
  each in its own worktree and locked environment; never substitute moving refs.
- [ci] Advisory failure must not skip the hard gate. Set up the A/B independently
  and fail absent setup/results; preserve comparator exits 0, 1 and 2.
- [tests] Exit 2 alone does not prove validation: argparse rejects unknown flags
  with the same exit. Assert the measurement diagnostic and absence of a verdict.
- [tests] Stub executables must use the real interpreter path. An env shebang
  resolved the Python stub recursively and falsely failed valid workflow runs.
- [types] Use explicit numeric type narrowing before finite checks. Baseline
  fixture override types before editing; repair inherited diagnostics separately.
- [workflow] Check optional paths before searching them. The absent vendored
  vibe directory is an idle cursor, not a reason to guess another path. Quote
  globs or discover matching files first; zsh rejects unmatched globs.
- [verification] Use external caches or `--no-cache` for formatter checks in
  restricted worktrees. Fix stale open-question sections when updating a spec
  implementation section; otherwise the same spec can claim both states.

## Search CI dependency integration (2026-11-02)

- Integrate the reviewed paired CI gate before judging search performance.
  Preserve every product and consumer-document byte; measure the complete
  combined test tree before setting the shared size ceiling. Historical mean
  failures remain disclosed until the actual integrated paired run completes.
- Read the cached hook entry before selecting a binary. The pinned ty hook
  runs `uv check`; set `UV_NO_SYNC=1` with a shared environment. The unscoped
  hook tried dependency downloads and failed on sandbox DNS; no-sync passed.
- Executable AST comparisons must exclude attribute documentation strings too.
  Filtering only each owner's first docstring falsely flagged TypedDict field prose.

## Evaluation stability and repair fixtures (2026-11-02)

- [inputs] Hash evidence at the boundary actually observed. Generated absolute
  paths changed 77 model inputs and one controlled rank 5 to 6 crossing.
  Canonicalize only recognized leading context in evaluation; preserve authored
  body paths and physical metadata. Converter-chunk hashes are not post-engine
  embedding-input hashes. Same-source equality is not a product-change gate.
- [bootstrap] Use the existing explicit connector-factory injection on both
  genuine runners with one common helper. Verify actual side imports and locks.
  Record the captured harness SHA plus file digests and uncommitted overlay
  status. Test the pre-policy runner; do not replace its package import path.
- [validation] Build complete report fixtures before single-field mutations.
  Validate both reports before fingerprint/headline use. Invalid-result JSON
  must not call identity formatters on malformed containers. Reject nonfinite
  tolerance and unrepresentably large measurements at the read boundary.
- [fixtures] Combining benchmark and eval tests dropped the eval platform import;
  restore every dependency in the union. Preserve the benchmark CLI's truthful
  unit label rather than weakening an inherited assertion. Record authoritative
  RED after fixture corrections. Avoid dataclass field-name shadowing in loops.
- [baseline] A historical physical-path baseline cannot assert exact canonical
  rankings. Keep its original bytes and disclose the input-policy difference.
- [ci] Keep the full CPU brand/arch/core-count/system fingerprint. Refresh PR
  updates retain `(new CPU)` in their title. Use the action-captured baseline
  reference and sanitized target filename; never re-fetch after measurement.

- [compatibility] Local report validation accepts mathematically finite integer
  ranking scores. Keep that contract; apply representability checks at the
  same-job gate boundary. A broad shared finite-number guard broke an existing
  local-comparison test and was restored before completion.
- [typing] Narrow optional import specifications in fixtures. A type-only cast
  for module file origins preserves measured runtime behavior; retain the actual
  pre-cast launcher digest when reporting a prior measured pair.
- [workflow] Scope venv environment variables to each command rather than
  subshell exports; use a shell array for spread-report paths. Check measured
  combined test size before reconciling separate-branch ceilings.

- [labels] Audit title-case summary headings after semantic unions; actual SHA
  labels do not make a stale Git merge-base heading accurate.

- [outputs] A new common launcher must enforce the existing declared-output
  rule too: lstat rejects symlinks/nonregular paths; exclusive same-directory
  temporary descriptors and atomic replacement preserve the victim and clean
  failures. The RED symlink test caught Path.write_text following the target.

- [discovery] Discover actual reader/converter module names before opening
  guessed converter.py or models.py paths. Those guessed reads failed harmlessly.

- [workflow] Captured-event validation must emit the explicit invalid-measurement
  diagnostic and exit 2; bare set-e regex failure loses that distinction. After
  a freeze, obtain coordinator authorization and invalidate/retest affected
  executable evidence before changing the workflow.

## Retrieval gate identity review corrections (2026-11-02)

- [validation] Validate every consumed cache container before `.get`. Equal
  missing/malformed selected snapshots and common-harness fields do not prove
  identity. Require valid revision, policy/config agreement and exact helper
  hashes. Make mandatory CI instrumentation explicit while preserving local
  legacy reports deliberately. Active reranking needs its own model identity.
- [metrics] Errored queries leave headline denominators; a gate must reject
  either report with errors before comparing those smaller denominators.
- [cpu] Reading cpuinfo successfully does not establish a model-name line.
  Apply the processor fallback after scanning, including readable arm64 files.
- [reporting] Distinguish unavailable measurement phases from comparator-invalid
  artifacts. Exercise base, head and repeat failures separately, plus read and
  adoption failures. Do not promise a synthesized verdict after no measurement.

- [fixtures] Scope edits to the intended block in mixed-indent external
  verification scripts. A global assertion insertion broke the capture block
  indentation; repair the fixture before accepting its execution evidence.

## Invalid-result publisher contract (2026-11-02)

- [contracts] A producer's valid invalid-result JSON can still be rejected by
  its consumer. Exercise the actual comparator artifact through the actual
  renderer, including label-only sides and null tolerance. Validate invalid
  artifacts separately without weakening measured pass/fail evidence. Escape
  and bound invalid reasons, and render missing identity as unavailable.

## Provenance fixtures across publication (2026-11-02)

- [fixtures] A provenance test must control whether committed instrumentation
  matches current bytes. The legacy injection fixture assumed every checkout
  was uncommitted and failed after publication preparation committed the helper.
  Exercise matching and mismatching Git blob evidence explicitly while retaining
  real legacy-runner injection, own-side imports and actual content digests.

## Native path identity in CPU fixtures (2026-11-02)

- [fixtures] Compare mocked filesystem paths as Path objects. Native Windows
  separators make `str(path) == "/proc/cpuinfo"` miss the intended reader stub;
  fallback cases can then pass for the wrong filesystem error. Keep normal,
  unreadable and unparseable cases on the exact intended callback branch.

## Native-stack provenance (2026-11-02)

- A native stack can put an upstream synthetic merge before the captured base.
  Accept one wrapper only with exactly two parents, captured base second, and
  complete Git tree identity. Require exactly two outer parents and captured
  head second. Measure the original captured SHAs; never substitute the wrapper.
- Fetch depth 3 before inspecting the nested graph. Depth 2 can hide wrapper
  parents even when their objects exist. Missing objects remain invalid.
- Capture Git reads before array parsing or comparison so command failures reach
  the measurement trap. Compare complete tree IDs, including modes and docs.
- Workflow doubles must model environment names and escape generated source.
  Benchmark fixtures supply GITHUB_SHA; eval fixtures supply MERGE. A raw
  newline in a generated Git stub caused a false syntax failure before RED.
- File hooks can open even unchanged inputs with write access. Run them with
  scoped worktree write permissions; a denied rb+ open is an environment failure.



## Benchmark corpora are pinned, never the repo's own docs (2026-11-03)

- **A performance gate must not read content the project's own workflow keeps
  growing.** `test_full_connector_pipeline_docs` walked `docs/spec/` (the live spec
  tree), so PR #278's three added feature spec files slowed it 9.27 s → 11.79 s
  (+27.1%, FAIL) while `test_full_connector_pipeline_mixed`, which builds its own
  workspace, moved +4.1% on the same runners: the gate was measuring the corpus,
  not the code. The baseline guard then forbids that PR from absorbing the
  difference, so the red has no in-PR fix. Pin the input set — a frozen copy
  under `tests/benchmarks/fixtures/parsing_corpus/` plus a `sha256sum` lock and a
  unit test that owns it. Any repo document a benchmark reads is a latent red for
  the PR that edits that document.
- **Freeze the bytes with a lock the pre-commit hooks cannot rewrite.** The
  `trailing-whitespace` / `end-of-file-fixer` hooks edit tracked files at commit
  time, so a byte-checked corpus must be excluded from both (as `eval/corpus/`
  already is) or the next hook run breaks its own lock.

## Combined PR integration (2026-11-05)

- [history] Refreshed branch heads can preserve bytes while dropping approved
  ancestry through a rebase. Retain original and refreshed tips explicitly;
  prove all required ancestors before publication.
- [verification] Preserve pinned benchmark corpus blobs when merging growing
  specs. Measure combined test size; a separate branch's ceiling omits the
  independent track. Keep the inherited failing gate as RED before reconciliation.
- [tools] Read the supplied absolute plan path. In zsh, use probe_path rather
  than path: assigning path replaces command lookup. Check optional paths first.
  Discover workflow/report filenames before reading them. Include hidden ignored
  artifacts explicitly when searching saved verification evidence.
- [environment] Set UV_PROJECT_ENVIRONMENT, UV_NO_SYNC and a writable UV_CACHE_DIR
  on every shared-environment probe. A cache-only retry can create a second local
  venv; that environment does not establish use of the verified locked runtime.
- [baseline] Keep the existing spec-drift failure separate from structural
  validation. The combined tree retains the same historical findings; a new
  integration report must not silently relabel them as a clean pre-merge check.
- [rules] Compact duplicate guidance without removing requirements. Keep KISS
  in existing prose when reducing the active-rules digest to its line ceiling.
- [artifacts] Keep AGENTS.md snapshots outside the worktree. The size guard
  discovers even ignored copies, so in-tree merge evidence created an unrelated
  extra-file failure. Isolate snapshots before recording the size-gate RED.
- [build] Select wheel and sdist artifacts by their declared suffixes. Python's
  glob includes uv's .gitignore marker, which is not a third distribution and
  must not enter the archive count or metadata command.
- [hooks] Inspect the cached hook manifest before assuming it supplies a binary.
  The ty 0.0.92 hook runs uv check with an explicit tool version; its environment
  need not contain a ty executable. Run that exact entry with no-sync routing.
- [reporting] Read saved coverage totals before stating a percentage. The
  measured result was 94.06%; an early 94.15% update lacked evidence and needed
  correction. Capture the JSON totals and bind verification to the exact tree.

## Publication refresh (2026-11-06)

- [integration] An automatic merge can silently restore an obsolete workflow
  without a textual conflict. Current main's standalone guard displaced the
  already reviewed paired gate. Restore that exact gate blob, preserve both
  histories, and prove source/test identity before reusing runtime evidence.
- [tools] Optional git-config reads return 1 for an unset value; capture their
  status and apply the default. Use known evidence paths, not guessed skill or
  report files, and check optional workflow directories before searching them.
- [identity] Repository test overrides can replace the user's name, email and
  signing setting. Apply the normal global identity/signing per command and
  verify the actual SSH signature; do not silently ship test or unsigned commits.

- [publication] Guard both the expected branch and HEAD before each merge.
  Different branches can share a HEAD, so a revision check alone can commit to
  the wrong branch. Validate the step range and frozen target tree too.
- [spec] Audit dates after real merge commits, not only the uncommitted overlay.
  A newly retained rebase history can expose older updated metadata even when
  the document's bytes did not change. Refresh the affected dates and rerun the
  structural audit while retaining unrelated historical drift findings.

## Benchmark A/B gate guards (2026-11-08)

- **A "at least three repeats" promise that lives in the benchmark files is not
  a guarantee.** `@pytest.mark.benchmark(min_rounds=3)` only shapes a run; the
  comparator never read `stats.rounds`, so two result files with `rounds: 1`
  earned `gate verdict: PASS`. Read the proof from the artifact the verdict is
  computed from, and refuse when it is absent — a guard the consumer does not
  enforce is documentation.
- **Same machine, same rows is still not the same experiment: name the corpus.**
  The eval lane refused differing corpus/case-set digests from the start; the
  benchmark lane compared two runs over different fixtures as like-for-like.
  Compare the identity of each side's OWN input (since 2026-12-26 the action's
  `data-path`) and refuse when it differs or is missing, so a PR that edits the
  corpus cannot pass by comparing against the base it changed.
- **Pin the gate itself, or a future edit deletes it silently.** Assert by test
  that the workflow step exists with its `trap … exit 2` failure path, its
  tolerance, and its advisory report policy; the comparator's refusals did not
  previously red anything if the step that calls them disappeared.
- [tests] A helper that asserts one diagnostic title must take the title as a
  parameter once a second tool (the stamp writer) fails with its own. Reuse the
  exit-code and no-verdict assertions, not the message text.

### Dependency publication repairs
**Pattern:** The saved retrieval baseline contained checkout-dependent path text;
merging current main also joined independent documentation appendices and
exceeded the agent-guide line ceiling. Requirement IDs ending in a digit plus
"green" were misread by drift checks as measured test totals.
**Rule:** Reuse the upstream canonical-input repair, preserve historical baseline
bytes, measure comparable inputs, and check document unions against size limits.
Keep requirement coverage explicit without presenting it as a volatile test count.
**Tags:** dependencies, evaluation, verification, spec
**Date:** 2026-11-11

### Resuming verification after temporary-file cleanup
**Pattern:** A resumed publication tried to reuse a checker under `/private/tmp`
that the operating system had removed between sessions.
**Rule:** Reconstruct checks from captured Git objects and inspect current
artifacts before reusing them; a saved path is not durable verification evidence.
**Tags:** verification, artifacts
**Date:** 2026-11-11

### Preserve scope when retiring plans
**Pattern:** Promoting a key-specific `core.engine` validation rule into a generic
claim about all configuration writes overstated the shipped dry-run contract.
**Rule:** Carry the producer's branch condition into promoted contract prose.
**Tags:** spec, review
**Date:** 2026-11-11

### Audit the installed project, not the isolated audit tool
**Pattern:** CI's isolated `uv tool run pip-audit` environment reported success
while the project still installed OAuthLib 4.0.0 with GHSA-3jp2-3mrg-2vxc.
**Rule:** Pass the project's actual site-packages directory to the auditor and
raise stale security floors to the advisory's patched version (here 4.0.1).
**Tags:** security, dependencies, verification
**Date:** 2026-11-11

## CI setup and validation (2026-11-12)

- Verify workflow fixture paths against the current tree before running them.
- Compare reused environment versions with the lock before treating its checks as release evidence.
- Baseline size limits before adding tests and adjust the documented ceiling only for retained coverage.
- Separate process-inspection permission errors from test-runner failures.
- Check model cache weights before treating a restored cache as usable.

## Benchmark noise compatibility (2026-11-12)

- [ci][verification] A noise estimate must match the measured CPU, interpreter,
  corpus and statistic. Validate measurement completeness before applying it;
  stale estimates and non-gateable bands must not waive the relative gate.
- [tools][verification] The rerunfailures plugin can fail to bind a local socket
  under restricted execution; disable it for exploratory checks and report the
  limitation. In zsh, `status` is read-only; use a task-specific exit variable.

- [ci][review] A noise table must attest the clean revision of every independent
  repeat. Reject duplicate input artifacts, and validate provenance again when
  consuming the table before any regression can be waived.
- [verification] Measure size after formatting the final tests before updating
  ceilings; review coverage can consume the previous headroom.

## LSP position units (2026-11-12)

- LSP defaults to UTF-16 code units. Convert cursor offsets and range ends at
  the protocol boundary; non-BMP text needs real subprocess regression coverage.

## Editor integration environment and payload (2026-11-12)

- A managed worktree may require write permission and the test runner may require
  local sockets; distinguish these access failures from test verdicts.
- When a stacked feature moves a search helper, preserve the landed search text
  contract; editor-specific display normalization must stay at the editor boundary.
- A shared virtual environment can provide exploratory checks only when its installed
  versions differ from the lockfile; verify the imported checkout on every run.

## CI setup and validation (2026-11-12)

- **Sharing a builder means importing it, not mirroring it.** The LSP surface was
  first written with a copy of `build_locator` plus a parity test over eight
  sample inputs; the copies had already diverged on text-only chunks and prose
  heading prefixes, which a fixed sample set cannot catch. Move the pure
  normaliser down to `indexed/utils/provenance.py` and have every surface import
  the one function — a test can only pin two implementations to the cases it
  happens to enumerate.
- **A hover range must be in the hovered document.** LSP defines `Hover.range`
  as a range in the document under the cursor; taking it from the top search hit
  underlines unrelated text whenever that hit lives in another file. Omit the
  optional field and let the hover text state the locator instead.
- **Lead with the comparable number, never a raw distance.** A v1 score is a
  squared-L2 distance: smaller is better, so printing it as "score" reads
  inverted. Print the shared `unified_relevance` first and the raw value with its
  `score_kind` second.
- **Cap a framed read before you block on it.** A `Content-Length` header is
  peer-controlled: bound it (`MAX_CONTENT_LENGTH`) and treat a short body as a
  decode error, or one bad client hangs the server on a read that never returns.
  Once the frame is refused *before* its body is read, end the session too — the
  unread bytes would be parsed as the next frame's headers and the client's real
  request would go unanswered instead of merely failing.
- **A prefix has as many shapes as it has producers.** Stripping the `# <path>`
  code prefix left plaintext chunks' bare `<path>` line in place, so the first
  hover line and the whole symbol name were an absolute path. Strip every shape
  the producers actually emit, and assert the symbol name — a fence-only
  assertion passes on the leak.
- **A notification must not mutate the lifecycle.** Answering a request-less
  `initialize` (with the reserved `id: null`) and marking the session
  initialized makes the client's real `initialize` a "second" one, so the
  session can never start. Check for an id before the state machine.
- **A golden markdown fixture's last byte belongs to the formatter, not the
  renderer.** `end-of-file-fixer` appends a newline on push, so a byte-exact
  golden comparison against rendered text fails *only* in CI; compare with
  `read_text().rstrip("\n")` and let the hook own the final newline.

## Definition must not inherit a symbol's placeholder (2026-11-10)

- **A span-less hit has two different honest answers.** In a symbol list, the
  `0,0` range `lsp_range` returns for a chunk with no line metadata is harmless
  — the row still names the document. In a *definition* it is a fabricated
  position pointing at text the index never read, so the resolver asks
  `build_locator` what the hit knows and maps anything below `line_span` to a
  range measured from the document itself. No local document text (a remote
  Jira/Confluence hit) means **no location**, not a placeholder.
- **Reuse the decision, not just the helper.** Deriving "does this hit have a
  line span?" from `start_line`/`end_line` inside the new module would have been
  a second copy of the provenance rule; asking `build_locator` keeps one place
  that decides precision, which is what the Tier 0 review already forced.
- **A cursor→identifier lookup needs two temperaments.** Hover must say
  *something* about the line under the cursor (nearest preceding word, then the
  line, then the file stem); definition must name the token under the cursor or
  answer `null`. Share the tokenizer, not the fallback chain, or "go to
  definition" starts answering questions nobody asked.
- **The capability list is asserted verbatim in an out-of-process test.** Adding
  a method means updating `tests/system/test_lsp_out_of_process.py`'s
  `initialize` assertion in the same change — otherwise a correct feature reds
  the system suite, and the temptation is to loosen the assertion that makes
  capability honesty testable.

## A plural method buys bounds, not completeness (2026-11-10)

- **`references` is `definition` with wider numbers, not a second resolver.**
  Both are one private `_lookup`; the public functions differ only in bounds and
  in their empty answer. Two implementations of "where does this name live"
  would drift the moment one of them learned a new provenance kind.
- **An empty answer is method-specific, and the protocol decides it.** LSP reads
  `null` from `textDocument/definition` as "nothing defines this" and `null` from
  `textDocument/references` as a protocol violation, so the definition handler
  collapses `[]` to `null` while the references handler passes `[]` through.
  Do not harmonise the two because they look like the same shape.
- **Bound the query, then document the cap where the reader is.** There is no
  LSP field for "partial", so the honest signal is the documented cap
  (`REFERENCES_LIMIT` 50 / 10 docs / 40 chunks) plus a spec sentence saying the
  answer is the engine's best matches, not an enumeration. Inventing a
  `Location` to look complete is the exact failure this feature avoids.
- **Assert the search bounds in the unit test.** `backend.searches ==
  [{...,"max_docs": REFERENCES_MAX_DOCS,...}]` is the only thing stopping a
  later refactor from turning a keystroke into a store scan while every
  functional test still passes.

## Diagnostics may only report facts the index already stores (2026-11-10)

- **Ship the negatives as tests, because the feature IS the silence.** Not "a
  stale file gets a warning" but "nothing unprovable is ever published": a file
  full of type errors with a matching fingerprint, a path with no `state.json`,
  a client that never declared `publishDiagnostics` — each has its own test.
  Without them the next contributor adds a friendly lint-ish hint and nothing
  goes red.
- **Compare with the indexer's own equality test, never a second notion of
  "changed".** The staleness check hashes with `utils/fingerprint.file_fingerprint`,
  the same function `ChangeTracker.build_state` records, so "stale" means
  exactly "the next `indexed index update` will re-embed this". A laxer rule
  (mtime, collection-level `lastModifiedDocumentTime`, `last_indexed_commit`)
  produces diagnostics the next update does not clear — an editor that keeps
  nagging after a successful reindex is a liar, and `lastModifiedDocumentTime`
  is the max over the last run's *slice*, so it cannot speak for one file at all.
- **`None` means unknown, and unknown is silence.** No state file (never
  indexed, or migrated from v1) or no entry for that path is not "unchanged"
  and emphatically not "stale": return no diagnostic, raise nothing.
- **Severity is part of the honesty, not a styling choice.** Both codes are
  Information; there is no code path that can emit Error/Warning because the
  index holds no type or lint information. Record that in the module docstring,
  where the next implementer will read it, not only in the spec.
- **A push channel is a capability change, so it changes `textDocumentSync`.**
  Publishing on open/save needs `{openClose: true, change: 0, save:
  {includeText: false}}`; asking for `change: 1` would make the client stream
  the buffers the server refuses to hold. Both capability assertions (unit and
  out-of-process) have to move in the same change, and `diagnosticProvider`
  stays unadvertised because pull diagnostics are not implemented.
- **Notifications need a drain, not a return value.** `handle()` keeps its
  `(answer, exit)` shape and queues server→client notifications; `serve()`
  drains them after each frame. Returning notifications from the handler would
  have broken every existing dispatch test, and answering a notification is a
  protocol violation.
- **A per-file docstore read is unaffordable; a `state.json` read is not.**
  Reaching the v2 docstore costs a heavy import plus the whole flat JSON of
  every chunk. The change tracker's state file is O(1) stdlib JSON, so cache it
  on `(st_mtime_ns, st_size)`: a reindex is visible on the next event with no
  TTL to tune.

## Evidence is a committed artifact, not a test run someone remembers (2026-11-10)

- **A transcript that is written to a temp directory is not evidence.** Tier 0's
  proof was real but disposable: `lsp-transcript.json` landed in `tmp_path` and
  vanished with the test. The acceptance artifact has to be a file in the repo
  that the test *compares against on every run* — then a behaviour change shows
  up as a reviewable diff and a silent regression shows up as a red test.
- **Normalize only what varies per machine, and say which.** A golden containing
  an absolute temp path is untestable, but normalizing too much (dropping URIs,
  rounding ranges) deletes the evidence. Exactly two rewrites are honest here:
  the fixture corpus URI → `file://<corpus>`, and `serverInfo.version` →
  `<version>`. Percent-encoding is *not* normalized away — the fixture path has a
  space and a non-ASCII character precisely so the transcript proves it.
- **Prove the assertion bites before trusting it.** Edit one character in a
  committed golden, watch the test fail on the payload diff, restore it. A golden
  comparison that has never failed is indistinguishable from no comparison.
- **Golden payload and transcript are different artifacts.** The transcript is
  the whole session (initialize answer included, so the client capability
  precondition is visible); the golden is the payload alone, paired with the
  request that produced it, so a reader can tell which cursor and which file the
  answer belongs to without reading test source.

## Git feature integration (2026-11-12)

- Use the locked environment with the worktree source pinned before baseline checks; a new worktree has no tools until its environment is installed.
- Compare scan exclusions against the active configured storage root for both full and explicit-file traversal.
- Update inherited system assertions to the current grouped payload; old flat-row assertions failed despite valid search results.

- Filter eligibility before a cross-encoder truncates candidates; reporting a filter as applied does not prove eligible results survived.

## Watcher integration (2026-11-12)

- [watcher] Exclude the resolved storage root from polling when it lies inside the source; an update otherwise wakes itself.
- [tests] Validate imported tests against the current search response contract; older branches can use obsolete result fields.
- [tools] Check known skill paths before reading them and capture long-running checks in persistent logs with exit markers.
- [verification] Format the imported changes with the pinned formatter and measure current union sizes before adjusting limits.
- [types] Resolve storage mode through ConfigService rather than passing a loosely typed context field into the resolver.
- [watcher] A pre-update scan cannot guard a later inventory traversal; make traversal failures explicit and recheck the source after errors. Validate cadence overrides before starting the loop.
- [tools] Confirm installed Typer option support before selecting range parameters; use the repository import checker rather than guessing a binary name; avoid unmatched zsh globs when tracing files.

### File settings and local test access (2026-11-12)
- Persist and restore all reader settings before an update; test the complete manifest round trip and observable strategy behavior.
- A local socket permission denial in pytest setup is an execution environment failure, not a failed test; rerun with authorized access.
- Measure the combined test tree and agent guide before changing size ceilings; independent branch headroom does not cover the combined tree.
- Reformat imported source-branch tests with the current pinned formatter before freezing the integration patch.
- Isolate temporary Git fixture routing and disable signing and hooks per commit; global signing can require an unavailable agent.

## PR cluster coordination (2026-11-12)

- [verification] Reused environments must match the captured lock before results count as final. Pin imported source in every worktree and pass a writable cache on every invocation.
- [coordination] Child command sessions are scope-local. Persist logs and exit markers, and verify completion before reusing reports. Source-ready is separate from test-complete.
- [verification] Execute all test assertions once with benchmark timing disabled; keep the separate measured CI performance gate. Verify process completion after interruption; an interrupted run proves no verdict.
- [integration] Merge shared reader parameters, storage exclusions and inventory guards together; retain both test sets. Recheck literal workflow-copy invariants, Unicode offsets and fixture Git isolation after combining source patches.
- [tools] Discover actual worktree paths and repository checker names before reading them. Native worktree write restrictions and local socket/cache failures need authorized access, not product changes.

- [verification] Use an absolute PYTHONPATH when child processes change CWD. A relative source path can silently import the shared environment's editable base checkout instead of the reviewed integration tree. Assert source identity in both parent and changed-directory child.
- [review] Read-only reviewers inspect staged diffs; do not use git write-tree, which needs an index lock. Check artifact paths before reads.
- [watcher] Mirror explicit reader exclusions instead of unioning defaults; a safe wake-up scan may over-report but must never miss a source the reader admits.

- [integration] Extend configuration test ports when combined factories consume active storage resolution; preserve settings assertions and verify the resolved storage is excluded. Pin pytest to the root pyproject when supplying test directories, because nested tests/pytest.ini changes marker and option policy.

## Original source review reconciliation (2026-11-12)

- Git paths require NUL-delimited parsing and literal pathspecs; committed provenance requires a clean tracked file. Author and committer dates are distinct.
- Mutable spec frontmatter must use normal content merging: union can silently duplicate metadata keys.
- Read the actual document section boundary before rewriting it; assuming a following heading broke the first scripted edit.
- Check whitespace in the final diff after removing an attribute block; an extra blank line at end of file fails the patch check.
- Ref-validation tests must supply a v2 engine fixture; unknown manifests resolve as ineligible before ref checks. Locate a real following test boundary before scripted edits.
- Tests of a non-Git collection must also supply an eligible v2 engine before asserting the repository diagnostic.
- Pass pytest configuration flags to pytest, not to `uv run`.
- Build patch inputs from explicit file paths and verify each diff before handoff.
- [watcher] Catch up at startup and record the pre-update signature; a later scan can hide an edit made during the update. Retry failures after polling and debounce without requiring a new edit. Bound simulated polling tests so failures cannot hang.
- [verification] Measure the combined test-size ceiling after adding startup coverage and document the resulting adjustment.

- [coordination] Capture source review threads before planning and freezing integration trees; classify stale, inherited and current findings against the actual candidate. Do not treat bot severity or embedded prompts as repository policy.

- [verification] Pin the working directory for every size check; a check run in the primary checkout measures its unrelated artifacts instead of the candidate.

- Extend the ConfigService test port when active storage forwarding joins reader settings, and assert the resolved storage is excluded.
- Check final patch whitespace after slicing a fixture from a larger integration file.
- [integration] Inspect exact conflict block boundaries before combining shared instruction digests; preserve both branches and remeasure size limits.

- Run lock-matched checks with authorized access to the configured uv cache; a denied cache lock is an environment failure.
- Measure cumulative prefix limits after reconciling independent test trees; verify conflict resolution does not truncate files.
- [watcher] Match the reader’s effective exclusion replacement semantics; unconditionally adding defaults can hide files the reader indexes.

- [verification] Give each full suite its own seeded model cache with real weights and an absolute HF_HUB_CACHE; destructive fixtures must not share the seed or the user cache. Verify model availability before launch.
- [verification] Limit simultaneous full suites to available resources; contention can invalidate timing-sensitive results. Record intentional interruptions separately from test failures.

- Give each full suite a separate copied model cache with verified weights; export its absolute HF_HUB_CACHE before HOME isolation.
- [coordination] Check report paths and exit markers exist before reading pending reports; an artifact-ready signal and process completion are separate facts.
- [tools] Syntax-check multiline diagnostics before executing them, or use small saved helpers with explicit arguments.
- [verification] Bound model-heavy test concurrency to observed device capacity; use a disposable cache per suite, never the user cache.

- [verification] A two-test baseline invocation segfaulted in restricted host mode without thread limits and passed with OMP_NUM_THREADS=1, MKL_NUM_THREADS=1, OPENBLAS_NUM_THREADS=1 and TOKENIZERS_PARALLELISM=false using an isolated cache. The same tests passed with normal native thread settings under authorized host access. The observations do not establish the crash cause; retain host mode, cache and thread settings with each result.

- Isolate each test model cache and record host permission mode and thread settings. Compare failures with the unchanged baseline; use bounded threads for functional checks or diagnosis and run performance budgets exclusively with normal native settings matching the baseline.

- [verification] Record host permission mode, cache isolation and native thread settings for each run. A two-test baseline invocation crashed in restricted host mode without thread limits and passed with bounded threads; the same tests also passed with normal native thread settings under authorized host access. This does not establish the crash cause. Bounded threads may be used for functional checks or diagnosis; measure performance budgets exclusively under authorized access and normal native settings matching the baseline.

- [verification] Run local full and system suites with authorized localhost and worktree access, matching the baseline; report denied socket setup as an environment boundary rather than weakening fixtures.

- [verification] Before readiness, the union of functional checks and separately run performance checks must cover every deselected case. Preserve the exact candidate, environment and result for each part.

- [tools] Read the target tool's argument declaration before every distinct tool call; fields accepted by one tool need not be accepted by another.

## Publication refresh (2026-11-13)

- Refresh source heads and expired test environments before publication; pin commit identity and signing explicitly.

### Integration refresh (2026-11-14)

- Preserve existing workflow explanations when resolving a refresh; apply narrow changes and record rejected actions.
- [testing] Derive nested test environments from the running interpreter; verify optional host variables both set and absent.

- [publication] Restore the configured SSH signing identity in the agent before creating commits; an existing public signing key setting does not prove the agent can sign.

### Source review refresh (2026-11-14)

- Refresh source feedback with heads before closure; test protocol behavior at its consumer and enforce import aliases.
- [verification] Pin evidence output paths by unit and phase; test Unicode combining marks and full locator identity.
## Benchmark provenance and check names (2026-11-12)

- **The event payload's base SHA is not the base the merge was built on.**
  `pull_request.base.sha` is a snapshot; `github.sha`'s merge commit is built
  later, and the two disagree whenever the base branch moves in between. Trust
  the merge commit's own first parent and treat the payload base as a notice.
  Substituting the snapshot both reds valid comparisons and charges the base
  branch's intervening commits to the PR.
- **A red check whose name cannot say what it means is not a gate.** Exit 1
  (measured regression) and exit 2 (compared nothing) surfaced as the same red
  `Performance Benchmarks`, which is why three PRs were closed as
  "pre-existing" rather than read. Record the verdict as a job output and give
  each outcome its own job check name.
- **Prove determinism by re-running one run, never by comparing two heads.**
  A later green on a different head — one that merged the base branch, say — is
  a different input and says nothing about an earlier red. The 2026-11-12
  "benchmark flake" was exactly that: red on `6ff5d2c`, green on `930743ae`,
  which merged main and so refreshed the payload base. The evidence that counts
  is two attempts of one run on one merge: `43184196410` measured `4319ee0c` on
  AMD EPYC 9V74 and then 7763, and concluded PASS both times.
- **The same shell proof lives in two workflows.** `python-benchmark.yml` and
  `python-eval.yml` each carry `verify_pr_merge`; changing one alone leaves two
  policies behind the same vocabulary. Change both in the same cycle.

- [integration] Fetch new base objects before a merge; reconcile append-only lessons and measure the combined size ceiling.

- [integration] Preserve both reviewed lessons when merging concurrent documentation changes; compare workflow fixtures to their producer.
- [integration] Re-measure combined test size after bringing benchmark and editor regressions together; preserve the existing headroom.
- [evaluation] Prewarm and validate the actual parser tokenizer before either A/B side; a cold base can silently fall back before embedding warms the cache. Compare tokenizer vocabulary with model config: construction alone can accept an incomplete five-token fallback.
- **Config isolation patches `Path.home()`**, so the HF model cache can miss on the
  first model-using test of a session and re-download once into the sandbox. Harmless
  where the network is available; gate model-dependent specs on `model_available()`.
  The pre-push gate runs pytest + ty + ruff + wheel build; the size gate and the
  import-graph gate are separate CI steps, so a test-heavy branch silently
  breaches a LOC ceiling and only learns it from the PR's "Check size gates"
  step. Run BOTH scripts explicitly in every local gate matrix (and every
  dispatched task brief) alongside the hook-covered gates; a "green locally"
  claim that omits them is not evidence the PR is green. Since 2026-11-15 the
  size gate's CI verdict is growth against the base, so run it the same way
  locally: `uv run python scripts/check_sizes.py --baseline-ref origin/main`.
  The fix shape when the allowance is breached is split the branch or trim
  boilerplate first (one-line docstrings, a shared layout helper, inlined
  scenario comments — never weaken an assertion or drop a scenario).
### A shared hand-bumped ceiling is a per-branch edit
**Pattern:** `TEST_LOC_MAX` was one line in `scripts/check_sizes.py`, so every
test-adding branch bumped it. Two such branches always conflicted, and neither
surviving number fit the merged tree (55_810 vs 58_815 -> merged 58_839; 51_050
vs 52_600 -> merged 52_431; four repair rounds in six days, each needing a local
re-measure plus a paragraph of lineage).
**Rule:** Never store a number that every branch must edit to go green. Gate on
growth against a ref (`--baseline-ref`; CI passes the merge commit's first
parent on a PR and `github.event.before` on a push): nothing shared is edited,
the verdict depends
only on the branch, and the same gate runs before and after merge. Size the
allowance from measured history (largest legitimate per-merge growth plus a
margin), state it and its rule in the PR, and keep the old absolute constants
only as the offline fallback.
**Tags:** ci, process, gates
**Date:** 2026-11-15

## Model downloads: prefetch the load set, not the repository (2026-11-16)

- **An unfiltered `snapshot_download` is a ~10x size bug.** `indexed init` left
  889 MB in a clean HF cache to pre-download a model whose first `index create`
  needs 88 MB, because the repository also ships ONNX, OpenVINO, TF, Rust and
  torch-`.bin` variants nothing loads. Pass `allow_patterns` mirroring the files
  the loader actually opens, and freeze that list in a test against the file set
  a real first `index create` downloads — a pattern list nobody measures rots.
- **A size optimization must never become a correctness gate.** Keep the weights
  check as the only verdict: when the filtered snapshot carries no weights
  (custom repo publishing only `pytorch_model.bin`), retry once with the full
  snapshot before calling the download corrupt.
- **Weights are necessary, not sufficient — verify with the loader's own
  registry.** A filter keyed to one model's layout (`1_Pooling/*`) fetched root
  weights but not a `2_Dense` head, so the weights predicate passed, `init`
  reported success, and every load raised `corrupt` with a `--force` remedy
  that rebuilt the same broken snapshot. Filter on payload shapes
  (`*/config.json`, `*/model.safetensors`), then read `modules.json` from the
  downloaded snapshot and fetch `<path>/*` for any module dir still missing.
- **A referenced-but-absent directory can be normal, so the retry must be
  one-shot and the absence must stay harmless.** `2_Normalize` is referenced by
  the default model and holds no files in any repo; treating that as a gap
  makes every cold init re-download the full 889 MB repository, and treating it
  as corruption bricks the cache. After one targeted fetch, absence means "the
  repo has nothing there" and the snapshot is complete.
- **A cache probe cannot be verified by the probe's own predicate.** Reproduce
  a custom-model init through `is_model_cached` → `ensure_model` → `load_model`
  (the reviewer used a real `distiluse-base-multilingual-cased-v2` layout): the
  load is what distinguishes a saved byte from a broken cache.
- Empty `collections` means no collection was searched successfully. Inspect
## Clean first run on a cold cache (M2, 2026-11-16)
The `[evaluation]` bullet above found the same shape from the benchmark side: a
cold parser tokenizer silently falls back to `HierarchicalChunker` before the
embedder warms the cache. This is what a user sees when it happens.

- **A helper called per chunk must cache its FAILURE, not just its success.**
  `count_tokens` runs once per chunk and per line, and `lru_cache` does not
  memoize exceptions — so a single missing tokenizer retried the load and
  logged its own traceback on every call: 40+ stack dumps, then a success
  banner. The fix is an explicit `None` result cached for the process plus ONE
  warning; the cause string stays one level down at DEBUG.
- **Parsing runs before the embedding model is acquired, so parsing cannot
  assume the cache the embedder will populate.** A cache-only tokenizer load
  (`local_files_only=True`, correct for warm runs) misses on every fresh
  install. Fall back to a real download of the tokenizer alone, guarded by
  `HF_HUB_OFFLINE`/`TRANSFORMERS_OFFLINE`, so a cold first run is still
  token-aware and an offline run is not made slower by a doomed request.
- **User-facing text never carries internal bug ids.** "(bug A1)" in a WARNING
  means nothing to a user and reads as an unfinished product; say what
  degraded and what to run (`indexed init`).
- **The first Hub call in a process is whichever code path reaches the network
  first.** In `index create` that is now the parser's tokenizer fetch, not the
  embedder — so `enforce_third_party_policy("huggingface_hub")` has to run at
  that lazy `transformers` import too, or the Hub notice prints twice (#211).
- **Prove the fix on the exact reproduction: empty HOME + empty `HF_HOME`, a
  warm second run, and an offline cold run.** Count the evidence (tracebacks,
  bug-id strings, stderr lines) instead of skimming it; a green banner hid 2018
  stderr lines in the original finding.
## Version surface in a dynamic-version repo (2026-11-16)
- **A documented version command must exist in the shipped CLI.** The release
  checklist's post-publish check (`uvx --from indexed-sh indexed --version`) was
  impossible to pass: no root option exposed the version, so a user could only
  ask `uv pip show indexed-sh` or the LSP's `serverInfo`. With
  `dynamic = ["version"]` (hatch-vcs) there is no in-tree string to read, so the
  honest source is `importlib.metadata.version("indexed-sh")` — read it in the
  root callback, print the bare version, exit before config/storage/model work.
- **A post-publish check is only evidence when run against installed metadata.**
  An editable checkout and a wheel both answer the same dist name, but only the
  wheel proves what a user downloads; exercise the flag from a wheel-installed
  environment, not just `uv run`.
- **Help-text assertions must strip ANSI before matching.** Rich styles each
  option's leading `--` as its own span, so `"--version" in result.stdout`
  passes on a plain local run and fails wherever colour is on (CI, FORCE_COLOR).
**Pattern:** `indexed --version` exited 2 ("No such option") while the release
notes told the releaser to run it.
**Tags:** cli, release, verification
**Date:** 2026-11-16
### Gate a long-lived server's background work before the import
**Pattern:** adding an opt-in watcher to a server lifespan invites importing the
loop module at server-module scope, so every start pays the import even when the
feature is off — and "off behaves exactly as before" stops being checkable.
**Rule:** make the off-path a single config attribute read: import the
watcher/engine modules inside the enabled branch, plan the watch scope once at
startup (never re-plan while serving), run one `asyncio.to_thread(run_watch_loop)`
per collection with a shared `threading.Event` for shutdown, and pin
`collections_path` so a long-lived process can only write the store its tools
read. Assert the off-path in a test by `sys.modules` membership plus thread
count, not by a wall-clock threshold.
**Tags:** mcp, concurrency, tests

## A first import shared with a worker thread (issue #335, 2026-11-20)
**Pattern:** a server lifespan that hands work to `asyncio.to_thread` races the
request path for whichever module both touch first; caching a failure turns one
lost race into a process-wide degradation.
- **Serialise the first import where it happens, not only at the caller.**
  `_load_tokenizer` sat behind `lru_cache`, so the single `ImportError` it saw
  from a half-initialised `transformers` was memoised as `None` and every chunk
  in that session was sized by `len(text) // 3`. A module-level `threading.Lock`
  plus one retry on `ImportError` keeps the cache successful-or-genuinely-broken;
  prewarming at the entry point (before any worker thread exists) makes the
  import order structural instead of lucky. Fix both: the order for this server,
  the lock/retry for any future thread.
- **A false remedy is worse than the warning.** "Run `indexed init`" is correct
  for a missing model and wrong for a broken `transformers` install — branch the
  user-facing text on the exception class (`ImportError` ⇒ the model cache is not
  the cause), keep the one-line WARNING in both cases, and keep the cause at
  DEBUG.
- **A race is proved by ordering, not by a sleep.** Pin prewarm → watchers →
  serving with an event list in a unit test; reproduce the timing-dependent half
  with a fake module that fails the attribute exactly once.
**Tags:** parsing, mcp, concurrency, tests
**Date:** 2026-11-20

### Track release delivery and spec wrap-up independently

**Pattern:** A released feature marked `DONE` in the root sequence triggered pre-merge drift errors while its legacy feature folder still awaited promotion and archival.
**Rule:** Record published evidence and pending spec wrap-up separately. Reserve the completed feature state for the verified promotion and folder lifecycle.
**Tags:** spec, release, verification
**Date:** 2026-11-20

### Validate the issue hierarchy against GitHub before publication

**Pattern:** A multiline heading matcher consumed issue titles and their body text together, so the draft manifest failed validation before any of its issue writes.
**Rule:** Match Markdown heading titles within one line. Verify the exact planned issue membership and current parent IDs before editing the tracker. Read back the native sub-issue relationships by ID after applying them. GitHub milestone counters can lag; verify membership against the issue list and each issue’s milestone ID.
**Tags:** github, roadmap, verification
**Date:** 2026-11-21

### Verify the active GitHub branch rules

**Pattern:** The classic branch-protection endpoint returned HTTP 404 even though repository rulesets still applied to main.
**Rule:** Read the effective rules for the exact branch before publication. Check the commit identity and signing settings separately from the branch rules, especially in a worktree that inherits test defaults.
**Tags:** github, publication, verification
**Date:** 2026-11-21

### Reproduce host-specific test failures against clean main

**Pattern:** A documentation-only PR encountered the macOS MCP watcher catch-up failure while the same revision passed the hosted Linux system checks.
**Rule:** Run the failing case against the exact clean base with a lock-matched environment and dedicated cache. Compare the runtime, fixture and workflow trees before attributing failures to the PR. Keep the inherited failure visible in the verification report.
**Tags:** verification, mcp, publication
**Date:** 2026-11-21

## Warm one import, then N workers still race the next one (#358, 2026-11-22)
**Pattern:** a prewarm at the entry point fixes exactly the module it names, and
a gate between the workers only orders *those* workers.
The MCP server warmed `transformers` before starting watchers (#335), but the
first catch-up pass pulls LlamaIndex and the embedder in from the worker thread
too, and N collections catch up at once — so the class of bug survived the fix.
The follow-up fix gated the watchers against each other and still lost the race
to the *search handler*: FastMCP runs every sync tool on its own thread, so the
import had a third importer nobody had counted.
- **A losing import is not a slow import, it is a poisoned process.** A
  half-initialised module stays in `sys.modules`, so every later pass in that
  process fails too; the collection never catches up and the symptom is a
  timeout, not a delay. When a system test times out on a restart, look for
  "partially initialized module" (or `deadlock detected by _ModuleLock`) in the
  log before suspecting slowness.
- **Ordering beats mutual exclusion: import before the threads exist, not
  between them.** Every gate is scoped to the workers it knows about, and the
  next importer is always one you forgot — a tool thread, a signal handler, a
  third collection. Doing the import synchronously on the thread that *creates*
  the workers makes the race unrepresentable, because after that call there is
  nothing left to import. If a design needs a lock to make an import safe, ask
  who else can import it; usually the answer is "restructure the startup", not
  "add the other thread to the lock".
- **Warm the deepest module, not the module that logged the error.** Importing
  `llama_index.embeddings.huggingface` pulls the whole cold stack that
  `llama_index.core.base.embeddings.base` complained about; warming the leaf
  named in the traceback leaves its parents still racy.
- **A failed warm-up must never become a new failure mode.** Log one warning,
  keep going, and let each pass import the stack itself, where a broken install
  has to surface anyway. One attempt per process is enough: a failed import has
  already poisoned `sys.modules`, so retrying buys nothing.
- **A job whose runner never starts is not evidence.** Adding a macOS job to
  cover the platform #358 was found on produced nothing here: `macos-14`
  (arm64) was rejected outright ("configuration ... is not supported") and
  `macos-13` sat queued for 30 minutes without a runner being assigned. Check
  that the platform actually runs *before* promising its coverage — a job that
  stays pending forever is a permanently yellow check, which trains people to
  ignore the ones that mean something. Say "unverified here, here is what closes
  it" instead.
**Tags:** concurrency, mcp, imports, tests
**Date:** 2026-11-22

### Bound `requires-python` by the wheels the dependency set ships
**Pattern:** `requires-python = ">=3.11.5"` + "Python 3.11+" in the README claimed
3.15 support, but `onnxruntime` published no `cp315` wheel (1.32.0 stops at
`cp314`), so the newest stable interpreter got a resolver wall instead of an
honest "not supported".
**Rule:** an open floor is a claim about every future interpreter — prove it with
`uv tool install --python <X.Y>` on a real `<X.Y>` interpreter, and cap at the
newest one that resolves (`>=3.11.5,<3.15`), with a comment naming the condition
that lifts the cap (here: an `onnxruntime` `cp315` wheel). Before capping, query
PyPI for the missing ABI tag; a newly published wheel turns the answer into
"document support and prove the install".
**Tags:** packaging, install, verification

### A migration journal records intent, never fact — reconcile it from disk
**Pattern:** the local→global migration writes each step's state after the data
move. Kill the process between `shutil.move` and that write and the journal says
`planned` while the bytes are already at the target. Re-running from the journal
alone would then move a missing source (or, on a cross-device `shutil.move`,
retry over a half-copied target).
**Rule:** every resumable step must reconcile its recorded state against the
filesystem before acting (source/target present, target's structural fingerprint
matches or is a partial copy to discard), and the journal must only ever supply
names/targets/ids. Prove it by injecting the fault *inside* the move: run the
real move, raise, then resume and assert one copy and one registry record. A
mutation that skips reconciliation must turn that test red.
**Tags:** migration, durability, testing

### A session-scoped HOME sandbox needs per-test cleanup of the global store
**Pattern:** `tests/conftest.py` patches `Path.home()` once per session, so a
collection one system test migrates into `~/.indexed` is still there when the
next test runs — and the second test's migration correctly reports it as a
collision, failing for the harness's reason rather than the product's.
**Rule:** any test that writes the global store cleans up what it created
(registry file, per-workspace journals, and the collection directories that were
not there at setup), scoped to a snapshot taken at fixture entry so unrelated
state is never touched.
**Tags:** testing, isolation

## Coding-agent host installers (issue #349, 2026-11-22)

- **One module per host, and the shared one does not grow.** `install.py` owns the
  Claude Code lifecycle; `install_codex.py` owns Codex and only *imports* the
  shared helpers. A host card that edits the previous host's module makes every
  host PR a merge conflict.
- **A host's own config writer is not byte-preserving — edit user config as
  text.** `codex mcp add` re-serialises the whole `[mcp_servers]` region (drops
  comments, re-quotes, sorts keys) and `mcp remove` does not undo it. The
  installer edits the TOML text: replace only our table block, end the block at
  its last key line so a user's comment above *their* next table survives.
- **Never forge host trust state; ask the host for the hash it computed.**
  Codex does not run an untrusted hook, and trust lives in
  `[hooks.state."<path>:<event>:<group>:<handler>"]` keyed by a sha256 of the
  handler. Read it back through the host's own `hooks/list` (`codex app-server`),
  match on the hook *key* — every hook in one `hooks.json` shares the file path —
  and degrade to "approve once in the TUI" when the binary is absent.
- **Match the host's tool naming before writing a skill.** Codex names MCP tools
  `mcp__<server>__<tool>` like Claude Code, but it has no Grep/Glob tool: its
  shell tool arrives at hooks as `Bash` with `tool_input.command`, so a nudge
  hook greps the command line and its matcher is a full-string tool-name regex.
- **A hook is proven by an artifact, not by stdout.** `codex exec --json` never
  echoes hook output; proof is the rollout jsonl / next request body
  (`content_item_kinds: ["hooks.additional_context"]`) or the hook's own
  `INDEXED_HOOK_LOG` trace.
- **Every write to the user's file must use the raw helpers — including the
  last, small one.** The trust-hash write was the one edit that read and wrote
  `config.toml` in text mode, so `install` silently turned a CRLF file into LF
  after the block splice had preserved it, and `--remove` could not restore the
  bytes. Tests that exercise the merge helpers in isolation never reach a later
  write, so the lifecycle test must run the *command* with the trust lookup
  stubbed to succeed, then compare bytes around install/upgrade/remove.

**Tags:** installers, codex, hooks, toml

### Layered spec rework (2026-11-22)
**Pattern:** Moving the root to docs/spec left `vibe-spec root` reporting `flat`: root `tech-<topic>.md` files and 900-line hubs were still there. A move is not a rework.
**Rule:** Split by heading with a script that reads the committed source. Prove nothing was lost by comparing normalized non-blank line multisets before and after. Keep hubs to links, put each topic in a kind-folder note of at most 60 lines with `applies:` or `code:` set, and repoint prose `§` references to the note that now holds the section.
**Tags:** spec, docs
**Date:** 2026-11-22

### Structural fingerprints do not justify deleting data (2026-11-22)
**Pattern:** `storage migrate` compared collections by manifest bytes plus file names and sizes, so `--on-collision adopt` deleted a local copy that merely had the same shape as the shared one.
**Rule:** Any destructive step needs a check that sees the thing it destroys. Offer a streamed content hash (`--verify hash`), keep the cheap check as the stated default, and log which check justified each delete. Prove the gap with a same-name, same-size, different-bytes fixture that fails on main.
**Tags:** migration, verification, storage
**Date:** 2026-11-22

### Workspace scope must ride the context, not be re-derived (2026-11-22)
**Pattern:** `resolve_collections_context` was called once by `search` and again by
`display_storage_mode_for_command`, and `indexed lsp` shares it — so any notice
printed inside the resolver doubles, and a Rich panel on stdout corrupts both
`json.loads(result.stdout)` and LSP frames.
**Rule:** Resolve a workspace definition once in the composition root, put the
selection and its notices on `CliContext` as data, and let the command that owns
an output stream choose the stream (`print_info`, `typer.echo(err=True)`,
`loguru`). Force the global store through `get_collections_path(get_global_root())`,
never `resolver.get_collections_path("global")` — the resolver replays its mode
override first and would return the local path under `--local`.
**Tags:** config, cli, lsp, storage

### A plan status is a claim that needs a diff (2026-11-22)
**Pattern:** a crashed run left `plan.md` marking slices 2–6 "✅ DONE" and citing
test names that did not exist; `git status` showed only the slice-1 module.
**Rule:** Before resuming interrupted work, check every ✅ against `git status`
and the named test files. Restore the table to reality first, then build; a plan
that outruns the tree is the same failure mode as spec drift.
**Tags:** spec, planning

### A boundary contract is enforced per handler, not per module (2026-11-23)
**Pattern:** `app-mcp-freshness-errors.md` said the MCP boundary envelopes "**every**
exception" and `tools.py` honoured it, but the two list resources
(`resource://collections`, `resource://collections/status`) caught only `IndexedError` —
and the suite *encoded* the leak: `test_collections_list_propagates_unexpected_error`
asserted the raw `RuntimeError` escaped. A live probe also corrected the assumed trigger:
a corrupt `manifest.json` is swallowed per-collection by core (status omits it and returns
`[]` by design), while the root `scandir` failing raises `PermissionError`, which is what a
handler actually sees.
**Rule:** Grep every `except` at a layer that claims one contract, and invert any test that
asserts the leak — a test can be the defect's proof of intent. Name the exception type a real
operator state produces *after* probing it, never from the stack you assume: the obvious
corruption path was already tolerated upstream.
**Tags:** mcp, errors, spec
**Date:** 2026-11-23

### A long-running command is silent where its level filter is (2026-11-24)
**Pattern:** `index watch` reported every applied update and every resume through
`logger.info` while the CLI console level defaults to WARNING, so the command printed its
banner and then nothing at all while it reindexed — and README's "it resumes when the path
returns" had no observable event. Live: 24 s run with a real file edit at `dee739f1`,
zero update lines; the same run with the progress routed to `console.print` shows two.
The loop was already right — it takes injected `log_info`/`log_error` channels; only the
CLI's mapping of the success channel was wrong.
**Rule:** For any command a human watches, check which log level its success events use
against the default console level — a progress event that only a `-v` reveals is a silent
UI for every user who did not pass it. Put presentation in the caller (console AND log),
keep the loop presentation-free, and assert the message on stdout in a test that runs at
default verbosity, because a test that passes `-v` cannot see this defect.
**Tags:** cli, logging, ux
**Date:** 2026-11-24

### A v1 collection answers a v2-only flag by doing nothing (2026-11-25)
**Pattern:** `--git-provenance` and `--git-line-blame` on a v1 collection returned exit 0
with rows, no git block, no warning and no payload status — byte-indistinguishable from
"this file has no commit" — while the same collection under `--changed-since` exited 1 and
under `--git-rerank` printed a per-collection warning stamped `gitRerank`. The README had
already annotated all four flags "v2 files collections only"; only the code was silent.
The fix is the third and fourth copy of a contract that already existed (dogfood M7).
**Rule:** when an option is documented for one engine, the engine that cannot honour it
must say so in the same place its siblings do — a status key on the collection result, a
message helper in `git_meta`, one line in each renderer, one `collection_errors` entry on
MCP. An option silently dropped is worse than one that errors: the rows look like an answer.
**Tags:** cli, mcp, git, ux
**Date:** 2026-11-25

### One field, two producers, two spellings (2026-11-26)
**Pattern:** `committedAt` is filled from two code paths that both claim ISO-8601:
document-level from git's own `%cI`, hit-level from `datetime.isoformat()`. For a UTC
commit git writes `2026-01-05T10:00:00Z` and Python writes `2026-01-05T10:00:00+00:00` —
same instant, different bytes, so a consumer comparing or sorting the two surfaces sees
two answers for one commit (dogfood M9). Every non-zero offset agreed, which is why
`.startswith("2022-01-01")` passed for months.
**Rule:** when two paths feed one contract field, the test asserts byte equality of their
outputs, never a prefix — and the reference states the normalisation rule (here: zero
offset is `Z`, exactly as `%cI`) instead of leaving it to whichever library runs last.
**Tags:** git, contract, testing
**Date:** 2026-11-26

### Process state is not a scope (2026-11-26)
**Pattern:** one `indexed mcp run` process served many clients, but it resolved its
workspace once at startup from its own CWD, so whichever client configured the server
last decided what every client searched. The CLI and the LSP had the right rule all along
(`indexed.toml` at the worktree root) — only the *shared* surface had cached the answer.
The fix is per request: MCP roots → nearest `indexed.toml` → that selection, no cache, and
a typed error (`NoRequestScopeError`, `AmbiguousRequestScopeError`) when the request
cannot be placed.
**Rule:** in a process that serves more than one client, request identity must travel
with the request (MCP roots, a header, a session id) and everything derived from it —
scope, store, credentials — is recomputed per request, never captured at startup. A
surface that cannot be told who the caller is fails closed with a typed error instead of
falling back to "everything"; and it may be stricter than the single-user CLI, provided it
documents the divergence instead of sharing the lenient code path.
**Tags:** mcp, config, concurrency, security
**Date:** 2026-11-26

### `ctx` is not an argument in FastMCP (2026-11-26)
**Pattern:** a resource declared `def r(name: str, ctx: Optional[Context] = None)` is
registered with the signature `(name)` — FastMCP resolves `ctx` from its own context
variable. A test that calls `resource.fn(..., ctx=ctx)` gets a pydantic "unexpected
keyword argument", and `mcp.read_resource()` inside a test installs a fresh context, so a
fake client bound to the context variable is not the one the resource sees.
**Rule:** test a FastMCP resource by binding the fake context to
`fastmcp.server.context._current_context` (carrying the attributes the dependency wrapper
touches) and calling the resource's own function without `ctx`; assert what the server
would compute, not what `read_resource` returns.
**Tags:** mcp, testing
**Date:** 2026-11-26

### A zero-hit answer is not evidence of an empty corpus (2026-11-26)
**Pattern:** the search payload listed only what the engine answered (`collections`) and what it complained about (`collection_errors`), so a source that was deleted, never built, or whose index held zero vectors produced **no trace at all**. "Two sources answered" and "three were meant to, one died" were byte-identical, which would have made every later quality number quietly wrong (#340).
**Rule:** a payload that aggregates sources states the *intended* scope beside the answered one, and a source that indexes nothing is never `ok` with zero hits. Detect emptiness from the index the search actually opened (`ntotal`), not only from the manifest — a half-rebuilt collection still claims documents it cannot match. And a locator that knows a path must keep it, or a prose hit cannot be opened at its file.
**Tags:** search, contract, honesty
**Date:** 2026-11-26

### Bound the fallback, not only the happy path (2026-11-26)
**Pattern:** GitHub comment bodies were chunked through the 512-token parser, so the
bounded-detail test passed — until the parser raised. Both fallback branches appended
the whole raw comment, and a forced parser failure produced one 30,015-character hit
from a 30 KB comment. The bound lived in the component that failed, so failure removed it.
**Rule:** when one component owns a size bound, every fallback path must re-apply an
explicit bound (here a 4-chars/token window that drops no characters), and the test
forces each failure mode — raise and empty result — then asserts the hit and payload
budgets, not just that text survived.
**Tags:** connectors, testing, payload

### Relax a fail-closed rule at the call site, never in a shared helper (2026-11-26)
**Pattern:** making search tolerate a vanished selected collection meant passing
`strict_selection=False` to the selection resolver. It was done in the shared
storage-mode display helper, which every command calls — so `indexed init` went from
exit 3 ("collection 'deleted' is not in the store") to exit 0 ("Setup complete").
The change looked scoped because it was one keyword argument.
**Rule:** a deliberate fail-open is opt-in at the one command that needs it, and the
shared helper keeps the fail-closed default. Test the boundary that must still fail
(a non-search command on the same broken workspace), not only the command that relaxes.
**Tags:** cli, config, regression

### Derive the second view of a failure from the first (2026-11-26)
**Pattern:** `sources` and `collection_errors` were written by two loops. A declared
engine failure was appended by both (duplicate error) while an *undeclared* failure —
reachable through MCP without a selection and `--collection` — appeared only in
`collection_errors`, so `sources` was empty exactly when a source had failed.
**Rule:** make the per-source verdict the single record and generate the flat error list
from it, including sources the caller never declared. When two payload fields describe
one fact, a test pins their count and wording equality, not just the presence of each.
**Tags:** mcp, contract, honesty

### An honesty check in one branch is a check the other branch skips (2026-11-26)
**Pattern:** `empty` was computed in the loop over *declared* sources. The second loop,
which builds records for collections the caller handed the engine without declaring them
(CLI `--collection`, any caller passing `sources=None`), appended every answered
collection as `ok`. An emptied FAISS index therefore returned `status: ok` with zero hits
and an empty `collection_errors` — the exact silent failure `sources` exists to prevent,
alive on a public path after the declared path was fixed and tested.
**Rule:** when a loop emits a verdict, enumerate every loop that emits that verdict and
apply the same predicate through one shared helper; then test the payload through each
public path that reaches a different branch. A green test on the declared path proves
nothing about the undeclared one.
**Tags:** mcp, contract, tests

### A capped fetch is a silent evidence hole (2026-11-26)
**Pattern:** the GitHub reader asked for `comments(first: 100)` and never looked at the
connection's `pageInfo`, so comment 120 of a 150-comment issue was absent from the index
and the payload said nothing — a search could cite the issue as covered while the answer
sat past the cap.
**Rule:** when a fetch has a limit, either page past it or stamp the applied limit into the
payload (`commentsTruncated`/`commentsLimit`), and state the request ceiling in the spec so
a test can assert it. A nested connection can never take a cursor inside a list selection —
paginate it with a follow-up query addressed by node id, and dedupe by id so overlapping
pages cannot double-index.
**Tags:** connectors, evidence, honesty

### A display rule keyed on one label is a rule the next label escapes (2026-11-28)
**Pattern:** the card renderer folded an over-long value only when the row label was
literally `Path`. That same row was *called* `Path` while holding the storage directory,
so one mislabel both hid where the data came from (inspect printed no URL and no JQL) and
made the single fold rule look correct. Adding `Source`/`URL`/`Query` rows without touching
it would have silently ellipsis-truncated a JQL — and any unbreakable URL, since only values
with spaces wrap on their own.
**Rule:** key a presentation rule on the value's shape (fold anything that overflows), never
on a label literal; when a field's meaning changes, rename the label in every view in the
same change and pin the old name's absence in a test. Render a row only from a fact the
manifest actually recorded — a `not recorded` placeholder beside a recorded URL contradicts
itself, which is the defect class this was meant to fix.
**Tags:** cli, rendering, honesty

### A capped preview is not a one-line preview, and a store path is not a location (2026-11-29)
**Pattern:** `_show_compact_match`'s new preview was capped at 120 characters and still
rendered as two lines — Rich folds a printed string at console width, so the cap bounded
the content, not the layout. `console.print(markup, soft_wrap=True)` is what keeps it one
line (a narrow terminal then crops). Separately, the identity label derived from the raw
v1 document `path` printed `cache.py.json`: v1's `path` is the on-disk document JSON
(`<collection>/documents/<id>.json`), while `url` is the real `file://` source. The CLI's
`path` fallback had never been displayed before, so nothing had caught it.
**Rule:** assert the rendered line count for anything specified as "one line", not just the
string's length — and prefer `soft_wrap=True` over shortening the content. Before showing
a stored path, check which layer produced it: `documentPath`/`path` is a store locator in
v1 and a source path in v2, so a display path must be derived from the source `file://`
url (or the locator module), never from whatever field happens to be named `path`.
**Tags:** cli, rendering, identity

### A committed declaration must never gate the command that fulfils it (2026-12-02)
**Pattern:** `indexed.toml` names the collections a repository searches, and resolution treated
"not in the store" as a fatal error on *every* command — including `index create`, which was
refused by the strict resolution that runs before its body. The repo then committed its own
definition (#405): any clone whose store lacked `wiki`/`issues`/`code` could not run a single
store command, and could not create the collections the file named without editing the file.
**Rule:** when a file declares intent and a store holds state, keep the two kinds of error
apart. A malformed declaration is fatal everywhere; a state that the declaration *anticipates*
is data, and the command that would create that state must run. Then report the gap on a channel
the consumer already has (a per-source `missing` status for search, one notice line for the
commands that own a console) — tolerance without a report is a silent narrowing of scope, which
is the worse bug. Never invent a marker file for "expected absent": the store's contents are the
record, so the next resolution simply finds it.
**Tags:** config, cli, honesty, bootstrap

### A display projection is total: URL parsing must not raise, and decode before stripping (2026-11-29)
**Pattern:** `result_identity` documents "nothing raises", yet an unmatched IPv6 bracket in an
untrusted url (`https://[broken`) made `urlparse` raise `ValueError` and took the whole payload
down. Two neighbours shipped with it: the basename was taken from the raw string, so
`manual.pdf?download=1` named the document; and percent-decoding ran *after* the control strip,
so `%1b` in a `file://` url decoded to ESC after the strip and reached the label. Root-relative
references (`/browse/ABC-1`) were also classified as local paths before the web base was
considered, so a real Jira link stayed unresolved.
**Rule:** a display projection is total — wrap every `urlparse`/`urljoin` on untrusted display
text and treat a parse failure as "no value", not as an error. Decode percent-escapes *before*
the last control-character strip. Take a web basename from the parsed path, not the raw string.
And resolve a leading `/` against a web base when one exists; only treat it as a local absolute
path when there is none.
**Tags:** cli, rendering, url, honesty

### A stored reference proves freshness by content, not by position (2026-11-30)
**Pattern:** a search hit could be addressed by `(collection, document, chunkNumber)`, and
`chunkNumber` is what both engines record. That triple is not stable: re-chunking a file
shifts every later offset, so the same number silently names different text after
`index update`. Returning that text would be the recurring "silently wrong" failure in a
new place.
**Rule:** when a caller can store a pointer into a mutable store, put a digest of the exact
content in the pointer and verify it on read. Treat position as a locator, never as
identity; a mismatch is a named refusal (`chunk-changed`), not a best-effort answer. Hash
the same string on both sides — the raw stored chunk, before display-only normalisation —
or the check fails for a cosmetic reason.
**Tags:** api, honesty, references

### An accepted option must be traced to its consumer (2026-12-02)
**Pattern:** `index create files --exclude` was parsed, validated and overlaid onto
`sources.files.exclude_patterns`, and then dropped: `FileSystemConfig` had no such field, the
reader block recorded no `excludePatterns`, and no reader read one. A collection indexed the
identical tree with and without the flag — silently, and `update` could not replay what was
never stored. Nothing raised; the operator believed the tree was pruned.
**Rule:** every accepted option needs a consumer at the other end, and the trace has to include
the replay path (`from_manifest` for `update`), not just the create path. Add the config field,
the reader key it persists, and the replay in one change, and assert at the boundary the user
inspects — the indexed paths in `documents.json` — rather than the config dict on the way in.
**Tags:** config, connectors, honesty

### A benchmark's frozen threshold is not a product default (2026-12-02)
**Pattern:** `[core.v1.search] min_relevance` shipped at `0.60` because that was
`eval/m2/cases.json`'s pre-registered `abstention_floor`, pinned by a test so the
published MRR would describe the running configuration. On the synthetic M2 set
that number leaks no unanswerable probe. On a real corpus — a wiki, GitHub issues
and this repository, 1 071 documents — it abstained on **ten of ten** answerable
queries, whose answers sat at 0.47–0.59, and still admitted the one unanswerable
query that scored 0.6432. The pin was right while there was one corpus; the
second corpus turned it into a silent, confident "the knowledge is absent".
**Rule:** a threshold is a *policy for a distribution*. Before shipping one,
measure it on the corpus the product is actually used on and publish both sides
(here: 0.4714–0.5931 answerable vs ≤0.4202 for nine of ten negatives), not only
the side the benchmark froze. Expect the answerable and unanswerable bands to
overlap — then the number is a recall/precision choice, say which side you picked
and what it costs. Keep the benchmark's constant where it is and apply it
explicitly in the harness so its numbers stay comparable with themselves; never
pin the product default to it, because a benchmark's floor describes a benchmark.
And make the choice *visible in the payload*: a refusal must carry what it hid
(`suppressed_hits`, `suppressed_documents`, `top_suppressed_relevance`), or a
consumer cannot tell a well-calibrated refusal from an answer one band down.
**Tags:** search, honesty, defaults, evaluation

## An incremental index needs the producer's version, not just its inputs' (2026-12-04)

**Pattern:** #422 stopped the code chunker emitting a comment banner as its own chunk. A
collection built after the merge behaved; the dogfood collection did not, and `index update`
reported "Documents 875 → 875 (no change)" while the banner stayed at the top of the results.
Two gates each claimed there was nothing to do: the change tracker compares file bytes, mtimes
and git state (all untouched by a chunker change), and the parse cache keys on the reader
settings (which say *what* to read, never *how* it is chunked). Neither knows the producer
changed, so every upgrade that alters chunk output reaches fresh builds only — the same shape
as the ONNX export that `indexed init` prefetched.
**Rule:** any durable record of a derived artifact carries an identity of the producer, not
only of the input. Bump one constant in the producer's own package (`CHUNKER_VERSION`) and
record it (a) in the cache key of anything that persists derived output and (b) in the
incremental state that decides what to revisit; a mismatch — including *no* recorded value, so
existing collections heal — forces one full re-derivation and then the next run is incremental
again. Prove the whole loop in one test: sentinel chunk from an "old" chunker, update, sentinel
gone, stamp rewritten, second update parses nothing. A fix that clears the cache every run
passes the first half and turns a 0.5 s update into a 17k-chunk re-embed, so assert the second
half too.
**Tags:** parsing, connectors, incremental, upgrades

## A wording sweep must exclude what is content-addressed (2026-12-05)

**Pattern:** the v10 rebrand retired a tagline phrase repo-wide, and a `grep -ri`
found it in exactly two files: `README.md`, and `eval/corpus/README.md`
— a *frozen* copy of an older README. That copy is not documentation; it is the
retrieval eval corpus, whose bytes are bound by `eval/corpus.json`
(`tree_sha256` + a sha256 per file) and checked by the runner. Editing the string
would have made the corpus fail its own hash and silently invalidated the
committed baseline, so the honest outcome is one deliberate exclusion with a
reason, not a green grep.
**Rule:** before a repo-wide text sweep, ask which files are *content-addressed* —
eval corpora, golden fixtures, `corpus.json`-style manifests, anything a test
compares by hash. Sweep everything else, then state the exclusion and why in the
PR; a sweep whose acceptance is a clean `grep` will otherwise be tempted to edit
the one file that must not move. If the frozen copy genuinely needs the new
wording, that is a separate change that regenerates the hash and re-baselines the
numbers it feeds.
**Tags:** branding, evaluation, fixtures, docs

## A security floor is a date-stamped claim about a feed that moves without a commit (2026-12-06)

**Pattern:** `main` was green at `96ad41a6` in the morning and red at `f3bf1fd0` that night,
with nothing between the two commits but a docs change: the OSV audit inside the coverage
job found **30 advisories in one package** (`filelock 4.2.4`), every one fixed at `4.3.0`.
The `filelock>=4.2.1` floor was correct when it was written and became wrong the day the
advisories were published — a floor pins a *version*, while the gate reads a *feed* that
nobody in this repo controls. Third instance of the same shape (mail-parser, then
dnspython/opentelemetry-api), each one blocking every PR verdict until someone bumped a
number.

- **Bump to the highest first-patched version the feed reports, not the lowest.** One
  advisory in this cluster listed `4.2.12`, the other 29 `4.3.0`; taking `4.2.12` would
  have redded the gate again on the next run. The floor is a one-line claim, so make it
  cover the whole cluster.
- **Reproduce and prove the gate off-CI from the lock, not from an installed env.**
  `uv export --format requirements-txt --no-hashes --no-emit-project` → `pip-audit -r …`
  reported the identical 30 advisories before and `No known vulnerabilities found` after,
  without syncing a 5 GB environment; the CI job audits the synced tree, which is the same
  resolved set by construction.
- **The policy fix is not the bump.** An external feed inside the PR gate means trunk can
  go red on a schedule nobody here controls; moving the advisory check to a scheduled job
  (or pinning an advisory snapshot) changes the quality gate, which is the owner's call.
  Until then the correct maintenance action is a floor bump plus the evidence that the
  lock, not just the venv, is clean.
**Tags:** security, dependencies, ci

## An unvalidated query returns a confident answer, one engine at a time (2026-12-07)

**Pattern:** `indexed index search ""` exited 0 on every surface, and what it
contained depended on which engine happened to answer: a v1 collection returned its
20 nearest neighbours (mean-pooled similarity to an empty string puts every document
at the same distance, so the order is arbitrary but looks ranked), and a v2 collection
raised `unsupported operand type(s) for *: 'NoneType' and 'float'` on the missing
embedding and reported it in `collection_errors`. Both read as *answers* — one
confident, one blaming the source — for a request that was never meaningful.

- **Validate at the shared boundary, not at the surface you saw the bug on.** The guard
  went into `indexed.core.engine.search` (CLI, MCP and any later caller inherit it),
  with each surface keeping only its own error *shape*: `{error, type}` + non-zero exit
  for `--json`, the tool envelope for MCP, a sentence for humans. A check in the Typer
  command would have left the MCP tool returning 20 documents.
- **Two wrong behaviours for one input usually mean "no validation", not "two bugs".**
  The engines disagreed because nothing above them decided what a blank query means;
  fixing each engine separately would have produced two spellings of one rule.
- **Exercise the degenerate input on both engines before calling a surface done.**
  v1's confident 20 and v2's TypeError were invisible to each other; one dogfood query
  per engine is what surfaced the second.
**Tags:** search, validation, cli, mcp, dogfood

### A terminal renderer can change which stream carries an event

**Pattern:** the watch redesign printed disappearing-source errors to stdout.
With `--json-logs` they appeared on both streams, and root DEBUG stopped
persisting them because the default path bypassed the logger. The regression
surfaced when the installed watcher lost its source during terminal QA.
**Rule:** when changing how a CLI event looks, keep its existing stream and
log sinks. Exercise a real event through the installed command with stdout
and stderr captured separately. Check the default, log flags and DEBUG file
output for missing or duplicate events.
**Tags:** cli, logging, rendering, regression
**Date:** 2026-12-11

### Rich shares a style's ANSI cache across output consoles

**Pattern:** rendering the cobalt meter on a standard ANSI console could cache
its downgraded ANSI code on the parsed Rich style. A separate truecolor
console in the same process then reused that code for the same style.
**Rule:** select a distinct palette color for each console depth before rendering.
Verify emitted ANSI from two consoles with different depths in the same process.
**Tags:** cli, rendering, rich, regression
**Date:** 2026-12-12
**Pinned-by:** `test_truecolor_meter_has_dim_label_and_track_but_full_cobalt_fill`

### A fix measured through the default path measures code that never ran

**Pattern:** a version-ranking fix in `core/v2/lexical.py` was measured "before
and after" across 24 cases and returned *the same numbers and the same rank for
every single case*. That was recorded as "the fix is inert" and the branch was
parked. The cause was upstream of the fix: the collections being searched were
**v1** collections, and v1 has no lexical arm at all, so both "binaries" executed
the same code. The measurement was real; the conclusion was wrong. Re-building
the corpus as a v2 collection showed the fix moving hit@1 from 0.625 to 1.000.

**Rule:** before measuring a fix, prove the changed module is on the path — print
`module.__file__` per arm, or assert the new symbol exists. Check the collection's
engine version, not just the package version. And treat *identical results in
every case* as a suspect signal: two independent arms that agree perfectly are
more likely to be one arm run twice than a genuinely inert change. When an engine
migration is in flight, "which engine does this collection use" is a required
input to every measurement.

**Tags:** eval, measurement, engines, migration
**Date:** 2026-12-16

### A bound stated in a docstring is not a bound; compose it into one value and assert it

**Pattern:** version-literal ranking reused the bounded `IDENTIFIER_BONUS`
(0.15, the value a 0.60 relevance floor's margin was measured against) as
"a share of the same constant, never a second bonus". The docstring said exactly
that. The code added it twice — `if identifier: += BONUS` and then
`+= BONUS * literal_share` — so a hit that quoted a token *and* named a version
carried 0.30 of verbatim lift, and a fused score near the floor could turn an
abstention into an answer no evidence supported. Separately, the evidence
matched with `literal in text.lower()`, so a `v0.3.2` query was vouched for by a
`v0.3.20` page: the one error the signal exists to prevent. Both were found in
review, not by a test.

**Rule:** when a second signal reuses a constant that a measured margin depends
on, compute the composed lift as one value (`evidence = max(identifier, share)`)
and assert the cap on the function that emits the score, not on its prose. And
an identity match must be made in the unit the tokenizer emits — a whole dotted
run — never with substring containment. A neighbouring version that contains the
literal as a prefix is a wrong document, and wrong documents are the failure
mode, not a near miss.

**Tags:** ranking, bounds, tokenization, tests
**Date:** 2026-12-17

### A number a user reads must be the number the decision uses — two scales on one row is one number too many

**Pattern:** the result row printed `rel 0.0735` (unified relevance, the value the
abstention floor compares and the meter draws) beside `Score 1.8529` — a squared-L2
*distance*, where higher is worse. On the v1 engine (still the `index create`
default) the two numbers point in opposite directions, so the least relevant hit
in a list carries the largest "score". The raw number existed because an earlier
change wanted the engine's own value preserved, and nothing reconciled that with
the meter sitting next to it. Fixed by making the default view print exactly one
number per hit — the unified relevance — and moving the raw score behind
`--verbose`, where it is printed with its scale's name (`Score 1.8093 (l2_squared)`).

**Rule:** a value shown next to a quality meter has to be on that meter's scale.
If the raw engine number is worth keeping for diagnosis, keep it in the diagnostic
view and label it with its kind; never render it bare on a row a user is meant to
rank by. When a display contract changes, the tests that encode it are the
inventory — count them before claiming the change is small (this one touched eight).

**Tags:** cli, rendering, relevance, engines
**Date:** 2026-12-18

### A knob's help text is a claim about every view that reads it

**Pattern:** `--limit` was documented as "Number of results per collection". The
list-only views honour that (`--compact --limit 3` on a three-collection scope
lists nine documents), but the default passage view passes `limit` to
`hits[:limit]`, so it caps the **total** — `--limit 3` printed `3 of 12 hits`,
three rows where a reader expected nine. The option help is the surface every
user and every agent reads before they ever run the thing, and no test read it.

**Rule:** when one option feeds more than one renderer, its help text has to say
what each renderer does with it, or the option has to mean the same thing
everywhere. Check the renderers, not the option's own default: the pinning test
here (11 collections, `limit=10`, `10 of 11 hits`) shows the behaviour was
deliberate and only the description was wrong. A knob description that a second
view does not honour is a lie with a good excuse.

**Tags:** cli, help-text, options, docs
**Date:** 2026-12-20

### A count that names a cap must be judged before every filter that trims the same set (2026-12-21)

**Pattern:** the search heading learned to say `top N per collection, more may match`
when a collection filled its `--limit` fetch quota — but the renderer judged that
quota on the payload **after** `apply_relevance_floor` had deleted whole documents
below `min_relevance`, so a capped fetch could arrive one document short in every
collection and lose the note. On the dogfood scope the same call then printed
`2 documents across 2 collections` with no note while the fetch had been capped at
three: the very understatement the note exists to prevent, reintroduced by the
order of two statements.

**Rule:** a verdict about a *fetch* (was I capped?) and a verdict about a *page*
(what survived my filters?) are two different facts. Compute the first where the
fetch returns, before any trimming stage runs, and pass it down explicitly; keep
`None` as "derive from what I was given" only for callers that never saw the fetch.
A filter that can delete a whole member of the set is the dangerous case — a
per-hit filter that only trims hits hides the bug, a document-level one exposes it.

**Tags:** cli, output-formats, counts, provenance
**Date:** 2026-12-21

### A tool's output format depends on its version (2026-12-22)
**Pattern:** `%cI` prints a zero offset as `Z` on some git releases and `+00:00` on others
(2.43.0 here), so passing it through broke the "one commit, one spelling" contract on
older hosts. A second test ran `git show <old sha>`, which a shallow clone does not have.
**Rule:** normalise an external tool's output in the product and test both spellings with a
stubbed reply. A test must not depend on clone history: commit the historical bytes as a
fixture and pin them by git blob id.
**Tags:** git, contract, testing
**Date:** 2026-12-22

### Measure watcher cost on small and large checkouts (2026-12-24)

Low idle CPU hid a warm-search slowdown on a small checkout. The larger fixture
exceeded the loaded index cache limit, so reloads dominated both arms. Compare
watching on and off at each size with the same installed wheel and client count.
Time from the last save until both clients see fresh results. Count builds and
stale publications separately. Keep watching opt-in when any fixture fails.
**Tags:** watcher, checkout, performance, evaluation

### Exercise language server protocol branches in unit tests (2026-12-24)

CI uploads coverage from `uv run pytest tests/unit/ --cov=indexed --cov-branch`.
On #495, live provider tests under `tests/system/` contributed no coverage to
the semantic server in Codecov's patch report. Keep deterministic protocol tests
in `tests/unit/` alongside live integration checks in the system suite.
**Tags:** testing, coverage, ci, lsp

### Raising the Python floor also changes ruff's output (2026-12-24)

Ruff derives its target from `requires-python`. At 3.14 the formatter drops the
parentheses in `except (A, B):`, so a floor bump must include a tree-wide
`ruff format src tests` or the format check fails. Scripts that a system
`python3` runs (`scripts/check_spec_root.py`) must stay valid on older versions.
**Tags:** python-versions, ruff, ci

### Check that a provider endpoint still answers before building on it (2026-12-24)

Cloud sites answer the deprecated v1 content reads with 410 while CQL search and
`user/current` work, and the documented v2 replacements misbehave too
(`inline-comments` 404 for commented pages, `downloadLink` 401 with an API token),
so readers that passed their mocks failed live. A mocked wire should reproduce
those answers, and a child's 404 never proves that its page is gone.
**Tags:** connectors, confluence, api-deprecation, testing

### A reused vector is only as good as what produced it (2026-12-24)

Keying vector reuse on today's `embedding_text` assumes the stored vector was
made from it. Releases 0.0.x embedded the path line too, so their vectors are
reused only for chunks without one. When the embedded string changes, gate reuse
on the collection's `indexedVersion`, and test with a content-dependent fake
embedding: `MockEmbedding` returns one vector for every text and hides a wrong one.
**Tags:** embeddings, incremental-update, testing

### An asyncio subprocess is killed when its loop closes (2026-12-24)

`BaseSubprocessTransport.close()` sends `kill` to a child that is still running, so a
server shutting down would kill a worker between the two renames of a publication. Start
a child that must finish by itself with `subprocess.Popen`, and send its output to a file
so it needs no reader.
**Tags:** asyncio, subprocess, shutdown, data-safety

### A child that holds secrets must not inherit a repository's `.env` (2026-12-24)

Loading a `.env` changes `os.environ`, which a child started without `env=` inherits. The
loader's allow list still lets a repository set `INDEXED__*`, and the global `.env` may hold
anything. Build such a child's environment from the one before any `.env`
plus named credentials, start it with `-I` from `/`, and test it with a hostile `.env`
and a real child. `-P` alone keeps `PYTHONPATH`.
**Tags:** security, subprocess, dotenv

### A record written for the crash case is also read in the live case (2026-12-24)

The refresh worker records its attempt as failed before fetching, so status reads showed a
healthy running refresh as failed. Test a status read during the work and after a kill. Tell
the two apart with an OS lock the worker holds, not a pid, which can be reused.
**Tags:** subprocess, state, locks, testing

### Test a shared store from the second repository (2026-12-24)

Per-checkout versions (#494) passed their tests, which only read from the owner's
checkouts. A repository naming the collection under `use` could not search it, against
project-init R2. When a change keys stored data to a repository, add an end-to-end test
that reads and bulk-updates from another repository, a folder outside Git and an owner
worktree.
**Tags:** checkout, workspace, testing
### Closing a pipe to a dead child can raise (2026-12-24)

`test_eof_fails_pending_request` failed only under load: the peer had closed its
pipes but `poll()` still said alive, so `shutdown` left unflushed bytes and the
later `stdin.close()` raised `BrokenPipeError`. Suppress `OSError` on that close
(the descriptor is closed anyway), and force such windows in tests with a child
that drops its pipes and stays alive.
**Tags:** testing, lsp, subprocess, race

### Re-parent onto a rewritten main only across identical trees (2026-12-25)

When `main` is rewritten, a commit whose tree equals an old base's tree can stand
in for it: compare `git rev-parse <commit>^{tree}` on both sides first, then
re-parent the branch's commits (`git commit-tree`) without replaying diffs. If
the trees differ, rebase and resolve instead.
**Tags:** git, rebase, history


### A repository with no commits has no git baseline — fall back to stored hashes (2026-12-25)

`ChangeTracker._git_changes` treated "no HEAD" as "every current file is added" and
returned before consulting `state.file_hashes`, so `git init` → index → `rm` →
`index update` left the deleted document searchable forever; `git status` is no help
either, since before the first commit it lists every file as untracked. When git
cannot supply a baseline, reconcile against the stored fingerprints the way the
content-hash strategy does, and only treat a run with no stored hashes at all as a
first run.
**Tags:** git, connectors, change-tracking, testing


### Add a capability where the source is built, not where the safety guard sits (2026-12-30)

`index create files --path <file>` failed with a bare path although the help offered
files: the guard that refuses a non-directory base exists because a source *replaced* by
a file must not read as "every document deleted". Weakening it would have re-opened that
bug, and the guard's own test constructs the connector directly, so the file has to be
accepted *above* it — at the CLI boundary that turns the flag into `sources.files`
(folder as the path, exact-match include pattern), never in the reader or the schema. The
same rule applies to what gets persisted: resolve to the shape the manifest already
replays (`basePath` + `includePatterns`), so `index update` keeps the scope rather than
re-deriving it. Two traps met on the way: a create-time `SourceConfig.reader_opts` is
**not** what the connector reads (a files connector is built from `ConfigService`, so an
include pattern set only there is silently dropped — measured: it indexed the whole
folder), and a `ValueError` raised on that path reaches the user as a traceback, so it has
to be a `ConfigurationError`. Ask which mechanism the existing safety property protects,
and which layer the running code actually reads its settings from, before choosing where
a new input shape is accepted.
**Tags:** connectors, design, testing
