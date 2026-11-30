"""Configuration loading for Orbit."""

from __future__ import annotations

from dataclasses import dataclass


DEFAULT_BATCH_SIZE = 64
DEFAULT_MAX_DOCS = 10


class ConfigError(ValueError):
    """A configuration value is missing or outside its accepted range."""


@dataclass(frozen=True)
class SyncConfig:
    """Batching and retry settings for one sync run."""

    batch_size: int = DEFAULT_BATCH_SIZE
    max_attempts: int = 5


@dataclass(frozen=True)
class Config:
    """The validated runtime configuration."""

    sync: SyncConfig
    max_docs: int = DEFAULT_MAX_DOCS


def load_config(raw: dict) -> Config:
    """Build a validated config, applying documented defaults.

    ``sync.batch_size`` is optional: a config that names only ``[sync]`` must
    start with the default instead of raising ``KeyError``.
    """
    sync = raw.get("sync") or {}
    batch_size = sync.get("batch_size", DEFAULT_BATCH_SIZE)
    if not isinstance(batch_size, int) or isinstance(batch_size, bool):
        raise ConfigError("sync.batch_size must be an integer")
    if not 1 <= batch_size <= 1024:
        raise ConfigError("sync.batch_size must be between 1 and 1024")
    return Config(sync=SyncConfig(batch_size=batch_size))
