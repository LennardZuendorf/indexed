"""Build and query the three-collection M2 scope through the product surfaces.

The issue collection is fed by recorded fixtures: the reader serves committed
GitHub REST issue JSON and the real ``GitHubDocumentConverter`` chunks it. The
wiki and code collections use the ordinary files connector. One
``indexed.core.engine.create`` call builds all three; one scoped ``search``
answers each case, and ``indexed.mcp.formatting.build_search_payload`` projects
the hits exactly as the CLI and MCP do.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence

from indexed.eval.mixed import (
    COLLECTIONS,
    SOURCE_OF_COLLECTION,
    SOURCE_TYPES,
    VARIANTS,
    GoldenSet,
    MixedCorpus,
    _require,
)


def _issue_document(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Recorded REST issue (+ comments) in the converter's input shape."""
    return {
        "id": f"acme/orbit#{raw['number']}",
        "url": raw["html_url"],
        "modifiedTime": raw["updated_at"],
        "title": raw["title"],
        "body": raw.get("body") or "",
        "state": str(raw["state"]).upper(),
        "labels": [label["name"] for label in raw.get("labels", [])],
        "author": (raw.get("user") or {}).get("login") or "unknown",
        "kind": "issue",
        "comments": [
            {
                "id": str(comment["id"]),
                "url": comment["html_url"],
                "author": (comment.get("user") or {}).get("login") or "unknown",
                "body": comment.get("body") or "",
            }
            for comment in raw.get("comments", [])
        ],
        "project_fields": {},
    }


class _FixtureReader:
    """Read recorded issue fixtures; never reaches GitHub."""

    def __init__(self, paths: Sequence[Path]) -> None:
        self._paths = list(paths)

    def get_number_of_documents(self) -> int:
        return len(self._paths)

    def read_all_documents(self) -> Iterator[Dict[str, Any]]:
        for path in self._paths:
            yield _issue_document(json.loads(path.read_text(encoding="utf-8")))

    def get_reader_details(self) -> Dict[str, Any]:
        return {"type": "github", "fixture": "recorded"}


class _FixtureConnector:
    """The connector seam: recorded reader, real GitHub converter."""

    def __init__(self, corpus_dir: Path) -> None:
        from indexed.connectors.github.github_document_converter import (
            GitHubDocumentConverter,
        )

        self.reader = _FixtureReader(sorted((corpus_dir / "issues").glob("*.json")))
        self.converter = GitHubDocumentConverter()


class _Factory:
    """Map a source collection to its connector (fixture or files)."""

    def __init__(self, corpus_dir: Path) -> None:
        self.corpus_dir = corpus_dir

    def __call__(self, config: Any) -> Any:
        if config.name == COLLECTIONS["issues"]:
            return _FixtureConnector(self.corpus_dir)
        from indexed.connectors.files.connector import FileSystemConnector

        source = SOURCE_OF_COLLECTION[config.name]
        pattern = "*.md" if source == "wiki" else "*.py"
        return FileSystemConnector(
            path=str(self.corpus_dir / source), include_patterns=[pattern]
        )


def _best_relevance(document: Dict[str, Any]) -> float:
    """A document's best hit relevance; the floor judges the document by it."""
    return max(
        (float(hit.get("relevance", 0.0)) for hit in document.get("hits") or []),
        default=0.0,
    )


