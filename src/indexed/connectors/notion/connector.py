"""Notion connector: the pages and databases a Notion integration can read."""

from dataclasses import replace
from functools import partial
from typing import Any, ClassVar

from indexed.config import ConfigService
from indexed.protocols import ConnectorMetadata, ConnectorRun, Manifest

from .notion_document_converter import NotionDocumentConverter
from .notion_document_reader import MANIFEST_OPTIONS, NotionDocumentReader
from .notion_state import NotionState
from .notion_sync import NotionSync
from .schema import NotionConfig

_NAMESPACE = "sources.notion"


def _configured(config_service: ConfigService) -> NotionConfig:
    config_service.register(NotionConfig, path=_NAMESPACE)
    try:
        return config_service.bind().get(NotionConfig)
    except KeyError:  # no [sources.notion]: the token is in the environment
        return NotionConfig.model_validate({})


class NotionConnector:
    """Connector for a Notion workspace."""

    META: ClassVar[ConnectorMetadata] = ConnectorMetadata(
        name="notion",
        display_name="Notion",
        description="Index Notion pages and databases shared with an integration",
        config_class=NotionConfig,
        version="1.0.0",
        min_core_version="1.0.0",
        example="indexed index create notion --collection wiki",
    )

    def __init__(self, config: NotionConfig) -> None:
        self._reader = NotionDocumentReader(
            config.get_token(), **config.model_dump(exclude={"token"})
        )
        self._converter = NotionDocumentConverter(
            max_chunk_tokens=config.max_chunk_tokens,
            ocr=config.ocr_enabled,
            include_attachments=config.include_attachments,
        )
        self._sync = NotionSync(self._reader, None)

    @property
    def sync(self) -> NotionSync:
        return self._sync

    @property
    def reader(self) -> NotionDocumentReader:
        return self._reader

    @property
    def converter(self) -> NotionDocumentConverter:
        return self._converter

    @property
    def connector_type(self) -> str:
        return "notion"

    @classmethod
    def config_spec(cls) -> dict:
        specs = {
            name: {
                "type": str(field.annotation),
                "required": False,
                "secret": False,
                "default": field.default,
                "description": field.description or name.replace("_", " "),
            }
            for name, field in NotionConfig.model_fields.items()
        }
        specs["token"] |= {"required": True, "secret": True, "default": "NOTION_TOKEN"}
        return specs

    @classmethod
    def from_config(cls, config_service: ConfigService) -> "NotionConnector":
        return cls(_configured(config_service))

    @classmethod
    def from_manifest(
        cls, manifest: Manifest, config_service: Any, *, storage_path: str
    ) -> ConnectorRun:
        """Rebuild for an update; ``sync`` lists what exists and fetches changes."""
        state = NotionState.load(storage_path)
        stored = manifest.reader.model_dump(by_alias=True)
        # The manifest alone says what the collection holds; config.toml gives
        # only the token, so an option absent there is not filled in from it.
        replayed = {
            name: stored[key]
            for key, name in MANIFEST_OPTIONS.items()
            if stored.get(key) is not None
        }
        token = _configured(config_service).token
        connector = cls(NotionConfig.model_validate({**replayed, "token": token}))
        connector._sync = NotionSync(connector.reader, state)
        save = partial(connector.save_state, storage_path)
        return ConnectorRun(
            connector.reader, connector.converter, [], save, sync=connector.sync
        )

    def save_state(self, storage_path: str) -> None:
        """Record what the index now holds, after a create or an update."""
        reader = self._reader
        inventory = reader.inventory
        assert inventory is not None, "nothing was read"
        held = inventory.pages.keys() | inventory.unsure | reader.kept
        pages = {
            id: record
            for id, record in (reader.known.pages if reader.known else {}).items()
            if id in held
        }
        for id in reader.failed & pages.keys():
            # No edit stamp matches this, so the next update fetches it again.
            pages[id] = replace(pages[id], last_edited_time="")
        pages.update(reader.fetched)
        NotionState(reader.synced_at, reader.workspace_id, pages).save(storage_path)


__all__ = ["NotionConnector"]
