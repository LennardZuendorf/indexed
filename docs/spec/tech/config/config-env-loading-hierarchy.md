---
type: tech
updated: 2026-12-31
applies: "src/indexed/config/**"
---

# .env Loading Hierarchy

`config/store.py` parses each `.env` with `dotenv_values(interpolate=False)` and sets a
name only if `os.environ` does not have it: the first source wins, and real environment
variables are never overridden.

## Files

One store read in a resolved mode loads, in order:

| Order | Source | When |
|---|---|---|
| 1 | `~/.indexed/.env` (global mode) or `./.indexed/.env` (local mode) | always |
| 2 | `./.env` | always |
| 3 | `~/.indexed/.env` | local mode under an `indexed.toml` |

Without `--local`, `ConfigService` first reads the stored mode preference
through a global-mode read. The global `.env`, then `./.env`, are therefore loaded before
`./.indexed/.env`, with or without an `indexed.toml`, and win over it.

Where an `indexed.toml` applies, typed secrets (the `init` prompt, `config set`,
`index create`) are saved to `~/.indexed/.env`, never `./.indexed/.env`.

## What a file may set

Only `~/.indexed/.env` may set any variable. Every other `.env` can arrive with a cloned
repository, and a variable such as `PATH`, `LD_PRELOAD` or `HTTPS_PROXY` would run its code
in a later subprocess or redirect a token. Such a file may set only:

- the credentials in `config/source_declarations.CREDENTIAL_ENV_VARS`: `GITHUB_TOKEN`,
  `ATLASSIAN_EMAIL`, `ATLASSIAN_TOKEN`, `JIRA_TOKEN`, `JIRA_LOGIN`, `JIRA_PASSWORD`,
  `CONF_TOKEN`, `CONF_LOGIN`, `CONF_PASSWORD`, `OUTLINE_API_TOKEN`, `NOTION_TOKEN`;
- `HF_TOKEN`;
- `INDEXED__*`, except `INDEXED__SOURCES__*` and `INDEXED__DEVELOPER__*`.

Names are matched exactly. Any other name is ignored and warned about once per file,
without its value.

Even these are refused from every such file when they would choose a remote destination
or carry a remote backend's key (`config/trust.py`): `INDEXED__CORE__V2__EMBEDDING*` and
`INDEXED__CORE__V2__STORAGE*`, `INDEXED_*` names ending in `KEY`, `PASSWORD`, `TOKEN` or
`SECRET`, and names with a remote SDK prefix (`OPENAI_`, `QDRANT_`, `PG*`, ...). Only
`~/.indexed/.env` and the process environment supply remote settings and keys. In local
mode, `~/.indexed/.env` contributes its protected names before `./.indexed/.env`.
Protected names include `INDEXED__SOURCES__*` variables that choose a
connector host, API URL or TLS verification.

`INDEXED__*` variables, from a file or the real environment, are mapped into the TOML
config dict separately.
