"""Generation-local historical evidence and batched code-to-diff attribution."""

from __future__ import annotations

from collections.abc import Callable, Sequence, Iterator
from hashlib import sha256
from pathlib import Path
import re
from typing import Any

from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import (
    Change,
    History,
    HistoryLink,
    OpenOutcome,
    Revision,
)
from indexed.utils import git_meta
from indexed.core import provenance_index

_FILE = "history.json"
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
Hit = tuple[str, int, int]


def _snapshot(directory: Path) -> History | None:
    path = directory / _FILE
    if not path.is_file() or path.is_symlink():
        return None
    return History.model_validate_json(path.read_bytes())


def _coverage(history: History) -> dict[str, Any]:
    reasons = set(history.omissions)
    for row in history.commits:
        reasons.update(row.omissions)
        reasons.update(c.omission for c in row.changes if c.omission)
    return dict(
        head=history.context.head,
        limits=history.limits,
        commits=len(history.commits),
        omissions=sorted(reasons),
        partial=bool(reasons),
    )


def build_history(
    context: CheckoutContext,
    directory: Path,
    reader: Callable[[CheckoutContext, History | None], History],
    previous: Path | None = None,
    *,
    blame_reader: provenance_index.BlameReader | None = None,
) -> dict[str, Any]:
    """The generation writer publishes this companion alongside the code index."""
    watermark = _snapshot(previous) if previous else None
    history = reader(context, watermark)
    if not history.context.matches(context):
        raise ValueError("History generation mismatch")
    with (directory / _FILE).open("x", encoding="utf-8") as out:
        out.write(history.model_dump_json())
    coverage = _coverage(history)
    if blame_reader is not None:
        try:
            coverage["semantic"] = provenance_index.build(
                history, directory, previous, blame_reader
            )
        except Exception:
            # Optional evidence must never prevent an otherwise valid code publication.
            coverage["semantic"] = {
                "partial": True,
                "omissions": ["semantic_unavailable"],
            }
    return coverage


def _live(context: CheckoutContext, directory: Path) -> tuple[History | None, str]:
    try:
        history = _snapshot(directory)
    except (ValueError, OSError):
        return None, "unavailable"
    if not history:
        return None, "missing"
    if not context.matches(history.context) or context.freshness not in (
        "active",
        "fresh",
    ):
        return None, "stale"
    root = str(context.root)
    head = git_meta.head_commit(root)
    if not head:
        return None, "unavailable"
    ref = git_meta._run(root, "rev-parse", "--symbolic-full-name", "HEAD")
    if (
        head != context.head
        or not ref
        or (head if ref.strip() == "HEAD" else ref.strip()) != context.ref
    ):
        return None, "stale"
    return history, "ok"


def _hunks(change: Change) -> Iterator[tuple[dict[str, int], str]]:
    matches = list(_HUNK.finditer(change.diff))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(change.diff)
        yield (
            dict(
                old_start=int(match[1]),
                old_count=int(match[2] or 1),
                new_start=int(match[3]),
                new_count=int(match[4] or 1),
            ),
            change.diff[match.start() : end],
        )


def _link(
    ctx: CheckoutContext,
    row: Revision,
    c: Change,
    span: dict[str, int] | None,
    text: str,
) -> HistoryLink:
    digest = sha256(
        repr(
            (
                ctx.repository_id,
                ctx.collection_id,
                ctx.worktree_id,
                ctx.generation,
                row.commit,
                c.old_path,
                c.new_path,
                span,
                text,
            )
        ).encode()
    ).hexdigest()
    return HistoryLink(
        kind="git_history",
        repository=ctx.repository_id,
        commit=row.commit,
        parent=row.parent,
        author=row.author,
        message=row.message,
        old_path=c.old_path,
        new_path=c.new_path,
        hunk=span,
        excerpt=text[:512],
        omission=c.omission,
        handle="git:" + digest,
    )


def _entries(history: History) -> Iterator[tuple[HistoryLink, Change, str]]:
    for row in history.commits:
        for c in row.changes:
            for span, text in list(_hunks(c)) or [(None, c.diff)]:
                yield _link(history.context, row, c, span, text), c, text


def search_history(
    context: CheckoutContext,
    directory: Path,
    query: str,
    limit: int = 10,
    *,
    semantic: bool = False,
) -> dict[str, Any]:
    """Exact token conjunction over the bounded companion, most recent first."""
    if not query.strip() or not 1 <= limit <= 100:
        raise ValueError("Expected a query and limit 1–100")
    history, status = _live(context, directory)
    if history is None:
        return {"status": status, "results": []}
    if semantic:
        return provenance_index.search(history, directory, query, limit)
    terms = [
        re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", re.I)
        for word in query.split()
    ]
    found = []
    for link, c, text in _entries(history):
        haystack = "\n".join(
            [
                link["commit"],
                link["author"],
                link["message"],
                c.old_path or "",
                c.new_path or "",
                text,
            ]
        )
        if all(pattern.search(haystack) for pattern in terms):
            found.append(link)
            if len(found) == limit:
                break
    return {"status": "ok", "coverage": _coverage(history), "results": found}


