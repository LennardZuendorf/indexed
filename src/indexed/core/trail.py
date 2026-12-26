"""Walk from code lines to their commits, pull requests and issues.

Only recorded links are followed; every missing hop becomes a named gap.
Contracts: docs/spec/features/knowledge-graph/design.md.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from loguru import logger

from indexed.core.link_remedies import enable_history_advice, not_managed_advice
from indexed.core.link_scope import LinkScope, Resolved, gap
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import Attribution, BlameRange
from indexed.protocols.links import (
    NodeKey,
    format_node_id,
    parse_node_id,
    reference_to_dict,
)

#: ``(context, generation directory, repository path, first, last line)``.
BlameReader = Callable[[CheckoutContext, Path, str, int, int], Attribution]
#: ``(context, shas) -> {sha: redacted message}``.
MessageReader = Callable[[CheckoutContext, list[str]], dict[str, str]]

MAX_COMMITS = 5
_BLAME_GAPS = {
    "uncommitted": ("uncommitted", "uncommitted change"),
    "excluded": ("excluded", "excluded or ignored file"),
    "shallow": ("shallow", "history ends at the shallow boundary"),
}


def trail(
    scope: LinkScope,
    collection: str,
    path: str,
    start: int,
    end: int,
    *,
    blame: BlameReader | None,
    messages: MessageReader,
) -> dict[str, Any]:
    """Return ``indexed.trail/1`` for one-based lines of repository file ``path``.

    ``blame=None`` means history is disabled.
    """
    if not 1 <= start <= end:
        raise ValueError(f"Expected a one-based line range, got {start}-{end}")
    path = PurePosixPath(path).as_posix()
    walk = _Walk(scope)
    code = scope.code.get(collection)
    head = code[1].head if code else None
    walk.gaps += scope.problem_gaps()
    if code is None:
        _no_code(walk, scope, collection)
    elif blame is None:
        detail = enable_history_advice(collection, local=scope.local)
        walk.gap(None, "history_disabled", detail, collection)
    else:
        _walk_lines(walk, collection, code, path, start, end, blame, messages)
    return {
        "schema": "indexed.trail/1",
        "start": {
            "collection": collection,
            "path": path,
            "line_start": start,
            "line_end": end,
            "head": head,
        },
        "nodes": walk.nodes,
        "hops": walk.result_hops(),
        "gaps": walk.result_gaps(),
        "omitted": walk.omitted,
    }


def _no_code(walk: _Walk, scope: LinkScope, collection: str) -> None:
    code = scope.problems.get(collection)
    if code in ("index_behind_checkout", "unavailable"):
        return  # problem_gaps already names it
    if collection in scope.stores or code is not None:
        walk.gap(
            None,
            "not_managed",
            not_managed_advice(collection, local=scope.local),
            collection,
        )
    else:
        walk.gap(None, "unavailable", f"collection {collection} cannot be read")


class _Walk:
    """Collects nodes, hops and gaps in walk order."""

    def __init__(self, scope: LinkScope) -> None:
        self.scope = scope
        self.nodes: dict[str, dict[str, Any]] = {}
        self.hops: dict[tuple[str, str, str], tuple[list, set]] = {}
        self.gaps: list[dict[str, Any]] = []
        self.omitted = 0

    def gap(
        self, at: str | None, code: str, detail: str, collection: str | None = None
    ) -> None:
        self.gaps.append(gap(at, code, detail, collection))

    def hop(
        self,
        source: str,
        relation: str,
        target: str,
        proofs: list[dict],
        lines: list[tuple[int, int]],
    ) -> None:
        kept, covered = self.hops.setdefault((source, relation, target), ([], set()))
        kept += [proof for proof in proofs if proof not in kept]
        covered.update(lines)

    def visit(self, node_id: str) -> Resolved:
        """Resolve a hop's end, list it and name why it cannot be followed."""
        found = self.scope.resolve(node_id)
        self.nodes.setdefault(found.id, self.scope.entry(found))
        if found.status == "unresolved":
            self.gap(
                found.id, "unresolved_target", "not indexed in the collections in scope"
            )
        elif found.status == "ambiguous":
            self.gap(
                found.id,
                "ambiguous_target",
                "several indexed documents answer to this reference",
            )
        return found

    def result_hops(self) -> list[dict[str, Any]]:
        return [
            {
                "from": source,
                "relation": relation,
                "to": target,
                "proofs": proofs,
                "lines": _merge(lines),
            }
            for (source, relation, target), (proofs, lines) in self.hops.items()
        ]

    def result_gaps(self) -> list[dict[str, Any]]:
        unique = {
            (g["at"], g["code"], g["collection"], g["detail"]): g
            for g in self.gaps
            # A commit met first as a mention is resolved once blame reaches it.
            if g["code"] != "unresolved_target"
            or self.nodes[g["at"]]["status"] != "resolved"
        }
        return list(unique.values())


