"""Local semantic Git evidence kept separate from the code collection."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import json
from pathlib import Path
from typing import Any


from indexed.core.v2.loaded import load_embed_model
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import Attribution, BlameRange, History, OpenOutcome
from indexed.utils import git_meta

BlameReader = Callable[
    [CheckoutContext, Path, dict[str, list[tuple[int, int]]], Attribution | None],
    Attribution,
]
_INDEX = "attribution.json"
_MATRIX = "attribution.npy"


class Index(Attribution):
    context: CheckoutContext
    model: str
    dimension: int
    policy: str
    coverage: dict[str, Any]


def _spans(directory: Path) -> dict[str, list[tuple[int, int]]]:
    from llama_index.core.storage.docstore import SimpleDocumentStore

    documents = SimpleDocumentStore.from_persist_path(
        str(directory / "storage/docstore.json")
    )
    spans: dict[str, list[tuple[int, int]]] = {}
    for node in documents.docs.values():
        meta = node.metadata
        start, end = meta.get("start_line"), meta.get("end_line")
        if type(start) is int and type(end) is int and 0 <= start <= end:
            spans.setdefault(meta["source_id"], []).append((start + 1, end + 1))
    return spans


def _text(row: BlameRange) -> str:
    return f"Author: {row.author}\nChange: {row.message}\n{row.excerpt}"


def _read(directory: Path) -> Index:
    return Index.model_validate_json((directory / _INDEX).read_bytes())


def _vectors(directory: Path, index: Index):
    import numpy as np

    vectors = np.load(directory / _MATRIX, allow_pickle=False)
    if (
        vectors.shape != (len(index.rows), index.dimension)
        or not np.isfinite(vectors).all()
    ):
        raise ValueError("Invalid provenance vectors")
    return vectors


def build(
    history: History, directory: Path, previous: Path | None, reader: BlameReader
) -> dict[str, Any]:
    import numpy as np

    manifest = directory / "manifest.json"
    config = json.loads(manifest.read_bytes())["engine"]["embedding"]
    if config["provider"] != "local":
        raise ValueError("Provenance needs a local model")
    model, dim = config["model"], config["dimension"]
    prior = None
    cache = {}
    if previous and (previous / _INDEX).is_file():
        try:
            old = _read(previous)
            if (old.model, old.dimension, old.policy) == (model, dim, history.policy):
                if (
                    old.context.head == history.context.head
                    and old.context.repository_id == history.context.repository_id
                    and old.context.worktree_id == history.context.worktree_id
                    and "shallow" not in old.omissions
                ):
                    prior = old
                cache = {
                    _text(row): vec
                    for row, vec in zip(old.rows, _vectors(previous, old), strict=True)
                }
        except (ValueError, OSError, EOFError):
            pass
    attribution = reader(history.context, manifest, _spans(directory), prior)
    rows = attribution.rows
    for row in rows:
        for field in ("author", "message", "excerpt"):
            setattr(row, field, git_meta.redact_email(getattr(row, field)))
    texts = [_text(row) for row in rows]
    missing = list(dict.fromkeys(t for t in texts if t not in cache))
    if missing:
        vectors = load_embed_model(model).get_text_embedding_batch(missing)
        cache.update(zip(missing, vectors, strict=True))
    matrix = np.asarray([cache[t] for t in texts], dtype=np.float32).reshape(
        (len(rows), dim)
    )
    if not np.isfinite(matrix).all():
        raise ValueError("Invalid attribution embedding")
    np.save(directory / _MATRIX, matrix, allow_pickle=False)
    coverage = dict(
        embedded=len(missing),
        reused=len(rows) - len(missing),
        ranges=len(rows),
        omissions=attribution.omissions,
        partial=bool(attribution.omissions),
        head=history.context.head,
    )
    snapshot = Index(
        context=history.context,
        model=model,
        dimension=dim,
        policy=history.policy,
        **attribution.model_dump(),
        coverage=coverage,
    )
    with (directory / _INDEX).open("x") as f:
        f.write(snapshot.model_dump_json())
    return coverage


def _handle(ctx: CheckoutContext, row: BlameRange) -> str:
    return (
        "blame:"
        + sha256(
            json.dumps(
                [
                    ctx.repository_id,
                    ctx.worktree_id,
                    ctx.collection_id,
                    ctx.generation,
                    row.model_dump(),
                ]
            ).encode()
        ).hexdigest()
    )


def search(history: History, directory: Path, query: str, limit: int) -> dict[str, Any]:
    import numpy as np

    try:
        index = _read(directory)
        if index.context != history.context or index.policy != history.policy:
            return dict(status="stale", results=[])
        if not index.rows:
            return dict(status="ok", coverage=index.coverage, results=[])
        vectors = _vectors(directory, index)
        q = np.asarray(load_embed_model(index.model).get_query_embedding(query))
        if q.shape != (index.dimension,) or not np.isfinite(q).all():
            raise ValueError("Invalid query embedding")
        scale = np.linalg.norm(vectors, axis=1) * np.linalg.norm(q)
        scores = np.divide(
            vectors @ q, scale, out=np.zeros(len(vectors)), where=scale > 0
        )
    except Exception:
        return dict(
            status="unavailable",
            results=[],
            coverage=dict(partial=True, omissions=["semantic_unavailable"]),
        )
    results = []
    for i in np.argsort(-scores, kind="stable")[:limit]:
        row = index.rows[i]
        results.append(
            dict(
                **row.model_dump(),
                kind="git_blame",
                generation=history.context.generation,
                score=float(scores[i]),
                handle=_handle(history.context, row),
            )
        )
    return dict(status="ok", coverage=index.coverage, results=results)


def open_range(history: History, directory: Path, handle: str) -> OpenOutcome:
    try:
        index = _read(directory)
    except (ValueError, OSError):
        return {"status": "unavailable"}
    ctx = history.context
    if index.context != ctx or index.policy != history.policy:
        return {"status": "stale"}
    for row in index.rows:
        if _handle(ctx, row) != handle:
            continue
        root = str(ctx.root)
        if not git_meta.is_ancestor(root, row.commit, ctx.head):
            return {"status": "stale"}
        blob = git_meta._run(
            root,
            "--no-replace-objects",
            "rev-parse",
            "--verify",
            f"{row.commit}:{row.old_path}",
        )
        if not blob or blob.strip() != row.blob:
            return {"status": "missing"}
        original = git_meta._run(
            root, "--no-replace-objects", "cat-file", "blob", row.blob
        )
        if original is None:
            return {"status": "missing"}
        source = ctx.root / row.new_path
        try:
            if source.resolve() != source or not source.is_relative_to(
                ctx.root / ctx.source_path
            ):
                return {"status": "stale"}
            content = source.read_bytes()
            stamp = index.fingerprints.get(row.new_path)
            if not stamp or sha256(content).hexdigest() != stamp[0]:
                return {"status": "stale"}
            current = (
                content.decode()
                .replace("\r\n", "\n")
                .split("\n")[row.start_line - 1 : row.end_line]
            )
        except (OSError, ValueError):
            return {"status": "missing"}
        lines = original.split("\n")[row.original_start - 1 : row.original_end]
        if lines != current or len(lines) != row.end_line - row.start_line + 1:
            return {"status": "stale"}
        return {
            "status": "ok",
            "diff": git_meta.redact_email("\n".join(lines)),
            "metadata": row.model_dump(),
            "commit": row.commit,
            "parent": row.parent,
        }
    return {"status": "stale"}
