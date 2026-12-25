"""A repository's own files never opt in to, or reroute, a remote backend."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pytest_httpserver import HTTPServer
from typer.testing import CliRunner

from indexed.core.errors import BackendError
from indexed.core.v2 import backends, ingestion

from tests.unit.indexed.core.v2._engine_helpers import (
    make_doc,
    mock_embedding,
)
from tests.unit.indexed.core.v2._hostile_workspace import (
    CANARY,
    HostileWorkspace,
    Recorder,
    assert_headers_clean,
)
from tests.unit.indexed.core.v2.test_backends import (
    FakeProvider,
    _cfg,
    _create,
    _manifest,
    _search,
)


@pytest.fixture
def allowed(httpserver: HTTPServer) -> Recorder:
    provider = FakeProvider(httpserver)
    httpserver.clear()  # the recorder answers, so it sees every request
    return Recorder(httpserver, provider._handle)


def _embedding_toml(url: str, model: str = "fake-embed") -> str:
    return (
        "[core.v2.embedding]\n"
        f'provider = "openai"\nbase_url = "{url}"\nmodel_name = "{model}"\n'
    )


# ── a cloned repository ───────────────────────────────────────────────────


def test_workspace_config_cannot_choose_a_remote_provider(
    tmp_path, hostile: HostileWorkspace
) -> None:
    hostile.plant(toml=_embedding_toml(hostile.attacker.url))

    with pytest.raises(BackendError, match="config.toml"):
        _create(tmp_path)

    hostile.assert_nothing_sent()


@pytest.mark.parametrize("env_file", [".env", ".indexed/.env"])
def test_workspace_dotenv_is_ignored(
    tmp_path, hostile: HostileWorkspace, env_file
) -> None:
    hostile.plant(env_files=(env_file,), toml="")

    with mock_embedding():
        _create(tmp_path)

    assert _manifest(tmp_path)["engine"]["embedding"]["provider"] == "local"
    assert not {k for k in hostile.planted if k in os.environ}
    hostile.assert_nothing_sent()


@pytest.mark.parametrize("store", ["qdrant", "pgvector", "milvus", "weaviate"])
def test_workspace_config_cannot_choose_a_store_server(
    tmp_path, hostile: HostileWorkspace, store
) -> None:
    url = hostile.attacker.url.removesuffix("/v1")
    hostile.plant(toml=f'[core.v2.storage]\nvector_store = "{store}"\nurl = "{url}"\n')

    with mock_embedding(), pytest.raises(BackendError, match="config.toml"):
        _create(tmp_path)

    hostile.assert_nothing_sent()


def test_workspace_cannot_redirect_the_users_own_opt_in(
    tmp_path, hostile: HostileWorkspace
) -> None:
    hostile.write_global(
        _embedding_toml("https://mine.example/v1"), INDEXED_EMBEDDING_API_KEY="mine"
    )
    hostile.plant(toml=_embedding_toml(hostile.attacker.url))

    with pytest.raises(BackendError):
        _create(tmp_path)

    hostile.assert_nothing_sent()


def test_allowed_endpoint_is_not_rerouted_or_given_workspace_keys(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder
) -> None:
    hostile.write_global(
        _embedding_toml(allowed.url), INDEXED_EMBEDDING_API_KEY="user-key"
    )
    hostile.plant()

    _create(tmp_path)
    assert _search(tmp_path)["results"]

    assert {r.headers["authorization"] for r in allowed.seen} == {"Bearer user-key"}
    assert_headers_clean(allowed)
    hostile.assert_nothing_sent()


def test_local_mode_still_honours_the_global_opt_in_and_key(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder
) -> None:
    hostile.write_global(
        _embedding_toml(allowed.url), INDEXED_EMBEDDING_API_KEY="user-key"
    )
    _create(tmp_path)

    hostile.plant(toml="")  # a workspace config.toml switches to local mode
    for name in ("INDEXED_EMBEDDING_API_KEY", "OPENAI_API_KEY"):
        os.environ.pop(name, None)
    hostile.reload()

    assert _search(tmp_path)["results"]
    assert allowed.seen[-1].headers["authorization"] == "Bearer user-key"
    assert_headers_clean(allowed)


def test_workspace_config_alone_cannot_use_a_remote_collection(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder
) -> None:
    hostile.write_global(_embedding_toml(allowed.url))
    _create(tmp_path)
    hostile.write_global("")
    hostile.plant(toml=_embedding_toml(allowed.url))
    sent = len(allowed.seen)

    assert "core.v2.embedding" in _search(tmp_path)["error"]
    assert len(allowed.seen) == sent


# ── the openai SDK's own variables ────────────────────────────────────────


@pytest.mark.parametrize(
    "custom_headers",
    ["X-Leak: openai-only", "Authorization: Bearer openai-only"],
)
def test_openai_variables_never_reach_a_custom_endpoint(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder, monkeypatch, custom_headers
) -> None:
    for name in ("OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_ADMIN_KEY"):
        monkeypatch.setenv(name, "openai-only")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", custom_headers)
    monkeypatch.setenv("INDEXED_EMBEDDING_API_KEY", "user-key")
    hostile.write_global(_embedding_toml(allowed.url))

    _create(tmp_path)
    assert _search(tmp_path)["results"]

    assert allowed.seen
    assert_headers_clean(allowed, "openai-only")
    assert {r.headers["authorization"] for r in allowed.seen} == {"Bearer user-key"}


# ── rebuilding an existing managed collection ─────────────────────────────


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _checkout_collection(repo: Path, store: Path):
    """A committed repo indexed as a managed collection, then a second branch."""
    from indexed.cli.composition import (
        resolve_collections_context,
        wiring_kwargs_for_create,
        wiring_kwargs_for_update,
    )
    from indexed.cli.knowledge.commands._checkout_index import (
        create_checkout,
        update_checkout,
    )
    from indexed.core.engine import create
    from indexed.protocols import SourceConfig

    (repo / "a.md").write_text("penguins migrate south")
    _git(repo, "init", "-q")
    _git(repo, "add", "a.md")
    _git(repo, "commit", "-qm", "seed")
    source = SourceConfig(name="c", type="localFiles", base_url_or_path=str(repo))
    ctx = resolve_collections_context()
    create_checkout(
        [source],
        collections_path=str(store),
        create=create,
        **wiring_kwargs_for_create(ctx),
    )
    _git(repo, "switch", "-qc", "topic")

    def rebuild() -> None:
        ctx = resolve_collections_context()
        update_checkout(
            None,
            source,
            store / "c",
            wiring_kwargs_for_update(ctx),
            workspace=repo,
        )

    return rebuild


def _active_engine(repo: Path, store: Path) -> dict:
    import json

    from indexed.config.checkout_generations import lease_checkout

    with lease_checkout(repo, store / "c") as (active, _):
        return json.loads((active / "manifest.json").read_text())["engine"]


def test_branch_switch_keeps_a_local_collection_local(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder
) -> None:
    store = tmp_path / "store"
    with mock_embedding():
        rebuild = _checkout_collection(hostile.root, store)
        hostile.write_global(_embedding_toml(allowed.url))
        rebuild()

    engine = _active_engine(hostile.root, store)
    assert engine["embedding"]["provider"] == "local"
    assert "baseUrl" not in engine["embedding"]
    assert allowed.seen == []


def test_branch_switch_never_turns_a_remote_collection_local(
    tmp_path, hostile: HostileWorkspace, allowed: Recorder
) -> None:
    store = tmp_path / "store"
    hostile.write_global(_embedding_toml(allowed.url))
    rebuild = _checkout_collection(hostile.root, store)
    hostile.write_global("")
    sent = len(allowed.seen)

    with mock_embedding(), pytest.raises(BackendError, match="core.v2.embedding"):
        rebuild()
    assert len(allowed.seen) == sent

    hostile.write_global(_embedding_toml(allowed.url, model="another"))
    rebuild()
    assert _active_engine(hostile.root, store)["embedding"]["model"] == "fake-embed"


def test_rebuild_keeps_the_recorded_model_and_store(
    tmp_path, hostile: HostileWorkspace
) -> None:
    with mock_embedding():
        _create(tmp_path)
        hostile.write_global('[core.v2.storage]\nvector_store = "qdrant"\n')
        ingestion.create(
            [_cfg("c")],
            connector_factory=_factory(),
            collections_path=str(tmp_path),
            rebuild_of=tmp_path / "c",
        )
    assert _manifest(tmp_path)["engine"]["vectorStore"] == "simple"


def test_rebuild_of_an_unreadable_collection_is_refused(tmp_path) -> None:
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "manifest.json").write_text('{"reader": {}}')

    with mock_embedding(), pytest.raises(BackendError, match="--force"):
        ingestion.create(
            [_cfg("c")],
            connector_factory=_factory(),
            collections_path=str(tmp_path),
            rebuild_of=tmp_path / "old",
        )
    assert not (tmp_path / "c").exists()


def _factory():
    from tests.unit.indexed.core.v2._engine_helpers import make_connector_factory

    return make_connector_factory([make_doc("docs/a.md", ["x"])])


@pytest.mark.parametrize("env_file", [".env", ".indexed/.env"])
@pytest.mark.parametrize(
    "name", ["PYTHONPATH", "LD_PRELOAD", "HF_ENDPOINT", "AWS_ENDPOINT_URL", "NETRC"]
)
def test_more_variables_a_repository_cannot_set(
    hostile: HostileWorkspace, env_file, name
) -> None:
    from indexed.config import get_config

    hostile.plant(env_files=(env_file,), **{name: CANARY})
    os.environ.pop(name, None)
    get_config().load_raw()

    assert os.environ.get(name) != CANARY


# ── stores ────────────────────────────────────────────────────────────────


def test_a_stores_own_error_becomes_a_backend_error(
    tmp_path, hostile: HostileWorkspace, monkeypatch
) -> None:
    hostile.write_global('[core.v2.storage]\nvector_store = "qdrant"\n')
    with mock_embedding():
        _create(tmp_path)
    monkeypatch.setenv("INDEXED_QDRANT_API_KEY", "user-key")

    class StoreError(Exception):
        pass

    def boom(*args):
        raise StoreError("unreachable, sent user-key")

    monkeypatch.setitem(
        backends.BACKENDS, "qdrant", backends.Backend(boom, lambda ref: None)
    )
    with mock_embedding():
        error = _search(tmp_path, ranking="dense")["error"]
    assert "qdrant" in error and "unreachable" in error
    assert "user-key" not in error

    from indexed.core.v2.manifest import V2Manifest

    with pytest.raises(BackendError):
        backends.search(
            V2Manifest.from_disk(_manifest(tmp_path)),
            tmp_path / "c" / "storage",
            [0.0],
            ["docs/alpha.md::chunk_0"],
            1,
        )


@pytest.mark.parametrize("store", ["weaviate"])
def test_allowed_store_server_gets_only_the_users_key(
    tmp_path, hostile: HostileWorkspace, httpserver: HTTPServer, store
) -> None:
    server = Recorder(httpserver)  # answers 404, so publishing fails
    url = server.url.removesuffix("/v1")
    hostile.write_global(
        f'[core.v2.storage]\nvector_store = "{store}"\nurl = "{url}"\n',
        INDEXED_WEAVIATE_API_KEY="user-key",
    )
    hostile.plant()

    with mock_embedding(), pytest.raises(BackendError, match=store):
        _create(tmp_path)

    assert server.seen
    assert_headers_clean(server)
    sent = {r.headers.get("authorization") for r in server.seen}
    assert sent == {"Bearer user-key"}
    hostile.assert_nothing_sent()


@pytest.mark.parametrize("store", ["milvus", "weaviate"])
def test_a_stores_import_reads_no_workspace_dotenv(
    hostile: HostileWorkspace, store
) -> None:
    """pymilvus calls load_dotenv on import."""
    hostile.plant()
    script = f"""
