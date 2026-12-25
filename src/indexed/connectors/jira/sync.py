"""Partial sync of a Jira query (``indexed.protocols.sync``).

Lists keys with a token of their ``updated`` stamp and child ids, fetches what
changed and confirms each deletion candidate by key, then against the stored query.
"""

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

import requests
from loguru import logger

from indexed.protocols import MIN_ABSENCE, Fetched, Listing
from indexed.utils.strict_reads import IncompleteReadError, fail_if_strict

from ._api import JiraAPIError, JiraApi, JiraAuthError, status_of
from ._jql import where_clause

_COMMENT_PAGE = 100
_QUERY_CHECK = 50  # the most ``reconcileIssues`` takes
_SPLIT = (400, 500, 502, 504)


def _chunks(items: Sequence[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(items), size):
        yield list(items[start : start + size])


def _project(key: str) -> str | None:
    project, dash, _ = key.rpartition("-")
    return project if dash else None


def _token(issue: dict[str, Any]) -> str:
    """``updated`` and a hash of the children, which may change without moving it."""
    fields = issue["fields"]
    comment = fields.get("comment") or {}
    children = [
        comment.get("total"),
        sorted([str(c["id"]), c.get("updated")] for c in comment.get("comments", [])),
        sorted(str(a["id"]) for a in fields.get("attachment") or []),
    ]
    digest = sha256(json.dumps(children).encode()).hexdigest()[:16]
    return f"{fields['updated']}:{digest}"


def _truncates(warning: str) -> bool:
    return "truncat" in warning.lower() or "limit" in warning.lower()


class JiraSync:
    """What Cloud and Server/DC share. ``reader`` gives settings and downloads."""

    _api_path: str
    _identity_fields: tuple[str, ...]
    _fetch_batch: int

    def __init__(self, reader: Any) -> None:
        self._reader = reader

    @property
    def _api(self) -> JiraApi:
        headers, auth = self._reader.request_auth()
        return JiraApi(
            self._reader.base_url,
            headers,
            auth,
            self._reader.number_of_retries,
            self._reader.retry_delay,
        )

    def _check_identity(self) -> None:
        user = self._api.request("GET", f"{self._api_path}/myself")
        if not any(user.get(field) for field in self._identity_fields):
            raise JiraAuthError("Jira did not say who is signed in; check credentials")

    # --- SourceSync -----------------------------------------------------------

    def listing(self, known: Set[str]) -> Listing:
        self._check_identity()
        fields = ["updated", "comment"]
        if self._reader.include_attachments:
            fields.append("attachment")
        warnings: list[str] = []
        items = {
            issue["key"]: _token(issue)
            for issue in self._search(self._reader.query, fields, warnings=warnings)
        }
        if cut := next(filter(_truncates, warnings), None):
            raise IncompleteReadError(f"Jira search results are incomplete: {cut}")
        containers = {key: project for key in items if (project := _project(key))}
        return Listing(items=items, containers=containers)

    def fetch(self, ids: Sequence[str]) -> Iterable[Fetched]:
        fields = self._reader.fields.split(",")
        for batch in _chunks(ids, self._fetch_batch):
            issues, partial = self._read_issues(batch, fields)
            ready: list[Fetched] = []
            for key in batch:
                # Absent: deleted, or moved to another key.
                issue = issues.get(key.casefold())
                if issue is None:
                    continue
                issue["key"] = key
                complete = self._read_comments(issue)
                if complete is None:
                    continue
                if self._reader.include_attachments:
                    complete = self._reader.download_attachments(issue) and complete
                ready.append(Fetched(key, issue, complete and key not in partial))
            # A token revoked mid-read hides restricted comments without an error.
            self._check_identity()
            yield from ready

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        self._check_identity()
        gone, present = self._look_up(ids)
        where = where_clause(self._reader.query)
        for chunk in _chunks(sorted(present), _QUERY_CHECK):
            clause = f"id in ({', '.join(chunk)})"
            scoped = f"({where}) AND {clause}" if where else clause
            keys = {issue_id: present[issue_id] for issue_id in chunk}
            gone.update(self._left_the_query(keys, clause, scoped, absent_since))
        if gone:
            # Anonymous answers look like deletions: prove the identity held.
            self._check_identity()
        return gone

    def container_of(self, doc_id: str, url: str) -> str | None:
        return _project(doc_id)

    # --- per flavour ----------------------------------------------------------

    def _search(
        self,
        jql: str,
        fields: list[str],
        reconcile: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Every match of ``jql``, to the last page, or raise."""
        raise NotImplementedError

    def _matching(self, jql: str, **options: Any) -> set[str]:
        return {str(issue["id"]) for issue in self._search(jql, ["updated"], **options)}

    def _left_the_query(
        self,
        keys: dict[str, str],
        clause: str,
        scoped: str,
        absent_since: Mapping[str, datetime],
    ) -> set[str]:
        """Which of ``{numeric id: key}``, all existing, the stored query drops."""
        raise NotImplementedError

    def _read_issues(
        self, keys: list[str], fields: list[str]
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """``({casefolded key: issue}, keys read only in part)``."""
        raise NotImplementedError

    def _look_up(self, keys: Sequence[str]) -> tuple[set[str], dict[str, str]]:
        """``(keys that no longer name an issue, {numeric id: key still there})``."""
        raise NotImplementedError

    # --- comments -------------------------------------------------------------

    def _read_comments(self, issue: dict[str, Any]) -> bool | None:
        """Fill in the comments past the first batch.

        ``None`` if the issue is gone, ``False`` if they could not all be read.
        """
        embedded = issue["fields"].get("comment") or {}
        first = embedded.get("comments", [])
        total = embedded.get("total", len(first))
        if total <= len(first):
            return True
        comments: dict[str, dict[str, Any]] = {}
        start = 0
        failed = False
        try:
            while True:
                page = self._api.request(
                    "GET",
                    f"{self._api_path}/issue/{issue['key']}/comment",
                    params={"startAt": start, "maxResults": _COMMENT_PAGE},
                )["comments"]
                if not page:
                    break
                before = len(comments)
                comments.update((str(c["id"]), c) for c in page)
                if len(comments) == before:  # the offset was ignored
                    break
                start += len(page)
        except JiraAPIError as error:
            if status_of(error) == 404:
                return None
            fail_if_strict(f"Jira: could not read comments of {issue['key']}", error)
            logger.warning(f"Failed to read comments of {issue['key']}: {error}")
            failed = True
        if len(comments) > len(first):
            embedded["comments"] = list(comments.values())
        return not failed and len(comments) >= total


class CloudJiraSync(JiraSync):
    _api_path = "/rest/api/3"
    _identity_fields = ("accountId",)
    _fetch_batch = 100  # ``issue/bulkfetch`` with comments takes no more

    def _search(
        self,
        jql: str,
        fields: list[str],
        reconcile: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": 5000}
        if reconcile:
            body["reconcileIssues"] = [int(i) for i in reconcile]
        seen: set[str] = set()
        while True:
            page = self._api.request(
                "POST", f"{self._api_path}/search/jql", json=dict(body)
            )
            if warnings is not None:
                warnings.extend(str(w) for w in page.get("warnings") or [])
            yield from page["issues"]
            token = page.get("nextPageToken")
            if not token:
                if page.get("isLast") is False:
                    raise IncompleteReadError("Jira search ended without a next page")
                return
            if token in seen:
                raise IncompleteReadError("Jira search repeated a page token")
            seen.add(token)
            body["nextPageToken"] = token

    def _bulk_fetch(
        self, keys: list[str], fields: list[str]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``(issues, errors)``; a key that is in neither was not found."""
        result = self._api.request(
            "POST",
            f"{self._api_path}/issue/bulkfetch",
            json={"issueIdsOrKeys": keys, "fields": fields},
        )
        return result["issues"], result.get("issueErrors") or []

    def _resolve(
        self, keys: list[str], fields: list[str]
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """``({casefolded key: issue}, keys Jira could not answer for)``.

        An error names an id only, so what a batch leaves open is asked singly.
        """
        issues, errors = self._bulk_fetch(keys, fields)
        found = {issue["key"].casefold(): issue for issue in issues}
        if not errors:
            return found, set()
        broken = {str(error.get("id")) for error in errors}
        open_keys = [
            key
            for key in keys
            if key.casefold() not in found or str(found[key.casefold()]["id"]) in broken
        ]
        if len(keys) == 1:
            return found, set(open_keys)
        failed: set[str] = set()
        for key in open_keys:
            found.pop(key.casefold(), None)
            single, unanswered = self._resolve([key], fields)
            found.update(single)
            failed |= unanswered
        return found, failed

    def _read_issues(
        self, keys: list[str], fields: list[str]
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        found, failed = self._resolve(keys, fields)
        if failed:
            message = f"Jira could not return {', '.join(sorted(failed))}"
            fail_if_strict(message)
            logger.warning(message)
        return found, failed

    def _look_up(self, keys: Sequence[str]) -> tuple[set[str], dict[str, str]]:
        gone: set[str] = set()
        present: dict[str, str] = {}
        for batch in _chunks(keys, self._fetch_batch):
            found, failed = self._resolve(batch, ["updated"])
            for key in batch:
                if issue := found.get(key.casefold()):
                    present[str(issue["id"])] = key
                elif key not in failed:
                    gone.add(key)
        return gone, present

    def _left_the_query(
        self,
        keys: dict[str, str],
        clause: str,
        scoped: str,
        absent_since: Mapping[str, datetime],
    ) -> set[str]:
        warnings: list[str] = []
        matching = self._matching(scoped, reconcile=list(keys), warnings=warnings)
        if warnings:
            logger.warning(f"Jira search warned, keeping the issues: {warnings[0]}")
            return set()
        return {key for issue_id, key in keys.items() if issue_id not in matching}


class ServerJiraSync(JiraSync):
    _api_path = "/rest/api/2"
    _identity_fields = ("name", "key")
    _fetch_batch = 50

    def _search(
        self,
        jql: str,
        fields: list[str],
        reconcile: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        start = 0
        previous: list[str] = []
        while True:  # to the first empty page: a low total would look like deletions
            page = self._api.request(
                "POST",
                f"{self._api_path}/search",
                json={
                    "jql": jql,
                    "fields": fields,
                    "startAt": start,
                    "maxResults": 1000,
                },
            )["issues"]
            if not page:
                return
            keys = [issue["key"] for issue in page]
            if keys == previous:
                raise IncompleteReadError("Jira search repeated a page")
            previous = keys
            yield from page
            start += len(page)

    def _left_the_query(
        self,
        keys: dict[str, str],
        clause: str,
        scoped: str,
        absent_since: Mapping[str, datetime],
    ) -> set[str]:
        # The search index can lag: an id it does not know at all proves nothing,
        # and one the query misses must still be missed MIN_ABSENCE later.
        indexed = self._matching(clause)
        matching = self._matching(scoped)
        now = datetime.now(timezone.utc)
        return {
            key
            for issue_id, key in keys.items()
            if issue_id in indexed
            and issue_id not in matching
            and now - absent_since[key] >= MIN_ABSENCE
        }

    def _get_issue(self, key: str, fields: list[str]) -> dict[str, Any] | None:
        """The issue now answering to ``key``; ``None`` only if Jira says it is none."""
        try:
            return self._api.request(
                "GET",
                f"{self._api_path}/issue/{key}",
                params={"fields": ",".join(fields)},
            )
        except JiraAPIError as error:
            if status_of(error) == 404 and _from_jira(error):
                return None
            raise

    def _read_issues(
        self, keys: list[str], fields: list[str]
    ) -> tuple[dict[str, dict[str, Any]], set[str]]:
        quoted = ", ".join(f'"{key}"' for key in keys)
        try:
            issues = list(self._search(f"key in ({quoted})", fields))
        except (JiraAPIError, requests.ReadTimeout) as error:
            # One unknown key, or one heavy issue, fails the whole query: split
            # until it is alone.
            if isinstance(error, JiraAPIError) and status_of(error) not in _SPLIT:
                raise
            if len(keys) > 1:
                found: dict[str, dict[str, Any]] = {}
                half = len(keys) // 2
                for part in (keys[:half], keys[half:]):
                    found.update(self._read_issues(part, fields)[0])
                return found, set()
            try:
                issue = self._get_issue(keys[0], fields)
            except (JiraAPIError, requests.ReadTimeout) as cause:
                fail_if_strict(f"Jira: could not read {keys[0]}", cause)
                logger.warning(f"Failed to read {keys[0]}: {cause}")
                return {}, set()
            issues = [issue] if issue else []
        return {issue["key"].casefold(): issue for issue in issues}, set()

    def _look_up(self, keys: Sequence[str]) -> tuple[set[str], dict[str, str]]:
        gone: set[str] = set()
        present: dict[str, str] = {}
        for key in keys:
            try:
                issue = self._get_issue(key, ["updated"])
            except JiraAPIError as error:
                if status_of(error) not in (403, 404):
                    raise
                continue  # inconclusive: keep it
            if issue is None or issue["key"].casefold() != key.casefold():
                gone.add(key)
            else:
                present[str(issue["id"])] = key
        return gone, present


def _from_jira(error: JiraAPIError) -> bool:
    """A 404 of Jira itself, not of a proxy or a wrong context path."""
    try:
        return bool(error.response.json()["errorMessages"])
    except ValueError, KeyError, TypeError, AttributeError:
        return False


__all__ = ["CloudJiraSync", "JiraSync", "ServerJiraSync"]
