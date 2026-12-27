"""Which sources can be updated partially, and so refreshed unattended."""

from collections.abc import Mapping
from typing import Any


def incremental_blocker(reader: Mapping[str, Any]) -> str | None:
    """Why a manifest's ``reader`` block cannot be refreshed incrementally.

    ``None`` means it can.
    """
    source_type = reader.get("type")
    if source_type in ("jira", "jiraCloud", "notion", "outline", "github"):
        return None
    if source_type in ("confluence", "confluenceCloud"):
        if reader.get("includeAttachments") is None:
            return "the attachment setting is not stored; rebuild the collection"
        return None
    if source_type == "localFiles":
        return "files sources are refreshed by watching (watch_enabled)"
    return f"{source_type or 'unknown'} sources have no incremental update"
