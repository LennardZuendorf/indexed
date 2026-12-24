"""Opt-in developer evidence and local language providers."""

import os
from pydantic import BaseModel

# Captured before ConfigService can import checkout-controlled dotenv values.
_ENV = {
    k: os.environ[k]
    for k in (
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
        "USERPROFILE",
        "TEMP",
        "TMP",
    )
    if k in os.environ
}
_SERVERS = {
    lang: os.environ.get(f"INDEXED__DEVELOPER__{lang.upper()}_SERVER", "")
    for lang in ("python", "typescript")
}


def provider_environment() -> dict[str, str]:
    return _ENV.copy()


def provider_executable(language: str) -> str:
    return _SERVERS.get(language, "")


class DeveloperConfig(BaseModel):
    history: bool = False
    semantic_history: bool = False


def get_developer_config() -> DeveloperConfig:
    from indexed.config import get_config
    from indexed.config.errors import ConfigValidationError

    try:
        return get_config().bind().get(DeveloperConfig)
    except ConfigValidationError as exc:
        if exc.path == "developer":
            raise
        return DeveloperConfig()
    except KeyError:
        return DeveloperConfig()
