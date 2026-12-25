"""Turn a Slack thread or channel day into indexed chunks and fields."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterator, Mapping

_TOKEN = re.compile(r"<([^<>]*)>")
_CODE = re.compile(r"```.*?```|`[^`\n]+`", re.S)
# Jira-style key: ABC-123.
_TICKET = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]+-[1-9]\d*(?!\w)")
_DELETED = "(deleted message)"
_EMPTY = "(no content)"
_QUOTE = 80

# What a reader sees, and the part of it that may hold ticket keys.
Part = tuple[str, str]


def _plain(text: str) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _dict(value: Any) -> Mapping[str, Any]:
    """Return ``value`` if it is an object; Slack payloads are not trusted."""
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _join(parts: list[Part], separator: str = "\n") -> Part:
    kept = [part for part in parts if part[0]]
    return (
        separator.join(shown for shown, _ in kept),
        # A space keeps keys apart where the shown text runs together.
        " ".join(scan for _, scan in kept),
    )


class _Renderer:
    """Render one message, collecting the URLs it links to."""

    def __init__(
        self,
        channel_id: str,
        channel: str,
        users: Mapping[str, str],
        file_texts: Mapping[str, str],
    ):
        self._file_texts = file_texts
        self._channel_id = channel_id
        self._channel = channel
        self._users = users
        self.links: list[str] = []

    def link(self, url: str, label: str) -> Part:
        if url.startswith("mailto:"):
            address = url.removeprefix("mailto:")
            shown = f"{label} ({address})" if label not in ("", address) else address
            return shown, ""
        if url.startswith(("http://", "https://")):
            self.links.append(url)
        shown = f"{label} ({url})" if label not in ("", url) else url
        return shown, url

    def user(self, id: str, label: str = "") -> str:
        return f"@{self._users.get(id) or label or id}"

    def channel(self, id: str, label: str = "") -> str:
        known = self._channel if id == self._channel_id else ""
        return f"#{label or known or id}"

    def _token(self, inner: str) -> Part:
        target, _, label = inner.partition("|")
        target, label = _plain(target), _plain(label)
        if target.startswith("@"):
            shown = self.user(target[1:], label.removeprefix("@"))
        elif target.startswith("#"):
            shown = self.channel(target[1:], label)
        elif target.startswith("!"):
            command = target[1:].split("^")[0]
            shown = label or f"@{command}"
        elif ":" in target:
            return self.link(target, label)
        else:
            shown = f"<{_plain(inner)}>"
        return shown, ""

    def mrkdwn(self, text: Any) -> Part:
        if not isinstance(text, str):
            return "", ""
        shown: list[str] = []
        scan: list[str] = []
        # split() puts the inside of each <...> token at the odd positions.
        for index, piece in enumerate(_TOKEN.split(text)):
            if index % 2:
                display, keys = self._token(piece)
            else:
                display = keys = _plain(piece)
            shown.append(display)
            scan.append(keys)
        return "".join(shown).strip(), _CODE.sub(" ", "".join(scan))

    def block(self, node: Any) -> Part:
        """Render a Block Kit node, rich text included."""
        if isinstance(node, list):
            return _join([self.block(item) for item in node])
        if not isinstance(node, dict):
            return "", ""
        kind = node.get("type")
        text = node.get("text")
        elements = _list(node.get("elements"))
        match kind:
            case "mrkdwn" | "markdown":
                return self.mrkdwn(text)
            case "plain_text":
                return str(text or ""), str(text or "")
            case "text":
                text = str(text or "")
                if _dict(node.get("style")).get("code"):
                    return f"`{text}`", ""
                return text, text
            case "link":
                return self.link(str(node.get("url") or ""), str(text or ""))
            case "user":
                return self.user(str(node.get("user_id"))), ""
            case "channel":
                return self.channel(str(node.get("channel_id"))), ""
            case "broadcast":
                return f"@{node.get('range')}", ""
            case "usergroup":
                return f"@{node.get('usergroup_id')}", ""
            case "emoji":
                return f":{node.get('name')}:", ""
            case "date":
                return str(node.get("fallback") or node.get("timestamp") or ""), ""
            case "rich_text_section" | "rich_text_quote":
                return _join([self.block(item) for item in elements], "")
            case "table":
                return _join(
                    [
                        _join([self.block(cell) for cell in _list(row)], " | ")
                        for row in _list(node.get("rows"))
                    ]
                )
            case "rich_text_preformatted":
                code, _ = _join([self.block(item) for item in elements], "")
                return f"```\n{code}\n```", ""
        if url := node.get("url"):
            label, _ = self.block(text)
            return self.link(str(url), label)
        keys = ("title", "text", "fields", "elements", "rows", "accessory", "alt_text")
        return _join(
            [
                (value, value) if isinstance(value, str) else self.block(value)
                for value in (node.get(key) for key in keys)
                if value
            ]
        )

    def attachment(self, attachment: Mapping[str, Any]) -> Part:
        title = self.mrkdwn(attachment.get("title"))
        if url := attachment.get("title_link"):
            title = self.link(str(url), title[0])
        parts = [
            self.mrkdwn(attachment.get("pretext")),
            title,
            self.mrkdwn(attachment.get("text")),
        ]
        for field in map(_dict, _list(attachment.get("fields"))):
            name, value = (
                self.mrkdwn(field.get("title")),
                self.mrkdwn(field.get("value")),
            )
            parts.append(_join([name, value], ": "))
        parts.append(self.block(attachment.get("blocks") or []))
        return (
            _join(parts) if _join(parts)[0] else self.mrkdwn(attachment.get("fallback"))
        )

    def files(self, message: Mapping[str, Any]) -> Part:
        """Return the names of the files, then the text of those that were read."""
        names: list[str] = []
        texts: list[Part] = []
        for file in map(_dict, _list(message.get("files"))):
            name = str(file.get("name") or file.get("title") or "")
            if name:
                names.append(name)
            if text := self._file_texts.get(str(file.get("id"))):
                heading = f"--- {name or file.get('id')} ---"
                texts.append((f"{heading}\n{text}", text))
        listed = ", ".join(names)
        return _join([(f"Files: {listed}", listed) if listed else ("", ""), *texts])

    def content(self, message: Mapping[str, Any]) -> Part:
        """Return text, tables and attachments, else blocks; then the files."""
        if message.get("subtype") == "tombstone":
            return _DELETED, ""
        attachments = [_dict(a) for a in _list(message.get("attachments"))]
        found = self.mrkdwn(message.get("text"))
        if found[0]:
            # Other blocks only repeat the text; a table is not part of it.
            tables = [
                self.block(block)
                for block in map(_dict, _list(message.get("blocks")))
                if block.get("type") == "table"
            ]
            # A link unfurl only previews what the text already links to.
            found = _join(
                [found, *tables]
                + [
                    self.attachment(a)
                    for a in attachments
                    if not (a.get("from_url") or a.get("is_msg_unfurl"))
                ]
            )
        else:
            found = _join(
                [self.block(message.get("blocks") or [])]
                + [self.attachment(a) for a in attachments]
            )
        found = _join([found, self.files(message)])
        return found if found[0] else (_EMPTY, "")


def _time(ts: str) -> datetime:
    # Split the string: a float would round the microseconds.
    seconds, _, fraction = ts.partition(".")
    moment = datetime.fromtimestamp(int(seconds), tz=timezone.utc)
    return moment.replace(microsecond=int(fraction[:6].ljust(6, "0")))


def _edited(message: Mapping[str, Any]) -> str:
    return _dict(message.get("edited")).get("ts") or ""


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _author(message: Mapping[str, Any], users: Mapping[str, str]) -> str:
    if message.get("subtype") == "tombstone":
        return ""
    user = message.get("user")
    return _one_line(
        users.get(user or "")
        or message.get("username")
        or _dict(message.get("bot_profile")).get("name")
        or user
        or message.get("bot_id")
    )


def _split(text: str, room: int) -> list[str]:
    """Cut ``text`` into pieces of at most ``room``, dropping no character."""
    pieces = []
    while len(text) > room:
        cut = text.rfind("\n", 0, room)
        if cut < room // 2:
            cut = text.rfind(" ", 0, room)
        # A break in the first half would waste the chunk: cut mid-word instead.
        cut = cut + 1 if cut >= 0 and cut >= room // 2 else room
        pieces.append(text[:cut])
        text = text[cut:]
    return [*pieces, text]


def _pack(lines: list[str], room: int) -> Iterator[tuple[str, list[int]]]:
    """Yield ``(body, line indexes)``, packing consecutive lines up to ``room``."""
    body, held = "", []
    for index, line in enumerate(lines):
        if held and len(body) + 1 + len(line) <= room:
            body, held = f"{body}\n{line}", [*held, index]
            continue
        if held:
            yield body, held
        *full, body = _split(line, room)
        for piece in full:
            yield piece, [index]
        held = [index]
    if held:
        yield body, held


def _unique(values: Iterator[str]) -> list[str]:
    return list(dict.fromkeys(filter(None, values)))


class SlackDocumentConverter:
    """Convert the reader's raw documents into the indexed document format."""

    def __init__(self, max_chunk_tokens: int = 512) -> None:
        # A token is about 4 characters.
        self._max_chars = max(max_chunk_tokens, 1) * 4

    def convert(self, raw: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield the one indexed document of a thread, channel day or canvas."""
        if raw.get("canvas"):
            yield self._canvas(raw)
            return
        messages = raw["messages"]
        users = raw.get("users") or {}
        channel = _one_line(raw["channel"])
        thread = raw.get("threadTs")

        lines, contents, fields = [], [], []
        for message in messages:
            renderer = _Renderer(
                raw["channelId"], channel, users, raw.get("fileTexts") or {}
            )
            content, scan = renderer.content(message)
            author = _author(message, users)
            when = f"{_time(message['ts']):%Y-%m-%d %H:%M:%S.%f} UTC"
            stamp = f"{author or 'unknown'} [{when}]"
            # Shown so that an edit always changes the hashed chunk text.
            if edited := _edited(message):
                stamp += f" (edited {_time(edited):%Y-%m-%d %H:%M:%S.%f} UTC)"
            lines.append(f"{stamp}: {content}")
            contents.append(content)
            fields.append((author, renderer.links, _TICKET.findall(scan)))

        header = f"#{channel}"
        if thread:
            root = next(
                (i for i, m in enumerate(messages) if m["ts"] == thread),
                0,
            )
            header += f"\n> {_one_line(contents[root])[:_QUOTE]}"
        # The header never takes more than half of a chunk.
        header = header[: self._max_chars // 2]
        room = self._max_chars - len(header) - 1

        latest = max(
            (_edited(m) or m["ts"] for m in messages),
            key=float,
        )
        modified = _time(latest).isoformat()
        base = {
            "sourceId": raw["id"],
            "sourceUrl": raw["url"],
            "sourceUpdatedAt": modified,
            "channel": channel,
            "channelId": raw["channelId"],
            **({"threadTs": thread} if thread else {}),
        }
        chunks = [
            {
                "indexedData": f"{header}\n{body}",
                "metadata": {
                    **base,
                    "authors": _unique(fields[i][0] for i in held),
                    "messages": [
                        {"ts": messages[i]["ts"], "permalink": messages[i]["permalink"]}
                        for i in held
                    ],
                    "links": _unique(url for i in held for url in fields[i][1]),
                    "ticketKeys": _unique(key for i in held for key in fields[i][2]),
                },
            }
            for body, held in _pack(lines, room)
        ]
        yield {
            "id": raw["id"],
            "url": raw["url"],
            "modifiedTime": modified,
            "text": "\n".join([header, *lines]),
            "chunks": chunks,
        }

    def _canvas(self, raw: dict[str, Any]) -> dict[str, Any]:
        canvas = raw["canvas"]
        channel = _one_line(raw["channel"])
        header = f"#{channel} canvas: {_one_line(canvas['title'])}"
        header = header[: self._max_chars // 2]
        body = str(canvas["text"] or _EMPTY)
        modified = _time(str(canvas["updated"])).isoformat()
        base = {
            "sourceId": raw["id"],
            "sourceUrl": raw["url"],
            "sourceUpdatedAt": modified,
            "channel": channel,
            "channelId": raw["channelId"],
        }
        links = re.findall(r"https?://[^\s()<>]+", body)
        chunks = [
            {
                "indexedData": f"{header}\n{piece}",
                "metadata": {
                    **base,
                    "authors": [],
                    "messages": [],
                    "links": _unique(iter(links)) if not index else [],
                    "ticketKeys": _unique(iter(_TICKET.findall(piece))),
                },
            }
            for index, (piece, _) in enumerate(
                _pack(body.split("\n"), self._max_chars - len(header) - 1)
            )
        ]
        return {
            "id": raw["id"],
            "url": raw["url"],
            "modifiedTime": modified,
            "text": f"{header}\n{body}",
            "chunks": chunks,
        }
