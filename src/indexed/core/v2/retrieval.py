"""v2 SEARCH path — retriever-only, cosine scores (core-v2/2c).

Each target v2 collection comes from ``loaded.py`` (cached for the process,
store dispatched from its manifest), and the query is embedded once per search
with an EXPLICIT embed model — NEVER ``as_query_engine()`` and NEVER touching
``Settings``, so the retrieval path never resolves an LLM (proven by a
Settings-guard test). Each retrieved ``NodeWithScore.score`` is a cosine
similarity (higher-is-better); results are mapped into the EXACT v1 result-dict
shape so the existing CLI/MCP formatters work unchanged.

Per-collection failures are captured as ``{"error": ...}`` entries (never
raised), exactly like v1's ``SearchService``. LlamaIndex imports are
function-local (CLI startup <1s).

``include_full_text``/``include_all_chunks`` match v1's result shape (R4 parity):
v2 has no on-disk ``documents/<id>.json``, so both are reconstructed from the
docstore nodes of each matched document (grouped by ``source_id``, ordered by
``chunk_number``) — ``text`` = the chunk contents concatenated, ``allChunks`` =
every chunk of the matched document (not only the matched ones), each in v1's
``{"indexedData": ...}`` shape.
"""

from __future__ import annotations

import contextlib
import math
import sys
import time
from dataclasses import dataclass, field
from threading import Lock
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from loguru import logger

from indexed.core.source_metadata import source_metadata
from indexed.core.v2._common import (
    collections_base,
    discover_v2_collections,
    resolve_ranking_config,
    resolve_rerank_config,
    resolve_search_config,
)
from indexed.core.v2.search_policy import (
    exact_candidates,
    rerank_shortlist,
    select_passages,
    source_id,
)
from indexed.protocols.results import EvidenceMode, RankingStage
from indexed.utils import git_meta
from indexed.utils.relevance import unified_relevance

_RERANK_OUTPUT_LOCK = Lock()

if TYPE_CHECKING:
    from llama_index.core.schema import NodeWithScore

    from indexed.core.v2.config_models import CoreV2RerankConfig
    from indexed.core.v2.loaded import LoadedCollection
    from indexed.core.v2.manifest import V2EmbeddingInfo, V2Manifest
    from indexed.protocols import SourceConfig

# Upper bound on retrieved chunks so doc-grouping isn't starved by one dominant
# document filling the top-k (v1 bug A5). Brute-force cosine at <100k chunks is
# cheap, so a larger fetch just bounds the worst case.
_OVERFETCH_CEILING = 10_000

# Readers whose ``source_id`` is a path under ``basePath`` — the only ones a git
# pathspec can be derived for (both spellings exist in the wild).
_FILES_READER_TYPES = frozenset({"localFiles", "files"})

# Why a requested ``changed_since`` filter was not applied. A skipped filter is
# NEVER silent: the collection's result carries these in ``gitFilter`` so the
# CLI and MCP surfaces can say "these rows are unfiltered" (#279 review).
_FILTER_NOT_FILES = "not-a-files-collection"
_FILTER_NO_REPO = "no-git-repository"
_FILTER_UNKNOWN_REF = "unknown-ref"
_FILTER_DETACHED = "built-by-another-repository"

# Reported as ``scoreKind`` when the git-signal re-rank has blended the raw
# cosine score into a ranked one (#144) — mirrors ``RERANK_SCORE_KIND``: once the
# score is no longer a pure cosine, the manifest's kind no longer describes it.
GIT_RERANK_SCORE_KIND = "git-rerank"

#: The rank orders a search may be asked for by name (#205). ``dense`` is the
#: cosine order; ``hybrid`` fuses it with a BM25 lexical list over the scope.
_RANKING_MODES = frozenset({"dense", "hybrid"})

# Candidates scored per collection. Git facts cost one blame + one rev-list per
# distinct document, so the window bounds subprocess work on a broad candidate
# set (``fetch_k`` can reach ``_OVERFETCH_CEILING``); candidates beyond it keep
# their cosine score and their relative order behind the scored ones.
_GIT_RERANK_WINDOW = 50

_SECONDS_PER_DAY = 86_400.0


@dataclass(frozen=True)
class GitRerankOptions:
    """Weights for the opt-in git-signal re-rank (#144), from ``[core.v2.search]``.

    Query-time only: every input is derived from git on each search, so nothing
    is persisted and a re-index is never required. The score blend is
    ``cosine + recency_weight*recency + churn_weight*churn + author_weight*author``
    with each signal in ``[0, 1]``; a signal git cannot answer contributes
    NOTHING (no fabricated value), and a chunk with no answerable signal at all
    keeps its cosine score untouched.
    """

    recency_weight: float = 0.10
    churn_weight: float = 0.05
    # A name/email substring; ``None`` (the default) disables ownership entirely.
    author: Optional[str] = None
    author_weight: float = 0.05
    # Half-life of the recency decay: a line touched this long ago scores 0.5.
    half_life_days: float = 30.0
    # Churn window and the commit count that saturates the churn signal.
    churn_window_days: int = 90
    churn_cap: int = 20


