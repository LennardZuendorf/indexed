"""`links`: the bounded neighbourhood of a node, from core, CLI and MCP."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from indexed.cli import composition
from indexed.cli.app import app
from indexed.core import engine
from indexed.mcp import links as mcp_links
from indexed.mcp.server import mcp
from tests.unit.indexed.core.trail_fixtures import World, issue, item, pull, ticket

pytestmark = pytest.mark.unit

SHA = "a" * 40
COMMIT = f"commit||{SHA}"


def query(world: World, node: str, *names: str, **options) -> dict:
    with engine.open_link_stores(
        names or ("gh",), str(world.store), world.repo
    ) as scope:
        return engine.neighbourhood(node, scope=scope, **options)


def edges(payload: dict) -> set[tuple[str, str, str]]:
    return {(e["from"], e["relation"], e["to"]) for e in payload["edges"]}


def test_incoming_and_outgoing_edges_returned(world: World):
    world.collection("gh", [pull(5, closes=(("o/r", 1),)), issue(1, body="#2")])

    result = query(world, item(1))

    assert result["schema"] == "indexed.links/1" and result["center"] == item(1)
    assert edges(result) == {
        (item(5), "closes", item(1)),
        (item(1), "mentions", item(2)),
    }
    assert set(result["nodes"]) == {item(1), item(2), item(5)}
    assert result["nodes"][item(2)]["status"] == "unresolved"
    assert all(e["proofs"] for e in result["edges"])
    assert result["truncated"] is False and result["gaps"] == []


def test_relations_filter(world: World):
    world.collection("gh", [pull(5, closes=(("o/r", 1),)), issue(1, body="#2")])

    result = query(world, item(1), relations={"closes"})

    assert edges(result) == {(item(5), "closes", item(1))}
    with pytest.raises(ValueError, match="relation"):
        query(world, item(1), relations={"would_close"})


def test_returned_node_id_is_valid_input(world: World):
    world.collection(
        "gh",
        [
            pull(5, merge=SHA, files=("a b|c.py",), closes=(("o/r", 1),)),
            issue(1, body="ABC-1 https://example.com/x%20y?q=1 #9"),
            ticket("j.example", "ABC-1"),
        ],
    )
    first = query(world, item(1), depth=3)

    for node_id, node in first["nodes"].items():
        assert node["id"] == node_id
        assert engine.parse_node_input(node_id) == node_id
        again = query(world, node_id)
        assert again["center"] == node_id and again["edges"]


@pytest.mark.parametrize("key", ["ticket||ABC-1", "ticket|j.example|ABC-1"])
def test_ticket_wildcard_applies_to_the_start(world: World, key: str):
    world.collection("gh", [issue(1, body="ABC-1"), ticket("j.example", "ABC-1")])

    result = query(world, key)

    assert result["center"] == "ticket|j.example|ABC-1"
    assert edges(result) == {(item(1), "mentions", "ticket|j.example|ABC-1")}


def test_bare_ticket_start_reaches_unindexed_spellings(world: World):
    url = "https://x.atlassian.net/browse/ABC-1"
    world.collection("gh", [issue(1, body="ABC-1"), issue(2, body=url)])

    result = query(world, "ticket||ABC-1")

    assert {e["from"] for e in result["edges"]} == {item(1), item(2)}


def test_ticket_on_two_trackers_is_ambiguous_and_not_joined(world: World):
    world.collection(
        "gh",
        [
            issue(1, body="ABC-1"),
            ticket("a.example", "ABC-1"),
            ticket("b.example", "ABC-1"),
        ],
    )

    result = query(world, "ticket||ABC-1", depth=3)

    assert result["nodes"]["ticket||ABC-1"]["status"] == "ambiguous"
    assert edges(result) == {(item(1), "mentions", "ticket||ABC-1")}
    (gap,) = result["gaps"]
    assert gap["code"] == "ambiguous_target"
    assert "ticket|a.example|ABC-1" in gap["detail"]


def test_depth_and_limit_mark_truncated(world: World):
    world.collection(
        "gh", [issue(1, body="#2"), issue(2, body="#3"), issue(3, body="#4 #5")]
    )

    shallow = query(world, item(1))
    deeper = query(world, item(1), depth=2)
    whole = query(world, item(1), depth=3)
    limited = query(world, item(3), limit=2)

    assert set(shallow["nodes"]) == {item(1), item(2)} and shallow["truncated"]
    assert item(3) in deeper["nodes"] and deeper["truncated"]
    assert item(5) in whole["nodes"] and not whole["truncated"]
    assert len(limited["nodes"]) == 2 and limited["truncated"]
    assert all({e["from"], e["to"]} <= set(limited["nodes"]) for e in limited["edges"])
    assert "truncated" in [g["code"] for g in limited["gaps"]]
    for bad in ({"depth": 0}, {"depth": 4}, {"limit": 0}):
        with pytest.raises(ValueError):
            query(world, item(1), **bad)


def test_limit_keeps_the_telling_relations(world: World):
    files = tuple(f"f{n}.py" for n in range(150))
    world.collection(
        "gh",
        [
            pull(5, merge=SHA, commits=("b" * 40,), files=files, closes=(("o/r", 1),)),
            issue(2, body="#5"),
        ],
    )

    result = query(world, item(5))

    kept = [e["relation"] for e in result["edges"]]
    assert kept[:4] == ["closes", "merged_as", "mentions", "contains_commit"]
    assert (item(2), "mentions", item(5)) in edges(result)
    assert len(result["nodes"]) == 100 and result["truncated"]
    (gap,) = result["gaps"]
    assert gap["code"] == "truncated" and "--relation" in gap["detail"]


def test_commit_start_says_why_it_is_unresolved(world: World):
    world.collection("gh", [pull(5, merge=SHA)])

    (gap,) = query(world, COMMIT)["gaps"]

    assert gap["code"] == "unresolved_target"
    assert "commit" in gap["detail"] and "pull request" in gap["detail"]


def test_cycle_terminates(world: World):
    world.collection("gh", [issue(1, body="#2"), issue(2, body="#1")])

    result = query(world, item(1), depth=3)

    assert len(result["edges"]) == 2 and not result["truncated"]


def test_parallel_edges_kept(world: World):
    world.collection("gh", [pull(5, merge=SHA, commits=(SHA,))])

    result = query(world, item(5))

    assert edges(result) == {
        (item(5), "merged_as", COMMIT),
        (item(5), "contains_commit", COMMIT),
    }
    assert result["nodes"][COMMIT]["status"] == "unresolved"


def test_no_walk_through_unresolved(world: World):
    world.collection("gh", [issue(1, body="#9"), issue(2, body="#9 UTF-8")])

    through = query(world, item(1), depth=3)
    start = query(world, item(9), depth=3)

    assert set(through["nodes"]) == {item(1), item(9)}
    # The other edge of #9 exists, so the answer does not claim to be all of it.
    assert through["truncated"] is False
    assert {e["from"] for e in start["edges"]} == {item(1), item(2)}
    assert "unresolved_target" in [g["code"] for g in start["gaps"]]


def test_out_of_scope_looks_unindexed(world: World):
    world.collection("gh", [issue(1, body="#2")])
    world.collection("other", [issue(2, body="#1")])

    result = query(world, item(1), depth=3)

    assert result["nodes"][item(2)] == {
        "id": item(2),
        "kind": "item",
        "title": None,
        "url": None,
        "state": "unknown",
        "updated_at": None,
        "status": "unresolved",
    }
    assert len(result["edges"]) == 1


def test_cut_lists_and_unread_collections_are_gaps(world: World):
    world.collection("gh", [pull(5, merge=SHA, capped=("files",))])

    pr = query(world, item(5), "gh", "missing")
    commit = query(world, "file|github.com/o/r|a.py")

    assert [g["code"] for g in pr["gaps"]] == ["unavailable", "truncated"]
    assert "truncated" in [g["code"] for g in commit["gaps"]]


def context(monkeypatch, world: World, *names: str) -> None:
    value = SimpleNamespace(
        selection=SimpleNamespace(scope=names),
        collections_path=world.store,
        workspace=world.repo,
    )
    monkeypatch.setattr(
        composition, "resolve_collections_context", lambda **kwargs: value
    )


def cli(*args: str):
    return CliRunner().invoke(app, ["--simple-output", "index", "links", *args])


def test_cli_says_closes_for_a_merged_pull_request(world: World, monkeypatch):
    world.collection("gh", [pull(5, merge=SHA, closes=(("o/r", 1),))])
    context(monkeypatch, world, "gh")

    result = cli(item(1))

    assert "--closes-->" in result.stdout and "would close" not in result.stdout


def test_cli_json_text_and_html(world: World, monkeypatch, tmp_path):
    world.collection("gh", [pull(5, closes=(("o/r", 1),)), issue(1)])
    context(monkeypatch, world, "gh")
    target = tmp_path / "graph.html"

    result = cli("o/r#1", "--json", "--html", str(target), "--relation", "closes")
    text = cli("https://github.com/o/r/issues/1")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert edges(payload) == {(item(5), "closes", item(1))}
    assert target.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert text.exit_code == 0 and "--would close-->" in text.stdout
    assert item(5) in text.stdout


@pytest.mark.parametrize(
    "args", [["nonsense"], ["o/r#1", "--depth", "9"], ["o/r#1", "--relation", "x"]]
)
def test_cli_input_errors(world: World, monkeypatch, args: list[str]):
    context(monkeypatch, world, "gh")
    result = cli(*args, "--json")
    assert result.exit_code != 0
    assert "error" in json.loads(result.stdout)


def test_cli_text_neutralises_untrusted_titles(world: World, monkeypatch):
    hostile = issue(1, body="#2")
    hostile["links"]["node"]["title"] = "[red]x[/red]\x1b[2J"
    world.collection("gh", [hostile])
    context(monkeypatch, world, "gh")

    result = cli(item(1))

    assert "[red]x[/red]" in result.stdout and "\x1b" not in result.stdout


def test_mcp_links_uses_request_scope(world: World, monkeypatch):
    world.collection("gh", [issue(1, body="#2")])
    world.collection("other", [issue(2, body="#1")])
    request = SimpleNamespace(
        selection=SimpleNamespace(scope=("gh",), path=world.repo / "indexed.toml"),
        collections_path=world.store,
        workspace=world.repo,
    )
    resolve = AsyncMock(return_value=request)
    monkeypatch.setattr(mcp_links, "resolve_request_scope", resolve)
    tool = asyncio.run(mcp.get_tool("links"))

    result = asyncio.run(tool.fn("o/r#1", workspace="/w"))

    assert resolve.await_args.kwargs == {"workspace": "/w"}
    assert edges(result) == {(item(1), "mentions", item(2))}
    assert "Not a node" in asyncio.run(tool.fn("nonsense"))["error"]
    monkeypatch.setattr(mcp_links.engine, "query_links", lambda *a, **k: 1 / 0)
    assert asyncio.run(tool.fn("o/r#1"))["error"] == "Links unavailable"


@pytest.mark.parametrize(("seed", "direction"), [(1, "out"), (2, "in")])
def test_walk_only_uses_matching_contributions(world: World, seed, direction):
    from indexed.protocols.graph import GraphFilters

    world.collection("hidden", [issue(1, body="hidden #2"), issue(2)])
    world.collection("selected", [issue(1), issue(2)])
    result = query(
        world,
        item(seed),
        "hidden",
        "selected",
        filters=GraphFilters(collections=["selected"]),
        direction=direction,
    )
    assert result["edges"] == [] and not result["truncated"]
    assert list(result["nodes"]) == [item(seed)]
    assert "hidden" not in str(result)
