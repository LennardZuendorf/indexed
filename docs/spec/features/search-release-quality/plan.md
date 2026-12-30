---
type: feature-plan
feature: search-release-quality
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-30
---

# Search quality and local release implementation plan

> For agentic workers, use Superpowers subagent-driven development and verify each task against [the requirements](product.md) and [the design](tech.md).

**Goal** — Score usable evidence and verify an installed release end to end on one machine.

**Architecture** — Capture both surfaces in a neutral evidence scorer and test the optional response policies against the same frozen inputs. Reuse existing wheel, source and benchmark tools under a local runner with isolated profiles.

**Stack** — Python 3.14, `uv`, Task, Pytest, Typer, FastMCP, the v2 retrieval engine and the existing local cross-encoder.

## Global constraints

Use `779d2097378126677fc99388415aa348d8c59862` and compare against `33e3209766f8b68dfab92c8cd3405054d9dbfb9b`. Keep Python 3.14, default version-one search response shapes, old index compatibility, the 0.04 retrieval comparison threshold and the existing 85% coverage gate. Do not commit generated verdicts into the judged corpus. Use a model-free red/green test before each new policy. Keep the release and commit decisions separate.

## Review focus

- Use identical text under a different source digest and a clipped span to prove the scorer rejects false credit (unit 1).
- Stop a release child mid-run and confirm its process group and report (unit 2).
- Publish a new checkout generation between retrieval and evidence selection and prove refs resolve consistently or return the documented stale result (unit 3).
- Inject a non-finite cross-encoder score and prove ranking and source status remain usable (unit 4).
- Remove a required host or model and confirm a green smoke cannot claim a complete release (units 2 and 5).

### search-release-quality/1 — Freeze offline evidence inputs

- [x] Add `tests/unit/indexed/eval/test_evidence.py` for alternative and conjunctive bundles, split and clipped intervals, incorrect source revision, duplicate text within a document or in two issue comments, declared negative outcomes and duplicates. Run `uv run pytest tests/unit/indexed/eval/test_evidence.py -q` and observe the missing module failure.
- [x] Implement `load_evidence_fixture(root: Path, manifest_path: Path, cases_path: Path) -> EvidenceFixture` and `score_evidence(fixture: EvidenceFixture, observations: Sequence[dict[str, Any]]) -> dict[str, Any]` in `src/indexed/eval/evidence.py`. Accept selected cases by using a validated fixture selection. Require one row per selected case, score healthy rows and retain failed/degraded rows separately. Use the fixed SHA-256 line-span identity and verify fixture hashes before reading rows. Report span recall as the mean of each healthy claim’s best distinct-anchor coverage fraction. Keep the chosen bundle counts as diagnostics. Report complete-claim recall separately.
- [x] Add `eval/evidence/{cases,corpus}.json`, pinned issue recordings and `eval/evidence/corpus/`. Validate manifests and ranges from `tests/eval/test_evidence_fixture.py`. Bring forward the live diagnostic in `eval/dogfood/` and document fixture checks in `eval/README.md`.
- [x] Before accepting a scored packaged baseline, capture real v0.5.0 `line_span`, `headings` and `document` cases and verify that ambiguous matches remain unverified.

### search-release-quality/2 — Assemble the local release runner

- [x] Add `tests/unit/test_release_check.py` for failure/blocked precedence, an omitted required lane, dependency blocking, disjoint run roots, bounds, and interruption with durable reports. Run it before implementing the runner.
- [x] Add `scripts/release_check.py` with explicit lane prerequisites, bounds and persisted status, wired as `release:check` in `Taskfile.yml`. Exercise its narrow smoke and show unimplemented mandatory lanes as blocked.
- [x] Add `tests/e2e/search_evidence.py` as the first installed smoke. Use one spec source and explicit workspace scoping. Exercise CLI JSON search, MCP `search` and `search_collection`, and reopen the same citation through CLI and MCP for both wheels.
- [x] Extend the smoke to a packaged request-scope task in `tests/e2e/` with reusable prebuilt-wheel support in `tests/e2e/run.sh`. From outside both source trees, run installed CLI JSON and MCP search and expansion against the same three sources. Verify citation text and source state, refresh one checkout, exercise the stale ref and prove a second workspace cannot use it. Run the common search mode on each wheel and score both captures with unit 1. Retain the receipts, record unsupported baseline options, and keep candidate-only measurements separately labeled.

