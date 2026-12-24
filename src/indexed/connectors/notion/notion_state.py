"""What to index from a Notion workspace, and what changed since the last run."""

from __future__ import annotations

import json
import os
import tempfile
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


def _gone(obj: Optional[dict]) -> bool:
    """In the trash or archived; an unreadable object is not known to be."""
    flags = ("in_trash", "archived", "is_archived")
    return bool(obj) and any(obj.get(flag) for flag in flags)


class _Walk:
    """Every object met so far, and how each hangs under its parent."""

    def __init__(
        self, reader: NotionDocumentReader, known: Optional[NotionState]
    ) -> None:
        self.reader = reader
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
        return any(_gone(self.nodes.get(node)) for node in self.chain(id))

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

    def _failed(self, chain: list[str]) -> list[bool]:
        """Per row on ``chain`` that missed its filter: is that certain."""
        failed = []
        for node in chain:
            ref = (self.walk.nodes.get(node) or {}).get("parent", {})
            if ref.get("type") != "data_source_id":
                continue
            source = normalize_id(ref["data_source_id"])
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
                if chain[-1] in self.walk.broken and id in self.walk.records:
                    unsure.add(id)
                continue
            failed = self._failed(chain)
            if not failed:
                selected[id] = obj
            elif not any(failed):
                unsure.add(id)
        return selected, unsure


def take_inventory(
    reader: NotionDocumentReader, known: Optional[NotionState]
) -> Inventory:
    """List what exists now and keep what the configuration selects."""
    walk = _Walk(reader, known)
    selection = _Selection(walk)
    selection.resolve_roots()
    selection.check_excludes()
    selection.resolve_filters()

    for obj in reader.search_objects():
        id = normalize_id(obj["id"])
        if _gone(obj):
            walk.store(id, obj)
        else:
            walk.add(obj)
        walk.from_search.add(id)

    # Search is not complete: ask for each indexed page and child it did not give.
    for id, record in walk.records.items():
        walk.load(id, "page")
        walk.pages[id] = None
        walk.chain(id)
        for child in map(normalize_id, record.children):
            obj = walk.load(child, *_ANY_KIND)
            if obj and obj["object"] == "page" and not _gone(obj):
                walk.add(obj)

    while True:
        selection.query_sources()
        selected, unsure = selection.select()
        dropped = [i for i in walk.records if i not in selected and i not in unsure]
        if not walk.refresh(dropped):  # no deletion rests on search alone
            break
    selection.check_filters()

    if walk.records and not selected:
        nodes = (walk.nodes.get(id) for id in walk.records)
        if all(not node or _gone(node) for node in nodes):
            raise ConfigurationError(
                "Every indexed Notion page is gone and nothing else was found. Check "
                "the token, or remove the collection if that is intended."
            )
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


def diff(inventory: Inventory, state: NotionState) -> tuple[list[str], list[str]]:
    """Return the ids to fetch again or anew, and the ids to delete."""
    recent = datetime.fromisoformat(state.synced_at) - _WINDOW

    def changed(id: str, page: dict) -> bool:
        record = state.pages.get(id)
        if record is None:
            return True
        return (
            record.last_edited_time != page["last_edited_time"]
            or datetime.fromisoformat(page["last_edited_time"]) >= recent
            # The header's parent path: any move above, even to an ancestor.
            or record.ancestors != inventory.ancestors[id]
            or any(
                inventory.titles.get(other, "") != title
                for other, title in record.shown_titles.items()
            )
        )

    return (
        [id for id, page in inventory.pages.items() if changed(id, page)],
        [
            id
            for id in state.pages
            if id not in inventory.pages and id not in inventory.unsure
        ],
    )


__all__ = ["Inventory", "NotionState", "PageRecord", "diff", "take_inventory"]
