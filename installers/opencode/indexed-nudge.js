// indexed-install-hook v1 — installed by `indexed install opencode`.
//
// Context nudge for the `indexed` semantic-search MCP server. On every model
// round-trip OpenCode hands plugins the request it is about to send, with the
// system prompt split into blocks, through `session.hook("context")`; when
// indexed has collections and the project (or the pinned workspace) has an
// indexed.toml, this plugin appends one short paragraph telling the model to
// search by meaning before falling back to rg/grep.
//
// It ONLY appends one text block to `system`. It registers no
// `permission.hook("evaluate")` and no `tool.hook(...)`, so it cannot allow,
// deny or rewrite a tool call: approval behaviour is exactly what it would be
// without this file. Every read is wrapped in try/catch, so a broken install (a
// deleted collections root, an unreadable file) can never break a session.
//
// Silent when search could not answer, so a machine or repo that does not use
// indexed sees no behavioural change and pays no tokens.
//
// Debug: INDEXED_HOOK_LOG=/path/to/log appends one JSON line per firing.
// Remove with `indexed install opencode --remove`.
//
// `{{COLLECTIONS_ROOT}}` and `{{WORKSPACE}}` below are install-time placeholders:
// this file is not valid JavaScript until `indexed install opencode` bakes them in.

import fs from "node:fs"
import os from "node:os"
import path from "node:path"

// The collections root this install points at, baked in as a JS string literal
// (JSON string escaping is JS string escaping), so a --home path containing $,
// backticks or quotes stays a literal path instead of something JS evaluates.
const COLLECTIONS_ROOT = {{COLLECTIONS_ROOT}}
// The INDEXED_WORKSPACE of the installed server entry, or "".
const WORKSPACE = {{WORKSPACE}}

// Search answers only in a scope: an indexed.toml at or above a directory, below HOME.
function scoped(start) {
  if (!start) return false
  try {
    let dir = fs.realpathSync(start)
    const home = fs.realpathSync(os.homedir())
    while (dir !== home) {
      if (fs.existsSync(path.join(dir, "indexed.toml"))) return true
      if (path.dirname(dir) === dir) break
      dir = path.dirname(dir)
    }
  } catch (_) {
    return false
  }
  return false
}

function safeCwd() {
  try {
    return process.cwd()
  } catch (_) {
    return ""
  }
}

// One JSON line per hook firing, only when INDEXED_HOOK_LOG is set. Tracing must
// never be the reason a session fails, so every failure here is swallowed.
function trace(event, fields) {
  try {
    const file = process.env.INDEXED_HOOK_LOG
    if (!file) return
    fs.appendFileSync(
      file,
      JSON.stringify({ ts: new Date().toISOString(), event, ...fields }) + "\n",
    )
  } catch (_) {
    // Debug output only: ignore.
  }
}

// Whether indexed can answer a search here. Memoised per process and re-checked
// when the working directory changes or the memo ages out: `context` fires on
// every model round-trip, so an uncached filesystem walk would be paid per turn,
// but a long session must still notice a collection created (or deleted) later.
//
// The directory is the plugin's own process cwd: the `context` payload on
// v2.3.2 carries no session directory (its keys are sessionID/model/system/
// messages/options/agent/tools), and `setup` runs once per plugin instance. A
// wrong directory only costs one omitted nudge line, never a wrong edit.
const CACHE_TTL_MS = 30000
let cached = { cwd: null, answers: false, at: 0 }

function canAnswer() {
  const cwd = safeCwd()
  if (cached.cwd === cwd && Date.now() - cached.at < CACHE_TTL_MS) {
    return cached.answers
  }
  let answers = false
  try {
    // An explicit INDEXED_COLLECTIONS_HOME wins over the baked-in root, so a
    // shell that points indexed somewhere else is followed by the nudge too.
    const root = process.env.INDEXED_COLLECTIONS_HOME || COLLECTIONS_ROOT
    answers =
      fs.readdirSync(root).length > 0 &&
      [cwd, process.env.INDEXED_WORKSPACE, WORKSPACE].some(scoped)
  } catch (_) {
    answers = false
  }
  cached = { cwd, answers, at: Date.now() }
  return answers
}

// Two sentences: what to call, and how to use what comes back.
function nudge() {
  if (!canAnswer()) return ""
  return [
    "This machine has indexed collections: for questions about behaviour, ownership or intent, call indexed semantic search before shell search — the `indexed_search` tool, or with Code Mode, inside `execute`, `await tools.indexed.search({ query: \"...\" })`.",
    "Follow a hit's `line_span` to the real file:line before answering or editing; shell grep/rg stays right for exact strings and non-indexed paths.",
  ].join(" ")
}

export default {
  id: "indexed-nudge",
  // Released 1.x loads only `server()` and rejects a module without it.
  async server() {
    return {
      "experimental.chat.system.transform": async (_input, output) => {
        try {
          const text = nudge()
          if (text && Array.isArray(output?.system)) output.system.push(text)
          trace("system.transform", { cwd: safeCwd(), injected: Boolean(text) })
        } catch (_) {
          // A nudge must never break a request.
        }
      },
    }
  },
  async setup(ctx) {
    try {
      if (!ctx || !ctx.session || typeof ctx.session.hook !== "function") return
      await ctx.session.hook("context", (e) => {
        try {
          if (!Array.isArray(e?.system)) return e
          // Length BEFORE the push: the trace documents what the hook added.
          const systemLen = e.system.length
          const text = nudge()
          if (text) e.system.push({ type: "text", text })
          trace("session.context", {
            cwd: safeCwd(),
            systemLen,
            injected: Boolean(text),
          })
          return e
        } catch (_) {
          return e
        }
      })
    } catch (_) {
      // A plugin that cannot register is a plugin that does nothing, which is
      // the only safe failure mode for a nudge.
    }
  },
}
