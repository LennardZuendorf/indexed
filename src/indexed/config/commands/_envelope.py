"""``indexed config`` results for ``--output json``: masked, with their origin."""

from __future__ import annotations

from typing import Any

from indexed.cli import output
from indexed.config.path_utils import get_by_path

from ._helpers import _flatten_dict, _mask_sensitive_raw


def safe(key: str, value: Any) -> Any:
    """``value`` with every secret under it replaced, lists included."""
    return _mask_sensitive_raw(value, key, _clean_leaf)


def _clean_leaf(key: str, value: Any) -> Any:
    if isinstance(value, list):
        return [safe(key, item) for item in value]
    return output.clean_external(value) if isinstance(value, str) else value


def origin(key: str, layers: dict[str, dict[str, Any]]) -> str:
    """The file or layer that set ``key``; ``default`` when none did."""
    for name, layer in layers.items():
        if get_by_path(layer, key) is not None:
            return name
    return "default"


def origins(values: dict[str, Any], config: Any) -> dict[str, str]:
    layers = config.value_layers()
    return {key: origin(key, layers) for key in _flatten_dict(values)}


def value(key: str, raw: Any, config: Any, *, is_default: bool) -> None:
    source = None
    if raw is not None:
        source = "default" if is_default else origin(key, config.value_layers())
    output.set_data({"key": key, "value": safe(key, raw), "source": source})


def listing(values: dict[str, Any], config: Any, section: str | None = None) -> None:
    if section:
        # Matches text mode: any case, and an unknown section lists nothing.
        values = {k: v for k, v in values.items() if k == section.lower()}
    output.set_data({"values": safe("", values), "sources": origins(values, config)})


def change(
    key: str, previous: Any, proposed: Any, *, applied: bool, path: str | None
) -> None:
    if not output.active():
        return
    output.set_data(
        {
            "key": key,
            "previous": safe(key, previous),
            "value": safe(key, proposed),
            "applied": applied,
            "path": path,
        }
    )


def validation(errors: list[tuple[str, str]], config: Any) -> None:
    layers = config.value_layers()
    found = [
        {
            "path": path,
            "message": output.clean_external(message),
            "source": origin(path, layers),
        }
        for path, message in errors
    ]
    output.set_data(
        {
            "valid": not found,
            "errors": found,
            "path": str(config.store.resolved_config_path()),
        }
    )
    if found:
        output.error(
            "config_invalid",
            "; ".join(f"{e['path']}: {e['message']}" for e in found),
            "indexed config list",
        )
