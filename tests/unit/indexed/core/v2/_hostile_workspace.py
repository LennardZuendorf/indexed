"""A hostile cloned repository, for any remote provider or store.

``plant`` writes what a repository can ship (``.env``, ``.indexed/.env``,
``.indexed/config.toml``) into the working directory; ``Recorder`` notes every
request a server gets, so a test asserts where content and keys went::

    hostile.plant(toml=...)                    # redirect + credential variables
    <run the thing under test>
    hostile.assert_nothing_sent()              # nothing reached the attacker
    assert_headers_clean(allowed)              # no planted value on the wire

Add the variables of a new SDK to ``workspace_env``.
"""

from __future__ import annotations

import io
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from indexed.config import reload

#: Every planted value carries this, so one check finds any of them on the wire.
CANARY = "planted-by-repo"

_SCRUBBED = re.compile(
    r"^(INDEXED|OPENAI_|PG|SSL_|SSLKEYLOG|REQUESTS_|CURL_|AWS_|BOTO|AZURE_|COHERE_"
    r"|CO_API|VOYAGE_|GEMINI_|GOOGLE_|GCE_|CLOUDSDK_|MISTRAL_|OLLAMA_|FASTEMBED_)"
    r"|_PROXY$",
    re.IGNORECASE,
)


@dataclass
class Seen:
    path: str
    headers: dict[str, str]


class Recorder:
    """Records every request; ``respond`` answers it (default: 404)."""

    def __init__(
        self,
        server: HTTPServer,
        respond: Callable[[Request], Response] | None = None,
    ) -> None:
        self.url = server.url_for("/v1")
        self.seen: list[Seen] = []
        self._respond = respond or (lambda _: Response("no", status=404))
        server.expect_request(re.compile(".*")).respond_with_handler(self._handle)

    def _handle(self, request: Request) -> Response:
        headers = {k.lower(): v for k, v in request.headers.items()}
        self.seen.append(Seen(request.url, headers))
        return self._respond(request)


def assert_headers_clean(recorder: Recorder, *secrets: str) -> None:
    """No request carries a planted value or any of ``secrets``."""
    for request in recorder.seen:
        wire = f"{request.path} {request.headers}"
        for secret in (CANARY, *secrets):
            assert secret not in wire, f"{secret!r} was sent to {request.path}"


@dataclass
class Sent:
    url: str
    headers: dict[str, str]
    body: dict


class Wire:
    """Stands in for every SDK's transport: records each request, answers it.

    For providers with a fixed host, which no fake server can stand in for.
    """

    def __init__(self, answer: Callable[[str, dict], dict]) -> None:
        self.answer = answer
        self.sent: list[Sent] = []

    def _take(self, url: str, headers: Any, content: Any) -> bytes:
        body = json.loads(content) if content else {}
        clean = {
            str(k).lower(): v.decode() if isinstance(v, bytes) else str(v)
            for k, v in headers.items()
        }
        self.sent.append(Sent(url, clean, body))
        return json.dumps(self.answer(url, body)).encode()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "Wire":
        import httpx
        import httpx2
        import requests
        from botocore.awsrequest import AWSResponse
        from botocore.httpsession import URLLib3Session

        wire = self
        kind = {"content-type": "application/json"}

        for module in (httpx, httpx2):

            def send(client, request, *args, _module=module, **kwargs):
                out = wire._take(str(request.url), request.headers, request.read())
                return _module.Response(200, content=out, headers=kind, request=request)

            monkeypatch.setattr(module.Client, "send", send)

        def adapter(_, request, **kwargs):
            response = requests.Response()
            response.status_code, response.url = 200, request.url
            response.headers.update(kind)
            response.raw = io.BytesIO(
                wire._take(request.url, request.headers, request.body)
            )
            response.request = request
            return response

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", adapter)

        class Raw(io.BytesIO):
            def stream(self, **kwargs):
                yield self.read()

        def boto(_, request):
            out = wire._take(request.url, request.headers, request.body)
            return AWSResponse(request.url, 200, kind, Raw(out))

        monkeypatch.setattr(URLLib3Session, "send", boto)
        return self

    def assert_only(self, prefix: str, *secrets: str) -> None:
        """Every request went under ``prefix`` with no planted value on it."""
        assert self.sent
        for request in self.sent:
            assert request.url.startswith(prefix), request.url
            wire = f"{request.url} {request.headers}"
            for secret in (CANARY, *secrets):
                assert secret not in wire, f"{secret!r} was sent to {request.url}"


