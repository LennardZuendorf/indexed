# LennardZuendorf/indexed#471 — fix(cli): name the fetch cap instead of printing it as the total

https://github.com/LennardZuendorf/indexed/pull/471
Updated 2026-12-21T07:40:26Z

The list views print the size of a **fetch that `--limit` capped** as if it were the number that matched. Same query, same scope, merged `main` at `6e83a0c3`:

| call | heading on `main` |
|---|---|
| `index search "relevance meter" --limit 3 --compact` | `9 documents across 3 collections` |
| `--limit 10 --compact` | `22 documents across 3 collections` |
| `--limit 50 --compact` | `62 documents across 3 collections` |
| `--limit 500 --compact` | `68 documents across 3 collections` |

Nine, twenty-two, sixty-two, sixty-eight — one query. `--limit` is a per-collection **fetch** cap (`effective_max_docs = limit`, `search.py:465`), so the page's own size was being printed as the total. `--no-content` shares the path. The passage view has the same understatement underneath its `N of M`: `3 of 12 hits` / `5 of 19` / `50 of 148` / `156 hits` are also all the same query, because `M` counts the passages of the fetched documents.

This contradicts a rule the repo already states for itself, `docs/spec/concepts/output-formats.md`: *"the heading prints `N of M hits` so a capped page never reads as the whole answer."* That rule was implemented in one shape only.

## The fix

`_quota_detail()` reads the per-collection document counts out of the payload. When any collection returns **exactly** `--limit` documents — the only evidence available that the cap may have bit — the heading carries the cap in `locator_heading`'s dim detail slot:

```
$ indexed index search "relevance meter" --limit 3 --compact
⌜▪⌟ 9 documents across 3 collections  top 3 per collection, more may match
```

It names the cap and never invents a total, because the CLI cannot see past the fetch it was given. A collection that matched fewer than `--limit` adds nothing (nothing was cut), so `--limit 500` on this query is unchanged: `68 documents across 3 collections`. No count, ordering, cap or payload change.

## Evidence

**Red first.** With `src/indexed/cli/knowledge/commands/search_render.py` reverted to `origin/main` and the new test left in place:

```
E  AssertionError: ⌜▪⌟ 2 of 6 hits across 3 collections
E  assert 'top 2 per collection, more may match' in '⌜▪⌟ 2 of 6 hits across 3 collections'
tests/unit/indexed/knowledge/commands/test_search_render_identity.py::test_a_filled_quota_is_announced_in_both_shapes
1 failed, 1 passed, 54 deselected in 0.37s
```

Same command at the head: `2 passed, 54 deselected in 1.20s`. Two properties pinned: the note appears in **both** shapes when a collection fills its quota, and an unfilled quota stays quiet.

**Before / after on the dogfood scope** (three collections, real store):

```
## main (6e83a0c3)
compact limit 3:   ⌜▪⌟ 9 documents across 3 collections
compact limit 10:  ⌜▪⌟ 22 documents across 3 collections
compact limit 50:  ⌜▪⌟ 62 documents across 3 collections
compact limit 500: ⌜▪⌟ 68 documents across 3 collections
passage limit 3:   ⌜▪⌟ 3 of 12 hits across 3 collections
## head
compact limit 3:   ⌜▪⌟ 9 documents across 3 collections  top 3 per collection, more may match
compact limit 10:  ⌜▪⌟ 22 documents across 3 collections  top 10 per collection, more may match
compact limit 50:  ⌜▪⌟ 62 documents across 3 collections  top 50 per collection, more may match
compact limit 500: ⌜▪⌟ 68 documents across 3 collections
passage limit 3:   ⌜▪⌟ 3 of 12 hits across 3 collections  top 3 per collection, more may match
```

Verified against the payload rather than inferred: at `--limit 50` the JSON holds exactly `{'code': 50, 'issues': 3, 'wiki': 9}` documents, at `--limit 500` `{'code': 56, ...}` — so the note appears exactly when a collection sits on the cap. `--no-content` prints the same heading as `--compact` at `--limit 3`.

**`--json` is byte-identical** between `main` and the head on 8 query/limit combinations (two queries × `--limit 3/10/50/500`), sha256 and byte count equal on every one; e.g. `relevance meter` at `--limit 3` → `fae07e63c6c4`, 15813 bytes on both.

**The suite, run in the fix worktree against the one shared venv** (`PYTHONPATH=$PWD/src`, no second environment): `pytest tests/unit` → **3772 passed, 1 skipped in 166.90s** (`main` at `6e83a0c3` was `3770 passed, 1 skipped`; the two new tests are the difference).

| gate | result |
|---|---|
| `pytest tests/unit` | **3772 passed, 1 skipped** (166.9 s) |
| `ruff check .` | All checks passed |
| `ruff format --check src tests` | 518 files already formatted |
| `ty check src/indexed` | All checks passed |
| `scripts/check_imports.py` | Import graph OK |
| `scripts/check_sizes.py --baseline-ref origin/main` | src +25, tests +80 (allowances +2500 / +3300) — Size gate OK |
| `scripts/check_spec_root.py` | spec root OK |

## Docs

- `docs/reference/search-output.md`: a new bullet under the `--limit` rules showing the heading and stating the rule (only when a collection fills its quota, cap named, total never invented).
- `docs/spec/concepts/output-formats.md`: the sentence that promised this rule for the passage view now states it for both shapes; `updated:` bumped.

Recorded on factory card `t_40aa5448`.
