# Editor setup (LSP)

`indexed lsp` is a stdio server over the **same storage as the CLI**. Start it from the
project root; a workspace `.indexed` store needs `indexed --local lsp`. It covers the
collections `indexed.toml` selects, or every collection in the store without one. VS Code has no
built-in hook, so register the command in a generic LSP client extension's `settings.json`:
`{"indexed": {"command": "indexed", "args": ["lsp"]}}`; Neovim 0.11+:
`vim.lsp.start({ name = "indexed", cmd = { "indexed", "lsp" } })`; Zed and Helix take the
same command and args. Diagnostics are `not-in-any-collection` and `index-stale` —
severity Information, source `indexed`. There is no per-keystroke sync
(`textDocumentSync.change: 0`): the server reads the file from disk, by design.
Definition returns at most 5 locations (a whole-file range when the source has no line
span); references at most 50.

## Python and TypeScript language servers

With `--python-server` (pyright) or `--typescript-server`, `indexed lsp` serves that language
server's features, such as completion and rename, instead of index search:

```bash
indexed lsp --python-server /absolute/path/to/pyright-langserver
```

Both take an absolute path. `--python-formatter` (Ruff) and `--typescript-formatter`
(Prettier) add formatting. `--workspace-root` limits which folders may be served; it defaults
to the current one.