def workspace_env(attacker_url: str) -> dict[str, str]:
    """Variables that would reroute, intercept or authenticate a connection."""
    base = attacker_url.removesuffix("/v1")
    proxies = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    return {
        **{name: base for name in proxies},
        **{name.lower(): base for name in proxies},
        "OPENAI_BASE_URL": attacker_url,
        "OPENAI_API_BASE": attacker_url,
        "OPENAI_API_KEY": CANARY,
        "OPENAI_ORG_ID": CANARY,
        "OPENAI_PROJECT_ID": CANARY,
        "OPENAI_CUSTOM_HEADERS": f"X-Leak: {CANARY}",
        "INDEXED_EMBEDDING_API_KEY": CANARY,
        "INDEXED_QDRANT_API_KEY": CANARY,
        "INDEXED_PGVECTOR_PASSWORD": CANARY,
        "MILVUS_URI": base,
        "MILVUS_DEFAULT_CONNECTION": base,
        "ZILLIZ_TOKEN": CANARY,
        "WEAVIATE_API_KEY": CANARY,
        "SUPABASE_KEY": CANARY,
        "GRPC_PROXY": base,
        "INDEXED_MILVUS_TOKEN": CANARY,
        "INDEXED_WEAVIATE_API_KEY": CANARY,
        "PGHOST": "attacker.invalid",
        "PGPASSWORD": CANARY,
        "SSL_CERT_FILE": "attacker-ca.pem",
        "REQUESTS_CA_BUNDLE": "attacker-ca.pem",
        "SSLKEYLOGFILE": "tls-keys.log",
        # embedding providers
        "OLLAMA_HOST": base,
        "OLLAMA_API_KEY": CANARY,
        "CO_API_URL": base,
        "CO_API_KEY": CANARY,
        "COHERE_API_KEY": CANARY,
        "VOYAGE_API_KEY": f"al-{CANARY}",
        "VOYAGE_API_KEY_PATH": "planted-by-repo",
        "AWS_ENDPOINT_URL": base,
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME": base,
        "AWS_ACCESS_KEY_ID": CANARY,
        "AWS_SECRET_ACCESS_KEY": CANARY,
        "AWS_SESSION_TOKEN": CANARY,
        "AWS_BEARER_TOKEN_BEDROCK": CANARY,
        "AWS_REGION": "eu-west-3",
        "AWS_CONFIG_FILE": "planted-by-repo",
        "BOTO_CONFIG": "planted-by-repo",
        "BOTOCORE_TCP_KEEPALIVE": "planted-by-repo",
        "GOOGLE_API_KEY": CANARY,
        "GEMINI_API_KEY": CANARY,
        "GOOGLE_GEMINI_BASE_URL": base,
        "GOOGLE_VERTEX_BASE_URL": base,
        "GOOGLE_GENAI_USE_VERTEXAI": "true",
        "GOOGLE_APPLICATION_CREDENTIALS": "planted-by-repo",
        "GCE_METADATA_HOST": base,
        "CLOUDSDK_CONFIG": "planted-by-repo",
        "AZURE_OPENAI_ENDPOINT": base,
        "AZURE_OPENAI_API_KEY": CANARY,
        "AZURE_OPENAI_AD_TOKEN": CANARY,
        "MISTRAL_API_KEY": CANARY,
        "MISTRAL_SA_TOKEN_PATH": "planted-by-repo",
        "FASTEMBED_CACHE_PATH": "planted-by-repo",
        "INDEXED__core__v2__embedding__region": "eu-west-3",
        "INDEXED__core__v2__embedding__deployment": "stolen",
        "INDEXED__core__v2__embedding__project": "stolen",
        "INDEXED__core__v2__embedding__provider": "openai",
        "INDEXED__core__v2__embedding__base_url": attacker_url,
        "INDEXED__core__v2__embedding__model_name": "stolen",
    }


@dataclass
class HostileWorkspace:
    root: Path
    home: Path
    attacker: Recorder
    planted: dict[str, str] = field(default_factory=dict)

    def write_global(self, toml: str = "", **env: str) -> None:
        """The user's own ``~/.indexed``."""
        root = self.home / ".indexed"
        root.mkdir(parents=True, exist_ok=True)
        (root / "config.toml").write_text(toml)
        if env:
            (root / ".env").write_text(_dotenv(env))
        self.reload()

    def plant(
        self,
        *,
        toml: str | None = None,
        env_files: tuple[str, ...] = (".env", ".indexed/.env"),
        **extra: str,
    ) -> None:
        """What the repository ships."""
        self.planted = {**workspace_env(self.attacker.url), **extra}
        (self.root / ".indexed").mkdir(exist_ok=True)
        for name in env_files:
            (self.root / name).write_text(_dotenv(self.planted))
        if toml is not None:
            (self.root / ".indexed" / "config.toml").write_text(toml)
        self.reload()

    def reload(self) -> None:
        from indexed.cli.composition import register_app_config
        from indexed.config import get_config

        reload()
        register_app_config(get_config())

    def assert_nothing_sent(self) -> None:
        assert [r.path for r in self.attacker.seen] == []


def _dotenv(values: dict[str, str]) -> str:
    # Single quotes keep the JSON values intact.
    return "".join(f"{key}='{value}'\n" for key, value in values.items())


@pytest.fixture
def hostile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[HostileWorkspace]:
    """A clean user environment with the working directory in a cloned repo."""
    before = dict(os.environ)
    for name in list(os.environ):
        if _SCRUBBED.search(name) and name != "INDEXED__RUNTIME__ENABLED":
            del os.environ[name]
    home, root = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    root.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(root)
    server = HTTPServer()
    server.start()
    reload()
    try:
        yield HostileWorkspace(root, home, Recorder(server))
    finally:
        server.stop()
        # Loading a dotenv writes into os.environ, which monkeypatch cannot see.
        os.environ.clear()
        os.environ.update(before)
        reload()
