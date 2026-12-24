"""NotionDocumentConverter against the real parser."""

import base64
import json
import time
from unittest.mock import patch

import pytest

from indexed.connectors.notion.notion_document_converter import (
    NotionDocumentConverter,
    extract_links,
    page_url,
    rewrite_tags,
)
from indexed.parsing import ParsingModule

PAGE_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ID = "22222222-2222-2222-2222-222222222222"
OTHER_URL = "https://www.notion.so/22222222222222222222222222222222"
ISSUE = "https://github.com/acme/api/issues/12"
SIGNED = "https://files.notion.test/{}?signature=secret"


def _rich(text, href=None):
    return [{"type": "text", "plain_text": text, "href": href}]


def _prop(kind, value):
    return {"type": kind, kind: value}


def _doc(markdown="", *, title="Roadmap", properties=None, **extra):
    page = {
        "id": PAGE_ID,
        "url": page_url(PAGE_ID),
        "last_edited_time": "2026-01-01T00:00:00.000Z",
        "parent": {"type": "workspace", "workspace": True},
        "properties": {"Name": _prop("title", _rich(title)), **(properties or {})},
    }
    return {
        "page": page,
        "markdown": markdown,
        "parent_path": [],
        "parent_id": None,
        "relations": {},
        "comments": [],
        "attachments": [],
        **extra,
    }


def _convert(doc, **kwargs):
    [result] = NotionDocumentConverter(ocr=False, **kwargs).convert(doc)
    return result


def _indexed(result):
    return "\n".join(c["indexedData"] for c in result["chunks"])


def _links(result):
    return result["chunks"][0]["metadata"].get("links", [])


def test_header_has_path_parent_properties_and_relations():
    doc = _doc(
        "Body text.",
        parent_path=["Home", "Plans"],
        parent_id=OTHER_ID,
        relations={"Blocks": [(OTHER_ID, "Launch")]},
        properties={
            "Status": _prop("status", {"name": "Done"}),
            "Tags": _prop("multi_select", [{"name": "a"}, {"name": "b"}]),
            "Due": _prop("date", {"start": "2026-02-01", "end": "2026-02-03"}),
            "Done": _prop("checkbox", False),
            "Ticket": _prop("unique_id", {"prefix": "ENG", "number": 7}),
            "Total": _prop("formula", {"type": "number", "number": 0}),
            "Owners": _prop(
                "rollup",
                {"type": "array", "array": [_prop("people", [{"name": "Al"}])]},
            ),
            "Blocks": _prop("relation", [{"id": OTHER_ID}]),
            "Empty": _prop("select", None),
        },
    )

    result = _convert(doc)

    assert result["chunks"][0]["indexedData"].splitlines() == [
        "# Roadmap",
        "Parent path: Home / Plans",
        f"Parent: [Plans]({OTHER_URL})",
        "Status: Done",
        "Tags: a, b",
        "Due: 2026-02-01 → 2026-02-03",
        "Done: no",
        "Ticket: ENG-7",
        "Total: 0",
        "Owners: Al",
        f"Blocks: [Launch]({OTHER_URL})",
    ]
    assert result["id"] == PAGE_ID
    assert result["url"] == page_url(PAGE_ID)
    assert result["modifiedTime"] == "2026-01-01T00:00:00.000Z"
    assert "Body text." in result["text"] and "Status: Done" in result["text"]


@pytest.mark.parametrize(
    "markdown",
    [
        f'<page url="{OTHER_URL}">\nChild\n</page>',
        f'<database url="{OTHER_URL}" data-source-url="collection://x">\nDB\n</database>',
        f'<mention url="{OTHER_URL}">Them</mention>',
        f'<mention url="{OTHER_URL}" />',
        f'<mention-page url="{OTHER_URL}"/>',
        f'<bookmark source="{OTHER_URL}" />',
        f'<embed source="{OTHER_URL}"/>',
        f'<link-preview url="{OTHER_URL}" source="x" />',
        f'<unknown url="{OTHER_URL}" alt="link_preview"/>',
        f'<file source="{OTHER_URL}">doc</file>',
        f"![shot]({OTHER_URL})",
    ],
)
def test_tags_survive_chunking_as_urls(markdown):
    result = _convert(_doc(markdown))

    body = [c["indexedData"] for c in result["chunks"][1:]]
    assert any(OTHER_URL in text for text in body), body


