---
title: Indexed v0.4.0 release notes (prepared, not released)
created: 2026-12-14
updated: 2026-12-15
type: entity
tags: [project, delivery]
sources:
  - "prepared release body, written 2026-12-14 from the merged tree on main; release state re-measured 2026-12-15: gh release list + gh api repos/LennardZuendorf/indexed/releases → latest is v0.3.2 (2026-12-09T17:58:42Z, stable), no v0.4.0 release object or draft; gh api …/tags → no v0.4.0 tag; pypi.org/pypi/indexed-sh/json → 0.3.2"
  - "the five changes this body describes are merged on main at 4324263f: #447 the marketplace manifest (80ea2c2c), #449 the search-output rewrite (1cb260db), #451 a document row is its best passage (778ba3fc), #454 never scope to indexed's own tree (0d4afe7a), #455 the uvx one-liner docs fix (4324263f)"
  - "issue #429 (OPEN, 2026-12-05) — 'Search output redesign: locator card, compact hits, relevance meter (#424 remainder)' — is the umbrella the two Known-issues bullets belong to, so both citing it is correct, not a copy-paste error"
confidence: high
---
# Indexed v0.4.0

**Prepared 2026-12-14, not released (verified 2026-12-15).** No `v0.4.0` release object and no tag exist,
and PyPI still serves `0.3.2`, so the body below describes what `main` does, not what
`uv pip install -U indexed-sh` gives you. Cutting it — tag, release object, wheel, plugin update — is
Lennard's; the release line of record is on [[entities/indexed]].

## Highlights

Search output now shares one grid, and the Claude Code plugin installs and actually works.

### The search view

Every result — rank, file, excerpt, score and meter — sits on a single grid at any
column width, so scores line up down the page instead of drifting with the filename
length. The leading passage prints a command that opens that chunk in its original
context: copy it instead of re-running the search with different flags.

`--compact` keeps the one-line-per-document view, and `--json` is unchanged.

Cobalt now marks the spinner, progress bars and relevance meters, and interactive
search names the collections it searched. The monochrome wordmark is untouched.

### A compact row is its best passage

`--compact` printed `0.3676` for a document whose best passage scores `0.8777`,
because the row was taken from the filename chunk — a node whose entire text is the
file path. Rows are now chosen among chunks that say something, and ordered by the
relevance they print. Filename search still works; a name match simply stops
standing where a passage belongs.

### The plugin path is real

Four defects sat between "we ship a plugin" and "a plugin you can install":

- no marketplace manifest, so the install command failed immediately;
- component paths were `../skills/` and friends — a traversal from the plugin root,
  so it installed with no skills, no MCP server and no hook;
- the server launched as `uvx indexed-sh mcp run`, which uv refuses (one argument is
  resolved as both package and executable), so the server never started;
- the skills and hook named `mcp__indexed__search` while a plugin install exposes
  `mcp__plugin_indexed_indexed__search`.

```
claude plugin marketplace add LennardZuendorf/indexed
claude plugin install indexed@indexed
```

Three skills, the MCP server and the nudge hook install correctly, and the server
reports `✔ Connected`.

### It searches your project, not ours

The plugin ships indexed's own `indexed.toml`, and scope resolution used the nearest
one upward from the server's working directory — which on a plugin install is the
plugin cache. Search answered from **indexed's own repository**.

Scope now refuses a definition belonging to indexed's installation and reads
`CLAUDE_PROJECT_DIR`, so the plugin scopes to the project you are working in. When
nothing resolves you get a named error with the one-line fix, never a confident
answer from the wrong corpus.

## Upgrading

`uv pip install -U indexed-sh`, then `claude plugin update` if you use the plugin.
Re-running `indexed install <host>` picks up the workspace line added in 0.3.1.

## Known issues

- **Two numbers on one result.** On a `v1` collection a hit shows `rel 0.6028`
  beside `Score 0.7944`. They are not the same scale: `rel = 1 − d²/2` is what the
  relevance floor compares, while `Score` on that engine is a squared L2 distance
  displayed under a "higher is better" meter. Reading them together is misleading,
  and the fix is to print one number per hit
  ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).
- No Git source connector yet.
- The payload's document order still follows engine admission; sorting it is a
  ranking change that needs the frozen M2 baseline re-measured
  ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).

[Full Changelog · `v0.3.2...v0.4.0`](https://github.com/LennardZuendorf/indexed/compare/v0.3.2...v0.4.0)

## See also

- [[entities/indexed]] — the project; its release line records what is actually published, and its 2026-12-09 entries record the same plugin-install-path class this body closes.
- [[entities/indexed-v0.3.2-release-notes]] — the previous release, and the one whose three plugin defects the four fixes here follow on from.
- [[proposals/indexed]] — the 2026-12-13 proposal to cut this release: the plugin ships new instructions with an old engine, so installing the plugin against 0.3.2 is the failure mode this body exists to end.
