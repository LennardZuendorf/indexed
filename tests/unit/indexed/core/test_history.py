"""Git-backed proof of generation-bound history retrieval and linking."""

from dataclasses import replace

import pytest

from indexed.connectors.git_history import read_history
from indexed.core.history import (
    build_history,
    links_for_hits,
    open_history,
    search_history,
)
from tests.conftest import run_git
from tests.unit.indexed.connectors.test_git_history import context, commit


def test_generation_link_and_open(git_repo, tmp_path):
    file = git_repo / "parser.py"
    file.write_text("a\nb\nc\n")
    first = commit(git_repo, "handle #401")
    ctx = context(git_repo)
    store = tmp_path / ".indexed"
    store.mkdir()
    build_history(ctx, store, read_history)
    file.write_text("new\na\nb\nc\n")
    latest = commit(git_repo, "new line #4011")
    second = context(git_repo, "second")
    other = tmp_path / "second"
    other.mkdir()
    build_history(second, other, read_history, previous=store)
    result = search_history(second, other, "#401")
    assert result["results"][0]["commit"] == first
    assert "issues" not in result["results"][0]
    hits = [("parser.py", 1, 1), ("parser.py", 2, 3), ("other", 1, 1)]
    rows = links_for_hits(second, other, hits)
    assert [link["commit"] for link in rows[0]] == [latest]
    assert [link["commit"] for link in rows[1]] == [first]
    assert not rows[2]
    handle = rows[1][0]["handle"]
    assert "+b" in open_history(second, other, handle)["diff"]
    assert open_history(ctx, store, handle)["status"] == "stale"
    foreign = replace(second, worktree_id="another")
    assert open_history(foreign, other, handle)["status"] == "stale"
    file.write_text("dirty")
    assert links_for_hits(second, other, hits) == [[], [], []]
    run_git(git_repo, "reset", "--hard", first)
    assert open_history(second, other, handle)["status"] == "stale"


def test_deleted_path_is_searchable_and_opens_parent(git_repo, tmp_path):
    file = git_repo / "old.py"
    file.write_text("deleted_symbol\n")
    old = commit(git_repo, "create")
    file.unlink()
    removed = commit(git_repo, "remove")
    ctx = context(git_repo)
    build_history(ctx, tmp_path, read_history)
    match = search_history(ctx, tmp_path, "old.py")["results"][0]
    assert match["commit"] == removed
    opened = open_history(ctx, tmp_path, match["handle"])
    assert opened["parent"] == old
    assert opened["status"] == "ok"
    assert "-deleted_symbol" in opened["diff"]


@pytest.mark.parametrize("count", [1, 10, 100])
def test_bulk_equals_scalar(git_repo, tmp_path, count, monkeypatch):
    (git_repo / "sample.py").write_text("a\nb\nc\n")
    commit(git_repo, "add")
    ctx = context(git_repo)
    build_history(ctx, tmp_path, read_history)
    hits = [("sample.py", i % 3 + 1, i % 3 + 1) for i in range(count)]
    expected = [links_for_hits(ctx, tmp_path, [hit])[0] for hit in hits]
    import subprocess

    calls = []
    original = subprocess.run

    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    assert links_for_hits(ctx, tmp_path, hits) == expected
    assert len(calls) <= 5


def test_links_resolve_only_selected_tracker_and_same_repository(git_repo, tmp_path):
    run_git(git_repo, "remote", "add", "origin", "git@github.com:org/repo.git")
    (git_repo / "feature.py").write_text("answer\n")
    commit(git_repo, "Fix #470 via #472 and other/project#481")
    ctx = context(git_repo)
    build_history(ctx, tmp_path, read_history)
    eligible = "https://github.com/org/repo/pull/472"
    urls = [
        eligible,
        "https://github.com/other/repo/issues/470",
        "https://github.com/org/repo/issues/481",
    ]
    rows = links_for_hits(ctx, tmp_path, [("feature.py", 1, 1)], tracker_urls=urls)
    assert rows[0][0]["issues"] == [eligible]
    run_git(git_repo, "remote", "remove", "origin")
    assert (
        "issues"
        not in links_for_hits(ctx, tmp_path, [("feature.py", 1, 1)], tracker_urls=urls)[
            0
        ][0]
    )


