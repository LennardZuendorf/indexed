---
type: feature-product
feature: search-release-quality
sibling: tech.md
parent: ../../product.md
updated: 2026-12-30
---

# Search quality and local release verification

A maintainer can run one local command before publishing and inspect comparable evidence from the candidate and a known-good wheel. An agent using Indexed can get supporting passages with reopenable citations and request exact pre-ranking or neural reranking independently. The evals distinguish retrieval improvements from better answers and patches.

## Scope

| Owns | Does not own |
|---|---|
| Frozen retrieval and evidence judgments, ranking comparisons and paired developer trials | Publishing releases and certifying platforms other than the observed host |
| Opt-in evidence and ranking options shared by CLI and MCP | Changing default search behavior, replacing the index engine or changing the graph UI |
| Parallel local checks and a separate timing phase | Replacing hosted CI or staging public baseline updates as part of a run |

## Requirements

### Requirement: Score delivered support (R1)

The evaluator SHALL freeze an offline corpus with repo, spec and recorded issue material. Grade exact and paraphrased lookup, separated spans, cross-source claims, conflicting versions and plausible unanswerable cases. Score document recall and delivered supporting spans separately. Require all claims for task completion. Compare lead, neighbor and targeted context under the same ordered document IDs, budgets and effective settings. Record healthy empty, abstained, degraded and failed requests distinctly.

#### Scenario: A response covers two separate spans

- **GIVEN** a claim that needs two source spans
- **WHEN** the response contains only one
- **THEN** the claim remains incomplete

### Requirement: Return attributable supporting passages (R2)

Search SHALL expose opt-in bounded supporting passages through CLI JSON, MCP `search` and MCP `search_collection`. Preserve default payloads, locators, scope, errors, score interpretation and exit status. Cite the same authorized indexed generation searched. Expanding a citation either reopens the referenced text or returns the documented stale result. Human CLI output distinguishes the lead from supporting passages.

#### Scenario: Search spans a refresh

- **GIVEN** a publication during search
- **WHEN** the response includes support
- **THEN** its matches and supporting passages use a single generation per collection and each ref either reopens its text or is stale

### Requirement: Evaluate independent ranking choices (R3)

Search SHALL expose exact-locator pre-ranking and bounded local neural reranking as independent options. Record candidates admitted, promoted, reranked and delivered. Keep the existing relevance-floor semantics. Surface when a requested stage cannot run. Measure the four option combinations on comparable candidate pools and distinguish exact admission experiments.

#### Scenario: A model is unavailable

- **GIVEN** a valid request with both options enabled
- **WHEN** the local cross-encoder is unavailable
- **THEN** usable candidates are returned with a neural-stage reason and the pre-rank outcome

### Requirement: Verify the installed release locally (R4)

One command SHALL run static and source checks, isolated installed-wheel workflows, frozen quality gates and exclusive same-machine timings. Retain the report if checks fail or required inputs are unavailable. A missing required check blocks an all-clear. Keep current provider and agent-model checks in explicit profiles.

#### Scenario: A required lane cannot run

- **GIVEN** a passing smoke and an unavailable required model
- **WHEN** the run finishes
- **THEN** its summary marks verification incomplete

### Requirement: Measure developer outcomes (R5)

The paired trial SHALL compare ordinary file, Git and captured issue access with released Indexed, then compare released and candidate Indexed. Pair runs on the same fixtures, task constraints and model settings. Blind assessment of answers, citations and patches. Retain actual tool use, time, tool calls, tokens and acceptance-test results before making claims about developer value.

#### Scenario: Two agents attempt a patch

- **GIVEN** paired attempts from the same commit
- **WHEN** the blind scorer receives the patches
- **THEN** it applies the same acceptance tests without condition labels
