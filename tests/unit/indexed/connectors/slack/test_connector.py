import functools
import json
import tomllib
from pathlib import Path

import pytest
from dotenv import dotenv_values

from indexed.cli.composition import (
    build_connector,
    make_manifest_factory,
    register_app_config,
    resolve_collections_context,
)
from indexed.config import ConfigurationError, get_config
from indexed.config.service import reload
from indexed.connectors.slack import connector as connector_module
from indexed.connectors.slack.connector import SlackConnector
from indexed.connectors.slack.slack_reader import SlackReader
from indexed.core import engine
from indexed.core.errors import CoreV2Error, UnsafeDeletionError
from indexed.protocols import Manifest, SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding

from .fake_slack import FakeSlack

_TOKEN = "xoxb-secret-token"


@pytest.fixture
def fake(monkeypatch, tmp_path) -> FakeSlack:
    # Other tests write to the session-wide sandbox config; bind() validates it all.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    reload()
    fake = FakeSlack()
    monkeypatch.setenv("SLACK_TOKEN", _TOKEN)
    monkeypatch.setattr(
        connector_module,
        "SlackReader",
        functools.partial(
            SlackReader,
            transport=fake.transport,
            sleep=lambda _: None,
            clock=fake.time,
        ),
    )
    return fake


class Collection:
    """One Slack collection, driven through the engine facade."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def directory(self) -> Path:
        return self.path / "chat"

    def create(self, **options) -> None:
        config = get_config()
        register_app_config(config)
        for key, value in options.items():
            config.set_overlay(f"sources.slack.{key}", value)
        source = SourceConfig(name="chat", type="slack", base_url_or_path="")
        engine.create(
            [source],
            collections_path=str(self.path),
            connector_factory=lambda cfg: build_connector(cfg, config),
        )
        config.clear_overlay()

    def update(self, *, allow_deletions: bool = False) -> None:
        source = SourceConfig(name="chat", type="slack", base_url_or_path="")
        engine.update(
            [source],
            collections_path=str(self.path),
            manifest_factory=make_manifest_factory(
                resolve_collections_context(workspace=self.path)
            ),
            allow_deletions=allow_deletions,
        )

    def results(self) -> list[dict]:
        found = engine.search(
            "anything",
            max_docs=100,
            max_chunks=500,
            include_all_chunks=True,
            collections_path=str(self.path),
        )["chat"]
        return found["results"]

    def texts(self) -> dict[str, str]:
        return {r["id"]: json.dumps(r) for r in self.results()}

    def manifest(self) -> dict:
        return json.loads((self.directory / "manifest.json").read_text())

    def snapshot(self) -> dict[str, bytes]:
        return {
            str(p.relative_to(self.directory)): p.read_bytes()
            for p in self.directory.rglob("*")
            if p.is_file()
        }


@pytest.fixture
def collection(tmp_path):
    with mock_embedding():
        yield Collection(tmp_path / "collections")


def test_create_search_edit_delete_update(fake, collection):
    channel = fake.add_channel("general")
    author = fake.add_user("Ada")
    root = fake.post(channel, "How do we rotate the key?", user=author)
    fake.post(channel, "Run the rotate job monthly.", user=author, thread_ts=root)
    edited = fake.post(channel, "old words", user=author, ts="1767400000.000100")
    doomed = fake.post(channel, "Should we move?", user=author)
    fake.post(channel, "No.", user=author, thread_ts=doomed)

    collection.create(channels=["general"])

    thread = f"slack:{channel}:{root}"
    found = {r["id"]: r for r in collection.results()}
    assert "Run the rotate job monthly." in json.dumps(found[thread])
    assert found[thread]["url"] == (
        f"https://acme.slack.com/archives/{channel}/p{root.replace('.', '')}"
    )
    assert f"slack:{channel}:{doomed}" in found
    reader = collection.manifest()["reader"]
    assert (reader["type"], reader["channelIds"]) == ("slack", [channel])

    fake.edit(channel, edited, "new words")
    for ts in list(fake.messages[channel]):
        if fake.messages[channel][ts].get("thread_ts") == doomed:
            fake.expire(channel, ts)
    fake.expire(channel, doomed)
    fake.channels[channel]["name"] = "renamed"
    collection.update()

    texts = collection.texts()
    assert f"slack:{channel}:{doomed}" not in texts
    assert "new words" in "".join(texts.values())
    assert "old words" not in "".join(texts.values())
    assert "#renamed" in "".join(texts.values())


def test_deleting_every_message_empties_the_collection(fake, collection):
    channel = fake.add_channel("general")
    ts = fake.post(channel, "only one")
    collection.create(channels=["general"])

    fake.expire(channel, ts)
    collection.update(allow_deletions=True)

    assert collection.manifest()["numberOfDocuments"] == 0


def test_an_empty_read_refuses_instead_of_emptying_the_collection(fake, collection):
    """A snapshot read that returns nothing is a suspect read, not an empty source.

    Slack is the only snapshot connector: whatever the read does not yield is
    deleted. A window that moved on, or a token that can no longer read the
    channel, therefore looked exactly like "the source is now empty" and emptied
    the collection silently (#525). The refusal leaves the index byte-identical.
    """
    channel = fake.add_channel("general")
    root = fake.post(channel, "How do we rotate the key?")
    fake.post(channel, "Run the rotate job monthly.", thread_ts=root)
    collection.create(channels=["general"])
    before = collection.snapshot()

    for ts in list(fake.messages[channel]):
        fake.expire(channel, ts)

    with pytest.raises(UnsafeDeletionError, match="the source returned no documents"):
        collection.update()

    assert collection.snapshot() == before
    assert collection.manifest()["numberOfDocuments"] == 1
    assert "Run the rotate job monthly." in "".join(collection.texts().values())

    # The flag is the decision, and it is still confirmed with the source.
    collection.update(allow_deletions=True)
    assert collection.manifest()["numberOfDocuments"] == 0


@pytest.mark.parametrize("failure", ["invalid_auth", "not_in_channel"])
def test_failed_update_leaves_the_collection_unchanged(fake, collection, failure):
    first = fake.add_channel("general")
    second = fake.add_channel("random")
    fake.post(first, "keep me")
    fake.post(second, "keep me too")
    collection.create(channels=["general", "random"])
    before = collection.snapshot()

    fake.messages[first].clear()
    if failure == "not_in_channel":
        fake.channels[second]["is_member"] = False
    else:
        fake.queue(
            "conversations.history", {"ok": True, "messages": [], "has_more": False}
        )
        fake.queue("conversations.history", {"ok": False, "error": failure})

    with pytest.raises(CoreV2Error, match=failure):
        collection.update()

    assert collection.snapshot() == before


def test_govslack_url_and_chunk_size_are_replayed(fake, collection):
    channel = fake.add_channel("general")
    fake.post(channel, "hello")
    collection.create(
        channels=["general"],
        url="https://slack-gov.com/api",
        max_chunk_tokens=128,
    )
    fake.requests.clear()

    collection.update()

    assert {r.url.host for r in fake.requests} == {"slack-gov.com"}
    reader = collection.manifest()["reader"]
    assert reader["apiUrl"] == "https://slack-gov.com/api"
    assert reader["maxChunkTokens"] == 128


def test_update_replays_the_limits(fake, collection):
    channel = fake.add_channel("general")
    for text in ("first", "second"):
        root = fake.post(channel, text)
        fake.post(channel, "answer", thread_ts=root)
    collection.create(channels=["general"], max_age_days=0, max_threads=1)
    fake.now += 4000 * 86400

    collection.update()

    reader = collection.manifest()["reader"]
    assert (reader["maxAgeDays"], reader["maxThreads"]) == (0, 1)
    (text,) = collection.texts().values()
    assert "second" in text


def test_a_thread_that_ages_out_leaves_the_index(fake, collection):
    channel = fake.add_channel("general")
    old = fake.post(channel, "old question")
    fake.post(channel, "old answer", thread_ts=old)
    fake.now += 20 * 86400
    new = fake.post(channel, "new question", ts=f"{fake.now - 60}.000100")
    fake.post(channel, "new answer", thread_ts=new, ts=f"{fake.now - 30}.000100")
    collection.create(channels=["general"], max_age_days=40)
    assert len(collection.texts()) == 2

    fake.now += 20 * 86400
    collection.update()

    assert list(collection.texts()) == [f"slack:{channel}:{new}"]


def test_cli_limit_flags_reach_the_manifest(fake, tmp_path):
    fake.post(fake.add_channel("general"), "hello")

    with mock_embedding():
        result = _cli(
            "create",
            "slack",
            "-ch",
            "general",
            "--max-age-days",
            "30",
            "--max-threads",
            "0",
            "--no-cache",
        )

    assert result.exit_code == 0, result.output
    manifest = tmp_path / ".indexed/data/collections/slack/manifest.json"
    reader = json.loads(manifest.read_text())["reader"]
    assert (reader["maxAgeDays"], reader["maxThreads"]) == (30, 0)


def _manifest(**reader) -> Manifest:
    return Manifest.from_disk(
        {
            "collectionName": "chat",
            "updatedTime": "2026-01-01T00:00:00+00:00",
            "lastModifiedDocumentTime": "2026-01-01T00:00:00+00:00",
            "numberOfDocuments": 0,
            "numberOfChunks": 0,
            "reader": {"type": "slack", **reader},
            "indexers": [],
        }
    )


@pytest.mark.parametrize("reader", [{}, {"channelIds": []}])
def test_manifest_without_channel_ids_raises(fake, reader):
    with pytest.raises(ConfigurationError, match="channelIds"):
        SlackConnector.from_manifest(
            _manifest(**reader), get_config(), storage_path="x"
        )


def test_from_manifest_is_a_snapshot_run(fake):
    run = SlackConnector.from_manifest(
        _manifest(channelIds=["C1"]), get_config(), storage_path="x"
    )

    assert run.snapshot
    assert run.deletions == []


def test_from_config_makes_no_call(fake):
    config = get_config()
    config.set_overlay("sources.slack.channels", ["general"])

    connector = SlackConnector.from_config(config)

    assert connector.connector_type == "slack"
    assert connector.converter is not None
    assert fake.requests == []


def test_from_config_without_channels_raises(fake):
    with pytest.raises(ConfigurationError, match="--channel"):
        SlackConnector.from_config(get_config())


def test_config_spec_marks_only_the_token_secret():
    spec = SlackConnector.config_spec()

    assert [name for name, item in spec.items() if item["secret"]] == ["token"]
    assert spec["channels"]["required"]


def _cli(*args: str, **kwargs):
    from typer.testing import CliRunner

    from indexed.cli.app import app

    return CliRunner().invoke(app, ["index", *args], catch_exceptions=False, **kwargs)


def _indexed_channels(tmp_path: Path) -> list[str]:
    manifest = tmp_path / ".indexed/data/collections/slack/manifest.json"
    return json.loads(manifest.read_text())["reader"]["channels"]


@pytest.mark.parametrize("flag", ["--channel", "-ch"])
def test_cli_repeated_channel_flags(fake, tmp_path, flag):
    for name in ("general", "random"):
        fake.post(fake.add_channel(name), "hello")

    with mock_embedding():
        result = _cli("create", "slack", flag, "general", flag, "#random", "--no-cache")

    assert result.exit_code == 0, result.output
    assert _indexed_channels(tmp_path) == ["general", "random"]


def test_cli_prompts_for_channels_and_token_saved_only_in_env(
    fake, tmp_path, monkeypatch
):
    for name in ("general", "random"):
        fake.post(fake.add_channel(name), "hello")
    monkeypatch.delenv("SLACK_TOKEN")
    monkeypatch.setattr("indexed.cli.utils.prompts.can_prompt", lambda: True)
    monkeypatch.setattr("indexed.cli.utils.prompts.secret", lambda *a, **k: _TOKEN)
    monkeypatch.setattr(
        "indexed.cli.utils.prompts.text", lambda *a, **k: "#general, random,"
    )

    with mock_embedding():
        result = _cli("create", "slack", "--no-cache")

        assert result.exit_code == 0, result.output
        assert _indexed_channels(tmp_path) == ["general", "random"]
        envs = list(tmp_path.rglob(".env"))
        assert [dotenv_values(p).get("SLACK_TOKEN") for p in envs] == [_TOKEN]
        for path in tmp_path.rglob("*"):
            if path.is_file() and path.name != ".env":
                assert _TOKEN.encode() not in path.read_bytes(), path
        for path in tmp_path.rglob("*.toml"):
            assert "slack" not in tomllib.loads(path.read_text()).get("sources", {})

        # A later update in a new process reads the token back from .env.
        monkeypatch.delenv("SLACK_TOKEN")
        reload()
        SlackConnector.from_manifest(
            _manifest(channelIds=["C1"]), get_config(), storage_path="x"
        )


def test_cli_empty_channel_prompt_exits(fake, tmp_path, monkeypatch):
    monkeypatch.setattr("indexed.cli.utils.prompts.can_prompt", lambda: True)
    monkeypatch.setattr("indexed.cli.utils.prompts.text", lambda *a, **k: " , ")

    result = _cli("create", "slack")

    assert result.exit_code == 1
    assert "At least one channel is required" in result.output
    assert not (tmp_path / ".indexed/data/collections/slack").exists()


def test_cli_has_no_token_flag(fake):
    from typer.testing import CliRunner

    from indexed.cli.app import app

    result = CliRunner().invoke(app, ["index", "create", "slack", "--token", "x"])

    assert result.exit_code == 2


def test_canvas_update_and_the_replayed_file_option(fake, collection):
    channel = fake.add_channel("general")
    canvas = fake.add_canvas(channel, "<p>the depot code is teal</p>")
    collection.create(channels=["general"])

    document = f"slack:{channel}:canvas:{canvas['id']}"
    assert "depot code is teal" in collection.texts()[document]
    assert collection.manifest()["reader"]["includeFiles"] is True

    fake.files.clear()
    fake.channels[channel]["properties"] = {}
    # Emptied to nothing is the shape the snapshot guard refuses: an empty read is
    # a suspect read unless the person says it is the source (#525).
    collection.update(allow_deletions=True)

    assert collection.results() == []


def test_update_replays_no_include_files(fake, collection):
    channel = fake.add_channel("general")
    fake.add_canvas(channel, "<p>hidden</p>")
    fake.post(channel, "hello")
    collection.create(channels=["general"], include_files=False)

    collection.update()

    assert collection.manifest()["reader"]["includeFiles"] is False
    assert fake.downloads() == []
