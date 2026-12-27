# Knowledge graph: why is this line here?

Indexed can walk from a line of code to the commit that last changed it, the pull request
that delivered that commit and the issue the pull request closes. Only recorded links are
followed, each with its proof; every missing hop is listed as a gap with its reason.
Nothing is guessed, and no model is used. (Built, not yet released.)

From the root of your Git repository:

```bash
# 1. Turn on history (off by default)
indexed config set developer.history true

# 2. Index the code, tied to the checkout
indexed index create files --collection my-code --path . --checkout-index

# 3. Index its pull requests and issues (GITHUB_TOKEN or `gh auth login`)
indexed index create github --collection my-github --repo owner/name --include-pull-requests
```

The MCP server needs a committed `indexed.toml` that lists both collections. The CLI and
editor use it too, and without one they read every collection in the store:

```toml
# indexed.toml — commit this file.
version = 1

[collections]
use = ["my-code", "my-github"]
```

Then ask:

```bash
# Which commit, pull request and issue explain line 42?
indexed index trail my-code src/app.py:42

# What links to and from an issue? Add an offline graph page.
indexed index links owner/name#12
indexed index links owner/name#12 --depth 2 --html graph.html
```

- The path is relative to the repository root and the line starts at 1. The `ref` of a
  search hit works instead of `path:line`. `--json` prints `indexed.trail/1` or
  `indexed.links/1`.
- **MCP:** the `trail(collection, target)` and `links(node)` tools return the same payloads.
- **Editor:** with `indexed lsp` ([setup](editors.md)), hover over a line to read
  "This line". In clients that can open a document, the code action **indexed: open graph
  for this line** shows the trail as a graph page.
- After new commits run `indexed index update my-code`; refresh `my-github` the same way.

A `mentions` link only says that a text writes that reference. It can mean a number of
another repository, so read the quote.
