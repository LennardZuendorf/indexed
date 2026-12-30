"""``init`` and a scoped ``index update`` under ``--output json``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli import init_remote
from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output

pytestmark = pytest.mark.indexed

runner = CliRunner()

FILES = '[sources.mine]\ntype = "files"\npath = "."\n'
CONFLUENCE = (
    '[sources.wiki]\ntype = "confluence"\nurl = "https://wiki.harbor.example"\n'
    'query = "space = HB"\n'
)


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CONF_TOKEN", "conf-secret-3")
    reset_simple_output()
    yield
    reset_simple_output()


def _repo(path: Path, definition: str = "") -> Path:
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (path / "guide.md").write_text("# penguin migration survey\n", encoding="utf-8")
    if definition:
        (path / "indexed.toml").write_text(
            f"version = 2\n\n{definition}", encoding="utf-8"
        )
    return path


def _commit(repo: Path) -> Path:
    """A real commit, so ``init`` builds a checkout-managed collection."""
    (repo / ".git" / "HEAD").unlink()
    (repo / ".git").rmdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return repo


def _json(
    monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str
) -> tuple[int, dict[str, Any]]:
    monkeypatch.chdir(cwd)
    reset_simple_output()
    result = runner.invoke(app, ["--output", "json", *args])
    # ``loads`` refuses a second document or stray text.
    return result.exit_code, json.loads(result.stdout)


def test_writing_a_definition_is_one_document(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "acme")

    code, document = _json(
        monkeypatch, repo, "init", "--skip-model", "--write-definition"
    )

    assert code == 0, document
    assert document["data"]["sources"][0]["result"] == "built"
    assert document["store"]["definition"] == str(repo / "indexed.toml")
    assert document["warnings"] == [] and document["errors"] == []


def test_a_refused_definition_is_a_usage_error(tmp_path, monkeypatch):
    folder = tmp_path / "plain"
    folder.mkdir()

    code, document = _json(
        monkeypatch, folder, "init", "--skip-model", "--write-definition"
    )

    assert code == 2
    assert document["errors"][0]["code"] == "usage_error"


def test_an_untrusted_host_is_refused_without_asking(tmp_path, monkeypatch):
    monkeypatch.setattr(
        init_remote.prompts, "confirm", lambda *a, **k: pytest.fail("asked")
    )
    repo = _repo(tmp_path / "r", CONFLUENCE)

    code, document = _json(monkeypatch, repo, "init", "--skip-model")

    assert code == 1
    assert "--trust-host wiki.harbor.example" in document["errors"][0]["message"]
    assert "conf-secret-3" not in json.dumps(document)


def test_a_secret_in_a_build_failure_is_masked(tmp_path, monkeypatch):
    def leak(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("rejected token=ghp_abcdefghij0123456789")

    monkeypatch.setattr(init_remote, "build", leak)

    code, document = _json(
        monkeypatch, _repo(tmp_path / "r", CONFLUENCE), "init", "--skip-model"
    )

    assert code == 1
    assert "ghp_abcdefghij0123456789" not in json.dumps(document)


def test_skipped_sources_are_listed_and_warned(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "r", FILES)

    code, document = _json(monkeypatch, repo, "init", "--skip-model", "--skip-sources")

    assert code == 0, document
    assert document["data"]["missing"] == ["mine"]
    assert [w["code"] for w in document["warnings"]] == ["collection_unavailable"]


def test_a_scoped_update_and_all(tmp_path, monkeypatch):
    other = _commit(_repo(tmp_path / "other", FILES.replace("mine", "theirs")))
    assert _json(monkeypatch, other, "init", "--skip-model")[0] == 0
    repo = _commit(_repo(tmp_path / "r", FILES))
    assert _json(monkeypatch, repo, "init", "--skip-model")[0] == 0

    code, scoped = _json(monkeypatch, repo, "index", "update")
    assert code == 0, scoped
    assert [c["name"] for c in scoped["data"]["collections"]] == ["mine"]
    assert scoped["data"]["left_alone"] == 1

    code, whole = _json(monkeypatch, repo, "index", "update", "--all")
    assert "left_alone" not in whole["data"]
    assert whole["data"].get("read_only") == ["theirs"], whole
    assert [w["code"] for w in whole["warnings"]] == ["read_only"]

    code, named = _json(monkeypatch, repo, "index", "update", "theirs")
    assert code == 1
    assert named["errors"][0]["code"] == "collection_unavailable"

    code, both = _json(monkeypatch, repo, "index", "update", "mine", "--all")
    assert code == 1
    assert both["errors"][0]["code"] == "usage_error"


def test_ctrl_c_at_the_trust_question_stops_the_run(tmp_path, monkeypatch):
    import questionary

    class Stopped:
        def unsafe_ask(self) -> bool:
            raise KeyboardInterrupt

    monkeypatch.setattr(init_remote.prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(questionary, "confirm", lambda *a, **k: Stopped())
    monkeypatch.chdir(_repo(tmp_path / "r", CONFLUENCE))

    result = runner.invoke(app, ["init", "--skip-model"])

    assert result.exit_code == 130, result.stdout
