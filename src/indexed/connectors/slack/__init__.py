"""Slack connector."""

from .connector import SlackConnector
from .schema import SlackConfig

__all__ = ["SlackConfig", "SlackConnector"]
