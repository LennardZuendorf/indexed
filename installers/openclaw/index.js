// indexed-plugin v1 — installed by `indexed install openclaw`.
//
// Session nudge: when indexed has collections in scope, append one paragraph to the
// system context. Silent otherwise. Remove with `indexed install openclaw --remove`.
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
  } catch {
    return false
  }
  return false
}

function canAnswer() {
  const roots = [process.cwd(), process.env.INDEXED_WORKSPACE, WORKSPACE]
  return hasCollections() && roots.some(scoped)
}

export default {
  id: "indexed-nudge",
  name: "indexed nudge",
  register(api) {
    api.on("before_prompt_build", async () =>
      canAnswer() ? { appendSystemContext: NUDGE } : undefined,
    )
  },
}
