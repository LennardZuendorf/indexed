"""Following Confluence ``_links.next``; a reported total or size ends nothing."""

from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

from indexed.utils.strict_reads import IncompleteReadError, bare_url

from .._url_guard import is_same_origin


def resolve_link(link: str, root: str) -> str:
    """The absolute URL of a next or download link of the API at ``root``."""
    if link.startswith(("http://", "https://")):
        if not is_same_origin(link, root):
            raise IncompleteReadError(
                f"Confluence: refusing the off-origin link {bare_url(link)}"
            )
        return link
    # Cloud v2 and some servers repeat the context path (``/wiki``) in the link.
    context = urlsplit(root).path.rstrip("/")
    if context and link.startswith(f"{context}/"):
        link = link[len(context) :]
    return root.rstrip("/") + link


def follow_next(
    get: Callable[[str, dict[str, Any] | None], dict[str, Any]],
    url: str,
    params: dict[str, Any] | None,
    root: str,
) -> Iterator[Any]:
    """Every result of a listing, page by page until there is no next link."""
    seen = {url}
    while True:
        data = get(url, params)
        yield from data["results"]
        link = (data.get("_links") or {}).get("next")
        if not link:
            return
        url, params = resolve_link(link, root), None
        if url in seen:
            raise IncompleteReadError(
                f"Confluence: the same next link came back for {bare_url(url)}"
            )
        seen.add(url)
