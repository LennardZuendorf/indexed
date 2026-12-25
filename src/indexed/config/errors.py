"""Exception hierarchy for indexed-config."""

from __future__ import annotations


class IndexedError(Exception):
    """Base exception for all indexed errors."""


class ConfigurationError(IndexedError):
    """Base exception for configuration-related errors."""

    #: A lease refused a checkout index that is behind; not a subclass, as MCP
    #: error envelopes name the class.
    stale_checkout = False


class ConfigValidationError(ConfigurationError):
    """Raised when config validation fails for a registered spec."""

    def __init__(self, path: str, detail: str) -> None:
        self.path = path
        self.detail = detail
        super().__init__(f"Invalid config for '{path}': {detail}")


class StorageError(IndexedError):
    """Base exception for storage-related errors."""


class StorageConflictError(StorageError):
    """Raised when local and global storage conflict."""


class WorkspaceSelectionError(StorageError):
    """The workspace definition is unreadable, unsupported or unresolvable."""


def missing_wiring_error(component: str) -> ConfigurationError:
    """Error for a DI dependency the app composition root failed to inject."""
    return ConfigurationError(
        f"{component} must be injected by the app layer; see indexed.composition"
    )
