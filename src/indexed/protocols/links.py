"""Knowledge-graph link types and the node id format."""

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal, get_args
from urllib.parse import quote, unquote

Kind = Literal["item", "commit", "file", "ticket", "slack_message", "url", "module"]
Relation = Literal[
    "closes",
    "merged_as",
    "contains_commit",
    "changes_path",
    "mentions",
    "imports",
    "links",
    "references",
]
ProofKind = Literal["api", "git", "text"]


@dataclass(frozen=True)
class NodeKey:
    """One thing a reference can point at, in canonical case."""

    kind: Kind
    namespace: str
    id: str

    def __post_init__(self) -> None:
        namespace = self.namespace
        if self.kind in ("item", "file", "ticket"):
            namespace = namespace.lower()
        elif self.kind == "slack_message":
            # Hosts ignore case, Slack channel ids do not.
            host, slash, channel = namespace.partition("/")
            namespace = f"{host.lower()}{slash}{channel}"
        object.__setattr__(self, "namespace", namespace)

    @property
    def node_id(self) -> str:
        return format_node_id(self.kind, self.namespace, self.id)


@dataclass(frozen=True)
class Proof:
    """What states a link: an API field, a git object or a quoted text."""

    kind: ProofKind
    field: str
    locator: str
    quote: str
    truncated: bool


@dataclass(frozen=True)
class FileDeclaration:
    """A local target as written, before resolution against the file inventory."""

    relation: Relation
    target: str
    proof: Proof


@dataclass(frozen=True)
class Reference:
    """A link as one source states it."""

    source: NodeKey
    relation: Relation
    target: NodeKey
    proof: Proof


def _encode(part: str) -> str:
    # LlamaIndex rewrites quotes in node names but not in relation ids.
    return "".join(
        quote(char, safe="") if char in '%|"' or char.isspace() else char
        for char in part
    )


def format_node_id(kind: Kind, namespace: str, id: str) -> str:
    """Return ``kind|namespace|id``, the only spelling of a node id."""
    key = NodeKey(kind, namespace, id)
    return f"{key.kind}|{_encode(key.namespace)}|{_encode(key.id)}"


def parse_node_id(text: str) -> NodeKey:
    """Read a node id written by :func:`format_node_id`."""
    parts = text.split("|")
    if len(parts) != 3 or parts[0] not in get_args(Kind) or not parts[2]:
        raise ValueError(f"Not a node id: {text!r}")
    kind, namespace, ident = parts
    return NodeKey(kind, unquote(namespace), unquote(ident))  # ty: ignore[invalid-argument-type]


def reference_to_dict(ref: Reference) -> dict[str, Any]:
    """Return the JSON shape a converter puts in ``document["links"]["refs"]``."""
    return {
        "source": ref.source.node_id,
        "relation": ref.relation,
        "target": ref.target.node_id,
        "proof": asdict(ref.proof),
    }


def link_record(
    source: NodeKey,
    *,
    title: str | None,
    url: str | None,
    updated_at: str | None,
    refs: Iterable[Reference],
    keys: Iterable[NodeKey] = (),
    truncated: Sequence[str] = (),
    state: str = "unknown",
) -> dict[str, Any]:
    """The ``document["links"]`` object a converter records."""
    return {
        "node": {
            "id": source.node_id,
            "title": title,
            "state": state,
            "url": url,
            "updated_at": updated_at,
        },
        "keys": list(dict.fromkeys(key.node_id for key in keys)),
        "refs": [reference_to_dict(ref) for ref in refs],
        "truncated": list(truncated),
    }
