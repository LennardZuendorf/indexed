"""Keep credentials out of text the CLI prints."""

from __future__ import annotations

import re

from indexed.utils.retry import URL_USERINFO

#: Credential shapes that are never part of a message of our own.
_SHAPES = (
    (URL_USERINFO, "//***@"),
    (re.compile(r"\b(hf|gh[pousr]|github_pat|ntn)_[A-Za-z0-9_]{10,}"), "***"),
    (re.compile(r"\b(secret|sk)[_-][A-Za-z0-9]{24,}"), "***"),
    (re.compile(r"\bATATT[A-Za-z0-9_=-]{10,}"), "***"),
    # Pydantic echoes what it rejected.
    (re.compile(r",? input_value=.*?, input_type=\w+"), ""),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
)


def clean(text: str) -> str:
    """Drop control characters and token-shaped text."""
    from indexed.core.result_identity import strip_control

    text = strip_control(text, keep_newlines=True)
    for pattern, replacement in _SHAPES:
        text = pattern.sub(replacement, text)
    return text


def clean_external(text: str) -> str:
    """:func:`clean` for text we did not write: also ``token=...`` pairs."""
    from indexed.core.model_acquisition import redact

    return redact(clean(text))
