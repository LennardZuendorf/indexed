# LennardZuendorf/indexed#470 — headings: a capped fetch is printed as the total in --compact and --no-content

https://github.com/LennardZuendorf/indexed/issues/470
Updated 2026-12-21T07:50:42Z

Measured on the three-collection dogfood scope (`wiki`, `issues`, `code`), same query `relevance meter`, merged `main` `6e83a0c3`:

```
--limit 3   --compact  ->  "9 documents across 3 collections"
--limit 10  --compact  ->  "22 documents across 3 collections"
--limit 50  --compact  ->  "62 documents across 3 collections"
--limit 500 --compact  ->  "68 documents across 3 collections"
```

The list-only views (`--compact`, `--no-content`) cap the fetch at `--limit`
documents **per collection** and then print the capped fetch's own size as if it
were the total. A reader scanning `--compact --limit 3` reads "9 documents" as
"9 documents matched this query" when 68 did.

This breaks the contract the repo already states for itself in
`docs/spec/concepts/output-formats.md` — "the heading prints `N of M hits` so a
capped page never reads as the whole answer" — but that rule was only implemented
in the passage view. The same understatement inflates the passage view's
denominator: `3 of 12 hits` / `5 of 19` / `50 of 148` / `156 hits` are all the
same query, because "M" counts the passages of the *fetched* documents.

Same family as #469 (the `--limit` help text) and #468: a number that names a
cap-dependent count as if it were the whole answer.

## Fix (heading text only, no behaviour change)

When any collection filled its document quota, both headings say so in
`locator_heading`'s dim detail slot:

```
9 documents across 3 collections  top 3 per collection, more may match
3 of 12 hits across 3 collections  top 3 per collection, more may match
```

No count, ordering, row, payload or cap changes.

## Acceptance

1. `--compact` and `--no-content` headings carry the cap note when a collection
   returned at least `--limit` documents, and no note when none did.
2. The passage view carries the same note under the same condition; `N of M hits`
   is unchanged.
3. `--json` is byte-identical before and after (sha256 on the same query/limits).
4. Unit suite green; `docs/reference/search-output.md` and
   `docs/spec/concepts/output-formats.md` updated.

Red-first test on a three-collection fixture; reversion proof in the PR.
