"""``indexed init`` builds the missing declared sources (#476 slice 2).

In-process with stub embeddings, one isolated global store per test. The
out-of-process clone-to-MCP gate is in ``test_init_out_of_process.py``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli import init_sources
from indexed.cli.knowledge.commands import _checkout_index
from indexed.cli.app import app
from indexed.config.source_declarations import SourceDeclaration
from indexed.config.storage import get_collections_path, get_global_root
from indexed.cli.utils import prompts
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.protocols.reference import decode_reference
from tests.conftest import seed_v2_collection

pytestmark = pytest.mark.indexed

runner = CliRunner()

CODE = "acme-code"
DOCS = "acme-docs"


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding):
    reset_simple_output()
    yield
    reset_simple_output()


def _store() -> Path:
    return get_collections_path(get_global_root())


def _manifest(name: str) -> dict[str, Any]:
    return json.loads((_store() / name / "manifest.json").read_text("utf-8"))


def _files(name: str, path: str, extra: str = "") -> str:
    return f'[sources.{name}]\ntype = "files"\npath = "{path}"\n{extra}\n'


def _define(repo: Path, *tables: str) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "indexed.toml").write_text(
        "version = 2\n\n" + "".join(tables), encoding="utf-8"
    )
    return repo


def _write(path: Path, text: str = "penguin migration survey") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Note\n\n{text}\n", encoding="utf-8")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    _write(repo / "README.md")
    _write(repo / "docs" / "guide.md")
    return _define(repo, _files(CODE, "."), _files(DOCS, "docs"))


def _init(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    monkeypatch.chdir(cwd)
    return runner.invoke(
        app, ["--log-level", "ERROR", "init", "--skip-model", *args], input=None
    )


def _out(result) -> str:
    # Terminal wrapping must not break a path or a command in two.
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _ok(result) -> str:
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return _out(result)


def test_init_builds_every_missing_source_and_lists_them_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)

    out = _ok(_init(monkeypatch, repo))

    assert _manifest(CODE)["reader"]["basePath"] == str(repo.resolve())
    assert _manifest(DOCS)["reader"]["basePath"] == str((repo / "docs").resolve())
    assert out.index("Sources to build") < out.index(f"Creating collection '{CODE}'")
    assert CODE in out and DOCS in out
    assert "indexed index update" in out


def test_a_second_run_builds_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    before = {name: _manifest(name) for name in (CODE, DOCS)}

    out = _ok(_init(monkeypatch, repo))

    assert {name: _manifest(name) for name in (CODE, DOCS)} == before
    assert "Creating collection" not in out
    assert "indexed index update" in out


def test_the_users_files_settings_do_not_change_a_declared_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    config = get_global_root() / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    text = (
        '[sources.files]\npath = "/elsewhere"\nexclude_patterns = ["README"]\n'
        "respect_gitignore = false\n"
    )
    config.write_text(text, encoding="utf-8")

    _ok(_init(monkeypatch, repo))
    reader = _manifest(CODE)["reader"]

    assert reader["excludePatterns"] == []
    assert reader["respectGitignore"] is True
    assert config.read_text("utf-8") == text
    assert "changed" not in _ok(_init(monkeypatch, repo))


def test_a_path_through_a_symlink_is_built_from_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    (repo / "link").symlink_to(repo / "docs", target_is_directory=True)
    _define(repo, _files(DOCS, "link"))

    _ok(_init(monkeypatch, repo))

    assert _manifest(DOCS)["reader"]["basePath"] == str((repo / "docs").resolve())


def test_a_changed_declaration_is_reported_and_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    before = _manifest(CODE)
    _define(repo, _files(CODE, ".", 'exclude = ["docs/"]'), _files(DOCS, "docs"))

    out = _ok(_init(monkeypatch, repo))

    assert _manifest(CODE) == before
    assert "changed" in out and "--rebuild-changed" in out


def test_rebuild_changed_rebuilds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    documents = _manifest(CODE)["numberOfDocuments"]
    _define(repo, _files(CODE, ".", 'exclude = ["docs/"]'), _files(DOCS, "docs"))

    _ok(_init(monkeypatch, repo, "--rebuild-changed"))

    assert _manifest(CODE)["reader"]["excludePatterns"] == ["docs/"]
    assert _manifest(CODE)["numberOfDocuments"] < documents


@pytest.mark.parametrize("answer", [True, False])
def test_on_a_terminal_a_changed_source_is_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: bool
):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    _define(repo, _files(CODE, ".", 'exclude = ["docs/"]'))
    asked: list[str] = []

    def confirm(message: str, **kwargs: Any) -> bool:
        asked.append(message)
        return answer

    monkeypatch.setattr(init_sources.prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(init_sources.prompts, "confirm", confirm)

    _ok(_init(monkeypatch, repo))

    assert len(asked) == 1 and CODE in asked[0]
    assert _manifest(CODE)["reader"]["excludePatterns"] == (["docs/"] if answer else [])


def test_a_failed_rebuild_keeps_the_old_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    before = _manifest(CODE)
    _define(repo, _files(CODE, ".", 'exclude = ["docs/"]'))

    def broken(config: object) -> None:
        raise RuntimeError("embedding broke")

    monkeypatch.setattr("indexed.core.v2.embedding.local.build_embed_model", broken)

    result = _init(monkeypatch, repo, "--rebuild-changed")

    assert result.exit_code == 1
    assert "embedding broke" in _out(result)
    assert _manifest(CODE) == before


def test_one_failed_source_leaves_the_others_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _define(repo, _files("acme-gone", "not-there"), _files(DOCS, "docs"))

    result = _init(monkeypatch, repo)

    assert result.exit_code == 1
    out = _out(result)
    assert "acme-gone" in out and "not-there" in out
    assert "Setup complete" not in out
    assert (_store() / DOCS / "manifest.json").is_file()
    assert not (_store() / "acme-gone").exists()


def test_a_name_taken_by_another_source_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    first = _repo(tmp_path / "one")
    _ok(_init(monkeypatch, first))
    before = _manifest(CODE)
    second = tmp_path / "two" / "repo"
    (second / ".git").mkdir(parents=True)
    (second / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    _write(second / "README.md")
    _define(second, _files(CODE, "."), _files("other-code", "."))

    result = _init(monkeypatch, second, "--rebuild-changed")

    assert result.exit_code == 1
    out = _out(result)
    assert str(first.resolve()) in out and str(second.resolve()) in out
    assert _manifest(CODE) == before
    assert (_store() / "other-code" / "manifest.json").is_file()


def test_two_projects_declaring_the_same_source_share_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _ok(_init(monkeypatch, repo))
    before = _manifest(DOCS)
    nested = _define(repo / "tools", _files(DOCS, "../docs"))

    _ok(_init(monkeypatch, nested))

    assert _manifest(DOCS) == before


def test_a_missing_used_collection_is_named_and_the_rest_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _define(repo, _files(DOCS, "docs"), '[collections]\nuse = ["acme-web"]\n')

    out = _ok(_init(monkeypatch, repo))

    assert "acme-web" in out
    assert "`indexed init` in the repository that declares it" in out
    assert (_store() / DOCS / "manifest.json").is_file()


def test_a_missing_entry_of_a_version_1_file_no_longer_stops_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = tmp_path / "old"
    repo.mkdir()
    (repo / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["acme-web"]\n', encoding="utf-8"
    )

    assert "acme-web" in _ok(_init(monkeypatch, repo))


def test_skip_sources_builds_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    out = _ok(_init(monkeypatch, _repo(tmp_path), "--skip-sources"))

    assert "Sources to build" not in out
    assert not (_store() / CODE).exists()


def test_without_a_definition_init_only_prepares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    out = _ok(_init(monkeypatch, tmp_path))

    assert "indexed index create files" in out
    assert not list(_store().iterdir())


def test_a_remote_declaration_over_a_local_collection_is_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    seed_v2_collection(_store(), CODE, documents=[{"id": "a.md", "text": "x"}])
    repo = _define(
        tmp_path / "r",
        f'[sources.{CODE}]\ntype = "github"\nrepos = ["acme/api"]\n',
    )

    result = _init(monkeypatch, repo)

    assert result.exit_code == 1
    assert "localFiles" in _out(result) and "acme/api" in _out(result)


def test_a_retired_engine_collection_fails_with_its_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    target = _store() / CODE
    target.mkdir(parents=True)
    (target / "manifest.json").write_text(
        json.dumps({"reader": {"type": "localFiles", "basePath": str(repo)}}), "utf-8"
    )

    result = _init(monkeypatch, repo)

    assert result.exit_code == 1
    assert "index create" in _out(result)
    assert (_store() / DOCS / "manifest.json").is_file()


def test_simple_output_is_one_json_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _define(
        repo,
        _files("acme-gone", "not-there"),
        _files(DOCS, "docs"),
        '[collections]\nuse = ["acme-web"]\n',
    )
    monkeypatch.chdir(repo)

    result = runner.invoke(
        app, ["--log-level", "ERROR", "--simple-output", "init", "--skip-model"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    states = {s["name"]: (s["state"], s["result"]) for s in payload["sources"]}
    assert states == {
        "acme-gone": ("missing", "failed"),
        DOCS: ("missing", "built"),
    }
    assert payload["missing"] == ["acme-web"]


def test_skip_sources_still_names_what_the_store_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)
    _define(repo, _files(DOCS, "docs"), '[collections]\nuse = ["acme-web"]\n')
    monkeypatch.chdir(repo)

    result = runner.invoke(
        app,
        ["--simple-output", "init", "--skip-model", "--skip-sources"],
    )

    assert result.exit_code == 0, _out(result)
    payload = json.loads(result.stdout)
    assert payload["definition"] == str((repo / "indexed.toml").resolve())
    assert payload["missing"] == [DOCS, "acme-web"]
    out = _ok(_init(monkeypatch, repo, "--skip-sources"))
    assert "acme-web" in out and "index create files --collection my-docs" not in out
    assert not (_store() / DOCS).exists()


def test_an_error_without_a_message_names_its_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path)

    def broken(config: object) -> None:
        raise RuntimeError

    monkeypatch.setattr("indexed.core.v2.embedding.local.build_embed_model", broken)

    result = _init(monkeypatch, repo)

    assert result.exit_code == 1
    assert "RuntimeError" in _out(result)


def test_a_stored_confluence_query_matches_its_declaration(tmp_path: Path):
    source = SourceDeclaration(
        name="acme-wiki",
        type="confluence",
        options={"url": "https://acme.atlassian.net/wiki", "query": "space = ENG"},
    )
    stored = {
        "type": "confluenceCloud",
        "baseUrl": "https://acme.atlassian.net/wiki",
        "query": "type=page AND (space = ENG)",
    }

    assert init_sources._compare(source, tmp_path, stored) == (True, [])
    stored["query"] = "type=page AND (space = OPS)"
    assert init_sources._compare(source, tmp_path, stored) == (True, ["query"])


@pytest.mark.parametrize("built", ["", 'refresh = "30m"\n'])
def test_a_changed_refresh_is_not_a_changed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built: str
):
    seed_v2_collection(_store(), "acme-wiki", documents=[{"id": "a", "text": "x"}])
    path = _store() / "acme-wiki" / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    manifest["reader"] = {
        "type": "outline",
        "baseUrl": "https://wiki.example.com",
    }
    path.write_text(json.dumps(manifest), "utf-8")
    wiki = '[sources.acme-wiki]\ntype = "outline"\nurl = "https://wiki.example.com"\n'
    repo = _define(tmp_path / "r", wiki + built)
    assert "acme-wiki: up to date" in _ok(_init(monkeypatch, repo))
    before = path.read_bytes()

    for refresh in ('"6h"', '"off"'):
        _define(repo, wiki + f"refresh = {refresh}\n")
        out = _ok(_init(monkeypatch, repo, "--rebuild-changed"))
        assert "acme-wiki: up to date" in out

    assert path.read_bytes() == before


# --- notion ---------------------------------------------------------------------

PAGE = "11111111-1111-1111-1111-111111111111"
DATABASE = "22222222-2222-2222-2222-222222222222"
SKIPPED = "33333333-3333-3333-3333-333333333333"
WIKI = (
    '[sources.acme-wiki]\ntype = "notion"\n'
    f'pages = ["https://www.notion.so/acme/Home-{PAGE.replace("-", "")}?v=1"]\n'
    f'databases = ["{DATABASE}"]\nexclude = ["{SKIPPED}"]\n'
    f'[sources.acme-wiki.database_filters."{DATABASE.replace("-", "")}"]\n'
    'property = "Status"\n'
)


def _seed_notion(**reader: Any) -> None:
    seed_v2_collection(_store(), "acme-wiki", documents=[{"id": "a", "text": "x"}])
    path = _store() / "acme-wiki" / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    manifest["reader"] = {"type": "notion", **reader}
    path.write_text(json.dumps(manifest), "utf-8")


def test_a_notion_collection_of_the_same_selection_is_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _seed_notion(
        pageIds=[PAGE],
        databaseIds=[DATABASE],
        excludeIds=[SKIPPED],
        databaseFilters={DATABASE: {"property": "Status"}},
    )

    out = _ok(_init(monkeypatch, _define(tmp_path / "r", WIKI)))

    assert "acme-wiki: up to date" in out


def test_a_notion_collection_of_another_selection_is_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _seed_notion(pageIds=None, databaseIds=None, excludeIds=None)
    wiki = f'[sources.acme-wiki]\ntype = "notion"\npages = ["{PAGE}"]\n'

    result = _init(monkeypatch, _define(tmp_path / "r", wiki))

    out = " ".join(_out(result).split())
    assert result.exit_code == 1
    assert "from notion everything shared with the integration;" in out
    assert f"declares notion pages {PAGE}." in out


@pytest.mark.parametrize(
    "key, value",
    [
        ("pageIds", [SKIPPED]),
        ("databaseIds", None),
        ("excludeIds", []),
        ("databaseFilters", {DATABASE: {"property": "Stage"}}),
    ],
)
def test_every_notion_selection_key_decides_the_source(
    tmp_path: Path, key: str, value: object
):
    source = SourceDeclaration(
        name="acme-wiki",
        type="notion",
        options={
            "pages": [PAGE.replace("-", ""), PAGE],
            "databases": [DATABASE],
            "exclude": [SKIPPED],
            "database_filters": {DATABASE: {"property": "Status"}},
        },
    )
    stored = {
        "type": "notion",
        "pageIds": [PAGE],
        "databaseIds": [DATABASE],
        "excludeIds": [SKIPPED],
        "databaseFilters": {DATABASE: {"property": "Status"}},
    }

    assert init_sources._compare(source, tmp_path, stored) == (True, [])
    stored[key] = value
    assert init_sources._compare(source, tmp_path, stored) == (False, [])


# --- checkouts (#494) -----------------------------------------------------------


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _committed(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _write(path / "docs" / "guide.md")
    _define(path, _files(DOCS, "docs"))
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "seed")
    return path


def _worktree(repo: Path, path: Path) -> Path:
    _git(repo, "worktree", "add", "-q", str(path))
    return path


def _versions(name: str) -> dict[str, dict[str, Any]]:
    """The checkout bindings of a managed collection, by worktree root."""
    index = _store() / name / ".checkout-index" / "bindings.json"
    rows = json.loads(index.read_text("utf-8"))["bindings"].values()
    return {f"{row['root']}@{row['ref']}": row for row in rows}


def _generation_reader(name: str, row: dict[str, Any]) -> dict[str, Any]:
    path = _store() / name / ".checkout-index" / row["generation"] / name
    return json.loads((path / "manifest.json").read_text("utf-8"))["reader"]


def _search(monkeypatch: pytest.MonkeyPatch, cwd: Path) -> dict[str, Any]:
    monkeypatch.chdir(cwd)
    result = runner.invoke(
        app, ["--log-level", "ERROR", "--simple-output", "search", "penguin"]
    )
    reset_simple_output()  # the flag outlives the invocation in-process
    assert result.exit_code == 0, _out(result)
    return json.loads(result.stdout)


def test_each_worktree_builds_its_own_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    first = _versions(DOCS)
    linked = _worktree(repo, tmp_path / "linked")

    out = _ok(_init(monkeypatch, linked))

    versions = _versions(DOCS)
    assert len(first) == 1 and len(versions) == 2
    assert first.items() <= versions.items()
    assert "built" in out
    assert _search(monkeypatch, linked)["documents"]
    assert _search(monkeypatch, repo)["documents"]
    assert "up to date" in _ok(_init(monkeypatch, linked))
    assert _versions(DOCS) == versions


def test_a_switched_branch_is_built_on_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    _git(repo, "checkout", "-qb", "topic")

    _ok(_init(monkeypatch, repo))

    assert len(_versions(DOCS)) == 2


def test_a_stale_version_is_left_for_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    before = _versions(DOCS)
    _write(repo / "docs" / "more.md")

    out = _ok(_init(monkeypatch, repo))

    assert f"indexed index update {DOCS}" in out
    assert _versions(DOCS) == before


def test_a_changed_managed_source_is_rebuilt_on_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _write(repo / "docs" / "draft.md")
    _ok(_init(monkeypatch, repo))
    before = _versions(DOCS)
    _define(repo, _files(DOCS, "docs", 'exclude = ["draft"]'))

    assert "--rebuild-changed" in _ok(_init(monkeypatch, repo))
    assert _versions(DOCS) == before
    _ok(_init(monkeypatch, repo, "--rebuild-changed"))

    (row,) = _versions(DOCS).values()
    assert _generation_reader(DOCS, row)["excludePatterns"] == ["draft"]
    assert _manifest(DOCS)["reader"]["excludePatterns"] == ["draft"]
    assert "up to date" in _ok(_init(monkeypatch, repo))


def test_a_failed_managed_rebuild_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    before = _versions(DOCS), _manifest(DOCS)
    _define(repo, _files(DOCS, "docs", 'exclude = ["guide"]'))

    def broken(config: object) -> None:
        raise RuntimeError("embedding broke")

    monkeypatch.setattr("indexed.core.v2.embedding.local.build_embed_model", broken)

    result = _init(monkeypatch, repo, "--rebuild-changed")

    assert result.exit_code == 1 and "embedding broke" in _out(result)
    assert (_versions(DOCS), _manifest(DOCS)) == before


def test_a_clone_of_the_same_remote_builds_its_own_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    origin = _committed(tmp_path / "origin")
    for name in ("a", "b"):
        _git(tmp_path, "clone", "-q", str(origin), str(tmp_path / name))
    _ok(_init(monkeypatch, tmp_path / "a"))

    _ok(_init(monkeypatch, tmp_path / "b"))

    assert len(_versions(DOCS)) == 2


def test_an_unrelated_repository_cannot_take_a_managed_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _ok(_init(monkeypatch, _committed(tmp_path / "one")))
    before = _versions(DOCS)

    result = _init(monkeypatch, _committed(tmp_path / "two"), "--rebuild-changed")

    assert result.exit_code == 1 and "conflict" in _out(result)
    assert _versions(DOCS) == before


def test_a_checkout_without_a_version_is_not_reported_as_fine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _write(repo / "docs" / "draft.md")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "draft")
    _ok(_init(monkeypatch, repo))
    before = _versions(DOCS)
    linked = _worktree(repo, tmp_path / "linked")
    _define(linked, _files(DOCS, "docs", 'exclude = ["draft"]'))

    result = _init(monkeypatch, linked)

    assert result.exit_code == 1
    assert "no version" in _out(result) and "--rebuild-changed" in _out(result)
    assert _versions(DOCS) == before
    _ok(_init(monkeypatch, linked, "--rebuild-changed"))
    assert len(_versions(DOCS)) == 2


def test_search_references_expand_in_a_managed_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    monkeypatch.setenv("COLUMNS", "1000")
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    picks = iter(["0", "expand", "reference", "quit"])
    monkeypatch.setattr(prompts, "select", lambda *a, **kw: next(picks))

    result = runner.invoke(
        app, ["--log-level", "ERROR", "index", "search", "penguin", "-i"]
    )

    out = _ok(result)
    (generation,) = [row["generation"] for row in _versions(DOCS).values()]
    token = out.split("Next indexed index expand ")[1].split()[0]
    assert decode_reference(token).generation == generation
    assert f"indexed index expand {token}" in out.split("Next ")[1]
    assert "stale" not in out.lower() and "penguin migration survey" in out
    expanded = runner.invoke(
        app, ["--log-level", "ERROR", "index", "expand", token, "--json"]
    )
    assert "penguin migration survey" in _ok(expanded)
    assert next(picks, None) is None


@pytest.mark.parametrize("machine", [True, False])
def test_an_interrupted_managed_watch_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: bool
):
    repo = _committed(tmp_path / "repo")
    _ok(_init(monkeypatch, repo))
    _write(repo / "docs" / "more.md")

    def interrupt(*args: Any, **kwargs: Any) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(_checkout_index, "update_checkout", interrupt)
    root = ["--output", "json"] if machine else []

    result = runner.invoke(
        app, ["--log-level", "ERROR", *root, "index", "watch", DOCS, "--once"]
    )

    if not machine:
        assert "Stopped watching." in _ok(result)
        return
    document = json.loads(result.stdout)
    assert (result.exit_code, document["exit_code"], document["ok"]) == (
        130,
        130,
        False,
    )
    assert [error["code"] for error in document["errors"]] == ["cancelled"]
