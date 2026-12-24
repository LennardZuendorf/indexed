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
