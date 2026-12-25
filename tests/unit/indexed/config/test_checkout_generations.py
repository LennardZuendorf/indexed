"""Checkout isolation and retirement with disposable Git worktrees."""

import json
import shutil
import subprocess

import pytest

from indexed.config.checkout_generations import (
    CheckoutRepositoryError,
    checkout_snapshot,
    generation_directory,
    initialize_checkout,
    inspect_checkouts,
    lease_checkout,
    reconcile,
    refresh_checkout,
    resolve_checkout,
)
from indexed.config.errors import ConfigurationError
from indexed.utils.publish_lock import reading


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True).strip()


def build(context, target, previous):
    target.mkdir(parents=True)
    (target / "manifest.json").write_text(
        json.dumps({"reader": {"basePath": str(context.root / context.source_path)}})
    )
    (target / "payload").write_text((context.root / "initial.txt").read_text())
    return {}


@pytest.fixture
def managed(git_repo, tmp_path):
    nested = tmp_path / "repo"
    git(git_repo, "clone", "--local", git_repo, nested)
    git(nested, "remote", "remove", "origin")
    git_repo = nested
    collection = tmp_path / "store" / "code"
    collection.mkdir(parents=True)
    (collection / "manifest.json").write_text(
        json.dumps({"reader": {"basePath": str(git_repo)}})
    )
    initialize_checkout(git_repo, collection, build)
    return git_repo, collection


def test_switch_and_read_lease(managed):
    repo, coll = managed
    original = git(repo, "branch", "--show-current")
    with lease_checkout(repo, coll) as (first, context):
        assert context is not None and context.freshness == "active"
        git(repo, "switch", "-c", "topic")
        with pytest.raises(ConfigurationError, match="unavailable"):
            with lease_checkout(repo, coll):
                pass
        refresh_checkout(repo, coll, build)
        (repo / "initial.txt").write_text("dirty")
        with pytest.raises(ConfigurationError, match="stale"):
            with lease_checkout(repo, coll):
                pass
        refresh_checkout(repo, coll, build)
        with lease_checkout(repo, coll) as (second, changed):
            assert changed is not None and changed.ref == "refs/heads/topic"
            assert (second / "payload").read_text() == "dirty"
            assert second != first
        git(repo, "restore", "initial.txt")
        git(repo, "switch", original)
        assert resolve_checkout(repo, coll) == context
        git(repo, "switch", "--detach")
        refresh_checkout(repo, coll, build)
        detached = resolve_checkout(repo, coll)
        assert detached is not None and detached.ref == git(repo, "rev-parse", "HEAD")


def test_two_dirty_trees_and_retirement(managed, tmp_path):
    repo, coll = managed
    spare = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", spare)
    (repo / "initial.txt").write_text("left")
    (spare / "initial.txt").write_text("right")
    for tree in (repo, spare):
        refresh_checkout(tree, coll, build)
    with lease_checkout(spare, coll) as (directory, right):
        with lease_checkout(repo, coll) as (other, left):
            assert left is not None and right is not None
            assert left.worktree_id != right.worktree_id
            assert left.head == right.head
            assert (other / "payload").read_text() == "left"
            assert (directory / "payload").read_text() == "right"
        with reading(directory):  # leaves lock files beside the generation
            pass
        git(spare, "restore", "initial.txt")
        git(repo, "worktree", "remove", spare)
        reconcile(repo, coll)
        assert "pending deletion" in {
            r["status"] for r in inspect_checkouts(repo, coll)
        }
        reconcile(repo, coll)
        assert directory.exists()
    reconcile(repo, coll)
    assert not directory.parent.exists()
    assert other.is_dir()
    assert (coll / "manifest.json").exists()


def test_ref_recreation_and_failed_update(managed):
    repo, coll = managed
    ref = git(repo, "branch", "--show-current")
    git(repo, "branch", "-m", "renamed")
    reconcile(repo, coll)
    git(repo, "branch", "-m", ref)
    reconcile(repo, coll)
    before = resolve_checkout(repo, coll)

    def fail(context, target, previous):
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        refresh_checkout(repo, coll, fail)
    assert resolve_checkout(repo, coll) == before


