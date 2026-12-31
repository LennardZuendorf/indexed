"""One offline HTML page that draws a link graph.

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


def edge_label(nodes: dict[str, Any], edge: dict[str, Any]) -> str:
    """The relation as shown: an unmerged pull request only *would* close."""
    if edge["relation"] != "closes":
        return edge["relation"]
    return "closes" if nodes[edge["from"]]["state"] == "merged" else "would close"


def render_html(payload: dict[str, Any]) -> str:
    """Return an offline overview, links or trail page."""
    schema = payload.get("schema")
    data: dict[str, Any]
    if schema in ("indexed.links/1", "indexed.overview/1"):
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
    assets = files("indexed.core") / "assets"
    app = (assets / "viewer.js").read_text(encoding="utf-8")
    for font in ("geist", "geist-mono"):
        encoded = base64.b64encode((assets / f"{font}.woff2").read_bytes()).decode()
        license_text = (assets / f"{font}-LICENSE").read_text(encoding="utf-8")
        app = app.replace(f"@{font}@", encoded) + f"\n/*{license_text}*/"
    page = (assets / "viewer.html").read_text(encoding="utf-8")
    allowed = " ".join(f"'sha256-{_digest(script)}'" for script in (library, app))
    parts = {
        # Nothing may load: only these two scripts run, whatever the data says.
        "csp": "default-src 'none'; style-src 'unsafe-inline'; "
        f"worker-src blob:; img-src data: blob:; script-src {allowed}",
        "style": (assets / "viewer.css").read_text(encoding="utf-8"),
        "library": library,
        "data": _escape(data),
        "app": app,
    }
    # One pass, so a marker inside the data is never filled in.
    return re.sub(r"@(csp|style|library|data|app)@", lambda m: parts[m[1]], page)


def _digest(script: str) -> str:
    return base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()


def _escape(data: dict[str, Any]) -> str:
    """JSON that cannot close its script element or open a comment."""
    text = json.dumps(data, ensure_ascii=True)
    for char in "<>&":
        text = text.replace(char, f"\\u{ord(char):04x}")
    return text


__all__ = ["edge_label", "render_html"]
