"""What to index from a Notion workspace, and what changed since the last run."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence, Set
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from loguru import logger

from indexed.config import ConfigurationError

from .schema import normalize_id

if TYPE_CHECKING:
    from .notion_document_reader import NotionDocumentReader

_STATE_FILE = "notion_state.json"
# Notion rounds edit times to the minute: a second edit can leave the stamp as is.
_WINDOW = timedelta(minutes=2)
_ANY_KIND = ("page", "database", "data_source")


@dataclass
class PageRecord:
    id: str
    last_edited_time: str
    parent_id: Optional[str]
    children: list[str]
    shown_titles: dict[str, str]  # every ancestor and relation target
    ancestors: list[str]  # nearest first, containers included


@dataclass
class NotionState:
    synced_at: str
    workspace: str
    pages: dict[str, PageRecord]

    @classmethod
    def load(cls, directory: str | Path) -> NotionState:
        path = Path(directory) / _STATE_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pages = {id: PageRecord(**item) for id, item in data["pages"].items()}
            return cls(data["synced_at"], data["workspace"], pages)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # Without it a removed page could never be detected.
            raise ConfigurationError(
                f"Notion state {path} is missing or unreadable; "
                "create the collection again with `indexed index create notion`"
            ) from error

    def save(self, directory: str | Path) -> None:
        handle, temp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(asdict(self), file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, Path(directory) / _STATE_FILE)
        finally:
            Path(temp).unlink(missing_ok=True)


@dataclass
class Inventory:
    pages: dict[str, dict]  # selected page objects by id
    titles: dict[str, str]  # every page and database seen
    parents: dict[str, Optional[str]]  # nearest page or database
    unsure: set[str]  # left out on doubt: never delete these
    ancestors: dict[str, list[str]]  # per selected page, to be stored


def title_of(obj: dict) -> str:
    rich = obj.get("title")
    if obj["object"] == "page":
        properties = obj.get("properties", {}).values()
        rich = next((p["title"] for p in properties if p.get("type") == "title"), None)
    return "".join(item.get("plain_text", "") for item in rich or [])


def is_gone(obj: Optional[dict]) -> bool:
    """Not found, in the trash or archived."""
    return obj is None or _trashed(obj)


def _trashed(obj: Optional[dict]) -> bool:
    """In the trash or archived; an unreadable object is not known to be."""
    flags = ("in_trash", "archived", "is_archived")
    return bool(obj) and any(obj.get(flag) for flag in flags)


class _Walk:
    """Every object met so far, and how each hangs under its parent."""

    def __init__(
        self,
        reader: NotionDocumentReader,
        known: Optional[NotionState],
        indexed: Set[str],
    ) -> None:
        self.reader = reader
        self.indexed = indexed
        self.records = known.pages if known else {}
        self.creating = known is None
        self.nodes: dict[str, Optional[dict]] = {}  # None: not readable
        self.links: dict[str, Optional[str]] = {}
        self.broken: set[str] = set()  # parent cannot be read, not top level
        self.from_search: set[str] = set()  # may be out of date
        self.stubs: set[str] = set()  # data sources only their database named
        self.pages: dict[str, None] = {}  # candidates, in the order found
        self.sources: dict[str, None] = {}

    def store(self, id: str, obj: Optional[dict]) -> None:
        self.nodes[id] = obj
        self.links.pop(id, None)
        self.stubs.discard(id)
        self.broken.discard(id)
        kind = obj["object"] if obj else None
        if kind == "data_source":
            self.sources[id] = None
        elif obj and kind == "database":
            for item in obj.get("data_sources") or []:
                source = normalize_id(item["id"])
                self.sources[source] = None
                parent = {"type": "database_id", "database_id": id}
                stub = {"object": "data_source", "id": source, "parent": parent}
                if source not in self.nodes:
                    self.nodes[source] = stub
                    self.stubs.add(source)

    def load(self, id: str, *kinds: str) -> Optional[dict]:
        if id not in self.nodes:
            self.store(id, self.reader.lookup(id, *kinds))
        elif id in self.stubs and kinds == ("data_source",):
            self.stubs.discard(id)  # a row hangs under it: is it in the trash?
            if found := self.reader.lookup(id, *kinds):
                self.store(id, found)
        return self.nodes[id]

    def add(self, obj: dict) -> str:
        """Take a page or data source that exists."""
        id = normalize_id(obj["id"])
        self.store(id, obj)
        if obj["object"] == "page":
            self.pages[id] = None
        self.chain(id)
        return id

    def chain(self, id: str) -> list[str]:
        """``id`` and everything above it, past unreadable parts as last seen."""
        stored = self._stored(id)
        chain = [id]
        while True:
            last = chain[-1]
            above = self._link(last)
            if above is None and last in self.broken:
                if last not in stored[:-1]:
                    stored = self._stored(last)
                if last in stored[:-1]:
                    above = stored[stored.index(last) + 1]
                    self.load(above, *_ANY_KIND)
            if not above or above in chain:
                return chain
            chain.append(above)

    def _stored(self, id: str) -> list[str]:
        """``id`` and its ancestors as the last run saw them."""
        record = self.records.get(id)
        return [id, *record.ancestors] if record else [id]

    def gone(self, id: str) -> bool:
        """Is ``id`` or anything known to be above it in the trash or archived."""
        return any(_trashed(self.nodes.get(node)) for node in self.chain(id))

    def refresh(self, ids: list[str]) -> bool:
        """Read again whatever search alone says about ``ids`` and above."""
        stale = {n for id in ids for n in self.chain(id) if n in self.from_search}
        for node in stale:
            self.from_search.remove(node)
            obj = self.nodes[node]
            if obj:
                self.store(node, self.reader.lookup(node, obj["object"]))
        return bool(stale)

    def _link(self, id: str) -> Optional[str]:
        if id not in self.links:
            self.links[id] = self._parent(id)
        return self.links[id]

    def _parent(self, id: str) -> Optional[str]:
        obj = self.nodes.get(id)
        ref = obj.get("parent") if obj else None
        while ref and ref["type"] == "block_id":
            block = self.reader.block(normalize_id(ref["block_id"]))
            ref = block["parent"] if block else None
        if ref is None:
            self.broken.add(id)
            return None
        kind = ref["type"].removesuffix("_id")
        if kind not in _ANY_KIND:
            return None
        parent = normalize_id(ref[ref["type"]])
        self.load(parent, kind)
        return parent


class _Selection:
    """Which of the walked pages the configuration asks for."""

    def __init__(self, walk: _Walk) -> None:
        self.walk = walk
        self.exclude = set(walk.reader.exclude or [])
        self.roots: set[str] = set()
        self.filters: dict[str, dict] = {}  # by data source
        self.filtered: dict[str, list[str]] = {}  # configured id -> data sources
        self.passing: dict[str, tuple[set[str], bool]] = {}  # rows, complete
        self.queried: set[str] = set()

    def resolve_roots(self) -> None:
        reader = self.walk.reader
        for ids, kinds in (
            (reader.pages, _ANY_KIND),
            (reader.databases, ("database", "data_source", "page")),
        ):
            for id in ids or []:
                obj = self.walk.load(id, *kinds)
                if not obj or self.walk.gone(id):
                    raise ConfigurationError(
                        f"Notion id {id} is missing, in the trash, archived or not "
                        "shared with the integration"
                    )
                self.roots.add(id)
                if obj["object"] == "page":
                    self.walk.add(obj)

    def check_excludes(self) -> None:
        """A mistyped exclude would index what it should hide: refuse a create."""
        for id in self.walk.reader.exclude or []:
            if self.walk.load(id, *_ANY_KIND) and not self.walk.gone(id):
                continue
            message = (
                f"Notion exclude id {id} is missing, in the trash, archived or not "
                "shared with the integration"
            )
            if self.walk.creating:
                raise ConfigurationError(message)
            logger.warning(message)

    def resolve_filters(self) -> None:
        for key, condition in (self.walk.reader.database_filters or {}).items():
            obj = self.walk.load(key, "database", "data_source")
            kind = obj["object"] if obj else None
            if obj and kind == "database":
                sources = obj.get("data_sources") or []
                self.filtered[key] = [normalize_id(s["id"]) for s in sources]
                for source in self.filtered[key]:
                    self.filters.setdefault(source, condition)
            else:
                self.filtered[key] = [key] if kind == "data_source" else []
                if self.filtered[key]:
                    self.filters[key] = condition  # wins over its database's

    def _in_scope(self, chain: list[str]) -> bool:
        if self.exclude & set(chain):
            return False
        return not self.roots or bool(self.roots & set(chain))

    def _wanted(self, source: str) -> bool:
        return not self.walk.gone(source) and self._in_scope(self.walk.chain(source))

    def query_sources(self) -> None:
        """Add the rows of every data source in scope not yet asked."""
        walk = self.walk
        while True:
            count = len(walk.sources)
            todo = [
                s
                for s in list(walk.sources)
                if s not in self.queried and self._wanted(s)
            ]
            if not todo and len(walk.sources) == count:
                return
            for source in todo:
                self.queried.add(source)
                condition = self.filters.get(source)
                answer = walk.reader.data_source_rows(source, condition)
                if answer is None:  # still named, no longer readable
                    if source in self.roots:
                        raise ConfigurationError(
                            f"Notion data source {source} cannot be queried: missing "
                            "or not shared with the integration"
                        )
                    logger.warning(
                        "Notion data source {} is not readable; skipping it", source
                    )
                    continue  # no `passing` entry: its rows stay in doubt
                rows, complete = answer
                if source in self.filters:
                    ids = {normalize_id(row["id"]) for row in rows}
                    self.passing[source] = (ids, complete)
                for row in rows:
                    walk.from_search.discard(walk.add(row))

    def check_filters(self) -> None:
        for key, sources in self.filtered.items():
            if not any(source in self.queried for source in sources):
                raise ConfigurationError(
                    f"Notion database filter for {key}: not a database or data "
                    "source inside the selection"
                )

    def _source_of(self, node: str) -> Optional[str]:
        """The data source ``node`` is a row of."""
        ref = (self.walk.nodes.get(node) or {}).get("parent", {})
        if ref.get("type") != "data_source_id":
            return None
        return normalize_id(ref["data_source_id"])

    def confirms_gone(self, id: str) -> bool:
        """Judge one indexed page on a walk that holds no search results."""
        walk = self.walk
        if is_gone(walk.load(id, "page")):
            return True
        chain = walk.chain(id)
        if walk.gone(id) or self.exclude & set(chain):
            return True
        if self.roots and not self.roots & set(chain):
            return chain[-1] not in walk.broken
        for node in chain:
            source = self._source_of(node)
            if source in self.filters and source not in self.passing:
                answer = walk.reader.data_source_rows(source, self.filters[source])
                rows, complete = answer if answer else ([], False)
                ids = {normalize_id(row["id"]) for row in rows}
                self.passing[source] = (ids, complete)
        return any(self._failed(chain))

    def _failed(self, chain: list[str]) -> list[bool]:
        """Per row on ``chain`` that missed its filter: is that certain."""
        failed = []
        for node in chain:
            source = self._source_of(node)
            if source in self.filters:  # never asked: nothing passes, in doubt
                rows, complete = self.passing.get(source, (set(), False))
                if node not in rows:
                    failed.append(complete)
        return failed

    def select(self) -> tuple[dict[str, dict], set[str]]:
        """Return the selected pages and those left out on doubt."""
        selected: dict[str, dict] = {}
        unsure: set[str] = set()
        for id in self.walk.pages:
            obj = self.walk.nodes.get(id)
            chain = self.walk.chain(id)
            if not obj or self.walk.gone(id) or self.exclude & set(chain):
                continue
            if self.roots and not self.roots & set(chain):
                held = id in self.walk.records or id in self.walk.indexed
                if chain[-1] in self.walk.broken and held:
                    unsure.add(id)
                continue
            failed = self._failed(chain)
            if not failed:
                selected[id] = obj
            elif not any(failed):
                unsure.add(id)
        return selected, unsure


def take_inventory(
    reader: NotionDocumentReader,
    known: Optional[NotionState],
    indexed: Set[str] = frozenset(),
) -> Inventory:
    """List what exists now and keep what the configuration selects.

    ``indexed`` holds ids in the index, which ``known`` may lag behind.
    """
    walk = _Walk(reader, known, indexed)
    selection = _Selection(walk)
    selection.resolve_roots()
    selection.check_excludes()
    selection.resolve_filters()

    for obj in reader.search_objects():
        id = normalize_id(obj["id"])
        if _trashed(obj):
            walk.store(id, obj)
        else:
            walk.add(obj)
        walk.from_search.add(id)

    # Search is not complete: ask for each indexed page and child it did not give.
    held = [*walk.records, *sorted(indexed - walk.records.keys())]
    for id in held:
        walk.load(id, "page")
        walk.pages[id] = None
        walk.chain(id)
        record = walk.records.get(id)
        for child in map(normalize_id, record.children if record else []):
            obj = walk.load(child, *_ANY_KIND)
            if obj and obj["object"] == "page" and not _trashed(obj):
                walk.add(obj)

    while True:
        selection.query_sources()
        selected, unsure = selection.select()
        dropped = [i for i in held if i not in selected and i not in unsure]
        if not walk.refresh(dropped):  # no deletion rests on search alone
            break
    selection.check_filters()

    # A relation target can be anywhere; its current title decides a refetch.
    for id in selected:
        record = walk.records.get(id)
        for target in record.shown_titles if record else ():
            walk.load(target, *_ANY_KIND)

    chains = {id: walk.chain(id) for id in selected}
    parents: dict[str, Optional[str]] = {}
    for chain in chains.values():
        path = [node for node in chain if node not in walk.sources]
        parents.update(zip(path, path[1:]))
        parents.setdefault(path[-1], None)
    titles = {id: title_of(obj) for id, obj in walk.nodes.items() if obj}
    ancestors = {id: chain[1:] for id, chain in chains.items()}
    return Inventory(selected, titles, parents, unsure, ancestors)


def confirm_gone(
    reader: NotionDocumentReader, known: Optional[NotionState], ids: Sequence[str]
) -> set[str]:
    """Return the ``ids`` that are gone or out of the selection, read afresh.

    A filtered data source is queried again, once for all its rows.
    """
    walk = _Walk(reader, known, set(ids))
    selection = _Selection(walk)
    selection.resolve_roots()
    selection.resolve_filters()
    return {id for id in ids if selection.confirms_gone(id)}


def digest(
    last_edited_time: str, ancestors: list[str], shown_titles: Mapping[str, str]
) -> str:
    """What a page renders from: its edit stamp, the way up and other titles."""
    parts = [last_edited_time, ancestors, sorted(shown_titles.items())]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def page_token(
    inventory: Inventory, id: str, shown: Mapping[str, str], synced_at: str
) -> str:
    """The sync token of a listed page; ``shown`` holds the ids it names.

    A page edited just before ``synced_at`` gets a token no later run repeats.
    """
    stamp = inventory.pages[id]["last_edited_time"]
    titles = {other: inventory.titles.get(other, "") for other in shown}
    token = digest(stamp, inventory.ancestors[id], titles)
    recent = datetime.fromisoformat(synced_at) - _WINDOW
    if datetime.fromisoformat(stamp) >= recent:
        return f"{token}@{synced_at}"
    return token


__all__ = [
    "Inventory",
    "NotionState",
    "PageRecord",
    "confirm_gone",
    "digest",
    "is_gone",
    "page_token",
    "take_inventory",
]
