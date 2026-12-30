# Quarry evidence fixture

This model-free fixture tests whether a search response delivers the right passages. Quarry is fictional. Its three sources are [repo files](corpus/repo/), [spec files](corpus/spec/) and [GitHub issue snapshots](corpus/issues/). Search only these source roots and keep the case labels outside the collections.

Use the four `calibration` cases for developing a policy and the six `holdout` cases for its first comparison. The judgments cover exact and paraphrased lookup, cross-source diagnosis, separated passages, conflicting historical policy, issue comment attribution and unanswerable near-neighbors. The five-result limit and 0.60 floor are fixture inputs. The fixture has yet to establish a release tolerance or a performance claim.

A required claim can have several valid evidence bundles. A bundle needs all its spans. Each span uses one-based inclusive lines in the complete file identified by collection, document ID and SHA-256. Score the exact delivered text against those lines and credit merged intervals once. Record document coverage independently. A returned result on a negative query is a referral for judgment. Record `empty`, `abstained`, `degraded` and `failed` separately.

The [GitHub recording](recordings/github.json) uses the offline REST issue and comment shape. Its [provenance](recordings/provenance.json) pins its bytes and maps each body/comment URL to a canonical Markdown range. The Markdown mirrors use the converter's header and comment labels. The wheel records each converted chunk's source part and digest at ingestion. The scorer matches the reopened citation to that record before awarding comment or body span credit. For file Markdown, an observed soft wrap may join exact whole source lines with one space. Text rewritten within a line remains unverified.

The packaged workflow indexes the recorded issues through each wheel's GitHub converter and declares the two file sources in a fresh checkout. Its second worktree selects the same collections with an independent checkout generation. The workflow expands shared citations, tries them from the other checkout, and checks that an old citation becomes stale after publication. The duplicate-passage document drives an unscored ambiguity probe alongside the `line_span`, `headings` and `document` probes.

Run the fixture and scoring tests from the project root.

```bash
uv run pytest tests/unit/indexed/eval/test_evidence.py tests/eval/test_evidence_fixture.py -q
```

Use the release checker for paired captures, or invoke the workflow script with the same installed interpreter and its `indexed` and `indexed-mcp` entry points for an individual wheel. Pass `--fixture`, `--role` and `--out` to retain the captures. The source-environment `--compare` mode accepts one baseline and one candidate `capture.json` with the same fixture and settings. It reports calibration and holdout separately.

Candidate experiments retain all four ranking combinations, their effective stage telemetry, the native targeted response, and a lead, one-neighbor and targeted replay on the same ordered documents. Those passage arms share one compact JSON byte cap and the pinned embedding snapshot tokenizer. The replay starts with one lead per document. Neighbor and targeted context earn credit only when their original citations reopen and the delivered text identifies a unique source interval. The corpus fits inside the production neural shortlist. The live dogfood diagnostic covers a wider shortlist and measures exact admission separately.
