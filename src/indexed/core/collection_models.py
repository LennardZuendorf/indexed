"""Metadata shared by the engine facade and client surfaces."""

from dataclasses import dataclass


@dataclass
class CollectionStatus:
    name: str
    number_of_documents: int
    number_of_chunks: int
    updated_time: str
    last_modified_document_time: str
    indexers: list[str]
    index_size: int | None = None
    source_type: str | None = None
    relative_path: str | None = None
    disk_size_bytes: int | None = None
    freshness: dict | None = None
    engine_version: str = "2"
    #: One index per checkout: the times and counts here belong to none of them.
    managed: bool = False


@dataclass
class CollectionInfo:
    name: str
    source_type: str | None = None
    source_path: str | None = None
    source_url: str | None = None
    source_query: str | None = None
    number_of_documents: int = 0
    number_of_chunks: int = 0
    relative_path: str | None = None
    disk_size_bytes: int | None = None
    index_size_bytes: int | None = None
    created_time: str | None = None
    updated_time: str | None = None
    last_modified_document_time: str | None = None
    indexers: list[str] | None = None
    freshness: dict | None = None
    #: The last failed refresh by a server, when it is still the latest word.
    refresh: dict | None = None
    avg_chunks_per_doc: float | None = None
    avg_doc_size_bytes: float | None = None
    engine_version: str = "2"

    def __post_init__(self) -> None:
        if self.indexers is None:
            self.indexers = []
        if self.number_of_documents > 0:
            if self.avg_chunks_per_doc is None:
                self.avg_chunks_per_doc = (
                    self.number_of_chunks / self.number_of_documents
                )
            if self.avg_doc_size_bytes is None and self.disk_size_bytes:
                self.avg_doc_size_bytes = (
                    self.disk_size_bytes / self.number_of_documents
                )
