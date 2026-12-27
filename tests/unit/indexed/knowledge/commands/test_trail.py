"""`index trail` and the MCP `trail` tool: targets, scope and safe rendering."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastmcp.tools.function_tool import FunctionTool
from typer.testing import CliRunner

from indexed.cli import composition, trail_target
from indexed.cli.app import app
from indexed.config.errors import IndexedError
from indexed.core.errors import InvalidReferenceError
from indexed.mcp import trail as mcp_trail
from indexed.mcp.server import mcp
from indexed.protocols.reference import ResultReference, encode_reference

pytestmark = pytest.mark.unit


@pytest.fixture
def built(monkeypatch):
    calls = []

    def build(*args):
        calls.append(args)
        return _payload()

    monkeypatch.setattr(trail_target, "build_trail", build)
    return calls


def _payload(title: str = "Fix it") -> dict:
    commit = "commit||" + "a" * 40
    pull = "item|github.com/o/r|12"
    node = {"url": None, "state": "unknown", "updated_at": None, "status": "resolved"}
    return {
        "schema": "indexed.trail/1",
        "start": {
            "collection": "code",
            "path": "a.py",
            "line_start": 3,
            "line_end": 3,
            "head": "b" * 40,
        },
        "nodes": {
            commit: {**node, "id": commit, "kind": "commit", "title": title},
            pull: {
                **node,
                "id": pull,
                "kind": "item",
                "title": title,
                "url": "https://github.com/o/r/pull/12",
                "state": "merged",
            },
        },
        "hops": [
            {
                "from": pull,
                "relation": "merged_as",
                "to": commit,
                "proofs": [{"field": "body", "quote": title}],
                "lines": [[3, 3]],
            }
        ],
        "gaps": [
            {
                "at": pull,
                "code": "no_issue_recorded",
                "detail": title,
                "collection": None,
            }
        ],
        "omitted": 2,
    }


def _reference(collection: str = "code") -> str:
    return encode_reference(ResultReference(collection, "a.py", 0, "0" * 16))


def test_path_line_target_is_one_based_and_repository_relative(built, tmp_path):
    trail_target.trail_scoped(tmp_path, tmp_path, ("code", "gh"), "code", "./a/b.py:7")
    assert built == [(("code", "gh"), str(tmp_path), tmp_path, "code", "a/b.py", 7, 7)]


@pytest.mark.parametrize(
    "target", ["a.py", "a.py:0", "a.py:x", ":3", "/etc/passwd:1", "../a.py:1", ""]
)
def test_bad_targets_are_input_errors(built, tmp_path, target):
    with pytest.raises(IndexedError):
        trail_target.trail_scoped(tmp_path, tmp_path, ("code",), "code", target)
    assert not built


def _expand(monkeypatch, locator: dict) -> None:
    def expand(reference, **kwargs):
        assert kwargs["before"] == kwargs["after"] == 0
        return {"chunks": [{"role": "match", "locator": locator}]}

    monkeypatch.setattr(trail_target.engine, "expand", expand)


def test_reference_uses_its_one_based_line_span(built, monkeypatch, tmp_path):
    root = tmp_path / "repo"
    _checkout(monkeypatch, root)
    _expand(
        monkeypatch,
        {
            "kind": "line_span",
            "path": str(root / "src/a.py"),
            "start_line": 3,
            "end_line": 9,
        },
    )
    trail_target.trail_scoped(root, tmp_path, ("code",), "code", _reference())
    assert built[0][4:] == ("src/a.py", 3, 9)


def test_reference_without_lines_is_an_input_error(built, monkeypatch, tmp_path):
    _expand(monkeypatch, {"kind": "headings", "headings": ["A"]})
    with pytest.raises(IndexedError, match="no line numbers"):
        trail_target.trail_scoped(tmp_path, tmp_path, ("code",), "code", _reference())
    assert not built


def test_reference_of_another_collection_is_refused(built, monkeypatch, tmp_path):
    _expand(monkeypatch, {"kind": "line_span"})
    with pytest.raises(IndexedError, match="another collection"):
        trail_target.trail_scoped(
            tmp_path, tmp_path, ("code", "other"), "code", _reference("other")
        )
    with pytest.raises(InvalidReferenceError):
        trail_target.trail_scoped(tmp_path, tmp_path, ("code",), "code", "iref1.!!")
    assert not built


def _context(monkeypatch, tmp_path, selection) -> None:
    context = SimpleNamespace(
        selection=selection, collections_path=tmp_path, workspace=tmp_path
    )
    monkeypatch.setattr(
        composition, "resolve_collections_context", lambda **kwargs: context
    )


def _cli(*args: str):
    return CliRunner().invoke(app, ["--simple-output", "index", "trail", *args])


def test_cli_passes_the_selection_as_scope(built, monkeypatch, tmp_path):
    _context(monkeypatch, tmp_path, SimpleNamespace(scope=("code", "gh")))
    result = _cli("code", "a.py:3", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _payload()
    assert built[0][0] == ("code", "gh")


def test_cli_without_selection_scopes_the_whole_store(built, monkeypatch, tmp_path):
    _context(monkeypatch, tmp_path, None)
    monkeypatch.setattr("indexed.core.engine.link_collection_names", lambda path: ["z"])
    assert _cli("code", "a.py:3", "--json").exit_code == 0
    assert built[0][0] == ("z",)


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_cli_refuses_collection_outside_selection(built, monkeypatch, tmp_path, flags):
    _context(monkeypatch, tmp_path, SimpleNamespace(scope=("gh",)))
    result = _cli("code", "a.py:3", *flags)
    assert result.exit_code != 0
    assert "outside workspace scope" in result.output
    assert not built


def test_cli_text_neutralises_untrusted_titles(monkeypatch, tmp_path):
    _context(monkeypatch, tmp_path, SimpleNamespace(scope=("code",)))
    hostile = "[red]x[/red]\x1b[2J\x07 [link=https://evil]y\nz"
    monkeypatch.setattr(trail_target, "build_trail", lambda *args: _payload(hostile))
    result = _cli("code", "a.py:3")
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.stdout and "\x07" not in result.stdout
    assert "[red]x[/red]" in result.stdout
    assert "[link=https://evil]y z" in result.stdout
    for expected in (
        "a.py:3",
        "merged_as",
        "item|github.com/o/r|12",
        "https://github.com/o/r/pull/12",
        "no_issue_recorded",
        "2 more commits",
    ):
        assert expected in result.stdout


def _tool(monkeypatch, tmp_path, *scope: str) -> FunctionTool:
    request = SimpleNamespace(
        selection=SimpleNamespace(scope=scope, path=tmp_path / "indexed.toml"),
        collections_path=tmp_path,
        workspace=tmp_path,
    )
    monkeypatch.setattr(
        mcp_trail, "resolve_request_scope", AsyncMock(return_value=request)
    )
    tool = asyncio.run(mcp.get_tool("trail"))
    assert isinstance(tool, FunctionTool)
    return tool


def test_mcp_refuses_collection_outside_scope(built, monkeypatch, tmp_path):
    tool = _tool(monkeypatch, tmp_path, "gh")
    result = asyncio.run(tool.fn("code", "a.py:3"))
    assert result["type"] == "CollectionOutsideScopeError"
    assert not built


def test_mcp_answers_errors_as_data(built, monkeypatch, tmp_path):
    tool = _tool(monkeypatch, tmp_path, "code")
    assert "path:line" in asyncio.run(tool.fn("code", "nonsense"))["error"]

    def boom(*args):
        raise RuntimeError("/secret/path")

    monkeypatch.setattr(trail_target, "build_trail", boom)
    result = asyncio.run(tool.fn("code", "a.py:3"))
    assert result["error"] == "Trail unavailable"


def _checkout(monkeypatch, root, freshness: str = "active") -> None:
    for name in ("resolve_checkout", "locate_checkout"):
        monkeypatch.setattr(
            trail_target,
            name,
            lambda workspace, path: SimpleNamespace(root=root, freshness=freshness),
        )


def _repo(tmp_path, *files: str):
    root = tmp_path / "repo"
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x\n")
    return root


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (("pkg/api.py",), "pkg/api.py:1"),
        (("pkg/api.py", "api.py"), "pkg/api.py:1"),
        ((), "No such file"),
    ],
)
def test_path_is_checked_against_the_repository_root(
    built, monkeypatch, tmp_path, files, expected
):
    root = _repo(tmp_path, *files)
    _checkout(monkeypatch, root)
    with pytest.raises(IndexedError, match=expected):
        trail_target.trail_scoped(
            root, tmp_path, ("code",), "code", "api.py:1", cwd=root / "pkg"
        )
    assert not built


def test_root_relative_path_is_accepted_anywhere(built, monkeypatch, tmp_path):
    root = _repo(tmp_path, "pkg/api.py")
    _checkout(monkeypatch, root)
    for cwd in (root, root / "pkg", tmp_path, None):
        trail_target.trail_scoped(
            root, tmp_path, ("code",), "code", "pkg/api.py:1", cwd=cwd
        )
    assert [call[4] for call in built] == ["pkg/api.py"] * 4


def test_stale_checkout_reference_names_the_update(built, monkeypatch, tmp_path):
    _checkout(monkeypatch, tmp_path, "stale")
    with pytest.raises(IndexedError, match="indexed index update code"):
        trail_target.trail_scoped(tmp_path, tmp_path, ("code",), "code", _reference())
    assert not built


def test_stale_reference_of_a_workspace_store_names_local(built, monkeypatch, tmp_path):
    _checkout(monkeypatch, tmp_path, "stale")
    store = tmp_path / ".indexed" / "data" / "collections"
    with pytest.raises(IndexedError, match="indexed --local index update code"):
        trail_target.trail_scoped(tmp_path, store, ("code",), "code", _reference())


def test_unmanaged_reference_has_no_absolute_path(built, monkeypatch, tmp_path):
    _expand(
        monkeypatch,
        {
            "kind": "line_span",
            "path": str(tmp_path / "docs/a.py"),
            "start_line": 1,
            "end_line": 2,
        },
    )
    trail_target.trail_scoped(tmp_path, tmp_path, ("code",), "code", _reference())
    assert built[0][4] == "a.py"


def test_cli_text_shows_the_lines_of_each_last_changed_hop(monkeypatch, tmp_path):
    _context(monkeypatch, tmp_path, SimpleNamespace(scope=("code",)))
    payload = _payload()
    commit = payload["hops"][0]["to"]
    payload["hops"] = [
        {
            "from": "file|local|/r/a.py",
            "relation": "last_changed",
            "to": commit,
            "proofs": [],
            "lines": lines,
        }
        for lines in ([[3, 3]], [[4, 6], [9, 9]])
    ]
    monkeypatch.setattr(trail_target, "build_trail", lambda *args: payload)
    out = _cli("code", "a.py:3").stdout
    changed = [line for line in out.splitlines() if "--last_changed-->" in line]
    assert changed[0].endswith("(line 3)")
    assert changed[1].endswith("(lines 4-6, 9)")


def _proofs_payload() -> dict:
    payload = _payload()
    nodes = payload["nodes"]
    pull, commit = list(nodes)[1], list(nodes)[0]
    issue = "item|github.com/o/r|5"
    nodes[issue] = {**nodes[pull], "id": issue, "url": None, "state": "open"}
    nodes[pull]["state"] = "open"
    api = {
        "kind": "api",
        "field": "closingIssuesReferences",
        "locator": "https://github.com/o/r/pull/12",
        "quote": "",
    }
    said = {"kind": "text", "field": "message", "locator": "a" * 40, "quote": "see #5"}
    payload["hops"] = [
        {"from": pull, "relation": "closes", "to": issue, "proofs": [api]},
        {"from": commit, "relation": "mentions", "to": issue, "proofs": [said]},
    ]
    payload["gaps"] = []
    return payload


def test_cli_text_proves_every_hop(monkeypatch, tmp_path):
    _context(monkeypatch, tmp_path, None)
    monkeypatch.setattr(
        trail_target, "trail_scoped", lambda *args, **kwargs: _proofs_payload()
    )

    out = _cli("code", "a.py:3").output

    assert "--would close-->" in out and "--closes-->" not in out
    assert "closingIssuesReferences · https://github.com/o/r/pull/12" in out
    assert "message: see #5 · commit aaaaaaaaaa" in out
