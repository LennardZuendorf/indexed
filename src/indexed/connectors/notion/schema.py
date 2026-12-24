"""Configuration schema for the Notion connector."""

import os
import re
from typing import Optional
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

_ID_RE = re.compile(
    r"(?:^|-)([0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I
)


def normalize_id(value: str) -> str:
    """Return the dashed UUID named by a Notion id or URL."""
    text = value.strip()
    if "://" in text:
        url = urlparse(text)
        # ``p`` is the page peeked at inside a database view.
        peeked = parse_qs(url.query).get("p")
        text = peeked[0] if peeked else url.path.rstrip("/").rsplit("/", 1)[-1]
    match = _ID_RE.search(text)
    if not match:
        raise ValueError(f"Not a Notion id or URL: {value!r}")
    return str(UUID(match.group(1)))


class NotionConfig(BaseModel):
    """What to index from a Notion workspace, and how."""

    model_config = ConfigDict(hide_input_in_errors=True)

    token: Optional[str] = Field(
        None, repr=False, description="Notion integration token (env: NOTION_TOKEN)"
    )
    pages: Optional[list[str]] = Field(
        None, description="Page ids or URLs to index with everything under them"
    )
    databases: Optional[list[str]] = Field(
        None, description="Database ids or URLs to index with every row"
    )
    exclude: Optional[list[str]] = Field(
        None, description="Page trees and databases to leave out"
    )
    database_filters: Optional[dict[str, dict]] = Field(
        None, description="Notion filter object per database or data source id"
    )
    include_attachments: bool = Field(True, description="Download and parse files")
    include_comments: bool = Field(True, description="Index page-level comments")
    ocr_enabled: bool = Field(True, description="OCR image attachments")
    max_attachment_size_mb: int = Field(10, ge=1, le=100)
    max_chunk_tokens: int = Field(512, ge=64, le=2048)
    batch_size: int = Field(100, ge=1, le=100, description="Results per API page")
    max_concurrent_requests: int = Field(3, ge=1, le=10)

    @field_validator("pages", "databases", "exclude")
    @classmethod
    def _normalize_ids(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        return None if value is None else [normalize_id(v) for v in value]

    @field_validator("database_filters")
    @classmethod
    def _normalize_keys(
        cls, value: Optional[dict[str, dict]]
    ) -> Optional[dict[str, dict]]:
        if value is None:
            return None
        return {normalize_id(key): item for key, item in value.items()}

    def get_token(self) -> str:
        """Return the token from config or the NOTION_TOKEN env var."""
        token = (self.token or os.getenv("NOTION_TOKEN") or "").strip()
        if not token:
            raise ValueError("NOTION_TOKEN not set in config or environment")
        # A bad header value gets quoted in HTTP errors and logs; never quote it.
        if not all("!" <= char <= "~" for char in token):
            raise ValueError("NOTION_TOKEN has spaces or non-ASCII characters")
        return token


__all__ = ["NotionConfig", "normalize_id"]
