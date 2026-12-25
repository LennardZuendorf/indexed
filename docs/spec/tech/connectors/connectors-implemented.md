---
type: tech
updated: 2026-12-24
applies: "src/indexed/connectors/**"
---

# Implemented Connectors

| Connector | Location | Protocol | Auth |
|-----------|----------|----------|------|
| **FileSystemConnector** | `.../connectors/files/` | Local FS | None |
| **JiraCloudConnector** | `.../connectors/jira/` | REST API | Email + Token |
| **JiraServerConnector** | `.../connectors/jira/` | REST API | Email + Token |
| **ConfluenceCloudConnector** | `.../connectors/confluence/` | REST API | Email + Token |
| **ConfluenceServerConnector** | `.../connectors/confluence/` | REST API | Email + Token |
| **OutlineConnector** | `.../connectors/outline/` | REST API | Bearer token |
| **NotionConnector** | `.../connectors/notion/` | REST API (`notion-client`) | Integration token |
| **SlackConnector** | `.../connectors/slack/` | REST API (`httpx`, Web API) | App token (`SLACK_TOKEN`) |

(All paths under `src/indexed/connectors/`.)
