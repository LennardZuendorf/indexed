"""Read whole Slack channels as thread and day documents."""

import json
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from functools import cached_property
from typing import Any, Callable, Iterator, NamedTuple, Optional, TypeVar

import httpx
from loguru import logger

from indexed.utils.retry import TRANSIENT_HTTP_STATUS

from .slack_files import MAX_BYTES, FileText, file_url, is_login_page, kind

_PAGE_SIZE = 999  # the most conversations.history accepts
_MAX_BACKOFF = 60  # seconds; a longer Retry-After is still honoured
_MAX_RETRY_AFTER = 3600  # seconds; past this, fail instead of hanging
_TIMEOUT = 30
_MAX_REDIRECTS = 3
_GONE_CODES = ("file_not_found", "file_deleted")
_TOO_BIG = "over 10 MB"
_HIDDEN = "hidden by the Slack plan limit"
_DELETED = "deleted"
_FILES_HINT = (
    "The Slack app needs the files:read scope: add it and reinstall the app, "
    "or set include_files=false (--no-include-files)"
)
_TRANSIENT_CODES = {
    "ratelimited",
    "internal_error",
    "fatal_error",
    "service_unavailable",
    "request_timeout",
}
# Slack names are lower case, so an upper-case word is an ID.
_CHANNEL_ID = re.compile(r"[CG][A-Z0-9]+")
_DM_ID = re.compile(r"D[A-Z0-9]+")
_TS = re.compile(r"[0-9]+\.[0-9]+")
# A mention in text, or in a rich-text block, of a message dumped as JSON.
_MENTION = re.compile(r'(?:<@|"user_id": ")([UW][A-Z0-9]+)')
_NOTICES = {
    f"{kind}_{event}"
    for kind in ("channel", "group")
    for event in ("join", "leave", "topic", "purpose", "name", "archive", "unarchive")
} | {"pinned_item", "unpinned_item"}
_TOKEN_HINT = "Check SLACK_TOKEN."
_HINTS = {
    "missing_scope": "Add the scope to the Slack app and reinstall it.",
    "not_in_channel": "Add the app to the channel with /invite.",
    "channel_not_found": "Check the name or ID. The app must be a member of a "
    "private channel and have the groups:read scope.",
    "ratelimited": "Slack kept limiting the rate. Try again later.",
    "http_429": "Slack kept limiting the rate. Try again later.",
    **dict.fromkeys(
        (
            "not_authed",
            "invalid_auth",
            "account_inactive",
            "token_revoked",
            "token_expired",
            "http_401",
        ),
        _TOKEN_HINT,
    ),
}


