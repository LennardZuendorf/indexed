"""The JSON requests partial sync makes, for both Jira flavours."""

from typing import Any

import requests

from indexed.utils.retry import execute_with_retry
from indexed.utils.strict_reads import bare_url


class JiraAPIError(requests.HTTPError):
    """A failed request; ``response`` carries the status and headers."""


class JiraAuthError(RuntimeError):
    """Jira answered without accepting the credentials."""


def status_of(error: requests.HTTPError) -> int | None:
    return getattr(error.response, "status_code", None)


class JiraApi:
    def __init__(
        self,
        base_url: str,
        headers: dict[str, str],
        auth: tuple[str, str] | None,
        retries: int,
        retry_delay: int,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"Accept": "application/json", **headers}
        self._auth = auth
        self._retries = retries
        self._retry_delay = retry_delay

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"

        def send() -> dict[str, Any]:
            response = requests.request(
                method,
                url,
                headers=self._headers,
                auth=self._auth,
                params=params,
                json=json,
                timeout=(5, 30),
                allow_redirects=False,
            )
            # A rejected token can still get 200 with what anyone may see.
            if "AUTHENTICATED_FAILED" in response.headers.get(
                "X-Seraph-LoginReason", ""
            ):
                raise JiraAuthError(
                    f"Jira rejected the credentials at {bare_url(url)}; check them"
                )
            if 300 <= response.status_code < 400:
                target = bare_url(response.headers.get("Location", ""))
                raise JiraAPIError(
                    f"Jira redirected {bare_url(url)} to {target}; check the URL "
                    "and the credentials",
                    response=response,
                )
            if not response.ok:
                raise JiraAPIError(
                    f"Jira API error {response.status_code} at {bare_url(url)}: "
                    f"{_messages(response)}",
                    response=response,
                )
            return response.json()

        return execute_with_retry(
            send, f"{method} {bare_url(url)}", self._retries, self._retry_delay
        )


def _messages(response: requests.Response) -> str:
    try:
        return "; ".join(response.json()["errorMessages"])[:500]
    except ValueError, KeyError, TypeError:
        return response.reason or "unknown error"
