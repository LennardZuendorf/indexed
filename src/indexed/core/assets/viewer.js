"use strict";
for (const [family, bytes] of [
  ["Geist", "@geist@"],
  ["GeistMono", "@geist-mono@"],
]) {
  const face = new FontFace(
    family,
    Uint8Array.from(atob(bytes), (c) => c.charCodeAt(0)),
    { weight: "100 900" },
  );
  document.fonts.add(face);
  face.load();
}
const $ = (s) => document.querySelector(s),
  raw = $("#data").textContent,
  payload = JSON.parse(raw);
function group(n, path) {
  if (n.kind !== "file") return n.kind;
  const parts = path.split("/");
  if (parts[0] === "src" && parts.length > 3) return parts[2];
  if (parts.length < 2) return "Root";
  if (parts[0] === "docs") return parts.length > 2 ? "docs/" + parts[1] : "Docs";
  return parts[0];
}
const graph = {
  nodes: Object.values(payload.nodes).map((n, i) => {
    const path = n.kind === "file" ? n.title || n.id : n.url || n.title || n.id;
    const memberships =
      n.memberships ||
      Object.entries(n.collections || {}).map(([collection, type]) => ({
        collection,
        type,
        path: n.kind === "file" ? path : "",
        group: group(n, path),
      }));
    if (!memberships.length) {
      const file = n.kind === "file" && payload.schema === "indexed.trail/1";
      memberships.push({
        collection: "",
        type: "",
        path: file ? path : "",
        group: file ? group(n, path) : n.kind,
      });
    }
    return { ...n, path, memberships, positions: new Map(), cyid: "n" + i };
  }),
  edges: payload.edges.map((e, i) => ({ ...e, cyid: "e" + i, source: e.from, target: e.to })),
};
const nodeGaps = new Map();
function visibleGap(gap) {
  if (!gap.at) {
    if (!gap.collection) return true;
    if (current.names?.size && !current.names.has(gap.collection)) return false;
    if (gap.type && current.types?.size && !current.types.has(sourceType(gap))) return false;
    return $("#groupBy").value !== "collection" || groupBoxes.get(gap.collection)?.checked !== false;
  }
  if (!visible.has(gap.at)) return false;
  const node = displayed.get(gap.at);
  return !gap.collection || !node.collections || Object.hasOwn(node.collections, gap.collection);
}
function showGaps() {
  nodeGaps.clear();
  const gapCounts = new Map();
  for (const gap of payload.gaps || []) {
    if (!visibleGap(gap)) continue;
    const note = gap.code === "unavailable" ? "Collection unavailable · " + gap.collection : gap.detail;
    gapCounts.set(note, (gapCounts.get(note) || 0) + 1);
    if (!gap.at) continue;
    if (!nodeGaps.has(gap.at)) nodeGaps.set(gap.at, new Set());
    nodeGaps.get(gap.at).add(note);
  }
  const notes = Array.from(gapCounts, ([note, count]) => (count === 1 ? note : note + " × " + count));
  if (payload.truncated) notes.push("More links exist than are drawn.");
  if (payload.omitted) notes.push(payload.omitted + " more commits not shown.");
  $("#notes").hidden = !notes.length;
  $("#notes").textContent = notes.join(" · ");
}
for (const key of new Set(graph.edges.map((e) => e.relation))) {
  const b = document.createElement("button");
  b.dataset.rel = key;
  b.textContent = key[0].toUpperCase() + key.slice(1).replaceAll("_", " ");
  $("#relations").append(b);
}
const input = $("form input"),
  panel = $("aside"),
  list = $("#list"),
  menu = $("#groups");
const byId = new Map(),
  groups = new Map();
for (const n of graph.nodes) {
  byId.set(n.id, n);
  n.links = [];
}
for (const edge of graph.edges) {
  byId.get(edge.source).links.push(edge);
  if (edge.source !== edge.target) byId.get(edge.target).links.push(edge);
}

