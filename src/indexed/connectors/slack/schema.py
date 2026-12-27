"""Configuration schema for the Slack connector."""

import os

from pydantic import BaseModel, ConfigDict, Field, field_validator

_API_URLS = ("https://slack.com/api", "https://slack-gov.com/api")


class SlackConfig(BaseModel):
    """Which Slack channels to index, and how."""

    model_config = ConfigDict(hide_input_in_errors=True)

    channels: list[str] = Field(
        min_length=1, description="Channel names or IDs to index"
    )
    max_chunk_tokens: int = Field(512, ge=64, le=2048)
    max_age_days: int = Field(
        365, ge=0, description="Index only the last N days; 0 for no limit"
    )
    max_threads: int = Field(
        500, ge=0, description="Newest threads kept per channel; 0 for no limit"
    )
    include_files: bool = Field(
        True, description="Index canvases and file contents (needs files:read)"
    )
    url: str = Field(_API_URLS[0], description="Slack Web API URL")

    @field_validator("channels")
    @classmethod
    def _clean_channels(cls, value: list[str]) -> list[str]:
        channels = [channel.strip().lstrip("#").strip() for channel in value]
        if not all(channels):
            raise ValueError("a channel name or ID is empty")
        return channels

    @field_validator("url")
    @classmethod
    def _slack_only(cls, value: str) -> str:
        # The token is sent to this URL.
        url = value.strip().rstrip("/")
        if url not in _API_URLS:
            raise ValueError(f"must be one of {', '.join(_API_URLS)}")
        return url

    def get_token(self) -> str:
        """Return the token from the SLACK_TOKEN env var."""
        token = os.getenv("SLACK_TOKEN", "").strip()
        if not token:
            raise ValueError("SLACK_TOKEN not set in environment or .env")
        # A bad header value gets quoted in HTTP errors and logs; never quote it.
        if not all("!" <= char <= "~" for char in token):
            raise ValueError("SLACK_TOKEN has spaces or non-ASCII characters")
        return token


__all__ = ["SlackConfig"]
