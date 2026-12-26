"""What ``install <host>`` planned or applied, for ``--output json``."""

from __future__ import annotations

from typing import Any, Sequence

from . import output


def start(host: str, *, remove: bool, dry_run: bool) -> None:
    if not output.active():
        return
    entry = {
        "host": host,
        "action": "remove" if remove else "install",
        "dry_run": dry_run,
        "changes": [],
    }
    data = output.data()
    # A bare `install` runs several hosts in one document.
    if "hosts" in data:
        data["hosts"].append(entry)
    elif "host" in data:
        output.set_data({"hosts": [data, entry]})
    else:
        output.set_data(entry)


def _current() -> dict[str, Any]:
    data = output.data()
    return data["hosts"][-1] if "hosts" in data else data


def changes(planned: Sequence[Any]) -> None:
    """Paths and actions only: the files may hold credentials."""
    if output.active():
        # The server entry and the plugin report one after the other.
        _current().setdefault("changes", []).extend(
            {"label": c.label, "path": str(c.path), "action": c.action} for c in planned
        )


def hook_trust(state: str) -> None:
    if output.active():
        _current()["hook_trust"] = state
