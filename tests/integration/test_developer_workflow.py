"""One logical collection cannot answer from another checkout generation."""

import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from typer.testing import CliRunner

from indexed.cli.app import app
from scripts.developer_eval_workflows import _seed, _source, check_hit


def test_cli_checkout_handles(tmp_path, monkeypatch):
    from llama_index.core.embeddings import MockEmbedding
    from indexed.config import reload

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("INDEXED__DEVELOPER__HISTORY", "true")
    monkeypatch.setenv("INDEXED__DEVELOPER__SEMANTIC_HISTORY", "true")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    reload()
    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    _seed(repo, dict(os.environ))
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked), "topic"], cwd=repo, check=True
    )
    runner = CliRunner()

    def cli(tree, *args, ok=True):
        monkeypatch.chdir(tree)
        result = runner.invoke(app, ["--simple-output", "index", *args])
        if (result.exit_code == 0) != ok:
            raise AssertionError(result.stdout + result.stderr + repr(result.exception))
        return result.stdout

    ages = {}

    def lookup(tree, expected):
        payload = json.loads(
            cli(tree, "search", "lookup", "--collection", "checkout", "--json")
        )
        check_hit(payload, expected)
        assert Path(payload["documents"][0]["path"]) == tree / "api.py"
        ages[expected] = payload["sources"][0]["refreshed_at"]
        return payload["documents"][0]["hits"][0]

    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=MockEmbedding(embed_dim=8),
    ):
        cli(
            repo,
            "create",
            "files",
            "--path",
            str(repo),
            "--collection",
            "checkout",
            "--checkout-index",
            "--include",
            "api[.]py",
            "--no-cache",
        )
        stored = home / ".indexed/data/collections/checkout/storage/docstore.json"
        assert b"lookup" not in stored.read_bytes()
        original = lookup(repo, "main")
        assert (
            original["history"][0]["commit"]
            == subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True
            ).strip()
        )
        expanded = json.loads(cli(repo, "expand", original["ref"], "--json"))
        assert "main" in json.dumps(expanded)
        assert expanded["document"]["refreshed_at"] == ages["main"]
        query = (
            "history",
            "search",
            "Fixture",
            "--semantic",
            "-c",
            "checkout",
            "--json",
        )
        answer = json.loads(cli(repo, *query))
        assert answer["coverage"]["ranges"] == 1
        entry = answer["results"][0]
        assert entry["author"] == "Fixture"
        assert entry["start_line"] == 1 and entry["end_line"] == 2
        opened = json.loads(
            cli(repo, "history", "open", entry["handle"], "-c", "checkout", "--json")
        )
        assert opened["diff"] == _source("main").rstrip()
        assert lookup(repo, "main") == original
        cli(linked, "update", "checkout")
        cli(
            linked,
            "history",
            "open",
            entry["handle"],
            "-c",
            "checkout",
            "--json",
            ok=False,
        )
        topic = lookup(linked, "topic")
        cli(linked, "expand", original["ref"], "--json", ok=False)
        (linked / "api.py").write_text(_source("dirty"))
        rejected = json.loads(
            cli(linked, "search", "lookup", "--collection", "checkout", "--json")
        )
        assert (
            rejected["documents"] == []
            and "stale" in rejected["collection_errors"][0]["error"]
        )
        assert "refreshed_at" not in rejected["sources"][0]
        cli(linked, "expand", topic["ref"], "--json", ok=False)
        cli(linked, "update", "checkout")
        changed = lookup(linked, "dirty")
        assert not changed.get("history")
        cli(linked, "expand", topic["ref"], "--json", ok=False)
        main_age = ages["main"]
        assert lookup(repo, "main")["ref"] == original["ref"]
        # Each checkout states the age of its own index, not of the first build.
        assert ages["main"] == main_age < ages["topic"] < ages["dirty"]