def test_rewrite_tags_labels_and_code():
    titles = {OTHER_ID: "Launch [v2]"}
    assert rewrite_tags(f'<mention url="{OTHER_URL}"/>', titles) == (
        f"[Launch v2]({OTHER_URL})"
    )
    assert rewrite_tags('<mention-user url="user://abc">Al</mention-user>', {}) == "Al"
    code = f'```\n<bookmark source="{OTHER_URL}"/>\n```'
    assert rewrite_tags(code, {}) == code


@pytest.mark.parametrize(
    ("tag", "text"),
    [
        ('<mention-date start="2026-01-05"/>', "2026-01-05"),
        (
            '<mention-date start="2026-01-05" end="2026-01-09" />',
            "2026-01-05 → 2026-01-09",
        ),
        ('<mention-custom name="Q3 goal"/>', "Q3 goal"),
    ],
)
def test_mention_without_label_or_url_stays_visible(tag, text):
    result = _convert(_doc(f"Due {tag} ok"))

    assert f"Due {text} ok" in _indexed(result)


@pytest.mark.parametrize(
    "url",
    ["https://www.youtube.com/watch?v=abc123", "https://github.com/a/b/blob/x.py?w=1"],
)
@pytest.mark.parametrize(
    "markdown", ['<video source="{}">Talk</video>', "![Talk]({})", '<file src="{}"/>']
)
def test_unsigned_query_url_of_media_is_kept(markdown, url):
    files = [{"name": "Ext", "type": "external", "external": {"url": url}}]
    for doc in (
        _doc(markdown.format(url)),
        _doc(properties={"F": _prop("files", files)}),
    ):
        result = _convert(doc)

        assert url in _indexed(result)
        assert url in [link["url"] for link in _links(result)]


def test_signed_url_never_indexed():
    markdown = "\n\n".join(
        [
            f'<file source="{SIGNED.format("a.zip")}">Archive</file>',
            f'<image source="{SIGNED.format("b.png")}"></image>',
            f'<pdf src="{SIGNED.format("c.pdf")}">Paper</pdf>',
            f'<video source="{SIGNED.format("d.mp4")}"/>',
            f'<audio source="{SIGNED.format("e.mp3")}">Song</audio>',
            f"![Diagram]({SIGNED.format('f.png')})",
        ]
    )
    files = [
        {"name": "g.txt", "type": "file", "file": {"url": SIGNED.format("g.txt")}},
        {
            "name": "h",
            "type": "external",
            "external": {"url": SIGNED.format("h")},
        },
        {"name": "Site", "type": "external", "external": {"url": "https://x.test/i"}},
    ]

    result = _convert(_doc(markdown, properties={"Files": _prop("files", files)}))

    assert "signature" not in json.dumps(result)
    for name in ["Archive", "b.png", "Paper", "d.mp4", "Song", "Diagram", "g.txt"]:
        assert name in _indexed(result)
    assert [link["url"] for link in _links(result)] == ["https://x.test/i"]


def test_link_kinds():
    database = "https://www.notion.so/" + "3" * 32
    links = extract_links(
        f"[i]({ISSUE}) https://github.com/acme/api/pull/12/files, "
        f"[n]({OTHER_URL}) {database}?v=abc <https://x.test/a_(b)>.",
        page_url(PAGE_ID),
        {"Spec": [ISSUE]},
    )

    assert [(x["via"], x["kind"], x.get("ref")) for x in links] == [
        ("parent", "notion_page", PAGE_ID),
        ("property:Spec", "github_issue", "acme/api#12"),
        ("body", "github_issue", "acme/api#12"),
        ("body", "github_pr", "acme/api#12"),
        ("body", "notion_page", OTHER_ID),
        ("body", "notion_database", "33333333-3333-3333-3333-333333333333"),
        ("body", "url", None),
    ]
    assert links[-1]["url"] == "https://x.test/a_(b)"
    assert "ref" not in links[-1]


def test_database_parent_and_tag_are_databases():
    doc = _doc(f'<database url="{OTHER_URL}">DB</database>', parent_id=PAGE_ID)
    doc["page"]["parent"] = {"type": "data_source_id", "data_source_id": PAGE_ID}

    links = _links(_convert(doc))

    assert [(x["via"], x["kind"]) for x in links] == [
        ("parent", "notion_database"),
        ("body", "notion_database"),
    ]