def open_history(context: CheckoutContext, directory: Path, handle: str) -> OpenOutcome:
    """Resolve a stored handle only against its original Git objects."""
    history, status = _live(context, directory)
    if history is None:
        return {"status": status}
    if handle.startswith("blame:"):
        return provenance_index.open_range(history, directory, handle)
    root = str(context.root)
    for link, c, text in _entries(history):
        if link["handle"] != handle:
            continue
        reachable = git_meta.is_ancestor(root, link["commit"], context.head)
        if not reachable:
            return {"status": "missing" if reachable is None else "stale"}
        for rev, path, blob in (
            (link["parent"], c.old_path, c.old_blob),
            (link["commit"], c.new_path, c.new_blob),
        ):
            if path:
                oid = git_meta._run(root, "rev-parse", "--verify", f"{rev}:{path}")
                if not oid or git_meta._run_code(root, "cat-file", "-e", blob) != 0:
                    return {"status": "missing"}
                if oid.strip() != blob:
                    return {"status": "stale"}
        return {
            "status": c.omission or "ok",
            "diff": text,
            "metadata": dict(link),
            "commit": link["commit"],
            "parent": link["parent"],
        }
    return {"status": "stale"}


def _lineage(
    rows: list[Revision], hit: Hit, context: CheckoutContext
) -> list[HistoryLink]:
    path, start, end = hit
    if not 1 <= start <= end or end - start > 10000:
        return []
    # Walk surviving lines backwards. Added lines have no identity in the parent.
    lines = set(range(start, end + 1))
    found = []
    for row in rows:
        if not lines or "diff_unavailable" in row.omissions:
            break
        c = next((change for change in row.changes if change.new_path == path), None)
        if c is None:
            if "path_limit" in row.omissions or any(
                change.old_path == path for change in row.changes
            ):
                break
            continue
        if c.omission:
            break
        shifted = set()
        offset = 0
        for span, text in _hunks(c):
            new_count = span["new_count"]
            first = span["new_start"] + int(new_count == 0)
            last = first + new_count
            if any(first <= line < last for line in lines):
                found.append(_link(context, row, c, span, text))
                if len(found) == 2:
                    return found
            shifted.update(line + offset for line in lines if line < first)
            lines = {line for line in lines if line >= last}
            offset += span["old_count"] - new_count
        lines = shifted | {line + offset for line in lines}
        if not c.old_path:
            break
        path = c.old_path
    return found


def _attach_issues(
    context: CheckoutContext, urls: Sequence[str], groups: Sequence[list[HistoryLink]]
) -> None:
    origin = git_meta._run(str(context.root), "remote", "get-url", "origin")
    match = re.fullmatch(
        r"(?:git@|https://)([\w.-]+)[:/]([\w.-]+/[\w.-]+?)(?:\.git)?",
        (origin or "").strip(),
    )
    if not match:
        return
    host, slug = match.groups()
    prefix = re.escape(f"https://{host}/{slug}/")
    selected = {}
    for url in urls:
        target = re.fullmatch(prefix + r"(?:issues|pull)/(\d+)", url, re.I)
        if target:
            selected[target[1]] = url
    for group in groups:
        for link in group:
            ids = re.findall(r"(?<![\w/.-])#(\d+)\b", link["message"])
            resolved = [selected[key] for key in dict.fromkeys(ids) if key in selected]
            if resolved:
                link["issues"] = resolved


def links_for_hits(
    context: CheckoutContext,
    directory: Path,
    hits: Sequence[Hit],
    *,
    tracker_urls: Sequence[str] = (),
) -> list[list[HistoryLink]]:
    """One leased snapshot and one dirty-path check per batch, preserving order."""
    if not hits:
        return []
    history, _ = _live(context, directory)
    dirty = (
        git_meta._run(
            str(context.root),
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            context.head,
            "--",
        )
        if history
        else None
    )
    if not history or dirty is None:
        return [[] for _ in hits]
    # diff HEAD omits untracked replacements at a deleted or renamed path.
    tracked = git_meta._run(
        str(context.root),
        "--literal-pathspecs",
        "ls-files",
        "--cached",
        "-z",
        "--",
        *sorted({path for path, _, _ in hits}),
    )
    if tracked is None:
        return [[] for _ in hits]
    clean = set(tracked.split("\0")).difference(dirty.split("\0"))
    links = {
        hit: _lineage(history.commits, hit, context)
        for hit in set(hits)
        if hit[0] in clean
    }
    if tracker_urls:
        _attach_issues(context, tracker_urls, list(links.values()))
    return [links.get(hit, []) for hit in hits]
