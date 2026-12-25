"""Engine-neutral expand window + ``indexed.expand/1`` payload (#219).

Both engines hand back a :class:`DocumentWindow` — a document's chunks in
order — and this module decides which of them a reference may see. The rules
are deliberately engine-independent so the same reference expands identically
whether the collection is v1 or v2: a nearest-first growth order, a hard chunk
cap, a hard character cap, and an anchor that is always returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from indexed.core.errors import StaleReferenceError
from indexed.core.result_identity import display_path, result_identity
from indexed.protocols.reference import ResultReference, chunk_digest
from indexed.protocols.results import EXPAND_SCHEMA
from indexed.utils.provenance import (
    build_locator,
    refreshed_at,
    strip_context_prefix,
)

DEFAULT_BEFORE = 1
DEFAULT_AFTER = 1
MAX_SPAN = 5
DEFAULT_MAX_CHUNKS = 9
MAX_CHUNKS_LIMIT = 25
DEFAULT_MAX_CHARS = 12000
MAX_CHARS_LIMIT = 50000


@dataclass(frozen=True)
class WindowChunk:
    """One stored chunk, before display normalisation."""

    number: int
    text: str
    metadata: dict


@dataclass(frozen=True)
class DocumentWindow:
    """A document's chunks as read from either engine."""

    collection: str
    document_id: str
    document_url: str
    source_type: Optional[str]
    reader: dict
    chunks: List[WindowChunk]
    refreshed_at: Optional[str] = None


def _clamp(value: Optional[int], default: int, low: int, high: int) -> int:
    """Clamp a caller number into ``[low, high]``; numbers never raise."""
    if value is None:
        value = default
    try:
        number = int(value)
    except TypeError, ValueError, OverflowError:
        number = default
    return max(low, min(number, high))


def _last_heading(metadata: dict) -> Optional[str]:
    """The deepest non-empty heading of the anchor, if it recorded any."""
    headings = metadata.get("headings")
    if not isinstance(headings, list):
        return None
    for value in reversed(headings):
        if isinstance(value, str) and value.strip():
            return value
    return None


def _growth_order(
    anchor: int, before: int, after: int, available: set[int]
) -> List[int]:
    """Nearest-first: anchor, +1, -1, +2, -2, … within the requested spans."""
    order = [anchor]
    for distance in range(1, max(before, after) + 1):
        if distance <= after and anchor + distance in available:
            order.append(anchor + distance)
        if distance <= before and anchor - distance in available:
            order.append(anchor - distance)
    return order


def _stale(
    window: DocumentWindow,
    ref: ResultReference,
    *,
    reference: str,
    reason: str,
    detail: str,
) -> StaleReferenceError:
    return StaleReferenceError(
        reason=reason,
        collection=window.collection,
        reference=reference,
        document_id=window.document_id,
        chunk=ref.chunk,
        detail=detail,
    )


