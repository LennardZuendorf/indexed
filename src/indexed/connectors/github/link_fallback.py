"""Keep indexing when GitHub will not answer for the pull request link fields."""

from typing import Awaitable, Callable

from loguru import logger

from . import queries


async def post_link_query(
    post: Callable[[str, dict], Awaitable[dict]],
    query: str,
    variables: dict,
    recoverable: Callable[[Exception], bool],
) -> tuple[dict, bool]:
    """Return the data and whether it had to be asked without the link fields."""
    try:
        return await post(query, variables), False
    except Exception as exc:
        if not recoverable(exc):
            raise
        logger.warning(
            "GitHub: query with pull request link fields failed "
            f"({type(exc).__name__}: {exc}); retrying without them, the link "
            "graph will be marked truncated"
        )
        return await post(queries.without_link_fields(query), variables), True
