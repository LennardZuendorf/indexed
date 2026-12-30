"""Store opening, resolution across stores and node input."""

from pathlib import Path

import pytest

from indexed.cli import links_wiring
from indexed.core import engine
from tests.unit.indexed.core.trail_fixtures import World, issue, item, pull, ticket


def opened(world: World, *names: str):
    return engine.open_link_stores(names, str(world.store), world.repo)


def test_managed_collection_reads_generation(world: World):
    world.commit("add", {"a.py": "one\n"})
    world.code(documents=[issue(1)])

    with opened(world, "code") as scope:
        directory, context = scope.code["code"]

        assert context.generation in str(directory)
        assert not (world.store / "code" / "storage").exists()
        assert scope.stores["code"].node(item(1)) is not None
        assert scope.problems == {}


def test_problems_are_per_collection(world: World):
    world.commit("add", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [issue(1)])
    (world.store / "old").mkdir()
    (world.store / "old" / "manifest.json").write_text("{}")
    (world.repo / "a.py").write_text("edited\n")

    with opened(world, "code", "gh", "old", "missing", "../bad") as scope:
        assert scope.problems == {
            "code": "index_behind_checkout",
            "old": "links_not_built",
            "missing": "unavailable",
            "../bad": "unavailable",
        }
        assert list(scope.stores) == ["gh"] and scope.code == {}


@pytest.mark.parametrize("bindings", ["{}", '{"source": ".", "bindings": 1}', "[]"])
def test_malformed_bindings_are_unavailable(world: World, bindings: str):
    world.commit("add", {"a.py": "one\n"})
    world.code()
    (world.store / "code" / ".checkout-index" / "bindings.json").write_text(bindings)

    with opened(world, "code") as scope:
        assert scope.problems == {"code": "unavailable"}
    trail_for = links_wiring.make_trail_for(("code",), str(world.store), world.repo)
    assert trail_for((world.repo / "a.py").as_uri(), 1) is None


def test_edges_and_node_are_merged_over_stores(world: World):
    world.collection("one", [pull(5, merge="a" * 40), issue(1, body="#2")])
    world.collection("two", [pull(5, merge="a" * 40), issue(2)])

    with opened(world, "one", "two") as scope:
        found = scope.resolve("url||https://github.com/o/r/issues/1")
        (edge,) = scope.edges(
            frozenset({f"commit||{'a' * 40}"}), {"merged_as"}, incoming=True
        )

        assert (found.id, found.status) == (item(1), "resolved")
        assert edge["source"] == item(5) and len(edge["proofs"]) == 1
        assert "doc" not in edge["proofs"][0]


@pytest.mark.parametrize("split", [True, False], ids=["two-stores", "one-store"])
def test_shared_alias_never_merges_two_tickets(world: World, split: bool):
    mention = issue(7, body="see PROJ-1")
    one, two = ticket("a.net", "PROJ-1"), ticket("b.net", "PROJ-1")
    if split:
        world.collection("a", [one, mention])
        world.collection("b", [two])
        names = ("a", "b")
    else:
        world.collection("a", [one, two, mention])
        names = ("a",)

    with opened(world, *names) as scope:
        shared = scope.resolve("ticket||PROJ-1")
        own = scope.resolve("ticket|a.net|PROJ-1")

        assert shared.status == "ambiguous"
        assert shared.keys == {"ticket||PROJ-1"} and shared.node is None
        assert own.status == "resolved" and "ticket||PROJ-1" not in own.keys
        assert scope.edges(own.keys, {"mentions"}, incoming=True) == []


def test_one_tracker_takes_bare_mentions(world: World):
    world.collection("a", [ticket("a.net", "PROJ-1"), issue(7, body="see PROJ-1")])

    with opened(world, "a") as scope:
        own = scope.resolve("ticket|a.net|PROJ-1")

        (edge,) = scope.edges(own.keys, {"mentions"}, incoming=True)
        assert edge["source"] == item(7)


def test_bare_key_matches_a_ticket_without_that_alias(world: World):
    plain = ticket("a.net", "PROJ-1")
    plain["links"]["keys"] = []
    world.collection("a", [plain, ticket("a.net", "PROJ-11")])

    with opened(world, "a") as scope:
        found = scope.resolve("ticket||PROJ-1")

        assert (found.id, found.status) == ("ticket|a.net|PROJ-1", "resolved")


