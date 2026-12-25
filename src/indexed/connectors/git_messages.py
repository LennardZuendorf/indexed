"""Read the messages of named commits, emails redacted."""

import re

from indexed.connectors.git_history import _git
from indexed.protocols.developer import CheckoutContext
from indexed.utils.git_meta import redact_email


def read_messages(ctx: CheckoutContext, shas: list[str]) -> dict[str, str]:
    """``{sha: message}`` for full object names in ``ctx``'s repository."""
    if not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha) for sha in shas):
        raise ValueError("Invalid commit id")
    if not shas:
        return {}
    fields = (
        _git(
            ctx,
            "log",
            "--no-walk=unsorted",
            "--no-show-signature",
            "-z",
            "--format=%H%x00%B",
            *shas,
            "--",
        )
        .decode("utf-8", "replace")
        .split("\0")
    )
    return {
        sha: redact_email(message).strip()
        for sha, message in zip(fields[::2], fields[1::2], strict=False)
    }