def test_foreign_checkout_and_legacy(managed, tmp_path):
    repo, coll = managed
    foreign = tmp_path / "other"
    git(repo, "clone", "--local", repo, foreign)
    with pytest.raises(ConfigurationError, match="different repository"):
        resolve_checkout(foreign, coll)
    with lease_checkout(repo, tmp_path / "legacy") as (path, context):
        assert context is None
        assert path.name == "legacy"


def test_cli_index_switch(managed, monkeypatch):
    from typer.testing import CliRunner
    from indexed.cli.app import app
    from unittest.mock import patch
    from llama_index.core.embeddings import MockEmbedding

    repo, _ = managed
    monkeypatch.chdir(repo)
    runner = CliRunner()
    (repo / "api.py").write_text("def lookup():\n    return 'main'\n")

    def cli(*args):
        result = runner.invoke(
            app, ["--local", "--simple-output", "--log-level", "ERROR", *args]
        )
        assert result.exit_code == 0, (result.stdout, result.stderr, result.exception)
        return result.stdout

    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=MockEmbedding(embed_dim=8),
    ):
        cli(
            "index",
            "create",
            "files",
            "--path",
            str(repo),
            "--collection",
            "dev",
            "--checkout-index",
            "--local",
            "--no-cache",
        )
        hit = cli("index", "search", "lookup", "--collection", "dev", "--json")
        assert "return 'main'" in hit
        git(repo, "switch", "-c", "topic")
        cli("update", "dev")
        (repo / "initial.txt").write_text("A dirty change")
        cli("update", "dev")
        cli("inspect", "dev")
        coll = next(repo.glob(".indexed/**/dev/.checkout-index")).parent
        assert len(inspect_checkouts(repo, coll)) == 2


def test_revalidate_and_escape(managed, tmp_path):
    repo, coll = managed
    attempts = []

    def change(ctx, directory, previous):
        build(ctx, directory, previous)
        attempts.append(directory)
        (repo / "initial.txt").write_text("changed")
        return {}

    refresh_checkout(repo, coll, change)
    assert len(attempts) == 2 and not attempts[0].exists()
    with lease_checkout(repo, coll) as (active, _):
        assert (active / "payload").read_text() == "changed"
        with pytest.raises(FileNotFoundError):
            with lease_checkout(repo, coll):
                raise FileNotFoundError
    outside = tmp_path / "outside"
    outside.write_text("external")
    (repo / "external").symlink_to(outside)
    with pytest.raises(ConfigurationError, match="Symlink"):
        refresh_checkout(repo, coll, build)


def test_failed_inventory_retry_and_locked_tree(managed, tmp_path, monkeypatch):
    from indexed.utils import git_meta

    repo, coll = managed
    spare = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", spare)
    refresh_checkout(spare, coll, build)
    with lease_checkout(spare, coll) as (directory, _):
        pass
    git(repo, "worktree", "lock", spare)
    for _ in range(2):
        reconcile(repo, coll)
    assert directory.exists()
    git(repo, "worktree", "unlock", spare)
    git(repo, "worktree", "remove", spare)
    with monkeypatch.context() as m:
        original = git_meta._run
        m.setattr(
            git_meta,
            "_run",
            lambda cwd, *args: None if args[0] == "worktree" else original(cwd, *args),
        )
        with pytest.raises(ConfigurationError):
            reconcile(repo, coll)
    reconcile(repo, coll)
    assert directory.exists()
    manual = directory.parent / "manual"
    manual.write_text("preserved")
    reconcile(repo, coll)
    assert manual.read_text() == "preserved"
    assert not directory.exists()
    manual.unlink()
    reconcile(repo, coll)
    assert not directory.parent.exists()


