"""Which Slack files are read, from where, and as what text."""

import logging
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any, Optional

import httpx

MAX_BYTES = 10 * 1024 * 1024
_HOSTS = ("files.slack.com", "files.slack-gov.com")
_DOCUMENTS = {".pdf", ".docx", ".pptx", ".xlsx"}
_TEXT_TYPES = {
    f"application/{name}"
    for name in ("json", "xml", "yaml", "x-yaml", "toml", "javascript", "sql", "x-sh")
}
_LOGIN_MARKS = (b'id="signin_form"', b"<title>Sign in", b'data-qa="signin')


class _HideFileUrls(logging.Filter):
    """httpx logs every URL it asks for; file URLs are private."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not any(f"://{host}" in message for host in _HOSTS)


logging.getLogger("httpx").addFilter(_HideFileUrls())


def file_url(value: str) -> Optional[httpx.URL]:
    """Return ``value`` if the token may be sent there, else ``None``."""
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return None
    safe = url.scheme == "https" and url.host in _HOSTS
    return url if safe and url.port is None and not url.userinfo else None


def _suffix(file: dict[str, Any]) -> str:
    suffix = PurePosixPath(str(file.get("name") or "")).suffix.lower()
    return suffix or f".{file.get('filetype')}".lower()


def kind(file: dict[str, Any]) -> Optional[str]:
    """Return ``canvas``, ``html``, ``text`` or ``document``; ``None`` for name only."""
    from indexed.parsing.router import CODE_EXTENSIONS, PLAINTEXT_EXTENSIONS

    mimetype = str(file.get("mimetype") or "").lower()
    filetype = str(file.get("filetype") or "").lower()
    if file.get("is_external") or file.get("mode") == "external":
        return None
    if filetype == "list" or "slack-list" in mimetype:
        return None
    if mimetype == "application/vnd.slack-docs" or filetype in ("canvas", "quip"):
        return "canvas"
    if mimetype.startswith(("image/", "audio/", "video/")):
        return None
    if mimetype == "text/html" or filetype == "html":
        return "html"
    if _suffix(file) in _DOCUMENTS:
        return "document"
    if (
        mimetype.startswith("text/")
        or mimetype in _TEXT_TYPES
        or file.get("mode") == "snippet"
        or _suffix(file) in CODE_EXTENSIONS | PLAINTEXT_EXTENSIONS
    ):
        return "text"
    return None


def is_login_page(
    body: bytes, content_type: str, file: dict[str, Any], found: str
) -> bool:
    """Whether Slack answered with a sign-in page in place of the file."""
    if not content_type.lower().startswith("text/html"):
        return False
    if len(body) == file.get("size"):  # the file itself, byte for byte
        return False
    if found not in ("canvas", "html"):
        return True
    return any(mark in body for mark in _LOGIN_MARKS)


class _Text(HTMLParser):
    """The visible text of a page, one line per block and row."""

    _BLOCKS = frozenset(
        "address article blockquote br div dl dt dd h1 h2 h3 h4 h5 h6 hr li ol p "
        "pre section table tr ul".split()
    )
    _HIDDEN = frozenset(("script", "style", "template"))

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden = 0
        self._cells = 0
        self._href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in self._HIDDEN:
            self._hidden += 1
        elif tag in ("td", "th"):
            self.parts.append(" | " if self._cells else "")
            self._cells += 1
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self._href = href if href.startswith(("http://", "https://")) else ""
        if tag == "tr":
            self._cells = 0
        if tag in self._BLOCKS and not (self._cells and tag != "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._HIDDEN:
            self._hidden = max(self._hidden - 1, 0)
        elif tag == "a" and self._href:
            self.parts.append(f" ({self._href})")
            self._href = ""
        elif tag in ("tr", "table"):
            self._cells = 0
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _html_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(filter(None, lines))


class FileText:
    """Turn the bytes of a file into text."""

    def __init__(self, max_tokens: int) -> None:
        self._max_tokens = max_tokens
        self._parser: Any = None

    def extract(self, data: bytes, file: dict[str, Any], found: str) -> Optional[str]:
        """Return the text, or ``None`` when the file itself cannot be parsed.

        Raises when the parser could not do its work, or did only part of it.
        """
        if found == "document":
            return self._parse(data, file)
        text = data.decode("utf-8-sig", errors="replace")
        return _html_text(text) if found in ("canvas", "html") else text.strip()

    def _parse(self, data: bytes, file: dict[str, Any]) -> Optional[str]:
        from indexed.parsing import BadInputError, ParsingModule

        if self._parser is None:
            self._parser = ParsingModule(max_tokens=self._max_tokens)
        try:
            parsed = self._parser.parse_bytes(data, f"file{_suffix(file)}", strict=True)
        except BadInputError:
            return None
        return "\n".join(chunk.contextualized_text for chunk in parsed.chunks)


__all__ = ["MAX_BYTES", "FileText", "file_url", "is_login_page", "kind"]
