"""A fake remote source implementing the partial-sync contract."""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from datetime import datetime
from typing import Any

from indexed.protocols import ConnectorRun, Fetched, Listing
from indexed.utils.strict_reads import strict_reads_enabled
from tests.unit.indexed.core.v2._engine_helpers import _FakeConverter, make_doc


class FakeSource:
    """``docs`` is what the source holds: ``{id: (token, chunks)}``."""

    def __init__(self, docs: dict[str, tuple[str, list[str]]]) -> None:
        self.docs = dict(docs)
        self.containers: dict[str, str] = {}
        self.unsure: set[str] = set()
        self.missing: set[str] = set()
        self.hidden: set[str] = set()  # exist, but the listing omits them
        self.vanished: set[str] = set()  # listed, gone before the fetch
        self.incomplete: set[str] = set()
        self.modified: dict[str, str] = {}
        self.listing_error: Exception | None = None
        self.confirm_error: Exception | None = None
        self.confirm_result: set[str] | None = None
        self.fetched: list[str] = []
        self.confirmed: list[tuple[list[str], dict[str, datetime]]] = []
        self.known: list[set[str]] = []
        self.fetch_tokens: dict[str, str] = {}  # Fetched.token overrides
        self.strict: list[bool] = []
        self.saved = 0

    # --- SourceSync -----------------------------------------------------------
    def listing(self, known: Set[str]) -> Listing:
        self.known.append(set(known))
        self.strict.append(strict_reads_enabled())
        if self.listing_error:
            raise self.listing_error
        items = {
            doc_id: token
            for doc_id, (token, _) in self.docs.items()
            if doc_id not in self.hidden and doc_id not in self.unsure
        }
        return Listing(
            items=items,
            containers={i: c for i, c in self.containers.items() if i in items},
            unsure=frozenset(self.unsure),
            missing=frozenset(self.missing),
        )

    def fetch(self, ids: Sequence[str]):
        for doc_id in ids:
            if doc_id in self.vanished:
                continue
            self.fetched.append(doc_id)
            yield Fetched(
                doc_id,
                self._doc(doc_id),
                doc_id not in self.incomplete,
                self.fetch_tokens.get(doc_id),
            )

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        self.strict.append(strict_reads_enabled())
        self.confirmed.append((list(ids), dict(absent_since)))
        if self.confirm_error:
            raise self.confirm_error
        if self.confirm_result is not None:
            return self.confirm_result
        return {i for i in ids if i not in self.docs}

    def container_of(self, doc_id: str, url: str) -> str | None:
        return doc_id.split("-")[0] if "-" in doc_id else None

    # --- connector ------------------------------------------------------------
    def _doc(self, doc_id: str) -> dict:
        _, chunks = self.docs[doc_id]
        return make_doc(
            doc_id,
            chunks,
            modified_time=self.modified.get(doc_id, "2026-01-10T00:00:00+00:00"),
        )

    def _post_run(self) -> None:
        self.saved += 1

    @property
    def reader(self) -> Any:
        source = self

        class _Reader:
            def get_number_of_documents(self) -> int:
                return len(source.docs)

            def read_all_documents(self):
                raise AssertionError("a syncing connector is read through fetch")

            def get_reader_details(self) -> dict:
                return {"type": "jiraCloud"}

        return _Reader()

    def connector_factory(self, cfg: Any) -> Any:
        source = self

        class _Connector:
            reader = source.reader
            converter = _FakeConverter()
            sync = source

        return _Connector()

    def manifest_factory(self, manifest: Any, storage_path: str) -> ConnectorRun:
        return ConnectorRun(
            self.reader, _FakeConverter(), [], self._post_run, sync=self
        )


def corpus(
    n: int, prefix: str = "a", token: str = "t1"
) -> dict[str, tuple[str, list[str]]]:
    return {f"{prefix}{i:02d}": (token, [f"text of {prefix}{i:02d}"]) for i in range(n)}
