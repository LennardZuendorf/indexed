"""Pin which Markdown link URLs survive parsing (knowledge-graph tech.md)."""

from __future__ import annotations

import pytest

from indexed.parsing import ParsingModule

pytestmark = pytest.mark.unit

BASE = "https://example.test"
BODY = f"""# Title [heading]({BASE}/heading)

Inline [a]({BASE}/inline), reference [b][r], auto <{BASE}/auto>, bare
{BASE}/bare and [relative](../docs/relative.md).

[r]: {BASE}/reference

![picture]({BASE}/image.png)

| key | value |
|---|---|
| x | [cell]({BASE}/table) |

- item [entry]({BASE}/list)

<a href="{BASE}/anchor">anchor text</a>

## Empty section [empty]({BASE}/empty-heading)
"""


def test_link_urls_kept() -> None:
    parsed = ParsingModule(max_tokens=512).parse_bytes(BODY.encode(), "content.md")
    # ``contextualized_text`` is what the converters index.
    indexed = "\n".join(chunk.contextualized_text for chunk in parsed.chunks)
    text = "\n".join(chunk.text for chunk in parsed.chunks)

    for name in ("inline", "reference", "auto", "bare", "table", "list"):
        assert f"{BASE}/{name}" in text, name
    assert "../docs/relative.md" in text

    for dropped in ("image.png", "anchor)", "/anchor", "empty-heading"):
        assert dropped not in indexed, dropped
    # A heading's link survives only as the context of a section with a body.
    assert f"{BASE}/heading" not in text
    assert f"{BASE}/heading" in indexed
