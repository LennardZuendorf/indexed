"""The opaque ``indexed.ref/1`` result reference (#219).

A hit is a pointer: this token names the collection, the document and the exact
chunk, plus a digest of that chunk's raw text. A caller can store it and hand it
back to ``expand`` later without knowing the store's internal ids.

Stdlib only — this is a leaf contract shared by the engines and the app layer.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass

REFERENCE_PREFIX = "iref1."
REFERENCE_VERSION = 1
DIGEST_HEX_LEN = 16

#: A digest is exactly ``DIGEST_HEX_LEN`` lowercase hex characters.
_HEX_DIGEST = re.compile(rf"^[0-9a-f]{{{DIGEST_HEX_LEN}}}$")


@dataclass(frozen=True)
class ResultReference:
    """The decoded identity of one matched chunk."""

    collection: str
    document_id: str
    chunk: int
    digest: str
    generation: str | None = None


def chunk_digest(text: str) -> str:
    """``sha256(text utf-8)`` hex, first :data:`DIGEST_HEX_LEN` characters."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digest[:DIGEST_HEX_LEN]


def encode_reference(ref: ResultReference) -> str:
    """Encode ``ref`` as ``iref1.`` plus base64url-without-padding JSON."""
    payload = {
        "v": REFERENCE_VERSION,
        "c": ref.collection,
        "d": ref.document_id,
        "n": ref.chunk,
        "h": ref.digest,
    }
    if ref.generation is not None:
        payload["g"] = ref.generation
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return REFERENCE_PREFIX + encoded


def reference_for_chunk(
    collection: str,
    document_id: str,
    chunk_number: object,
    text: str,
    *,
    generation: str | None = None,
) -> str | None:
    """Return a handle only for an identified chunk with original text."""
    if (
        not isinstance(collection, str)
        or not collection
        or not isinstance(document_id, str)
        or not document_id
        or not isinstance(chunk_number, int)
        or isinstance(chunk_number, bool)
        or chunk_number < 0
        or not text
    ):
        return None
    return encode_reference(
        ResultReference(
            collection, document_id, chunk_number, chunk_digest(text), generation
        )
    )


def _invalid(detail: str) -> ValueError:
    return ValueError(detail)


def decode_reference(token: object) -> ResultReference:
    """Decode an ``iref1.`` token, rejecting anything malformed with ``ValueError``."""
    if not isinstance(token, str):
        raise _invalid("reference must be a string")
    if not token.startswith(REFERENCE_PREFIX):
        raise _invalid(f"reference must start with {REFERENCE_PREFIX!r}")

    payload = token[len(REFERENCE_PREFIX) :]
    if not payload:
        raise _invalid("reference payload is empty")

    padded = payload + "=" * (-len(payload) % 4)
    try:
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _invalid("reference payload is not base64url") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _invalid("reference payload is not UTF-8") from exc
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _invalid("reference payload is not JSON") from exc
    if not isinstance(data, dict):
        raise _invalid("reference payload must be a JSON object")

    version = data.get("v")
    if isinstance(version, bool) or version != REFERENCE_VERSION:
        raise _invalid(f"unsupported reference version {version!r}")

    collection = data.get("c")
    if not isinstance(collection, str) or not collection:
        raise _invalid("reference collection must be a non-empty string")
    document_id = data.get("d")
    if not isinstance(document_id, str) or not document_id:
        raise _invalid("reference document id must be a non-empty string")

    chunk = data.get("n")
    if isinstance(chunk, bool) or not isinstance(chunk, int) or chunk < 0:
        raise _invalid("reference chunk must be a non-negative integer")

    digest = data.get("h")
    if not isinstance(digest, str) or not _HEX_DIGEST.match(digest):
        raise _invalid("reference digest must be 16 lowercase hex characters")

    generation = data.get("g")
    if "g" in data and (
        not isinstance(generation, str) or not re.fullmatch("[0-9a-f]{32}", generation)
    ):
        raise _invalid("reference generation must be 32 lowercase hex characters")
    return ResultReference(collection, document_id, chunk, digest, generation)


__all__ = [
    "DIGEST_HEX_LEN",
    "REFERENCE_PREFIX",
    "REFERENCE_VERSION",
    "ResultReference",
    "chunk_digest",
    "decode_reference",
    "encode_reference",
    "reference_for_chunk",
]
