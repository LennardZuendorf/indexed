"""The same scoped predicates apply before overview and walk budgets."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from indexed.core import engine, graph_filters
from indexed.core.link_scope import LinkScope
from indexed.core.v2.links_store import LinksStore
from indexed.protocols.graph import GraphFilters

pytestmark = pytest.mark.unit

A, B, C, D = [f"file|local|/repo/src/{x}.py" for x in "abcd"]


def store(paths, edges=()):
    nodes = {
        key: dict(title=path, path=path, truncated=[], aliases=[])
        for key, path in paths.items()
    }
    return LinksStore(
        nodes,
        {(src, "imports", dst): [dict(quote="import dep")] for src, dst in edges},
        complete=True,
    )


@pytest.fixture
def scope():
    return LinkScope(
        {
            "app": store(
                {A: "src/a.py", B: "src/ab.py", C: "src/c.py", D: "src/d.py"},
                [(A, B), (A, C), (B, D), (C, A)],
            ),
            "nested": store({B: "ab.py"}),
        },
        {},
        {},
        readers={"app": {"type": "localFiles"}, "nested": {"type": "localFiles"}},
    )


def test_walk_filters_before_bfs_and_keeps_direction(scope):
    result = engine.neighbourhood(
        A,
        scope=scope,
        depth=3,
        direction="out",
        limit=2,
        filters=GraphFilters(exclude=["ab.py"]),
    )
    assert set(result["nodes"]) == {A, C}
    assert not result["truncated"]
    incoming = engine.neighbourhood(A, scope=scope, direction="in")
    assert [(e["from"], e["to"]) for e in incoming["edges"]] == [(C, A)]


def test_overlapping_paths_match_same_membership(scope):
    assert not scope.overview(
        filters=GraphFilters(collections=["app"], include=["ab.py"])
    )["nodes"]
    assert not scope.overview(filters=GraphFilters(include=["src/a"]))["nodes"]
    result = scope.overview(
        limit=1,
        filters=GraphFilters(
            collections=["nested"], source_types=["files"], include=["ab.py"]
        ),
    )
    assert list(result["nodes"]) == [B]
    assert not result["truncated"]


def test_select_before_limit_and_hide_isolates(scope):
    f = GraphFilters(path_regex=r"^src/ab|^src/c\.py$", groups=["src"], kinds=["file"])
    assert set(scope.overview(filters=f)["nodes"]) == {B, C}
    assert (
        scope.overview(limit=1, filters=GraphFilters(hide_unused=True))["nodes"] == {}
    )
    assert not scope.overview(
        relations={"mentions"}, filters=GraphFilters(hide_unused=True)
    )["nodes"]
    result = scope.overview(
        limit=2, filters=GraphFilters(exclude=["src/a.py"], hide_unused=True)
    )
    assert set(result["nodes"]) == {B, D}
    assert len(result["edges"]) == 1


@pytest.mark.parametrize("pattern", ["[", "(a+)+", "(?=a)", r"(a)\1", "x" * 257, "a**"])
def test_invalid_patterns(scope, pattern):
    with pytest.raises(ValueError, match="regex"):
        scope.overview(filters=GraphFilters(path_regex=pattern))


def test_seed_and_validation(scope):
    assert scope.file_seed("nested", "ab.py") == B
    for collection, path in [
        ("other", "ab.py"),
        ("nested", "../src/ab.py"),
        ("app", "absent.py"),
    ]:
        with pytest.raises(ValueError):
            scope.file_seed(collection, path)
    for kwargs in (dict(limit=0), dict(limit=3001), dict(relations={"oops"})):
        with pytest.raises(ValueError):
            scope.overview(**kwargs)
    for kwargs in (dict(limit=101), dict(direction="up")):
        with pytest.raises(ValueError):
            engine.neighbourhood(A, scope=scope, **kwargs)


def test_isolates_are_stable_across_scope_order():
    stores = {"first": store({A: "a.py"}), "second": store({D: "d.py"})}
    for ordered in (stores, dict(reversed(stores.items()))):
        snapshot = LinkScope(ordered, {}, {}).overview(limit=1)
        assert list(snapshot["nodes"]) == [A]
        assert snapshot["truncated"]


# Both clients must accept and match the same patterns. None means invalid.
_REGEX_CASES = [
    ("^a.b$", "a\u2028b", False),
    ("^a.b$", "a\rb", False),
    ("^file$", "file\n", False),
    (r"^cost\$[.$]$", "cost$.", True),
    (r"^src/[a-z]+\.py$", "src/api.py", True),
    (r"^src/[^/]+\.py$", "src/lib/api.py", False),
    (r"foo-bar|baz", "foo-bar", True),
    (r"foo[\-]bar", "foo-bar", True),
    (r"\[😀\]", "[😀]", True),
    (r"foo\-bar", "foo-bar", None),
    (r"foo\!bar", "foo!bar", None),
    (r"[^]", "src", None),
    (r"[]", "src", None),
    (r"[[:digit:]]", "3", None),
    (r"src]", "src]", None),
    (r"[z-a]", "z", None),
    (r"^*", "a", None),
    (r"(a+)+", "a", None),
    ("😀" * 257, "a", None),
]


@pytest.mark.parametrize(("pattern", "path", "expected"), _REGEX_CASES)
def test_portable_path_regex(pattern, path, expected):
    if expected is None:
        with pytest.raises(ValueError, match="regex"):
            graph_filters._compile(pattern)
    else:
        assert bool(graph_filters._compile(pattern).search(path)) is expected


def test_offline_path_regex():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to exercise the offline worker")
    viewer = Path(graph_filters.__file__).parent / "assets" / "viewer.js"
    subprocess.run(
        [node, Path(__file__).with_name("graph_regex.cjs"), viewer],
        input=json.dumps(_REGEX_CASES),
        text=True,
        check=True,
    )
