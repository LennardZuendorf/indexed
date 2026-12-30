---
type: tech
updated: 2026-12-30
applies: ["src/indexed/connectors/**", src/indexed/cli/utils/files_scope.py]
---

# Files Traversal — Storage Root Is Never Source Content

## A single file is a scope, not a base path

`--path` accepts a directory **or one file**. The traversal guard in
`_iter_file_paths` refuses a non-directory base on purpose — a source that *became* a
file must not be read as "every document deleted" — so the narrowing happens at the CLI
boundary instead (`cli/utils/files_scope.py`, applied in `_create`), never in the walker:
the file's folder becomes the path and an escaped exact match on its name becomes the
single `includePatterns` entry. The guard stays as written, and a connector built with a
file path still refuses to enumerate.

Those two values are exactly what the create flow overlays onto `sources.files` and what
the manifest's `reader` block stores, so `index update` replays the same one-file scope
instead of widening to the folder — measured: create from `docs/note.md` with a sibling
`docs/other.md` present gives `1 documents`, a search whose answer is only in `other.md`
returns nothing from it, and `index update` reports `1 -> 1 (no change)` after a third
file appears. Passing `--include` beside a single-file `--path` is refused
(`ConfigurationError`, exit 2): two ways to narrow one scope is a contradiction, not a
union, and the message names the folder as the alternative. The create summary reads the
scope back and prints it, so the folder in the `Path` row is not mistaken for the whole
selection:

```
Path      docs
Scope     note.md
```

## Exclusion patterns: a path, or a directory prefix

`exclude_patterns` (CLI `--exclude`) and `!`-negated `include_patterns` are one matcher. A pattern is
tried as a regex and falls back to glob (`fnmatch.translate`); it is applied with `re.fullmatch`, so
the whole candidate string must match. The candidates for a file are its base-relative POSIX path and
every ancestor directory with a trailing `/`:

- `!.*\.pyc` — matches the file path; the `.pyc` files are skipped.
- `.*\.worktrees/.*` — matches the file path inside the subtree.
- `\.worktrees/` — matches the ancestor directory `.worktrees/` for every file under it, so naming a
  directory is enough to drop its whole subtree.

Directories matching an exclusion are pruned before descending (`_is_dir_pruned`), so an excluded
subtree costs no walk and no parse, not just no document. `specific_files` (an incremental update's
changed-file list) goes through the same matcher, so `update` cannot resurrect an excluded file.

## Storage roots

A files collection must never index indexed's own storage. Both modes live in a
directory named `.indexed` — `./.indexed` (local) and `~/.indexed` (global) —
holding `config.toml`, `.env`, `data/collections/*` and caches. Two layers
enforce that in `connectors/files/`:

- **Name rule:** `.indexed` is in `DEFAULT_EXCLUDED_DIRS`
  (`schema.py`), pruned during traversal before descending, independent of
  `.gitignore` and `include_patterns`, and for nested workspaces too.
- **Path rule:** `FilesDocumentReader` guards the *resolved* storage roots
  (`default_storage_roots()` → `<base>/.indexed` and `~/.indexed`) and prunes
  any directory equal to or inside one, plus explicit `specific_files` passed by
  an incremental update. This holds even when `excluded_dirs` is overridden
  without `.indexed`.

Consequences, deliberate:

- A workspace's `.indexed/` is **reserved**; it cannot be re-enabled as source.
- A *nested* directory literally named `.indexed` is skipped by the name rule
  and can only be re-enabled by an explicit `excluded_dirs` list that omits it.
- Pointing `--path` *inside* a storage root is an explicit request: a root that
  contains the scan base is dropped from the guard, so such a scan still works.

Why it matters beyond tidiness: `.indexed/.gitignore` is untracked, so without
the guard `search --changed-since <ref>` reported the collection's own storage
file as changed (issue #279 follow-up). Collections created before the fix keep
the stale document until a re-create (`--force`) or the next `update`, which
drops it as a deletion via change tracking.
