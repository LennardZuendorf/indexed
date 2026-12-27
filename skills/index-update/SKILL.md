---
name: index-update
description: Update or refresh an existing search collection when source files have changed. Re-reads documents from their original source, re-chunks changed content, and rebuilds the vector index.
argument-hint: [collection-name]
allowed-tools: Bash, Read
---

Refresh existing indexed collections to reflect source changes.

## Current Collections

!`indexed index inspect 2>/dev/null || echo "No collections found. Run /index-create first."`

## Update Command

```bash
indexed index update $ARGUMENTS
```

Without a collection name, it updates the collections the repository's `indexed.toml`
declares or uses, and says how many others it left alone. `indexed index update --all`
updates the whole store; so does a bare update where no `indexed.toml` applies. A collection
built from another repository's folders is read-only here and is skipped: update it there.
To build a declared source that is missing, run `indexed init`; `update` only refreshes.

This will:
1. Re-read documents from the collection's original source (files / Jira / Confluence / Outline / GitHub / Notion / Slack)
2. Re-chunk any changed content
3. Re-embed changed chunks via the configured embedding model
4. Rebuild the vector index
5. Persist the updated index to disk

## Verify

After updating, inspect the collection to confirm the new document/chunk counts:
```bash
indexed index inspect $ARGUMENTS
```

## When to Update

- Source files have been modified since the collection was created
- You want the index to reflect current code state
- After significant refactors or new feature additions

## When to Recreate Instead

If the source configuration itself has changed (different path, include/exclude patterns, etc.), `update` does not apply it. For a source declared in `indexed.toml`, run `indexed init --rebuild-changed`; otherwise recreate with `/index-create` and `--force`.

## Collections From the v1 Engine

A v1 collection cannot be updated or converted; build it again from its source.
`indexed index inspect <collection>` prints the two steps: move the old directory out of
the store, then run `indexed index create <source> --collection <collection>`. Ask the
user before you move the directory, and check that the source is still available.