@dataclass
class _GitContext:
    """One collection's repo, resolved once per search (never cached globally)."""

    repo: str
    base_path: str
    # The manifest's UTC ``updatedTime`` — the zone-free yardstick a LEGACY
    # offset-less node timestamp is judged against (git_meta.snapshot_is_current).
    indexed_at: Optional[str] = None
    commits: Dict[str, Optional[Dict[str, str]]] = field(default_factory=dict)
    dirty_paths: Optional[FrozenSet[str]] = None
    dirty_checked: bool = False
    # Per-path blame, memoized for the same reason as ``commits``: a multi-chunk
    # document pays ONE ``git blame``, not one per matched chunk.
    blames: Dict[str, Optional[List[Optional[Dict[str, Any]]]]] = field(
        default_factory=dict
    )
    # Churn input, memoized per path for the same reason: one ``rev-list`` per
    # candidate document, never one per chunk.
    churn: Dict[str, Optional[int]] = field(default_factory=dict)

    def relative(self, source_id: str) -> str:
        return git_meta.repo_relative(self.repo, self.base_path, source_id)

    def is_changed(self, node: Any, changed: FrozenSet[str]) -> bool:
        source_id = (node.metadata or {}).get("source_id")
        return source_id is not None and self.relative(str(source_id)) in changed

    def last_commit(self, source_id: str) -> Optional[Dict[str, str]]:
        """Memoized per (repo, path): at most one ``git log`` per admitted doc."""
        if source_id not in self.commits:
            self.commits[source_id] = git_meta.last_commit(
                self.repo, self.relative(source_id)
            )
        return self.commits[source_id]

    def provenance(self, node: Any) -> Optional[Dict[str, str]]:
        """``git`` for ``node``, or ``None`` when its indexed snapshot is stale.

        ``git log`` answers for the file as it is NOW, so attaching it to text
        from an older index would credit a commit that never contained that
        text (#279 review, finding 2). The guard is a pure stat comparison.
        """
        meta = node.metadata or {}
        source_id = meta.get("source_id")
        if source_id is None or not git_meta.snapshot_is_current(
            self.base_path,
            str(source_id),
            meta.get("modified_time"),
            self.indexed_at,
        ):
            return None
        if not self.dirty_checked:
            self.dirty_paths = git_meta.changed_paths(self.repo, "HEAD")
            self.dirty_checked = True
        if (
            self.dirty_paths is None
            or self.relative(str(source_id)) in self.dirty_paths
        ):
            return None
        return self.last_commit(str(source_id))

    def blame_lines(self, source_id: str) -> Optional[List[Optional[Dict[str, Any]]]]:
        """Memoized per (repo, path): at most one ``git blame`` per admitted doc."""
        if source_id not in self.blames:
            self.blames[source_id] = git_meta.blame_lines(
                self.repo, self.relative(source_id)
            )
        return self.blames[source_id]

    def commits_since(self, source_id: str, since_epoch: int) -> Optional[int]:
        """Memoized per (repo, path): one ``rev-list --count`` per candidate doc."""
        if source_id not in self.churn:
            self.churn[source_id] = git_meta.recent_commit_count(
                self.repo, self.relative(source_id), since_epoch
            )
        return self.churn[source_id]


def _git_context(manifest: "V2Manifest") -> Optional[_GitContext]:
    """Git context for a files collection, or ``None`` when it can't be resolved.

    A non-files reader, a missing ``basePath`` or a non-repo all resolve to
    ``None``: both query-time git options are files-collections-only by design.
    """
    if manifest.reader.type not in _FILES_READER_TYPES:
        return None
    base_path = (manifest.reader.model_extra or {}).get("basePath")
    if not isinstance(base_path, str) or not base_path:
        return None
    repo = git_meta.repo_toplevel(base_path)
    if repo is None:
        return None
    return _GitContext(repo=repo, base_path=base_path, indexed_at=manifest.updated_time)


def search(
    query: str,
    configs: Optional[List["SourceConfig"]] = None,
    max_chunks: Optional[int] = None,
    max_docs: Optional[int] = None,
    score_threshold: Optional[float] = None,
    include_full_text: bool = False,
    include_all_chunks: bool = False,
    include_matched_chunks: bool = False,
    collections_path: Optional[str] = None,
    rerank: Optional[bool] = None,
    prerank: Optional[bool] = None,
    min_relevance: float | None = None,
    evidence_mode: EvidenceMode | None = None,
    ranking: Optional[str] = None,
    changed_since: Optional[str] = None,
    git_provenance: Optional[bool] = None,
    git_line_blame: Optional[bool] = None,
    git_rerank: Optional[GitRerankOptions] = None,
    generation_bases: Mapping[str, Path] | None = None,
    detached: frozenset[str] = frozenset(),
) -> Dict[str, Any]:
    """Search v2 collections; return ``{collection: per-collection-result}``.

    ``configs=None`` discovers all on-disk v2 collections. Matches v1's
    ``search`` signature/defaults so the facade can route to it unchanged.
    ``rerank``, when not ``None``, overrides ``[core.v2.rerank] enabled`` for
    this call only (CLI ``--rerank``/``--no-rerank``, R2) without touching the
    stored config. ``changed_since`` keeps only nodes whose file changed since
    that git ref (uncommitted work included); ``git_provenance`` attaches the
    last-touching commit per result document, but only while the indexed
    snapshot still matches the file on disk. Both apply to files collections
    only and are no-ops when git can't answer (issues #60/#144/#146).
    ``git_line_blame`` attributes chunks with recorded line spans.
    ``detached`` names collections whose source tree git must not be asked about.
    ``git_rerank`` blends bounded Git signals into candidate scores.
    ``ranking`` names the cross-source rank order for this call only — ``dense``
    (cosine only) or ``hybrid`` (dense + BM25 fused) — overriding
    ``[core.v2.ranking] mode`` without touching the stored config.
    """
    settings = resolve_search_config()
    if max_docs is None:
        max_docs = settings.max_docs
    if max_chunks is None:
        max_chunks = max_docs * 3

    base = collections_base(collections_path)
    if configs is None:
        names = discover_v2_collections(base)
    else:
        names = [cfg.name for cfg in configs]

    # Resolve the (opt-in) rerank config ONCE per search — same for every
    # collection. Disabled by default: no CrossEncoder is imported or loaded
    # unless ``[core.v2.rerank] enabled=true`` (R10, zero cost when off).
    rerank_cfg = resolve_rerank_config()
    if rerank is not None:
        # Per-call override (immutable update — never mutates the shared,
        # possibly-cached config instance).
        rerank_cfg = rerank_cfg.model_copy(update={"enabled": rerank})

    options = _SearchOptions(
        max_docs=max_docs,
        max_chunks=max_chunks,
        score_threshold=score_threshold,
        include_matched_chunks=include_matched_chunks,
        include_full_text=include_full_text,
        include_all_chunks=include_all_chunks,
        query_vectors=_QueryVectors(query),
        rerank_cfg=rerank_cfg,
        changed_since=changed_since,
        git_provenance=git_provenance,
        git_line_blame=git_line_blame,
        git_rerank=git_rerank,
        generation_bases=generation_bases or {},
        detached=detached,
        prerank=settings.prerank if prerank is None else prerank,
        min_relevance=settings.min_relevance
        if min_relevance is None
        else min_relevance,
        evidence_mode=settings.evidence_mode
        if evidence_mode is None
        else evidence_mode,
    )

    mode = resolve_ranking_config().mode
    if ranking is not None:
        if ranking not in _RANKING_MODES:
            raise ValueError(
                f"unknown ranking {ranking!r}; expected one of "
                f"{', '.join(sorted(_RANKING_MODES))}"
            )
        mode = ranking
    return search_resolved(base, names, query, mode, options)


