"""Read bounded evidence from a local checkout, including deleted paths."""

import hashlib
import json
from pathlib import Path
import re
import subprocess

from indexed.connectors.files.files_document_reader import FilesDocumentReader
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import Change, History, Revision
from indexed.utils.git_meta import _env, redact_email

LIMITS = {"commits": 100, "paths": 20, "bytes": 8192}


def _git(ctx: CheckoutContext, *args: str, paths: bytes | None = None) -> bytes:
    flags = [] if paths is not None else ["--literal-pathspecs"]
    result = subprocess.run(
        ["git", "--no-replace-objects", *flags, *args],
        cwd=ctx.root,
        env=_env(),
        input=paths,
        capture_output=True,
        timeout=15,
    )
    if result.returncode and not (paths is not None and result.returncode == 1):
        raise ValueError("Git history unavailable")
    return result.stdout


def _allowed(reader: FilesDocumentReader, ctx: CheckoutContext, path: str) -> bool:
    try:
        relative = Path(path).relative_to(ctx.source_path).as_posix()
    except ValueError:
        return False
    return (
        not reader._is_relative_excluded(relative)
        and reader._is_file_included(relative)
        and not reader._is_file_negated(relative)
    )


def _changes(ctx: CheckoutContext, row: Revision, reader: FilesDocumentReader) -> None:
    revs = [row.parent, row.commit] if row.parent else ["--root", row.commit]
    args = [
        "diff-tree",
        "--no-commit-id",
        "-r",
        "-M",
        "--no-ext-diff",
        "--no-textconv",
        *revs,
        "--",
    ]
    raw = _git(ctx, "--no-pager", *args[:1], "--no-abbrev", "--raw", "-z", *args[1:])
    fields = iter(raw.rstrip(b"\0").decode().split("\0"))
    for entry in fields:
        if not entry:
            continue
        modes, new_mode, old, new, action = entry.split()
        path = next(fields)
        target = next(fields) if action.startswith("R") else path
        if not all(_allowed(reader, ctx, p) for p in {path, target}):
            continue
        if len(row.changes) >= LIMITS["paths"]:
            row.omissions.append("path_limit")
            break
        row.changes.append(
            Change(
                old_path=None if action == "A" else path,
                new_path=None if action == "D" else target,
                old_blob=old,
                new_blob=new,
                diff="",
                omission="non_file"
                if any(m.startswith(("12", "16")) for m in (modes[1:], new_mode))
                else "",
            )
        )
    if not row.changes:
        return
    selected = {p for c in row.changes for p in (c.old_path, c.new_path) if p}
    if reader._respect_gitignore:
        ignored = _git(
            ctx,
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
            paths=b"".join(p.encode() + b"\0" for p in selected),
        )
        denied = set(ignored.decode().split("\0"))
        if denied & selected:
            row.omissions.append("ignored")
        row.changes = [
            c
            for c in row.changes
            if c.old_path not in denied and c.new_path not in denied
        ]
    ordinary = [c for c in row.changes if not c.omission]
    if not ordinary:
        return
    paths = sorted({p for c in ordinary for p in (c.old_path, c.new_path) if p})
    patch = _git(
        ctx, "diff-tree", "--no-color", "--full-index", "-U0", *args[1:], *paths
    )
    chunks = re.split(rb"(?m)^diff --git ", patch)[1:]
    if len(chunks) != len(ordinary):
        raise ValueError("ambiguous path mapping")
    for item, chunk in zip(ordinary, chunks, strict=True):
        if b"\nBinary files " in chunk:
            item.omission = "binary"
            continue
        if (
            item.old_blob != item.new_blob
            and f"index {item.old_blob}..{item.new_blob}".encode() not in chunk
        ):
            raise ValueError("wrong blob mapping")
        diff = b"diff --git " + chunk
        if len(diff) > LIMITS["bytes"]:
            item.omission = "truncated"
        item.diff = diff[: LIMITS["bytes"]].decode("utf-8", "ignore")


def _reader(context: CheckoutContext, opts: dict) -> FilesDocumentReader:
    return FilesDocumentReader(
        str(context.root / context.source_path),
        include_patterns=opts.get("includePatterns"),
        exclude_patterns=opts.get("excludePatterns"),
        excluded_dirs=opts.get("excludedDirs"),
        respect_gitignore=opts.get("respectGitignore", True),
    )


def read_history(
    context: CheckoutContext, watermark: History | None, *, manifest: Path | None = None
) -> History:
    """Refresh only missing revisions inside the latest first-parent window."""
    opts = json.loads(manifest.read_bytes())["reader"] if manifest else {}
    reader = _reader(context, opts)
    policy = hashlib.sha256(
        json.dumps([opts, context.source_path, LIMITS], sort_keys=True).encode()
    ).hexdigest()
    result = History(
        context=context, policy=policy, commits=[], omissions=[], limits=LIMITS
    )
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", context.head):
        raise ValueError("Invalid history revision")
    shallow = _git(context, "rev-parse", "--is-shallow-repository").strip() == b"true"
    if shallow:
        result.omissions.append("shallow")
    reusable = {}
    if (
        watermark
        and watermark.policy == policy
        and watermark.context.repository_id == context.repository_id
        and not shallow
        and "shallow" not in watermark.omissions
    ):
        reusable = {
            c.commit: c
            for c in watermark.commits
            if not {"diff_unavailable", "ignored"}.intersection(c.omissions)
        }
    if reusable and reader._respect_gitignore:
        paths = {
            p
            for row in reusable.values()
            for change in row.changes
            for p in (change.old_path, change.new_path)
            if p
        }
        if paths:
            ignored = _git(
                context,
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",
                paths=b"".join(p.encode() + b"\0" for p in paths),
            )
            if ignored:
                reusable.clear()
    fields = (
        _git(
            context,
            "log",
            "--first-parent",
            f"-{LIMITS['commits'] + 1}",
            "-z",
            "--format=%H%x00%P%x00%an%x00%B",
            context.head,
            "--",
        )
        .decode("utf-8", "replace")
        .split("\0")
    )
    for i in range(0, len(fields) - 1, 4):
        if len(result.commits) == LIMITS["commits"]:
            result.omissions.append("commit_limit")
            break
        sha, parents, author, message = fields[i : i + 4]
        if sha in reusable:
            reusable[sha].author = redact_email(reusable[sha].author)
            reusable[sha].message = redact_email(reusable[sha].message)
            result.commits.append(reusable[sha])
            continue
        row = Revision(
            commit=sha,
            parent=parents.split()[0] if parents else None,
            author=redact_email(author)[:256],
            message=redact_email(message)[:2048].strip(),
            changes=[],
            omissions=[],
        )
        if " " in parents:
            row.omissions.append("merge")
        if len(message) > 2048:
            row.omissions.append("message_truncated")
        if not (shallow and not parents):
            try:
                _changes(context, row, reader)
            except (OSError, ValueError, subprocess.TimeoutExpired, StopIteration):
                row.changes.clear()
                row.omissions.append("diff_unavailable")
        result.commits.append(row)
    return result
