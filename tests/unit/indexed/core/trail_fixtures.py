"""A real Git repository, its managed collection and wire-shaped link documents."""

import json
from pathlib import Path

from indexed.cli import links_wiring
from indexed.config.checkout_generations import initialize_checkout, refresh_checkout
from indexed.config.developer import DeveloperConfig
from indexed.connectors.github.links import document_links
from indexed.core.v2.links_store import write_links
from tests.conftest import run_git

REPO = "github.com/o/r"


def item(number: int, repo: str = REPO) -> str:
    return f"item|{repo}|{number}"


def issue(
    number: int, repo: str = "o/r", body: str = "", state: str = "CLOSED"
) -> dict:
    url = f"https://github.com/{repo}/issues/{number}"
    raw = {
        "kind": "issue",
        "id": f"{repo}#{number}",
        "url": url,
        "title": f"Issue {number}",
        "state": state,
        "modifiedTime": "2026-12-01T00:00:00Z",
        "body": body,
        "comments": [],
    }
    return {"id": url, "links": document_links(raw, "github.com")}


def pull(
    number: int,
    *,
    repo: str = "o/r",
    body: str = "",
    merge: str | None = None,
    commits: tuple[str, ...] = (),
    files: tuple[str, ...] = (),
    closes: tuple[tuple[str, int], ...] = (),
    capped: tuple[str, ...] = (),
) -> dict:
    def connection(name: str, nodes: list) -> dict:
        return {"nodes": nodes, "pageInfo": {"hasNextPage": name in capped}}

    url = f"https://github.com/{repo}/pull/{number}"
    raw = {
        "kind": "pull_request",
        "id": f"{repo}#{number}",
        "url": url,
        "title": f"PR {number}",
        "state": "MERGED" if merge else "OPEN",
        "modifiedTime": "2026-12-02T00:00:00Z",
        "body": body,
        "comments": [],
        "merged": merge is not None,
        "mergeCommit": {"oid": merge} if merge else None,
        "commits": connection("commits", [{"commit": {"oid": c}} for c in commits]),
        "files": connection("files", [{"path": p} for p in files]),
        "closingIssuesReferences": connection(
            "closingIssuesReferences",
            [{"number": n, "repository": {"nameWithOwner": r}} for r, n in closes],
        ),
    }
    return {"id": url, "links": document_links(raw, "github.com")}


def ticket(host: str, key: str) -> dict:
    """A tracker document shaped as the Jira converter writes it."""
    url = f"https://{host}/browse/{key}"
    node = {
        "id": f"ticket|{host}|{key}",
        "title": f"{key} on {host}",
        "state": "unknown",
        "url": url,
        "updated_at": "2026-12-01T00:00:00Z",
    }
    links = {"node": node, "keys": [f"ticket||{key}"], "refs": [], "truncated": []}
    return {"id": url, "links": links}


class World:
    """One repository and one collections store."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.repo = root / "repo"
        self.store = root / "store"
        self.repo.mkdir()
        self.store.mkdir()
        run_git(self.repo, "init", "-q", "-b", "main")
        self.history(True, monkeypatch)

    @staticmethod
    def history(enabled: bool, monkeypatch) -> None:
        config = DeveloperConfig(history=enabled)
        monkeypatch.setattr(links_wiring, "get_developer_config", lambda: config)

    def commit(self, message: str, files: dict[str, str]) -> str:
        for name, text in files.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "--allow-empty", "-m", message)
        return run_git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def collection(self, name: str, documents: list[dict], *, previous=None) -> None:
        path = self.store / name
        path.mkdir(exist_ok=True)
        (path / "manifest.json").write_text(json.dumps({"reader": {}}))
        write_links(
            path / "storage",
            path / "storage" if previous else None,
            documents,
            [],
            created=previous is None,
        )

    def code(
        self,
        name: str = "code",
        *,
        repo: Path | None = None,
        source: str = ".",
        reader: dict | None = None,
        documents: list[dict] | None = None,
    ) -> None:
        """Create (or refresh) a managed code collection for ``repo``."""
        repo = repo or self.repo

        def build(context, target: Path, previous: Path | None) -> dict:
            target.mkdir(parents=True, exist_ok=True)
            options = {"basePath": str(context.root / source), **(reader or {})}
            (target / "manifest.json").write_text(json.dumps({"reader": options}))
            write_links(target / "storage", None, documents or [], [], created=True)
            return {}

        path = self.store / name
        if (path / ".checkout-index").exists():
            refresh_checkout(repo, path, build)
            return
        path.mkdir()
        options = {"basePath": str(repo / source)}
        (path / "manifest.json").write_text(json.dumps({"reader": options}))
        initialize_checkout(repo, path, build)

    def trail(
        self,
        path: str = "a.py",
        start: int = 1,
        end: int | None = None,
        *,
        names: tuple[str, ...] = ("code", "gh"),
        collection: str = "code",
        repo: Path | None = None,
    ) -> dict:
        return links_wiring.build_trail(
            names,
            str(self.store),
            repo or self.repo,
            collection,
            path,
            start,
            end or start,
        )


def codes(payload: dict) -> list[str]:
    return [gap["code"] for gap in payload["gaps"]]


def hops(payload: dict, relation: str | None = None) -> list[tuple[str, str, str]]:
    return [
        (hop["from"], hop["relation"], hop["to"])
        for hop in payload["hops"]
        if relation in (None, hop["relation"])
    ]
