"""In-memory Slack workspace served through an ``httpx.MockTransport``."""

from decimal import Decimal

import httpx

ALL_SCOPES = frozenset(
    {
        "channels:history",
        "channels:read",
        "groups:history",
        "groups:read",
        "users:read",
        "files:read",
    }
)
_EPOCH = 1_767_225_600  # 2026-01-01T00:00:00Z


class SlackError(Exception):
    """Answer the call with ``ok: false`` and this code."""

    def __init__(self, code: str, **fields) -> None:
        super().__init__(code)
        self.body = {"ok": False, "error": code, **fields}


class FakeSlack:
    """Edit channels and messages between runs; hand ``transport`` to the reader."""

    def __init__(self, url: str = "https://acme.slack.com/") -> None:
        self.url = url
        self.scopes: set[str] = set(ALL_SCOPES)
        self.page_size = 1000  # caps the ``limit`` a caller asks for
        self.channels: dict[str, dict] = {}
        self.messages: dict[str, dict[str, dict]] = {}  # channel id -> ts -> message
        self.users: dict[str, dict] = {}
        self.files: dict[str, dict] = {}  # file id -> file object
        self.blobs: dict[str, tuple[bytes, str]] = {}  # url path -> body, type
        self.requests: list[httpx.Request] = []
        self._queued: dict[str, list] = {}
        self._ids = 0
        self._clock = _EPOCH
        self.now = _EPOCH + 10 * 86400  # what the reader's clock says
        self.transport = httpx.MockTransport(self._handle)

    def time(self) -> float:
        """The clock to hand to the reader, so fixed timestamps never age out."""
        return self.now

    # -- building the workspace ----------------------------------------

    def add_channel(self, name: str, id: str | None = None, **fields) -> str:
        """Add a channel; ``is_private``, ``is_im``, ``is_member=False`` as fields."""
        self._ids += 1
        id = id or f"C{self._ids:010d}"
        self.channels[id] = {"id": id, "name": name, "is_member": True, **fields}
        self.messages[id] = {}
        return id

    def add_user(self, name: str, id: str | None = None) -> str:
        self._ids += 1
        id = id or f"U{self._ids:010d}"
        self.users[id] = {"id": id, "name": name, "profile": {"display_name": name}}
        return id

    def post(
        self,
        channel: str,
        text: str = "",
        *,
        user: str | None = "U1",
        ts: str | None = None,
        thread_ts: str | None = None,
        **fields,
    ) -> str:
        """Post a message (a reply with ``thread_ts``) and return its ts."""
        self._clock += 60
        ts = ts or f"{self._clock}.000100"
        message = {"type": "message", "text": text, "ts": ts, **fields}
        if user:
            message["user"] = user
        if thread_ts:
            message["thread_ts"] = thread_ts
        self.messages[channel][ts] = message
        return ts

    def edit(self, channel: str, ts: str, text: str) -> None:
        self._clock += 60
        edited = {"user": "U1", "ts": f"{self._clock}.000000"}
        self.messages[channel][ts].update(text=text, edited=edited)

    def delete(self, channel: str, ts: str) -> None:
        """Delete a message; a parent with replies leaves a tombstone, as in Slack."""
        if not self._replies(channel, ts):
            self.expire(channel, ts)
            return
        self.messages[channel][ts] = {
            "type": "message",
            "subtype": "tombstone",
            "text": "This message was deleted.",
            "user": "USLACKBOT",
            "hidden": True,
            "ts": ts,
        }

    def expire(self, channel: str, ts: str) -> None:
        """Remove a message without a trace."""
        del self.messages[channel][ts]

    def add_file(
        self,
        name: str,
        body: bytes | str = b"",
        *,
        mimetype: str = "text/plain",
        served_as: str | None = None,
        **fields,
    ) -> dict:
        """Add a downloadable file and return its file object."""
        self._ids += 1
        id = f"F{self._ids:010d}"
        data = body.encode() if isinstance(body, str) else body
        path = f"/files-pri/T1-{id}/download/{name}"
        self.files[id] = {
            "id": id,
            "name": name,
            "title": name,
            "mimetype": mimetype,
            "filetype": name.rpartition(".")[2],
            "size": len(data),
            "updated": _EPOCH,
            "url_private_download": f"https://files.slack.com{path}",
            "permalink": f"https://acme.slack.com/files/U1/{id}/{name}",
            **fields,
        }
        self.blobs[path] = (data, served_as or mimetype)
        return self.files[id]

    def add_canvas(self, channel: str, html: str, title: str = "Plan") -> dict:
        """Give a channel a canvas."""
        canvas = self.add_file(
            title,
            html,
            mimetype="application/vnd.slack-docs",
            served_as="text/html; charset=utf-8",
            filetype="quip",
        )
        properties = self.channels[channel].setdefault("properties", {})
        properties["canvas"] = {"file_id": canvas["id"], "is_empty": False}
        return canvas

    def write_file(self, file: dict, body: str) -> None:
        path = httpx.URL(file["url_private_download"]).path
        self.blobs[path] = (body.encode(), self.blobs[path][1])
        file["size"] = len(body.encode())

    def downloads(self) -> list[httpx.Request]:
        return [r for r in self.requests if not r.url.path.startswith("/api/")]

    # -- failures and inspection ---------------------------------------

    def queue(self, method: str, *answers, times: int = 1) -> None:
        """Answer the next calls of ``method`` with responses, bodies or exceptions."""
        self._queued.setdefault(method, []).extend([*answers] * times)

    def calls(self, method: str) -> list[dict[str, str]]:
        """Return the parameters of each call of ``method``."""
        return [
            dict(request.url.params)
            for request in self.requests
            if request.url.path == f"/api/{method}"
        ]

    # -- the Web API ---------------------------------------------------

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not request.url.path.startswith("/api/"):
            return self._download(request)
        method = request.url.path.rsplit("/", 1)[-1]
        if self._queued.get(method):
            answer = self._queued[method].pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, httpx.Response):
                return answer
            return httpx.Response(200, json=answer)
        handler = getattr(self, "_" + method.replace(".", "_"))
        try:
            return httpx.Response(
                200, json={"ok": True, **handler(dict(request.url.params))}
            )
        except SlackError as error:
            return httpx.Response(200, json=error.body)

    def _download(self, request: httpx.Request) -> httpx.Response:
        if self._queued.get("download"):
            answer = self._queued["download"].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if "files:read" not in self.scopes:
            # Slack sends a sign-in page, not an error.
            return httpx.Response(200, html='<form id="signin_form"></form>')
        if request.url.path not in self.blobs:
            return httpx.Response(404)
        body, type = self.blobs[request.url.path]
        return httpx.Response(200, content=body, headers={"Content-Type": type})

    def _files_info(self, params: dict) -> dict:
        self._require("files:read")
        if params["file"] not in self.files:
            raise SlackError("file_not_found")
        return {"file": self.files[params["file"]]}

    def _require(self, scope: str) -> None:
        if scope not in self.scopes:
            raise SlackError("missing_scope", needed=scope)

    def _channel(self, params: dict, access: str) -> dict:
        channel = self.channels.get(params["channel"])
        if channel is None:
            raise SlackError("channel_not_found")
        kind = "groups" if channel.get("is_private") else "channels"
        if not (channel.get("is_im") or channel.get("is_mpim")):
            self._require(f"{kind}:{access}")
        if access == "history" and not channel["is_member"]:
            raise SlackError("not_in_channel")
        return channel

    def _page(self, items: list[dict], params: dict) -> tuple[list[dict], dict]:
        start = int(params.get("cursor", 0))
        end = start + min(int(params.get("limit", 100)), self.page_size)
        cursor = str(end) if end < len(items) else ""
        return items[start:end], {"response_metadata": {"next_cursor": cursor}}

    def _replies(self, channel: str, root: str) -> list[dict]:
        found = [
            message
            for ts, message in self.messages[channel].items()
            if message.get("thread_ts") == root and ts != root
        ]
        return sorted(found, key=lambda message: Decimal(message["ts"]))

    def _shown(self, channel: str, message: dict) -> dict:
        replies = self._replies(channel, message["ts"])
        if not replies:
            return message
        return {**message, "thread_ts": message["ts"], "reply_count": len(replies)}

    def _auth_test(self, params: dict) -> dict:
        return {"url": self.url, "team": "Acme", "team_id": "T1"}

    def _conversations_list(self, params: dict) -> dict:
        types = params.get("types", "public_channel").split(",")
        if "public_channel" in types:
            self._require("channels:read")
        if "private_channel" in types:
            self._require("groups:read")
        listed = [
            channel
            for channel in self.channels.values()
            if not (channel.get("is_im") or channel.get("is_mpim"))
            and ("private_channel" if channel.get("is_private") else "public_channel")
            in types
        ]
        page, more = self._page(listed, params)
        return {"channels": page, **more}

    def _conversations_info(self, params: dict) -> dict:
        return {"channel": self._channel(params, "read")}

    def _conversations_history(self, params: dict) -> dict:
        id = self._channel(params, "history")["id"]
        listed = [
            self._shown(id, message)
            for message in self.messages[id].values()
            if message.get("thread_ts", message["ts"]) == message["ts"]
            or message.get("subtype") == "thread_broadcast"
        ]
        oldest = Decimal(params.get("oldest", "0"))
        listed = [m for m in listed if Decimal(m["ts"]) > oldest]
        listed.sort(key=lambda message: Decimal(message["ts"]), reverse=True)
        page, more = self._page(listed, params)
        has_more = bool(more["response_metadata"]["next_cursor"])
        return {"messages": page, "has_more": has_more, **more}

    def _conversations_replies(self, params: dict) -> dict:
        id = self._channel(params, "history")["id"]
        root = self.messages[id].get(params["ts"])
        if root is None:
            raise SlackError("thread_not_found")
        page, more = self._page(self._replies(id, root["ts"]), params)
        has_more = bool(more["response_metadata"]["next_cursor"])
        # Slack repeats the parent on every page.
        messages = [self._shown(id, root), *page]
        return {"messages": messages, "has_more": has_more, **more}

    def _users_info(self, params: dict) -> dict:
        self._require("users:read")
        if params["user"] not in self.users:
            raise SlackError("user_not_found")
        return {"user": self.users[params["user"]]}
