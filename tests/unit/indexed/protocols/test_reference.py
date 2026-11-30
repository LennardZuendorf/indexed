"""The ``indexed.ref/1`` result reference: encode, decode, digest.

A reference is what a caller stores to come back to one matched chunk later, so
the codec has to be exact in both directions and has to refuse malformed input
instead of guessing. These tests pin the token shape, the digest rule, and the
rejection list.
"""

from __future__ import annotations

import base64
import json

import pytest

from indexed.protocols.reference import (
    REFERENCE_PREFIX,
    ResultReference,
    chunk_digest,
    decode_reference,
    encode_reference,
)

pytestmark = pytest.mark.unit


def _token(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return REFERENCE_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def test_reference_round_trips_document_identity_and_anchor() -> None:
    ref = ResultReference(
        collection="docs-demo",
        document_id="docs/caché notes.md",
        chunk=3,
        digest=chunk_digest("the anchored chunk text"),
    )

    token = encode_reference(ref)

    assert token.startswith(REFERENCE_PREFIX)
    assert token == token.strip()
    assert " " not in token
    assert decode_reference(token) == ref


def test_digest_is_stable_short_and_text_sensitive() -> None:
    assert chunk_digest("abc") == chunk_digest("abc")
    assert chunk_digest("abc") != chunk_digest("abd")
    assert len(chunk_digest("abc")) == 16
    assert chunk_digest("abc") == chunk_digest("abc").lower()


def test_unknown_keys_are_ignored_so_an_older_reader_survives_a_newer_writer() -> None:
    token = _token(
        {"v": 1, "c": "c1", "d": "d1", "n": 2, "h": "a" * 16, "future": "ignored"}
    )

    assert decode_reference(token) == ResultReference("c1", "d1", 2, "a" * 16)


@pytest.mark.parametrize(
    "token",
    [
        "",
        "not-a-reference",
        "iref1.",  # prefix with no payload
        "iref1.!!!!",  # not base64url
        "iref2." + base64.urlsafe_b64encode(b'{"v":2}').decode("ascii"),
        REFERENCE_PREFIX + base64.urlsafe_b64encode(b"[]").decode("ascii"),
        REFERENCE_PREFIX + base64.urlsafe_b64encode(b"{}").decode("ascii"),
        REFERENCE_PREFIX + base64.urlsafe_b64encode(b"not json").decode("ascii"),
        _token({"v": 1, "c": "", "d": "d1", "n": 2, "h": "a" * 16}),
        _token({"v": 1, "c": "c1", "d": "", "n": 2, "h": "a" * 16}),
        _token({"v": 1, "c": "c1", "d": "d1", "n": -1, "h": "a" * 16}),
        _token({"v": 1, "c": "c1", "d": "d1", "n": "2", "h": "a" * 16}),
        _token({"v": 1, "c": "c1", "d": "d1", "n": 2, "h": "short"}),
        _token({"v": 1, "c": "c1", "d": "d1", "n": 2, "h": "Z" * 16}),
        _token({"v": 1, "c": 7, "d": "d1", "n": 2, "h": "a" * 16}),
    ],
)
def test_malformed_references_are_rejected(token: str) -> None:
    with pytest.raises(ValueError):
        decode_reference(token)


def test_decode_rejects_a_non_string_token() -> None:
    with pytest.raises(ValueError):
        decode_reference(None)  # type: ignore[arg-type]
