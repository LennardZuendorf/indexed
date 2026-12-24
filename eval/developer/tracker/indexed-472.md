# LennardZuendorf/indexed#472 — fix(cli): judge the fetch cap before the relevance floor trims it (#470)

https://github.com/LennardZuendorf/indexed/pull/472
Updated 2026-12-21T07:50:43Z

#470 is closed by #471 except for this: the cap note is judged on the **trimmed** payload.

`search.py` applies `apply_relevance_floor` before the renderer runs, and `apply_relevance_floor` deletes whole documents whose every hit is below `min_relevance` (`suppressed_documents` is the count of exactly those). The shipped `_quota_detail()` reads the per-collection document counts out of that floor-trimmed payload, so a fetch that **was** capped loses its note whenever the floor removes one fetched document — and the heading reads as the total again.

Measured on merged `main` (`cb30f0d4`), dogfood scope, query `relevance meter`:

| call | heading on `cb30f0d4` |
|---|---|
| `--compact --limit 3` (default floor) | `9 documents across 3 collections  top 3 per collection, more may match` |
| `--compact --limit 3 --min-relevance 0.6` | `2 documents across 2 collections` ← **no note, fetch still capped at 3 per collection** |

## The fix

The verdict is a fact about the **fetch**, so it is computed where the fetch is known — in `search.py`, immediately *before* `apply_relevance_floor` — and passed down:

```python
capped = quota_filled(results, display_limit)
floor_outcome = apply_relevance_floor(results, effective_floor)
...
format_search_results(..., capped=capped)
```

- `search_render.quota_filled(results, cap)` — the rule that already shipped: any collection without `error` holding at least `cap` documents; `cap <= 0` is `False`.
- `search_render.cap_note(cap)` — the one string both shapes share, `top {cap} per collection, more may match`.
- `format_search_results(..., capped: bool | None = None)` — `True`/`False` state the fetch, `None` (the default, used by direct callers and `format_search_results_compact`) keeps deriving it from the payload as before.
- Wording, counts, rows, ordering, caps and `--json` are untouched; `N of M hits` still prefixes the passage view.

```console
$ indexed index search "relevance meter" --compact --limit 3 --min-relevance 0.6
⌜▪⌟ 2 documents across 2 collections  top 3 per collection, more may match
```

**One honest behaviour delta, heading-only:** with the same floor the notice now also appears where the floor used to hide a capped fetch — on this corpus `--compact --limit 500` reads `68 documents across 3 collections  top 500 per collection, more may match`, because `code` holds 888 indexed documents and the fetch returned 500 of them. That is the fact the old derivation was suppressing.

## Evidence

**Red first.** A new command-level test drives `search` with a mocked three-collection payload at `--limit 2` in which each collection returned two documents and the floor drops one — so the payload the renderer sees holds three documents, none of them on the cap. Against unmodified `src` (`cb30f0d4`):

```
E  AssertionError: ⌜▪⌟ 3 documents across 3 collections
E  assert 'top 2 per collection, more may match' in '⌜▪⌟ 3 documents across 3 collections'
tests/unit/indexed/knowledge/commands/test_search.py::test_search_heading_names_the_cap_even_when_the_floor_trims_a_document
1 failed
```

Green at the head, together with the two renderer tests that pin the flag's precedence (`capped=False` silences the note; the `None` default still derives it).

**`--json` byte-identical** to `cb30f0d4` on the same store, query `relevance meter`:

| limit | sha256 | bytes |
|---|---|---|
| 3 | `fae07e63c6c438483ac2d084daac530b2a49953466d4f9109c5118182e1e9c76` | 15813 |
| 50 | `cfb64fbe8872989c0ae61aef92093b1c47444a06391f9ff47661be5227e3be66` | 160919 |

| gate | result |
|---|---|
| `pytest tests/unit` | 3775 passed, 1 skipped, 43 warnings in 174.92s |
| `ruff check .` | All checks passed |
| `ruff format --check src tests` | 518 files already formatted |
| `ty check src/indexed` | All checks passed |

## Docs

- `docs/reference/search-output.md` — the `A filled quota is named` bullet now says the notice names the **fetch**, so it survives a floor that removed one of the fetched documents.
- `docs/spec/concepts/output-formats.md` — same sentence in the spec (`updated:` bumped).
- `docs/spec/lessons.md` — new earned default: *a count that names a cap must be judged before every filter that trims the same set* (the shipped note was right about the rule and wrong about where to read it).

Closes #470.
