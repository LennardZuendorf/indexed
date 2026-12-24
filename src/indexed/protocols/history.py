"""Bounded first-parent history exchanged between the Git reader and core."""

from typing import Any, TypedDict, NotRequired

from pydantic import BaseModel

from indexed.protocols.developer import CheckoutContext


class Change(BaseModel):
    old_path: str | None
    new_path: str | None
    old_blob: str
    new_blob: str
    diff: str
    omission: str = ""

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""


class Revision(BaseModel):
    commit: str
    parent: str | None
    author: str
    message: str
    changes: list[Change]
    omissions: list[str]


class History(BaseModel):
    context: CheckoutContext
    policy: str
    commits: list[Revision]
    omissions: list[str]
    limits: dict[str, int]


class HistoryLink(TypedDict):
    kind: str
    repository: str
    commit: str
    parent: str | None
    author: str
    message: str
    old_path: str | None
    new_path: str | None
    hunk: dict[str, int] | None
    excerpt: str
    omission: str
    handle: str
    issues: NotRequired[list[str]]


class OpenOutcome(TypedDict, total=False):
    status: str
    diff: str
    commit: str
    parent: str | None
    metadata: dict[str, Any]


class BlameRange(BaseModel):
    """One contiguous, attributed part of a code chunk. Lines are 1-based inclusive."""

    author: str
    author_time: int
    message: str
    commit: str
    parent: str | None
    blob: str
    old_path: str
    new_path: str
    original_start: int
    original_end: int
    start_line: int
    end_line: int
    excerpt: str


class Attribution(BaseModel):
    rows: list[BlameRange] = []
    omissions: list[str] = []
    fingerprints: dict[str, tuple[str, str]] = {}
    uncommitted: list[str] = []
