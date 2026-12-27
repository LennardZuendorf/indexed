"""Canvases, file contents and tables."""

import logging
from types import SimpleNamespace

import httpx
import pytest
from docling.datamodel.base_models import ConversionStatus, FailureCategory
from docling.exceptions import ConversionError
from loguru import logger

from indexed.connectors.slack.slack_document_converter import SlackDocumentConverter
from indexed.connectors.slack.slack_reader import SlackReader, SlackReadError

from .fake_slack import FakeSlack

TOKEN = "xoxb-very-secret"


@pytest.fixture
def fake() -> FakeSlack:
    fake = FakeSlack()
    fake.add_user("Ada", id="U1")
    fake.add_channel("general", id="C1")
    return fake


def read(fake: FakeSlack, **options) -> list[dict]:
    reader = SlackReader(
        TOKEN,
        ["general"],
        "https://slack.com/api",
        transport=fake.transport,
        clock=fake.time,
        sleep=lambda _: None,
        max_attempts=3,
        **options,
    )
    return list(reader.read_all_documents())


def texts(documents: list[dict]) -> str:
    return "\n".join(
        next(SlackDocumentConverter().convert(document))["text"]
        for document in documents
    )


def cell(text: str) -> dict:
    return {"type": "raw_text", "text": text}


TABLE = {"type": "table", "rows": [[cell("owner"), cell("Grace")]]}


# -- tables and names --------------------------------------------------


@pytest.mark.parametrize(
    "where", [{"blocks": [TABLE]}, {"attachments": [{"blocks": [TABLE]}]}]
)
def test_a_table_is_kept_beside_text(fake, where):
    rich = {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [{"type": "text", "text": "see below"}],
            }
        ],
    }
    where = {**where, "blocks": [rich, *where.get("blocks", [])]}
    fake.post("C1", "see below", **where)

    text = texts(read(fake))

    assert "owner | Grace" in text
    assert text.count("see below") == 1


def test_file_names_are_kept_beside_text(fake):
    fake.post("C1", "here", files=[fake.add_file("a.zip", mimetype="application/zip")])

    assert "here\nFiles: a.zip" in texts(read(fake))


# -- file contents -----------------------------------------------------


def test_text_and_html_files_are_read(fake):
    notes = fake.add_file("notes.txt", "rotate on Friday ABC-7")
    page = fake.add_file(
        "page.html",
        "<style>x{}</style><h1>Title</h1><p>a &amp; b</p>"
        "<table><tr><td>k</td><td>v</td></tr></table>",
        mimetype="text/html",
    )
    fake.post("C1", "docs", files=[notes, page])

    document = read(fake)[0]
    converted = next(SlackDocumentConverter().convert(document))

    assert "rotate on Friday ABC-7" in converted["text"]
    assert "Title\na & b\nk | v" in converted["text"]
    assert "x{}" not in converted["text"]
    assert converted["chunks"][0]["metadata"]["ticketKeys"] == ["ABC-7"]
    assert "files-pri" not in str(converted)
    assert all(
        r.headers["Authorization"] == f"Bearer {TOKEN}" for r in fake.downloads()
    )


def test_a_canvas_shared_in_a_message_is_read(fake):
    canvas = fake.add_file(
        "Runbook",
        "<h1>restart the depot</h1>",
        mimetype="application/vnd.slack-docs",
        served_as="text/html",
        filetype="quip",
    )
    fake.post("C1", "", files=[canvas])

    assert "restart the depot" in texts(read(fake))


def test_documents_are_parsed(fake, monkeypatch):
    seen = []

    class Parsing:
        def __init__(self, **options):
            pass

        def parse_bytes(self, data, filename, strict=False):
            seen.append((data, filename))
            chunk = type("Chunk", (), {"contextualized_text": "from the pdf"})
            return type("Doc", (), {"chunks": [chunk], "metadata": {}})

    monkeypatch.setattr("indexed.parsing.ParsingModule", Parsing)
    pdf = fake.add_file("a.pdf", b"%PDF", mimetype="application/pdf")
    fake.post("C1", "x", files=[pdf])
    fake.post("C1", "y", files=[pdf])

    assert "from the pdf" in texts(read(fake))
    assert seen == [(b"%PDF", "file.pdf")]


@pytest.mark.parametrize(
    "file",
    [
        {"name": "a.png", "mimetype": "image/png"},
        {"name": "a.mp3", "mimetype": "audio/mpeg"},
        {"name": "a.mp4", "mimetype": "video/mp4"},
        {"name": "big.txt", "size": 10 * 1024 * 1024 + 1},
        {"name": "tasks", "filetype": "list"},
        {"name": "gdoc.txt", "mode": "external", "is_external": True},
        {"name": "old.txt", "mode": "hidden_by_limit"},
    ],
)
def test_some_files_give_their_name_only(fake, file):
    added = {**fake.add_file(file["name"], "SECRETBODY"), **file}
    fake.post("C1", "x", files=[added])

    text = texts(read(fake))

    assert f"Files: {file['name']}" in text
    assert "SECRETBODY" not in text
    assert fake.downloads() == []


