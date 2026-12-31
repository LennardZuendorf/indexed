"""Portable predicates for recorded links and offline overviews."""

from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True)
class GraphFilters:
    """Combine dimensions by intersection and values within one dimension by union."""

    __pydantic_config__: ClassVar[dict[str, str]] = {"extra": "forbid"}

    collections: list[str] | None = None
    source_types: list[str] | None = None
    groups: list[str] | None = None
    kinds: list[str] | None = None
    include: list[str] | None = None
    exclude: list[str] | None = None
    path_regex: str | None = None
    hide_unused: bool = False
