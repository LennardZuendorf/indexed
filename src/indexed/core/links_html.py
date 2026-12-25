"""One offline HTML page that draws an ``indexed.links/1`` or ``trail/1`` payload.

Titles and quotes are untrusted: they travel only as escaped JSON and reach the
page only as canvas labels and ``textContent``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from importlib.resources import files
from typing import Any

_STYLE = """
html,body{margin:0;height:100%;font:14px/1.45 system-ui,sans-serif;color:#1d232b}
body{display:flex}
#graph{flex:1;min-width:0}
#panel{width:360px;overflow:auto;padding:14px;border-left:1px solid #d5dae1;
overflow-wrap:anywhere;background:#f7f8fa}
h1{font-size:15px;margin:0 0 4px}
h2{font-size:14px;margin:16px 0 4px}
.dim{color:#667080}
pre{white-space:pre-wrap;background:#fff;border:1px solid #d5dae1;padding:8px}
@media(max-width:700px){body{flex-direction:column}#panel{width:auto;height:45%}}
"""

_APP = """
"use strict";
const data = JSON.parse(document.getElementById("data").textContent);
const panel = document.getElementById("details");
const ids = new Map();
const nodes = Object.values(data.nodes).map((node, index) => {
  ids.set(node.id, "n" + index);
  const text = String(node.title || node.id);
  return {
    data: {id: "n" + index, label: text.length > 48 ? text.slice(0, 47) + "…" : text,
           node: node},
    classes: (node.status === "resolved" ? "" : "unresolved ") +
             (node.id === data.center ? "center" : "")
  };
});
const edges = data.edges.map((edge, index) => ({
  data: {id: "e" + index, source: ids.get(edge.from), target: ids.get(edge.to),
         label: edge.label, edge: edge},
  classes: edge.relation === "mentions" ? "mentions" : ""
}));

function add(tag, text, cls) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (cls) element.className = cls;
  panel.appendChild(element);
  return element;
}
function web(url) {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol) ? url : null;
  } catch (error) {
    return null;
  }
}
function link(url) {
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.textContent = url;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  add("p", "").append("Source: ", anchor);
}
function name(id) {
  return String(data.nodes[id].title || id);
}
function showNode(node) {
  panel.replaceChildren();
  add("h2", name(node.id));
  add("p", [node.kind, node.state, node.status].join(" · "), "dim");
  add("p", node.id, "dim");
  if (web(node.url)) link(node.url);
}
function showEdge(edge) {
  panel.replaceChildren();
  add("h2", edge.label);
  add("p", name(edge.from) + " → " + name(edge.to));
  if (edge.label === "would close")
    add("p", "The pull request is not merged.", "dim");
  const proofs = edge.proofs || [];
  for (const proof of proofs) {
    add("p", [proof.kind, proof.field, proof.locator].join(" · "), "dim");
    if (proof.quote) add("pre", proof.quote + (proof.truncated ? " …" : ""));
    if (web(proof.locator)) link(proof.locator);
  }
  if (!proofs.some(proof => web(proof.locator))) {
    const url = web(data.nodes[edge.from].url) || web(data.nodes[edge.to].url);
    if (url) link(url);
  }
}

const notes = document.getElementById("notes");
const lines = (data.gaps || []).map(gap => gap.code + ": " + gap.detail);
if (data.truncated) lines.push("More links exist than are drawn.");
if (data.omitted) lines.push(data.omitted + " more commits not shown.");
for (const line of lines) {
  const item = document.createElement("li");
  item.textContent = line;
  notes.appendChild(item);
}

const cy = cytoscape({
  container: document.getElementById("graph"),
  elements: {nodes: nodes, edges: edges},
  style: [
    {selector: "node", style: {"label": "data(label)", "background-color": "#2f6fde",
      "font-size": 11, "text-wrap": "wrap", "text-max-width": 160,
      "text-valign": "bottom", "text-margin-y": 5}},
    {selector: "node.center", style: {"border-width": 4, "border-color": "#f0a020"}},
    {selector: "node.unresolved", style: {"background-color": "#b6bcc6",
      "color": "#667080"}},
    {selector: "edge", style: {"label": "data(label)", "width": 2,
      "curve-style": "bezier", "control-point-step-size": 70, "font-size": 10,
      "line-color": "#7b8494", "target-arrow-color": "#7b8494",
      "target-arrow-shape": "triangle", "text-rotation": "autorotate",
      "text-background-color": "#fff", "text-background-opacity": 1}},
    {selector: "edge.mentions", style: {"line-style": "dashed"}},
    {selector: ":selected", style: {"line-color": "#f0a020",
      "target-arrow-color": "#f0a020", "border-color": "#f0a020", "border-width": 4}}
  ],
  layout: {name: "cose", animate: false, padding: 40, nodeDimensionsIncludeLabels: true,
           idealEdgeLength: 140, componentSpacing: 80},
  maxZoom: 2
});
cy.on("tap", "node", event => showNode(event.target.data("node")));
cy.on("tap", "edge", event => showEdge(event.target.data("edge")));
"""

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="@csp@">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>indexed links</title>
<style>@style@</style>
</head>
<body>
<div id="graph"></div>
<aside id="panel">
<h1>indexed links</h1>
<p class="dim">Click an edge for its proof. Dashed: mention. Grey: not indexed or unclear.</p>
<ul id="notes" class="dim"></ul>
<div id="details"></div>
</aside>
<script>@library@</script>
<script id="data" type="application/json">@data@</script>
<script>@app@</script>
</body>
</html>
"""


def edge_label(nodes: dict[str, Any], edge: dict[str, Any]) -> str:
    """The relation as shown: an unmerged pull request only *would* close."""
    if edge["relation"] != "closes":
        return edge["relation"]
    return "closes" if nodes[edge["from"]]["state"] == "merged" else "would close"


def render_html(payload: dict[str, Any]) -> str:
    """Return the page for ``indexed.links/1`` or ``indexed.trail/1``."""
    schema = payload.get("schema")
    data: dict[str, Any]
    if schema == "indexed.links/1":
        data = payload
    elif schema == "indexed.trail/1":
        hops = payload["hops"]
        data = {**payload, "edges": hops, "center": hops[0]["from"] if hops else None}
    else:
        raise ValueError(f"Cannot draw schema {schema!r}")
    nodes = data["nodes"]
    labelled = [{**e, "label": edge_label(nodes, e)} for e in data["edges"]]
    data = {**data, "edges": labelled}
    library = (files("indexed.core") / "assets" / "cytoscape.min.js").read_text(
        encoding="utf-8"
    )
    allowed = " ".join(f"'sha256-{_digest(script)}'" for script in (library, _APP))
    parts = {
        # Nothing may load: only these two scripts run, whatever the data says.
        "csp": "default-src 'none'; style-src 'unsafe-inline'; "
        f"img-src data: blob:; script-src {allowed}",
        "style": _STYLE,
        "library": library,
        "data": _escape(data),
        "app": _APP,
    }
    # One pass, so a marker inside the data is never filled in.
    return re.sub(r"@(csp|style|library|data|app)@", lambda m: parts[m[1]], _PAGE)


def _digest(script: str) -> str:
    return base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()


def _escape(data: dict[str, Any]) -> str:
    """JSON that cannot close its script element or open a comment."""
    text = json.dumps(data, ensure_ascii=True)
    for char in "<>&":
        text = text.replace(char, f"\\u{ord(char):04x}")
    return text


__all__ = ["edge_label", "render_html"]
