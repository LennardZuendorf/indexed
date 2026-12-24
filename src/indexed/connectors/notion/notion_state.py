"""What to index from a Notion workspace, and what changed since the last run."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Optional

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
    unsure: set[str]  # left out by an incomplete filtered query


def _title(obj: dict) -> str:
    rich = obj.get("title")
    if obj["object"] == "page":
        properties = obj.get("properties", {}).values()
        rich = next((p["title"] for p in properties if p.get("type") == "title"), None)
    return "".join(item.get("plain_text", "") for item in rich or [])


class _Walk:
    """Every object met so far, and how each hangs under its parent."""

    def __init__(
        self, reader: NotionDocumentReader, known: Optional[NotionState]
    ) -> None:
        self.reader = reader
        self.known = known
        self.nodes: dict[str, Optional[dict]] = {}  # None: not readable
        self.links: dict[str, Optional[str]] = {}
        self.pages: dict[str, None] = {}  # candidates, in the order found
        self.sources: dict[str, None] = {}

    def store(self, id: str, obj: Optional[dict]) -> None:
        self.nodes[id] = obj
        kind = obj["object"] if obj else None
        if kind == "data_source":
            self.sources[id] = None
        elif obj and kind == "database":
            for item in obj.get("data_sources") or []:
                source = normalize_id(item["id"])
                self.sources[source] = None
                parent = {"type": "database_id", "database_id": id}
                stub = {"object": "data_source", "id": source, "parent": parent}
                self.nodes.setdefault(source, stub)

    def load(self, id: str, *kinds: str) -> Optional[dict]:
        if id not in self.nodes:
            self.store(id, self.reader.lookup(id, *kinds))
        return self.nodes[id]

    def add(self, obj: dict) -> None:
        """Take a page or data source that exists."""
        id = normalize_id(obj["id"])
        self.store(id, obj)
        if obj["object"] == "page":
            self.pages[id] = None
        self.chain(id)

    def chain(self, id: str) -> list[str]:
        """``id`` and everything above it."""
        chain = [id]
        while (above := self._link(chain[-1])) and above not in chain:
            chain.append(above)
        return chain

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
        if ref is None:  # unreadable: trust what the last run saw
            record = self.known.pages.get(id) if self.known else None
            if record and record.parent_id:
                self.load(record.parent_id, "page", "database")
            return record.parent_id if record else None
        kind = ref["type"].removesuffix("_id")
        if kind not in _ANY_KIND:
            return None
        parent = normalize_id(ref[ref["type"]])
        self.load(parent, kind)
        return parent


def take_inventory(
    reader: NotionDocumentReader, known: Optional[NotionState]
) -> Inventory:
    """List what exists now and keep what the configuration selects."""
    walk = _Walk(reader, known)
    exclude = set(reader.exclude or [])
    roots: set[str] = set()

    def in_scope(chain: list[str]) -> bool:
        return not exclude & set(chain) and (not roots or bool(roots & set(chain)))

    for ids, kinds in (
        (reader.pages, _ANY_KIND),
        (reader.databases, ("database", "data_source", "page")),
    ):
        for id in ids or []:
            obj = walk.load(id, *kinds)
            if not obj or obj.get("in_trash"):
                raise ConfigurationError(
                    f"Notion id {id} is missing, in the trash or not shared "
                    "with the integration"
                )
            roots.add(id)
            if obj["object"] == "page":
                walk.add(obj)

    filters: dict[str, dict] = {}  # by data source
    filtered: dict[str, list[str]] = {}  # configured id -> its data sources
    for key, condition in (reader.database_filters or {}).items():
        obj = walk.load(key, "database", "data_source")
        kind = obj["object"] if obj else None
        if obj and kind == "database":
            filtered[key] = [
                normalize_id(s["id"]) for s in obj.get("data_sources") or []
            ]
            for source in filtered[key]:
                filters.setdefault(source, condition)
        else:
            filtered[key] = [key] if kind == "data_source" else []
            if filtered[key]:
                filters[key] = condition  # wins over its database's filter

    for obj in reader.search_objects():
        if obj.get("in_trash"):
            walk.store(normalize_id(obj["id"]), obj)
        else:
            walk.add(obj)

    # Search is not complete: ask for each indexed page and child it did not give.
    gone: set[str] = set()
    for id, record in (known.pages if known else {}).items():
        obj = walk.load(id, "page")
        if obj and not obj.get("in_trash"):
            walk.add(obj)
        else:
            gone.add(id)
        for child in map(normalize_id, record.children):
            obj = walk.load(child, *_ANY_KIND)
            if obj and obj["object"] == "page" and not obj.get("in_trash"):
                walk.add(obj)

    passing: dict[str, tuple[set[str], bool]] = {}  # source -> rows, complete
    queried: set[str] = set()
    while todo := [s for s in walk.sources if s not in queried]:
        for source in todo:
            queried.add(source)
            chain = walk.chain(source)
            trashed = any((walk.nodes.get(n) or {}).get("in_trash") for n in chain)
            if trashed or not in_scope(chain):
                continue
            rows, complete = reader.data_source_rows(source, filters.get(source))
            if source in filters:
                passing[source] = ({normalize_id(r["id"]) for r in rows}, complete)
            for row in rows:
                if not row.get("in_trash"):
                    walk.add(row)

    for key, sources in filtered.items():
        if not any(source in passing for source in sources):
            raise ConfigurationError(
                f"Notion database filter for {key}: not a database or data source "
                "inside the selection"
            )

    selected: dict[str, dict] = {}
    unsure: set[str] = set()
    for id in walk.pages:
        chain = walk.chain(id)
        if not in_scope(chain):
            continue
        failed: list[bool] = []  # per row that missed its filter: was that certain
        for node in chain:
            ref = (walk.nodes.get(node) or {}).get("parent", {})
            if ref.get("type") != "data_source_id":
                continue
            rows, complete = passing.get(
                normalize_id(ref["data_source_id"]), ({node}, True)
            )
            if node not in rows:
                failed.append(complete)
        obj = walk.nodes[id]
        if obj and not failed:
            selected[id] = obj
        elif not any(failed):
            unsure.add(id)

    if known and known.pages and not selected and gone >= set(known.pages):
        raise ConfigurationError(
            "Every indexed Notion page is gone and nothing else was found. Check "
            "the token, or remove the collection if that is intended."
        )

    # A relation target can be anywhere; its current title decides a refetch.
    for id in selected:
        record = known.pages.get(id) if known else None
        for target in record.shown_titles if record else ():
            walk.load(target, *_ANY_KIND)

    parents = {
        id: next((a for a in walk.chain(id)[1:] if a not in walk.sources), None)
        for id in list(walk.links)
        if id not in walk.sources
    }
    titles = {id: _title(obj) for id, obj in walk.nodes.items() if obj}
    return Inventory(selected, titles, parents, unsure)


def diff(inventory: Inventory, state: NotionState) -> tuple[list[str], list[str]]:
    """Return the ids to fetch again or anew, and the ids to delete."""
    recent = datetime.fromisoformat(state.synced_at) - _WINDOW

    def changed(id: str, page: dict) -> bool:
        record = state.pages.get(id)
        if record is None:
            return True
        above: list[str] = []
        parent = inventory.parents.get(id)
        while parent and parent not in above:
            above.append(parent)
            parent = inventory.parents.get(parent)
        return (
            record.last_edited_time != page["last_edited_time"]
            or datetime.fromisoformat(page["last_edited_time"]) >= recent
            or record.parent_id != inventory.parents.get(id)
            or any(a not in record.shown_titles for a in above)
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
