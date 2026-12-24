# LennardZuendorf/shards#193 — fix(desktop): bulk delete of two or more tasks confirms with the count (R36)

https://github.com/LennardZuendorf/shards/pull/193
Updated 2026-12-09T17:58:17Z

## The defect

R36 (`docs/spec/features/desktop-app/product.md` § Multi-select and bulk actions):

> Bulk delete of two or more tasks MUST confirm with the count first.

and `design.md` § Design Intent lists bulk delete among the five actions that confirm (single actions never ask).

Shipped behaviour: `BulkBar`'s Delete button called `bulk.remove` on the click. With N rows selected, one click (or Enter on a focused destructive button) sent all N files to the Trash with no question. It was the last open /27 gap: `plan.md`'s gap table row said "Bulk delete has no count confirmation (R36)" and desktop-app/27 read PARTIAL on exactly this.

## The fix

`apps/desktop/src/components/task/BulkBar.tsx` — the bar is both the trigger and the confirm, so the question replaces its controls in place rather than opening a modal (`design.md`: confirm popover, anchored, never a full-screen modal):

```
Delete 3 tasks? They move to the Trash. Undo for 10 s.   [Cancel] [Delete]
```

- Nothing is written when Delete is chosen; only the confirm's Delete calls `bulk.remove` once for the whole batch.
- `Cancel` holds focus by default, so a destructive action is never the Enter key; `Escape` closes the confirm and writes nothing.
- The count in the sentence is the live selection (`useMultiCount`), so the question cannot disagree with the bar.

## Rebase onto `main@351b484` (2026-12-09)

The branch sat on `a8a247e` for three days and went `CONFLICTING/DIRTY` under it. `main` moved eight commits (`#190`, `#182`, `#189`, `#183`-era, then `#197`, `#179` brand v3, `#200` 0.4.0, `#201`, `#199`, `#204`, `#209` 0.4.1). The three commits were replayed, not re-applied by hand:

```
git rebase origin/main   → one conflict: apps/desktop/src/components/task/BulkBar.tsx
```

The conflict was the import line only. `#179` (brand v3) replaced the lucide glyphs with `ShardsGlyph` and dropped `CalendarIcon`/`HashIcon`/`TagIcon`/`UserIcon`; this branch added `useEffect` for the reset and the key-block. Resolution is the union of the two: `main`'s `ShardsGlyph` body plus `useEffect, useState, type ReactNode`. Nothing else collided, and the confirm block needed no change — the v3 tokens it uses (`--radius-sheet`, `--sh-shadow-lift`, `bg-popover`) exist in `styles/flint.css`, and `--sh-shadow-lift` is literally `0 0 0 1px var(--sh-line)`, the same outline the resting bar gets from `ring-1 ring-border`, so the bar does not change shape when the question opens.

Two doc dates had to move with the replay: the validator compares a file's `updated:` against its last commit's committer date, and the rebase re-stamps both spec commits to today. `plan.md` and `product-roadmap-todoist-parity-matrix-2.md` now read `updated: 2026-12-09`, and the /27 evidence row was re-measured on this tree.

## Evidence (run in this worktree, at `af1842e`)

Test first, mounting the **real** `BulkBar` in jsdom and replacing only what is not under test (the batch runner `./bulk`, the selection store `./selection`):

```
red (old bar)
  × choosing Delete writes nothing and asks with the count
  × confirming writes the batch once          (it wrote on the click, so the trigger assertion passed for the wrong reason)
  × Cancel writes nothing and restores the bar
  × Esc writes nothing and restores the bar
  Tests  4 failed | 1 passed (5)

green (this branch)
  Tests  7 passed (7)
```

Whole gate, re-run after the rebase:

```
npx vitest run   → Test Files 128 passed (128) · Tests 1633 passed (1633)
npx tsc -b       → rc 0
npx oxlint       → rc 0 (28 pre-existing warnings, none in BulkBar.tsx or the new test)
```

**Negative control, re-proved on the v3 tree:** putting `onClick={bulk.remove}` back on the Delete button fails 5 of the 7 tests (`5 failed | 2 passed`), so the suite is testing the confirm, not the old click. Restored, green again.

Spec validation (`vibe-spec` 0.4.0 locally; CI pins `d986d50` and runs `--strict`):

```
origin/main (351b484)  → Errors: 0, Warnings: 0
this branch (af1842e)  → Errors: 0, Warnings: 0
```

## Review findings, fixed in the middle commit

CodeRabbit raised two, both verified red before the fix and green after:

1. **List shortcuts still edited the rows while the question was open.** `1`–`4` (priority), `e` (complete) and the other list keys are registered globally, so they fired over the confirm. The registry skips a key whose default was prevented, so a capture-phase listener now blocks every key but Escape and Tab while `confirming`; Escape closes the question, Tab still moves focus. The test registers a real `useHotkey("1", …)` beside the bar and proves it silent while asking, live again after Cancel.
2. **A selection that shrank below two brought the question back.** The bar unmounted but `confirming` stayed true, so the next two-row selection found the question already waiting. It now resets when the count drops below two; the test shrinks to 1 and grows to 4 and expects the bar, not the dialog.

## CI verdict

**11/11 checks pass at `af1842e`** (run `48253069766`): a11y (axe-core), check (ubuntu-latest), check (macos-latest), coverage, desktop (macos-latest), e2e (real host), frontend, package, release-tools, opt-in payload decoder, CodeRabbit. `mergeable: MERGEABLE`, `mergeStateStatus: CLEAN`.

## Spec truth in the same PR

- `plan.md` gap table: the bulk-delete row is gone (no gap left on /27).
- `plan.md` progress: desktop-app/27 **PARTIAL → DONE**, evidence named and dated 2026-12-09.
- `product-roadmap-todoist-parity-matrix-2.md` P21: evidence now names `bulk-delete-confirm.test.tsx` (2+ confirms with the count before writing).

## Not in scope

- Bulk forget and bulk clear (the other two bulk confirms in `design.md`) are memory/scratch surfaces and are untouched here.
- No host, CLI or MCP change; the delete path is exactly what it was, once confirmed.
