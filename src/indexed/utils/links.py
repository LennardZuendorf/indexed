"""Find the references a raw source text records."""

import html
import re
from collections.abc import Iterator
from urllib.parse import unquote, urljoin, urlsplit

from indexed.protocols.links import NodeKey, Proof, Reference
from indexed.utils.link_prose import (
    Piece,
    html_prose,
    prose,
    trim_url,
    url_end,
)

EXTRACTOR_VERSION = 1
QUOTE_LIMIT = 300
_WRAP = 4

_GITHUB_HOSTS = ("github.com", "www.github.com", "redirect.github.com")

_BARE_URL = re.compile(r"\bhttps?://", re.I)
_CROSS_REPO = re.compile(
    r"(?<![\w./-])([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)#([1-9][0-9]*)(?!\w)"
)
_NUMBER = re.compile(r"(?<![\w#&/\\])#([1-9][0-9]*)(?!\w)")
_TICKET = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]+-[0-9]+(?!\w|-[0-9A-Za-z])")

_SHA = re.compile(r"[0-9a-fA-F]{40}")
_DIGITS = re.compile(r"[0-9]+")
_SLACK_PATH = re.compile(r"/archives/([A-Za-z0-9]+)/p([0-9]{7,})/?")
_BROWSE_PATH = re.compile(r"/browse/([A-Z][A-Z0-9]+-[0-9]+)$")
# Any site can have a /browse/ folder; these spellings are Jira's own.
_JIRA_PATH = re.compile(r"(?:/jira)?/browse/[^/]+")
# ``docs/a.md#4`` is an anchor in a file, not issue 4 of a repository.
_FILE_NAME = re.compile(
    r"\.(?:md|markdown|rst|txt|pdf|html?|css|csv|json|toml|ya?ml|ini|cfg|lock|sh|"
    r"py|js|jsx|ts|tsx|rs|go|java|c|h|cpp|png|jpe?g|svg)$",
    re.I,
)


def _after_file_name(before: str) -> bool:
    """Tell whether ``before`` ends in a file name, so ``#3`` is a place in it."""
    name = before.rstrip(" \t*)`}")
    return not name.endswith("\n") and bool(_FILE_NAME.search(name[-16:]))


def only_web_target(target: str) -> str:
    """What a dropped link leaves to read: a web target, never the label."""
    return f" {target} " if target.lower().startswith(("http://", "https://")) else " "


def normalise_url(url: str) -> str | None:
    """Spell a web URL the one way ``url`` node ids use, or ``None``.

    Credentials, the default port, the fragment and trailing slashes are dropped.
    """
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return None
    scheme, host = parsed.scheme.lower(), parsed.hostname
    if scheme not in ("http", "https") or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port not in (None, {"http": 80, "https": 443}[scheme]):
        host = f"{host}:{port}"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{host}{parsed.path.rstrip('/')}{query}"


def _url_target(url: str, repo_host: str) -> NodeKey | None:
    normal = normalise_url(url)
    if normal is None:
        return None
    parsed = urlsplit(normal)
    host, path = parsed.netloc, parsed.path
    if host in _GITHUB_HOSTS or host == repo_host:
        host = "github.com" if host in _GITHUB_HOSTS else host
        parts = path.split("/")[1:]
        if len(parts) >= 4:
            repo, what, rest = f"{host}/{parts[0]}/{parts[1]}", parts[2], parts[3:]
            if what == "pull" and len(rest) >= 3 and rest[1] == "commits":
                what, rest = "commit", rest[2:]
            if what in ("issues", "pull") and _DIGITS.fullmatch(rest[0]):
                return NodeKey("item", repo, rest[0])
            if what == "commit" and _SHA.fullmatch(rest[0]):
                return NodeKey("commit", "", rest[0].lower())
            # A branch may hold "/", so only a sha says where the path starts.
            if what == "blob" and len(rest) >= 2 and _SHA.fullmatch(rest[0]):
                return NodeKey("file", repo, unquote("/".join(rest[1:])))
    elif host.endswith(".slack.com") and (slack := _SLACK_PATH.fullmatch(path)):
        channel, digits = slack.groups()
        return NodeKey(
            "slack_message", f"{host}/{channel}", f"{digits[:-6]}.{digits[-6:]}"
        )
    elif (browse := _BROWSE_PATH.search(path)) and (
        host.endswith(".atlassian.net") or _JIRA_PATH.fullmatch(path)
    ):
        return NodeKey("ticket", host, browse.group(1))
    return NodeKey("url", "", normal)


def _blank(chars: list[str], start: int, end: int) -> None:
    """Hide a region from later passes while keeping every offset."""
    for index in range(start, end):
        if chars[index] != "\n":
            chars[index] = " "


def _scan_prose(
    text: str, repo: str | None, repo_host: str
) -> list[tuple[int, str, NodeKey]]:
    """Return ``(offset, token, target)`` for the references a text run names."""
    chars = list(text)
    found: list[tuple[int, str, NodeKey]] = []

    def add(start: int, end: int, target: NodeKey | None) -> None:
        _blank(chars, start, end)
        if target:
            found.append((start, text[start:end], target))

    end = 0
    for match in _BARE_URL.finditer(text):
        if match.start() < end:
            continue
        url = trim_url(text[match.start() : url_end(text, match.start())])
        end = match.start() + len(url)
        add(match.start(), end, _url_target(url, repo_host))
    for match in list(_CROSS_REPO.finditer("".join(chars))):
        name, number = match.groups()
        target = None
        if not _FILE_NAME.search(name):
            target = NodeKey("item", f"{repo_host}/{name}", number)
        add(match.start(), match.end(), target)
    for match in list(_NUMBER.finditer("".join(chars))):
        target = None
        if not _after_file_name(text[max(0, match.start() - 200) : match.start()]):
            target = NodeKey("item", repo or "", match.group(1))
        add(match.start(), match.end(), target)
    for match in list(_TICKET.finditer("".join(chars))):
        add(match.start(), match.end(), NodeKey("ticket", "", match.group()))
    return sorted(found, key=lambda item: item[0])


