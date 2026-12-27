"""Core-engine error types for version detection and routing (core-v2/1).

All inherit the project's :class:`~indexed.config.errors.IndexedError` (via the
:class:`CoreError` base) so the existing CLI exit-code mapping and MCP error
envelopes keep working unchanged.
"""

from __future__ import annotations

import os
from pathlib import Path
from shlex import join
from typing import Iterable, Sequence

from indexed.config.errors import IndexedError
from indexed.config.storage import get_global_root


class CoreError(IndexedError):
    """Base for core-engine detection/routing errors."""


class LegacyCollectionError(CoreError):
    """A v1 collection must be built again."""

    def __init__(self, collection: str, path: str | Path) -> None:
        self.collection = collection
        directory = Path(os.path.abspath(path))
        store = directory.parent
        # Without the flag, `create` builds in the global store.
        local = store.parent.parent != get_global_root() and (
            store.parent.parent.name == ".indexed"
        )
        program = ["indexed", *(["--local"] if local else []), "index", "create"]
        command = f"{join(program)} <source> {join(['--collection', collection])}"
        super().__init__(
            f"Collection {collection!r} uses the retired v1 engine. "
            f"Move '{directory}' to a folder outside '{store}', then build it again "
            f"with `{command}`."
        )


class EmptyQueryError(CoreError):
    """A search request whose query has no non-whitespace character.

    A blank query is not a search that found nothing — it is a request that was
    never meaningfully made. Both engines answered it anyway: v1 returned its
    20 nearest neighbours (every document is equally far from nothing), and v2
    died on the empty text's missing vector and reported the arithmetic as a
    *collection* failure. Raised at the facade so no engine and no surface can
    disagree about what a blank query means.
    """

    def __init__(self) -> None:
        super().__init__(
            "Search query is empty: pass at least one non-whitespace character. "
            "A blank query has nothing to match against, so it is an error rather "
            "than an empty result."
        )


class UnknownEngineVersionError(CoreError):
    """A manifest's ``version`` marker is an unsupported value.

    Fails loud (R1) and leaves the collection untouched.
    """

    def __init__(
        self,
        *,
        found: object,
        path: object | None = None,
        supported: Sequence[str] = ("1", "2"),
    ) -> None:
        self.found = found
        self.path = path
        self.supported = tuple(supported)
        location = f" at '{path}'" if path is not None else ""
        supported_str = ", ".join(self.supported)
        super().__init__(
            f"Collection manifest{location} declares unknown engine version "
            f"{found!r}. Supported versions: {supported_str}. "
            f"The collection was not modified."
        )


class CoreV2Error(CoreError):
    """A core.v2 engine operation failed.

    Wraps upstream (LlamaIndex) exceptions at the v2 service boundary, which
    have no stable hierarchy (tech.md §Errors), so every failure still inherits
    :class:`~indexed.config.errors.IndexedError` (CLI exit codes + MCP
    envelopes keep working).
    """


class UnsafeDeletionError(CoreV2Error):
    """An update would delete so much that the source answer is suspect."""

    def __init__(self, collection: str, reason: str) -> None:
        self.collection = collection
        self.reason = reason
        command = join(["indexed", "index", "update", collection, "--allow-deletions"])
        super().__init__(
            f"Refusing to delete from collection '{collection}': {reason}. The index "
            "is unchanged. Check the source and the credentials; to apply the "
            f"deletions, run `{command}`."
        )


# Failure categories for embedding-model acquisition, each with its own
# honest remedy. Kept next to the error so the message stays self-contained.
_ACQUISITION_LABEL: dict[str, str] = {
    "network": "network failure",
    "rate_limit": "rate limited",
    "auth": "authentication required",
    "missing": "model not found",
    "corrupt": "corrupt or incomplete local model",
    "unknown": "unexpected error",
}

_ACQUISITION_REMEDY: dict[str, str] = {
    "network": (
        "Check your network, proxy, or VPN and retry; once online, run "
        "'indexed init --model {model}' to download it."
    ),
    "rate_limit": (
        "The Hugging Face Hub is rate-limiting requests; wait a moment and "
        "retry, or authenticate to raise the limit."
    ),
    "auth": (
        "The model repository may be gated: accept its license on "
        "huggingface.co and authenticate (for example with 'hf auth login'), "
        "then retry."
    ),
    "missing": "Verify the model name, then run 'indexed init --model {model}'.",
    "corrupt": (
        "Run 'indexed init --force --model {model}' to re-download the model, "
        "then retry."
    ),
    "unknown": (
        "Run 'indexed init --model {model}' to (re)download the model, then retry."
    ),
}