class MixedScope:
    """One built three-collection scope, queried through the product engine."""

    collections = tuple(COLLECTIONS[source] for source in SOURCE_TYPES)

    def __init__(self, collections_path: Path, *, floor: float) -> None:
        self.collections_path = Path(collections_path)
        self.floor = float(floor)
        self.retrieval_errors: List[str] = []

    @classmethod
    def build(
        cls,
        corpus_dir: Path,
        collections_path: Path,
        *,
        corpus: MixedCorpus,
        golden: GoldenSet,
    ) -> "MixedScope":
        """Create the three collections from the pinned corpus."""
        from indexed.core import engine
        from indexed.eval.runner import RunConfig
        from indexed.eval.runtime_config import evaluation_config
        from indexed.protocols.models import SourceConfig

        _require(
            corpus.corpus_id == golden.corpus_id,
            f"corpus {corpus.corpus_id!r} does not match golden set {golden.corpus_id!r}",
        )
        corpus_dir = Path(corpus_dir)
        collections_path = Path(collections_path)
        collections_path.mkdir(parents=True, exist_ok=True)
        configs = [
            SourceConfig(
                name=COLLECTIONS["issues"],
                type="github",
                base_url_or_path=str(corpus_dir / "issues"),
            ),
            SourceConfig(
                name=COLLECTIONS["wiki"],
                type="localFiles",
                base_url_or_path=str(corpus_dir / "wiki"),
            ),
            SourceConfig(
                name=COLLECTIONS["code"],
                type="localFiles",
                base_url_or_path=str(corpus_dir / "code"),
            ),
        ]
        with evaluation_config(RunConfig(top_k=golden.k)):
            engine.create(
                configs,
                engine="2",
                use_cache=False,
                collections_path=str(collections_path),
                connector_factory=_Factory(corpus_dir),
            )
        return cls(collections_path, floor=golden.abstention_floor)

    def raw(
        self,
        query: str,
        *,
        variant: str = "dense",
        collections: Sequence[str] | None = None,
    ) -> Dict[str, Any]:
        """The engine's per-collection result dict for one scoped query.

        ``variant`` selects the rank order the engine is asked for, so the four
        variants differ only in the switch they pass — never in a per-source
        path. ``collections`` narrows the request to a subset of the scope (the
        default is the whole three-source scope).
        """
        from indexed.core import engine
        from indexed.eval.mixed import VARIANT_RANKING
        from indexed.protocols.models import SourceConfig

        _require(variant in VARIANTS, f"unknown variant {variant!r}")
        mode, rerank = VARIANT_RANKING[variant]
        names = list(collections) if collections is not None else list(self.collections)
        for name in names:
            _require(name in self.collections, f"{name!r} is not in this scope")
        configs = [
            SourceConfig(name=name, type="localFiles", base_url_or_path="")
            for name in names
        ]
        return engine.search(
            query,
            configs=configs,
            max_docs=10,
            include_matched_chunks=True,
            collections_path=str(self.collections_path),
            rerank=rerank,
            ranking=mode,
            presentation_floor=self.floor,
        )

    def observe(
        self,
        query: str,
        *,
        variant: str = "dense",
        source: str | None = None,
        apply_floor: bool = True,
        collections: Sequence[str] | None = None,
    ) -> tuple[Dict[str, Any], List[str]]:
        """One search: the projected payload for ``source`` plus the full top list.

        The full list is the cross-source order a user sees (collection names,
        best first) — the input to the source-share measurement. Returning both
        from ONE search keeps the attribution matrix free of a second query.
        """
        from indexed.mcp.formatting import build_search_payload

        _require(source is None or source in SOURCE_TYPES, f"unknown source {source!r}")
        names = list(collections) if collections is not None else list(self.collections)
        raw = self.raw(query, variant=variant, collections=names)
        errors = [
            f"{name}: {entry['error']}"
            for name, entry in raw.items()
            if isinstance(entry, dict) and entry.get("error")
        ]
        self.retrieval_errors = errors
        payload = build_search_payload(
            raw,
            query,
            sources=[{"collection": name, "status": "ok"} for name in names],
        )
        full_documents = list(payload["documents"])
        documents = full_documents
        abstained = False
        if source is not None:
            documents = [
                document
                for document in documents
                if document["collection"] == COLLECTIONS[source]
            ]
            if apply_floor:
                kept = [
                    document
                    for document in documents
                    if _best_relevance(document) >= self.floor
                ]
                # Non-empty but nothing clears the floor is an abstention; an
                # empty candidate list is "nothing matched", a different answer.
                abstained = bool(documents) and not kept
                documents = kept
        payload["documents"] = documents
        payload["abstained"] = abstained
        return payload, [document["collection"] for document in full_documents]

    def payload(
        self,
        query: str,
        *,
        variant: str = "dense",
        source: str | None = None,
        apply_floor: bool = True,
        collections: Sequence[str] | None = None,
    ) -> Dict[str, Any]:
        """The projected scoped result list for one case (see :meth:`observe`)."""
        payload, _ = self.observe(
            query,
            variant=variant,
            source=source,
            apply_floor=apply_floor,
            collections=collections,
        )
        return payload