def _scan(
    pieces: Iterator[Piece], repo: str | None, host: str | None, base: str | None
) -> Iterator[tuple[Piece, int, str, NodeKey]]:
    """Yield ``(piece, line, token, target)`` for every reference, in text order."""
    repo_host = repo.partition("/")[0] if repo else (host or "github.com").lower()
    for piece in pieces:
        if piece.is_link:
            url = piece.value
            # Only a site-rooted path has one meaning without knowing the page.
            if base and url.startswith("/"):
                try:
                    url = urljoin(base, url)
                except ValueError:  # ``//[host`` is no address
                    continue
            if target := _url_target(url, repo_host):
                yield piece, piece.line, piece.value, target
            continue
        line, counted = piece.line, 0
        for offset, token, target in _scan_prose(piece.value, repo, repo_host):
            line += piece.value.count("\n", counted, offset)
            counted = offset
            yield piece, line, token, target


class _Quotes:
    """Find the source line that states a token and quote it verbatim."""

    def __init__(self, text: str) -> None:
        self.text = text
        # The line breaks Markdown counts.
        breaks = [match.span() for match in re.finditer(r"\r\n?|\n", text)]
        self.lines = list(
            zip(
                [0, *(end for _, end in breaks)],
                [*(start for start, _ in breaks), len(text)],
                strict=True,
            )
        )
        self.cursor = 0

    def _find(self, piece: Piece, line: int, token: str) -> tuple[int, int, int] | None:
        """Return ``(line, start, end)``; the line start if the token is rewritten.

        ``None`` if the source only puts a bare ``#3`` after a file name.
        """
        line = min(line, len(self.lines) - 1)
        last = min(piece.last, len(self.lines))
        spellings = dict.fromkeys((token, html.escape(token, quote=False)))
        in_file = False
        # A tag or URL may wrap; searching further is quadratic over a long block.
        for index in range(line, min(last, line + _WRAP)):
            left, right = self.lines[index]
            # Later tokens of a long line are searched from the previous one on.
            after = self.cursor if left <= self.cursor <= right else left
            for spelling in spellings:
                for begin in (after, left):
                    at = self.text.find(spelling, begin, right)
                    # ``#5`` must not be taken from ``#50`` or ``\#5``.
                    while at >= 0:
                        # Markup can split the file name into another prose run.
                        if token.startswith("#") and _after_file_name(
                            self.text[max(left, at - 200) : at]
                        ):
                            in_file = True
                        elif _stands_alone(self.text, at, spelling):
                            break
                        at = self.text.find(spelling, at + 1, right)
                    if at >= 0:
                        self.cursor = at + len(spelling)
                        return index, at, self.cursor
        start = self.lines[line][0]
        return None if in_file else (line, start, start)

    def quote(self, piece: Piece, line: int, token: str) -> tuple[str, bool] | None:
        """Return the token's source line, cut around the token when too long.

        ``None`` if the source puts a bare ``#3`` after a file name.
        """
        found = self._find(piece, line, token)
        if found is None:
            return None
        index, start, end = found
        left, right = self.lines[index]
        if right - left <= QUOTE_LIMIT:
            return self.text[left:right].strip(), False
        lead = max(0, QUOTE_LIMIT - (end - start)) // 2
        begin = max(left, min(start - lead, right - QUOTE_LIMIT))
        return self.text[begin : begin + QUOTE_LIMIT].strip(), True


def _stands_alone(text: str, at: int, token: str) -> bool:
    before = text[at - 1] if at else " "
    after = text[at + len(token) : at + len(token) + 1]
    if token.startswith("#") and (before.isalnum() or before in "\\`"):
        return False
    return not (token[-1:].isdigit() and after.isdigit())


def extract_references(
    text: str,
    *,
    source: NodeKey,
    field: str,
    locator: str,
    repo: str | None,
    host: str | None = None,
    base: str | None = None,
    is_html: bool = False,
    quote_from: str | None = None,
    indented_code: bool = True,
) -> list[Reference]:
    """Return the ``mentions`` a raw source body records, one per target.

    ``repo`` is ``host/owner/repo`` and gives ``#12`` its repository; without it
    the target keeps an empty namespace, which never resolves. ``host`` then
    names the GitHub host of ``owner/repo#12``. ``base`` is the site that
    links starting with ``/`` point into. ``is_html`` reads ``text`` as an HTML
    file. ``quote_from`` is the source that ``text`` was derived from, line for
    line. Code, HTML comments and the text of a link are not read. Text that is
    not Markdown passes ``indented_code=False``: its indented lines are prose.
    """
    references: dict[NodeKey, Reference] = {}
    quotes = _Quotes(text if quote_from is None else quote_from)
    pieces = html_prose(text) if is_html else prose(text, indented_code)
    for piece, line, token, target in _scan(
        pieces, repo.lower() if repo else None, host, base
    ):
        if target == source or target in references:
            continue
        quoted = quotes.quote(piece, line, token)
        if quoted is None:
            continue
        proof = Proof("text", field, locator, *quoted)
        references[target] = Reference(source, "mentions", target, proof)
    return list(references.values())