class ModelAcquisitionError(CoreError):
    """An embedding model could not be acquired (downloaded or loaded).

    The single actionable diagnostic every surface shows instead of dependency
    retry chatter: it names the model, the local HuggingFace cache and its
    state, the failure category, and a category-specific remedy. Raised at the
    acquisition seam used by model setup and v2 embedding; inherits ``IndexedError`` so the CLI exit code and MCP
    error envelope keep working unchanged.
    """

    def __init__(
        self,
        model: str,
        *,
        action: str,
        category: str,
        cache_dir: object,
        cache_state: str,
        attempts: int = 1,
        cause: str | None = None,
    ) -> None:
        self.model = model
        self.action = action
        self.category = category
        self.cache_dir = cache_dir
        self.cache_state = cache_state
        self.attempts = attempts
        label = _ACQUISITION_LABEL.get(category, category)
        attempt_note = f" after {attempts} attempts" if attempts > 1 else ""
        cause_note = f": {cause}" if cause else ""
        remedy = _ACQUISITION_REMEDY.get(
            category, _ACQUISITION_REMEDY["unknown"]
        ).format(model=model)
        super().__init__(
            f"Embedding model '{model}' could not be {action}ed{attempt_note} "
            f"({label}{cause_note}). Cache: {cache_dir} ({cache_state}). {remedy}"
        )


class CollectionRecoveryError(CoreError):
    """A collection's on-disk generations could not be proven restorable.

    Raised when an EXPLICITLY requested collection was stranded by an
    interrupted replace and recovery could not restore a complete generation.
    Nothing is ever deleted: recovery either MOVED the data to
    ``<collections>/.recovery/<name>/`` (``quarantine_path``) or left it where
    it was (``canonical_path``), and the message says which. Fails loud because
    silently omitting the collection would read as "no such collection" and the
    preserved data would never be found.
    """

    def __init__(
        self,
        collection: str,
        *,
        reason: str,
        quarantine_path: object | None = None,
        canonical_path: object | None = None,
    ) -> None:
        self.collection = collection
        self.reason = reason
        self.quarantine_path = quarantine_path
        self.canonical_path = canonical_path
        if quarantine_path is not None:
            where = (
                f" Its data is preserved under '{quarantine_path}' — inspect that "
                f"directory and move it back by hand, or rebuild the collection "
                f"with 'indexed index create'."
            )
        elif canonical_path is not None:
            where = (
                f" Its data is still at '{canonical_path}' but no complete copy "
                f"survives there — rebuild the collection with "
                f"'indexed index create'."
            )
        else:
            where = (
                " Nothing was moved and nothing was deleted: retry once the "
                "process writing it has finished, or rebuild the collection with "
                "'indexed index create'."
            )
        super().__init__(
            f"Collection '{collection}' could not be recovered: {reason}.{where}"
        )


class InvalidReferenceError(CoreError):
    """The caller's reference token is not a valid ``indexed.ref/1`` token."""

    def __init__(self, reference: object, detail: str) -> None:
        self.reference = reference
        self.detail = detail
        super().__init__(
            f"expand: {reference!r} is not a valid result reference ({detail})"
        )


class StaleReferenceError(CoreError):
    """A reference no longer describes the collection it was issued against."""

    def __init__(
        self,
        *,
        reason: str,
        collection: str,
        reference: str,
        document_id: str,
        chunk: int,
        detail: str = "",
    ) -> None:
        self.reason = reason
        self.collection = collection
        self.reference = reference
        self.document_id = document_id
        self.chunk = chunk
        explanation = f"{reason}{': ' + detail if detail else ''}"
        super().__init__(
            f"expand: reference {reference} is stale for collection "
            f"'{collection}' ({explanation}); re-run the search and use a fresh "
            "reference"
        )


class UnknownVectorStoreError(CoreError):
    """A v2 collection records a vector store this installation can't load.

    Raised by :func:`indexed.core.v2.stores.load_storage_context` when the
    manifest's ``engine.vectorStore`` is not one this build supports. The
    engine fails loud (R9) and NEVER silently substitutes another store, so a
    collection built for a future store is never mis-read as ``simple``.
    """

    def __init__(self, store: object, *, known: Iterable[str]) -> None:
        self.store = store
        self.known = tuple(known)
        known_str = ", ".join(sorted(self.known))
        super().__init__(
            f"Collection manifest records vector store {store!r}, which this "
            f"installation cannot load. Supported stores: {known_str}. "
            f"The collection was not modified."
        )


class BackendError(CoreError):
    """An opt-in embedding provider or vector store cannot be used as recorded."""


__all__ = [
    "BackendError",
    "CollectionRecoveryError",
    "CoreError",
    "CoreV2Error",
    "EmptyQueryError",
    "InvalidReferenceError",
    "ModelAcquisitionError",
    "StaleReferenceError",
    "UnknownEngineVersionError",
    "UnknownVectorStoreError",
]
