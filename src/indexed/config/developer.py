"""Opt-in developer evidence."""

from pydantic import BaseModel


class DeveloperConfig(BaseModel):
    history: bool = False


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
