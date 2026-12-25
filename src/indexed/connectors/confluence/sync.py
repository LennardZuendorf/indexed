"""Partial sync of Confluence Server and Cloud (``indexed.protocols.sync``).

Pages are listed with CQL search. Comments and attachments do not move a page's
version, so their ids and versions are part of the token. Only a page Confluence
calls trashed or deleted goes on its first absence: a 404 or a refusal can be a
lost permission or an outage, and the search index lags.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from loguru import logger

from indexed.protocols import MIN_ABSENCE, Fetched, Listing
from indexed.utils.strict_reads import (
    IncompleteReadError,
    describe_failure,
    fail_if_strict,
    strict_reads,
    strict_reads_enabled,
)

from ._pagination import follow_next

# Search caps a page of results with bodies at 50.
_FETCH_BATCH = 25
_MAX_FAILED_PAGES_IN_ROW = 5
_GONE = ("trashed", "deleted")
# A trailing sort clause; a quoted literal ends in a quote, so none matches.
_ORDER_BY = re.compile(r"\s*\border\s+by\s+[\w.\s,]+$", re.IGNORECASE)


class ConfluenceIdentityError(RuntimeError):
    """Confluence answered as to an anonymous user."""


class _PageGone(Exception):
    """The page left while it was being listed."""


def _status_of(error: BaseException) -> int | None:
    return getattr(error, "status_code", None)


def _has(content: dict, kind: str) -> bool | None:
    """What the ``childTypes`` expansion says; ``None`` if it says nothing."""
    return ((content.get("childTypes") or {}).get(kind) or {}).get("value")


def _complete_nested(content: dict, kind: str) -> list[dict] | None:
    """The expanded child list, or ``None`` if it may not be all of them."""
    nested = (content.get("children") or {}).get(kind)
    if (
        not nested
        or "results" not in nested
        or (nested.get("_links") or {}).get("next")
    ):
        return None
    results = nested["results"]
    if len(results) >= nested.get("limit", len(results) + 1):
        return None
    if any("number" not in (item.get("version") or {}) for item in results):
        return None
    return results


class ConfluenceSync:
    """What a Confluence query holds, for both reader variants."""

    def __init__(self, reader: Any) -> None:
        self.reader = reader

    # --- SourceSync -------------------------------------------------------------
    def listing(self, known: Set[str]) -> Listing:
        self._check_identity()
        expand = "version,ancestors,space,childTypes.comment,childTypes.attachment"
        if not self.reader.is_cloud:
            expand += ",children.comment.version"
            if self.reader.include_attachments:
                expand += ",children.attachment.version"
        items: dict[str, str] = {}
        containers: dict[str, str] = {}
        for content in self._search(self.reader.query, self.reader.batch_size, expand):
            doc_id = str(content["id"])
            space = self._space_of(content)
            try:
                items[doc_id] = self._token(content, space)
            except _PageGone:
                continue  # left to the confirmation
            if space:
                containers[doc_id] = space
        return Listing(items=items, containers=containers)

    def fetch(self, ids: Sequence[str]) -> Iterable[Fetched]:
        self._check_identity()
        for start in range(0, len(ids), _FETCH_BATCH):
            batch = ids[start : start + _FETCH_BATCH]
            wanted = set(batch)
            for content in self._read_bodies(batch):
                if str(content["id"]) in wanted:
                    wanted.remove(str(content["id"]))
                    if (item := self._read_page(content)) is not None:
                        yield item

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        # Anonymous gets 404 for every restricted page: check before and after.
        self._check_identity()
        now = datetime.now(UTC)
        gone: set[str] = set()
        unlisted: list[str] = []
        for doc_id in ids:
            try:
                status = self._status(doc_id)
            except Exception as e:
                if _status_of(e) != 403:
                    raise
                status = None
            if status in _GONE:
                gone.add(doc_id)
            elif now - absent_since[doc_id] < MIN_ABSENCE:
                continue
            # Search never returns an archived page.
            elif status in (None, "archived"):
                gone.add(doc_id)
            else:
                unlisted.append(doc_id)
        for start in range(0, len(unlisted), _FETCH_BATCH):
            gone |= self._left_the_query(unlisted[start : start + _FETCH_BATCH])
        self._check_identity()
        return gone

    def container_of(self, doc_id: str, url: str) -> str | None:
        parts = urlsplit(url)
        if match := re.search(r"/(?:spaces|display)/([^/]+)", parts.path):
            return unquote(match[1])
        return parse_qs(parts.query).get("spaceKey", [None])[0]

    # --- requests ---------------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"{self.reader.api_root}{path}"

    def _check_identity(self) -> None:
        user = self.reader.get_json(self._url("/rest/api/user/current"), None)
        if user.get("type") in (None, "anonymous"):
            raise ConfluenceIdentityError(
                "Confluence treats these credentials as anonymous; check them"
            )

    def _search(
        self, cql: str, limit: int, expand: str, get: Any = None
    ) -> Iterator[dict]:
        for content in follow_next(
            get or self.reader.get_json,
            self._url("/rest/api/content/search"),
            {"cql": cql, "limit": limit, "expand": expand},
            self.reader.api_root,
        ):
            # The index can hold a page for a moment after it was trashed.
            if content.get("status", "current") == "current":
                yield content

    def _status(self, doc_id: str) -> str | None:
        """The status of a page or blog post, ``None`` on a 404.

        Every status is asked for, so that a trashed page says so.
        """
        if self.reader.is_cloud:
            asked = ["current", "trashed", "deleted"]
            paths = {
                f"/api/v2/pages/{doc_id}": {"status": [*asked, "archived"]},
                f"/api/v2/blogposts/{doc_id}": {"status": asked},
            }
        else:
            paths = {f"/rest/api/content/{doc_id}": {"status": "any"}}
        for path, params in paths.items():
            try:
                found = self.reader.get_json(self._url(path), params)
            except Exception as e:
                if _status_of(e) == 404:
                    continue
                raise
            return found.get("status", "current")
        return None

    def _is_gone(self, page_id: str) -> bool:
        """Whether the page itself is missing; a child's 404 does not say so."""
        try:
            return self._status(page_id) in (None, *_GONE)
        except Exception as e:
            logger.warning(f"Could not check page {page_id}: {describe_failure(e)}")
            return False

    def _left_the_query(self, ids: Sequence[str]) -> set[str]:
        """Those of ``ids`` that the index holds and the query does not select.

        A listing can be stale or short. A page the index does not hold at all,
        or a search that warns, proves nothing.
        """
        warned = False

        def get(url: str, params: dict[str, Any] | None) -> dict[str, Any]:
            nonlocal warned
            data = self.reader.get_json(url, params)
            warned = warned or bool(data.get("warnings"))
            return data

        by_id = f"id in ({','.join(ids)})"
        where = _ORDER_BY.sub("", self.reader.query)
        # By id before and after: a reindex in between must not look like a move.
        before, selected, after = (
            {str(c["id"]) for c in self._search(cql, len(ids), "", get)}
            for cql in (by_id, f"{by_id} and ({where})", by_id)
        )
        return set() if warned else (before & after & set(ids)) - selected

    # --- token ------------------------------------------------------------------
    def _space_of(self, content: dict) -> str | None:
        if key := (content.get("space") or {}).get("key"):
            return key
        link = (content.get("_expandable") or {}).get("space", "")
        return link.rpartition("/")[2] or None

    def _token(self, content: dict, space: str | None) -> str:
        page_id = str(content["id"])
        parts = [
            content["version"]["number"],
            space,
            content["title"],
            [[a.get("id"), a.get("title")] for a in content["ancestors"]],
            self._comment_versions(page_id, content),
            self._attachment_versions(page_id, content),
        ]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def _comment_versions(self, page_id: str, content: dict) -> list | None:
        has = _has(content, "comment")
        if has is False:
            return []
        nested = None
        if not self.reader.is_cloud:
            nested = _complete_nested(content, "comment")
            # The expansion holds top-level comments only.
            if nested and self.reader.read_all_comments:
                nested = None
        if nested is None:
            nested = self._listed(
                "comments",
                page_id,
                has,
                lambda: self.reader.read_comments(
                    page_id, content.get("type", "page"), bodies=False
                ),
            )
        if nested is None:
            return None
        return sorted([str(c["id"]), c["version"]["number"]] for c in nested)

    def _attachment_versions(self, page_id: str, content: dict) -> list | None:
        has = _has(content, "attachment")
        if not self.reader.include_attachments or has is False:
            return []
        nested = None
        if not self.reader.is_cloud:
            nested = _complete_nested(content, "attachment")
        if nested is None:
            attachments = self._listed(
                "attachments",
                page_id,
                has,
                lambda: self.reader.list_attachments(
                    page_id, content.get("type", "page")
                ),
            )
        else:
            attachments = [{**a, "version": a["version"]["number"]} for a in nested]
        if attachments is None:
            return None
        return sorted([str(a["id"]), a["version"], a.get("title")] for a in attachments)

    def _listed(
        self, what: str, page_id: str, has: bool | None, read: Any
    ) -> list | None:
        """The children; ``None`` if the page has some and none can be seen."""
        try:
            found = read()
        except Exception as e:
            if _status_of(e) == 404 and self._is_gone(page_id):
                raise _PageGone from None
            raise IncompleteReadError(
                f"Confluence: could not list {what} of page {page_id}: "
                f"{describe_failure(e)}"
            ) from None
        if found or not has:
            return found
        if self._is_gone(page_id):
            raise _PageGone
        return None

    # --- fetch ------------------------------------------------------------------
    def _read_bodies(self, ids: Sequence[str]) -> Iterator[dict]:
        def search(batch: Sequence[str]) -> list[dict]:
            cql = f"id in ({','.join(batch)})"
            expand = (
                "body.storage,ancestors,version,space,"
                "childTypes.comment,childTypes.attachment"
            )
            return list(self._search(cql, len(batch), expand))

        try:
            found = search(ids)
        except Exception as e:
            fail_if_strict(f"Confluence: could not read pages {', '.join(ids)}", e)
            logger.warning(f"Reading pages one by one: {describe_failure(e)}")
        else:
            yield from found
            return
        failed_in_row = 0
        for page_id in ids:
            try:
                found = search([page_id])
            except Exception as e:
                failed_in_row += 1
                if failed_in_row >= _MAX_FAILED_PAGES_IN_ROW:
                    raise
                logger.warning(
                    f"Skipping page {page_id}: {describe_failure(e)}; "
                    "it is read again next time"
                )
                continue
            failed_in_row = 0
            yield from found

    def _read_page(self, content: dict) -> Fetched | None:
        """One page with its comments and attachments; ``None`` if gone by now."""
        page_id = str(content["id"])
        kind = content.get("type", "page")
        outer_strict = strict_reads_enabled()
        complete = True
        raw: dict[str, Any] = {
            "page": {"content": content} if self.reader.is_cloud else content,
            "comments": [],
        }
        try:
            comments = self._read_children(
                "comments",
                page_id,
                _has(content, "comment"),
                lambda: self.reader.read_comments(page_id, kind),
            )
            raw["comments"] = comments or []
            complete = comments is not None
            if not complete:
                raw["commentsUnread"] = True
            attachments: list[dict] = []
            if self.reader.include_attachments:
                raw["attachments"] = []
                listed = self._read_children(
                    "attachments",
                    page_id,
                    _has(content, "attachment"),
                    lambda: self.reader.list_attachments(page_id, kind),
                )
                attachments = listed or []
                complete = complete and listed is not None
        except _PageGone:
            return None
        for attachment in attachments:
            try:
                # Strict reads raise for a transient failure only, which
                # tells it from a lasting refusal.
                with strict_reads():
                    downloaded = self.reader.download_attachment(attachment)
            except IncompleteReadError:
                if outer_strict:
                    raise
                complete = False
                continue
            if downloaded:
                raw["attachments"].append(downloaded)
        return Fetched(page_id, raw, complete)

    def _read_children(
        self, what: str, page_id: str, has: bool | None, read: Any
    ) -> list | None:
        """:meth:`_listed` for a fetch: ``None`` (or raising, strict) if unread."""
        if has is False:
            return []
        try:
            found = self._listed(what, page_id, has, read)
        except IncompleteReadError as e:
            fail_if_strict(str(e))
            logger.warning(str(e))
            return None
        if found is None:
            message = f"Confluence: could not see the {what} of page {page_id}"
            fail_if_strict(message)
            logger.warning(message)
        return found
