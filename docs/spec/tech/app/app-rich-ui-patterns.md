---
type: tech
updated: 2026-12-25
applies: "src/indexed/cli/**"
---

# Rich UI Patterns

Rich groups human output with short headings, indented rows and blank lines.
Typer help uses the command tree to group commands and options by task. The
search view puts the `⌜▪⌟` marker on its heading. Notices use
a status word and symbol, with the reason and any available next step on
separate lines.

## Theme

- **Values** — the terminal's own foreground (`default`), never a brand hex
- **Labels** — `dim` (the Rich attribute, so it tracks the user's theme)
- **Headers** — `bold`, no colour
- **States** use green, yellow or red symbols and words that work with `NO_COLOR`.
- **Graphics** use cobalt for the center of the `⌜▪⌟` heading marker,
  spinners and filled meter cells. Indexed selects the color for each output
  console: `#2340FF` for truecolor, `color(27)` for 256-color,
  `color(12)` for standard ANSI and `color(4)` for legacy Windows.
  Plain equivalents keep output readable when the stream cannot encode the graphics.

The `INDEXED` wordmark uses `text2art("INDEXED", font="tarty1")` in the
terminal foreground on stderr. Bare `indexed`, root `indexed --help` and
first `indexed init` display it with both output streams attached to a
terminal and stderr at least 72 columns wide. CI and machine modes omit it.

## Prompts

`cli/utils/prompts.py` asks every question; see
[the prompt gate](app-cli-machine-output.md#prompt-gate).

## Progress

Interactive search and indexing show one active row. A phase with an unknown
total uses a one-cell spinner. A measured phase uses a 16-cell meter and the
reported count. Completed work collapses to a checkmarked row where applicable.
On failure or interruption the display retains the last measured count, when
available. CI and redirected output use static lines.

## Markup safety

User-supplied values and indexed content go through `render_user_text`. It
removes terminal controls, preserves line breaks and produces literal Rich
`Text`. Bracketed values such as `arr[i]` remain intact.

Typer's stock Rich help parses bracketed config keys as style tags. For
portable option help, write keys such as `core.v2.search.max_docs` without
brackets and check the rendered key text.

## Narrow terminals

Help can move descriptions below long option names. Search moves scores
below titles under 72 columns. Inspect can stack facts below each name.
Command hints use shell-quoted arguments and soft wrapping so paths and
commands stay copyable.