const palette = [
  "#657aff",
  "#59d9ba",
  "#c59bff",
  "#ffb35a",
  "#ff8197",
  "#d7e76f",
  "#fa81d7",
  "#77afff",
  "#52dedf",
  "#ff946d",
  "#cad7ee",
];
function groupKey(row) {
  return $("#groupBy").value === "collection" ? row.collection || "Unassigned" : row.group;
}
const groupBoxes = new Map();
function groupOption(name, count, color) {
  const row = document.createElement("label"),
    box = document.createElement("input");
  box.type = "checkbox";
  box.checked = true;
  box.value = name;
  const dot = document.createElement("i"),
    total = document.createElement("span");
  dot.style.background = color;
  total.textContent = count;
  row.append(box, dot, document.createTextNode(name), total);
  groupBoxes.set(name, box);
  box.onchange = refreshGroups;
  $("#packages").append(row);
}
function selectGroups(checked) {
  for (const box of groupBoxes.values()) box.checked = checked;
  refreshGroups();
}
$("#selectAll").onclick = () => selectGroups(true);
$("#selectNone").onclick = () => selectGroups(false);
document.addEventListener("click", (e) => {
  if (!menu.contains(e.target)) menu.open = false;
});
menu.addEventListener("focusout", (e) => {
  if (e.relatedTarget && !menu.contains(e.relatedTarget)) menu.open = false;
});
menu.ontoggle = () => {
  if (menu.open) $("#results").replaceChildren();
};
const centers = [];
function arrange() {
  $("#packages").replaceChildren();
  $("#labels").replaceChildren();
  groupBoxes.clear();
  groups.clear();
  centers.length = 0;
  for (const n of graph.nodes) {
    n.cluster = null;
    n.positions.clear();
    for (const key of new Set(n.memberships.map(groupKey))) {
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(n);
    }
  }
  const ordered = [...groups].sort((a, b) => b[1].length - a[1].length);
  // Pack large packages first. Use a linear-time ring for very large package counts.
  const aspect = Math.max(0.68, Math.min(1.6, $("#map").clientWidth / $("#map").clientHeight));
  const perimeter = ordered.reduce((sum, [, items]) => sum + Math.sqrt(items.length) + 1, 0);
  let angle = 0;
  function position(r) {
    if (!centers.length && ordered.length <= 60) return [0, 0];
    if (ordered.length > 60) {
      const arc = (2 * Math.PI * (r / 35 + 1)) / perimeter;
      angle += arc;
      return [perimeter * 14 * Math.cos(angle - arc / 2), perimeter * 14 * Math.sin(angle - arc / 2)];
    }
    let best = Infinity,
      point;
    for (const anchor of centers) {
      for (let i = 0; i < 48; i++) {
        const a = (i * Math.PI) / 24 + 0.35,
          d = anchor.r + r + 90;
        const x = anchor.x + Math.cos(a) * d,
          y = anchor.y + Math.sin(a) * d;
        const score = (x / aspect) ** 2 + y * y;
        if (score >= best || centers.some((c) => (x - c.x) ** 2 + (y - c.y) ** 2 < (c.r + r + 89) ** 2))
          continue;
        point = [x, y];
        best = score;
      }
    }
    return point;
  }
  for (const [i, [name, items]] of ordered.entries()) {
    const radius = 35 * Math.sqrt(items.length),
      [x, y] = position(radius);
    const color = palette[i % palette.length];
    groupOption(name, items.length, color);
    centers.push({ name, x, y, color, r: radius });
    items.sort((a, b) => b.links.length - a.links.length);
    for (const [j, n] of items.entries()) {
      const r = 35 * Math.sqrt(j),
        a = j * 2.399963;
      n.positions.set(name, { x: x + r * Math.cos(a), y: y + r * Math.sin(a), color });
    }
  }
  for (const center of centers) {
    const span = document.createElement("span");
    span.textContent = center.name;
    span.style.color = center.color;
    $("#labels").append(span);
    center.element = span;
  }
}
arrange();
const nodes = graph.nodes.map((n) => {
  n.cluster = groupKey(n.memberships[0]);
  const { x, y, color } = n.positions.get(n.cluster);
  n.color = color;
  const label = (n.title || n.id).split("/").filter(Boolean).pop() || n.id;
  return {
    data: {
      id: n.cyid,
      original: n.id,
      label: label.slice(0, 40),
      color,
      size: 19 + Math.min(25, Math.sqrt(n.links.length) * 4),
    },
    classes: n.status === "resolved" ? "" : "unresolved",
    position: { x, y },
  };
});
const edges = graph.edges.map((e, index) => ({
  data: {
    id: e.cyid,
    source: byId.get(e.source).cyid,
    target: byId.get(e.target).cyid,
    index,
    label: e.label,
  },
}));
const cy = cytoscape({
  container: $("#map"),
  elements: { nodes, edges },
  layout: { name: "preset", padding: 30 },
  minZoom: 0.001,
  maxZoom: 5,
  autoungrabify: true,
  boxSelectionEnabled: false,
  autounselectify: true,
  style: [
    {
      selector: "node",
      style: {
        width: "data(size)",
        height: "data(size)",
        "background-color": "data(color)",
        label: "data(label)",
        color: "#edf3ff",
        "font-size": 14,
        "min-zoomed-font-size": 11,
        "text-outline-color": "#0b0d10",
        "text-outline-width": 3,
        "text-margin-y": -5,
      },
    },
    {
      selector: ".unresolved",
      style: { "background-opacity": 0.6, "border-color": "data(color)", "border-width": 2 },
    },
    { selector: "node.active", style: { "border-width": 4, "border-color": "white" } },
    {
      selector: "edge",
      style: {
        "curve-style": "bezier",
        width: 1.6,
        "line-color": "#929eb1",
        opacity: 0.38,
        "target-arrow-shape": "triangle",
        "target-arrow-color": "#929eb1",
      },
    },
    { selector: "edge.muted", style: { opacity: 0.06 } },
    {
      selector: "edge.out, edge.in",
      style: {
        width: 3,
        opacity: 1,
        "line-color": "#ffbf74",
        "target-arrow-color": "#ffbf74",
        label: "data(label)",
        color: "#edf3ff",
        "font-size": 12,
        "min-zoomed-font-size": 10,
        "text-outline-color": "#0b0d10",
        "text-outline-width": 3,
      },
    },
    { selector: "edge.in", style: { "line-color": "#6fe1ff", "target-arrow-color": "#6fe1ff" } },
    { selector: ".filtered", style: { display: "none" } },
  ],
});
function labels() {
  const z = cy.zoom(),
    pan = cy.pan(),
    placed = [];
  const width = cy.width();
  // Give larger groups first choice of space at overview zoom.
  for (const { element, name, x, y } of centers) {
    const screenX = x * z + pan.x,
      screenY = y * z + pan.y;
    element.hidden =
      z > 0.78 ||
      screenX < 0 ||
      screenX > width ||
      screenY < 0 ||
      screenY > cy.height() ||
      !groups.get(name).some((n) => n.cluster === name && visible.has(n.id));
    if (element.hidden) continue;
    const half = element.offsetWidth / 2 + 4;
    const left = Math.max(half, Math.min(width - half, screenX));
    const top = screenY;
    const dy = [0, 21, -21, 42, -42].find((offset) =>
      placed.every((p) => Math.abs(p.y - top - offset) > 20 || Math.abs(p.x - left) > p.half + half),
    );
    if (dy === undefined) {
      element.hidden = true;
      continue;
    }
    placed.push({ x: left, y: top + dy, half });
    element.style.left = left + "px";
    element.style.top = top + dy + "px";
  }
}
cy.on("viewport", labels);
const modal = $("dialog");
const collectionLabels = new Map([
  ["localFiles", "Files"],
  ["files", "Files"],
  ["jira", "Jira"],
  ["jiraCloud", "Jira"],
  ["confluence", "Confluence"],
  ["confluenceCloud", "Confluence"],
  ["outline", "Outline"],
  ["github", "GitHub"],
  ["notion", "Notion"],
]);
const memberships = graph.nodes.flatMap((n) => n.memberships);
function sourceType(row) {
  return collectionLabels.get(row.type) || row.type.toLowerCase();
}
const folders = new Set();
for (const n of memberships) {
  if (!n.path) continue;
  const parts = n.path.split("/");
  for (let i = 1; i < parts.length; i++) folders.add(parts.slice(0, i).join("/") + "/");
  folders.add(n.path);
}
for (const path of [...folders].sort()) $("#folders").append(new Option(path, path));
const sources = new Set(memberships.map(sourceType).filter(Boolean));
const names = new Set(memberships.map((row) => row.collection).filter(Boolean));
$("#collectionNames").hidden = !names.size;
$("#grouping").hidden = !names.size;
$("#collections").hidden = !sources.size;

