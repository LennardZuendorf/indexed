// indexed-plugin v1 — installed by `indexed install omp`.
//
// Session nudge: when indexed has collections in scope, add one paragraph to the system
// prompt telling the model to search by meaning first. Silent otherwise, and it
// touches no tool call. Remove with `indexed install omp --remove`.
import fs from "node:fs"
import os from "node:os"
import path from "node:path"

const COLLECTIONS_ROOT = {{COLLECTIONS_ROOT}}
const NUDGE = {{NUDGE}}
const WORKSPACE = {{WORKSPACE}}

function hasCollections() {
  try {
    return fs.readdirSync(process.env.INDEXED_COLLECTIONS_HOME || COLLECTIONS_ROOT).length > 0
  } catch {
    return false
  }
}

// Search answers only in a scope: an indexed.toml at or above a directory, below HOME.
function scoped(start: string) {
  if (!start) return false
  try {
    let dir = fs.realpathSync(start)
    const home = fs.realpathSync(os.homedir())
    while (dir !== home) {
      if (fs.existsSync(path.join(dir, "indexed.toml"))) return true
      if (path.dirname(dir) === dir) break
      dir = path.dirname(dir)
    }
  } catch {
    return false
  }
  return false
}

function canAnswer() {
  const roots = [process.cwd(), process.env.INDEXED_WORKSPACE, WORKSPACE]
  return hasCollections() && roots.some(scoped)
}

export default function (pi: any) {
  pi.on("before_agent_start", (event: any) => {
    if (canAnswer()) return { systemPrompt: [...event.systemPrompt, NUDGE] }
  })
}