def test_every_link_is_in_indexed_text():
    doc = _doc(
        "## [Heading](https://head.test/h)\n\ntext\n\n"
        "## [Trailing](https://tail.test/t)",
        properties={
            "Spec": _prop("url", ISSUE),
            "Note": _prop("rich_text", _rich("design", "https://d.test/x")),
        },
        parent_id=OTHER_ID,
        comments=[{"rich_text": _rich("see", "https://c.test/y")}],
    )

    result = _convert(doc)

    urls = {link["url"] for link in _links(result)}
    assert urls == {
        ISSUE,
        "https://d.test/x",
        OTHER_URL,
        "https://c.test/y",
        "https://head.test/h",
        "https://tail.test/t",
    }
    assert all(url in _indexed(result) for url in urls)


def test_links_only_on_header_chunk():
    result = _convert(
        _doc(f"[n]({OTHER_URL})", comments=[{"rich_text": _rich(ISSUE)}]),
    )

    assert _links(result)
    assert all("links" not in c["metadata"] for c in result["chunks"][1:])


def test_comments_are_chunks():
    comment = {"rich_text": _rich("Ship it"), "created_time": "2026-01-02T00:00:00Z"}

    result = _convert(_doc(comments=[comment, {"rich_text": []}]))

    [chunk] = result["chunks"][1:]
    assert "Ship it" in chunk["indexedData"]
    assert chunk["metadata"]["commentCreatedAt"] == "2026-01-02T00:00:00Z"
    assert "Ship it" in result["text"]


def test_attachment_is_chunked_with_filename():
    attachment = {
        "filename": "notes.txt",
        "bytes": base64.b64encode(b"quarterly numbers").decode(),
        "mimeType": "text/plain",
        "id": "a1",
    }
    doc = _doc(attachments=[attachment])

    result = _convert(doc)

    [chunk] = result["chunks"][1:]
    assert "quarterly numbers" in chunk["indexedData"]
    assert chunk["metadata"]["attachment"] == "notes.txt"
    assert chunk["metadata"]["sourceId"] == PAGE_ID
    assert len(_convert(doc, include_attachments=False)["chunks"]) == 1


def test_unknown_property_type_is_skipped():
    result = _convert(_doc(properties={"New": _prop("hologram", {"x": 1})}))

    assert result["chunks"][0]["indexedData"] == "# Roadmap"


def test_untitled_empty_page():
    result = _convert(_doc(title=""))

    assert [c["indexedData"] for c in result["chunks"]] == ["# Untitled"]


def test_parser_failure_stays_bounded():
    body = "word " * 400 + "x" * 600
    doc = _doc(
        body,
        properties={"Long": _prop("rich_text", _rich("note " * 200))},
        comments=[{"rich_text": _rich("remark " * 100)}],
    )

    with patch.object(ParsingModule, "parse_bytes", side_effect=RuntimeError):
        result = _convert(doc, max_chunk_tokens=64)

    assert max(len(c["indexedData"]) for c in result["chunks"]) <= 64 * 4
    joined = "".join(c["indexedData"] for c in result["chunks"])
    assert body in joined
    assert "remark " * 99 in joined and "note " * 199 in joined


_SIG = "X-Amz-Signature=LEAK&X-Amz-Expires=3600"
_S3 = f"https://s3.test/f.png?{_SIG}"


@pytest.mark.parametrize(
    "markdown",
    [
        f"![a [b] c]({_S3})",
        f"![open](https://s3.test/a(b.png?{_SIG})",
        f"![space](https://s3.test/a b.png?{_SIG})",
        f'<embed source="{_S3}"/>',
        f'<unknown url="{_S3}" alt="pic"/>',
        f'<bookmark source="{_S3}">Mark</bookmark>',
        f"[plain]({_S3})",
        f"see {_S3} there",
        f"```\n![x]({_S3})\n{_S3}\n```",
        f'<file source="https://x.test/f">cap {_S3}</file>',
        f'<image source="{_S3}">cap [n]({_S3})</image>',
        f"## [head]({_S3})",
        f"<span data-x='{_S3}'>s</span>",
        "[g](https://g.test/o?x-goog-signature=LEAK) [a](https://a.test/o?sv=1&sig=LEAK)",
        "https://c.test/o?Expires=1&Signature=LEAK&Key-Pair-Id=LEAK",
    ],
)
def test_signed_url_is_scrubbed_from_everything(markdown):
    rich = _rich(f"see {_S3}", _S3)
    doc = _doc(
        markdown,
        title=f"T {_S3}",
        parent_path=[f"P {_S3}"],
        parent_id=OTHER_ID,
        comments=[{"rich_text": rich}, {"rich_text": _rich(_S3)}],
        relations={"Rel": [(OTHER_ID, _S3)]},
        properties={
            "Url": _prop("url", _S3),
            "Note": _prop("rich_text", rich),
            "Calc": _prop("formula", {"type": "string", "string": _S3}),
            "Rel": _prop("relation", [{"id": OTHER_ID}]),
        },
        attachments=[
            {"filename": "a.txt", "bytes": base64.b64encode(_S3.encode()).decode()}
        ],
    )

    dumped = json.dumps(_convert(doc))

    assert "LEAK" not in dumped and "X-Amz" not in dumped


