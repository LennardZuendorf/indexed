"""Source identity for versioned developer navigation."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class NavigationEdge:
    relation: str
    source: dict[str, Any]
    target: dict[str, Any]
    name: str
    origin: str
    generation: str
    head: str


def workspace_path(root: Path, uri: str) -> Path:
    """Require a local URI within the caller's checkout after link resolution."""
    parsed = urlsplit(uri)
    path = Path(unquote(parsed.path))
    if (
        parsed.scheme != "file"
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or not path.is_absolute()
        or ".." in path.parts
    ):
        raise ValueError("Expected an absolute local file URI")
    result = path.resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError("File outside workspace")
    return result