### search-release-quality/3 — Share a bounded supporting-passage response

- [x] Add tests to the retrieval, shared golden payload, worker and scope/expand suites for off-pool spans, per-document fairness, exact serialized budget, and lease publication races. Pin legacy default golden bytes and use multibyte and escaped text on both paths.
- [x] Reuse loaded snapshots in `core/v2/retrieval.py` and generation leases in `core/engine.py`. Project selected chunks through `mcp/formatting.py` and add typed opt-in `evidence_mode=targeted` with `max_response_bytes` via ConfigService. Expose both options through CLI and MCP and route unsupported worker requests to the direct path. Update the search/expand references and test CLI rendering and CLI/MCP JSON parity.
- [x] Run same-pool passage replay with fixed lead, neighbor and targeted arms. Test a negative, a source failure, exact references and refresh. Record wire bytes, tokens, evidence and latency.

### search-release-quality/4 — Add independent ranking controls

- [x] Add retrieval tests for the four combinations, settings precedence, stable ties, explicit source-qualified matches, missing model, unusable scores and candidate limits independent of output limits.
- [x] Reuse hybrid candidates and the local cross-encoder. Introduce measured pre-ranking for in-pool scoped exact candidates and a separate injection trial. Add bounded reranking over a maximum of eight distinct document candidates initially. Keep legacy rerank compatibility, preserve the floor and report requested-stage failures and applied settings.
- [x] Compare the four combinations on the offline and live dogfood cases. Keep an unmodified hybrid arm and a diagnostic wider shortlist. Retain stages, exact admission, cross-encoder pairs, relevance and delivered span coverage.

### search-release-quality/5 — Run the complete release and paired task profiles

- [x] Before enabling full status, extend the runner tests for unmatched fixture/model identity, required skips, input pinning and timing exclusivity.
- [ ] Add the remaining source, package, host lifecycle, packaged workflow and quality lanes with isolated inputs, then run exclusive timing. Verify CLI/MCP workflow behavior through the built candidate wheel and compare with the baseline wheel on identical supported inputs. Include cold and warm runs, index build and refresh, links/trail and LSP acceptance, and the existing retrieval gate.
- [x] Add `scripts/developer_eval_compare.py` for paired lookup, diagnosis and patch tasks, keeping the read-only historical developer trial reproducible. Verify identical inputs and controls across ordinary search, released Indexed and candidate Indexed. Keep blind scores, patches and hidden tests isolated.
- [ ] Complete and grade the live paired agent trial. The local Codex model session could not refresh its credentials, so developer-outcome measurements are withheld.
- [ ] Run `uv run task --exit-code release:check -- --baseline v0.5.0 --jobs 4 --out <new-directory>` and retain the report. Record thresholds and experiment decisions in the eval runbook before any default promotion.

## Review checkpoints

Filter exact witnesses against the effective relevance floor before applying limits.
A weak exact match must not displace a useful result and cause a false abstention.
Verify package identity before starting the paired agent turns, and replay submitted
patches with hidden tests in a fresh neutral workspace. Require the same query order
within each timing pair and distinguish test failures from invalid comparisons.

[The dogfood report](../../eval/search-release-dogfood-2026-12-30.md)
records the live smoke and the installed twelve-case comparison, including the
wider shortlist diagnostic.

## Requirements Trace

| Requirement | Units |
|---|---|
| R1 | search-release-quality/1, search-release-quality/3, search-release-quality/5 |
| R2 | search-release-quality/3 |
| R3 | search-release-quality/4 |
| R4 | search-release-quality/2, search-release-quality/5 |
| R5 | search-release-quality/5 |
