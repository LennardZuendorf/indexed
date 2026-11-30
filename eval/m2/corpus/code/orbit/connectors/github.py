"""GitHub issue reader used by the sync pipeline."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Issue:
    """One issue or pull request, already sanitized by the reader."""

    number: int
    title: str
    body: str
    state: str
    url: str


class GitHubIssuesReader:
    """Read issues through the REST API, one page at a time.

    The reader never runs during a test: recorded fixtures in the issue shape
    are converted by ``GitHubDocumentConverter`` instead, so the suite has no
    network dependency.
    """

    def __init__(self, client, *, owner: str, repo: str, per_page: int = 50) -> None:
        self.client = client
        self.owner = owner
        self.repo = repo
        self.per_page = per_page

    def get_number_of_documents(self) -> int:
        return self.client.count_issues(self.owner, self.repo)

    def read_all_documents(self):
        """Yield issues page by page, following the ``Link`` header."""
        page = 1
        while True:
            batch = self.client.issues(
                self.owner, self.repo, page=page, per_page=self.per_page
            )
            if not batch:
                return
            for raw in batch:
                yield {
                    "id": f"{self.owner}/{self.repo}#{raw['number']}",
                    "url": raw["html_url"],
                    "modifiedTime": raw["updated_at"],
                    "title": raw["title"],
                    "body": raw.get("body") or "",
                    "state": raw["state"].upper(),
                    "kind": "issue",
                }
            page += 1

    def get_reader_details(self) -> dict:
        return {"type": "github", "owner": self.owner, "repo": self.repo}