def search_resolved(
    base: Path, names: List[str], query: str, mode: str, options: _SearchOptions
) -> Dict[str, Any]:
    """Run an explicit scope with all policy resolved by the caller."""
    from indexed.core.v2.loaded import retain

    # The scope this call is about to walk is the cache's working set: protecting it
    # before the first read is what keeps a scope that fits in memory from being
    # evicted collection by collection, one full reload per query.
    retain(options.generation_bases.get(name, base) / name for name in names)
    return _search_pool(base, names, query, mode, options)


class _QueryVectors:
    """The query embedded once per model, however many collections share it."""

    def __init__(self, query: str, *, encoder: Any = None) -> None:
        self._query = query
        self._encoder = encoder
        self._vectors: Dict[str, List[float]] = {}

    def of(self, info: "V2EmbeddingInfo") -> List[float]:
        from indexed.core.v2 import egress

        model_name = info.model
        # Checked on every search: a long-lived server must follow the config.
        config = None if info.provider == "local" else egress.authorize_embedding(info)
        key = f"{info.provider}\0{info.base_url}\0{model_name}"
        if key not in self._vectors:
            from indexed.core.v2.loaded import load_embed_model

            if self._encoder is None:
                embed_model = load_embed_model(model_name, config)
            else:
                from indexed.core.model_cache import _model_repo_id

                if _model_repo_id(model_name) != self._encoder.model_name:
                    raise ValueError("Collection model changed during search")
                embed_model = self._encoder
            self._vectors[key] = embed_model.get_query_embedding(self._query)
        egress.check_dimension(len(self._vectors[key]), info)
        return self._vectors[key]


def _apply_rerank(
    nodes_with_scores: List["NodeWithScore"],
    query: str,
    rerank_cfg: "CoreV2RerankConfig",
) -> List["NodeWithScore"]:
    """Rerank retrieved nodes with a cross-encoder, keeping ``top_n`` (R10).

    Imports are FUNCTION-LOCAL and reached ONLY when rerank is enabled, so a
    disabled search never imports ``SentenceTransformerRerank`` or the
    ``CrossEncoder`` it loads (zero cost, proven by a lazy-import probe). The
    postprocessor is passed the query and nodes EXPLICITLY — ``Settings`` is
    never touched (retriever-only contract). Construction and inference are
    wrapped so a raw HF-Hub/transformers stdout write (issue #186) can't
    corrupt ``--simple-output`` JSON — it lands on stderr instead.
    """
    from llama_index.core.postprocessor import SentenceTransformerRerank

    with _RERANK_OUTPUT_LOCK, contextlib.redirect_stdout(sys.stderr):
        reranker = SentenceTransformerRerank(
            model=rerank_cfg.model, top_n=rerank_cfg.top_n, trust_remote_code=False
        )
        reranked = reranker.postprocess_nodes(nodes_with_scores, query_str=query)
        # The postprocessor assigns every score before it truncates its return.
        if any(
            node.score is None or not math.isfinite(node.score)
            for node in nodes_with_scores
        ):
            return []
        return reranked


def _recency_score(
    touch: Dict[str, Any], now_epoch: float, half_life_days: float
) -> float:
    """Exponential decay on the chunk's newest touch: 1.0 now, 0.5 in one half-life.

    A working-tree line is the freshest possible touch (1.0) and has no epoch.
    A missing/zero epoch scores 0.0 — an old commit is a real answer, but an
    unknown one must not look fresh.
    """
    if touch.get("uncommitted"):
        return 1.0
    epoch = touch.get("epoch")
    if not isinstance(epoch, int) or epoch <= 0 or half_life_days <= 0:
        return 0.0
    age_days = max(0.0, (now_epoch - epoch) / _SECONDS_PER_DAY)
    return 0.5 ** (age_days / half_life_days)


def _author_matches(touch: Dict[str, Any], author: str) -> bool:
    """True when the touching commit's author name or email contains ``author``."""
    wanted = author.strip().lower()
    if not wanted:
        return False
    return (
        wanted in str(touch.get("author", "")).lower()
        or wanted in str(touch.get("email", "")).lower()
    )


def _signal_boost(
    git_ctx: _GitContext,
    source_id: str,
    meta: Dict[str, Any],
    options: GitRerankOptions,
    now_epoch: float,
) -> Optional[float]:
    """The additive git boost for one candidate chunk, or ``None`` if unknowable.

    Recency and ownership come from the chunk's line span (falling back to the
    document's newest line when the chunk recorded no span); churn is the
    document's commit count inside the churn window, which is the chunk's own
    history too — a chunk cannot outlive the file it lives in. Each signal
    contributes only when git ANSWERED it; ``None`` means no signal at all, so
    the caller leaves the cosine score exactly as it was.
    """
    since = int(now_epoch - options.churn_window_days * _SECONDS_PER_DAY)
    touch = git_meta.newest_touch(
        git_ctx.blame_lines(source_id), meta.get("start_line"), meta.get("end_line")
    )
    churn_count = git_ctx.commits_since(source_id, since)
    if touch is None and churn_count is None:
        return None

    boost = 0.0
    if touch is not None:
        boost += options.recency_weight * _recency_score(
            touch, now_epoch, options.half_life_days
        )
        if options.author and _author_matches(touch, options.author):
            boost += options.author_weight
    if churn_count is not None:
        cap = max(options.churn_cap, 1)
        boost += options.churn_weight * min(churn_count / cap, 1.0)
    return boost