function checks(id, values) {
  for (const key of values) {
    const label = document.createElement("label"),
      box = document.createElement("input");
    box.type = "checkbox";
    box.value = key;
    box.checked = id === "#kinds";
    label.append(box, document.createTextNode(key));
    $(id).append(label);
  }
}
checks("#names", names);
checks("#types", sources);
checks("#kinds", new Set(graph.nodes.map((n) => n.kind)));
const buttons = [...modal.querySelectorAll("input[type=checkbox]")];
const defaults = { include: [], exclude: [], regex: "", checked: buttons.map((b) => b.checked) };
const displayed = new Map();
let current = defaults,
  eligible = new Map(graph.nodes.map((n) => [n.id, n.memberships]));
let visible = new Set(byId.keys()),
  draft;
function edit(state) {
  draft = { include: [...state.include], exclude: [...state.exclude] };
  $("#regex").value = state.regex;
  $("#error").textContent = "";
  buttons.forEach((b, i) => (b.checked = state.checked[i]));
  for (const key of ["include", "exclude"]) {
    $("#" + key).value = "";
    chips(key);
  }
}
function chips(key) {
  const box = $("#" + key + "d");
  box.replaceChildren();
  for (const path of draft[key]) {
    const b = document.createElement("button");
    b.textContent = path + " ×";
    b.onclick = () => {
      draft[key] = draft[key].filter((x) => x !== path);
      chips(key);
    };
    box.append(b);
  }
}
function add(key) {
  const field = $("#" + key),
    path = field.value.trim().replace(/\\/g, "/").replace(/^\.\//, "").replace(/\/+$/, "");
  if (
    field.value.trim() &&
    (/^[A-Za-z]:/.test(path) || path.split("/").some((x) => !x || x === "." || x === ".."))
  ) {
    $("#error").textContent = "Enter a collection-relative path.";
    field.focus();
    return false;
  }
  $("#error").textContent = "";
  if (path && !draft[key].includes(path)) draft[key].push(path);
  field.value = "";
  chips(key);
  return true;
}
for (const b of modal.querySelectorAll("[data-add]")) {
  b.onclick = () => add(b.dataset.add);
  $("#" + b.dataset.add).onkeydown = (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      b.click();
    }
  };
}
$("#filters").onclick = () => {
  edit(current);
  modal.showModal();
};
$("#cancel").onclick = () => modal.close();
$("#clear").onclick = () => edit(defaults);
function regexPaths(pattern, paths) {
  if (!pattern) return Promise.resolve(paths);
  // Mirror graph_filters._compile. Only atoms can take a quantifier.
  const atom = String.raw`[^(){}\\\[\]|^$?*+]|\\[\\\[\].^$|?*+/]`;
  const charClass = String.raw`\[(?!\^\])(?:[^\\\[\]]|\\[\\\[\].^$|?*+/-])+\]`;
  const grammar = new RegExp(`^(?:[|^$]|(?:${atom}|${charClass})[?*+]?)*$`, "u");
  if ([...pattern].length > 256 || !grammar.test(pattern))
    throw Error(
      "Unsupported path regex (max 256 characters, use literals, nonempty " +
        "classes, anchors, alternation and single quantifiers)",
    );
  // Keep expensive patterns off the UI thread, even for standalone HTML.
  const workerSource =
    "onmessage=({data:[pattern,paths]})=>{try{const re=new RegExp(pattern,'u');postMessage(paths.filter(path=>path && re.test(path)))}catch(e){postMessage(e.message)}}";
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(new Blob([workerSource], { type: "text/javascript" }));
    const worker = new Worker(url);
    URL.revokeObjectURL(url);
    const stop = () => {
      worker.terminate();
      clearTimeout(timer);
    };
    const timer = setTimeout(() => {
      stop();
      reject(Error("Regex took too long. Simplify the expression."));
    }, 2000);
    worker.onerror = () => {
      stop();
      reject(Error("Cannot run the path regex."));
    };
    worker.onmessage = ({ data }) => {
      stop();
      Array.isArray(data) ? resolve(data) : reject(Error(data));
    };
    worker.postMessage([pattern, paths]);
  });
}
function selectedValues(id) {
  return new Set([...$(id).querySelectorAll(":checked")].map((b) => b.value));
}
$("#apply").onclick = async () => {
  if (!add("include") || !add("exclude")) return;
  const next = { ...draft, regex: $("#regex").value, checked: buttons.map((b) => b.checked) };
  const names = selectedValues("#names"),
    types = selectedValues("#types"),
    kinds = selectedValues("#kinds");
  const within = (path, paths) =>
    paths.some((prefix) => path === prefix || path.startsWith(prefix + "/"));
  $("#apply").disabled = true;
  try {
    const paths = new Set(
      await regexPaths(next.regex, [...new Set(memberships.map((row) => row.path))]),
    );
    const accepted = new Map();
    for (const n of graph.nodes) {
      if (!kinds.has(n.kind) || n.memberships.some((row) => within(row.path, next.exclude))) continue;
      const rows = n.memberships.filter(
        (row) =>
          (!names.size || names.has(row.collection)) &&
          (!types.size || types.has(sourceType(row))) &&
          (!next.include.length || within(row.path, next.include)) &&
          paths.has(row.path),
      );
      if (rows.length) accepted.set(n.id, rows);
    }
    if (!modal.open) return;
    if (!accepted.size) throw Error("No matching nodes. Adjust your filters.");
    current = { ...next, names, types };
    eligible = accepted;
    modal.close();
    const count =
      next.include.length +
      next.exclude.length +
      Number(!!next.regex) +
      next.checked.filter((v, i) => v !== defaults.checked[i]).length;
    $("#filters").textContent = count ? "Filters · " + count : "Filters";
    $("#filters").classList.toggle("active", !!count);
    refreshGroups();
  } catch (e) {
    $("#error").textContent = e.message;
  } finally {
    $("#apply").disabled = false;
  }
};
let filter = "";
function matches(e) {
  return (
    visible.has(e.source) && visible.has(e.target) &&
    (!filter || e.relation === filter) && (!e.proofs.length || e.visibleProofs.length)
  );
}
// Derive every selection from the embedded snapshot so reset cannot widen it.
function projectNode(node, rows) {
  if (!node.memberships || rows.length === node.memberships.length) return node;
  const newest = rows.map((row) => ({ ...node, ...row.overrides }))
    .reduce((a, b) => ((b.updated_at || "") > (a.updated_at || "") ? b : a));
  return {
    ...newest, memberships: rows,
    collections: Object.fromEntries(rows.map((row) => [row.collection, row.type])),
  };
}
function projectProofs(edge) {
  const source = displayed.get(edge.source);
  if (!source) return [];
  return edge.proofs.flatMap((proof) => {
    if (!proof.collections) return [proof];
    const collections = proof.collections.filter((name) => Object.hasOwn(source.collections, name));
    return collections.length ? [{ ...proof, collections }] : [];
  });
}
for (const button of document.querySelectorAll("[data-rel]"))
  button.onclick = () => {
    filter = button.dataset.rel;
    refreshGroups();
  };
