// Run the viewer's filter and its Blob worker without a DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const code = fs.readFileSync(process.argv[2], "utf8");
const [filter] = code.match(/function regexPaths\b[^]*?\n}/);
class Worker {
  constructor(url) {
    this.source = require("node:buffer").resolveObjectURL(url).text();
  }
  async postMessage(data) {
    const worker = { postMessage: (data) => this.onmessage({ data }) };
    vm.runInNewContext(await this.source, worker);
    worker.onmessage({ data });
  }
  terminate() {}
}
const regexPaths = vm.runInNewContext(filter + "\nregexPaths", {
  Worker, Blob, URL, setTimeout, clearTimeout,
});
(async () => {
  for (const [pattern, path, expected] of JSON.parse(fs.readFileSync(0, "utf8"))) {
    const run = async () => regexPaths(pattern, [path]);
    if (expected === null) await assert.rejects(run, /regex|regular expression/i, pattern);
    else assert.equal((await run()).includes(path), expected, pattern);
  }
})();
