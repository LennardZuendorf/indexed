"""Notion on the partial-sync contract (:mod:`indexed.protocols.sync`)."""

from collections.abc import Iterable, Mapping, Sequence, Set
from datetime import datetime
from typing import Optional

from indexed.protocols import Fetched, Listing

from .notion_document_reader import NotionDocumentReader
from .notion_state import NotionState, confirm_gone, page_token


class NotionSync:
    """List, confirm and fetch for one collection; ``state`` is the last run's."""

    def __init__(
        self, reader: NotionDocumentReader, state: Optional[NotionState]
    ) -> None:
        self._reader = reader
        self._state = state

    def listing(self, known: Set[str]) -> Listing:
        inventory = self._reader.scan(self._state, known)
        records = self._state.pages if self._state else {}
        items = {
            id: self._token(id, records[id].shown_titles if id in records else {})
            for id in inventory.pages
        }
        return Listing(
            items=items,
            containers={id: _top(id, inventory.ancestors[id]) for id in items},
            unsure=frozenset(inventory.unsure),
        )

    def fetch(self, ids: Sequence[str]) -> Iterable[Fetched]:
        for doc in self._reader.read(list(ids)):
            id = doc["page"]["id"]
            record = self._reader.fetched[id]
            # An empty edit stamp marks a page that was only read in part.
            complete = bool(record.last_edited_time)
            yield Fetched(id, doc, complete, self._token(id, record.shown_titles))

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        """Read each page and its way up again, and re-run its database filter."""
        gone = confirm_gone(self._reader, self._state, ids)
        self._reader.kept = set(ids) - gone
        return gone

    def container_of(self, doc_id: str, url: str) -> Optional[str]:
        record = self._state.pages.get(doc_id) if self._state else None
        return _top(doc_id, record.ancestors) if record else None

    def _token(self, id: str, shown: Mapping[str, str]) -> str:
        """``shown`` names the other pages whose titles the document repeats."""
        inventory = self._reader.inventory
        assert inventory is not None, "nothing was listed"
        return page_token(inventory, id, shown, self._reader.synced_at)


def _top(id: str, ancestors: list[str]) -> str:
    """The container: the topmost page or database above, else the page."""
    return ancestors[-1] if ancestors else id


__all__ = ["NotionSync"]