def test_linked_source_reuse(managed, tmp_path):
    repo, coll = managed
    git(repo, "remote", "add", "origin", "https://example.com/team/code.git")
    other = tmp_path / "other"
    git(repo, "clone", "--local", repo, other)
    git(other, "remote", "set-url", "origin", "https://example.com/team/code.git")
    shared = coll.parent / "shared"
    shared.mkdir()
    (shared / "manifest.json").write_bytes((coll / "manifest.json").read_bytes())
    initialize_checkout(repo, shared, build)
    refresh_checkout(other, shared, build)
    with (
        lease_checkout(repo, shared) as (left, _),
        lease_checkout(other, shared) as (right, _),
    ):
        assert left != right


def test_watch_quiet_period_and_supersession(managed):
    from indexed.cli.knowledge.commands.watch_service import CheckoutWatch

    repo, coll = managed
    source = repo / "initial.txt"
    source.write_text("before startup")
    calls = []

    def interrupted(ctx, target, previous):
        calls.append(ctx.ref)
        result = build(ctx, target, previous)
        if len(calls) == 1:
            source.write_text("edit while indexing")
        return result

    def publish(snapshot):
        return refresh_checkout(repo, coll, interrupted, expected=snapshot)

    now = 0
    watcher = CheckoutWatch(repo, coll, 5, publish, clock=lambda: now)
    watcher.step()
    for now in range(1, 21):
        source.write_text(f"edit {now}")
        watcher.step()
    now = 24
    watcher.step()
    assert not calls
    now = 25
    watcher.step()
    assert len(calls) == 1
    state = resolve_checkout(repo, coll)
    assert state and state.freshness == "stale"
    now = 26
    watcher.step()
    now = 30
    watcher.step()
    assert len(calls) == 1
    now = 31
    watcher.step()
    state = resolve_checkout(repo, coll)
    assert state and state.freshness == "active"
    git(repo, "switch", "-c", "identical")
    watcher.step()
    now = 36
    watcher.step()
    assert len(calls) == 3 and calls[-1] == "refs/heads/identical"


def test_watch_rechecks_after_lock_and_before_publish(managed):
    from indexed.config.checkout_generations import checkout_snapshot

    repo, coll = managed
    (repo / "initial.txt").write_text("dirty")
    expected = checkout_snapshot(repo, coll)
    live = True

    def disconnect(ctx, target, previous):
        nonlocal live
        live = False
        return build(ctx, target, previous)

    assert not refresh_checkout(
        repo, coll, disconnect, expected=expected, active=lambda: live
    )
    assert checkout_snapshot(repo, coll) == expected
    assert refresh_checkout(repo, coll, build, expected=expected)
    assert not refresh_checkout(
        repo, coll, lambda *_: pytest.fail("duplicate"), expected=expected
    )


def test_idle_loose_ref_uses_no_git_process(managed, monkeypatch):
    from indexed.config import checkout_generations as cg

    repo, coll = managed
    git(repo, "switch", "-c", "idle")
    refresh_checkout(repo, coll, build)
    current = cg.checkout_snapshot(repo, coll)
    with monkeypatch.context() as patch:
        patch.setattr(cg, "_git", lambda *_: pytest.fail("idle git"))
        assert cg.checkout_snapshot(repo, coll, observed=current[0]) == current
    git(repo, "switch", "-c", "new")
    assert (
        cg.checkout_snapshot(repo, coll, observed=current[0])[0].ref == "refs/heads/new"
    )


def test_branch_switch_while_build_blocked_leaves_prior_binding(managed):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from indexed.config.checkout_generations import checkout_snapshot

    repo, coll = managed
    (repo / "initial.txt").write_text("dirty")
    bindings = coll / ".checkout-index/bindings.json"
    previous = bindings.read_bytes()
    staged, proceed = threading.Event(), threading.Event()

    def blocked(ctx, directory, prior):
        result = build(ctx, directory, prior)
        staged.set()
        assert proceed.wait(10)
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            refresh_checkout,
            repo,
            coll,
            blocked,
            expected=checkout_snapshot(repo, coll),
        )
        try:
            assert staged.wait(10)
            git(repo, "switch", "-c", "during-build")
        finally:
            proceed.set()
        assert not future.result(timeout=10)
    assert bindings.read_bytes() == previous
    assert checkout_snapshot(repo, coll)[0].freshness == "unavailable"