function source(parent, url) {
  if (!/^https?:\/\//i.test(url)) return;
  const a = document.createElement("a");
  a.href = url;
  a.textContent = "View source";
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  parent.append(" · ", a);
}
function choose(n, center = true, edge = null) {
  panel.hidden = !n;
  list.hidden = !edge;
  $("#toggle").setAttribute("aria-expanded", String(!list.hidden));
  panel.scrollTop = 0;
  list.replaceChildren();
  input.value = "";
  $("#results").replaceChildren();
  history.replaceState(
    null,
    "",
    location.href.split("#")[0] + (n ? "#" + encodeURIComponent(n.id) : ""),
  );
  $("#help").textContent = n
    ? "Orange → outgoing · Blue ← incoming"
    : "Select a node · Drag to pan · Pinch to zoom";
  cy.batch(() => {
    cy.nodes().removeClass("active");
    cy.edges().forEach((el) => {
      const e = graph.edges[el.data("index")];
      el.removeClass("out in muted");
      if (n) el.addClass(e.source === n.id ? "out" : e.target === n.id ? "in" : "muted");
    });
  });
  if (!n) return;
  const node = cy.$id(n.cyid).addClass("active");
  if (center) {
    cy.zoom(1.5);
    cy.center(node);
  }
  const selected = displayed.get(n.id);
  $("strong").textContent = selected.title || n.id;
  $("strong").style.color = n.color;
  $("#path").textContent = [n.id, selected.state, n.status, ...Object.keys(selected.collections || {})].join(" · ");
  source($("#path"), selected.url);
  const gaps = nodeGaps.get(n.id);
  $("#nodeGaps").hidden = !gaps;
  $("#nodeGaps").textContent = gaps ? [...gaps].join(" · ") : "";
  const links = n.links.filter(matches),
    out = links.filter((e) => e.source === n.id).length;
  $("#toggle").textContent = out + " outgoing · " + (links.length - out) + " incoming  ↕";
  for (const e of links) {
    const from = e.source === n.id,
      next = byId.get(from ? e.target : e.source);
    const b = document.createElement("button");
    b.textContent = (from ? "→ " : "← ") + e.label + " · " + (displayed.get(next.id).title || next.id);
    b.style.color = next.color;
    b.onclick = () => choose(next);
    const row = document.createElement("div");
    row.append(b);
    for (const proof of e.visibleProofs) {
      const p = document.createElement("p");
      p.textContent = [proof.kind, proof.field, proof.locator].join(" · ");
      source(p, proof.locator);
      if (proof.quote) p.append("\n" + proof.quote + (proof.truncated ? " …" : ""));
      row.append(p);
    }
    if (edge === e) list.prepend(row);
    else list.append(row);
  }
  if (!links.length) list.textContent = "No connections for this filter.";
  list.scrollTop = 0;
}
cy.on("tap", "node", (evt) => choose(byId.get(evt.target.data("original")), false));
cy.on("tap", "edge", (evt) => {
  const e = graph.edges[evt.target.data("index")];
  choose(byId.get(e.source), false, e);
});
cy.on("tap", (evt) => {
  if (evt.target === cy) choose(null);
});
$("#toggle").onclick = () => {
  list.hidden = !list.hidden;
  $("#toggle").setAttribute("aria-expanded", String(!list.hidden));
};
$("#groupBy").onchange = () => {
  arrange();
  refreshGroups();
};
$("#close").onclick = () => choose(null);
function refreshGroups() {
  const counts = new Map();
  const placement = new Map();
  displayed.clear();
  for (const [id, rows] of eligible) {
    const active = rows.filter((row) => groupBoxes.get(groupKey(row)).checked);
    if (active.length) {
      placement.set(id, groupKey(active[0]));
      displayed.set(id, projectNode(payload.nodes[id], active));
    }
    for (const key of new Set(rows.map(groupKey))) {
      counts.set(key, (counts.get(key) || 0) + 1);
    }
  }
  const enabled = [];
  for (const [name, box] of groupBoxes) {
    const count = counts.get(name) || 0;
    box.parentElement.querySelector("span").textContent = count;
    box.disabled = !count;
    if (box.checked) enabled.push(name);
  }
  $("#groupName").textContent =
    enabled.length === groups.size
      ? "All groups"
      : enabled.length === 1
        ? enabled[0]
        : enabled.length + " groups";
  visible = new Set(placement.keys());
  for (const edge of graph.edges) {
    edge.visibleProofs = projectProofs(edge);
    if (edge.relation === "closes") {
      edge.label = displayed.get(edge.source)?.state === "merged" ? "closes" : "would close";
    }
  }
  if ($("#hideUnused").checked) {
    visible = new Set(graph.edges.filter(matches).flatMap((e) => [e.source, e.target]));
  }
  cy.batch(() => {
    for (const n of graph.nodes) {
      const node = cy.$id(n.cyid).toggleClass("filtered", !visible.has(n.id));
      const key = placement.get(n.id);
      if (key && n.memberships.length > 1) {
        const label = (displayed.get(n.id).title || n.id).split("/").filter(Boolean).pop() || n.id;
        node.data("label", label.slice(0, 40));
      }
      if (key && n.cluster !== key) {
        const { x, y, color } = n.positions.get(key);
        n.color = color;
        n.cluster = key;
        node.data("color", color).position({ x, y });
      }
    }
    for (const e of graph.edges) {
      const edge = cy.$id(e.cyid).toggleClass("filtered", !matches(e));
      if (e.relation === "closes") edge.data("label", e.label);
    }
  });
  showGaps();
  $("#restore").hidden = visible.size > 0;
  for (const b of document.querySelectorAll("[data-rel]"))
    b.setAttribute("aria-pressed", String(b.dataset.rel === filter));
  $("#stats").textContent =
    visible.size + " nodes · " + graph.edges.filter(matches).length + " connections";
  choose(null);
  fit();
}
function fit() {
  if (visible.size) cy.fit(cy.elements(":visible"), 28);
  labels();
}
$("#hideUnused").onchange = refreshGroups;
$("#restore").onclick = () => {
  $("#hideUnused").checked = false;
  filter = "";
  current = defaults;
  eligible = new Map(graph.nodes.map((n) => [n.id, n.memberships]));
  $("#filters").classList.remove("active");
  $("#filters").textContent = "Filters";
  selectGroups(true);
};
$("#reset").onclick = () => {
  choose(null);
  fit();
};
function zoom(factor) {
  cy.zoom({ level: cy.zoom() * factor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } });
}
$("#plus").onclick = () => zoom(1.5);
$("#minus").onclick = () => zoom(1 / 1.5);
input.oninput = () => {
  const results = $("#results");
  results.replaceChildren();
  if (!input.value) return;
  for (const n of graph.nodes
    .filter((n) => {
      if (!visible.has(n.id)) return false;
      const node = displayed.get(n.id);
      return [n.id, node.url, node.title, ...(node.memberships || []).map((r) => r.path)]
        .join(" ").toLowerCase().includes(input.value.toLowerCase());
    })
    .slice(0, 30)) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = displayed.get(n.id).title || n.id;
    b.style.color = n.color;
    b.onclick = () => {
      input.blur();
      choose(n);
    };
    results.append(b);
  }
  if (!results.children.length) results.textContent = "No nodes found";
};
$("form").onsubmit = (e) => {
  e.preventDefault();
  $("#results button")?.click();
};
$("#download").onclick = () => {
  const snapshot = JSON.parse(raw);
  snapshot.nodes = Object.fromEntries([...visible].map((id) => [id, displayed.get(id)]));
  snapshot.gaps = (snapshot.gaps || []).filter(visibleGap);
  snapshot.edges = snapshot.edges.flatMap((edge, i) => {
    const shown = graph.edges[i];
    return matches(shown) ? [{ ...edge, proofs: shown.visibleProofs, label: shown.label }] : [];
  });
  if (snapshot.hops) snapshot.hops = snapshot.hops.filter((_, i) => matches(graph.edges[i]));
  if (!visible.has(snapshot.center)) snapshot.center = null;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(snapshot)], { type: "application/json" }));
  a.download = "graph.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};

document.addEventListener("keydown", (e) => {
  if (modal.open) return;
  if (e.key === "Escape" && menu.open) {
    menu.open = false;
    menu.querySelector("summary").focus();
    return;
  }
  if (e.key === "/" && document.activeElement !== input) {
    e.preventDefault();
    input.focus();
  }
  if (e.key === "Escape") {
    input.blur();
    choose(null);
  }
});

let initial = byId.get(payload.center);
if (location.hash) {
  try {
    initial = byId.get(decodeURIComponent(location.hash.slice(1)));
  } catch {
    /* Ignore malformed deep links. */
  }
}
refreshGroups();
if (initial) choose(initial, false);