def build_expand_payload(
    window: DocumentWindow,
    *,
    reference: str,
    ref: ResultReference,
    before: int = DEFAULT_BEFORE,
    after: int = DEFAULT_AFTER,
    max_chunks: Optional[int] = None,
    max_chars: Optional[int] = None,
) -> dict:
    """Return the ``indexed.expand/1`` payload, or raise ``StaleReferenceError``."""
    chunks = sorted(window.chunks, key=lambda chunk: chunk.number)
    anchor = next((chunk for chunk in chunks if chunk.number == ref.chunk), None)
    if anchor is None:
        raise _stale(
            window,
            ref,
            reference=reference,
            reason="chunk-missing",
            detail=(
                f"chunk {ref.chunk} does not exist; the collection has "
                f"{len(chunks)} chunks"
            ),
        )
    if chunk_digest(anchor.text) != ref.digest:
        raise _stale(
            window,
            ref,
            reference=reference,
            reason="chunk-changed",
            detail="the text at this chunk changed since the reference was issued",
        )

    before = _clamp(before, DEFAULT_BEFORE, 0, MAX_SPAN)
    after = _clamp(after, DEFAULT_AFTER, 0, MAX_SPAN)
    max_chunks = _clamp(max_chunks, DEFAULT_MAX_CHUNKS, 1, MAX_CHUNKS_LIMIT)
    max_chars = _clamp(max_chars, DEFAULT_MAX_CHARS, 1, MAX_CHARS_LIMIT)

    available = {chunk.number for chunk in chunks}
    numbers = sorted(
        number
        for number in available
        if ref.chunk - before <= number <= ref.chunk + after
    )
    candidate = [chunk for chunk in chunks if chunk.number in set(numbers)]
    growth = _growth_order(ref.chunk, before, after, available)

    capped_numbers = growth[:max_chunks]
    by_number = {chunk.number: chunk for chunk in candidate}
    capped = [by_number[number] for number in capped_numbers]

    # The anchor is always returned; only the character budget may shorten it.
    kept: List[WindowChunk] = []
    truncated_chars = False
    total = 0
    anchor_text = anchor.text
    for position, chunk in enumerate(capped):
        text = chunk.text
        if position == 0:
            if len(text) > max_chars:
                text = text[:max_chars]
                truncated_chars = True
            kept.append(WindowChunk(chunk.number, text, chunk.metadata))
            total = len(text)
            continue
        if total + len(text) <= max_chars:
            kept.append(chunk)
            total += len(text)
        else:
            # Stop, never skip: the returned window stays contiguous.
            truncated_chars = True
            break

    returned = sorted(kept, key=lambda chunk: chunk.number)
    returned_numbers = {chunk.number for chunk in returned}
    if len(capped) > len(returned_numbers):
        truncated_chars = True

    raw_text = {chunk.number: chunk.text for chunk in returned}
    if len(anchor_text) > max_chars:
        raw_text[anchor.number] = anchor_text[:max_chars]

    ident = result_identity(
        document_id=window.document_id,
        heading=_last_heading(anchor.metadata),
        text=anchor.text,
        url=None
        if display_path(None, window.document_url)
        else (window.document_url or None),
        path=display_path(None, window.document_url),
        reader=window.reader,
    )

    document: Dict[str, Any] = {"collection": window.collection}
    if window.source_type:
        document["source_type"] = window.source_type
    document["id"] = window.document_id
    if ident.path:
        document["path"] = ident.path
    if ident.url:
        document["url"] = ident.url
    if ident.label is not None:
        document["document_label"] = ident.label
    if ident.label_source is not None:
        document["label_source"] = ident.label_source
    document["chunk_count"] = len(chunks)
    stamp = refreshed_at(window.refreshed_at)
    if stamp:
        document["refreshed_at"] = stamp

    payload_chunks: List[Dict[str, Any]] = []
    for chunk in returned:
        if chunk.number == ref.chunk:
            role = "match"
        elif chunk.number < ref.chunk:
            role = "before"
        else:
            role = "after"
        payload_chunks.append(
            {
                "chunk": chunk.number,
                "role": role,
                "locator": build_locator(chunk.metadata, window.document_url),
                "text": strip_context_prefix(raw_text[chunk.number], chunk.metadata),
            }
        )

    return {
        "schema": EXPAND_SCHEMA,
        "reference": {
            "collection": ref.collection,
            "document_id": ref.document_id,
            "chunk": ref.chunk,
            "digest": ref.digest,
        },
        "document": document,
        "anchor": {
            "chunk": ref.chunk,
            "digest": ref.digest,
            "returned": True,
        },
        "window": {
            "first_chunk": returned[0].number,
            "last_chunk": returned[-1].number,
            "returned_chunks": len(returned),
            "requested_before": before,
            "requested_after": after,
            "chunks_omitted": len(candidate) - len(returned),
        },
        "limits": {"max_chunks": max_chunks, "max_chars": max_chars},
        "truncated": {
            "chunks": len(candidate) > len(capped),
            "chars": truncated_chars,
        },
        "chunks": payload_chunks,
    }


__all__ = [
    "DEFAULT_AFTER",
    "DEFAULT_BEFORE",
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MAX_CHUNKS",
    "DocumentWindow",
    "MAX_CHARS_LIMIT",
    "MAX_CHUNKS_LIMIT",
    "MAX_SPAN",
    "WindowChunk",
    "build_expand_payload",
]