def test_rename_and_deleted_line_translation(git_repo, tmp_path):
    path = git_repo / "was.py"
    path.write_text("first\nsecond\nthird\n")
    initial = commit(git_repo, "create")
    path.rename(git_repo / "now.py")
    commit(git_repo, "move")
    (git_repo / "now.py").write_text("first\nthird\n")
    commit(git_repo, "drop line")
    ctx = context(git_repo)
    build_history(ctx, tmp_path, read_history)
    links = links_for_hits(ctx, tmp_path, [("now.py", 2, 2)])
    assert links[0][0]["commit"] == initial
    assert links[0][0]["new_path"] == "was.py"


def test_reuse_respects_new_ignores(git_repo, tmp_path):
    (git_repo / "old.py").write_text("old\n")
    commit(git_repo, "create")
    ctx = context(git_repo)
    first = tmp_path / ".indexed"
    first.mkdir()
    build_history(ctx, first, read_history)
    (git_repo / ".gitignore").write_text("old.py\n")
    second = tmp_path / "second"
    second.mkdir()
    build_history(ctx, second, read_history, previous=first)
    assert links_for_hits(ctx, second, [("old.py", 1, 1)]) == [[]]


@pytest.mark.parametrize("renamed", [True, False])
def test_untracked_replacement_cannot_inherit_history(git_repo, tmp_path, renamed):
    from indexed.core.history import _lineage

    path = git_repo / "old.py"
    path.write_text("original\n")
    commit(git_repo, "original")
    if renamed:
        path.rename(git_repo / "new.py")
    else:
        path.unlink()
    commit(git_repo, "retire old.py")
    path.write_text("unrelated\n")
    ctx = context(git_repo)
    snapshot = read_history(ctx, None)
    build_history(ctx, tmp_path, read_history)
    hit = ("old.py", 1, 1)
    assert links_for_hits(ctx, tmp_path, [hit]) == [[]]
    assert _lineage(snapshot.commits, hit, ctx) == []
    # A missing retirement record must still fail closed at the index check.
    snapshot.commits = snapshot.commits[1:]
    (tmp_path / "history.json").write_text(snapshot.model_dump_json())
    assert links_for_hits(ctx, tmp_path, [hit]) == [[]]


def test_uv_local_install_requires_exact_wheel(tmp_path, monkeypatch):
    from zipfile import ZipFile
    from types import SimpleNamespace
    import json
    from scripts import measure_history

    wheel = tmp_path / "candidate+dev.whl"
    record = {"url": wheel.as_uri().replace("%2B", "+"), "archive_info": {}}
    installed = tmp_path / "indexed/core/engine.py"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"engine")
    with ZipFile(wheel, "w") as archive:
        archive.write(installed, "indexed/core/engine.py")
    monkeypatch.setattr(measure_history.engine, "__file__", str(installed))
    dist = SimpleNamespace(
        read_text=lambda _: json.dumps(record), locate_file=lambda name: tmp_path / name
    )
    monkeypatch.setattr(measure_history, "distribution", lambda name: dist)
    assert measure_history.verify_install(wheel)
    installed.write_bytes(b"changed")
    with pytest.raises(ValueError):
        measure_history.verify_install(wheel)
    installed.write_bytes(b"engine")
    record["url"] += "0"
    with pytest.raises(ValueError):
        measure_history.verify_install(wheel)