def test_an_oversized_download_gives_the_name_only(fake):
    file = fake.add_file("big.txt", b"a" * (10 * 1024 * 1024 + 1))
    del file["size"]
    fake.post("C1", "x", files=[file])

    assert "aaaa" not in texts(read(fake))


@pytest.mark.parametrize("gone", ["download", "info"])
def test_a_deleted_file_gives_its_name_only(fake, gone):
    file = fake.add_file("gone.txt", "body")
    if gone == "download":
        fake.blobs.clear()
        fake.files.clear()
    else:
        file = {"id": "F404", "name": "gone.txt", "file_access": "check_file_info"}
    fake.post("C1", "x", files=[file])

    assert "Files: gone.txt" in texts(read(fake))


def test_slack_connect_files_are_looked_up(fake):
    file = fake.add_file("shared.txt", "from the partner")
    fake.post("C1", "x", files=[{"id": file["id"], "file_access": "check_file_info"}])

    assert "from the partner" in texts(read(fake))


def test_no_include_files_touches_no_file(fake):
    fake.scopes.discard("files:read")
    fake.add_canvas("C1", "<p>canvas</p>")
    fake.post("C1", "x", files=[fake.add_file("a.txt", "body")])

    text = texts(read(fake, include_files=False))

    assert "Files: a.txt" in text and "body" not in text
    assert fake.downloads() == fake.calls("files.info") == []
    assert fake.calls("conversations.info") == []


@pytest.mark.parametrize("name", ["a.txt", "a.html", None])
def test_a_missing_scope_names_it_and_the_way_out(fake, name):
    fake.scopes.discard("files:read")
    if name:
        type = "text/html" if name.endswith("html") else "text/plain"
        fake.post("C1", "x", files=[fake.add_file(name, "body", mimetype=type)])
    else:
        fake.add_canvas("C1", "<p>canvas</p>")

    with pytest.raises(SlackReadError, match="files:read.*include_files=false"):
        read(fake)


@pytest.mark.parametrize(
    "url",
    [
        "http://files.slack.com/f",
        "https://evil.test/f",
        "https://files.slack.com.evil.test/f",
        "https://files.slack.com@evil.test/f",
        "https://files.slack.com:8443/f",
    ],
)
def test_the_token_goes_to_slack_file_hosts_only(fake, url):
    file = {**fake.add_file("a.txt"), "url_private_download": url}
    fake.post("C1", "x", files=[file])

    with pytest.raises(SlackReadError) as error:
        read(fake)

    assert url not in str(error.value)
    assert fake.downloads() == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(302, headers={"Location": "https://evil.test/private"}),
        httpx.Response(403),
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(503),
        httpx.ConnectError("boom https://files.slack.com/private"),
        httpx.Response(200, content=b""),
    ],
    ids=["redirect", "forbidden", "limited", "down", "network", "empty"],
)
def test_a_failed_download_raises_without_the_url(fake, answer):
    fake.post("C1", "x", files=[fake.add_file("a.txt", "body")])
    fake.queue("download", answer, times=3)

    with pytest.raises(SlackReadError) as error:
        read(fake)

    assert "files-pri" not in str(error.value)
    assert "private" not in str(error.value)
    assert all(r.url.host == "files.slack.com" for r in fake.downloads())


def test_transient_failures_and_slack_redirects_succeed(fake):
    file = fake.add_file("a.txt", "body text")
    fake.post("C1", "x", files=[file])
    moved = {"Location": file["url_private_download"]}
    fake.queue("download", httpx.Response(503), httpx.Response(302, headers=moved))

    assert "body text" in texts(read(fake))


def test_private_urls_stay_out_of_the_logs(fake, caplog):
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
    fake.post("C1", "x", files=[fake.add_file("a.txt", "body")])
    fake.queue("download", httpx.Response(503))

    with caplog.at_level(logging.DEBUG):
        read(fake)
    logger.remove(sink)

    logged = caplog.text + "".join(messages)
    assert "files-pri" not in logged and TOKEN not in logged


# -- channel canvas ----------------------------------------------------


def test_the_channel_canvas_is_its_own_document(fake):
    canvas = fake.add_canvas("C1", "<h1>On call</h1><p>page Grace ABC-1</p>")

    documents = read(fake, max_age_days=1, max_threads=1)

    assert [d["id"] for d in documents] == [f"slack:C1:canvas:{canvas['id']}"]
    converted = next(SlackDocumentConverter().convert(documents[0]))
    assert converted["url"] == canvas["permalink"]
    assert "#general canvas: Plan\nOn call\npage Grace ABC-1" == converted["text"]
    assert converted["chunks"][0]["metadata"]["ticketKeys"] == ["ABC-1"]