def _merge(spans: set[tuple[int, int]] | list[tuple[int, int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for first, last in sorted(spans):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return merged


def _walk_lines(
    walk: _Walk,
    collection: str,
    code: tuple[Path, CheckoutContext],
    path: str,
    start: int,
    end: int,
    blame: BlameReader,
    messages: MessageReader,
) -> None:
    directory, context = code
    absolute = str(context.root / path)
    origin = format_node_id("file", "local", absolute)
    walk.nodes[origin] = {
        "id": origin,
        "kind": "file",
        "title": path,
        "url": None,
        "state": "unknown",
        "updated_at": None,
        "status": "resolved",
    }
    try:
        attribution = blame(context, directory, path, start, end)
    except Exception as error:  # git trouble is a gap, never a crash or a guess
        logger.warning(f"Blame failed for {path}: {error!r}")
        walk.gap(origin, "unavailable", "git blame failed", collection)
        return

    commits: dict[str, list[BlameRange]] = {}
    spans: dict[str, list[tuple[int, int]]] = {}
    for row in attribution.rows:
        first, last = max(row.start_line, start), min(row.end_line, end)
        if row.new_path != path or first > last:
            continue
        commits.setdefault(row.commit, []).append(row)
        spans.setdefault(row.commit, []).append((first, last))
    covered = [span for found in spans.values() for span in found]
    _blame_gaps(walk, origin, collection, attribution, start, end, covered)

    ranked = sorted(
        commits,
        key=lambda sha: (
            -sum(last - first + 1 for first, last in spans[sha]),
            min(spans[sha]),
        ),
    )
    walk.omitted = max(0, len(ranked) - MAX_COMMITS)
    ranked = ranked[:MAX_COMMITS]
    if not ranked:
        return
    try:
        bodies = messages(context, ranked)
    except Exception as error:
        logger.warning(f"Commit messages unavailable: {error!r}")
        walk.gap(origin, "unavailable", "commit messages cannot be read", collection)
        bodies = {}
    for sha in ranked:
        _walk_commit(
            walk, origin, sha, commits[sha], _merge(spans[sha]), bodies.get(sha, "")
        )


def _blame_gaps(
    walk: _Walk,
    origin: str,
    collection: str,
    attribution: Attribution,
    start: int,
    end: int,
    covered: list[tuple[int, int]],
) -> None:
    missing: list[tuple[int, int]] = []
    line = start
    for first, last in [*_merge(covered), [end + 1, end + 1]]:
        if first > line:
            missing.append((line, first - 1))
        line = last + 1
    if not missing:
        return
    lines = "lines " + ", ".join(f"{first}-{last}" for first, last in missing)
    reasons = [_BLAME_GAPS[r] for r in attribution.omissions if r in _BLAME_GAPS]
    for code, why in reasons or [("unavailable", "no blame for these lines")]:
        walk.gap(origin, code, f"{lines}: {why}", collection)


def _claim_repository(claims: list[dict[str, Any]], relation: str) -> str | None:
    """The one repository that the PRs claiming by ``relation`` belong to."""
    repos = {
        parse_node_id(c["source"]).namespace
        for c in claims
        if c["relation"] == relation
    }
    # Two repositories: choosing one would guess.
    return repos.pop() if len(repos) == 1 else None


def _walk_commit(
    walk: _Walk,
    origin: str,
    sha: str,
    rows: list[BlameRange],
    spans: list[list[int]],
    message: str,
) -> None:
    lines = [(first, last) for first, last in spans]
    commit = format_node_id("commit", "", sha)
    claims = walk.scope.edges(
        frozenset({commit}), {"merged_as", "contains_commit"}, incoming=True
    )
    claims.sort(key=lambda c: (c["relation"] != "merged_as", c["source"]))
    merged = any(c["relation"] == "merged_as" for c in claims)
    home = _claim_repository(claims, "merged_as" if merged else "contains_commit")
    # A PR that only lists a commit may be a fork's: its ``#12`` is not ours.
    repo = _claim_repository(claims, "merged_as")

    walk.nodes[commit] = {
        "id": commit,
        "kind": "commit",
        "title": rows[0].message,
        "url": f"https://{home}/commit/{sha}" if home else None,
        "state": "unknown",
        "updated_at": None,
        "status": "resolved",
    }
    walk.hop(
        origin,
        "last_changed",
        commit,
        [_blame_proof(row) for row in rows],
        lines,
    )

    pulls: dict[str, Resolved] = {}
    for claim in claims:
        pull = walk.visit(claim["source"])
        pulls[pull.id] = pull
        key = parse_node_id(pull.id)
        files = {format_node_id("file", key.namespace, row.old_path) for row in rows}
        changed = [
            {**proof, "field": "files"}
            for edge in walk.scope.edges(pull.keys, {"changes_path"})
            if edge["target"] in files
            for proof in edge["proofs"]
        ]
        walk.hop(pull.id, claim["relation"], commit, claim["proofs"] + changed, lines)
        cut = set(pull.node["truncated"]) if pull.node else set()
        if changed:
            cut.discard("files")
        cut.discard("commits")  # the sha was found
        if cut:
            walk.gap(pull.id, "truncated", f"cut lists: {', '.join(sorted(cut))}")
    if not claims:
        walk.gap(commit, "no_pr_recorded", "no indexed pull request names this commit")
        if cut := walk.scope.cut("commits"):
            # The missing PR may be one of these.
            walk.gap(commit, "truncated", f"cut commit lists: {', '.join(cut)}")

    recorded = {pull.id: False for pull in pulls.values()}
    for relation in ("closes", "mentions"):
        for pull in pulls.values():
            for edge in walk.scope.edges(pull.keys, {relation}):
                if edge["target"] == commit:
                    continue  # a PR linking its own commit adds nothing
                target = walk.visit(edge["target"])
                walk.hop(pull.id, relation, target.id, edge["proofs"], lines)
                recorded[pull.id] |= _names_issue(relation, target, pull.id)
    for reference in _message_references(sha, message, repo):
        target_id = reference["target"]
        found = walk.scope.resolve(target_id)
        if found.id in pulls:
            continue  # a squash subject repeating its own PR adds nothing
        target = walk.visit(target_id)
        proof = {**reference["proof"], "locator": sha}
        walk.hop(commit, "mentions", target.id, [proof], lines)
        for pull_id in recorded:
            recorded[pull_id] |= _names_issue("mentions", target, pull_id)
    for pull_id, has_issue in recorded.items():
        if not has_issue:
            walk.gap(pull_id, "no_issue_recorded", "no closing link or issue mention")


def _names_issue(relation: str, target: Resolved, pull_id: str) -> bool:
    """Whether this link of ``pull_id`` may stand for the issue behind it."""
    if relation == "closes":
        return True
    key = parse_node_id(target.id)
    if key.kind == "item":
        if target.node:
            return "/pull/" not in (target.node.get("url") or "")
        # ``#12`` without a repository is not known to be someone else's.
        return key.namespace in ("", parse_node_id(pull_id).namespace)
    # A key-shaped word such as ``UTF-8`` must not hide the missing issue.
    return key.kind == "ticket" and target.status != "unresolved"


def _blame_proof(row: BlameRange) -> dict[str, Any]:
    return {
        "kind": "git",
        "field": "blame",
        "locator": f"{row.commit}:{row.old_path}"
        f"#L{row.original_start}-L{row.original_end}",
        "quote": row.excerpt,
        "truncated": len(row.excerpt) >= 512,
        "blob": row.blob,
    }


def _message_references(sha: str, message: str, repo: str | None) -> list[dict]:
    from indexed.utils.links import extract_references

    if not message:
        return []
    return [
        reference_to_dict(ref)
        for ref in extract_references(
            message,
            source=NodeKey("commit", "", sha),
            field="message",
            locator=sha,
            repo=repo,
            indented_code=False,
        )
    ]


__all__ = ["BlameReader", "MAX_COMMITS", "MessageReader", "trail"]
