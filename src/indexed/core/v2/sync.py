"""Partial sync: the plan, the deletion guard and the per-collection state.

The connector side of the contract is :mod:`indexed.protocols.sync`. This lives in
core because it decides what leaves the index.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Collection, Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from indexed.core.errors import CoreV2Error, UnsafeDeletionError
from indexed.protocols import (
    Listing,
    PhasedProgressCallback,
    SourceSync,
    SyncPlan,
)
from indexed.utils.strict_reads import (
    IncompleteReadError,
    strict_reads,
    strict_reads_enabled,
)

STATE_FILE = "sync_state.json"
_STATE_VERSION = 1

# Below this a share or a vanished container says nothing.
_GUARDED_DOCUMENTS = 20


@dataclass
class SyncState:
    """``sync_state.json``, published with the index it describes.

    Attributes:
        tokens: ``{doc_id: token}`` of documents read completely.
        containers: ``{doc_id: container}`` of indexed documents.
        absent_since: when each candidate the source did not confirm as gone was
            first found absent.
    """

    tokens: dict[str, str] = field(default_factory=dict)
    containers: dict[str, str] = field(default_factory=dict)
    absent_since: dict[str, datetime] = field(default_factory=dict)

    @classmethod
    def load(cls, directory: Path) -> "SyncState":
        """The stored state; empty, so that everything is fetched, if unusable."""
        return cls.read(directory) or cls()

    @classmethod
    def read(cls, directory: Path) -> "SyncState | None":
        """The stored state, or ``None`` if there is no usable one."""
        try:
            raw = json.loads((directory / STATE_FILE).read_text(encoding="utf-8"))
            if raw["version"] != _STATE_VERSION:
                return None
            absent_since = {
                i: datetime.fromisoformat(t) for i, t in raw["absent_since"].items()
            }
            if any(t.tzinfo is None for t in absent_since.values()):
                return None
            return cls(
                tokens=dict(raw["tokens"].items()),
                containers=dict(raw["containers"].items()),
                absent_since=absent_since,
            )
        except OSError, ValueError, KeyError, TypeError, AttributeError:
            return None

    def save(self, directory: Path) -> None:
        path = directory / STATE_FILE
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        tmp.write_text(
            json.dumps(
                {
                    "version": _STATE_VERSION,
                    "tokens": self.tokens,
                    "containers": self.containers,
                    "absent_since": {
                        i: t.isoformat() for i, t in sorted(self.absent_since.items())
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)


@dataclass
class SyncResult:
    """What one sync read: documents to upsert, ids to delete, the next state."""

    documents: list[dict[str, Any]]
    deletions: list[str]
    state: SyncState


def plan_sync(listing: Listing, state: Mapping[str, str], known: set[str]) -> SyncPlan:
    """Compare a listing with the stored tokens and the indexed ids."""
    fetch = sorted(
        doc_id
        for doc_id, token in listing.items.items()
        if doc_id not in known or state.get(doc_id) != token
    )
    candidates = sorted(known - set(listing.items) - listing.unsure)
    return SyncPlan(fetch, candidates)


def check_deletions(
    collection: str,
    listing: Listing,
    plan: SyncPlan,
    known: Set[str],
    containers: Mapping[str, str],
    *,
    kept: Set[str] = frozenset(),
) -> None:
    """Raise :class:`UnsafeDeletionError` if the listing is too suspect to act on.

    ``containers`` maps indexed ids to their containers. ``kept`` holds the ids an
    earlier run asked about and kept: such pending candidates alone never refuse,
    and the share is taken of the documents not pending. Runs before confirmation.
    """
    if not known:
        return

    def refuse(reason: str) -> None:
        raise UnsafeDeletionError(collection, reason)

    if not listing.items and plan.candidates:
        refuse("the source lists nothing")
    new = [i for i in plan.candidates if i not in kept]
    missing = {m.casefold() for m in listing.missing}
    if missing and any(
        containers.get(i) is None or containers[i].casefold() in missing for i in new
    ):
        names = ", ".join(f"'{n}'" for n in sorted(listing.missing))
        refuse(f"the source no longer returns {names}")

    held: defaultdict[str, list[str]] = defaultdict(list)
    for doc_id in known:
        if container := containers.get(doc_id):
            held[container].append(doc_id)
    listed = set(listing.items) | listing.unsure
    present = set(listing.containers.values())
    for container, ids in sorted(held.items()):
        # Unlisted and not unsure, so every id here is a candidate.
        if (
            len(ids) >= _GUARDED_DOCUMENTS
            and container not in present
            and listed.isdisjoint(ids)
            and any(i not in kept for i in ids)
        ):
            refuse(f"all of '{container}' with {len(ids)} indexed documents is gone")

    gone = len(new)
    compared = len(known) - (len(plan.candidates) - gone)
    if len(known) >= _GUARDED_DOCUMENTS and gone * 2 > compared:
        refuse(f"{gone} of {compared} documents would be deleted")


def check_snapshot_deletions(
    collection: str, stored: Collection[str], read: Collection[str]
) -> None:
    """Raise :class:`UnsafeDeletionError` if a snapshot read is too suspect to act on.

    A snapshot run is the whole source, so a read that went wrong — a window that
    moved on, a token that lost a scope, a channel list that resolved to nothing —
    proves "absence" for every stored document at once, and used to empty a
    collection with no refusal and no confirmation (#525). A snapshot read is also
    the weaker evidence: nothing in it is confirmed with the source, so it gets
    the same two thresholds the syncing guard applies to a listing, and no more.
    """
    gone = len(set(stored) - set(read))
    if not gone:
        return
    if not read:
        raise UnsafeDeletionError(collection, "the source returned no documents")
    if len(stored) >= _GUARDED_DOCUMENTS and gone * 2 > len(stored):
        raise UnsafeDeletionError(
            collection, f"{gone} of {len(stored)} documents would be deleted"
        )


def read_changes(
    collection: str,
    source: SourceSync,
    converter: Any,
    state: SyncState,
    indexed: Mapping[str, str],
    *,
    allow_deletions: bool = False,
    creating: bool = False,
    progress: PhasedProgressCallback | None = None,
) -> SyncResult:
    """List, guard, confirm and fetch. Writes nothing.

    ``indexed`` maps the ids that have chunks to their url.
    """
    # A document without chunks is only known from its token.
    known = set(indexed) | set(state.tokens)
    held: dict[str, str] = {}
    for doc_id in known:
        container = state.containers.get(doc_id) or source.container_of(
            doc_id, indexed.get(doc_id, "")
        )
        if container:
            held[doc_id] = container

    with strict_reads():
        listing = source.listing(frozenset(known))
    if creating and listing.missing:
        names = ", ".join(f"'{n}'" for n in sorted(listing.missing))
        raise CoreV2Error(f"Collection '{collection}': the source has no {names}.")

    plan = plan_sync(listing, state.tokens, known)
    if not allow_deletions:
        check_deletions(
            collection, listing, plan, known, held, kept=state.absent_since.keys()
        )

    gone: set[str] = set()
    now = datetime.now(timezone.utc)
    absent_since = {i: state.absent_since.get(i, now) for i in plan.candidates}
    if plan.candidates:
        with strict_reads():
            confirmed = source.confirm_gone(
                plan.candidates, absent_since=dict(absent_since)
            )
        gone = set(confirmed) & set(plan.candidates)

    documents, complete, incomplete = _fetch(
        collection, source, converter, plan.fetch, progress
    )

    present = (known - gone) | set(documents)
    tokens = {i: t for i, t in state.tokens.items() if i in present - incomplete}
    tokens.update({i: token or listing.items[i] for i, token in complete.items()})
    containers = {
        i: c for i in sorted(present) if (c := listing.containers.get(i) or held.get(i))
    }
    return SyncResult(
        list(documents.values()),
        sorted(gone),
        SyncState(
            tokens,
            containers,
            {i: t for i, t in absent_since.items() if i not in gone},
        ),
    )


def _fetch(
    collection: str,
    source: SourceSync,
    converter: Any,
    ids: list[str],
    progress: PhasedProgressCallback | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str | None], set[str]]:
    """``(documents by id, {id read completely: own token}, ids read in part)``."""
    documents: dict[str, dict[str, Any]] = {}
    complete: dict[str, str | None] = {}
    incomplete: set[str] = set()
    if not ids:
        return documents, complete, incomplete
    requested = set(ids)
    if progress is not None:
        progress.start_phase("Fetching Documents", total=len(ids))
    for item in source.fetch(ids):
        if item.doc_id not in requested:
            raise CoreV2Error(f"The connector fetched unrequested id '{item.doc_id}'")
        if not item.complete and strict_reads_enabled():
            raise IncompleteReadError(
                f"Collection '{collection}': '{item.doc_id}' could only be read in part"
            )
        converted_any = False
        for converted in converter.convert(item.raw):
            assert isinstance(converted, dict)
            if converted["id"] != item.doc_id:
                raise CoreV2Error(
                    f"The connector fetched '{item.doc_id}' but converted it to "
                    f"'{converted['id']}'"
                )
            documents[item.doc_id] = converted
            converted_any = True
        if not converted_any:
            raise CoreV2Error(
                f"The connector fetched '{item.doc_id}' but it converted to nothing"
            )
        if item.complete:
            complete[item.doc_id] = item.token
        else:
            incomplete.add(item.doc_id)
        if progress is not None:
            progress.advance("Fetching Documents")
    if progress is not None:
        progress.finish_phase("Fetching Documents")
    for doc_id in incomplete:
        complete.pop(doc_id, None)
    return documents, complete, incomplete


__all__ = [
    "STATE_FILE",
    "SyncResult",
    "SyncState",
    "check_deletions",
    "plan_sync",
    "read_changes",
]
