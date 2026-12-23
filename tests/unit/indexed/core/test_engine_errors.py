"""Unit tests for core-v2/1 error types (``indexed.core.errors``)."""

from __future__ import annotations


def test_legacy_error_names_the_directory_and_a_working_command(tmp_path) -> None:
    from shlex import split

    from indexed.core.errors import LegacyCollectionError

    message = str(LegacyCollectionError("my docs", tmp_path / "store" / "my docs"))

    assert f"Move '{tmp_path / 'store' / 'my docs'}'" in message
    assert f"outside '{tmp_path / 'store'}'" in message
    command = split(message.split("`")[1].replace("<source>", "files"))
    assert command == "indexed index create files --collection".split() + ["my docs"]
    assert "migrate" not in message


def test_legacy_error_builds_again_in_the_store_that_held_it(tmp_path) -> None:
    from indexed.config.storage import get_collections_path, get_global_root
    from indexed.core.errors import LegacyCollectionError

    project = get_collections_path(tmp_path / ".indexed") / "docs"
    shared = get_collections_path(get_global_root()) / "docs"

    assert "`indexed --local index create" in str(
        LegacyCollectionError("docs", project)
    )
    assert "`indexed index create" in str(LegacyCollectionError("docs", shared))
