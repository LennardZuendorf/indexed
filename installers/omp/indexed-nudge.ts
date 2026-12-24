// indexed-plugin v1 — installed by `indexed install omp`.
//
// Session nudge: when indexed has collections, add one paragraph to the system
// prompt telling the model to search by meaning first. Silent otherwise, and it
// touches no tool call. Remove with `indexed install omp --remove`.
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

export default function (pi: any) {
  pi.on("before_agent_start", (event: any) => {
    if (hasCollections()) return { systemPrompt: [...event.systemPrompt, NUDGE] }
  })
}
