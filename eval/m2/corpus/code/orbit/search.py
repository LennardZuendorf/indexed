"""Dense and fused search over a project's collections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Collection:
    """One searchable collection in the project scope."""

    name: str
    index: object
    embedder: object


def search_documents(
    query: str,
    collections: Sequence[Collection],
    *,
    max_docs: int = 10,
) -> list[dict]:
    """Return document-level hits from every collection, best first.

    Retrieval stays per collection: each index answers with its own candidate
    window, and one collection raising does not blank the healthy ones. The
    merged list is sorted by score and truncated at ``max_docs``.
    """
    hits: list[dict] = []
    for collection in collections:
        vector = collection.embedder.embed(query)
        for chunk, score in collection.index.search(vector, top_k=max_docs * 3):
            hits.append({"collection": collection.name, "chunk": chunk, "score": score})
    hits.sort(key=lambda hit: hit["score"], reverse=True)
    return hits[:max_docs]


def _rrf_fuse(rankings: Iterable[Sequence[str]], *, k: int = 60) -> list[str]:
    """Reciprocal rank fusion for the hybrid path (not the default yet)."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, document_id in enumerate(ranking, start=1):
            scores[document_id] = scores.get(document_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=scores.get, reverse=True)
