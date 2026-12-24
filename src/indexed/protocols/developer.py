"""An immutable checkout identity shared by readers and writers."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CheckoutContext:
    collection_id: str
    repository_id: str
    worktree_id: str
    ref: str
    head: str
    source_path: str
    generation: str
    freshness: str
    root: Path

    def matches(self, other: "CheckoutContext") -> bool:
        return self == other