def _apply_git_rerank(
    nodes_with_scores: List["NodeWithScore"],
    git_ctx: "_GitContext",
    options: GitRerankOptions,
    now_epoch: Optional[float] = None,
) -> tuple[List["NodeWithScore"], int]:
    """Blend git signals into the candidate scores, then reorder (#144).

    Runs AFTER retrieval and BEFORE document grouping/output — and BEFORE the
    cross-encoder when that is enabled, so the cross-encoder keeps ownership of
    the final score and the git blend only decides which candidates reach its
    ``top_n``. Git facts feed SCORING only — never the embedding, never the
    vector store, nothing persisted. Only the first ``_GIT_RERANK_WINDOW``
    candidates are scored (the cost bound), and the sort is stable, so equal
    blends keep their retrieval order. Returns ``(ordered_nodes, scored)`` where
    ``scored`` counts the candidates that got a real git answer.
    """
    now = time.time() if now_epoch is None else now_epoch
    window = nodes_with_scores[:_GIT_RERANK_WINDOW]
    tail = nodes_with_scores[_GIT_RERANK_WINDOW:]
    rescored: List["NodeWithScore"] = []
    scored = 0
    for nws in window:
        meta = nws.node.metadata or {}
        source_id = meta.get("source_id")
        boost = (
            _signal_boost(git_ctx, str(source_id), meta, options, now)
            if source_id is not None
            else None
        )
        if boost is None:
            rescored.append(nws)
            continue
        scored += 1
        base = float(nws.score) if nws.score is not None else 0.0
        rescored.append(nws.model_copy(update={"score": base + boost}))
    rescored.sort(key=lambda nws: float(nws.score or 0.0), reverse=True)
    return rescored + tail, scored


@dataclass
class _Prepared:
    """One collection's loaded index plus its dense candidate list.

    The split out of ``_search_one`` exists so hybrid ranking can fuse the
    candidates of EVERY collection in the scope before any list is truncated or
    grouped (#205): one cross-source order needs one pool. Dense retrieval,
    thresholding, the git filter and the git re-rank all happen here, on the
    cosine scale, so both ranking modes gather candidates through one path.
    """

    name: str
    manifest: Any
    collection: "LoadedCollection"
    nodes: List["NodeWithScore"]
    git_ctx: Optional[_GitContext]
    git_filter: Optional[Dict[str, Any]]
    git_rerank_status: Optional[Dict[str, Any]]
    index_size: int | None = None


@dataclass(frozen=True)
class _SearchOptions:
    """Everything one search() call carries, so both ranking paths share it."""

    max_docs: int
    max_chunks: int
    score_threshold: Optional[float]
    include_matched_chunks: bool
    include_full_text: bool
    include_all_chunks: bool
    query_vectors: _QueryVectors
    rerank_cfg: "CoreV2RerankConfig"
    changed_since: Optional[str]
    git_provenance: Optional[bool]
    git_line_blame: Optional[bool]
    git_rerank: Optional[GitRerankOptions]
    generation_bases: Mapping[str, Path] = field(default_factory=dict)
    detached: frozenset[str] = frozenset()
    prerank: bool = False
    min_relevance: float = 0.0
    evidence_mode: EvidenceMode = "lead"


def _prepare(
    base: Path,
    name: str,
    query: str,
    *,
    max_chunks: int,
    score_threshold: Optional[float],
    query_vectors: _QueryVectors,
    changed_since: Optional[str],
    git_provenance: Optional[bool],
    git_line_blame: Optional[bool],
    git_rerank: Optional[GitRerankOptions],
    detached: bool = False,
) -> _Prepared:
    from llama_index.core.schema import NodeWithScore

    from indexed.core.v2.loaded import load_collection

    collection_dir = base / name
    loaded = load_collection(collection_dir)
    manifest = loaded.manifest
    index_size = len(loaded.node_ids)
    nodes_with_scores: List["NodeWithScore"] = []
    if index_size:
        query_vector = query_vectors.of(manifest.engine.embedding)
        fetch_k = max(max_chunks, min(len(loaded.docs), _OVERFETCH_CEILING), 1)
        nodes_with_scores = [
            NodeWithScore(node=loaded.docs[node_id], score=score)
            for node_id, score in loaded.nearest(query_vector, fetch_k)
        ]

    if score_threshold is not None and score_threshold != 0.0:
        # Threshold is a COSINE cutoff (the retriever's score kind), so it is
        # applied to the vector-similarity scores BEFORE any rerank replaces
        # them with cross-encoder scores.
        nodes_with_scores = [
            nws
            for nws in nodes_with_scores
            if (nws.score if nws.score is not None else 0.0) >= score_threshold
        ]

    # Query-time git awareness: ONE repo resolution per collection shared by all
    # four options, and a git problem skips the feature rather than emptying
    # results — but the skip is REPORTED in ``gitFilter``/``gitRerank``, never a
    # silent unfiltered or unranked set.
    git_ctx = None
    if not detached and (
        changed_since is not None
        or git_provenance
        or git_line_blame
        or git_rerank is not None
    ):
        from indexed.core.collection_guard import MIGRATION_FIELD, assert_live_scope
        from indexed.core.errors import CoreV2Error

        try:
            if MIGRATION_FIELD in (manifest.model_extra or {}):
                assert_live_scope(collection_dir)
            git_ctx = _git_context(manifest)
        except CoreV2Error as exc:
            logger.debug(str(exc))

    git_filter: Optional[Dict[str, Any]] = None
    if changed_since is not None:
        if manifest.reader.type not in _FILES_READER_TYPES:
            git_filter = _filter_not_applied(name, changed_since, _FILTER_NOT_FILES)
        elif detached:
            git_filter = _filter_not_applied(name, changed_since, _FILTER_DETACHED)
        elif git_ctx is None:
            git_filter = _filter_not_applied(name, changed_since, _FILTER_NO_REPO)
        else:
            changed = git_meta.changed_paths(git_ctx.repo, changed_since)
            if changed is None:
                git_filter = _filter_not_applied(
                    name, changed_since, _FILTER_UNKNOWN_REF
                )
            else:
                # Filter before reranking so top_n contains only eligible candidates.
                nodes_with_scores = [
                    nws
                    for nws in nodes_with_scores
                    if git_ctx.is_changed(nws.node, changed)
                ]
                git_filter = {"ref": changed_since, "applied": True}

    # Git-signal re-rank (#144): after retrieval/threshold (cosine space) and
    # before grouping, so the ORDER the groupers see is the ranked one. It runs
    # BEFORE the cross-encoder when that is enabled, so the cross-encoder still
    # owns the final score: the git pass only decides which candidates reach
    # its ``top_n`` (it cannot, and does not, survive as a blended score there).
    git_rerank_status: Optional[Dict[str, Any]] = None
    if git_rerank is not None:
        if manifest.reader.type not in _FILES_READER_TYPES:
            git_rerank_status = _rerank_not_applied(name, _FILTER_NOT_FILES)
        elif detached:
            git_rerank_status = _rerank_not_applied(name, _FILTER_DETACHED)
        elif git_ctx is None:
            git_rerank_status = _rerank_not_applied(name, _FILTER_NO_REPO)
        else:
            nodes_with_scores, scored = _apply_git_rerank(
                nodes_with_scores, git_ctx, git_rerank
            )
            git_rerank_status = {"applied": True, "scored": scored}

    return _Prepared(
        name=name,
        manifest=manifest,
        collection=loaded,
        nodes=nodes_with_scores,
        git_ctx=git_ctx,
        git_filter=git_filter,
        git_rerank_status=git_rerank_status,
        index_size=index_size,
    )


