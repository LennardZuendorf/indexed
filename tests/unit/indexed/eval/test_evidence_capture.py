"""Credit delivered source lines only after reopening the exact citation."""

from hashlib import sha256
from pathlib import Path

from indexed.eval.evidence import Document
from indexed.eval.evidence_capture import (
    AttestedSource,
    SourcePart,
    observation,
    prove_passage,
)
from indexed.protocols.reference import decode_reference, reference_for_chunk


def test_wire_tokenizer_removes_embedding_truncation_and_padding(
    tmp_path: Path,
) -> None:
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    from indexed.eval.evidence_capture import load_wire_tokenizer

    tokenizer = Tokenizer(
        WordLevel({"[UNK]": 0, "[PAD]": 1, "word": 2}, unk_token="[UNK]")
    )
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.enable_truncation(max_length=4)
    tokenizer.enable_padding(length=4, pad_id=1)
    snapshot = tmp_path / "tokenizer.json"
    tokenizer.save(str(snapshot))

    wire = load_wire_tokenizer(snapshot)
    assert len(wire.encode("word " * 11, add_special_tokens=False).ids) == 11
    assert len(wire.encode("word", add_special_tokens=False).ids) == 1


def source(
    text: str, *, path: Path | None = None, parts: tuple[SourcePart, ...] = ()
) -> AttestedSource:
    return AttestedSource(
        Document(
            sha256(text.encode()).hexdigest(), tuple(text.splitlines(keepends=True))
        ),
        path,
        parts,
    )


def citation(document: dict, text: str, locator: dict) -> tuple[dict, dict]:
    chunk = 3
    token = reference_for_chunk(document["collection"], document["id"], chunk, text)
    ref = decode_reference(token)
    hit = {"text": text, "locator": locator, "chunk": chunk, "ref": token}
    expansion = {
        "schema": "indexed.expand/1",
        "reference": {
            "collection": ref.collection,
            "document_id": ref.document_id,
            "chunk": chunk,
            "digest": ref.digest,
        },
        "anchor": {"returned": True},
        "chunks": [
            {"role": "match", "text": text, "locator": dict(locator), "chunk": chunk}
        ],
    }
    return hit, expansion


def test_line_span_requires_exact_delivered_lines_and_accepts_hoisted_path() -> None:
    path = Path("/fixture/repo/code.py")
    document = {"collection": "repo", "id": "code.py", "path": str(path)}
    fixture = source("hello\nworld\n", path=path)
    hit, expanded = citation(
        document, "world", {"kind": "line_span", "start_line": 2, "end_line": 2}
    )
    expanded["chunks"][0]["locator"]["path"] = str(path)
    proved = prove_passage(fixture, document, hit, expanded)
    assert (proved["text"], proved["start_line"], proved["end_line"]) == (
        "world\n",
        2,
        2,
    )
    hit["locator"]["start_line"] = 1
    expanded["chunks"][0]["locator"]["start_line"] = 1
    assert (
        prove_passage(fixture, document, hit, expanded)["reason"]
        == "locator-text-mismatch"
    )


def test_repeated_heading_prose_remains_unverified_after_exact_expand() -> None:
    path = Path("/fixture/spec/guide.md")
    document = {"collection": "spec", "id": "guide.md", "path": str(path)}
    fixture = source("# One\n\nSame text.\n\n# Two\n\nSame text.\n", path=path)
    hit, expanded = citation(
        document, "Two\nSame text.", {"kind": "headings", "headings": ["Two"]}
    )
    proved = prove_passage(fixture, document, hit, expanded)
    assert proved["reason"] == "ambiguous-text"
    assert proved["candidate_intervals"] == [(3, 3), (7, 7)]


def test_markdown_wrapping_preserves_full_lines_and_rejects_rewrites() -> None:
    path = Path("/fixture/spec/guide.md")
    document = {"collection": "spec", "id": "guide.md", "path": str(path)}
    fixture = source(
        "# Guide\n\nThe active generation stays\nreadable until publication.\n",
        path=path,
    )
    locator = {"kind": "headings", "headings": ["Guide"]}
    hit, expanded = citation(
        document,
        "Guide\nThe active generation stays readable until publication.",
        locator,
    )
    proved = prove_passage(fixture, document, hit, expanded)
    assert (proved["start_line"], proved["end_line"]) == (3, 4)
    hit, expanded = citation(
        document,
        "Guide\nThe active generation remains readable until publication.",
        locator,
    )
    assert (
        prove_passage(fixture, document, hit, expanded)["reason"]
        == "no-exact-line-match"
    )


def test_issue_part_bounds_identical_citations_and_reject_unknown_part() -> None:
    url = "https://github.com/fixtures/quarry/issues/1"
    document = {"collection": "issues", "id": "quarry#1", "url": url}
    fixture = source(
        "Same text.\nSame text.\nSame text.\n",
        parts=(
            SourcePart(url, 1, 1),
            SourcePart(url + "#issuecomment-1", 2, 2, comment=True),
            SourcePart(url + "#issuecomment-2", 3, 3, comment=True),
        ),
    )
    hit, expanded = citation(document, "Same text.", {"kind": "document"})
    hit["url"] = url + "#issuecomment-2"
    assert prove_passage(fixture, document, hit, expanded)["start_line"] == 3
    hit["url"] = url + "#issuecomment-3"
    assert (
        prove_passage(fixture, document, hit, expanded)["reason"]
        == "source-part-unverified"
    )


def test_recorded_chunk_cannot_be_attributed_to_a_different_comment() -> None:
    url = "https://github.com/fixtures/quarry/issues/1"
    first_url, second_url = (f"{url}#issuecomment-{number}" for number in (1, 2))
    document = {"collection": "issues", "id": "quarry#1", "url": url}
    hit, expanded = citation(document, "Same text.", {"kind": "document"})
    hit["url"] = second_url
    fixture = AttestedSource(
        source("Body.\nSame text.\nSame text.\n").document,
        parts=(
            SourcePart(url, 1, 1),
            SourcePart(first_url, 2, 2, True),
            SourcePart(second_url, 3, 3, True),
        ),
        chunks={hit["chunk"]: (first_url, expanded["reference"]["digest"])},
    )
    assert (
        prove_passage(fixture, document, hit, expanded)["reason"]
        == "source-part-unverified"
    )


def test_expansion_cannot_add_text_or_prove_another_citations_digest() -> None:
    path = Path("/fixture/repo/code.py")
    document = {"collection": "repo", "id": "code.py", "path": str(path)}
    fixture = source("hello\nworld\n", path=path)
    hit, expanded = citation(
        document, "hello", {"kind": "line_span", "start_line": 1, "end_line": 1}
    )
    expanded["chunks"].append({"role": "after", "text": "world", "chunk": 4})
    envelope = {
        "schema": "indexed.search/1",
        "sources": [{"status": "ok"}],
        "documents": [{**document, "hits": [hit]}],
    }
    rows = observation(
        "case", envelope, {("repo", "code.py"): fixture}, {hit["ref"]: expanded}
    )
    assert [row["text"] for row in rows["passages"]] == ["hello\n"]
    expanded["reference"]["digest"] = "0" * 16
    assert (
        prove_passage(fixture, document, hit, expanded)["reason"]
        == "citation-unverified"
    )
