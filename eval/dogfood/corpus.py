"""Read the active dogfood passages and identify the exact benchmark inputs."""

from dataclasses import dataclass
from hashlib import file_digest
import json
from pathlib import Path
import subprocess


COLLECTIONS = {f"indexed-dogfood-{name}": name for name in ("repo", "spec", "issues")}


@dataclass(frozen=True)
class Passage:
    source: str
    document: str
    chunk: int
    text: str

    @property
    def key(self) -> tuple[str, str]:
        return self.source, self.document


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def git(workspace: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=workspace, text=True).strip()


def docstores(workspace: Path, store: Path, revision: str) -> dict[str, Path]:
    branch = git(workspace, "rev-parse", "--symbolic-full-name", "HEAD")
    paths = {}
    for collection, source in COLLECTIONS.items():
        root = store / collection
        if source != "issues":
            directory = root / ".checkout-index"
            bindings = json.loads((directory / "bindings.json").read_bytes())[
                "bindings"
            ]
            matching = [
                row["generation"]
                for row in bindings.values()
                if row["root"] == str(workspace)
                and row["head"] == revision
                and (row["ref"] == branch or branch == "HEAD")
                and not row["pending"]
            ]
            if len(matching) != 1:
                raise ValueError(
                    f"{collection}: expected one generation for this checkout"
                )
            root = directory / matching[0] / collection
        paths[source] = root / "storage" / "docstore.json"
    return paths


def load_passages(paths: dict[str, Path]) -> tuple[list[Passage], dict]:
    passages = []
    provenance = {}
    for source, path in paths.items():
        before = digest(path)
        rows = json.loads(path.read_bytes())["docstore/data"]
        if digest(path) != before:
            raise ValueError(f"{source}: changed while reading passages")
        for value in rows.values():
            row = value["__data__"]
            metadata = row["metadata"]
            passages.append(
                Passage(
                    source, metadata["source_id"], metadata["chunk_number"], row["text"]
                )
            )
        provenance[source] = {
            "sha256": before,
            "documents": len(
                {value["__data__"]["metadata"]["source_id"] for value in rows.values()}
            ),
            "chunks": len(rows),
        }
    return passages, provenance
