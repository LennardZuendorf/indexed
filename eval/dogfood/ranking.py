"""Baseline and pre-ranking policies over a common set of passages."""

import re

from corpus import Passage


MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
SHORTLIST = 8
WIDE_LIST = 24
SCAN_FLOOR = 0.35
STOP = set(
    "a an and are as at be can does for from how i in is it its of on or that the this to was what when where which who why with would".split()
)
WORDS = re.compile(r"[a-z0-9]+")
LOCATORS = re.compile(r"\b[\w.-]+/[\w.-]+#\d+|\b[\w./-]+\.(?:py|md|toml|json|ya?ml)\b")
SYMBOLS = re.compile(
    r"(?<!\w)(?:_?[a-zA-Z0-9]+(?:_[a-zA-Z0-9]+)+|[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+)(?!\w)"
)


def anchors(query: str):
    locators = set(LOCATORS.findall(query.casefold()))
    symbols = [re.escape(symbol) for symbol in SYMBOLS.findall(query)]
    definition = (
        re.compile(
            r"(?m)^\s*(?:async\s+)?(?:def|class)\s+(?:" + "|".join(symbols) + r")\b"
        )
        if symbols
        else None
    )

    def weight(passage: Passage) -> int:
        identity = passage.document.casefold()
        if passage.source == "spec":
            identity = "docs/spec/" + identity
        if identity in locators:
            return 2
        return int(
            definition is not None and definition.search(passage.text) is not None
        )

    return weight


def distinct(passages: list[Passage]) -> list[Passage]:
    seen = set()
    result = []
    for passage in passages:
        if passage.key not in seen:
            result.append(passage)
            seen.add(passage.key)
    return result


def scan(query: str, passages: list[Passage], k: int) -> list[Passage]:
    """Scan all passages for lexical coverage without an embedding or inverted index."""
    weight = anchors(query)
    terms = set(WORDS.findall(query.casefold())) - STOP
    if not terms:
        raise ValueError("A task needs at least one lexical query term")
    scored = []
    for passage in passages:
        coverage = len(
            terms.intersection(WORDS.findall(passage.text.casefold()))
        ) / len(terms)
        priority = weight(passage)
        if priority or coverage >= SCAN_FLOOR:
            scored.append((priority, coverage, passage))
    scored.sort(key=lambda row: (-row[0], -row[1], row[2].key, row[2].chunk))
    return distinct([row[2] for row in scored])[:k]


class CrossEncoder:
    def __init__(self, k: int):
        from llama_index.core.postprocessor import SentenceTransformerRerank
        from llama_index.core.schema import NodeWithScore, TextNode

        self._model = SentenceTransformerRerank(model=MODEL, top_n=k)
        self._node = TextNode
        self._scored = NodeWithScore

    def rank(self, query: str, passages: list[Passage]) -> list[Passage]:
        if not passages:
            return []
        nodes = [
            self._scored(node=self._node(id_=str(i), text=passage.text))
            for i, passage in enumerate(passages)
        ]
        return [
            passages[int(result.node.node_id)]
            for result in self._model.postprocess_nodes(nodes, query_str=query)
        ]
