"""Link graph data recorded by the Jira converter."""

import time
from unittest.mock import MagicMock

import pytest

from indexed.connectors.github.links import document_links
from indexed.connectors.jira.link_text import scannable_wiki
from indexed.connectors.jira.unified_jira_document_converter import (
    UnifiedJiraDocumentConverter,
)
from indexed.core.v2.links_store import LinksStore, write_links

pytestmark = pytest.mark.unit

_HOST = "acme.atlassian.net"
_URL = f"https://{_HOST}/browse/PAY-7"


def _adf(text: str) -> dict:
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    return {"type": "doc", "version": 1, "content": [paragraph]}


def _convert(description=None, comments=(), *, key="PAY-7", total=None) -> dict:
    comment = {"comments": [{"body": body} for body in comments]}
    if total is not None:
        comment["total"] = total
    converter = UnifiedJiraDocumentConverter()
    converter._parsing = MagicMock()
    converter._parsing.parse_bytes.return_value.chunks = []
    return converter.convert(
        {
            "key": key,
            "self": f"https://{_HOST}/rest/api/3/issue/1",
            "fields": {
                "summary": "Retry payments",
                "updated": "2026-12-01T10:00:00.000+0000",
                "description": description,
                "comment": comment,
            },
        }
    )[0]


def _targets(links: dict) -> set[str]:
    return {ref["target"] for ref in links["refs"]}


def test_converters_emit_links() -> None:
    links = _convert(
        _adf("Blocked by PAY-9, see #12 and PAY-7."),
        ["https://github.com/o/r/pull/472", _adf("Also OPS-1")],
    )["links"]

    assert links["node"] == {
        "id": f"ticket|{_HOST}|PAY-7",
        "title": "Retry payments",
        "state": "unknown",
        "url": _URL,
        "updated_at": "2026-12-01T10:00:00.000+0000",
    }
    assert links["keys"] == ["ticket||PAY-7", f"url||{_URL}"]
    assert _targets(links) == {
        "ticket||PAY-9",
        "ticket||OPS-1",
        "item||12",
        "item|github.com/o/r|472",
    }
    assert {ref["source"] for ref in links["refs"]} == {links["node"]["id"]}
    assert {ref["proof"]["locator"] for ref in links["refs"]} == {_URL}
    assert links["truncated"] == []


def test_empty_issue_still_carries_links() -> None:
    links = _convert()["links"]

    assert links["node"]["id"] == f"ticket|{_HOST}|PAY-7"
    assert links["refs"] == []


def test_withheld_comments_are_truncation() -> None:
    assert _convert(comments=["one"], total=3)["links"]["truncated"] == ["comments"]


def test_server_wiki_link_is_read() -> None:
    links = _convert("See [the PR|https://github.com/o/r/pull/3].")["links"]

    assert _targets(links) == {"item|github.com/o/r|3"}


def test_jira_key_resolves_from_a_pr_mention(tmp_path) -> None:
    url = "https://github.com/o/r/pull/472"
    pr = {
        "kind": "pull_request",
        "id": "o/r#472",
        "title": "Fix retries",
        "body": "Implements PAY-7.",
        "state": "OPEN",
        "url": url,
        "modifiedTime": "2026-12-01T00:00:00Z",
    }
    documents = [{"id": "o/r#472", "links": document_links(pr, "github.com")}]
    documents.append(_convert())
    write_links(tmp_path, None, documents, [], created=True)

    store = LinksStore.open(tmp_path)
    assert store is not None and store.complete
    (edge,) = store.out("item|github.com/o/r|472", {"mentions"})
    found = store.node(edge["target"])
    assert found is not None
    assert found["id"] == f"ticket|{_HOST}|PAY-7"
    assert store.node(f"url||{_URL}") == found


_OTHER = "https://other.atlassian.net/browse/PAY-9"


def _marked(*texts: str, href: str = _OTHER) -> dict:
    mark = [{"type": "link", "attrs": {"href": href}}]
    nodes = [{"type": "text", "text": text, "marks": mark} for text in texts]
    content = [{"type": "paragraph", "content": nodes}]
    return {"type": "doc", "version": 1, "content": content}