@pytest.mark.parametrize(
    "filename", ["a.txt", "a.csv", "a.json", "a.log", "a.py", "LICENSE"]
)
def test_attachment_chunks_are_stable(filename):
    data = base64.b64encode(b"x = 1\n").decode()
    doc = _doc(attachments=[{"filename": filename, "bytes": data}])

    first, second = _convert(doc), _convert(doc)

    assert first == second
    chunk = first["chunks"][-1]
    assert filename in chunk["indexedData"]
    assert chunk["metadata"]["file_path"] == filename
    assert "/tmp" not in json.dumps(first)


@pytest.mark.parametrize(
    "url",
    [
        "https://x.test/s?filter[status]=open&p=2",
        "https://x.test/un(bal",
        "https://x.test/a_(b_(c))",
        "https://x.test/it's",
    ],
)
def test_links_are_taken_whole(url):
    for doc in [
        _doc(properties={"U": _prop("url", url)}),
        _doc(properties={"T": _prop("rich_text", _rich("t", url))}),
        _doc(comments=[{"rich_text": _rich("t", url)}]),
        _doc(f"a [t]({url}) b"),
    ]:
        result = _convert(doc)

        assert [link["url"] for link in _links(result)] == [url]
        assert url in _indexed(result)


def test_bare_urls_stop_at_unmatched_brackets():
    text = (
        "(https://x.test/a). [https://x.test/b] https://x.test/s?f[a]=1&p=2, "
        "https://x.test/un(bal https://x.test/a_(b_(c))) https://x.test/a\\_b"
    )

    assert [link["url"] for link in extract_links(text, None, {})] == [
        "https://x.test/a",
        "https://x.test/b",
        "https://x.test/s?f[a]=1&p=2",
        "https://x.test/un(bal",
        "https://x.test/a_(b_(c))",
        "https://x.test/a_b",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Docs at https://good.test/page explain the ?expires=60 option.",
        "| https://good.test/a | pass ?sig=abc |",
        "Use ?policy=strict, or f(x)?expires=never and ?Signature=abc",
        "https://good.test/a?expires=60 https://good.test/b?policy=strict&sig=1",
        "see (https://good.test/a?sig=1) and x?X-Amz-Signature=1",
        "[open](https://good.test/a?expires=60&policy=x)",
    ],
)
def test_scrubber_leaves_ordinary_text(text):
    assert rewrite_tags(text, {}) == text


@pytest.mark.parametrize(
    "query",
    [
        "AWSAccessKeyId=LEAK&Expires=1",
        "Policy=LEAK&Key-Pair-Id=LEAK",
        "se=2026&sig=LEAK",
        "a=1&amp;X-Goog-Credential=LEAK",
    ],
)
def test_signature_parameters(query):
    assert rewrite_tags(f"at https://s.test/o?{query}, ok", {}) == "at , ok"


def test_signed_url_with_spaces_in_delimited_places():
    spaced = f"https://s3.test/a b.png?{_SIG}"
    doc = _doc(
        f'```\n<embed source="{spaced}"/>\n![x]({spaced})\n```',
        properties={"Url": _prop("url", spaced)},
    )

    dumped = json.dumps(_convert(doc))

    assert "LEAK" not in dumped and "b.png" not in dumped


def test_unsigned_expiry_link_survives():
    url = "https://good.test/a?expires=60&policy=x"

    result = _convert(_doc(f"[open]({url})", properties={"U": _prop("url", url)}))

    assert [link["url"] for link in _links(result)] == [url, url]


@pytest.mark.parametrize("unit", ["[a](", "[a](<", "![a]( "])
def test_unclosed_links_are_scanned_in_linear_time(unit):
    text = unit * (80_000 // len(unit))
    start = time.perf_counter()

    assert rewrite_tags(text, {}) == text
    assert extract_links(text, None, {}) == []

    assert time.perf_counter() - start < 5
