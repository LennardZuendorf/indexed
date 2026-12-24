"""First-parent history coverage against real, disposable Git repositories."""

from pathlib import Path
import json

from indexed.connectors.git_history import read_history
from indexed.protocols.developer import CheckoutContext
from tests.conftest import run_git


def context(root: Path, generation: str = "g") -> CheckoutContext:
    return CheckoutContext(
        collection_id="code",
        repository_id="repo",
        worktree_id="tree",
        ref=run_git(root, "symbolic-ref", "HEAD").stdout.strip(),
        head=run_git(root, "rev-parse", "HEAD").stdout.strip(),
        source_path=".",
        generation=generation,
        freshness="fresh",
        root=root,
    )


def commit(root: Path, message: str) -> str:
    run_git(root, "add", "-A")
    run_git(root, "commit", "-m", message)
    return context(root).head


def test_history_preserves_rename_deletion_and_bounded_diff(git_repo, tmp_path):
    file = git_repo / "before.txt"
    file.write_text("before\n")
    initial = commit(git_repo, "first")
    file.rename(git_repo / "after.txt")
    renamed = commit(git_repo, "rename")
    (git_repo / "after.txt").unlink()
    (git_repo / "binary").write_bytes(b"\0ABC")
    (git_repo / "huge.txt").write_text("a" * 10000)
    commit(git_repo, "delete and add")
    records = read_history(context(git_repo), None)
    deleted, moved = records.commits[:2]
    assert deleted.parent == renamed
    assert moved.parent == initial
    assert moved.changes[0].old_path == "before.txt"
    assert moved.changes[0].new_path == "after.txt"
    by_path = {change.path: change for change in deleted.changes}
    assert by_path["binary"].omission == "binary"
    assert by_path["huge.txt"].omission == "truncated"
    assert len(by_path["huge.txt"].diff.encode()) <= 8192
    assert by_path["after.txt"].new_path is None
    assert "-before" in by_path["after.txt"].diff


def test_file_policy_and_shallow_boundary(git_repo, tmp_path):
    for name in ("yes.py", "no.py", "other.txt"):
        (git_repo / name).write_text(name)
    commit(git_repo, "scoped")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {"reader": {"includePatterns": ["*.py"], "excludePatterns": ["no.py"]}}
        )
    )
    history = read_history(context(git_repo), None, manifest=manifest)
    assert [c.path for row in history.commits for c in row.changes] == ["yes.py"]
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "--depth=1", git_repo.as_uri(), str(clone))
    history = read_history(context(clone), None)
    assert "shallow" in history.omissions
    assert not history.commits[0].changes


def test_first_parent_merge_and_path_limit(git_repo):
    branch = run_git(git_repo, "branch", "--show-current").stdout.strip()
    run_git(git_repo, "switch", "-c", "topic")
    for n in range(25):
        (git_repo / f"path-{n}").write_text("sample")
    other = commit(git_repo, "side")
    run_git(git_repo, "switch", branch)
    run_git(git_repo, "merge", "--no-ff", "topic", "-m", "merge")
    history = read_history(context(git_repo), None)
    assert other not in {record.commit for record in history.commits}
    assert len(history.commits[0].changes) == 20
    assert "path_limit" in history.commits[0].omissions
    assert "merge" in history.commits[0].omissions


def test_blame_ignores_excluded_and_shallow(git_repo, tmp_path):
    from indexed.connectors.git_history import read_blame

    for name in ("yes.py", "no.py"):
        (git_repo / name).write_text("code\n")
    commit(git_repo, "first")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"reader": {"excludePatterns": ["no.py"]}}))
    spans = {"yes.py": [(1, 1)], "no.py": [(1, 1)]}
    result = read_blame(context(git_repo), manifest, spans)
    assert [r.new_path for r in result.rows] == ["yes.py"]
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "--depth=1", git_repo.as_uri(), str(clone))
    result = read_blame(context(clone), manifest, spans)
    assert not result.rows and "shallow" in result.omissions


def test_incremental_blame_tracks_edit_and_revert(git_repo, tmp_path, monkeypatch):
    from indexed.connectors import git_history as git

    spans = {"a.py": [(1, 1)], "b.py": [(1, 1)]}
    for path in spans:
        (git_repo / path).write_text("code\n")
    commit(git_repo, "first")
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"reader": {}}')
    real_git = git._git
    blamed = []

    def spy(ctx, *args, **kwargs):
        if "blame" in args:
            blamed.append(args[-1])
        return real_git(ctx, *args, **kwargs)

    monkeypatch.setattr(git, "_git", spy)
    ctx = context(git_repo)
    initial = git.read_blame(ctx, manifest, spans)
    assert blamed == ["a.py", "b.py"]
    blamed.clear()
    (git_repo / "b.py").write_text("changed\n")
    dirty = git.read_blame(ctx, manifest, spans, initial)
    assert blamed == ["b.py"]
    assert dirty.omissions == ["uncommitted"] and dirty.rows == initial.rows[:1]
    blamed.clear()
    assert git.read_blame(ctx, manifest, spans, dirty) == dirty
    assert blamed == []
    (git_repo / "b.py").write_text("code\n")
    assert git.read_blame(ctx, manifest, spans, dirty) == initial
    assert blamed == ["b.py"]

    blamed.clear()
    run_git(git_repo, "commit", "--amend", "-m", "rewritten")
    rewritten = git.read_blame(context(git_repo), manifest, spans, initial)
    assert blamed == ["a.py", "b.py"]
    assert {row.commit for row in rewritten.rows} == {context(git_repo).head}
    run_git(git_repo, "rm", "--cached", "b.py")
    deleted = git.read_blame(context(git_repo), manifest, spans, rewritten)
    assert [row.new_path for row in deleted.rows] == ["a.py"]
    assert "uncommitted" in deleted.omissions


def test_blame_pins_raw_author_and_marks_untracked(git_repo, tmp_path):
    from indexed.connectors.git_history import read_blame

    (git_repo / "committed.py").write_text("code\n")
    run_git(git_repo, "add", ".")
    run_git(
        git_repo, "commit", "--author", "Alice <private@example.com>", "-m", "Build"
    )
    (git_repo / ".mailmap").write_text(
        "Local Author <fake@example.org> <private@example.com>\n"
    )
    (git_repo / "untracked.py").write_text("code\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"reader": {}}')
    spans = {"committed.py": [(1, 1)], "untracked.py": [(1, 1)]}
    result = read_blame(context(git_repo), manifest, spans)
    assert [r.author for r in result.rows] == ["Alice"]
    assert result.omissions == ["uncommitted"]
