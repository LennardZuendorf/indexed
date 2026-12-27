"""One edge's proof as three short strings, for the text surfaces.

The strings are still untrusted: each surface escapes them for itself.
"""

from __future__ import annotations

import re
from typing import Any

_SHA = re.compile(r"([0-9a-f]{40})(?![0-9a-f])")
_QUOTE_LIMIT = 120


def proof_summary(proofs: list[dict[str, Any]]) -> tuple[str, str, str]:
    """``(fields, quote, source)``; ``source`` is a URL, ``commit <sha>`` or ``""``."""
    if not proofs:
        return "", "", ""
    primary = next((p for p in proofs if p.get("quote")), proofs[0])
    fields = ", ".join(dict.fromkeys(str(p.get("field") or "") for p in proofs))
    lines = str(primary.get("quote") or "").strip().splitlines()
    quote = lines[0] if lines else ""
    if len(quote) > _QUOTE_LIMIT or len(lines) > 1 or primary.get("truncated"):
        quote = quote[:_QUOTE_LIMIT].rstrip() + "…" if quote else ""
    source = str(primary.get("locator") or "")
    if found := _SHA.match(source):
        source = f"commit {found[1][:10]}"
    return fields, quote, source


__all__ = ["proof_summary"]