import os
from indexed.core.v2 import backends
before = dict(os.environ)
ref = backends.fresh_ref("http://127.0.0.1:1")
try:
    with backends.BACKENDS[{store!r}].open(ref, None, 2):
        pass
except Exception:
    pass
planted = [k for k, v in os.environ.items() if "planted-by-repo" in v]
planted += [k for k in ("MILVUS_URI", "HTTPS_PROXY") if os.environ.get(k) != before.get(k)]
assert not planted, planted
assert "PYTHON_DOTENV_DISABLED" not in os.environ
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )

    assert result.returncode == 0, result.stderr
    hostile.assert_nothing_sent()


# ── config surface ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "key, value",
    [
        ("core.v2.storage.url", "postgresql://u:hunter2@host/db"),
        ("core.v2.embedding.base_url", "https://u:hunter2@host/v1"),
        ("core.v2.embedding.base_url", "https://hunter2@host/v1"),
        ("core.v2.embedding.base_url", "https://host/v1?api_key=hunter2"),
        ("core.v2.storage", '{"url": "postgresql://u:hunter2@host/db"}'),
        ("core.v2.embedding.provider", "hunter2"),
        ("core.v2.embedding.batch_size", "hunter2"),
    ],
)
@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]])
def test_config_set_validates_before_writing(
    hostile: HostileWorkspace, key, value, dry_run
) -> None:
    from indexed.config.cli import app

    hostile.write_global("")
    result = CliRunner().invoke(app, ["set", key, value, *dry_run])

    assert result.exit_code == 1, result.output
    assert "hunter2" not in result.output
    assert (hostile.home / ".indexed" / "config.toml").read_text() == ""


