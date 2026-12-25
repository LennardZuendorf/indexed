"""Gaps name commands that run, and no collection vanishes silently."""

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from loguru import logger
from typer.main import get_command

from indexed.cli import composition
from indexed.cli.app import app
from indexed.core import engine
from tests.unit.indexed.core.trail_fixtures import World, issue


def parses(command: str) -> click.Context:
    """Parse ``command`` against the real app without running it."""
    program, *args = shlex.split(command)
    assert program == "indexed"
    node: Any = get_command(app)
    context = node.make_context(program, args)
    while hasattr(node, "resolve_command"):
        rest = [*getattr(context, "_protected_args", []), *context.args]
        name, node, rest = node.resolve_command(context, rest)
        context = node.make_context(name, rest, parent=context)
    return context


def commands(detail: str) -> list[str]:
    return re.findall(r"`(indexed [^`]+)`", detail)


def details(world: World, *names: str, workspace: Path | None = None) -> dict:
    with engine.open_link_stores(
        names, str(world.store), workspace or world.repo
    ) as scope:
        return {g["collection"]: g["detail"] for g in scope.problem_gaps()}


@pytest.mark.parametrize(
    ("reader", "expected"),
    [
        (
            {
                "type": "localFiles",
                "basePath": "/a b/docs",
                "includePatterns": ["\\.md$"],
                "excludePatterns": ["secret"],
                "respectGitignore": False,
            },
            {"path": "/a b/docs", "include": ["\\.md$"], "exclude": ["secret"]},
        ),
        (
            {
                "type": "jiraCloud",
                "baseUrl": "https://a.atlassian.net",
                "query": "project = 'A B'",
            },
            {"url": "https://a.atlassian.net", "jql": "project = 'A B'"},
        ),
        (
            {
                "type": "confluence",
                "baseUrl": "https://wiki.x",
                "query": "space=A",
                "readAllComments": True,
            },
            {"url": "https://wiki.x", "cql": "space=A", "read_all_comments": True},
        ),
        (
            {"type": "outline", "baseUrl": "https://o.x", "collectionIds": ["c1"]},
            {"url": "https://o.x", "collection_id": ["c1"]},
        ),
        (
            {"type": "notion", "pageIds": ["p1"], "excludeIds": ["p2"]},
            {"page_id": ["p1"], "exclude_id": ["p2"]},
        ),
        (
            {
                "type": "github",
                "host": "git.x",
                "repos": ["o/r", "o/s"],
                "includePullRequests": True,
                "state": "open",
                "labels": ["a b"],
            },
            {
                "host": "git.x",
                "repo": ["o/r", "o/s"],
                "include_pull_requests": True,
                "state": "open",
                "label": ["a b"],
            },
        ),
    ],
)
def test_rebuild_command_parses_against_the_app(world: World, reader, expected):
    world.collection("old", [])
    (world.store / "old" / "storage" / "links_meta.json").unlink()
    (world.store / "old" / "manifest.json").write_text(json.dumps({"reader": reader}))

    (command,) = commands(details(world, "old")["old"])
    params = parses(command).params

    assert params["collection"] == "old"
    for name, value in expected.items():
        found = params[name]
        assert (list(found) if isinstance(value, list) else found) == value


def test_managed_code_is_removed_and_created_again(world: World):
    world.commit("add", {"src/a.py": "one\n"})
    world.code(source="src", reader={"type": "localFiles"})
    for meta in (world.store / "code").rglob("links_meta.json"):
        meta.unlink()

    remove, create = commands(details(world, "code")["code"])

    assert parses(remove).params["collection"] == "code"
    params = parses(create).params
    assert params["checkout_index"] is True
    assert params["path"] == str(world.repo / "src")


def test_a_workspace_store_is_named_with_local(tmp_path: Path, world: World):
    world.store = world.repo / ".indexed" / "data" / "collections"
    world.store.mkdir(parents=True)
    world.collection("old", [])
    (world.store / "old" / "storage" / "links_meta.json").unlink()
    reader = {"type": "localFiles", "basePath": "/d"}
    (world.store / "old" / "manifest.json").write_text(json.dumps({"reader": reader}))

    (command,) = commands(details(world, "old")["old"])

    assert parses(command).params["local"] is True


@pytest.mark.parametrize("local", [True, False])
def test_the_update_of_a_stale_index_names_its_store(world: World, local: bool):
    if local:
        world.store = world.repo / ".indexed" / "data" / "collections"
        world.store.mkdir(parents=True)
    world.commit("add", {"a.py": "one\n"})
    world.code()
    (world.repo / "a.py").write_text("edited\n")

    (command,) = commands(details(world, "code")["code"])

    params = parses(command)
    assert params.params["collection"] == "code"
    assert ("--local" in command) is local


@pytest.mark.parametrize("reader", [{}, {"type": "localFiles", "basePath": "a`b"}])
def test_an_unusable_manifest_points_to_inspect(world: World, reader):
    world.collection("old", [])
    (world.store / "old" / "storage" / "links_meta.json").unlink()
    (world.store / "old" / "manifest.json").write_text(json.dumps({"reader": reader}))

    (command,) = commands(details(world, "old")["old"])

    assert parses(command).info_name == "inspect"


def test_history_disabled_names_its_commands(world: World, monkeypatch):
    world.commit("add", {"a.py": "one\n"})
    world.code()
    world.history(False, monkeypatch)

    (gap,) = world.trail(names=("code",))["gaps"]
    enable, update = commands(gap["detail"])

    assert parses(enable).params["key"] == "developer.history"
    assert parses(update).params["collection"] == "code"


def test_not_managed_names_its_command(world: World):
    world.commit("add", {"a.py": "one\n"})
    world.collection("gh", [issue(1)])

    (gap,) = world.trail(names=("gh",), collection="gh")["gaps"]
    (command,) = commands(gap["detail"])

    assert parses(command).params["checkout_index"] is True


@pytest.mark.parametrize("damage", ["{", "[]"])
def test_a_corrupt_manifest_is_unavailable(world: World, damage: str):
    world.collection("good", [issue(1)])
    world.collection("bad", [issue(2)])
    (world.store / "bad" / "manifest.json").write_text(damage)
    context = SimpleNamespace(selection=None, collections_path=world.store)

    names = composition.link_scope_names(context)

    assert set(names) == {"good", "bad"}
    with engine.open_link_stores(names, str(world.store), world.repo) as scope:
        assert scope.problems == {"bad": "unavailable"}


def test_an_unreadable_collection_is_logged(world: World, monkeypatch):
    world.collection("odd", [issue(1)])

    def broken(*args):
        raise TypeError("odd shape")

    monkeypatch.setattr("indexed.core.link_scope.lease_checkout", broken)
    messages: list[str] = []
    sink = logger.add(messages.append, level="WARNING")
    try:
        with engine.open_link_stores(("odd",), str(world.store), world.repo) as scope:
            assert scope.problems == {"odd": "unavailable"}
    finally:
        logger.remove(sink)

    assert any("odd" in m and "TypeError" in m for m in messages)
