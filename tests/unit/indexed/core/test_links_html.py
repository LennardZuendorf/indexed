"""The self-contained graph page: offline, inert data, bundled library."""

import hashlib
import json
import re
from importlib.resources import files

import pytest

from indexed.core import engine

pytestmark = pytest.mark.unit

HOSTILE = "</script><script>alert(1)</script><!-- <img src=x onerror=alert(2)> &"


def node(node_id: str, title: str | None = None, status: str = "resolved") -> dict:
    return {
        "id": node_id,
        "kind": node_id.partition("|")[0],
        "title": title,
        "url": None,
        "state": "unknown",
        "updated_at": None,
        "status": status,
    }


def proof(quote: str) -> dict:
    return {
        "kind": "text",
        "field": "body",
        "locator": "https://github.com/o/r/issues/1",
        "quote": quote,
        "truncated": False,
    }


def links_payload(title: str = "Issue") -> dict:
    a, b = "item|github.com/o/r|1", "item|github.com/o/r|2"
    return {
        "schema": "indexed.links/1",
        "center": a,
        "nodes": {a: node(a, title), b: node(b, status="unresolved")},
        "truncated": False,
        "edges": [
            {"from": a, "relation": "mentions", "to": b, "proofs": [proof(title)]},
            {"from": a, "relation": "closes", "to": b, "proofs": []},
        ],
        "gaps": [],
    }


def embedded(page: str) -> dict:
    (data,) = re.findall(
        r'<script id="data" type="application/json">(.*?)</script>', page, re.S
    )
    return json.loads(data)


def markup(page: str) -> str:
    """The page without its script bodies, where a loading attribute would sit."""
    return re.sub(
        r"(<script\b[^>]*>).*?</script\b[^>]*>", r"\1</script>", page, flags=re.S | re.I
    )


def test_html_has_no_remote_url():
    page = engine.render_html(links_payload())

    assert page.startswith("<!DOCTYPE html>")
    shell = markup(page)
    assert not re.search(r"https?:|//cdn|\ssrc=|<link\b|@import|url\(", shell)
    assert "default-src 'none'" in shell
    assert "cytoscape" in page and len(page) > 100_000


def test_script_in_title_is_inert():
    page = engine.render_html(links_payload(HOSTILE))

    assert "alert(1)</script>" not in page and "<img" not in markup(page)
    assert page.count("</script>") == 3
    data = embedded(page)
    assert data["nodes"]["item|github.com/o/r|1"]["title"] == HOSTILE
    assert data["edges"][0]["proofs"][0]["quote"] == HOSTILE


def test_parallel_edges_are_drawn_separately():
    assert [
        e["relation"] for e in embedded(engine.render_html(links_payload()))["edges"]
    ] == [
        "mentions",
        "closes",
    ]


@pytest.mark.parametrize(
    "state,label",
    [("open", "would close"), ("closed", "would close"), ("merged", "closes")],
)
def test_unmerged_closes_is_labelled_would_close(state: str, label: str):
    payload = links_payload()
    payload["nodes"]["item|github.com/o/r|1"]["state"] = state

    closes = embedded(engine.render_html(payload))["edges"][1]

    assert (closes["relation"], closes["label"]) == ("closes", label)
    assert "label" not in payload["edges"][1]


def test_renders_a_trail_payload():
    origin, commit = "file|local|/r/a.py", "commit||" + "a" * 40
    payload = {
        "schema": "indexed.trail/1",
        "start": {
            "collection": "code",
            "path": "a.py",
            "line_start": 3,
            "line_end": 3,
            "head": "b" * 40,
        },
        "nodes": {origin: node(origin, "a.py"), commit: node(commit, "fix")},
        "hops": [
            {
                "from": origin,
                "relation": "last_changed",
                "to": commit,
                "proofs": [proof("x = 1")],
                "lines": [[3, 3]],
            }
        ],
        "gaps": [
            {
                "at": commit,
                "code": "no_pr_recorded",
                "detail": "none",
                "collection": None,
            }
        ],
        "omitted": 0,
    }

    data = embedded(engine.render_html(payload))

    assert data["center"] == origin
    assert [(e["from"], e["to"]) for e in data["edges"]] == [(origin, commit)]
    assert data["gaps"] == payload["gaps"]


def test_other_payloads_are_refused():
    with pytest.raises(ValueError, match="schema"):
        engine.render_html({"error": "x"})


def test_bundled_library_and_its_licence_are_the_recorded_ones():
    assets = files("indexed.core") / "assets"
    record = (assets / "cytoscape.VERSION").read_text(encoding="utf-8")
    library = (assets / "cytoscape.min.js").read_bytes()

    assert hashlib.sha256(library).hexdigest() in record
    assert "Permission is hereby granted" in (assets / "cytoscape.LICENSE").read_text(
        encoding="utf-8"
    )


def test_overview_exposes_collection_and_type_filters_without_interpolating_names():
    data = links_payload(HOSTILE * 120)
    data.update(schema="indexed.overview/1", center=None, truncated=True)
    item = next(iter(data["nodes"].values()))
    item["memberships"] = [
        {"collection": HOSTILE, "type": "github", "path": "", "group": "item"},
        {"collection": "team", "type": "jiraCloud", "path": "", "group": "item"},
    ]
    page = engine.render_html(data)
    shell = markup(page)
    assert "<img" not in shell
    assert page.count("</script>") == 3
    assert 'id="names"' in shell and 'id="types"' in shell
    assert 'id="groupBy"' in shell
    snapshot = embedded(page)
    assert snapshot["nodes"] == data["nodes"]
    assert snapshot["truncated"]
    assert snapshot["edges"][0]["proofs"] == data["edges"][0]["proofs"]


def test_gap_summary_preserves_every_source_gap_in_export():
    payload = links_payload()
    payload.update(schema="indexed.overview/1", center=None)
    for i in range(300):
        key = f"file|local|/src/m{i}.py"
        payload["nodes"][key] = node(key)
        payload["gaps"].append(
            {
                "at": key,
                "code": "unresolved_target",
                "detail": "imports target is unresolved",
                "collection": None,
            }
        )
    page = engine.render_html(payload)
    assert embedded(page)["gaps"] == payload["gaps"]
    assert 'id="nodeGaps"' in markup(page)


def test_filtered_snapshot_only_embeds_selected_membership():
    from indexed.core.link_scope import LinkScope
    from indexed.protocols.graph import GraphFilters
    from tests.unit.indexed.core.test_graph_filters import A, B, store

    scope = LinkScope(
        {
            "wide": store({A: "src/a.py", B: "src/b.py"}, [(A, B)]),
            "narrow": store({A: "a.py", B: "b.py"}),
        },
        {},
        {},
    )
    for filters in (
        GraphFilters(collections=["narrow"]),
        GraphFilters(groups=["Root"]),
        GraphFilters(include=["a.py", "b.py"]),
        GraphFilters(path_regex="^[ab]"),
    ):
        data = embedded(engine.render_html(scope.overview(filters=filters)))
        assert data["edges"] == []
        assert data["nodes"][A]["title"] == "a.py"
        assert data["nodes"][A]["collections"] == {"narrow": ""}
        assert [row["path"] for row in data["nodes"][A]["memberships"]] == ["a.py"]
        assert "wide" not in str(data)
    filters = GraphFilters(collections=["narrow"], exclude=["src"])
    assert scope.overview(filters=filters)["nodes"] == {}
