#!/usr/bin/env python
"""Capture the pinned snapshot behind ``eval/links``.

The default run reads issues, pull requests and their comments by REST and pins
the code revision. ``--graphql`` only adds the raw GraphQL pages (closing
references, commits, files); it needs a token, so the repository owner runs it:

    GH_TOKEN=... uv run python scripts/capture_links_snapshot.py --graphql

Both go through ``gh api``. Re-running the default capture changes the data the
gold set and baseline were measured on.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = "LennardZuendorf/indexed"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "links" / "snapshot"
CODE = "src/indexed"

_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)

_PAGE_INFO = "pageInfo { hasNextPage endCursor }"
#: Each nested list: its page size and the fields kept per node.
CONNECTIONS = {
    "closingIssuesReferences": (50, "nodes { number repository { nameWithOwner } }"),
    "commits": (100, "totalCount nodes { commit { oid } }"),
    "files": (100, "nodes { path }"),
}


def _selection(name: str, after: str = "") -> str:
    size, fields = CONNECTIONS[name]
    return f"{name}(first: {size}{after}) {{ {_PAGE_INFO} {fields} }}"


GRAPHQL_QUERY = f"""
query Links($owner: String!, $name: String!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(first: 20, after: $after, orderBy: {{field: CREATED_AT, direction: ASC}}) {{
      {_PAGE_INFO}
      nodes {{
        number merged baseRefName mergeCommit {{ oid }}
        {" ".join(_selection(name) for name in CONNECTIONS)}
      }}
    }}
  }}
}}
"""


def _inner_query(name: str) -> str:
    """One further page of one nested list of one pull request."""
    return f"""
