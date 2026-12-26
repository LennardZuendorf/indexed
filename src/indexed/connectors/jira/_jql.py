"""The one piece of JQL surgery partial sync needs."""

import re

# Quoted literals are matched first, so an "order by" inside one is not a clause.
_TOKEN = re.compile(
    r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?P<order>\bORDER\s+BY\b)""",
    re.IGNORECASE,
)


def where_clause(query: str) -> str:
    """``query`` without its ``ORDER BY``, so a condition can be added to it."""
    for match in _TOKEN.finditer(query):
        if match["order"]:
            return query[: match.start()].strip()
    return query.strip()