def _base_score_kind(prepared: _Prepared, override: str | None) -> str:
    if prepared.git_rerank_status and prepared.git_rerank_status.get("scored"):
        return GIT_RERANK_SCORE_KIND
    return override or prepared.manifest.engine.score_kind


def _finish(
    prepared: _Prepared,
    nodes: List["NodeWithScore"],
    query: str,
    *,
    max_docs: int,
    max_chunks: int,
    include_matched_chunks: bool,
    include_full_text: bool,
    include_all_chunks: bool,
    neural_applied: bool = False,
    promoted: frozenset[str] = frozenset(),
    ranking_stages: Optional[Dict[str, RankingStage]] = None,
    evidence_mode: EvidenceMode = "lead",
    min_relevance: float = 0.0,
    git_provenance: bool = False,
    git_line_blame: bool = False,
    score_kind_override: Optional[str] = None,
    ranking_status: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Rerank (opt-in), group and describe ONE collection's ranked candidates."""
    from indexed.core.v2.manifest import RERANK_SCORE_KIND

    # Neural, git and hybrid ranking can replace the manifest's score scale.
    score_kind = (
        RERANK_SCORE_KIND
        if neural_applied
        else _base_score_kind(prepared, score_kind_override)
    )
    # Full-text/all-chunks reconstruction needs every chunk of a matched doc,
    # not just the retrieved ones — grouped from the docstore by source_id
    # (only built when requested, so the common path pays nothing).
    docs_by_source = (
        _docs_by_source(prepared.collection.docs)
        if (include_full_text or include_all_chunks or evidence_mode == "targeted")
        else None
    )

    results = _group_by_document(
        nodes,
        max_docs=max_docs,
        max_chunks=max_chunks,
        include_matched_chunks=include_matched_chunks,
        include_full_text=include_full_text,
        include_all_chunks=include_all_chunks,
        docs_by_source=docs_by_source,
        git_context=prepared.git_ctx if git_provenance else None,
        line_git_context=prepared.git_ctx if git_line_blame else None,
    )
    for document in results:
        if document["id"] in promoted and not neural_applied:
            document["exactMatch"] = True
        if evidence_mode != "targeted" or docs_by_source is None:
            continue
        # Keep raw matches for the shared floor's suppression accounting.
        anchors = [
            chunk
            for chunk in document["matchedChunks"]
            if min_relevance <= 0
            or unified_relevance(chunk["score"], score_kind) >= min_relevance
        ]
        if anchors and (
            passages := select_passages(
                query,
                {**document, "matchedChunks": anchors},
                docs_by_source.get(document["id"], []),
            )
        ):
            document["supportingPassages"] = passages
    rerank_status = prepared.git_rerank_status
    manifest = prepared.manifest
    out: Dict[str, Any] = {
        "collectionName": prepared.name,
        "indexerName": manifest.engine.embedding.model,
        "scoreKind": score_kind,
        "refreshedAt": manifest.updated_time,
        # The reader type is the only true per-hit source discriminator there
        # is (issue #108/#109); absent when the manifest does not carry one.
        **({"sourceType": manifest.reader.type} if manifest.reader.type else {}),
        # The reader's base URL, already projected through the shared allowlist:
        # a relative document URL is resolved against it for every surface
        # (#109). Absent when the reader records no http(s) base.
        **({"sourceUrl": source} if (source := _reader_source_url(manifest)) else {}),
        "results": results,
    }
    if prepared.index_size == 0:
        out["indexSize"] = 0
    if prepared.git_filter is not None:
        # Present only when ``changed_since`` was requested: the caller can then
        # tell a filtered result set from a skipped filter instead of guessing.
        out["gitFilter"] = prepared.git_filter
    if rerank_status is not None:
        out["gitRerank"] = rerank_status
    if ranking_status is not None:
        # Present only when a ranking mode was asked for by name: a caller can
        # then tell a fused order from a silently cosine-ordered one.
        out["ranking"] = ranking_status
    if ranking_stages is not None:
        out["rankingStages"] = ranking_stages
    return out


def _fusion_depth(scope_size: int) -> int:
    """How deep the two ranked lists are fused: the whole scope.

    The pool must not be a function of the *output* caps. ``--limit k`` sets
    ``max_chunks = k * 3`` (cli/knowledge/commands/search.py), and while the
    pool was ``max_chunks × collections`` a deeper answer admitted more rivals
    into the RRF lists — which moved a candidate's fused relevance and, with
    it, whether it cleared the abstention floor. That made ``abstained`` a
    property of (query, scope, limit) instead of (query, scope): the same
    question abstains at ``--limit 3`` and answers at ``--limit 4``.

    BM25 already scores every chunk of the scope before ranking, so fusing all
    of them costs the same BM25 work plus one RRF entry per candidate. The
    output caps still truncate the fused list afterwards (the per-collection
    ``max_chunks`` slice); they decide what is shown, never what a hit scores.

    Exact pre-ranking and neural reranking see the pool before output limits.
    """
    return max(scope_size, 1)


def _fuse_candidates(
    prepared: Sequence[_Prepared],
    query: str,
    *,
    max_chunks: int | None,
    allow_lexical_only: bool,
) -> Dict[str, List["NodeWithScore"]]:
    """Fuse the dense and BM25 lists of the WHOLE scope into one order (#205).

    Nothing here looks at a source type: the pool is every collection's chunks,
    the two rankings are global, and the same signals score every hit — cosine
    (absolute), the reciprocal-rank agreement of the two retrievers (bounded
    re-order), what the question names verbatim, and how many of its rare words
    the chunk uses (``evidence.py``). That is what makes the result one
    cross-source order rather than three orders that happen to be concatenated.

    The pool is the whole scope whatever the caller asked to *see*: scoring
    every candidate against the same two lists is what makes a hit's relevance
    (and the abstention verdict) independent of ``--limit``/``max_chunks``.
    """
    from llama_index.core.schema import NodeWithScore

    from indexed.core.v2.evidence import Evidence, Question
    from indexed.core.v2.lexical import (
        Bm25Index,
        fused_relevance,
        reciprocal_rank_fusion,
    )

    collections = {
        entry.name: entry.collection for entry in prepared if entry.index_size != 0
    }
    bm25 = Bm25Index.over({name: item.lexical for name, item in collections.items()})
    depth = _fusion_depth(len(bm25))
    lexical_ranked = [key for key, _ in bm25.top(query, depth)]

    dense_scored: Dict[Any, float] = {}
    by_key: Dict[Any, "NodeWithScore"] = {}
    for entry in prepared:
        for nws in entry.nodes:
            key = (entry.name, nws.node.node_id)
            by_key[key] = nws
            dense_scored[key] = float(nws.score or 0.0)
    dense_ranked = [
        key
        for key, _ in sorted(dense_scored.items(), key=lambda item: (-item[1], item[0]))
    ][:depth]

    fused = reciprocal_rank_fusion([dense_ranked, lexical_ranked])
    evidence = Evidence.gather(Question.parse(query), collections)

    # Score every candidate in the pool, then materialise only what the output
    # cap keeps. The pool is the scope and the answer is still ``max_chunks`` per
    # collection, so a large scope costs one float per candidate here — never a
    # node wrapper for candidates the caller will not see.
    scored: Dict[str, List[Tuple[float, Any]]] = {entry.name: [] for entry in prepared}
    # Canonical iteration order: equal fused scores must order the same way in
    # every process, or the CLI and the MCP server can disagree on a near tie.
    for key in sorted(fused, key=lambda item: (-fused[item], item)):
        nws = by_key.get(key)
        if nws is None:
            # A lexical-only candidate. It is admitted only when no git filter
            # narrowed the dense set: BM25 never saw that filter, so it must not
            # smuggle an unchanged file back into a "changed only" answer.
            if not allow_lexical_only:
                continue
            collection, node_id = key
            node = collections[collection].docs[node_id]
            cosine = 0.0
        else:
            collection = key[0]
            node = nws.node
            cosine = float(nws.score or 0.0)
        share = evidence.share_of(key, node)
        relevance = fused_relevance(
            evidence.cosine(cosine, share),
            fused[key],
            identifier=False,
            literal_share=share,
            coverage=evidence.coverage_lift(key),
        )
        scored[collection].append((relevance, node))

    cap = max(max_chunks, 1) if max_chunks is not None else None
    return {
        name: [
            NodeWithScore(node=node, score=relevance)
            # Stable on the canonical iteration order, so equal scores keep the
            # same order they were fused in.
            for relevance, node in sorted(candidates, key=lambda item: -item[0])[:cap]
        ]
        for name, candidates in scored.items()
    }


def _search_pool(
    base: Path,
    names: Sequence[str],
    query: str,
    mode: str,
    options: _SearchOptions,
) -> Dict[str, Any]:
    """Prepare a shared pool before applying independent ranking stages."""
    from indexed.core.v2.manifest import HYBRID_SCORE_KIND

    prepared: List[_Prepared] = []
    results: Dict[str, Any] = {}
    stages_requested = options.prerank or options.rerank_cfg.enabled
    for name in names:
        try:
            prepared.append(
                _prepare(
                    options.generation_bases.get(name, base),
                    name,
                    query,
                    max_chunks=0 if stages_requested else options.max_chunks,
                    score_threshold=options.score_threshold,
                    query_vectors=options.query_vectors,
                    changed_since=options.changed_since,
                    git_provenance=options.git_provenance,
                    git_line_blame=options.git_line_blame,
                    git_rerank=options.git_rerank,
                    detached=name in options.detached,
                )
            )
        except Exception as exc:  # per-collection failure never aborts the rest
            logger.error(f"Error searching v2 collection {name}: {exc}")
            results[name] = {"error": str(exc)}

    # Cosine from two different embedding models is not one scale, so a fused
    # order over them would be a fiction. Say so and answer in cosine order.
    models = {
        (
            entry.manifest.engine.embedding.provider,
            entry.manifest.engine.embedding.base_url,
            entry.manifest.engine.embedding.model,
            entry.manifest.engine.score_kind,
        )
        for entry in prepared
    }
    hybrid_applied = mode == "hybrid" and len(models) <= 1
    pools = (
        _fuse_candidates(
            prepared,
            query,
            max_chunks=None if stages_requested else options.max_chunks,
            # A lexical-only candidate is admitted only when nothing narrowed the
            # dense set: BM25 never saw the git filter or the cosine threshold, so
            # it must not smuggle back a file the caller excluded.
            allow_lexical_only=(
                options.changed_since is None
                and not (options.score_threshold or 0.0) > 0.0
            ),
        )
        if hybrid_applied
        else {entry.name: entry.nodes for entry in prepared}
    )
    score_kind_override = HYBRID_SCORE_KIND if hybrid_applied else None
    promoted: dict[str, dict[str, NodeWithScore]] = {
        entry.name: {} for entry in prepared
    }
    if options.prerank:
        for entry in prepared:
            pool = pools[entry.name]
            if options.min_relevance > 0:
                score_kind = _base_score_kind(entry, score_kind_override)
                pool = [
                    node
                    for node in pool
                    if unified_relevance(float(node.score or 0.0), score_kind)
                    >= options.min_relevance
                ]
            promoted[entry.name] = exact_candidates(
                query, pool, entry.manifest.reader.type
            )
    neural: Dict[str, List["NodeWithScore"]] = {}
    neural_status: Dict[str, RankingStage] = {}
    if options.rerank_cfg.enabled:
        neural, neural_status = rerank_shortlist(
            query, pools, promoted, options.rerank_cfg, _apply_rerank
        )
    for entry in prepared:
        name = entry.name
        exact = promoted[name]
        nodes = pools[name]
        prerank_status: RankingStage = {"applied": False, "reason": "disabled"}
        if options.prerank:
            prerank_status = {"applied": False, "reason": "no_exact_match"}
            if exact:
                witnesses = {id(node) for node in exact.values()}
                nodes = sorted(nodes, key=lambda node: id(node) not in witnesses)
                prerank_status = {"applied": True, "documents": list(exact)}
            prerank_status["candidates"] = len({source_id(node.node) for node in nodes})
        if hybrid_applied:
            nodes = nodes[: max(1, options.max_chunks)]
        if name in neural:
            nodes = neural[name]
        try:
            results[name] = _finish(
                entry,
                nodes,
                query,
                max_docs=options.max_docs,
                max_chunks=options.max_chunks,
                include_matched_chunks=options.include_matched_chunks,
                include_full_text=options.include_full_text,
                include_all_chunks=options.include_all_chunks,
                neural_applied=name in neural,
                promoted=frozenset(exact),
                ranking_stages={
                    "prerank": prerank_status,
                    "rerank": neural_status.get(
                        name, {"applied": False, "reason": "disabled"}
                    ),
                }
                if stages_requested
                else None,
                evidence_mode=options.evidence_mode,
                min_relevance=options.min_relevance,
                git_provenance=bool(options.git_provenance),
                git_line_blame=bool(options.git_line_blame),
                score_kind_override=score_kind_override,
                ranking_status={
                    "mode": "hybrid",
                    "applied": hybrid_applied,
                    **({} if hybrid_applied else {"reason": "mixed-embedding-models"}),
                }
                if mode == "hybrid"
                else None,
            )
        except Exception as exc:
            logger.error(f"Error searching v2 collection {name}: {exc}")
            results[name] = {"error": str(exc)}
    return results


def _reader_source_url(manifest: Any) -> Optional[str]:
    """The collection's reader base URL, through the one shared allowlist.

    Reusing ``source_metadata`` keeps "which reader key is the URL" in one place
    (``baseUrl`` → ``graphqlUrl`` → ``host``) — the same projection `index
    inspect` shows (#108/#109).
    """
    try:
        return source_metadata(manifest.reader.model_dump())["source_url"]
    except Exception:  # noqa: BLE001 - a display hint must never fail a search
        return None


def _filter_not_applied(name: str, ref: str, reason: str) -> Dict[str, Any]:
    """``gitFilter`` status for a requested filter this collection can't honour.

    Logged at WARNING (a visible degrade, not a debug whisper) and carried into
    the result so ``mcp/formatting.py`` / the CLI renderers can name both the
    collection and the ref (#279 review, finding 1).
    """
    logger.warning(
        f"changed_since={ref!r} was not applied to collection {name!r} ({reason}); "
        "its results are unfiltered"
    )
    return {"ref": ref, "applied": False, "reason": reason}


def _rerank_not_applied(name: str, reason: str) -> Dict[str, Any]:
    """``gitRerank`` status for a requested re-rank this collection can't honour.

    Same visible-degrade rule as ``gitFilter`` (#279 review, finding 1): a
    requested re-rank that could not run is announced at WARNING and carried
    into the result, so the CLI and MCP can say "these rows are unranked".
    """
    logger.warning(
        f"git re-ranking was not applied to collection {name!r} ({reason}); "
        "its results are ordered by similarity only"
    )
    return {"applied": False, "reason": reason}


def _docs_by_source(docs: Mapping[str, Any]) -> Dict[str, List[Any]]:
    """Group every docstore node by ``source_id``, ordered by ``chunk_number``.

    The basis for reconstructing v1's ``text``/``allChunks`` (v2 keeps no
    ``documents/<id>.json``, so the docstore nodes are the source of truth).
    """
    grouped: Dict[str, List[Any]] = {}
    for node in docs.values():
        meta = node.metadata or {}
        source_id = meta.get("source_id")
        if source_id is None:
            continue
        grouped.setdefault(source_id, []).append(node)
    for nodes in grouped.values():
        nodes.sort(key=lambda n: (n.metadata or {}).get("chunk_number", 0))
    return grouped


def _group_by_document(
    nodes_with_scores: List["NodeWithScore"],
    *,
    max_docs: int,
    max_chunks: int,
    include_matched_chunks: bool,
    include_full_text: bool = False,
    include_all_chunks: bool = False,
    docs_by_source: Optional[Dict[str, List[Any]]] = None,
    git_context: Optional[_GitContext] = None,
    line_git_context: Optional[_GitContext] = None,
) -> List[Dict[str, Any]]:
    """Group ranked chunk nodes into documents (v1 ``__build_results`` semantics).

    New documents are admitted up to ``max_docs`` (never blocked by the chunk
    cap — that would reintroduce A5's starvation); enrichment chunks for an
    already-admitted document are capped by ``max_chunks``. When requested,
    ``text``/``allChunks`` are attached ON FIRST ADMISSION of a document (v1
    attaches them the same way), reconstructed from ``docs_by_source``.
    ``git_context`` likewise attaches the document's last-touching commit as
    ``entry["git"]`` on first admission, and only when git answered.
    ``line_git_context`` adds ``chunk["git"]`` — the commit that last touched
    that chunk's own line span — whenever the chunk carries ``start_line``/
    ``end_line`` metadata and blame can answer for that span.
    """
    result: Dict[str, Dict[str, Any]] = {}
    total_chunks = 0

    for nws in nodes_with_scores:
        if len(result) >= max_docs and total_chunks >= max_chunks:
            break

        node = nws.node
        meta = dict(node.metadata or {})
        source_id = meta.get("source_id") or node.node_id
        url = meta.get("url", "")
        chunk = {
            "chunkNumber": meta.get("chunk_number", 0),
            "score": float(nws.score) if nws.score is not None else 0.0,
        }
        if include_matched_chunks:
            # ``metadata`` mirrors v1's chunk content (``{indexedData,
            # metadata}``): without it a v2 hit cannot say WHERE it sits, and
            # the two engines would need two result shapes (issue #108/#109).
            chunk["content"] = {"indexedData": node.get_content(), "metadata": meta}

        if source_id not in result:
            if len(result) >= max_docs:
                continue
            entry: Dict[str, Any] = {
                "id": source_id,
                "url": url,
                "path": url,
                "matchedChunks": [chunk],
            }
            if git_context is not None:
                provenance = git_context.provenance(node)
                if provenance is not None:
                    entry["git"] = provenance
            _attach_document_content(
                entry,
                source_id,
                docs_by_source,
                include_full_text=include_full_text,
                include_all_chunks=include_all_chunks,
            )
            result[source_id] = entry
            total_chunks += 1
        else:
            if total_chunks >= max_chunks:
                continue
            result[source_id]["matchedChunks"].append(chunk)
            total_chunks += 1

        # Only ADMITTED chunks pay for blame: the memoized per-path call is
        # bounded by admitted documents (≤ max_docs), not by fetched nodes or
        # matched chunks. The dict is already in the result list, so mutating
        # it here still lands in the output.
        if line_git_context is not None:
            line_git = _line_provenance(line_git_context, str(source_id), meta)
            if line_git is not None:
                chunk["git"] = line_git

    return list(result.values())


def _line_provenance(
    git_context: _GitContext, source_id: str, meta: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The commit that last touched this chunk's own line span, or ``None``.

    Only chunks whose parser recorded the span (``start_line``/``end_line``,
    0-based, inclusive — see ``parsing/code_chunker.py``) can be attributed
    line-by-line; anything else stays absent rather than borrowing the
    document's whole-file commit. Blame is memoized per path in
    ``_GitContext``, so the cost is one call per admitted document.
    """
    start_line = meta.get("start_line")
    end_line = meta.get("end_line")
    if not isinstance(start_line, int) or not isinstance(end_line, int):
        return None
    return git_meta.resolve_range(
        git_context.blame_lines(source_id), start_line, end_line
    )


def _attach_document_content(
    entry: Dict[str, Any],
    source_id: str,
    docs_by_source: Optional[Dict[str, List[Any]]],
    *,
    include_full_text: bool,
    include_all_chunks: bool,
) -> None:
    """Attach v1-shaped ``text``/``allChunks`` for a matched document (R4 parity).

    ``text`` = the document's chunk contents concatenated (v2 keeps no original
    full-text blob); ``allChunks`` = every chunk of the document (all chunks,
    not only the matched ones) in v1's on-disk chunk shape.
    """
    if not (include_full_text or include_all_chunks) or docs_by_source is None:
        return
    nodes = docs_by_source.get(source_id, [])
    if include_full_text:
        entry["text"] = "\n".join(n.get_content() for n in nodes)
    if include_all_chunks:
        entry["allChunks"] = [_chunk_dict(n) for n in nodes]


def _chunk_dict(node: Any) -> Dict[str, Any]:
    """One v1-shaped ``allChunks`` element from a docstore node.

    v1's ``allChunks`` are the on-disk ConvertedDocument chunk dicts:
    ``{"indexedData": <text>}`` plus a ``metadata`` key only when the chunk
    carried its own metadata (``Chunk.to_disk`` drops ``None``). The adapter
    merged that original per-chunk metadata INTO the node alongside the
    engine-owned keys, so we recover it by stripping ``RESERVED_METADATA_KEYS``.
    """
    from indexed.core.v2.adapter import RESERVED_METADATA_KEYS

    chunk: Dict[str, Any] = {"indexedData": node.get_content()}
    original = {
        k: v
        for k, v in (node.metadata or {}).items()
        if k not in RESERVED_METADATA_KEYS
    }
    if original:
        chunk["metadata"] = original
    return chunk


__all__ = ["GIT_RERANK_SCORE_KIND", "GitRerankOptions", "search"]
