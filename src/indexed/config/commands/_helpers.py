"""Shared helpers for the ``indexed config`` commands.

Value coercion, dict flattening, display formatting, secret masking, and the
defaults-schema / merge logic used by the get / set / list / validate
commands. Kept separate from the thin command modules (thin commands, fat
helpers). Re-exported from ``indexed.config.cli`` for backwards-compatible
imports.
"""

import json
import re
from typing import Any, Callable, Optional
from collections import defaultdict

from indexed.config.env_writer import is_token_count
from indexed.utils.retry import URL_USERINFO


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def setup_command_logging(
    verbose: bool, json_logs: bool, log_level: Optional[str]
) -> None:
    """Configure root logging for a config command from its shared options."""
    from indexed.cli.utils.logging import setup_root_logger

    effective_level = log_level or ("INFO" if verbose else None)
    setup_root_logger(level_str=effective_level, json_mode=json_logs)


# ---------------------------------------------------------------------------
# Value coercion
# ---------------------------------------------------------------------------

# F5: float()/json.loads() happily parse these as non-finite numbers, but a
# user typing them as a config value almost certainly means the literal word
# (e.g. a free-text field containing "nan"), not IEEE NaN/Infinity.
_NON_FINITE_FLOAT_WORDS = {
    "nan",
    "inf",
    "+inf",
    "-inf",
    "infinity",
    "+infinity",
    "-infinity",
}

# A genuine int/float literal never leads with a zero before another digit —
# a zero-padded string like "001" is an identifier (version, ticket number,
# ...) that must stay a string, not become the int 1.
_LEADING_ZERO_NUMERIC_RE = re.compile(r"^[+-]?0\d")


def _coerce_value(value: str) -> Any:
    """
    Convert a string to an appropriate Python type.

    Attempts to interpret the input as a boolean, integer, float, or JSON
    value (list/dict); if none apply, returns the original string. Only
    coerces values that are genuinely numeric/bool/json (F5) — a string that
    merely *resembles* one (a zero-padded id like ``"001"``, or the word
    ``"nan"``) is returned unchanged so identifiers and literal words are
    never silently mangled into numbers.
    """
    # Try bool first
    low = value.lower()
    if low in {"true", "false"}:
        return low == "true"

    if low in _NON_FINITE_FLOAT_WORDS:
        return value

    if not _LEADING_ZERO_NUMERIC_RE.match(value):
        # Try int (handles both positive and negative integers properly)
        try:
            return int(value)
        except ValueError:
            pass

        # Try float
        try:
            return float(value)
        except ValueError:
            pass

    # Try JSON (for lists/dicts)
    try:
        return json.loads(value)
    except json.JSONDecodeError, ValueError:
        pass

    # Return original string if no conversion succeeded
    return value


# ---------------------------------------------------------------------------
# Dict flattening / formatting
# ---------------------------------------------------------------------------


def _flatten_dict(d: dict, parent_key: str = "", sep: str = ".") -> dict[str, Any]:
    """Flatten nested dictionary with dot notation keys."""
    items = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(_flatten_dict(v, new_key, sep=sep).items())
        else:
            items.append((new_key, v))
    return dict(items)