query More($owner: String!, $name: String!, $number: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{ {_selection(name, ", after: $after")} }}
  }}
}}
"""


def redact(text: str) -> str:
    """Email addresses never enter the committed snapshot."""
    return _EMAIL.sub("<email>", text)


def _gh(*args: str) -> Any:
    try:
        out = subprocess.run(["gh", "api", *args], capture_output=True, check=True)
    except subprocess.CalledProcessError as error:
        reason = error.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"gh api failed: {reason}") from error
    return json.loads(out.stdout)


def _git(*args: str) -> str:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True)
    return out.stdout.decode("utf-8")


def _pages(path: str) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        joiner = "&" if "?" in path else "?"
        batch = _gh(f"{path}{joiner}per_page=100&page={page}")
        rows.extend(batch)
        if len(batch) < 100:
            return rows
        page += 1


def build_items(
    issues: list[dict], pulls: list[dict], comments: list[dict]
) -> tuple[list[dict], dict[str, int]]:
    """One record per issue or PR; automated comments are counted, not kept."""
    by_pull = {pull["number"]: pull for pull in pulls}
    dropped: Counter[str] = Counter()
    threads: dict[int, list[dict]] = {}
    for comment in sorted(comments, key=lambda c: c["id"]):
        user = comment.get("user") or {}
        if user.get("type") == "Bot":
            dropped[user["login"]] += 1
            continue
        number = int(comment["issue_url"].rsplit("/", 1)[1])
        threads.setdefault(number, []).append(
            {
                "id": comment["id"],
                "url": comment["html_url"],
                "author": user.get("login"),
                "body": redact(comment.get("body") or ""),
                "created_at": comment["created_at"],
            }
        )
    items = []
    for issue in sorted(issues, key=lambda i: i["number"]):
        number = issue["number"]
        pull = by_pull.get(number)
        state = "merged" if pull and pull.get("merged_at") else issue["state"]
        item = {
            "number": number,
            "kind": "pull_request" if pull else "issue",
            "title": redact(issue["title"]),
            "body": redact(issue.get("body") or ""),
            "state": state,
            "labels": [label["name"] for label in issue.get("labels", [])],
            "author": (issue.get("user") or {}).get("login"),
            "url": issue["html_url"],
            "updated_at": issue["updated_at"],
            "comments": threads.get(number, []),
        }
        if pull:
            item["base_ref"] = pull["base"]["ref"]
            item["merge_commit_sha"] = (
                pull.get("merge_commit_sha") if pull.get("merged_at") else None
            )
        items.append(item)
    return items, dict(sorted(dropped.items()))


def code_files(revision: str) -> dict[str, dict]:
    """Pin the code by blob id; the bytes stay in git, not in the snapshot."""
    files = {}
    for row in _git("ls-tree", "-r", revision, "--", CODE).splitlines():
        meta, path = row.split("\t", 1)
        if not path.endswith(".py"):
            continue
        blob = meta.split()[2]
        lines = len(_git("cat-file", "blob", blob).splitlines())
        files[path] = {"blob": blob, "lines": lines}
    return files


def capture_rest(repo: str, out: Path, revision: str) -> dict:
    sha = _git("rev-parse", f"{revision}^{{commit}}").strip()
    items, dropped = build_items(
        _pages(f"repos/{repo}/issues?state=all"),
        _pages(f"repos/{repo}/pulls?state=all"),
        _pages(f"repos/{repo}/issues/comments"),
    )
    out.mkdir(parents=True, exist_ok=True)
    with (out / "items.jsonl").open("w", encoding="utf-8") as handle:
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
    meta = {
        "schema": "indexed.eval.links-snapshot.v1",
        "repo": repo,
        "code_revision": sha,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": dict(sorted(Counter(item["kind"] for item in items).items())),
        "comments_kept": sum(len(item["comments"]) for item in items),
        "bot_comments_dropped": dropped,
        "files": code_files(sha),
    }
    text = json.dumps(meta, indent=1, sort_keys=True) + "\n"
    (out / "meta.json").write_text(text, encoding="utf-8")
    return meta


def _send(query: str, variables: dict) -> dict:
    args = ["graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        if value is not None:
            # -F sends a number as a number; -f keeps a cursor a string.
            args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    return _gh(*args)


def capture_graphql(
    repo: str, out: Path, post: Callable[[str, dict], dict] = _send
) -> int:
    """Store every raw response page, nested ones too; return how many."""
    owner, name = repo.split("/")
    out.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".graphql-", dir=out))
    count = 0

    def fetch(filename: str, query: str, variables: dict) -> dict:
        nonlocal count
        payload = post(query, {"owner": owner, "name": name, **variables})
        if payload.get("errors"):
            raise RuntimeError(f"GraphQL errors: {payload['errors']}")
        text = redact(json.dumps(payload, indent=1, sort_keys=True)) + "\n"
        (staging / filename).write_text(text, encoding="utf-8")
        count += 1
        return payload["data"]["repository"]

    def follow(node: dict, connection: str) -> None:
        number, info, page = node["number"], node[connection]["pageInfo"], 0
        while info["hasNextPage"]:
            page += 1
            data = fetch(
                f"pr-{number}-{connection}-{page:03d}.json",
                _inner_query(connection),
                {"number": number, "after": info["endCursor"]},
            )
            info = data["pullRequest"][connection]["pageInfo"]

    try:
        after: str | None = None
        outer = 0
        while True:
            outer += 1
            filename = f"pulls-{outer:03d}.json"
            pulls = fetch(filename, GRAPHQL_QUERY, {"after": after})["pullRequests"]
            for node in pulls["nodes"]:
                for connection in CONNECTIONS:
                    follow(node, connection)
            if not pulls["pageInfo"]["hasNextPage"]:
                break
            after = pulls["pageInfo"]["endCursor"]
        # Swap only a complete capture in, so no page of an older run survives.
        target = out / "graphql"
        shutil.rmtree(target, ignore_errors=True)
        staging.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--rev", default="origin/main")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--graphql", action="store_true")
    args = parser.parse_args()
    if args.graphql:
        print(f"wrote {capture_graphql(args.repo, args.out)} GraphQL pages")
        return 0
    meta = capture_rest(args.repo, args.out, args.rev)
    size = sum(p.stat().st_size for p in args.out.rglob("*") if p.is_file())
    print(f"{meta['items']} at {meta['code_revision'][:12]}, {size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
