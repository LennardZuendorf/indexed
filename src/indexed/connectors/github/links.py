"""Build the link-graph ``links`` object from a raw GitHub document."""

from __future__ import annotations

from urllib.parse import urlsplit

from indexed.protocols.links import (
    NodeKey,
    Proof,
    Reference,
    Relation,
    link_record,
)
from indexed.utils.links import extract_references, normalise_url

#: Nested PR lists the queries fetch one page of.
PR_CONNECTIONS = ("closingIssuesReferences", "commits", "files")


def _nodes(document: dict, connection: str) -> list[dict]:
    return [n for n in (document.get(connection) or {}).get("nodes") or [] if n]


def _source(document: dict, host: str) -> tuple[NodeKey, str | None]:
    """Return the document's node and the repository its bare ``#12`` means."""
    if document["kind"] == "draft":
        return NodeKey("url", "", document["id"]), None
    # The URL, not the configured name: a renamed repository answers to the new one.
    url = urlsplit(document["url"])
    owner, name = url.path.split("/")[1:3]
    repo = f"{url.netloc}/{owner}/{name}".lower()
    return NodeKey("item", repo, document["id"].rsplit("#", 1)[1]), repo


def _api_references(document: dict, source: NodeKey) -> list[Reference]:
    references: list[Reference] = []
    host = source.namespace.partition("/")[0]

    def add(relation: Relation, field: str, target: NodeKey) -> None:
        proof = Proof("api", field, document["url"], "", False)
        references.append(Reference(source, relation, target, proof))

    for issue in _nodes(document, "closingIssuesReferences"):
        if repository := issue.get("repository"):
            namespace = f"{host}/{repository['nameWithOwner']}".lower()
            target = NodeKey("item", namespace, str(issue["number"]))
            add("closes", "closingIssuesReferences", target)
    merge = document.get("mergeCommit")
    if document.get("merged") and merge:
        add("merged_as", "mergeCommit", NodeKey("commit", "", merge["oid"]))
    for entry in _nodes(document, "commits"):
        target = NodeKey("commit", "", entry["commit"]["oid"])
        add("contains_commit", "commits", target)
    for entry in _nodes(document, "files"):
        add("changes_path", "files", NodeKey("file", source.namespace, entry["path"]))
    return references


def _mentions(
    document: dict, source: NodeKey, repo: str | None, host: str
) -> list[Reference]:
    # A draft has no URL, so its id is what locates it.
    place = document["url"] or document["id"]
    texts = [(field, place, document.get(field)) for field in ("title", "body")]
    texts += [
        ("comments", comment.get("url") or place, comment.get("body"))
        for comment in document.get("comments") or []
    ]
    return [
        reference
        for field, locator, text in texts
        if text
        for reference in extract_references(
            text, source=source, field=field, locator=locator, repo=repo, host=host
        )
    ]


def _truncated(document: dict) -> list[str]:
    capped = []
    if document["kind"] == "pull_request":
        for name in PR_CONNECTIONS:
            connection = document.get(name)
            # A list GitHub withheld is as incomplete as a capped one.
            if connection is None or connection["pageInfo"]["hasNextPage"]:
                capped.append(name)
    if document.get("linksOmitted"):
        capped.append("mergeCommit")
    if document.get("commentsTruncated"):
        capped.append("comments")
    return sorted(capped)


def document_links(document: dict, host: str) -> dict:
    """Return ``document["links"]`` for one raw issue, pull request or draft."""
    source, repo = _source(document, host)
    state = document["state"].lower()
    key = normalise_url(document["url"])
    refs = _api_references(document, source)
    refs += _mentions(document, source, repo, host)
    return link_record(
        source,
        title=document["title"],
        state=state if state in ("open", "closed", "merged") else "unknown",
        url=document["url"],
        updated_at=document["modifiedTime"],
        keys=[NodeKey("url", "", key)] if key else [],
        refs=refs,
        truncated=_truncated(document),
    )