def _format_config_value(value: Any) -> str:
    """
    Produce a display-friendly string for a configuration value.

    Booleans become "true"/"false", empty lists or dicts become "(empty)",
    None becomes "(not set)", non-empty lists are joined with ", ", and dicts
    are summarized as "(N items)".
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    elif isinstance(value, (list, tuple)):
        if not value:
            return "(empty)"
        return ", ".join(str(v) for v in value)
    elif isinstance(value, dict):
        if not value:
            return "(empty)"
        return f"({len(value)} items)"
    elif value is None:
        return "(not set)"
    else:
        return str(value)


# ---------------------------------------------------------------------------
# Secret masking (C1)
# ---------------------------------------------------------------------------


#: Matched against the end of a key segment on a ``_`` boundary, so that
#: ``path`` is not ``pat`` and ``oauth_url`` is not ``auth``.
_SECRET_NAMES = (
    "api_key",
    "access_key",
    "private_key",
    "cookie",
    "auth",
    "authorization",
    "pat",
    "passwd",
    "pwd",
    "credentials",
)


def _is_sensitive_key(key: str) -> bool:
    """
    Determine whether a configuration key should be treated as sensitive.

    Every dot-separated segment counts, so whatever sits under a secret is one.
    """
    for part in key.lower().replace("-", "_").split("."):
        if is_token_count(part):
            continue
        if any(word in part for word in ("token", "password", "secret", "apikey")):
            return True
        if any(part == name or part.endswith(f"_{name}") for name in _SECRET_NAMES):
            return True
    return False


def _masked_config_value(key: str, value: Any) -> str:
    """Format a config value for display, masking sensitive values (C1).

    A sensitive key (per ``_is_sensitive_key``) with a real value shows a
    fixed mask instead of the plaintext; unset/empty values still show as such.
    Credentials inside a URL are masked under any key.
    """
    formatted = _format_config_value(value)
    if _is_sensitive_key(key) and formatted not in ("(not set)", "(empty)"):
        return "*****"
    return URL_USERINFO.sub("//***@", formatted)


def _mask_sensitive_raw(
    value: Any, path: str = "", leaf: Callable[[str, Any], Any] | None = None
) -> Any:
    """Copy ``value`` with every secret masked, for machine-readable output (C1).

    ``leaf`` rewrites what is not a secret.
    """
    if isinstance(value, dict):
        return {
            key: _mask_sensitive_raw(item, f"{path}.{key}" if path else str(key), leaf)
            for key, item in value.items()
        }
    if _is_sensitive_key(path) and value not in (None, ""):
        return "*****"
    return leaf(path, value) if leaf else value


def _describe_value_origin(key: str, layers: dict[str, dict[str, Any]]) -> str:
    """Name the winning layer and any differing value it overrides."""
    from indexed.config.path_utils import get_by_path

    present = [
        (origin, value)
        for origin, layer in layers.items()
        if (value := get_by_path(layer, key)) is not None
    ]
    if not present:
        return "Resolved configuration"

    origin, value = present[0]
    if isinstance(value, dict) and any(
        isinstance(item, dict) for _, item in present[1:]
    ):
        return ", ".join(name for name, _ in present)
    if len(present) > 1:
        previous_origin, previous = present[1]
        if previous != value:
            return f"{origin} (overrides {_masked_config_value(key, previous)} from {previous_origin})"
    return origin


# ---------------------------------------------------------------------------
# Defaults schema + merge (used by `list`)
# ---------------------------------------------------------------------------


def _get_full_config_schema() -> dict[str, dict[str, Any]]:
    """Return user-facing defaults for the live configuration models."""
    from indexed.core.facade_config import CoreEngineConfig, MCPConfig
    from indexed.core.v2.config_models import (
        CoreV2EmbeddingConfig,
        CoreV2RankingConfig,
        CoreV2RerankConfig,
        CoreV2SearchConfig,
    )

    return {
        "core": {
            "engine": CoreEngineConfig().engine,
            "v2": {
                "embedding": CoreV2EmbeddingConfig().model_dump(),
                "search": CoreV2SearchConfig().model_dump(),
                "ranking": CoreV2RankingConfig().model_dump(),
                "rerank": CoreV2RerankConfig().model_dump(),
            },
        },
        "mcp": MCPConfig().model_dump(),
        "logging": {"level": "WARNING", "as_json": False},
        "sources": {},
    }


def _merge_with_defaults(
    raw_config: dict[str, Any],
    defaults_schema: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Merge raw config with defaults, tracking which values are manually set.

    Returns a dict where each key maps to ``{"value": Any, "is_default": bool}``
    grouped by section.
    """
    flat_raw = _flatten_dict(raw_config) if raw_config else {}
    flat_defaults = _flatten_dict(defaults_schema) if defaults_schema else {}

    result: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    all_keys = set(flat_raw.keys()) | set(flat_defaults.keys())

    for key in sorted(all_keys):
        parts = key.split(".", 1)
        section = parts[0]
        subkey = parts[1] if len(parts) > 1 else key

        # Skip workspace - handled separately
        if section == "workspace":
            continue

        if key in flat_raw:
            result[section][subkey] = {
                "value": flat_raw[key],
                "is_default": False,
            }
        elif key in flat_defaults:
            result[section][subkey] = {
                "value": flat_defaults[key],
                "is_default": True,
            }

    return dict(result)