def test_watcher_cancels_pending_on_missing_source_and_restarts(managed):
    from indexed.cli.knowledge.commands.watch_service import CheckoutWatch

    repo, coll = managed
    (repo / "initial.txt").write_text("dirty")
    bindings = coll / ".checkout-index/bindings.json"
    previous = bindings.read_bytes()
    now = 0

    def publish(snapshot):
        return refresh_checkout(repo, coll, build, expected=snapshot)

    watcher = CheckoutWatch(repo, coll, 5, publish, clock=lambda: now)
    watcher.step()
    moved = repo.rename(repo.with_name("temporarily-missing"))
    now = 5
    watcher.step()
    assert watcher.pending is None and watcher.retry_at > now
    assert bindings.read_bytes() == previous
    moved.rename(repo)
    restarted = CheckoutWatch(repo, coll, 5, publish, clock=lambda: now)
    restarted.step()
    now = 9
    restarted.step()
    assert bindings.read_bytes() == previous
    now = 10
    restarted.step()
    assert bindings.read_bytes() != previous


def test_a_reader_takes_the_newest_build_of_a_live_checkout(managed, tmp_path):
    repo, coll = managed
    reader = tmp_path / "reader"
    reader.mkdir()
    index = coll / ".checkout-index" / "bindings.json"
    data = json.loads(index.read_text())
    (first,) = data["bindings"].values()

    def add(key, when, pending):
        generation = key * 32
        directory = generation_directory(coll, generation)
        shutil.copytree(generation_directory(coll, first["generation"]), directory)
        (directory.parent / "owner.json").write_text(json.dumps({"id": generation}))
        manifest = json.loads((directory / "manifest.json").read_text())
        (directory / "manifest.json").write_text(
            json.dumps({**manifest, "updatedTime": when})
        )
        data["bindings"][key] = {**first, "generation": generation, "pending": pending}
        index.write_text(json.dumps(data))

    # A build whose manifest says nothing about time is not a candidate.
    with pytest.raises(ConfigurationError, match="no built version"):
        with lease_checkout(reader, coll, read_foreign=True):
            pass
    add("a", "2030-01-01T00:00:00+00:00", False)
    add("b", "2040-01-01T00:00:00+00:00", True)
    add("c", "2020-01-01T00:00:00+00:00", False)

    with lease_checkout(reader, coll, read_foreign=True) as (_, context):
        assert context.generation == "a" * 32
        assert context.freshness == "foreign"


def test_another_repository_without_the_source_folder_is_foreign(tmp_path, git_repo):
    owner = tmp_path / "owner"
    git(git_repo, "clone", "--local", git_repo, owner)
    git(owner, "remote", "remove", "origin")
    (owner / "docs").mkdir()
    collection = tmp_path / "store" / "code"
    collection.mkdir(parents=True)
    (collection / "manifest.json").write_text(
        json.dumps({"reader": {"basePath": str(owner / "docs")}})
    )

    def build_empty(context, target, previous):
        target.mkdir(parents=True)
        (target / "manifest.json").write_text("{}")
        return {}

    initialize_checkout(owner, collection, build_empty)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    git(
        other,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "--allow-empty",
        "-qm",
        "x",
    )

    with pytest.raises(CheckoutRepositoryError, match="different repository"):
        checkout_snapshot(other, collection)
    # The owner's own missing folder is still reported as such.
    shutil.rmtree(owner / "docs")
    with pytest.raises(ConfigurationError, match="Missing or escaping"):
        checkout_snapshot(owner, collection)
