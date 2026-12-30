"""Index a recorded GitHub response through the installed converter offline."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from indexed.config.storage import get_collections_path, get_global_root
from indexed.connectors.github.github_document_converter import GitHubDocumentConverter
from indexed.core import engine
from indexed.protocols.models import SourceConfig

COLLECTION = "quarry-issues"


@dataclass
class RecordedReader:
    repository: str
    documents: list[dict[str, Any]]

    def get_reader_details(self) -> dict[str, Any]:
        return {
            "type": "github",
            "host": "github.com",
            "repos": [self.repository],
        }

    def read_all_documents(self) -> Iterator[dict[str, Any]]:
        return iter(self.documents)


@dataclass
class RecordedConnector:
    reader: RecordedReader
    converter: GitHubDocumentConverter


class AttestingConverter(GitHubDocumentConverter):
    def __init__(
        self, attest: Callable[[dict[str, Any], dict[str, Any]], None]
    ) -> None:
        super().__init__()
        self.attest = attest

    def convert(self, document: dict) -> Iterator[dict]:
        for materialized in super().convert(document):
            self.attest(document, materialized)
            yield materialized


def converter_inputs(fixture: Path) -> tuple[RecordedReader, dict[str, Any]]:
    directory = fixture / "recordings"
    provenance = json.loads((directory / "provenance.json").read_bytes())
    assert provenance["recording"] == "github.json"
    raw = (directory / "github.json").read_bytes()
    assert sha256(raw).hexdigest() == provenance["sha256"]
    recording = json.loads(raw)
    assert recording["schema"] == "indexed.eval.evidence-github-recording.v1"
    repository = recording["repository"]
    documents = []
    for issue in recording["issues"]:
        documents.append(
            {
                "id": f"{repository}#{issue['number']}",
                "title": issue["title"],
                "body": issue["body"],
                "url": issue["html_url"],
                "kind": "issue",
                "host": "github.com",
                "state": issue["state"],
                "labels": [label["name"] for label in issue["labels"]],
                "author": issue["user"]["login"],
                "modifiedTime": issue["updated_at"],
                "comments": [
                    {
                        "id": comment["id"],
                        "url": comment["html_url"],
                        "author": comment["user"]["login"],
                        "body": comment["body"],
                    }
                    for comment in issue["comments"]
                ],
            }
        )
    return RecordedReader(repository, documents), provenance


def seed(fixture: Path) -> dict[str, Any]:
    reader, provenance = converter_inputs(fixture)
    manifest = json.loads((fixture / "corpus.json").read_bytes())
    rows = {
        item["document_id"]: item
        for item in manifest["files"]
        if item["collection"] == COLLECTION
    }
    assert set(rows) == {document["id"] for document in reader.documents}
    assert {row["path"] for row in rows.values()} == provenance["parts"].keys()
    attestations: list[dict[str, Any]] = []

    def attest(document: dict[str, Any], converted: dict[str, Any]) -> None:
        row = rows[document["id"]]
        raw = (fixture / "corpus" / row["path"]).read_bytes()
        assert sha256(raw).hexdigest() == row["sha256"]
        lines = raw.decode("utf-8").split("\n")[:-1]
        parts = provenance["parts"][row["path"]]
        header = converted["chunks"][0]["indexedData"]
        body, *comments = parts
        materialized = [header, document["body"]]
        assert body["url"] == document["url"]
        for comment, part in zip(document["comments"], comments, strict=True):
            assert (part["id"], part["url"]) == (comment["id"], comment["url"])
            materialized.append(f"Comment by {comment['author']}:\n\n{comment['body']}")
        assert "\n\n".join(materialized).encode("utf-8") + b"\n" == raw
        for part, text in zip(parts, materialized[1:], strict=True):
            first, last = part["start_line"], part["end_line"]
            assert 1 <= first <= last <= len(lines)
            assert "\n".join(lines[first - 1 : last]) == text
        assert {
            (chunk["metadata"].get("commentId"), chunk["metadata"].get("commentUrl"))
            for chunk in converted["chunks"]
            if chunk["metadata"].get("commentUrl")
        } == {(part["id"], part["url"]) for part in comments}
        chunks = []
        for index, chunk in enumerate(converted["chunks"]):
            metadata = chunk["metadata"]
            assert metadata["sourceId"] == document["id"]
            chunks.append(
                {
                    "number": index,
                    "part_url": (metadata.get("commentUrl") or document["url"])
                    if index
                    else None,
                    "raw_sha256": sha256(chunk["indexedData"].encode()).hexdigest(),
                }
            )
        attestations.append({**row, "parts": parts, "chunks": chunks})

    converter = AttestingConverter(attest)
    engine.create(
        [
            SourceConfig(
                name=COLLECTION, type="github", base_url_or_path="https://github.com"
            )
        ],
        use_cache=False,
        collections_path=str(get_collections_path(get_global_root())),
        connector_factory=lambda _: RecordedConnector(reader, converter),
    )
    assert len(attestations) == len(reader.documents)
    return {
        "recording_sha256": provenance["sha256"],
        "provenance_sha256": sha256(
            (fixture / "recordings" / "provenance.json").read_bytes()
        ).hexdigest(),
        "documents": attestations,
    }


if __name__ == "__main__":
    print(json.dumps(seed(Path(sys.argv[1]))))
