"""Collection name rules: valid names, stable ids and reserved storage names."""

import re
from pathlib import Path

#: A stable collection id (``uuid4().hex``).
STABLE_ID = re.compile(r"^[0-9a-f]{32}$")

_INTERNAL_GENERATION = re.compile(r"\.(?:tmp|trash)-\d+|\.v1-backup$")


def internal_collection_name(name: str) -> bool:
    return name in {".indexed-migrations", ".indexed-locks", ".recovery"} or bool(
        _INTERNAL_GENERATION.search(name)
    )


def may_hold_password(name: str) -> bool:
    """Whether ``name`` has the form ``user:password@host``."""
    return bool(re.search(":.*@", name, re.DOTALL))


def is_valid_collection_name(name: str) -> bool:
    """Whether ``name`` is a single, unreserved directory name."""
    return (
        bool(name)
        and Path(name).name == name
        and name not in {".", ".."}
        and not ("\\" in name or "\0" in name or internal_collection_name(name))
    )
