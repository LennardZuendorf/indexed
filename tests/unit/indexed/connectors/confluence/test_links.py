"""Link graph data recorded by the Confluence converter."""

from unittest.mock import MagicMock

import pytest

from indexed.connectors.confluence.unified_confluence_document_converter import (
    UnifiedConfluenceDocumentConverter,
)

pytestmark = pytest.mark.unit

_BASE = "https://acme.atlassian.net/wiki"
_URL = f"{_BASE}/spaces/S/pages/1/Retry+policy"


def _convert(body: str, comments=(), *, is_cloud: bool, children=None) -> dict:
    page = {
        "id": "1",
        "title": "Retry policy",
        "body": {"storage": {"value": body}},
        "version": {"when": "2026-12-01T00:00:00.000Z"},
        "_links": {
            "self": f"{_BASE}/rest/api/content/1",
            "webui": "/spaces/S/pages/1/Retry+policy",
        },
    }
    if children is not None:
        page["children"] = {"comment": children}
    converter = UnifiedConfluenceDocumentConverter(is_cloud=is_cloud)
    converter._parsing = MagicMock()
    converter._parsing.parse_bytes.return_value.chunks = []
    return converter.convert(
        {
            "page": {"content": page} if is_cloud else page,
            "comments": [{"body": {"storage": {"value": c}}} for c in comments],
        }
    )[0]


@pytest.mark.parametrize("is_cloud", [True, False])
def test_converters_emit_links(is_cloud: bool) -> None:
    links = _convert(
        '<p>See PAY-7 and <a href="https://example.com/dropped">here</a>.</p>',
        ["<p>https://github.com/o/r/issues/4</p>"],
        is_cloud=is_cloud,
    )["links"]

    assert links["node"] == {
        "id": f"url||{_URL}",
        "title": "Retry policy",
        "state": "unknown",
        "url": _URL,
        "updated_at": "2026-12-01T00:00:00.000Z",
    }
    assert links["keys"] == [f"url||{_URL}"] and links["truncated"] == []
    assert [ref["target"] for ref in links["refs"]] == [
        "ticket||PAY-7",
        "url||https://example.com/dropped",
        "item|github.com/o/r|4",
    ]


def test_empty_page_still_carries_links() -> None:
    links = _convert("", is_cloud=False)["links"]

    assert links["node"]["id"] == f"url||{_URL}"
    assert links["refs"] == []


_OTHER = "https://other.atlassian.net/browse/PAY-7"


@pytest.mark.parametrize(
    "body",
    [
        '<p><ac:link><ri:page ri:content-title="PAY-7 notes"/></ac:link></p>',
        '<p><ac:link><ri:page ri:content-title="Notes"/><ac:plain-text-link-body>'
        "<![CDATA[PAY-7]]></ac:plain-text-link-body></ac:link></p>",
        '<p><ac:link ac:anchor="x"><ac:link-body>PAY-7</ac:link-body></ac:link></p>',
        '<p><a href="#part">PAY-7</a> <a href="/display/X">#12</a></p>',
    ],
)
def test_link_text_is_not_a_reference(body: str) -> None:
    document = _convert(body, [body], is_cloud=False)

    assert document["links"]["refs"] == []


@pytest.mark.parametrize("label", ["PAY-7", "see <strong>#12</strong>", "PAY-8"])
def test_link_counts_its_target_not_its_label(label: str) -> None:
    links = _convert(f'<p><a href="{_OTHER}">{label}</a></p>', is_cloud=False)["links"]

    assert [ref["target"] for ref in links["refs"]] == [
        "ticket|other.atlassian.net|PAY-7"
    ]


def test_link_text_stays_in_the_indexed_text() -> None:
    document = _convert(f'<p><a href="{_OTHER}">PAY-9</a></p>', is_cloud=False)

    assert "PAY-9" in document["text"]


def test_link_text_equal_to_its_href_is_read() -> None:
    links = _convert(f'<p><a href="{_OTHER}">{_OTHER}</a></p>', is_cloud=False)["links"]

    assert [ref["target"] for ref in links["refs"]] == [
        "ticket|other.atlassian.net|PAY-7"
    ]


@pytest.mark.parametrize(
    ("children", "fetched", "truncated"),
    [
        ({"size": 1, "_links": {"next": "/more"}}, 1, ["comments"]),
        ({"size": 2}, 0, ["comments"]),
        ({"size": 1, "_links": {"next": "/more"}}, 3, []),
        ({"size": 1, "_links": {}}, 1, []),
    ],
)
def test_unfetched_comments_are_truncation(
    children: dict, fetched: int, truncated: list
) -> None:
    children = {**children, "results": [{}] * min(children["size"], 1)}
    links = _convert("", ["x"] * fetched, is_cloud=True, children=children)["links"]

    assert links["truncated"] == truncated


def _macro(name: str, text: str) -> str:
    return (
        f'<ac:structured-macro ac:name="{name}">'
        '<ac:parameter ac:name="title">OPS-8</ac:parameter>'
        f"<ac:plain-text-body><![CDATA[{text}]]></ac:plain-text-body>"
        "</ac:structured-macro>"
    )


@pytest.mark.parametrize(
    "body",
    [
        _macro("code", "if a > 1: pass  # PAY-9 https://github.com/o/r/pull/3"),
        _macro("noformat", "x -> PAY-9\n#12"),
        "<pre>PAY-9\nPAY-8</pre>",
        "<p><code>PAY-9</code></p>",
    ],
)
def test_code_is_not_a_reference(body: str) -> None:
    assert _convert(body, [body], is_cloud=False)["links"]["refs"] == []


def test_prose_around_code_is_read_and_text_keeps_the_code() -> None:
    body = f"<p>Run <code>PAY-9</code> for OPS-2.</p>{_macro('code', 'PAY-8')}"
    document = _convert(body, is_cloud=False)

    (ref,) = document["links"]["refs"]
    assert (ref["target"], ref["proof"]["quote"]) == ("ticket||OPS-2", "for OPS-2.")
    assert "PAY-9" in document["text"] and "PAY-8" in document["text"]


def test_resource_url_link_keeps_the_url_not_the_label() -> None:
    body = (
        f'<p><ac:link><ri:url ri:value="{_OTHER}" />'
        "<ac:link-body>PAY-8</ac:link-body></ac:link></p>"
    )
    links = _convert(body, is_cloud=False)["links"]

    assert [ref["target"] for ref in links["refs"]] == [
        "ticket|other.atlassian.net|PAY-7"
    ]
