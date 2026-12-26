# Local files connector

`FileSystemConnector` (`indexed.connectors.files`) indexes a file or a directory tree. Text,
code and document formats such as PDF, DOCX and PPTX are parsed and chunked by
`indexed.parsing` (Docling, and tree-sitter for code).

## Use

```bash
indexed index create files --collection my-docs --path ./docs
indexed index create files --collection my-code --path ./src --include '.*\.py' --exclude 'tests/'
indexed index search "query" --collection my-docs
```

A repository can also declare a `files` source in
[`indexed.toml`](../../../../docs/indexed-toml.md#declaring-sources-version--2).

## Notes

### Options

The `[sources.files]` table of `config.toml` maps to `FileSystemConfig` in [`schema.py`](schema.py):

| Key | Default | Description |
|---|---|---|
| `path` | required | File or directory to index |
| `include_patterns` | `["*"]` | Files to include; prefix a pattern with `!` to exclude |
| `exclude_patterns` | `[]` | Files or directories to leave out |
| `fail_fast` | `false` | Stop on the first read error |
| `respect_gitignore` | `true` | Skip what `.gitignore` files list |
| `excluded_dirs` | VCS, environment and cache folders | Directory names never entered |
| `change_tracking` | `"auto"` | `auto`, `git`, `content_hash`, `mtime` or `none` |
| `ocr_enabled` | `true` | OCR for scanned documents |
| `table_structure` | `true` | Recognise table structure |
| `code_chunking` | `true` | Syntax-aware chunking for code |
| `max_chunk_tokens` | `512` | Token budget of a chunk |

`.indexed`, `.git`, `.hg`, `.svn`, `node_modules`, `.venv`, `venv`, `__pycache__`, `.tox`,
`.mypy_cache`, `.ruff_cache`, `.pytest_cache` and `.eggs` are in the default `excluded_dirs`.

### Patterns

A pattern is tried as a regular expression, and as a glob if it is not a valid one. It must match
the whole path relative to `path`. An exclude pattern also matches a parent directory with a
trailing `/`, so `\.worktrees/` drops that subtree.

### Updates

`indexed index update` reads only added and changed files and removes deleted ones. It restores the
options the collection was created with. A new chunker generation makes it read every file once.
[`index watch`](../../../../docs/cli.md#watching-a-collection) does this as you edit.

See the [root README](../../../../README.md) and the [CLI reference](../../../../docs/cli.md).
