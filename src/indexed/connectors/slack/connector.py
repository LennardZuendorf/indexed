"""Slack connector: the threads and messages of the listed channels."""

from typing import Any, ClassVar

from indexed.config import ConfigService, ConfigurationError
from indexed.protocols import ConnectorMetadata, ConnectorRun, Manifest

from .schema import SlackConfig
from .slack_document_converter import SlackDocumentConverter
from .slack_reader import SlackReader

_NAMESPACE = "sources.slack"
# manifest reader key -> config field
_REPLAYED = {
    "channelIds": "channels",
    "apiUrl": "url",
    "maxChunkTokens": "max_chunk_tokens",
    "maxAgeDays": "max_age_days",
    "maxThreads": "max_threads",
    "includeFiles": "include_files",
}


class SlackConnector:
    """Connector for listed Slack channels."""

    META: ClassVar[ConnectorMetadata] = ConnectorMetadata(
        name="slack",
        display_name="Slack",
        description="Index the threads and messages of listed Slack channels",
        config_class=SlackConfig,
        version="1.0.0",
        min_core_version="1.0.0",
        example="indexed index create slack --channel general --collection chat",
    )

    def __init__(self, config: SlackConfig) -> None:
        self._reader = SlackReader(
            config.get_token(),
            config.channels,
            config.url,
            max_chunk_tokens=config.max_chunk_tokens,
            max_age_days=config.max_age_days,
            max_threads=config.max_threads,
            include_files=config.include_files,
        )
        self._converter = SlackDocumentConverter(
            max_chunk_tokens=config.max_chunk_tokens
        )

    @property
    def reader(self) -> SlackReader:
        return self._reader

    @property
    def converter(self) -> SlackDocumentConverter:
        return self._converter

    @property
    def connector_type(self) -> str:
        return "slack"

    @classmethod
    def config_spec(cls) -> dict:
        specs = {
            name: {
                "type": str(field.annotation),
                "required": field.is_required(),
                "secret": False,
                "default": None if field.is_required() else field.default,
                "description": field.description or name.replace("_", " "),
            }
            for name, field in SlackConfig.model_fields.items()
        }
        # Not a config field: the token never goes into config.toml.
        specs["token"] = {
            "type": "str",
            "required": True,
            "secret": True,
            "default": "SLACK_TOKEN",
            "description": "Slack app token, from the environment or .env",
        }
        return specs

    @classmethod
    def from_config(cls, config_service: ConfigService) -> "SlackConnector":
        config_service.register(SlackConfig, path=_NAMESPACE)
        try:
            config = config_service.bind().get(SlackConfig)
        except KeyError:
            raise ConfigurationError("Name at least one channel with --channel")
        return cls(config)

    @classmethod
    def from_manifest(
        cls, manifest: Manifest, config_service: Any, *, storage_path: str
    ) -> ConnectorRun:
        """Rebuild for an update, which re-reads every channel in full."""
        stored = manifest.reader.model_dump(by_alias=True)
        if not stored.get("channelIds"):
            raise ConfigurationError("The Slack manifest has no channelIds")
        config_service.load_raw()  # only for its .env: the token may live there
        connector = cls(
            SlackConfig.model_validate(
                {
                    field: stored[key]
                    for key, field in _REPLAYED.items()
                    if stored.get(key) is not None
                }
            )
        )
        return ConnectorRun(
            connector.reader, connector.converter, [], None, snapshot=True
        )


__all__ = ["SlackConnector"]
