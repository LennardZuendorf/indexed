import functools
import json
import socket
from pathlib import Path

import httpx
import pytest
from loguru import logger

from indexed.cli.composition import (
    build_connector,
    make_manifest_factory,
    register_app_config,
    resolve_collections_context,
)
from indexed.config import get_config
from indexed.config.service import reload
from indexed.connectors.notion import connector as connector_module
from indexed.connectors.notion.connector import NotionConnector
from indexed.connectors.notion.notion_document_converter import (
    NotionDocumentConverter,
)
from indexed.connectors.notion.notion_document_reader import (
    NotionAPIError,
    NotionDocumentReader,
)
from indexed.core import engine
from indexed.protocols import Manifest, SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding

from .fake_notion import FakeNotion

_TOKEN = "secret-token"


_HOSTS = {
    "localhost": "127.0.0.1",
    "internal.test": "10.0.0.5",
    "metadata.test": "169.254.169.254",
    "mapped.test": "::ffff:127.0.0.1",
}


@pytest.fixture(autouse=True)
def resolver(monkeypatch):
    """No real DNS: unlisted names are public, addresses stand for themselves."""

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "gone.test":
            raise socket.gaierror(socket.EAI_NONAME, "unknown")
        fallback = host if host[-1].isdigit() or ":" in host else "93.184.216.34"
        address = _HOSTS.get(host, fallback)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture
def warnings():
    found: list[str] = []
    handle = logger.add(found.append, level="WARNING", format="{message}")
    yield found
    logger.remove(handle)


