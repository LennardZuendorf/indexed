"""One reference, two surfaces: the CLI and the MCP tool must agree byte for byte.

Search established the rule (#109): one shared projection, so the two surfaces
cannot drift. Expand follows it — both call ``indexed.core.engine.expand`` and
print/return its payload. This test pins that by reading the SAME on-disk
collection through both.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from indexed.cli.knowledge.commands import expand as expand_cmd
from indexed.mcp import server as server_module
from indexed.protocols.reference import (
    ResultReference,
    chunk_digest,
    encode_reference,
)

pytestmark = pytest.mark.unit

runner = CliRunner()


def _chunk(index: int) -> str:
    return f"Section {index}\nThis paragraph is chunk {index} of the notes file."


CHUNKS: List[str] = [_chunk(i) for i in range(6)]


def _document() -> dict:
    return {
        "id": "notes.md",
        "url": "file:///corpus/notes.md",
        "modifiedTime": "2026-01-01T00:00:00Z",
        "text": "\n\n".join(CHUNKS),
        "chunks": [
            {
                "indexedData": text,
                "metadata": {
                    "file_path": "/corpus/notes.md",
                    "headings": [f"Section {i}"],
                },
            }
            for i, text in enumerate(CHUNKS)
        ],
    }


def _reference() -> str:
    return encode_reference(
        ResultReference(
            collection="docs-demo",
            document_id="notes.md",
            chunk=3,
            digest=chunk_digest(CHUNKS[3]),
        )
    )


def test_cli_and_mcp_expand_agree(
    scoped: Any, home: Path, seed_v1_collection: Any
) -> None:
    store = home / ".indexed" / "data" / "collections"
    ctx = scoped("docs-demo")
    seed_v1_collection(store, "docs-demo", documents=[_document()])
    reference = _reference()

    def _context(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            collections_path=store,
            mode="global",
            config_service=None,
            workspace=None,
            selection=None,
            warnings=[],
        )

    with patch(
        "indexed.cli.composition.resolve_collections_context", side_effect=_context
    ):
        result = runner.invoke(expand_cmd.app, [reference, "--json"])

    assert result.exit_code == 0, result.stdout
    cli_payload = json.loads(result.stdout)

    tool = asyncio.run(server_module.mcp.get_tool("expand"))
    mcp_payload = asyncio.run(tool.fn(reference, ctx=ctx))

    assert mcp_payload == cli_payload
    assert cli_payload["schema"] == "indexed.expand/1"
    assert cli_payload["reference"]["collection"] == "docs-demo"
    assert [chunk["role"] for chunk in cli_payload["chunks"]] == [
        "before",
        "match",
        "after",
    ]
