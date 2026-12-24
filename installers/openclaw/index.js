// indexed-plugin v1 — installed by `indexed install openclaw`.
//
// Session nudge: when indexed has collections, append one paragraph to the
// system context. Silent otherwise. Remove with `indexed install openclaw --remove`.
import fs from "node:fs"
import path from "node:path"

const COLLECTIONS_ROOT = {{COLLECTIONS_ROOT}}
const NUDGE = {{NUDGE}}

function hasCollections() {
  try {
    if (fs.existsSync(path.join(process.cwd(), ".indexed", "collections.json"))) return true
    return fs.readdirSync(process.env.INDEXED_COLLECTIONS_HOME || COLLECTIONS_ROOT).length > 0
  } catch {
    return false
  }
}

export default {
  id: "indexed-nudge",
  name: "indexed nudge",
  register(api) {
    api.on("before_prompt_build", async () =>
      hasCollections() ? { appendSystemContext: NUDGE } : undefined,
    )
  },
}