@pytest.fixture
def fake(monkeypatch, tmp_path) -> FakeNotion:
    # Other tests write to the session-wide sandbox config; bind() validates it all.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    reload()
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

    def update(self, *, allow_deletions: bool = False) -> None:
        source = SourceConfig(name="wiki", type="notion", base_url_or_path="")
        engine.update(
            [source],
            collections_path=str(self.path),
            manifest_factory=make_manifest_factory(
                resolve_collections_context(workspace=self.path)
            ),
            allow_deletions=allow_deletions,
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
    downloads = [r for r in fake.requests if r.headers["host"] == "file.notion.so"]
    assert len(downloads) == 3  # each http URL once, video not at all
    for request in downloads:
        assert "authorization" not in request.headers
        assert "notion-version" not in request.headers
        assert _TOKEN not in str(request.headers)


def test_attachment_redirect_followed_and_failure_skipped(fake):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "cdn.test":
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


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a.txt",
        "http://localhost:8080/a.txt",
        "http://[::1]/a.txt",
        "http://internal.test/a.txt",
        "http://mapped.test/a.txt",
        "http://224.0.0.1/a.txt",
        "https://cdn.test/to-metadata",
        "https://cdn.test/to-file",
        "https://cdn.test/loop",
    ],
)
def test_attachments_are_only_fetched_from_public_hosts(fake, warnings, url):
    targets = {
        "/to-metadata": "http://metadata.test/latest/a.txt",
        "/to-file": "file:///etc/passwd",
        "/loop": "/loop",
    }
    asked = []

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        asked.append(f"{request.url.scheme}://{request.headers['host']}")
        if target := targets.get(request.url.path):
            return httpx.Response(302, headers={"location": target})
        return httpx.Response(200, content=b"internal secrets")

    fake.add_page("a", markdown=f'<file source="{url}">A</file>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert all(a == "https://cdn.test" for a in asked)
    assert len(asked) <= 6
    assert any("Skipping Notion attachment" in line for line in warnings)
    assert reader.fetched[doc["page"]["id"]].last_edited_time  # not retried


def test_rebound_name_never_reaches_the_private_address(fake, monkeypatch):
    answers = ["93.184.216.34", "10.0.0.5"]
    contacted = []

    def getaddrinfo(host, port, *args, **kwargs):
        if host[-1].isdigit():
            address = host
        else:  # public for the check, private for whoever asks again
            address = answers.pop(0) if len(answers) > 1 else answers[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        # As a real transport would: resolve whatever host the URL names.
        contacted.append(socket.getaddrinfo(request.url.host, 443)[0][4][0])
        return httpx.Response(200, content=b"words")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    fake.add_page("a", markdown='<file source="https://rebind.test/a.txt">A</file>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert contacted == ["93.184.216.34"]
    assert [a["filename"] for a in doc["attachments"]] == ["a.txt"]


def test_every_hop_is_pinned_and_keeps_its_name(fake, monkeypatch):
    hosts = {"one.test": ["93.184.216.34"], "two.test": ["2606:2800:220::1", "1.1.1.1"]}
    asked = []

    def getaddrinfo(host, port, *args, **kwargs):
        return [(0, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in hosts[host]]

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        name = request.headers["host"]
        sni = request.extensions.get("sni_hostname")
        asked.append((request.url.host, name, sni))
        if request.url.host == "2606:2800:220::1":
            raise httpx.ConnectError("unreachable")
        if name == "one.test:8443":
            return httpx.Response(302, headers={"location": "https://two.test/b.txt"})
        return httpx.Response(200, content=b"words")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    fake.add_page("a", markdown='<file source="https://one.test:8443/a.txt">A</file>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert asked == [
        ("93.184.216.34", "one.test:8443", "one.test"),
        ("2606:2800:220::1", "two.test", "two.test"),
        ("1.1.1.1", "two.test", "two.test"),
    ]
    assert len(doc["attachments"]) == 1


def test_attachment_behind_a_proxy_is_asked_for_by_name(monkeypatch):
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:8080")
    asked = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(200, content=b"words")

    reader = NotionDocumentReader(_TOKEN)
    proxy = httpx.MockTransport(serve)
    reader._files._mounts = {
        pattern: transport and proxy
        for pattern, transport in reader._files._mounts.items()
    }

    assert reader._download("https://cdn.test/a.txt", "a.txt")
    assert asked == ["cdn.test"]


@pytest.mark.parametrize("failure", [503, 429, httpx.ReadTimeout])
def test_transient_attachment_failure_is_retried(fake, warnings, failure):
    outcomes = [failure] * 2
    url = fake.add_file("notes.txt", b"attached words")

    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "file.notion.so" or not outcomes:
            return fake.transport.handler(request)
        outcome = outcomes.pop()
        if isinstance(outcome, int):
            return httpx.Response(outcome)
        raise outcome(f"timed out: {request.url}")

    page = fake.add_page("a", markdown=f'<file source="{url}">n</file>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert [a["filename"] for a in doc["attachments"]] == ["notes.txt"]
    assert reader.fetched[page].last_edited_time
    assert warnings and not [line for line in warnings if "signature" in line]


@pytest.mark.parametrize("status,retried", [(503, True), (404, False)])
def test_failed_attachment_marks_the_page_for_the_next_update(
    fake, warnings, status, retried
):
    url = fake.add_file("notes.txt", b"attached words")

    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "file.notion.so":
            return fake.transport.handler(request)
        return httpx.Response(status)

    page = fake.add_page("a", markdown=f'<file source="{url}">n</file>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert (reader.fetched[page].last_edited_time == "") is retried
    assert not [line for line in warnings if "signature" in line]


def test_long_retry_after_skips_the_attachment_without_waiting(fake, monkeypatch):
    waited: list[float] = []
    asked: list[httpx.Request] = []
    monkeypatch.setattr("indexed.utils.retry.time.sleep", waited.append)

    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "file.notion.so":
            return fake.transport.handler(request)
        asked.append(request)
        return httpx.Response(429, headers={"Retry-After": "86400"})

    page = fake.add_page(
        "a", markdown='<file source="https://file.notion.so/a.txt">n</file>'
    )
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert (waited, len(asked)) == ([], 1)
    assert reader.fetched[page].last_edited_time == ""  # tried again next update


@pytest.mark.parametrize("tag", ["video", "audio"])
def test_video_and_audio_stay_links_and_are_not_downloaded(fake, tag):
    url = "https://cdn.test/watch?v=abc"
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "cdn.test":
            return fake.transport.handler(request)
        asked.append(request)
        return httpx.Response(200, html="<p>player</p>")

    fake.add_page("a", markdown=f'<{tag} source="{url}">Talk</{tag}>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()
    [result] = NotionDocumentConverter(ocr=False).convert(doc)

    assert (doc["attachments"], asked) == ([], [])
    assert f"[Talk]({url})" in result["text"]


@pytest.mark.parametrize(
    "markdown,kept",
    [
        ("![a](https://cdn.test/a.png)", False),
        ('<image source="https://cdn.test/a.png"></image>', False),
        ('<pdf source="https://cdn.test/a.pdf">P</pdf>', False),
        ('<file source="https://cdn.test/a.html">F</file>', True),
    ],
)
def test_html_answer_for_an_image_or_pdf_is_skipped(fake, markdown, kept):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] != "cdn.test":
            return fake.transport.handler(request)
        return httpx.Response(200, html="<p>sign in</p>")

    page = fake.add_page("a", markdown=markdown)
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert bool(doc["attachments"]) is kept
    assert reader.fetched[page].last_edited_time


def test_unresolvable_attachment_host_is_skipped(fake):
    page = fake.add_page(
        "a", markdown='<file source="https://gone.test/a.txt">n</file>'
    )
    reader = NotionDocumentReader(_TOKEN, transport=fake.transport)

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert reader.fetched[page].last_edited_time


@pytest.mark.parametrize("case", ["no ids", "subtree error"])
def test_incomplete_markdown_is_reported(fake, warnings, case):
    page = fake.add_page("a", markdown="start")
    block = fake.add_block("toggle", parent=page)

    def serve(request: httpx.Request) -> httpx.Response:
        response = fake.transport.handler(request)
        if request.url.path.endswith(f"{page}/markdown"):
            ids = [] if case == "no ids" else [block]
            body = {**response.json(), "truncated": True, "unknown_block_ids": ids}
            return httpx.Response(200, json=body)
        if request.url.path.endswith(f"{block}/markdown"):
            body = {"code": "validation_error", "message": "no"}
            return httpx.Response(400, json=body)
        return response

    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["markdown"].startswith("start")
    assert any(page in line and "incomplete" in line for line in warnings)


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
    assert not [r for r in fake.requests if r.headers["host"] == "file.notion.so"]


def test_token_of_another_workspace_aborts_the_update(fake, collection):
    page = fake.add_page("a", markdown="first words")
    collection.create()
    state = collection.state()

    fake.unshare(page)
    fake.add_page("foreign")
    fake.workspace_id = "00000000-0000-0000-0000-0000000000cc"
    fake.requests.clear()
    with pytest.raises(Exception, match="another workspace"):
        collection.update()

    assert collection.state() == state
    assert "first words" in collection.texts()[page]
    assert [r.url.path for r in fake.requests] == ["/v1/users/me"]


@pytest.mark.parametrize("at_create", [True, False])
def test_unknown_workspace_id_is_not_compared(fake, collection, at_create):
    real = fake.workspace_id
    fake.add_page("a", markdown="words")
    fake.workspace_id = None if at_create else real
    collection.create()
    fake.workspace_id = real if at_create else None

    collection.update()

    # A known id is not lost to a run that could not read it.
    assert collection.state()["workspace"] == real


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")]
)
def test_lasting_network_failure_aborts_the_run(fake, collection, failure):
    page = fake.add_page("a", markdown="first words")
    collection.create()
    state = collection.state()

    fake.edit(page, markdown="second words")
    fake.fail(f"{page}/markdown", exc=failure, times=6)
    with pytest.raises(Exception, match="Notion request"):
        collection.update()

    assert collection.state() == state
    assert "first words" in collection.texts()[page]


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
