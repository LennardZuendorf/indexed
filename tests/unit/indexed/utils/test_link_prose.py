"""HTML that the stdlib parser cannot finish must not abort the walk."""

from __future__ import annotations

import logging
from html.parser import HTMLParser

import pytest

from indexed.utils import link_prose

pytestmark = pytest.mark.unit


@pytest.fixture
def assertion_after_feed(monkeypatch):
    """Feed as far as it goes, then raise as some Python versions do on CDATA-like input."""
    real_feed = HTMLParser.feed

    def feed(self, data):
        real_feed(self, data)
        raise AssertionError("unsupported declaration")

    monkeypatch.setattr(link_prose._Html, "feed", feed)


def test_html_prose_keeps_text_before_odd_declaration():
    pieces = list(link_prose.html_prose("<p>#1</p><![foo[ x ]]>"))

    assert [piece.value for piece in pieces] == ["#1"]


def test_html_prose_keeps_what_was_found_before_the_assertion(
    assertion_after_feed, caplog
):
    with caplog.at_level(logging.DEBUG, logger=link_prose.__name__):
        pieces = list(link_prose.html_prose("<p>#1</p><![foo[ x ]]>"))

    assert [piece.value for piece in pieces] == ["#1"]
    assert any(r.levelno == logging.DEBUG for r in caplog.records)


def test_markdown_div_block_does_not_abort_the_document(assertion_after_feed):
    text = "<div>\n<![%draft;[ #3 ]]>\n</div>\n\nSee #4 here\n"

    values = [piece.value for piece in link_prose.prose(text)]

    assert any("See #4 here" in value for value in values)
