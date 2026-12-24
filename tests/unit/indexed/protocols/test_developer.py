from dataclasses import replace
from pathlib import Path

from indexed.protocols.developer import CheckoutContext


def test_generation_and_workspace_are_part_of_identity():
    current = CheckoutContext(
        "code",
        "repo",
        "tree",
        "refs/heads/main",
        "abc",
        ".",
        "v1",
        "fresh",
        Path("/tmp/tree"),
    )
    assert not current.matches(replace(current, generation="v2"))
    assert not current.matches(replace(current, worktree_id="other"))
    assert current.matches(replace(current))