def test_canvas_tabs_are_read_once_each(fake):
    first = fake.add_canvas("C1", "<p>one</p>")
    second = fake.add_file(
        "Tab", "<p>two</p>", mimetype="application/vnd.slack-docs", filetype="quip"
    )
    fake.channels["C1"]["properties"]["tabs"] = [
        {"type": "canvas", "data": {"file_id": first["id"]}},
        {"type": "canvas", "data": {"file_id": second["id"]}},
        {"type": "files"},
    ]

    assert len(read(fake)) == 2


def test_an_edited_or_deleted_canvas_follows(fake):
    canvas = fake.add_canvas("C1", "<p>before</p>")
    fake.write_file(canvas, "<p>after</p>")
    assert "after" in texts(read(fake))

    fake.files.clear()
    assert read(fake) == []


# -- a failed or partial read never replaces text ----------------------


@pytest.fixture
def warnings():
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
    yield messages
    logger.remove(sink)


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("where", ["canvas", "message"])
def test_a_missing_download_of_a_listed_file_raises(fake, status, where):
    if where == "canvas":
        fake.add_canvas("C1", "<p>body</p>")
    else:
        fake.post("C1", "x", files=[fake.add_file("a.txt", "body")])
    fake.queue("download", httpx.Response(status))

    with pytest.raises(SlackReadError, match=f"http_{status}"):
        read(fake)


def test_a_canvas_confirmed_gone_at_download_has_no_document(fake):
    canvas = fake.add_canvas("C1", "<p>body</p>")
    listed = dict(canvas)
    fake.queue("files.info", {"ok": True, "file": listed})
    fake.files.clear()
    fake.blobs.clear()

    assert read(fake) == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"size": 10 * 1024 * 1024 + 1}, "over 10 MB"),
        ({"mode": "hidden_by_limit"}, "hidden by the Slack plan limit"),
    ],
)
def test_a_limit_is_said_beside_the_name(fake, warnings, change, reason):
    fake.add_canvas("C1", "<p>body</p>").update(change)
    big = fake.add_file("a.txt", "body")
    big.update(change)
    fake.post("C1", "x", files=[big])

    text = texts(read(fake))

    assert f"#general canvas: Plan\n(not indexed: {reason})" in text
    assert f"Files: a.txt\n--- a.txt ---\n(not indexed: {reason})" in text
    assert "(no content)" not in text
    assert len([w for w in warnings if reason in w]) == 2


def test_every_name_only_fallback_is_logged(fake, warnings):
    image = fake.add_file("a.png", mimetype="image/png")
    gone = {"id": "F404", "name": "b.txt", "file_access": "check_file_info"}
    fake.post("C1", "x", files=[image, gone])

    read(fake)

    assert any(image["id"] in w for w in warnings)
    assert any("F404" in w for w in warnings)


def docling(monkeypatch, convert):
    monkeypatch.setattr("docling.document_converter.DocumentConverter.convert", convert)
    chunker = SimpleNamespace(chunk=lambda doc: [SimpleNamespace(text="half")])
    monkeypatch.setattr(
        "indexed.parsing.docling_parser.get_markdown_chunker", lambda: chunker
    )


def post_docx(fake):
    fake.post("C1", "x", files=[fake.add_file("a.docx", b"junk", mimetype="x/y")])


@pytest.mark.parametrize(
    "error",
    [
        ImportError("no module"),
        OSError("model download failed"),
        RuntimeError("Pipeline failed"),
        ConversionError("no pipeline"),
    ],
)
def test_a_parser_that_cannot_run_raises(fake, monkeypatch, error):
    def convert(*args, **kwargs):
        raise error

    docling(monkeypatch, convert)
    post_docx(fake)

    with pytest.raises(SlackReadError, match="parse"):
        read(fake)


def test_a_bad_input_file_gives_its_name_only(fake, warnings):
    post_docx(fake)  # the real Docling rejects it

    assert texts(read(fake)).endswith("x\nFiles: a.docx")
    assert any("could not be parsed" in w for w in warnings)


@pytest.mark.parametrize("category", ["INFERENCE_FAILURE", "BACKEND_FAILURE"])
def test_a_partial_parse_is_never_indexed(fake, monkeypatch, category):
    error = SimpleNamespace(category=FailureCategory[category])
    result = SimpleNamespace(
        status=ConversionStatus.PARTIAL_SUCCESS, errors=[error], document=None
    )
    docling(monkeypatch, lambda *args, **kwargs: result)
    post_docx(fake)

    if category == "INFERENCE_FAILURE":
        with pytest.raises(SlackReadError, match="parse"):
            read(fake)
    else:
        text = texts(read(fake))
        assert "Files: a.docx" in text and "half" not in text