def test_semantic_lineage_and_reuse(git_repo, tmp_path, monkeypatch):
    from indexed.connectors.git_history import read_blame
    from indexed.core import provenance_index as pi
    import json
    from unittest.mock import Mock

    path = git_repo / "before.py"
    path.write_text("def run():\n    return 7\n")
    run_git(git_repo, "add", ".")
    run_git(
        git_repo,
        "commit",
        "--author",
        "Alice <private@example.com>",
        "-m",
        "Build runner Co-authored-by: Alice <private@example.com>",
    )
    first = context(git_repo).head
    path.rename(path := git_repo / "now.py")
    commit(git_repo, "rename")
    path.write_text("def run():\n    return 8\n")
    second = commit(git_repo, "fix return")
    path.write_text("# local\ndef run():\n    return 8\n")
    model = Mock()
    model.get_text_embedding_batch.side_effect = lambda texts: [
        [1.0, 0.0] if "Alice" in t else [0.0, 1.0] for t in texts
    ]
    model.get_query_embedding.return_value = [1.0, 0.0]
    monkeypatch.setattr(pi, "load_embed_model", lambda name: model)
    monkeypatch.setattr(pi, "_spans", lambda directory: {"now.py": [(1, 3)]})

    def build(ctx, prev=None):
        target = tmp_path / ctx.generation
        target.mkdir()
        (target / "manifest.json").write_text(
            json.dumps(
                {
                    "reader": {},
                    "engine": {
                        "embedding": {
                            "model": "tiny",
                            "provider": "local",
                            "dimension": 2,
                        }
                    },
                }
            )
        )
        build_history(ctx, target, read_history, prev, blame_reader=read_blame)
        return target

    ctx = context(git_repo)
    store = build(ctx)
    result = search_history(ctx, store, "Alice", semantic=True)
    assert result["coverage"]["embedded"] == 2
    assert "uncommitted" in result["coverage"]["omissions"]
    texts = model.get_text_embedding_batch.call_args.args[0]
    assert "Alice" in texts[0] and "Build runner" in texts[0] and "def run" in texts[0]
    assert "private@example" not in repr(texts) + repr(result)
    for artifact in ("history.json", "attribution.json"):
        assert "private@example" not in (store / artifact).read_text()
    a, b = result["results"]
    assert a["old_path"] == "before.py" and a["new_path"] == "now.py"
    assert (a["commit"], a["original_start"], a["start_line"], a["author"]) == (
        first,
        1,
        2,
        "Alice",
    )
    assert b["commit"] == second and b["start_line"] == 3
    assert open_history(ctx, store, a["handle"])["diff"] == "def run():"
    assert (
        open_history(replace(ctx, worktree_id="other"), store, a["handle"])["status"]
        == "stale"
    )
    newer = replace(ctx, generation="other")
    updated = build(newer, store)
    assert (
        search_history(newer, updated, "Alice", semantic=True)["coverage"]["reused"]
        == 2
    )
    assert model.get_text_embedding_batch.call_count == 1
    assert open_history(newer, updated, a["handle"])["status"] == "stale"
    path.write_text("# local\ndef run():\ndef run():\n    return 8\n")
    assert open_history(ctx, store, a["handle"])["status"] == "stale"
    path.write_text("unrelated")
    assert open_history(ctx, store, a["handle"])["status"] == "stale"
    model.get_text_embedding_batch.side_effect = RuntimeError()
    commit(git_repo, "new")
    newctx = context(git_repo, "last")
    target = build(newctx, updated)
    result = search_history(newctx, target, "Alice", semantic=True)
    assert result["status"] == "unavailable" and not result["results"]
    assert search_history(newctx, target, "new")["results"]


def test_semantic_crlf_checkout_preserves_clean_lines(git_repo, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from indexed.connectors.git_history import _git, read_blame
    from indexed.core import provenance_index as pi

    (git_repo / ".gitattributes").write_text("*.py text eol=crlf\n")
    path = git_repo / "example.py"
    path.write_bytes(b"a = 1\r\nb = 2\r\n")
    commit(git_repo, "Add example")
    ctx = context(git_repo)
    assert _git(ctx, "show", "HEAD:example.py") == b"a = 1\nb = 2\n"
    assert not _git(ctx, "diff", "HEAD")
    model = Mock()
    model.get_text_embedding_batch.return_value = [[1.0]]
    model.get_query_embedding.return_value = [1.0]
    monkeypatch.setattr(pi, "load_embed_model", lambda name: model)
    monkeypatch.setattr(pi, "_spans", lambda directory: {"example.py": [(1, 2)]})

    def build(target, ctx, previous=None):
        target.mkdir()
        (target / "manifest.json").write_text(
            '{"reader":{},"engine":{"embedding":{"model":"tiny","provider":"local","dimension":1}}}'
        )
        build_history(ctx, target, read_history, previous, blame_reader=read_blame)
        return search_history(ctx, target, "example", semantic=True)

    first = tmp_path / "first"
    clean = build(first, ctx)
    assert not clean["coverage"]["partial"]
    (row,) = clean["results"]
    assert row["excerpt"] == "a = 1\nb = 2"
    assert open_history(ctx, first, row["handle"])["diff"] == row["excerpt"]

    path.write_bytes(b"a = 1\r\nb = 3\r\n")
    assert open_history(ctx, first, row["handle"])["status"] == "stale"
    updated = replace(ctx, generation="next")
    second = tmp_path / "second"
    dirty = build(second, updated, first)
    assert dirty["coverage"]["omissions"] == ["uncommitted"]
    (row,) = dirty["results"]
    assert row["start_line"] == row["end_line"] == 1
    assert open_history(updated, second, row["handle"])["diff"] == "a = 1"
