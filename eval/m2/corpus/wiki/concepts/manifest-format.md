# Manifest format

Every collection stores a `manifest.json` beside its index. The manifest is the
collection's identity: the reader type, the embedding model, the document count
and the per-document content hashes.

## Required fields

- `schema_version`: the manifest layout version. A reader refuses a version it
  does not know instead of guessing.
- `collection`: the collection name.
- `reader`: an object with at least a `type` (`localFiles`, `github`, `jira`).
- `documents`: one entry per document with `id`, `path`, `content_hash` and
  `modified_time`.
- `chunks`: the chunk count, used to size the vector index.

## Paths

Paths are POSIX relative paths below the collection's base directory. Backslashes,
absolute paths and `..` segments are rejected with `ManifestError`; the writer
normalizes separators on every platform, including Windows.
