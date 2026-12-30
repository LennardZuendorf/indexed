"""Configuration and model setup exposed through the core facade."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import BaseModel, Field, field_validator

from indexed.config.errors import ConfigurationError
from indexed.config.store import read_user_settings
from indexed.core.v2._common import resolve_rerank_config as resolve_rerank_config
from indexed.core.v2._common import resolve_search_config as resolve_search_config
from indexed.core.v2.config_models import CoreV2SearchConfig as CoreV2SearchConfig
from indexed.protocols.results import EvidenceMode
from indexed.utils.duration import parse_interval

if TYPE_CHECKING:
    from indexed.core.model_cache import (  # noqa: F401
        DEFAULT_MODEL,
        ensure_model,
        ensure_onnx_export,
        get_cache_info,
        is_model_cached,
    )

DEFAULT_ENGINE = "2"
_RETIRED_ENGINE = (
    "Engine v1 is retired. Remove the v1 selector or use v2. "
    "Build a v1 collection again with `indexed index create`."
)


def evidence_options(
    config: CoreV2SearchConfig,
    mode: EvidenceMode | None,
    max_bytes: int | None,
) -> tuple[EvidenceMode, int | None]:
    """Resolve the same default and override rules on both search surfaces."""
    configured_mode = getattr(config, "evidence_mode", "lead")
    configured_budget = getattr(config, "max_response_bytes", None)
    return (
        mode
        if mode is not None
        else "targeted"
        if configured_mode == "targeted"
        else "lead",
        max_bytes
        if max_bytes is not None
        else (configured_budget if isinstance(configured_budget, int) else None),
    )


def normalize_engine_selector(value: Any, *, persisted: bool = False) -> str:
    """Resolve the sole engine, accepting a stale v1 setting only on reads."""
    normalized = str(value).strip().lower()
    if normalized in {"2", "v2"}:
        return DEFAULT_ENGINE
    if normalized in {"1", "v1"}:
        if persisted:
            logger.warning(_RETIRED_ENGINE)
            return DEFAULT_ENGINE
        raise ConfigurationError(_RETIRED_ENGINE)
    raise ConfigurationError(f"Invalid engine {value!r}. Expected 2 or v2.")


class CoreEngineConfig(BaseModel):
    """Effective engine field kept for script and config compatibility."""

    engine: str = Field(default=DEFAULT_ENGINE, description="Live engine version")

    @field_validator("engine", mode="before")
    @classmethod
    def _check_engine_value(cls, value: Any) -> str:
        # Validating an old config file must not block every command.
        if str(value).strip().lower() in {"1", "v1"}:
            return DEFAULT_ENGINE
        try:
            return normalize_engine_selector(value)
        except ConfigurationError as exc:
            raise ValueError(str(exc)) from exc


class RuntimeConfig(BaseModel):
    """Local search worker shared by eligible app clients."""

    enabled: bool = Field(
        default=True, description="Reuse a background search process on this machine"
    )


class MCPConfig(BaseModel):
    """MCP server configuration."""

    host: str = Field(default="localhost", description="MCP server host")
    port: int = Field(default=8000, ge=1, le=65535, description="MCP server port")
    log_level: str = Field(
        default="WARNING",
        description="MCP server log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)",
    )
    enable_async_pool: bool = Field(
        default=False, description="Enable async processing pool"
    )
    include_index_size: bool = Field(
        default=False, description="Include index size in MCP responses"
    )
    watch_enabled: bool = Field(
        default=False,
        description=(
            "Watch localFiles collections for source changes while the server runs "
            "(opt-in; off keeps startup and behaviour unchanged)"
        ),
    )
    watch_debounce_seconds: float = Field(
        default=2.0,
        gt=0,
        description="Quiet period after the last observed change before one update runs",
    )
    watch_poll_interval_seconds: float = Field(
        default=2.0,
        gt=0,
        description="Seconds between scans of a watched source tree",
    )

    refresh_enabled: bool = Field(
        default=False,
        description=(
            "Refresh remote collections while the server runs (opt-in; read from "
            "the global config and the environment only)"
        ),
    )
    refresh_interval: str = Field(
        default="1h",
        description="Time between refreshes of one collection, at least 5m",
    )

    @field_validator("refresh_interval")
    @classmethod
    def _check_interval(cls, value: str) -> str:
        parse_interval(value)
        return value

    @property
    def managed_debounce_seconds(self) -> float:
        return (
            self.watch_debounce_seconds
            if "watch_debounce_seconds" in self.model_fields_set
            else 5.0
        )


def resolve_refresh_interval(
    environ: Mapping[str, str] | None = None,
) -> float | None:
    """Seconds between refreshes, or ``None`` when this server must not refresh.

    A repository's config or ``.env`` cannot turn it on, since a refresh spends the
    person's token and quota. Windows has no shared publication lock, so it is off.
    """
    if sys.platform == "win32":
        return None
    try:
        config = MCPConfig.model_validate(
            read_user_settings("mcp", ("refresh_enabled", "refresh_interval"), environ)
        )
    except (OSError, ValueError) as exc:
        logger.warning(f"Refresh stays off, its setting cannot be used: {exc}")
        return None
    return parse_interval(config.refresh_interval) if config.refresh_enabled else None


# Keep the CLI setup entry points lazy.
_MODEL_EXPORTS = {
    "DEFAULT_MODEL",
    "ensure_model",
    "ensure_onnx_export",
    "get_cache_info",
    "is_model_cached",
}


def __getattr__(name: str) -> Any:
    if name in _MODEL_EXPORTS:
        return getattr(importlib.import_module("indexed.core.model_cache"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _MODEL_EXPORTS)
