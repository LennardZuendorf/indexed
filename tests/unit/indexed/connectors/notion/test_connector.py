import functools
import json
from pathlib import Path

import httpx
import pytest

from indexed.cli.composition import (
    build_connector,
    make_manifest_factory,
    register_app_config,
    resolve_collections_context,
)
from indexed.config import get_config
from indexed.connectors.notion import connector as connector_module
from indexed.connectors.notion.connector import NotionConnector
from indexed.connectors.notion.notion_document_reader import (
    NotionAPIError,
    NotionDocumentReader,
)
from indexed.core import engine
from indexed.protocols import Manifest, SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding

from .fake_notion import FakeNotion

_TOKEN = "secret-token"


@pytest.fixture
def fake(monkeypatch) -> FakeNotion:
    fake = FakeNotion()
    monkeypatch.setenv("NOTION_TOKEN", _TOKEN)
    monkeypatch.setattr(
        connector_module,
        "NotionDocumentReader",
        functools.partial(NotionDocumentReader, transport=fake.transport),
    )
    monkeypatch.setattr("indexed.utils.retry.time.sleep", lambda _: None)
    return fake


class Collection:
    """One Notion collection, driven through the engine facade."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def directory(self) -> Path:
        return self.path / "wiki"

    def create(self, **options) -> None:
        config = get_config()
        register_app_config(config)
        for key, value in options.items():
            config.set_overlay(f"sources.notion.{key}", value)
        source = SourceConfig(name="wiki", type="notion", base_url_or_path="")
        engine.create(
            [source],
            collections_path=str(self.path),
            connector_factory=lambda cfg: build_connector(cfg, config),
        )
        config.clear_overlay()

    def update(self) -> None:
        source = SourceConfig(name="wiki", type="notion", base_url_or_path="")
        engine.update(
            [source],
            collections_path=str(self.path),
            manifest_factory=make_manifest_factory(
                resolve_collections_context(workspace=self.path)
            ),
        )

    def texts(self) -> dict[str, str]:
        """The indexed text of each page that search returns."""
        found = engine.search(
            "anything",
            max_docs=100,
            max_chunks=500,
            include_all_chunks=True,
            collections_path=str(self.path),
        )["wiki"]["results"]
        return {r["id"]: json.dumps(r) for r in found}

    def state(self) -> dict:
        return json.loads((self.directory / "notion_state.json").read_text())


@pytest.fixture
def collection(tmp_path):
    with mock_embedding():
        yield Collection(tmp_path / "collections")


def fetched(fake) -> list[str]:
    """Ids whose markdown was requested since the log was last cleared."""
    return [
        r.url.path.split("/")[-2]
        for r in fake.requests
        if r.url.path.endswith("/markdown")
    ]


def test_update_fetches_only_the_edited_page(fake, collection):
    root = fake.add_page("Root", markdown="root text")
    edited = fake.add_page("Edited", parent=root, markdown="old words")
    trashed = fake.add_page("Trashed", parent=root, markdown="bin")
    unshared = fake.add_page("Unshared", parent=root, markdown="gone")
    hidden = fake.add_page("Hidden", parent=root, markdown="quiet")
    fake.markdown[root] = f'<page url="{fake.objects[hidden]["url"]}">Hidden</page>'
    fake.add_comment(root, "a remark")

    collection.create()

    assert set(collection.texts()) == {root, edited, trashed, unshared, hidden}
    assert "a remark" in collection.texts()[root]
    assert collection.state()["pages"][root]["children"] == [hidden]

    fake.edit(edited, markdown="new words")
    fake.trash(trashed)
    fake.unshare(unshared)
    fake.hide_from_search(hidden)
    fake.requests.clear()
    collection.update()

    assert fetched(fake) == [edited]
    texts = collection.texts()
    assert set(texts) == {root, edited, hidden}
    assert "new words" in texts[edited]
    assert set(collection.state()["pages"]) == {root, edited, hidden}

    fake.requests.clear()
    collection.update()

    assert fetched(fake) == []


def test_shown_titles_cover_ancestors_and_relation_targets(fake, collection):
    root = fake.add_page("Root")
    target = fake.add_page("Target")
    child = fake.add_page(
        "Child",
        parent=root,
        properties={
            "Blocks": {
                "id": "rel",
                "type": "relation",
                "relation": [{"id": target}],
                "has_more": True,
            }
        },
    )

    collection.create()

    record = collection.state()["pages"][child]
    assert record["shown_titles"] == {root: "Root", target: "Target"}
    assert record["ancestors"] == [root]
    assert "Parent path: Root" in collection.texts()[child]
    assert "Blocks: [Target]" in collection.texts()[child]

    fake.edit(target, title="Renamed")
    fake.requests.clear()
    collection.update()

    assert sorted(fetched(fake)) == sorted([target, child])
    assert "Blocks: [Renamed]" in collection.texts()[child]


def test_reader_details_hold_no_token(fake, collection):
    fake.add_page("a", markdown="text")

    collection.create()
    collection.update()

    for path in collection.directory.rglob("*"):
        if path.is_file():
            assert _TOKEN not in path.read_text(errors="ignore"), path
    manifest = json.loads((collection.directory / "manifest.json").read_text())
    assert manifest["reader"]["type"] == "notion"
    assert manifest["reader"]["pageIds"] is None
    assert manifest["reader"]["includeAttachments"] is True
    assert collection.state()["workspace"] == fake.workspace_id


def test_failed_page_keeps_old_entry_and_is_retried(fake, collection):
    other = fake.add_page("Other", markdown="fine")
    broken = fake.add_page("Broken", markdown="first words")
    collection.create()
    before = collection.state()["pages"][broken]

    fake.edit(broken, markdown="second words")
    new = fake.add_page("New", markdown="fresh")
    fake.fail(f"{broken}/markdown", 500, "internal_server_error", times=6)
    fake.fail(f"{new}/markdown", 500, "internal_server_error", times=6)
    collection.update()

    assert "first words" in collection.texts()[broken]
    pages = collection.state()["pages"]
    assert set(pages) == {other, broken}
    # Kept, with the edit stamp blanked so it cannot pass for up to date.
    assert pages[broken] == {**before, "last_edited_time": ""}

    fake.requests.clear()
    collection.update()

    assert sorted(fetched(fake)) == sorted([broken, new])
    assert "second words" in collection.texts()[broken]
    assert "fresh" in collection.texts()[new]


@pytest.mark.parametrize("status,code", [(429, "rate_limited"), (401, "unauthorized")])
def test_rate_limit_and_bad_token_abort_the_run(fake, collection, status, code):
    page = fake.add_page("a", markdown="first words")
    collection.create()
    state = collection.state()

    fake.edit(page, markdown="second words")
    fake.fail(f"{page}/markdown", status, code, times=6)
    with pytest.raises(Exception, match=code):
        collection.update()

    assert collection.state() == state
    assert "first words" in collection.texts()[page]


def test_truncated_markdown_fetches_subtrees(fake, collection):
    page = fake.add_page("Long")
    deep = fake.add_block("toggle", parent=page, markdown="deepest words")
    part = fake.add_block(
        "toggle",
        parent=page,
        markdown=f'middle words\n\n<unknown url="x#{_hex(deep)}" alt="toggle"/>',
    )
    lost = fake.add_block("toggle", parent=page)
    fake.unshare(lost)
    fake.markdown[page] = (
        f'start words\n\n<unknown url="x#{_hex(part)}" alt="toggle"/>\n\nend words'
    )
    fake.unknown[page] = [part, lost]
    fake.unknown[part] = [deep]

    collection.create()

    text = collection.texts()[page]
    order = ["start words", "middle words", "deepest words", "end words"]
    positions = [text.index(words) for words in order]
    assert positions == sorted(positions)


def test_link_preview_url_is_resolved(fake, collection):
    url = "https://github.com/acme/app/pull/7"
    page = fake.add_page("Links")
    preview = fake.add_block("link_preview", parent=page, url=url)
    fake.markdown[page] = (
        f'See <unknown url="{fake.objects[page]["url"]}#{_hex(preview)}" '
        'alt="link_preview"/> here'
    )

    collection.create()

    assert f"({url})" in collection.texts()[page]
    assert "acme/app#7" in collection.texts()[page]


def _hex(id: str) -> str:
    return id.replace("-", "")


def test_attachment_download_has_no_token_and_respects_size(fake):
    small = fake.add_file("notes.txt", b"attached words")
    big = fake.add_file("big.txt", b"x" * (1024 * 1024 + 1))
    video = fake.add_file("clip.mp4", b"\x00\x01binary")
    image = fake.add_file("shot", b"plain")
    page = fake.add_page(
        "a",
        markdown=(
            f'<file source="{small}">Notes</file>\n'
            f'<file source="{big}">Big</file>\n'
            f'<video source="{video}">Clip</video>\n'
            f"![a shot]({image})\n"
            f"![again]({image})\n"
            '<file source="file:///etc/passwd">Local</file>\n'
        ),
    )
    reader = NotionDocumentReader(
        _TOKEN, max_attachment_size_mb=1, transport=fake.transport
    )

    [doc] = reader.read_all_documents()

    assert doc["page"]["id"] == page
    assert [a["filename"] for a in doc["attachments"]] == ["notes.txt", "shot"]
    downloads = [r for r in fake.requests if r.url.host == "files.notion.test"]
    assert len(downloads) == 4  # each http URL once
    for request in downloads:
        assert "authorization" not in request.headers
        assert "notion-version" not in request.headers
        assert _TOKEN not in str(request.headers)


def test_attachment_redirect_followed_and_failure_skipped(fake):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host != "cdn.test":
            return fake.transport.handler(request)
        if request.url.path == "/moved.txt":
            return httpx.Response(302, headers={"location": "https://cdn.test/a.txt"})
        if request.url.path == "/a.txt":
            return httpx.Response(200, content=b"moved words")
        if request.url.path == "/endless.txt":  # no content-length to trust
            return httpx.Response(200, content=iter([b"x" * 1024 * 600] * 4))
        return httpx.Response(403)

    fake.add_page(
        "a",
        markdown=(
            '<file source="https://cdn.test/moved.txt">A</file>\n'
            '<pdf source="https://cdn.test/no.pdf?X-Amz-Signature=abc">B</pdf>\n'
            '<file source="https://cdn.test/endless.txt">C</file>\n'
        ),
    )
    reader = NotionDocumentReader(
        _TOKEN, max_attachment_size_mb=1, transport=httpx.MockTransport(serve)
    )

    [doc] = reader.read_all_documents()

    assert [a["filename"] for a in doc["attachments"]] == ["moved.txt"]


def test_attachments_and_comments_can_be_turned_off(fake):
    url = fake.add_file("notes.txt", b"words")
    page = fake.add_page("a", markdown=f'<file source="{url}">n</file>')
    fake.add_comment(page, "a remark")
    reader = NotionDocumentReader(
        _TOKEN,
        include_attachments=False,
        include_comments=False,
        transport=fake.transport,
    )

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == [] and doc["comments"] == []
    assert not [r for r in fake.requests if r.url.path.endswith("/comments")]
    assert not [r for r in fake.requests if r.url.host == "files.notion.test"]


def test_from_manifest_replays_selection_and_options(fake, tmp_path):
    keep = fake.add_page("Keep", markdown="kept")
    drop = fake.add_page("Drop", parent=keep, markdown="dropped")
    database, _ = fake.add_database("Tasks", parent=keep)
    first = NotionDocumentReader(
        _TOKEN,
        pages=[keep],
        exclude=[drop],
        database_filters={database: {"property": "S", "status": {"equals": "x"}}},
        include_comments=False,
        max_attachment_size_mb=2,
        max_chunk_tokens=128,
        transport=fake.transport,
    )
    details = first.get_reader_details()
    first.scan(None)
    stored = NotionConnector.__new__(NotionConnector)
    stored._reader = first
    stored.save_state(str(tmp_path))
    manifest = Manifest.model_validate(
        {
            "collectionName": "wiki",
            "updatedTime": "2026-01-01T00:00:00+00:00",
            "lastModifiedDocumentTime": "2026-01-01T00:00:00+00:00",
            "numberOfDocuments": 1,
            "numberOfChunks": 1,
            "reader": details,
            "indexers": [],
        }
    )
    # Later edits of the config must not change what the collection holds.
    config = get_config()
    config.set_overlay("sources.notion.databases", [keep])
    config.set_overlay("sources.notion.database_filters", {drop: {}})
    config.set_overlay("sources.notion.include_comments", True)

    run = NotionConnector.from_manifest(manifest, config, storage_path=str(tmp_path))

    assert run.reader.get_reader_details() == details
    assert details["pageIds"] == [keep]
    assert details["databaseIds"] is None
    assert list(details["databaseFilters"]) == [database]


def test_from_manifest_without_state_says_create_again(fake, tmp_path):
    manifest = Manifest.model_validate(
        {
            "collectionName": "wiki",
            "updatedTime": "2026-01-01T00:00:00+00:00",
            "lastModifiedDocumentTime": "2026-01-01T00:00:00+00:00",
            "numberOfDocuments": 1,
            "numberOfChunks": 1,
            "reader": {"type": "notion"},
            "indexers": [],
        }
    )
    with pytest.raises(Exception, match="create the collection again"):
        NotionConnector.from_manifest(
            manifest, get_config(), storage_path=str(tmp_path)
        )
    assert not fake.requests


def test_registration():
    from indexed.connectors import CONNECTOR_REGISTRY, get_config_namespace

    assert CONNECTOR_REGISTRY["notion"] is NotionConnector
    assert get_config_namespace("notion") == "sources.notion"
    assert NotionConnector.config_spec()["token"]["secret"] is True
    assert NotionAPIError