@pytest.mark.parametrize(
    "body", [_marked("PAY-9"), _marked("see ", "#12"), _marked("owner/repo#3")]
)
def test_adf_link_counts_its_target_not_its_label(body: dict) -> None:
    links = _convert(body, [body])["links"]

    assert _targets(links) == {"ticket|other.atlassian.net|PAY-9"}


@pytest.mark.parametrize("href", ["#part", "mailto:a@example.com"])
def test_adf_link_without_a_web_target_names_nothing(href: str) -> None:
    assert _convert(_marked("PAY-9", href=href))["links"]["refs"] == []


def test_adf_link_text_stays_in_the_indexed_text() -> None:
    assert "PAY-9" in _convert(_marked("PAY-9"))["text"]


def test_adf_link_text_equal_to_its_href_is_read() -> None:
    links = _convert(_marked(_OTHER))["links"]

    assert _targets(links) == {"ticket|other.atlassian.net|PAY-9"}


@pytest.mark.parametrize(
    "body",
    [
        f"See [PAY-9|{_OTHER}].",
        f"See [the [PAY-9] one|{_OTHER}|tip].",
        f"See [{_OTHER}|{_OTHER}].",
    ],
)
def test_wiki_link_counts_only_its_target(body: str) -> None:
    links = _convert(body, [body])["links"]

    assert _targets(links) == {"ticket|other.atlassian.net|PAY-9"}


def test_wiki_attachment_link_names_nothing() -> None:
    assert _convert("[PAY-9|^PAY-8.png]")["links"]["refs"] == []


def test_wiki_quote_keeps_the_link_label() -> None:
    line = f"Fixed in [the PAY-8 patch|{_OTHER}] today."
    links = _convert(f"Intro\r\n\r\n{line}")["links"]

    (ref,) = links["refs"]
    assert ref["proof"]["quote"] == line


def test_adf_quote_keeps_the_link_label() -> None:
    body = _marked("PAY-8")
    body["content"][0]["content"].append({"type": "text", "text": " fixes OPS-2"})
    links = _convert(body)["links"]

    ref = next(r for r in links["refs"] if r["target"] == "ticket||OPS-2")
    assert ref["proof"]["quote"] == "PAY-8 fixes OPS-2"


@pytest.mark.parametrize(
    "code",
    [
        "{code}\nPAY-9 https://github.com/o/r/pull/3\n{code}",
        "{code:title=a|language=java}PAY-9{code}",
        "{noformat}\nPAY-9\n{noformat}",
        "{{PAY-9}}",
        "{code}\nPAY-9 is never closed",
    ],
)
def test_wiki_code_is_not_a_reference(code: str) -> None:
    assert _convert(code, [code])["links"]["refs"] == []


def test_wiki_prose_around_code_keeps_its_quote() -> None:
    line = "Then {{run --id PAY-9}} fixes OPS-2."
    body = f"{{code}}\nOPS-2\n\n{{code}}\n{line}"
    document = _convert(body)

    (ref,) = document["links"]["refs"]
    assert ref["target"] == "ticket||OPS-2"
    assert ref["proof"]["quote"] == line
    assert "{code}\nOPS-2" in document["text"]


def test_adf_embed_card_keeps_its_url() -> None:
    card = {"type": "embedCard", "attrs": {"url": _OTHER, "layout": "center"}}
    body = {"type": "doc", "version": 1, "content": [card]}
    document = _convert(body, [body])

    assert _targets(document["links"]) == {"ticket|other.atlassian.net|PAY-9"}
    assert _OTHER in document["text"]


def test_indented_wiki_text_is_read() -> None:
    links = _convert("Steps\n\n    see OPS-1 and {{OPS-2}}", ["x\n\n    OPS-3"])[
        "links"
    ]

    assert _targets(links) == {"ticket||OPS-1", "ticket||OPS-3"}


def test_unclosed_monospace_keeps_later_code_hidden() -> None:
    links = _convert("{{ open {code}OPS-4{code} {{code}OPS-5{code} OPS-6")["links"]

    assert _targets(links) == {"ticket||OPS-6"}


def test_wiki_code_scan_is_linear() -> None:
    started = time.perf_counter()
    scannable_wiki("{{" * 16_000)

    assert time.perf_counter() - started < 1
