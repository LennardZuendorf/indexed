"""Generation marker for the parse + chunk pipeline.

``CHUNKER_VERSION`` identifies *how* chunks are produced, as opposed to what
they are produced from. Anything that durably remembers a document's chunks —
the parse cache (``CacheReaderDecorator``) and a collection's change-tracker
state — records this marker, so an upgrade that changes chunk output reaches
collections that already exist instead of only fresh builds (the rule in
``docs/spec/lessons.md``: a pre-fetch reaches fresh installs only — ship the
upgrade with it).

Bump it whenever a change below this module changes the chunks emitted for
unchanged file content: the code chunker's AST boundaries or comment handling,
the plaintext/Docling windowing, ``_model_window`` clamping, the router's
extension→strategy map, or a parser version that alters extracted text. A bump
costs every existing collection one full re-chunk (and, on v1, one re-embed)
on its next ``index update``; not bumping costs them the fix, permanently.

A collection with no recorded marker at all (built before this module existed)
counts as a different generation, so the first update after an upgrade heals it.
"""

from __future__ import annotations

CHUNKER_VERSION: int = 1

__all__ = ["CHUNKER_VERSION"]
