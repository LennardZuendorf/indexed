"""Per-collection results of create/update/watch/remove; silent without JSON."""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Generator

from indexed.config.collection_names import internal_collection_name
from indexed.core.errors import CoreError

from . import output


def _facts(
    name: str, collections_path: str, workspace: Path | None = None
) -> Any | None:
    """The stored collection, or ``None`` when it cannot be read."""
    from indexed.core.engine import inspect

    from .knowledge.commands._checkout_index import inspect_bound

    try:
        rows = inspect_bound(inspect, name, collections_path, workspace)
    except Exception:
        return None
    return rows[0] if rows else None


class CollectionReport:
    """One entry of ``data.collections``; failed until :meth:`succeed`."""

    def __init__(
        self,
        name: str,
        collections_path: str,
        *,
        done: str,
        source_type: str | None = None,
        before: Any = None,
        workspace: Path | None = None,
    ) -> None:
        self.entry: dict[str, Any] | None = None
        if not output.active():
            return
        self._done = done
        self._path = collections_path
        self._workspace = workspace
        self._started = time.perf_counter()
        self._before = before or _facts(name, collections_path, workspace)
        self._reason: str | None = None
        self._mark = len(output.errors())
        self._closed = False
        self.entry = {
            "name": name,
            "source_type": source_type or getattr(self._before, "source_type", None),
            "status": "failed",
            "documents": None,
            "chunks": None,
            "deltas": None,
            "size_bytes": None,
            "duration_ms": 0,
            "error": None,
        }
        output.data().setdefault("collections", []).append(self.entry)
        output.on_finish(self.close)

    def succeed(self, after: Any = None) -> None:
        if self.entry is None:
            return
        after = after or _facts(self.entry["name"], self._path, self._workspace)
        self.entry["status"] = self._done
        if after is not None:
            documents = after.number_of_documents
            chunks = after.number_of_chunks
            self.entry.update(
                source_type=after.source_type or self.entry["source_type"],
                documents=documents,
                chunks=chunks,
                deltas={
                    "documents": documents
                    - getattr(self._before, "number_of_documents", 0),
                    "chunks": chunks - getattr(self._before, "number_of_chunks", 0),
                },
                size_bytes=after.disk_size_bytes,
            )
        self.close()

    def fail(self, reason: BaseException | str) -> None:
        if self.entry is None:
            return
        if isinstance(reason, BaseException):
            reason = output.classify(reason)[1]
        self._reason = output.clean_external(reason)

    def close(self) -> None:
        """Settle the entry; a failure also appears in the envelope's errors."""
        if self.entry is None or self._closed:
            return
        self._closed = True
        self.entry["duration_ms"] = int((time.perf_counter() - self._started) * 1000)
        if self.entry["status"] != "failed":
            return
        if len(output.errors()) == self._mark:
            name = self.entry["name"]
            message = self._reason or output.clean_external(
                output.said() or f"Collection '{name}' was not {self._done}"
            )
            output.error("source_failed", message, f"indexed index inspect {name}")
        self.entry["error"] = output.errors()[self._mark]


@contextmanager
def watch_pass(
    name: str, collections_path: str, *, stream: bool, workspace: Path | None = None
) -> Generator[CollectionReport, None, None]:
    """Report one update pass, on its own line when ``stream``."""
    report = CollectionReport(
        name, collections_path, done="updated", workspace=workspace
    )
    try:
        yield report
    except Exception as exc:
        report.fail(exc)
        raise
    except KeyboardInterrupt:
        # A stop, not a source failure; recorded before the entry settles.
        output.error("cancelled", "Interrupted")
        raise
    else:
        if report.entry is not None and report._reason is None:
            report.succeed()
    finally:
        # A single pass leaves its exception to name the error.
        if stream:
            report.close()
            output.publish_pass()


def watched(
    publish: Callable[[Any], bool],
    name: str,
    collections_path: str,
    *,
    stream: bool,
    workspace: Path | None = None,
) -> Callable[[Any], bool]:
    """A managed checkout's ``publish``, reported per pass."""

    def run(snapshot: Any) -> bool:
        with watch_pass(
            name, collections_path, stream=stream, workspace=workspace
        ) as report:
            done = publish(snapshot)
            if not done:
                report.fail("Checkout changed while indexing. Retry update.")
        return done

    return run


def warn_dropped(collections_path: str, listed: set[str]) -> None:
    """Warn about each collection on disk that a listing silently left out."""
    base = Path(collections_path)
    if not output.active() or not base.is_dir():
        return
    for child in sorted(base.iterdir()):
        if (
            child.name not in listed
            and not internal_collection_name(child.name)
            and not child.is_symlink()
            and (child / "manifest.json").is_file()
        ):
            output.warn(
                "collection_unavailable",
                f"Collection '{child.name}' is corrupt or unreadable",
            )


def _size(directory: Path) -> int:
    if not directory.is_dir() or directory.is_symlink():
        return 0
    return sum(
        path.lstat().st_size for path in directory.rglob("*") if not path.is_dir()
    )


def remove_collection(
    name: str,
    collections_path: str,
    found: Any,
    *,
    exists: Callable[..., bool],
    force: bool,
    clear: Callable[..., None],
    engine_kwargs: dict[str, Any],
) -> None:
    """``index remove`` under the envelope; it never removes without ``--force``."""
    if found is None and not exists(name, collections_path=collections_path):
        output.fail_collection(name)
    if not force:
        output.fail(
            "confirmation_required",
            "Removing needs confirmation; pass --force to remove.",
            "--force",
        )
    directory = Path(collections_path) / name
    freed = _size(directory)
    try:
        clear([name], collections_path=collections_path, **engine_kwargs)
    except CoreError as exc:
        # Unlisted but on disk means the manifest cannot be read.
        if found is not None:
            raise
        output.fail(
            "collection_unavailable",
            output.classify(exc)[1],
            "indexed index inspect",
        )
    output.set_data(
        {
            "name": name,
            "path": str(directory),
            "documents": getattr(found, "number_of_documents", None),
            "chunks": getattr(found, "number_of_chunks", None),
            "bytes_freed": freed,
        }
    )
