"""Human-readable overview of the resolved configuration."""

from typing import Any

from rich.text import Text

from indexed.cli.utils.components.info_row import print_fact_rows
from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console, render_user_text
from indexed.config.service import ConfigService
from indexed.core.result_identity import strip_control

from ._helpers import (
    _describe_value_origin,
    _get_full_config_schema,
    _masked_config_value,
    _merge_with_defaults,
)

SELECT_DEFAULTS = {
    ("core", "v1.embedding.model_name"),
    ("core", "v1.embedding.provider"),
    ("core", "v1.storage.type"),
    ("logging", "level"),
}


def render_config_overview(
    config: ConfigService,
    raw: dict[str, Any],
    section: str | None,
    show_defaults: bool,
) -> None:
    """Render the keys, effective values and their origins."""
    section_filter = section.lower() if section else None
    title = (
        f"Configuration: {section_filter.title()}"
        if section_filter
        else "Configuration Overview"
    )
    console.print(locator_heading(title, target=console))

    merged = _merge_with_defaults(
        {key: value for key, value in raw.items() if key != "_schema_version"},
        _get_full_config_schema(),
    )
    layers = config.value_layers()
    for section_name, settings in sorted(merged.items()):
        if section_filter and section_filter != section_name:
            continue
        rows = []
        for key, info in sorted(settings.items()):
            is_default = info["is_default"]
            if (
                is_default
                and not show_defaults
                and (section_name, key) not in SELECT_DEFAULTS
            ):
                continue
            path = f"{section_name}.{key}"
            if section_name == key and not isinstance(raw.get(section_name), dict):
                path = section_name
            value = _masked_config_value(path, info["value"])
            origin = "Default" if is_default else _describe_value_origin(path, layers)
            rows.append((path, f"{value}  ·  {origin}"))

        if rows:
            console.print()
            console.print(
                render_user_text(
                    strip_control(section_name.replace("_", " ").title()),
                    style="bold",
                    target=console,
                )
            )
            print_fact_rows(console, rows)

    workspace = config.get_workspace_config()
    if workspace and not section_filter:
        console.print()
        console.print(Text("Workspace", style="bold"))
        print_fact_rows(console, list(workspace.items()))
