"""Unified Jira document reader supporting both Cloud and Server/DC instances.

This module consolidates the previously separate JiraCloudDocumentReader and
JiraDocumentReader into a single parameterized class, following DRY principles.
"""

from enum import Enum
from typing import Any, Iterator, Optional
from atlassian import Jira
from loguru import logger

from indexed.utils.retry import execute_with_retry
from indexed.utils.batch import read_items_in_batches
from indexed.utils.strict_reads import bare_url, fail_if_transient

from ._attachments import may_succeed_later


class JiraAuthType(str, Enum):
    """Authentication type for Jira connection."""

    CLOUD = "cloud"
    SERVER_TOKEN = "server_token"
    SERVER_CREDENTIALS = "server_credentials"


class UnifiedJiraDocumentReader:
    """Unified reader for Jira Cloud and Server/DC with parameterized auth.

    This class replaces the separate JiraCloudDocumentReader and JiraDocumentReader
    classes, consolidating ~95% duplicate code into a single implementation.

    Args:
        base_url: Base URL of the Jira instance
        query: JQL query to fetch issues
        auth_type: Type of authentication to use (cloud, server_token, server_credentials)
        email: Email for Cloud authentication (required if auth_type=CLOUD)
        api_token: API token for Cloud authentication (required if auth_type=CLOUD)
        token: Personal Access Token for Server (required if auth_type=SERVER_TOKEN)
        login: Username for Server credentials auth (required if auth_type=SERVER_CREDENTIALS)
        password: Password for Server credentials auth (required if auth_type=SERVER_CREDENTIALS)
        batch_size: Number of issues to fetch per batch (default: 500)
        number_of_retries: Number of retry attempts on failure (default: 3)
        retry_delay: Delay in seconds between retries (default: 1)
        max_skipped_items_in_row: Max consecutive items to skip before failing (default: 5)

    Example:
        # Cloud authentication
        reader = UnifiedJiraDocumentReader(
            base_url="https://example.atlassian.net",
            query="project = PROJ",
            auth_type=JiraAuthType.CLOUD,
            email="user@example.com",
            api_token="token123"
        )

        # Server token authentication
        reader = UnifiedJiraDocumentReader(
            base_url="https://jira.example.com",
            query="project = PROJ",
            auth_type=JiraAuthType.SERVER_TOKEN,
            token="token123"
        )

        # Server credentials authentication
        reader = UnifiedJiraDocumentReader(
            base_url="https://jira.example.com",
            query="project = PROJ",
            auth_type=JiraAuthType.SERVER_CREDENTIALS,
            login="username",
            password="password"
        )
    """

    def __init__(
        self,
        base_url: str,
        query: str,
        auth_type: JiraAuthType = JiraAuthType.CLOUD,
        email: Optional[str] = None,
        api_token: Optional[str] = None,
        token: Optional[str] = None,
        login: Optional[str] = None,
        password: Optional[str] = None,
        batch_size: int = 500,
        number_of_retries: int = 3,
        retry_delay: int = 1,
        max_skipped_items_in_row: int = 5,
        include_attachments: bool = False,
        max_attachment_size_mb: int = 10,
    ):
        """Initialize the unified Jira document reader."""
        # Validate authentication parameters
        self._validate_auth(auth_type, email, api_token, token, login, password)

        # Validate URL format matches auth type
        self._validate_url(base_url, auth_type)

        # Store configuration
        self.base_url = base_url
        self.query = query
        self.auth_type = auth_type
        self.email = email
        self.api_token = api_token
        self.token = token
        self.login = login
        self.password = password
        self.batch_size = batch_size
        self.number_of_retries = number_of_retries
        self.retry_delay = retry_delay
        self.max_skipped_items_in_row = max_skipped_items_in_row
        self.include_attachments = include_attachments
        self.max_attachment_size_bytes = max_attachment_size_mb * 1024 * 1024
        self._transient_failures = 0
        # What the connector set beside the reader that shapes documents.
        self.content_settings: dict[str, Any] = {}
        self.fields = (
            "summary,description,comment,attachment,updated"
            if include_attachments
            else "summary,description,comment,updated"
        )

        # Initialize Jira client based on auth type
        self._client = self._create_client()

    @staticmethod
    def _validate_auth(
        auth_type: JiraAuthType,
        email: Optional[str],
        api_token: Optional[str],
        token: Optional[str],
        login: Optional[str],
        password: Optional[str],
    ) -> None:
        """Validate auth parameters for the chosen auth type.

        Raises:
            ValueError: If required authentication parameters are missing
        """
        if auth_type == JiraAuthType.CLOUD:
            if not email or not api_token:
                raise ValueError(
                    "Cloud authentication requires both 'email' and 'api_token'"
                )
        elif auth_type == JiraAuthType.SERVER_TOKEN:
            if not token:
                raise ValueError("Token authentication requires 'token'")
        elif auth_type == JiraAuthType.SERVER_CREDENTIALS:
            if not login or not password:
                raise ValueError(
                    "Credential authentication requires both 'login' and 'password'"
                )

    @staticmethod
    def _validate_url(base_url: str, auth_type: JiraAuthType) -> None:
        """Validate URL format matches auth type.

        Raises:
            ValueError: If URL format doesn't match the auth type
        """
        from .._url_guard import is_cloud_host

        is_cloud_url = is_cloud_host(base_url)

        if auth_type == JiraAuthType.CLOUD and not is_cloud_url:
            raise ValueError(
                "Cloud URLs must end with .atlassian.net (e.g., https://example.atlassian.net)"
            )

        if (
            auth_type
            in (
                JiraAuthType.SERVER_TOKEN,
                JiraAuthType.SERVER_CREDENTIALS,
            )
            and is_cloud_url
        ):
            raise ValueError(
                "Server/DC URLs should not end with .atlassian.net. "
                "Use your on-premise Jira URL instead."
            )

    def _create_client(self) -> Jira:
        """Create Jira client based on auth type.

        Returns:
            Configured Jira client instance
        """
        if self.auth_type == JiraAuthType.CLOUD:
            return Jira(
                url=self.base_url,
                username=self.email,
                password=self.api_token,
                cloud=True,
            )
        elif self.auth_type == JiraAuthType.SERVER_TOKEN:
            return Jira(url=self.base_url, token=self.token)
        else:  # SERVER_CREDENTIALS
            return Jira(
                url=self.base_url,
                username=self.login,
                password=self.password,
                cloud=False,
            )

    def read_all_documents(self):
        """Read all documents matching the JQL query.

        When include_attachments is enabled, each issue dict gets an
        ``attachments`` key with a list of ``{filename, bytes, mimeType}`` dicts.

        Returns:
            List of Jira issues as dictionaries
        """
        issues = self.__read_items()
        if not self.include_attachments:
            return issues

        enriched = []
        for issue in issues:
            self.download_attachments(issue)
            enriched.append(issue)
        return enriched

    def download_attachments(self, issue: dict) -> bool:
        """Set ``issue["attachments"]``; ``False`` if one may download next time."""
        failures = self._transient_failures
        downloaded: list[dict] = []
        for att in issue.get("fields", {}).get("attachment", []):
            size = att.get("size", 0)
            if size > self.max_attachment_size_bytes:
                logger.warning(
                    f"Skipping attachment {att.get('filename')} "
                    f"({size / 1024 / 1024:.1f} MB) — exceeds limit"
                )
                continue
            data = self._fetch_attachment_bytes(att["content"])
            if data:
                downloaded.append(
                    {
                        "filename": att.get("filename", "unknown"),
                        "bytes": data,
                        "mimeType": att.get("mimeType", ""),
                    }
                )
        issue["attachments"] = downloaded
        return failures == self._transient_failures

    def request_auth(self) -> tuple[dict[str, str], tuple[str, str] | None]:
        """``(headers, basic auth)`` for a plain HTTP request."""
        if self.auth_type == JiraAuthType.SERVER_TOKEN:
            return {"Authorization": f"Bearer {self.token}"}, None
        # Validated as present for the chosen auth type.
        if self.auth_type == JiraAuthType.SERVER_CREDENTIALS:
            return {}, (str(self.login), str(self.password))
        return {}, (str(self.email), str(self.api_token))

    def _fetch_attachment_bytes(self, url: str) -> bytes | None:
        """Download attachment bytes via a direct HTTP request."""
        from .._url_guard import warn_if_off_origin

        if not warn_if_off_origin(url, self.base_url):
            return None

        try:
            import requests as req

            headers, auth = self.request_auth()
            response = req.get(url, headers=headers, auth=auth, timeout=60)
            response.raise_for_status()
            return response.content
        except Exception as e:
            fail_if_transient(
                f"Jira: could not download attachment {bare_url(url)}", cause=e
            )
            status = getattr(getattr(e, "response", None), "status_code", None)
            if may_succeed_later(status):
                self._transient_failures += 1
            logger.warning(f"Failed to download attachment: {url}")
            return None

    def get_number_of_documents(self) -> int:
        """Get the total count of documents matching the query.

        Returns:
            Total number of issues matching the JQL query
        """

        def do_request():
            if self.auth_type == JiraAuthType.CLOUD:
                result = self._client.approximate_issue_count(self.query) or {}
                return int(result.get("count", 0))
            result = (
                self._client.jql(self.query, fields=self.fields, start=0, limit=1) or {}
            )
            return result.get("total", 0)

        return execute_with_retry(
            do_request,
            f"Getting document count for query: {self.query}",
            self.number_of_retries,
            self.retry_delay,
        )

    def get_reader_details(self) -> dict:
        """Get reader configuration details.

        Returns:
            Dictionary containing reader type and configuration
        """
        # Use appropriate type based on auth type
        reader_type = "jiraCloud" if self.auth_type == JiraAuthType.CLOUD else "jira"

        return {
            "type": reader_type,
            "baseUrl": self.base_url,
            "query": self.query,
            "batchSize": self.batch_size,
            "fields": self.fields,
            "includeAttachments": self.include_attachments,
            **self.content_settings,
        }

    def __read_items(self) -> Iterator[dict[str, Any]]:
        """Read items in batches using the batch utility."""
        if self.auth_type == JiraAuthType.CLOUD:
            return self.__read_items_cloud()
        return self.__read_items_server()

    def __read_items_cloud(self) -> Iterator[dict[str, Any]]:
        """Read Cloud issues via Enhanced JQL API with nextPageToken pagination."""

        def read_batch_func(
            start_at: int,
            batch_size: int,
            cursor: str | None,
        ) -> dict[str, Any]:
            def do_request() -> dict[str, Any]:
                return (
                    self._client.enhanced_jql(
                        jql=self.query,
                        fields=self.fields,
                        limit=batch_size,
                        nextPageToken=cursor,
                    )
                    or {}
                )

            result = execute_with_retry(
                do_request,
                f"Requesting Cloud items at {start_at} with max {batch_size}",
                self.number_of_retries,
                self.retry_delay,
            )
            issues = result.get("issues", [])
            result["issues"] = issues
            if result.get("nextPageToken"):
                result["_continuation_total"] = start_at + len(issues) + 1
            else:
                result["_continuation_total"] = start_at + len(issues)
            return result

        return read_items_in_batches(
            read_batch_func,
            fetch_items_from_result_func=lambda result: result["issues"],
            fetch_total_from_result_func=lambda result: result["_continuation_total"],
            batch_size=self.batch_size,
            max_skipped_items_in_row=self.max_skipped_items_in_row,
            itemsName="issues",
            source=f"Jira query {self.query!r}",
            cursor_parser=UnifiedJiraDocumentReader.__parse_next_page_token,
        )

    def __read_items_server(self) -> Iterator[dict[str, Any]]:
        def read_batch_func(start_at: int, batch_size: int) -> dict[str, Any]:
            return self.__request_items(start_at=start_at, max_results=batch_size)

        return read_items_in_batches(
            read_batch_func,
            fetch_items_from_result_func=lambda result: result["issues"],
            fetch_total_from_result_func=lambda result: result["total"],
            batch_size=self.batch_size,
            max_skipped_items_in_row=self.max_skipped_items_in_row,
            itemsName="issues",
            source=f"Jira query {self.query!r}",
        )

    @staticmethod
    def __parse_next_page_token(result: dict[str, Any]) -> str | None:
        """Extract nextPageToken for cursor-based pagination."""
        return result.get("nextPageToken")

    def __request_items(self, start_at: int, max_results: int):
        """Request a batch of items from Jira.

        Args:
            start_at: Starting index for pagination
            max_results: Maximum number of results to return

        Returns:
            Dictionary with 'issues' and 'total' keys
        """

        def do_request():
            result = (
                self._client.jql(
                    self.query,
                    fields=self.fields,
                    start=start_at,
                    limit=max_results,
                )
                or {}
            )
            return {
                "issues": result.get("issues", []),
                "total": result.get("total", 0),
            }

        return execute_with_retry(
            do_request,
            f"Requesting items at {start_at} with max {max_results}",
            self.number_of_retries,
            self.retry_delay,
        )
