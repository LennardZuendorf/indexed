---
type: tech
updated: 2026-12-27
applies: "src/indexed/connectors/**"
---

# Implemented Connectors

| Connector | Location | Protocol | Auth |
|-----------|----------|----------|------|
| **FileSystemConnector** | `.../connectors/files/` | Local FS | None |
| **JiraCloudConnector** | `.../connectors/jira/` | REST API | Email + Token |
| **JiraConnector** (Server/DC) | `.../connectors/jira/` | REST API | Token, or login + password |
| **ConfluenceCloudConnector** | `.../connectors/confluence/` | REST API | Email + Token |
| **ConfluenceConnector** (Server/DC) | `.../connectors/confluence/` | REST API | Token, or login + password |
| **OutlineConnector** | `.../connectors/outline/` | REST API | Bearer token |
| **NotionConnector** | `.../connectors/notion/` | REST API (`notion-client`) | Integration token |
| **GitHubConnector** | `.../connectors/github/` | GraphQL API | Token (or `gh auth token`) |

(All paths under `src/indexed/connectors/`.)

Git history is not a registry connector: `connectors/git_history.py` reads a files
checkout when `developer.history` is on.
