"""App-facing controls for the optional local search process."""

from __future__ import annotations

from typing import Any

from loguru import logger


def runtime_model(model: str | None = None, *, control: bool = False) -> str | None:
    from indexed.config import get_config
    from indexed.config.path_utils import get_by_path
    from indexed.core.facade_config import RuntimeConfig
    from indexed.core.model_cache import _model_repo_id
    from indexed.core.v2.config_models import CoreV2EmbeddingConfig

    try:
        settings = get_config().load_raw()
        # A worker started before disabling sharing must still be stoppable.
        if (
            not control
            and not RuntimeConfig.model_validate(settings.get("runtime", {})).enabled
        ):
            return None
        config = CoreV2EmbeddingConfig.model_validate(
            get_by_path(settings, "core.v2.embedding", {})
        )
        if not control and config.provider != "local":
            return None
        configured = _model_repo_id(config.model_name)
        if model and _model_repo_id(model) != configured:
            return None
        return configured
    except Exception as exc:
        logger.debug("Shared search configuration unavailable: {}", type(exc).__name__)
        return None


def start_runtime(
    collections_path: str | None = None, model: str | None = None
) -> None:
    """Start warming without blocking a client's protocol handshake."""
    selected = runtime_model(model)
    if selected:
        from indexed.core import runtime_transport
        from indexed.core.v2._common import collections_base

        try:
            runtime_transport.start(
                collections_base(collections_path).absolute(), selected
            )
        except OSError as exc:
            logger.debug("Shared search unavailable: {}", type(exc).__name__)


def runtime_status(collections_path: str | None = None) -> dict[str, Any]:
    from indexed.core import runtime_transport
    from indexed.core.v2._common import collections_base

    model = runtime_model(control=True)
    if model is None:
        return {"running": False, "ready": False, "pid": None, "searches": 0}
    return runtime_transport.status(
        collections_base(collections_path).absolute(), model
    )


def stop_runtime(collections_path: str | None = None) -> bool:
    from indexed.core import runtime_transport
    from indexed.core.v2._common import collections_base

    model = runtime_model(control=True)
    return model is not None and runtime_transport.stop(
        collections_base(collections_path).absolute(), model
    )
