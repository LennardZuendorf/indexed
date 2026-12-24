"""Read bounded evidence from a local checkout, including deleted paths."""

import hashlib
import json
from pathlib import Path
import re
import subprocess

from indexed.connectors.files.files_document_reader import FilesDocumentReader
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import Attribution, BlameRange, Change, History, Revision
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


def _dirty_ranges(ctx: CheckoutContext, path: str) -> list[tuple[int, int, int]]:
    """New hunk start, inserted count and removed count relative to HEAD."""
    patch = _git(
        ctx,
        "diff",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        ctx.head,
        "--",
        path,
    )
    changes = []
    for match in re.finditer(
        rb"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", patch, re.MULTILINE
    ):
        removed = int(match[1] or 1)
        added = int(match[3] or 1)
        changes.append((int(match[2]) + (added == 0), added, removed))
    return changes


def read_blame(
    ctx: CheckoutContext,
    manifest: Path,
    spans: dict[str, list[tuple[int, int]]],
    prior: Attribution | None = None,
) -> Attribution:
    """Blame one pinned file at a time, excluding locally changed lines."""
    from indexed.utils.git_meta import porcelain_origins

    opts = json.loads(manifest.read_bytes())["reader"]
    reader = _reader(ctx, opts)
    shallow = _git(ctx, "rev-parse", "--is-shallow-repository").strip() == b"true"
    result = Attribution()
    reasons = set()
    if shallow:
        reasons.add("shallow")
        prior = None
    cached: dict[str, list[BlameRange]] = {}
    if prior:
        for record in prior.rows:
            cached.setdefault(record.new_path, []).append(record)
    dirty = set(
        _git(ctx, "diff", "--name-only", "--no-renames", "-z", ctx.head, "--")
        .decode()
        .split("\0")
    )
    committed = set(
        _git(
            ctx, "ls-tree", "-r", "-z", "--name-only", ctx.head, "--", ctx.source_path
        ).split(b"\0")
    )
    authors: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    blobs: dict[tuple[str, str], str] = {}
    paths = {
        (Path(ctx.source_path) / name).as_posix(): sorted(chunks)
        for name, chunks in spans.items()
    }
    checked: dict[str, bool] = {}

    def check(names: set[str]) -> None:
        selected = {
            name
            for name in names
            if not Path(name).is_absolute()
            and ".." not in Path(name).parts
            and not name.startswith('"')
            and _allowed(reader, ctx, name)
        }
        if reader._respect_gitignore and selected:
            ignored = _git(
                ctx,
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",
                paths=b"".join(name.encode() + b"\0" for name in selected),
            )
            selected.difference_update(ignored.decode().split("\0"))
        checked.update((name, name in selected) for name in names)

    def eligible(name: str) -> bool:
        if name not in checked:
            check({name})
        return checked[name]

    check(set(paths) | {r.old_path for records in cached.values() for r in records})
    rows = result.rows
    for path, chunks in sorted(paths.items()):
        source = ctx.root / path
        omissions = set()
        start_index = len(rows)
        try:
            if not eligible(path) or source.resolve() != source or not source.is_file():
                omissions.add("excluded")
                continue
            if path.encode() not in committed:
                omissions.add("uncommitted")
                continue
            content = source.read_bytes()
            content_hash = hashlib.sha256(content).hexdigest()
            mapping = hashlib.sha256(
                repr((ctx.head, chunks, path in dirty)).encode()
            ).hexdigest()
            stamp = content_hash, mapping
            records = cached.get(path, [])
            if (
                prior
                and prior.fingerprints.get(path) == stamp
                and all(eligible(record.old_path) for record in records)
            ):
                rows.extend(records)
                result.fingerprints[path] = stamp
                if path in prior.uncommitted:
                    omissions.add("uncommitted")
                continue
            current = content.replace(b"\r\n", b"\n").split(b"\n")
            raw = _git(
                ctx,
                "-c",
                "core.quotePath=false",
                "blame",
                "--no-textconv",
                "--line-porcelain",
                ctx.head,
                "--",
                path,
            )
            origins = {
                int(row["final"]): (row, text)
                for row, text in porcelain_origins(raw.replace(b"\r\n", b"\n"))
            }
            changes = _dirty_ranges(ctx, path) if path in dirty else []
            if changes:
                omissions.add("uncommitted")
            for lo, hi in chunks:
                previous = None
                for n in range(lo, min(hi, len(current)) + 1):
                    offset = 0
                    for start, added, removed in changes:
                        if n < start:
                            break
                        if n < start + added:
                            offset = None
                            break
                        offset += removed - added
                    if offset is None:
                        continue
                    item = origins.get(n + offset)
                    if not item or item[1] != current[n - 1]:
                        omissions.add("uncommitted")
                        continue
                    row, _ = item
                    if shallow and "boundary" in row:
                        continue
                    name = row["filename"]
                    if not eligible(name):
                        omissions.add("excluded")
                        continue
                    original = int(row["original"])
                    sha = row["commit"]
                    if sha not in parents:
                        # Blame honors the working tree's .mailmap. Read the raw author instead.
                        lineage, author = (
                            _git(
                                ctx,
                                "log",
                                "-1",
                                "--no-show-signature",
                                "--format=%P%x00%an",
                                sha,
                                "--",
                            )
                            .decode()
                            .rstrip("\n")
                            .split("\0")
                        )
                        authors[sha] = redact_email(author)[:256]
                        parents[sha] = lineage.partition(" ")[0] or None
                    if (sha, name) not in blobs:
                        blobs[sha, name] = (
                            _git(ctx, "rev-parse", "--verify", f"{sha}:{name}")
                            .decode()
                            .strip()
                        )
                    if (
                        previous
                        and previous.commit == sha
                        and previous.old_path == name
                        and previous.original_end + 1 == original
                        and previous.end_line + 1 == n
                    ):
                        previous.end_line = n
                        previous.original_end = original
                    else:
                        previous = BlameRange(
                            author=authors[sha],
                            author_time=int(row["author-time"]),
                            message=redact_email(row["summary"])[:256],
                            commit=sha,
                            parent=parents[sha],
                            blob=blobs[sha, name],
                            old_path=name,
                            new_path=path,
                            original_start=original,
                            original_end=original,
                            start_line=n,
                            end_line=n,
                            excerpt="",
                        )
                        rows.append(previous)
                    if len(previous.excerpt) < 512:
                        previous.excerpt = (
                            previous.excerpt
                            + ("\n" if n > previous.start_line else "")
                            + current[n - 1].decode("utf-8")
                        )[:512]
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            del rows[start_index:]
            omissions.add("blame_unavailable")
        else:
            result.fingerprints[path] = (
                (content_hash, "") if "excluded" in omissions else stamp
            )
        finally:
            if "uncommitted" in omissions:
                result.uncommitted.append(path)
            reasons.update(omissions)
    result.omissions = sorted(reasons)
    return result
