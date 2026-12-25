"""The partial-sync contract between a remote connector and the engine.

A connector that can say what its source holds implements :class:`SourceSync`; the
engine then works out what to fetch and what to delete, guards the deletions and
keeps the per-collection state. It is used by ``create`` and by every ``update``:
``create`` through the connector's optional ``sync`` attribute, ``update`` through
``ConnectorRun.sync``. A connector without ``sync`` behaves as before.

One update calls, in this order: :meth:`SourceSync.container_of` (indexed documents
without a stored container), :meth:`SourceSync.listing`,
:meth:`SourceSync.confirm_gone` (deletion candidates, if any) and
:meth:`SourceSync.fetch` (new and changed items, if any). ``create`` calls only
``listing`` and ``fetch``.

Every **doc id** here is exactly the ``id`` the converter writes into the converted
document. An id that differs by case or format is deleted and added again, so a
connector **never changes the format of an existing id**: where the source matches
case-insensitively, match the same way and report the indexed id that
:meth:`SourceSync.listing` was given.
"""

from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Protocol, runtime_checkable


# How far apart two absences must be for a source that deletes only on the second.
MIN_ABSENCE = timedelta(hours=1)


@dataclass(frozen=True)
class Listing:
    """Everything the collection's query selects in the source right now.

    A listing is all or nothing: if any page of it cannot be read, raise. Follow
    the cursor or next link until there is none; never stop on a reported total.
    It holds no document content.

    Attributes:
        items: ``{doc_id: token}``. The token is an opaque string that differs
            whenever the document would render differently (edit stamp, plus child
            ids and versions where a stamp does not move). It is only compared for
            equality with the token of the last complete read.
        containers: ``{doc_id: container}``, the project, space, repository or
            Outline collection that holds each document of ``items`` (and of
            ``unsure`` where known). Required, so that a connector cannot leave out
            the vanished-container guard by accident; pass ``{}`` only for a source
            without containers. Use the same strings as
            :meth:`SourceSync.container_of`.
        unsure: ids the source may still hold but the listing cannot speak for
            (redacted or unreadable content). Never fetched, never deleted. An id
            in ``items`` counts as listed.
        missing: configured containers (a repository of the settings, an Outline
            collection) that the source no longer returns, **as the same strings as
            in** ``containers``. The update is refused, unless deletions are allowed,
            when a deletion candidate is in one of them or in no known container; a
            missing container whose documents are already gone refuses nothing. A
            ``create`` fails on any entry. A container that is merely empty is not
            missing. The comparison ignores case, so ``Acme/Api`` matches
            ``acme/api``.
    """

    items: Mapping[str, str]
    containers: Mapping[str, str]
    unsure: frozenset[str] = field(default_factory=frozenset)
    missing: frozenset[str] = field(default_factory=frozenset)


class SyncPlan(NamedTuple):
    """What an update has to do, both lists sorted.

    Attributes:
        fetch: listed ids that are new, have no stored token or a different one.
        candidates: indexed ids that are neither listed nor unsure. Only a
            suspicion: the guard and :meth:`SourceSync.confirm_gone` come first.
    """

    fetch: list[str]
    candidates: list[str]


class Fetched(NamedTuple):
    """One item read by :meth:`SourceSync.fetch`.

    Attributes:
        doc_id: the requested id. The converter must turn ``raw`` into a document
            with this id; turning it into none or another one fails the update. Do
            not yield an item that has nothing to index.
        raw: the raw document, in the shape the run's converter accepts.
        complete: ``True`` only if nothing of the item was skipped or swallowed.
            ``False`` for a dropped comment, comment page, body or child list, or
            a transient attachment failure: the document is indexed as read but
            gets no token, so the next update fetches it again. Under strict reads
            (an unattended refresh) core raises ``IncompleteReadError`` instead and
            nothing is published. What the source can
            never give (an attachment refused with 403 or 404, oversize or
            unparsable, a block it cannot render) is complete.
        token: replaces the listing's token in the state, only for a token that
            depends on something a fetch alone shows. Build it exactly as the next
            :meth:`SourceSync.listing` will, taking every part a listing can see from
            this update's listing, so that an edit between the two is not lost.
            ``None`` stores the listing's token.
    """

    doc_id: str
    raw: Any
    complete: bool
    token: str | None = None


@runtime_checkable
class SourceSync(Protocol):
    """What a remote connector implements to update partially, with deletions.

    Every method raises when the source cannot answer; the update then changes no
    file. ``listing`` and ``confirm_gone`` run under ``strict_reads()``; ``fetch``
    runs under the caller's setting (strict for an unattended refresh).
    """

    def listing(self, known: Set[str]) -> Listing:
        """Prove the identity, then list what the source holds.

        ``known`` holds the indexed ids, empty on ``create``; an item that is one of
        them is listed under that exact string. The identity check (``/myself`` or the equivalent) comes first and raises
        on an anonymous answer, which some sources give with status 200.
        """
        ...

    def fetch(self, ids: Sequence[str]) -> Iterable[Fetched]:
        """Read the items ``ids`` (from the listing, sorted), in any order.

        An item that is gone by now is not yielded; that is not a failure. One
        that exists but cannot be read at all is one: under strict reads raise
        (``fail_if_strict``), else skip it, which keeps the indexed version and,
        its stored token unchanged, fetches it again next time. Never
        yield an id that was not asked for, so drop an item that came back under
        a new key.
        """
        ...

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        """Ask the source about each deletion candidate; return those truly gone.

        Gone means not found, trashed, or outside the collection's query. Return
        only ids from ``ids``; keep anything inconclusive by leaving it out, and
        raise on a failure that would hit every item.

        ``absent_since`` maps every id of ``ids`` to when it was first found absent
        (aware UTC; now for a new candidate), for a source that may only delete an
        item absent twice: require ``now - absent_since[id] >= MIN_ABSENCE``. The
        time is forgotten once the item is listed again. A failed update does not
        clear a first-absent time: the next update still counts from the first one.
        """
        ...

    def container_of(self, doc_id: str, url: str) -> str | None:
        """The container of an indexed document, from its id or url alone.

        For documents indexed before their container was stored; ``None`` when it
        cannot be told. Makes no request.
        """
        ...


__all__ = ["MIN_ABSENCE", "Fetched", "Listing", "SourceSync", "SyncPlan"]
