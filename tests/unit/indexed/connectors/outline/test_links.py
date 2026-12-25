"""Link graph data recorded by the Outline converter."""

from unittest.mock import MagicMock

import pytest

from indexed.connectors.outline.connector import OutlineConnector
from indexed.connectors.outline.outline_document_converter import (
    OutlineDocumentConverter,
)
from indexed.connectors.outline.schema import OutlineConfig

pytestmark = pytest.mark.unit

_URL = "https://wiki.example.com/doc/retry-abc"


def _convert(text: str, url: str = _URL, base_url: str | None = None) -> dict:
    converter = OutlineDocumentConverter(include_attachments=False, base_url=base_url)
    converter._parsing = MagicMock()
    converter._parsing.parse_bytes.return_value.chunks = []
    document = {"id": "d1", "title": "Retry", "text": text, "url": url}
    document["updatedAt"] = "2026-12-01T00:00:00Z"
    return next(iter(converter.convert({"document": document})))


def test_converters_emit_links() -> None:
    links = _convert("Tracked in [the ticket](https://x.atlassian.net/browse/PAY-7).")[
        "links"
    ]

    assert links["node"] == {
        "id": f"url||{_URL}",
        "title": "Retry",
        "state": "unknown",
        "url": _URL,
        "updated_at": "2026-12-01T00:00:00Z",
    }
    assert links["keys"] == [f"url||{_URL}"] and links["truncated"] == []
    assert [ref["target"] for ref in links["refs"]] == ["ticket|x.atlassian.net|PAY-7"]


def test_empty_document_still_carries_links() -> None:
    links = _convert("")["links"]

    assert links["node"]["id"] == f"url||{_URL}"
    assert links["refs"] == []


def test_relative_url_is_kept_and_claims_no_alias() -> None:
    links = _convert("", url="/doc/retry-abc")["links"]

    assert links["node"]["id"] == "url||/doc/retry-abc"
    assert links["keys"] == []


_BASE = "https://wiki.example.com"


def test_relative_urls_resolve_against_the_base() -> None:
    document = _convert(
        "See [PAY-7](/doc/other-xyz) and [here](#part).",
        url="/doc/retry-abc",
        base_url=_BASE,
    )
    links = document["links"]

    assert links["node"]["id"] == f"url||{_URL}"
    assert links["node"]["url"] == _URL and links["keys"] == [f"url||{_URL}"]
    (ref,) = links["refs"]
    assert ref["target"] == f"url||{_BASE}/doc/other-xyz"
    assert ref["proof"]["quote"] == "See [PAY-7](/doc/other-xyz) and [here](#part)."
    assert document["url"] == "/doc/retry-abc"
    assert document["chunks"][0]["metadata"]["sourceUrl"] == "/doc/retry-abc"


def test_connector_passes_its_url_to_the_converter() -> None:
    config = OutlineConfig(url=_BASE, api_token="t")
    converter = OutlineConnector(config).converter
    document = {"id": "d1", "title": "", "text": "", "url": "/doc/retry-abc"}

    links = next(iter(converter.convert({"document": document})))["links"]

    assert links["node"]["id"] == f"url||{_URL}"


@pytest.mark.parametrize("url", ["//[server/docs", "//[server]/docs"])
def test_a_malformed_link_does_not_abort_the_page(url: str) -> None:
    links = _convert(f"[x]({url}) and PAY-7", base_url="https://wiki.example.com")[
        "links"
    ]

    assert [ref["target"] for ref in links["refs"]] == ["ticket||PAY-7"]
