"""Link graph data recorded by the Notion converter."""

import time
from unittest.mock import MagicMock

import pytest

from indexed.connectors.notion.notion_links import _without_labels
from indexed.connectors.notion.notion_document_converter import (
    NotionDocumentConverter,
    page_url,
)

pytestmark = pytest.mark.unit

_ID = "11111111-1111-1111-1111-111111111111"
_OTHER = "22222222-2222-2222-2222-222222222222"
_URL = "https://www.notion.so/Retry-11111111111111111111111111111111"
_SIGNED = "https://files.notion.test/PAY-9.pdf?signature=secret"
_JIRA = "https://x.atlassian.net/browse/PAY-7"
_ELSEWHERE = "https://example.com/a"


def _rich(text, href=None):
    return {"type": "text", "plain_text": text, "href": href}


def _links(markdown="", *, properties=None, **extra) -> dict:
    converter = NotionDocumentConverter(ocr=False)
    converter._parsing = MagicMock()
    converter._parsing.parse_bytes.return_value.chunks = []
    title = {"type": "title", "title": [_rich("Retry")]}
    page = {
        "id": _ID,
        "url": _URL,
        "last_edited_time": "2026-12-01T00:00:00.000Z",
        "parent": {"type": "workspace", "workspace": True},
        "properties": {"Name": title, **(properties or {})},
    }
    doc = {"page": page, "markdown": markdown, **extra}
    [result] = converter.convert(doc)
    return result["links"]


def _targets(links: dict) -> list[str]:
    return [ref["target"] for ref in links["refs"]]


def test_empty_page_still_carries_links() -> None:
    assert _links() == {
        "node": {
            "id": f"url||{_URL}",
            "title": "Retry",
            "state": "unknown",
            "url": _URL,
            "updated_at": "2026-12-01T00:00:00.000Z",
        },
        "keys": [f"url||{_URL}", f"url||{page_url(_ID)}"],
        "refs": [],
        "truncated": [],
    }


def test_body_mention_quotes_the_source_line() -> None:
    line = "Fixes PAY-7 and acme/api#12 soon."

    refs = _links(f"Intro\n\n{line}")["refs"]

    assert [ref["target"] for ref in refs] == [
        "ticket||PAY-7",
        "item|github.com/acme/api|12",
    ]
    assert refs[0]["source"] == f"url||{_URL}"
    assert refs[0]["relation"] == "mentions"
    assert refs[0]["proof"] == {
        "kind": "text",
        "field": "body",
        "locator": _URL,
        "quote": line,
        "truncated": False,
    }


@pytest.mark.parametrize(
    "markdown",
    [
        f"[PAY-9]({_ELSEWHERE})",
        f"## [PAY-9]({_ELSEWHERE})",
        f"<table>\n<tr>\n<td>[PAY-9]({_ELSEWHERE})</td>\n</tr>\n</table>",
        f"<callout>\n\t[#9 \\[x]({_ELSEWHERE})\n</callout>",
        f'<mention-page url="{_ELSEWHERE}">PAY-9</mention-page>',
        f'<page url="{_ELSEWHERE}">acme/api#9</page>',
        f'<bookmark url="{_ELSEWHERE}">PAY-9</bookmark>',
        f'<td><mention-page url="{_ELSEWHERE}">PAY-9</mention-page></td>',
        f'<a href="{_ELSEWHERE}">PAY-9</a>',
    ],
)
def test_label_of_a_link_elsewhere_is_never_a_reference(markdown: str) -> None:
    assert _targets(_links(markdown)) == [f"url||{_ELSEWHERE}"]


@pytest.mark.parametrize(
    "markdown",
    [
        '<mention-user url="user://u1">PAY-9</mention-user>',
        "[PAY-9](notion://somewhere)",
        f'<file src="{_SIGNED}">PAY-9</file>',
        f"![PAY-9]({_SIGNED})",
        "```\nPAY-9\n```",
        "<callout>\n\t```\n\tPAY-9\n\t```\n</callout>",
    ],
)
def test_nothing_is_read_from_labels_or_code(markdown: str) -> None:
    assert _targets(_links(markdown)) == []


def test_a_ticket_link_counts_by_its_target() -> None:
    line = f'See <mention-page url="{_JIRA}">the ticket</mention-page>'

    [ref] = _links(line)["refs"]

    assert ref["target"] == "ticket|x.atlassian.net|PAY-7"
    assert ref["proof"]["quote"] == line


def test_signed_url_never_reaches_a_quote() -> None:
    links = _links(f"PAY-7 in [spec]({_SIGNED})")

    assert "secret" not in str(links)
    assert _targets(links) == ["ticket||PAY-7"]


def test_properties_and_relations_are_recorded() -> None:
    properties = {
        "Summary": {
            "type": "rich_text",
            "rich_text": [_rich("After PAY-1, see "), _rich("PAY-9", _ELSEWHERE)],
        },
        "Spec": {"type": "url", "url": _JIRA},
        "Blocks": {"type": "relation", "relation": [{"id": _OTHER}]},
        "Code": {"type": "unique_id", "unique_id": {"prefix": "ENG", "number": 3}},
    }

    refs = _links(
        properties=properties, relations={"Blocks": [(_OTHER, "PAY-9 launch")]}
    )["refs"]

    found = {(r["proof"]["field"], r["target"]): r["proof"] for r in refs}
    assert set(found) == {
        ("Summary", "ticket||PAY-1"),
        ("Summary", f"url||{_ELSEWHERE}"),
        ("Spec", "ticket|x.atlassian.net|PAY-7"),
        ("Blocks", f"url||{page_url(_OTHER)}"),
    }
    assert found["Summary", f"url||{_ELSEWHERE}"]["quote"] == "After PAY-1, see PAY-9"
    assert found["Blocks", f"url||{page_url(_OTHER)}"]["kind"] == "api"


def test_comments_are_read_without_link_labels() -> None:
    comment = [_rich("Done in PAY-2, not "), _rich("PAY-9", "/abc")]

    refs = _links(comments=[{"rich_text": comment}])["refs"]

    assert [(r["proof"]["field"], r["target"]) for r in refs] == [
        ("comment", "ticket||PAY-2"),
        ("comment", "url||https://www.notion.so/abc"),
    ]
    assert refs[0]["proof"]["quote"] == "Done in PAY-2, not PAY-9"


def test_links_to_the_page_itself_are_dropped() -> None:
    assert _targets(_links(f"[me]({_URL}) and {page_url(_ID)}")) == []


@pytest.mark.parametrize(
    "markdown",
    [
        "![a](/x) [b \\] c](/y) \\[d](/z) [e [f] g](/w)",
        "[ [a](/x) [[b]](/y) [c\\[d](/z) [e\n](/w) !\\[g](/v)",
    ],
)
def test_link_labels_are_dropped(markdown: str) -> None:
    assert not any(label in _without_labels(markdown) for label in ("a]", "b ", "e]"))


def test_link_head_scan_is_linear() -> None:
    started = time.perf_counter()
    _without_labels("[\\" * 16_000)

    assert time.perf_counter() - started < 1
