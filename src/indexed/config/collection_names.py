"""Names reserved for internal collection storage."""

import re

_INTERNAL_GENERATION = re.compile(r"\.(?:tmp|trash)-\d+|\.v1-backup$")


def internal_collection_name(name: str) -> bool:
    return name in {".indexed-migrations", ".indexed-locks", ".recovery"} or bool(
        _INTERNAL_GENERATION.search(name)
    )
