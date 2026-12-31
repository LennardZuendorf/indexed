# Knowledge graph

## Explore the graph in your browser

[Index your repository](../README.md#quick-start), then run this command
from its root. If you indexed with an older release, rebuild the files
collection once to pick up imports in unchanged files.

```bash
indexed graph open
```

Indexed reads imports, links and path references from file contents.
Enable [Git history](#why-is-this-line-here) only if you also want to trace
a line to the commit that changed it.

The command opens a self-contained snapshot of your active collections in
your browser. If you have no `indexed.toml`, the snapshot can include all
collections in your store. Use `--collection-name` to limit it to one.

![The Indexed repository graph with files grouped by folder and unused nodes hidden](img/knowledge-graph.png)

To reproduce the view above with your own files, run
`indexed graph open --kind file --hide-unused`. Then try tracing a dependency.

1. Select **Imports** to focus on code dependencies. Search for a module
   by filename in **Find a node** and select a result.
2. Blue connections come from files that import the selected module. Orange
   connections lead to its dependencies. Select a connection to read the
   source line. Drag to pan or pinch to zoom on a phone.
3. Switch to **Links** to find Markdown or HTML pages that point to the file,
   or **References** for paths written in prose or comments. Choose **All**
   to restore the other connections in the snapshot.
4. Open **All groups** to toggle folders or change **Group by** to
   **Collection**. Colors follow the grouping. In **Filters**, collection
   names distinguish individual indexes such as `code` and `wiki`. Collection
   types distinguish sources such as Files and GitHub. Two Files collections
   can have different names and still share a type.

**Hide unused nodes** hides nodes with no connections left in the current
view. An unresolved target means Indexed found a reference but could not
match it to a node. If the graph reaches its node limit, narrow the
[command-line filters](#browse-the-active-collections) and open it again.

To include recent edits, run `indexed index update` and then `indexed graph open`.
For a script or agent, use `indexed graph export --json` or
[follow a specific file](#find-importers-before-editing-a-file).

## How Indexed builds the graph

Each collection update produces two ways to explore the same material.
Search finds passages by keywords and meaning. The graph follows explicit
connections, such as an import in a source file or a ticket number in a pull request.

```mermaid
flowchart TD
    source["Collection connectors<br/>Files, issues and pages"] --> ingest["Index or update a collection"]
    ingest -->|Text chunks| search[("Keyword and vector indexes")]
    ingest -->|References and quotes| resolve["Resolve targets against<br/>the collection inventory"]
    resolve --> store[("LlamaIndex property graph<br/>per collection")]
    search --> results["Ranked search results"]
    store --> scope["Join by node ID<br/>and apply filters"]
    scope --> overview["Overview<br/>Browser, JSON or MCP"]
    scope --> walk["Follow a node<br/>CLI or MCP links"]
    classDef highlight fill:#2340ff,stroke:#6176ff,color:#fff
    class store,scope highlight
```

For example, when a file imports `retry.py`, Indexed keeps the import line
as evidence. If the import resolves to one indexed file, the graph connects
the two files. An ambiguous package can remain a [module node](#which-imports-appear).
Embedding similarity never creates an import edge.

Indexed saves each collection’s graph in a LlamaIndex `SimplePropertyGraphStore`.
At query time, `LinkScope` brings together matching node IDs across the active
collections and keeps track of which collection supplied each quote.
`indexed graph open` and `indexed graph export --json` take a snapshot of that
view. An agent can request an overview with `links(overview=true)` or
[follow a single file](#find-importers-before-editing-a-file) with `links`.
Neither operation rescans the checkout. After editing files, update the
collection and reopen the graph to see the new connections.

## Why is this line here?

Indexed can walk from a line of code to the commit that last changed it, the pull request
that delivered that commit and the issue the pull request closes. Only recorded links are
followed, each with its proof; every missing hop is listed as a gap with its reason.
Nothing is guessed, and no model is used.

From the root of your Git repository:

```bash
# 1. Turn on history (off by default)
indexed config set developer.history true

# 2. Index the code, tied to the checkout
indexed index create files --collection my-code --path . --checkout-index

# 3. Index its pull requests and issues (GITHUB_TOKEN or `gh auth login`)
indexed index create github --collection my-github --repo owner/name --include-pull-requests
```

A committed `indexed.toml` that lists both collections scopes the MCP server, the CLI and
the editor to them; without one they read every collection in the store:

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

## Find importers before editing a file

For a files collection named `app` rooted at the repository, start with a small
overview, then follow incoming imports. For the last step, enable
`developer.history` before indexing and use a checkout index as above.

```bash
indexed graph export --json --kind file --limit 20
indexed index links --collection app --file src/orders.py --direction in --relation imports --json
indexed index trail app src/orders.py:42 --json
```

The same sequence over MCP uses a key from the overview's `nodes` map.

```text
links(overview=true, filters={kinds:["file"]}, limit=20)
links(node="<returned id>", direction="in", relations=["imports"])
trail(collection="app", target="src/orders.py:42")
```

For `links`, use a node ID or a collection plus a collection-relative file.
For `trail`, use a repository-relative path with a one-based line number.
An incoming edge points from the importer to the imported file. Use `out`
to find dependencies or `both` (the default) for both directions. Each walk
covers one to three hops and includes the starting node in its 100-node cap.

## Which imports appear?

| Language | What Indexed follows |
| --- | --- |
| Python | Static absolute and relative imports, including package initializers |
| JavaScript and TypeScript, including JSX and TSX | Imports, re-exports, literal `require()` and `import()` calls, relative files and directory indexes |
| Vue, Svelte, Astro | JS and TS imports in script blocks and Astro frontmatter |
| Java, Kotlin, Scala, Groovy | Qualified type paths under conventional source roots, including imports between JVM languages |
| Go | Relative imports and package paths under the root `go.mod` module |
| Rust | File modules, `use` paths and explicit external crates |
| C, C++, CUDA, Objective-C and Objective-C++ | Literal includes and header imports. Objective-C framework imports appear as modules |
| C#, F#, VB.NET, Swift | Named namespaces or modules, plus literal C# and F# script loads |
| Dart | Relative imports, exports and parts, plus `dart:` and `package:` names |
| PHP, Ruby, Lua, Perl | Literal includes, requires, loads and conventional package paths |
| Shell, Bash, Zsh, PowerShell | Literal source and dot commands, plus PowerShell module names |
| R, Julia, MATLAB | Package names and explicit file loads such as `source()`, `include()` and `run()` |
| Fortran | Module names and literal includes |
| Haskell, Elixir, Erlang | Module imports and aliases under conventional roots, plus Erlang headers |
| Zig, Solidity, GDScript | Static imports, literal loads and `res://` resources |
| CSS, Sass, SCSS, Less | Local stylesheet imports, Sass partials, `@use` and `@forward` |
| Protocol Buffers, GraphQL, SQL | File imports and includes such as `#import`, `SOURCE`, `\ir` and `.read` |

An **Imports** edge points to an indexed file when the target is unique.
When a name such as `react` or `requests` has no matching file, the graph
can show a **module** node. Its unresolved status means the graph knows the
import name only. The package may be external, excluded or missing. A Go
package with several source files keeps its package name and reports the
ambiguity. Open the graph without `--kind file` to see module nodes too.

Indexed does not run builds, consult installed dependencies or evaluate
computed imports. Custom compiler search paths, TypeScript path aliases and
other build-specific mappings can leave imports unresolved. A namespace
such as `System.IO` appears as a module because it can span many files.
SQL support covers file includes only. The graph does not infer table lineage.

To find indexed files that import the C# namespace `System.IO`, run

```bash
indexed index links 'module|csharp|System.IO' --direction in --relation imports --json
```

**Links** follow local Markdown and HTML destinations. **References** follow
explicit paths in text or comments.

For `from . import name`, the graph records the package when its initializer
is indexed. Python can bind `name` to an attribute, so this statement alone
doesn't establish a dependency on `name.py`. Use the source proof to check
the import. For multiline links the proof points to the destination.

Check both `gaps` and `truncated` before concluding a file has no importers.
A collection can have incomplete data even when the overview fits its budget.
For example, a GitHub file list cut short during indexing appears as a
`truncated` gap on the pull request. Rebuild older files collections for full
coverage.

## Browse the active collections

Run `indexed graph open` to refresh and open `.indexed/graph.html`. Use
`indexed graph open --no-open --html graph.html` to write a standalone page.
It reads the recorded links from the same collections as `indexed index links`.
Run an index update first if the underlying files changed.

To export and open the same subset, give both commands the same filters.

```bash
indexed graph export --json --include src --exclude src/generated --path-regex '\.py$' --source-type files --relation imports --hide-unused --limit 80
indexed graph open --include src --exclude src/generated --path-regex '\.py$' --source-type files --relation imports --hide-unused --limit 80
```

`graph export`, `graph open` and `index links` accept repeated `--collection-name`,
`--source-type`, `--kind`, `--group`, `--relation`, `--include` and `--exclude`.
A node must match every active filter, with any of the values for that filter.
Path prefixes match whole segments relative to the collection. Exclusion wins.
Use one `--path-regex` of up to 256 characters with literals, anchors, character
classes and simple quantifiers. Write a literal hyphen as `-` outside a
character class. Groups and backreferences are unsupported.
Filtered neighbors cannot lead to further nodes. The starting node stays visible.
CLI overviews default to 3,000 nodes, the maximum. Use a smaller positive
`--limit` to reduce the snapshot.

When collections overlap, a collection filter also limits which recorded
quotes contribute to the graph. For example, `indexed graph open --collection-name code`
omits quotes contributed only by `wiki`, even if both index the same file.
Resetting browser filters restores only what the command included.

**JSON** downloads the visible graph. The HTML contains the full snapshot,
including source quotes and paths, even when browser filters hide them.
Before sharing HTML, limit the snapshot with the CLI filters above.