class SlackReadError(RuntimeError):
    """Slack could not be read in full; ``code`` is Slack's error code."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        hint = _HINTS.get(code)
        super().__init__(f"{detail}: {code}" + (f". {hint}" if hint else ""))


class _Failure(NamedTuple):
    code: str
    transient: bool
    retry_after: int = 0
    needed: Optional[str] = None


class _Content(NamedTuple):
    """What was read of a file: its text, or why only its name is indexed."""

    text: Optional[str] = None
    reason: str = ""

    @property
    def note(self) -> str:
        """Return the line shown for a file Slack or the size limit holds back."""
        limited = self.reason in (_TOO_BIG, _HIDDEN)
        return f"(not indexed: {self.reason})" if limited else ""


_T = TypeVar("_T")


class SlackReader:
    """Yield one raw document per thread and per channel day.

    A caller may delete whatever is not yielded, so an incomplete read raises
    before the first document.
    """

    def __init__(
        self,
        token: str,
        channels: list[str],
        api_url: str,
        *,
        max_chunk_tokens: int = 512,
        max_age_days: int = 365,
        max_threads: int = 500,
        include_files: bool = True,
        clock: Callable[[], float] = time.time,
        transport: Optional[httpx.BaseTransport] = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 10,
    ) -> None:
        self._token = token
        self._channels = [channel.strip().lstrip("#") for channel in channels]
        self._api_url = api_url
        self._max_chunk_tokens = max_chunk_tokens
        self._max_age_days = max_age_days
        self._max_threads = max_threads
        self._include_files = include_files
        self._extractor = FileText(max_chunk_tokens)
        self._files: dict[str, _Content] = {}  # by file ID
        self._clock = clock
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._names: dict[str, str] = {}  # user id -> display name
        self._names_forbidden = False
        self._client = httpx.Client(
            base_url=api_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=_TIMEOUT,
            transport=transport,
        )

    # -- DocumentReader ------------------------------------------------

    def get_number_of_documents(self) -> int:
        return len(self._documents)

    def read_all_documents(self) -> Iterator[dict[str, Any]]:
        yield from self._documents

    def get_reader_details(self) -> dict[str, Any]:
        base_url, channels = self._resolved
        return {
            "type": "slack",
            "baseUrl": base_url,
            "apiUrl": self._api_url,
            "channelIds": list(channels),
            "channels": list(channels.values()),
            "maxChunkTokens": self._max_chunk_tokens,
            "maxAgeDays": self._max_age_days,
            "maxThreads": self._max_threads,
            "includeFiles": self._include_files,
        }

    # -- channels ------------------------------------------------------

    @cached_property
    def _resolved(self) -> tuple[str, dict[str, str]]:
        """Return the workspace URL and the name of each channel, by ID."""
        for channel in self._channels:
            if _DM_ID.fullmatch(channel):
                raise _dm_refused(channel)
        base_url = self._call("auth.test").get("url")
        if not base_url:
            raise SlackReadError("no_workspace_url", "Slack auth.test failed")

        listed: Optional[dict[str, list[str]]] = None
        channels: dict[str, str] = {}
        for wanted in self._channels:
            if _CHANNEL_ID.fullmatch(wanted):
                info = self._call("conversations.info", channel=wanted)["channel"]
                if info.get("is_im") or info.get("is_mpim"):
                    raise _dm_refused(wanted)
                channels[info["id"]] = info.get("name") or info["id"]
                continue
            if listed is None:
                listed = self._list_channels()
            name = wanted.lower()
            ids = listed.get(name, [])
            if not ids:
                raise SlackReadError(
                    "channel_not_found", f"Slack channel {wanted!r} cannot be read"
                )
            if len(ids) > 1:
                raise SlackReadError(
                    "ambiguous_channel",
                    f"Slack channel {wanted!r} is one of {', '.join(ids)}; use the ID",
                )
            channels[ids[0]] = name
        return base_url.rstrip("/"), channels

    def _list_channels(self) -> dict[str, list[str]]:
        """Return the IDs behind each channel name the token can see."""
        method = "conversations.list"
        try:
            found = list(
                self._pages(method, "channels", types="public_channel,private_channel")
            )
        except SlackReadError as error:
            if error.code != "missing_scope":
                raise
            found = list(self._pages(method, "channels", types="public_channel"))
        ids = defaultdict(list)
        for channel in found:
            if channel["id"] not in ids[channel["name"]]:
                ids[channel["name"]].append(channel["id"])
        return ids

    # -- documents -----------------------------------------------------

    @cached_property
    def _documents(self) -> list[dict[str, Any]]:
        base_url, channels = self._resolved
        return [
            document
            for id, name in channels.items()
            for document in self._read_channel(base_url, id, name)
        ]

    @cached_property
    def _oldest(self) -> int:
        """Return the start of the UTC day the age limit reaches back to, or 0."""
        if not self._max_age_days:
            return 0
        today = int(self._clock()) // 86400 * 86400
        return max(today - self._max_age_days * 86400, 0)

    def _newest(self, roots: list[str], name: str) -> list[str]:
        """Return the thread roots inside both limits, oldest first."""
        kept = sorted(
            (root for root in roots if Decimal(root) >= self._oldest), key=Decimal
        )
        if not self._max_threads or len(kept) <= self._max_threads:
            return kept
        logger.warning(
            "Slack channel #{}: leaving out the oldest {} of {} threads (--max-threads)",
            name,
            len(kept) - self._max_threads,
            len(kept),
        )
        return kept[-self._max_threads :]

    def _read_channel(
        self, base_url: str, channel: str, name: str
    ) -> Iterator[dict[str, Any]]:
        since = {"oldest": str(self._oldest)} if self._oldest else {}
        history = self._messages("conversations.history", channel=channel, **since)
        # Thread root -> what history itself shows of the thread.
        threads: dict[str, dict[str, dict]] = defaultdict(dict)
        for ts, message in history.items():
            root = message.get("thread_ts") or ts
            if message.get("thread_ts") or message.get("reply_count"):
                threads[root][ts] = message
        days: dict[str, list[dict]] = defaultdict(list)
        for ts, message in history.items():
            # A broadcast is no key of ``threads`` but belongs to one.
            if ts not in threads and not message.get("thread_ts"):
                days[_utc_day(ts)].append(message)

        def document(
            messages: list[dict], *, thread_ts: Optional[str], day: Optional[str]
        ) -> Iterator[dict[str, Any]]:
            kept = [m for m in messages if m.get("subtype") not in _NOTICES]
            if all(m.get("subtype") == "tombstone" for m in kept):
                return
            kept.sort(key=lambda message: Decimal(message["ts"]))
            archive = f"{base_url}/archives/{channel}"
            linked = [
                {**m, "permalink": _permalink(archive, m["ts"], thread_ts)}
                for m in kept
            ]
            root_link = _permalink(archive, thread_ts, None) if thread_ts else None
            yield {
                "id": f"slack:{channel}:{thread_ts or f'day:{day}'}",
                "channelId": channel,
                "channel": name,
                "threadTs": thread_ts,
                "day": day,
                "url": root_link or linked[0]["permalink"],
                "messages": linked,
                "users": self._users_in(kept),
                "fileTexts": self._texts_of(kept),
            }

        for root in self._newest(list(threads), name):
            messages = self._read_thread(channel, root, threads[root], history)
            yield from document(messages, thread_ts=root, day=None)
        for day in sorted(days):
            yield from document(days[day], thread_ts=None, day=day)
        if self._include_files:
            yield from self._read_canvases(base_url, channel, name)

    def _read_thread(
        self, channel: str, root: str, known: dict[str, dict], history: dict[str, dict]
    ) -> list[dict]:
        """Return every message of a thread, a deleted root included."""
        shown = {root: history[root]} if root in history else {}
        has_replies = bool(shown and shown[root].get("reply_count"))
        try:
            replies = self._messages("conversations.replies", channel=channel, ts=root)
        except SlackReadError as error:
            # Only a broadcast may outlive its thread.
            if has_replies or error.code != "thread_not_found":
                raise
            replies = {}
        if has_replies and not replies.keys() - {root}:
            raise SlackReadError(
                "empty_thread", f"Slack thread {root} in {channel} came without replies"
            )
        return list({**shown, **known, **replies}.values())

    # -- files ---------------------------------------------------------

    def _read_canvases(
        self, base_url: str, channel: str, name: str
    ) -> Iterator[dict[str, Any]]:
        """Yield the canvases of a channel; neither age nor thread limit applies."""
        info = self._call("conversations.info", channel=channel)["channel"]
        properties = info.get("properties") or {}
        tabs = [
            tab.get("data")
            for tab in properties.get("tabs") or []
            if tab.get("type") in ("canvas", "channel_canvas")
        ]
        entries = [properties.get("canvas"), *tabs]
        ids = dict.fromkeys(entry.get("file_id") for entry in entries if entry)
        for id in filter(None, ids):
            file = self._file_info(id)
            content = self._read_file(file) if file else _Content(reason=_DELETED)
            if file is None or content.reason == _DELETED:
                logger.warning("Slack canvas {} is deleted; dropping it", id)
                continue
            if content.text == "":
                continue
            permalink = file.get("permalink")
            if not permalink:
                if not content.reason:
                    raise SlackReadError(
                        "bad_file", f"Slack file {id} has no permalink"
                    )
                permalink = f"{base_url}/archives/{channel}"
            yield {
                "id": f"slack:{channel}:canvas:{id}",
                "channelId": channel,
                "channel": name,
                "url": permalink,
                "canvas": {
                    "title": file.get("title") or file.get("name") or id,
                    "text": content.text or f"(not indexed: {content.reason})",
                    "updated": file.get("updated") or file.get("created") or 0,
                },
                "messages": [],
                "users": {},
            }

    def _texts_of(self, messages: list[dict]) -> dict[str, str]:
        """Return what to show under each file of ``messages``, by file ID."""
        if not self._include_files:
            return {}
        texts = {}
        for message in messages:
            for file in message.get("files") or []:
                if not file.get("id"):
                    continue
                content = self._read_file(file)
                if text := content.text or content.note:
                    texts[file["id"]] = text
        return texts

    def _read_file(self, file: dict[str, Any]) -> _Content:
        """Read a file once, logging why if only its name is indexed."""
        id = file["id"]
        if id not in self._files:
            content = self._files[id] = self._fetch_file(file)
            if content.reason:
                logger.warning(
                    "Slack file {}: indexing its name only ({})", id, content.reason
                )
        return self._files[id]

    def _fetch_file(self, file: dict[str, Any]) -> _Content:
        url = file.get("url_private_download") or file.get("url_private")
        external = file.get("is_external") or file.get("mode") == "external"
        limited = file.get("mode") in ("tombstone", "hidden_by_limit")
        # Slack Connect sends a stub; the rest is in files.info.
        if not limited and (
            file.get("file_access") == "check_file_info" or not (url or external)
        ):
            info = self._file_info(file["id"])
            if info is None:
                return _Content(reason=_DELETED)
            file = info
            url = file.get("url_private_download") or file.get("url_private")
        if file.get("mode") == "tombstone":
            return _Content(reason=_DELETED)
        if file.get("mode") == "hidden_by_limit":
            return _Content(reason=_HIDDEN)
        found = kind(file)
        if found is None:
            return _Content(reason="unsupported file type")
        if (file.get("size") or 0) > MAX_BYTES:
            return _Content(reason=_TOO_BIG)
        data = self._download(file, str(url or ""), found)
        if isinstance(data, _Content):
            return data
        try:
            text = self._extractor.extract(data, file, found)
        except Exception as error:
            raise SlackReadError(
                "parse_failed",
                f"Slack file {file['id']} could not be parsed "
                f"({type(error).__name__}); fix the parser or set include_files=false",
            ) from error
        if text is None:
            return _Content(reason="the file could not be parsed")
        return _Content(text=text)

    def _file_info(self, id: str) -> Optional[dict[str, Any]]:
        """Return the file object, or ``None`` for a deleted file."""
        try:
            return self._call("files.info", file=id)["file"]
        except SlackReadError as error:
            if error.code in _GONE_CODES:
                return None
            if error.code == "missing_scope":
                raise SlackReadError(error.code, _FILES_HINT) from None
            raise

    def _download(
        self, file: dict[str, Any], address: str, found: str
    ) -> bytes | _Content:
        """Return the bytes of a file, or why there are none to read."""
        id = file["id"]
        start = file_url(address)
        if start is None:
            raise SlackReadError(
                "bad_file_url", f"Slack file {id} is not on a Slack file host"
            )

        def once() -> Any:
            url = start
            try:
                for _ in range(_MAX_REDIRECTS + 1):
                    with self._client.stream("GET", url) as response:
                        status = response.status_code
                        if response.is_redirect:
                            location = response.headers.get("Location", "")
                            url = file_url(str(url.join(location)))
                            if url is None:  # to a sign-in page
                                return _Failure("login_redirect", False)
                            continue
                        if status != 200:
                            return _Failure(
                                f"http_{status}",
                                status in TRANSIENT_HTTP_STATUS,
                                _retry_after(response),
                            )
                        data = bytearray()
                        for chunk in response.iter_bytes():
                            data += chunk
                            if len(data) > MAX_BYTES:
                                return _Content(reason=_TOO_BIG)
                        content_type = response.headers.get("Content-Type", "")
                        if is_login_page(bytes(data), content_type, file, found):
                            return _Failure("login_page", False)
                        if not data and file.get("size"):
                            return _Failure("empty_file", False)
                        return bytes(data)
                return _Failure("too_many_redirects", False)
            except httpx.RequestError as error:
                # The type only: a transport message can quote the URL.
                return _Failure(type(error).__name__, True)

        result, waited = self._attempts(f"download of file {id}", once)
        if not isinstance(result, _Failure):
            return result
        if result.code in ("http_404", "http_410"):
            info = self._file_info(id)
            if info is None or info.get("mode") == "tombstone":
                return _Content(reason=_DELETED)
        detail = f"Slack file {id} could not be downloaded"
        if result.code in ("login_redirect", "login_page", "http_401", "http_403"):
            detail = f"{detail}. {_FILES_HINT}"
        if waited:
            detail += f" (asked to wait {waited}s)"
        raise SlackReadError(result.code, detail)

    # -- users ---------------------------------------------------------

    def _users_in(self, messages: list[dict]) -> dict[str, str]:
        """Return the display name of every author and mentioned user."""
        ids = {message["user"] for message in messages if message.get("user")}
        ids.update(_MENTION.findall(json.dumps(messages)))
        return {id: self._display_name(id) for id in sorted(ids)}

    def _display_name(self, id: str) -> str:
        if id not in self._names:
            self._names[id] = self._fetch_name(id)
        return self._names[id]

    def _fetch_name(self, id: str) -> str:
        if self._names_forbidden:
            return id
        try:
            user = self._call("users.info", user=id)["user"]
        except SlackReadError as error:
            if error.code == "missing_scope":
                self._names_forbidden = True
                logger.warning(
                    "Slack app lacks the users:read scope; indexing user IDs, not names"
                )
            elif error.code not in ("user_not_found", "user_not_visible"):
                raise
            return id
        profile = user.get("profile") or {}
        return (
            profile.get("display_name")
            or profile.get("real_name")
            or user.get("name")
            or id
        )

    # -- the Web API ---------------------------------------------------

    def _messages(self, method: str, **params: str) -> dict[str, dict]:
        """Return all messages by ts; replies repeat the root on every page."""
        messages = {}
        for message in self._pages(method, "messages", **params):
            if not _TS.fullmatch(str(message.get("ts"))):
                raise SlackReadError("bad_page", f"Slack {method} sent no message ts")
            messages[message["ts"]] = message
        return messages

    def _pages(self, method: str, key: str, **params: str) -> Iterator[dict]:
        """Yield the items of every page; raise if the end is not proven."""
        cursors = {""}
        cursor = ""
        while True:
            page = {**params, "cursor": cursor} if cursor else params
            body = self._call(method, limit=_PAGE_SIZE, **page)
            if not isinstance(body.get(key), list):
                raise SlackReadError("bad_page", f"Slack {method} sent no {key}")
            if method == "conversations.history" and not isinstance(
                body.get("has_more"), bool
            ):
                raise SlackReadError("bad_page", f"Slack {method} sent no has_more")
            yield from body[key]
            cursor = (body.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor and not body.get("has_more"):
                return
            if cursor in cursors:
                raise SlackReadError(
                    "bad_cursor", f"Slack {method} has more but sent no new cursor"
                )
            cursors.add(cursor)

    def _attempts(self, label: str, once: Callable[[], _T]) -> tuple[_T, int]:
        """Run ``once``, waiting out rate limits and short outages.

        Returns its last result and, if Slack asked for too long a wait, that wait.
        """
        attempt = 1
        while True:
            result = once()
            if not isinstance(result, _Failure) or not result.transient:
                return result, 0
            wait = result.retry_after or min(2 ** (attempt - 1), _MAX_BACKOFF)
            if wait > _MAX_RETRY_AFTER:
                return result, wait
            if attempt >= self._max_attempts:
                return result, 0
            code = result.code.replace(self._token, "***")
            logger.warning(
                "Slack {} failed ({}); trying again in {}s", label, code, wait
            )
            self._sleep(wait)
            attempt += 1

    def _call(self, method: str, **params: Any) -> dict[str, Any]:
        """Call a read method of the Web API."""

        def once() -> Any:
            try:
                response = self._client.get(method, params=params)
            except httpx.RequestError as error:
                # The type only: a transport message can quote the auth header.
                return _Failure(type(error).__name__, True)
            body = _json_object(response)
            if response.is_success and body.get("ok") is True:
                return body
            status = response.status_code
            code = str(body.get("error") or f"http_{status}")
            return _Failure(
                code,
                status in TRANSIENT_HTTP_STATUS or code in _TRANSIENT_CODES,
                _retry_after(response),
                body.get("needed"),
            )

        result, waited = self._attempts(method, once)
        if not isinstance(result, _Failure):
            return result
        target = params.get("channel") or params.get("user") or params.get("file")
        detail = f"Slack {method} failed" + (f" for {target}" if target else "")
        if result.needed:
            detail += f" (needs {result.needed})".replace(self._token, "***")
        if waited:
            detail += f" (asked to wait {waited}s)"
        raise SlackReadError(result.code.replace(self._token, "***"), detail)


def _dm_refused(channel: str) -> SlackReadError:
    return SlackReadError(
        "dm_refused",
        f"{channel!r} is a direct message; only channels can be indexed",
    )


def _utc_day(ts: str) -> str:
    seconds = int(ts.split(".")[0])
    return datetime.fromtimestamp(seconds, tz=timezone.utc).date().isoformat()


def _permalink(archive: str, ts: str, thread_ts: Optional[str]) -> str:
    link = f"{archive}/p{ts.replace('.', '')}"
    if thread_ts and thread_ts != ts:
        link += f"?thread_ts={thread_ts}&cid={archive.rsplit('/', 1)[-1]}"
    return link


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _retry_after(response: httpx.Response) -> int:
    value = response.headers.get("Retry-After", "")
    return int(value) if re.fullmatch("[0-9]+", value) else 0


__all__ = ["SlackReadError", "SlackReader"]