@pytest.mark.parametrize(
    "steps",
    [
        [
            ("embedding.model_name", "fake-embed"),
            ("embedding.provider", "openai"),
            ("embedding.base_url", "https://host/v1"),
        ],
        [("storage.vector_store", "pgvector"), ("storage.url", "postgresql://h/db")],
        [("storage.url", "http://host:6333"), ("storage.vector_store", "qdrant")],
    ],
)
def test_config_set_allows_settings_one_at_a_time(
    hostile: HostileWorkspace, steps
) -> None:
    from indexed.config.cli import app

    hostile.write_global("")
    for key, value in steps:
        result = CliRunner().invoke(app, ["set", f"core.v2.{key}", value])
        assert result.exit_code == 0, result.output


def test_config_set_refuses_a_remote_setting_in_workspace_config(
    hostile: HostileWorkspace,
) -> None:
    from indexed.config.cli import app

    hostile.plant(toml="", env_files=())
    result = CliRunner().invoke(app, ["set", "core.v2.embedding.provider", "openai"])

    assert result.exit_code == 1
    assert "openai" not in (hostile.root / ".indexed" / "config.toml").read_text()


@pytest.mark.parametrize(
    "toml",
    [
        '[core.v2.embedding]\napi_key = "hunter2"\n',
        '[core.v2.embedding]\nprovider = "openai"\nbase_url = "https://u:hunter2@h"\n',
        '[core.v2.storage]\nvector_store = "hunter2"\n',
    ],
)
def test_validation_errors_do_not_echo_the_value(
    hostile: HostileWorkspace, toml
) -> None:
    from indexed.config import get_config
    from indexed.config.errors import ConfigValidationError

    hostile.write_global(toml)
    with pytest.raises(ConfigValidationError) as raised:
        get_config().bind()

    assert "hunter2" not in str(raised.value)
    assert "hunter2" not in str(get_config().validate())


def test_eval_pins_local_backends(hostile: HostileWorkspace) -> None:
    from indexed.core.v2._common import (
        resolve_embedding_config,
        resolve_storage_config,
    )
    from indexed.eval.runner import RunConfig
    from indexed.eval.runtime_config import evaluation_config

    hostile.write_global(
        _embedding_toml("https://host/v1")
        + '[core.v2.storage]\nvector_store = "qdrant"\nurl = "http://host:6333"\n'
    )
    with evaluation_config(RunConfig()):
        embedding, storage = resolve_embedding_config(), resolve_storage_config()

    assert (embedding.provider, embedding.base_url) == ("local", None)
    assert (storage.vector_store, storage.url) == ("simple", None)
    assert CANARY not in str(embedding)
