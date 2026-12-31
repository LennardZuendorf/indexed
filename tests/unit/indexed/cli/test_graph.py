"""The graph viewer uses the selected collections and opens offline."""

import webbrowser

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.unit.indexed.core.trail_fixtures import World, issue

pytestmark = pytest.mark.unit


def test_graph_open_uses_selected_stores(tmp_path, monkeypatch, home):
    world = World(tmp_path, monkeypatch)
    monkeypatch.chdir(world.repo)
    world.store = home / ".indexed/data/collections"
    world.store.mkdir(parents=True)
    world.collection("docs", [issue(1, body="see #2"), issue(2)])
    world.collection("outside", [issue(99)])
    (world.repo / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["docs"]\n'
    )
    launches = []
    monkeypatch.setattr(webbrowser, "open", launches.append)
    result = CliRunner().invoke(app, ["graph", "open"])
    assert result.exit_code == 0, result.output
    page = world.repo / ".indexed/graph.html"
    assert launches == [page.as_uri()]
    text = page.read_text()
    assert "Issue 1" in text and "Issue 2" in text and "Issue 99" not in text
    assert "indexed.overview/1" in text
    result = CliRunner().invoke(
        app, ["graph", "open", "--no-open", "--html", "out.html"]
    )
    assert result.exit_code == 0, result.output
    assert launches == [page.as_uri()]
    assert (world.repo / "out.html").read_text() == text


@pytest.mark.parametrize(
    "args",
    [
        ["index", "links"],
        ["index", "links", "--collection", "app"],
        ["index", "links", "--file", "src/a.py"],
        ["index", "links", "o/r#1", "--collection", "app", "--file", "src/a.py"],
        ["index", "links", "o/r#1", "--limit", "101"],
        ["graph", "export", "--limit", "0"],
        ["graph", "export", "--limit", "3001"],
    ],
)
def test_bad_request_is_a_json_error(home, tmp_path, monkeypatch, args):
    import json

    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, [*args, "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