def test_read_messages_redacts_and_validates(world: World):
    from indexed.connectors.git_messages import read_messages

    sha = world.commit("subject\n\nby <a@b.io>", {"a.py": "x\n"})
    world.code()

    with opened(world, "code") as scope:
        context = scope.code["code"][1]

        assert read_messages(context, [sha]) == {sha: "subject\n\nby <[redacted]>"}
        assert read_messages(context, []) == {}
        with pytest.raises(ValueError):
            read_messages(context, ["--all"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("item|github.com/o/r|12", "item|github.com/o/r|12"),
        ("https://github.com/O/R/issues/12", "item|github.com/o/r|12"),
        ("o/r#12", "item|github.com/o/r|12"),
        (" PROJ-1 ", "ticket||PROJ-1"),
    ],
)
def test_parse_node_input(text: str, expected: str):
    assert engine.parse_node_input(text) == expected


@pytest.mark.parametrize("text", ["", "hello", "PROJ-1 and more", "a|b"])
def test_parse_node_input_rejects(text: str):
    with pytest.raises(ValueError):
        engine.parse_node_input(text)


def test_another_repository_checkout_is_skipped_silently(
    world: World, tmp_path: Path, monkeypatch
):
    world.commit("Add", {"a.py": "x = 0\n"})
    (tmp_path / "other").mkdir()
    other = World(tmp_path / "other", monkeypatch)
    other.commit("Add", {"b.py": "x = 1\n"})
    world.code("foreign", repo=other.repo)

    with opened(world, "foreign") as scope:
        assert scope.problem_gaps() == []
        assert not scope.code and not scope.stores


def test_overview_merges_recorded_links_and_preserves_isolates(world: World):
    mention = issue(7, body="see PROJ-1")
    world.collection("a", [mention, issue(8)])
    world.collection("b", [mention, ticket("a.net", "PROJ-1")])
    with opened(world, "a", "b", "missing") as scope:
        page = scope.overview()
        partial = scope.overview(limit=2)

    assert page["schema"] == "indexed.overview/1"
    assert not page["truncated"]
    assert page["gaps"][0]["collection"] == "missing"
    assert set(page["nodes"][item(7)]["collections"]) == {"a", "b"}
    assert item(8) in page["nodes"]
    (edge,) = page["edges"]
    assert edge["from"] == item(7)
    assert edge["to"] == "ticket|a.net|PROJ-1"
    assert len(edge["proofs"]) == 1
    assert partial["truncated"]
    assert set(partial["nodes"]) == {edge["from"], edge["to"]}
    assert partial["edges"] == [edge]
    assert 'id="hideUnused"' in engine.render_html(page)


def test_split_checkout_alias(world: World):
    from dataclasses import replace
    from indexed.core.link_scope import LinkScope
    from indexed.core.neighbourhood import neighbourhood
    from tests.unit.indexed.core.v2.test_links_store import file_doc

    world.commit("add", {"docs/index.md": "link", "code/a.py": "pass"})
    doc = file_doc("index.md", ("links", "../code/a.py"), root=world.repo / "docs")
    target = file_doc("a.py", root=world.repo / "code")
    world.code("docs", source="docs", documents=[doc])
    world.code("code", source="code", documents=[target])
    source = doc["links"]["node"]["id"]
    dest = target["links"]["node"]["id"]
    with opened(world, "docs") as scope:
        assert scope.file_gaps([source], {"links"})[0]["code"] == "unresolved_target"
    with opened(world, "docs", "code") as scope:
        (edge,) = scope.edges(frozenset({dest}), {"links"}, incoming=True)
        assert edge["source"] == source
        reverse = neighbourhood(dest, scope=scope, direction="in", relations={"links"})
        assert [e["from"] for e in reverse["edges"]] == [source]
        assert scope.file_gaps([source], {"links"}) == []
        assert scope.edges(frozenset({source}), {"links"}) == [edge]
        assert any(e["to"] == dest for e in scope.overview()["edges"])
        directory, context = scope.code["code"]
        for field in ("repository_id", "worktree_id", "head", "root"):
            other = replace(
                context, **{field: world.repo.parent if field == "root" else "other"}
            )
            isolated = LinkScope(
                scope.stores, {**scope.code, "code": (directory, other)}, {}
            )
            assert isolated.edges(frozenset({source}), {"links"}) == []
            assert (
                isolated.file_gaps([source], {"links"})[0]["code"]
                == "unresolved_target"
            )
        unverified = LinkScope(scope.stores, {}, {})
        assert unverified.edges(frozenset({source}), {"links"}) == []

    world.code("other", source="code", documents=[target])
    with opened(world, "docs", "code", "other") as ambiguous:
        assert ambiguous.edges(frozenset({source}), {"links"}) == []
        (problem,) = ambiguous.file_gaps([source], {"links"})
        assert problem["code"] == "ambiguous_target"
        assert "a.py" not in str(problem)
        assert ambiguous.file_gaps([source], {"imports"}) == []
