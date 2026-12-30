"""Project parsed files to connector reader records."""

from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from indexed.parsing.schema import ParsedDocument


def parsed_file_record(parsed: ParsedDocument, base_path: str) -> dict:
    """Map a ``ParsedDocument`` to the connector's reader record.

    Returns a dict compatible with ``read_all_documents()``
    output::

        {
            "fileRelativePath": str,
            "fileFullPath": str,
            "modifiedTime": str,
            "content": [{"text": str, "metadata": dict}, ...],
        }
    """
    abs_path = os.path.abspath(parsed.file_path)
    rel_path = os.path.relpath(abs_path, base_path)

    modified_time = parsed.metadata.get("modified_time", "")
    if not modified_time:
        try:
            mtime = Path(abs_path).stat().st_mtime
            import datetime

            # Offset-aware UTC: the string outlives this process and is
            # compared against a file mtime by a query process in another
            # zone (#279 B1).
            modified_time = datetime.datetime.fromtimestamp(
                mtime, datetime.timezone.utc
            ).isoformat()
        except OSError:
            modified_time = ""

    content = [
        {"text": ch.contextualized_text, "metadata": ch.metadata}
        for ch in parsed.chunks
    ]

    return {
        "fileRelativePath": rel_path,
        "fileFullPath": abs_path,
        "modifiedTime": str(modified_time),
        "content": content,
        "declarations": [asdict(d) for d in parsed.declarations],
    }
