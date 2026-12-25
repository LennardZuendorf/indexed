"""Full-pipeline CLI E2E: `index create {outline,jira,confluence} -> index search`
against a localhost pytest-httpserver stub.

Unlike ``test_connectors_e2e.py`` (reader -> converter only, SDK monkeypatched),
this module drives the *real* Typer CLI end to end: HTTP stub -> reader ->
converter -> chunker -> embedder -> v2 index -> on-disk persistence ->
search. Only the reader-level HTTP is faked (via ``tests/fixtures/connectors``);
everything downstream is exercised for real.

Scope (Plan A): Outline (self-hosted shape), Jira Server/DC, Confluence
Server/DC -- the three connectors that work against a plain ``http://localhost``
stub with no Atlassian Cloud (`.atlassian.net`) gate. Cloud connectors are out
of scope here (Phase B).

Beyond the exit-0 happy path, this module also hardens the stub itself:
auth-header enforcement (a wrong token must fail, not silently pass),
Outline's attachment/redirect download path, Confluence's default
``read_all_comments=True`` mode, and offset-aware pagination across multiple
pages. See ``tests/fixtures/connectors/stub_routes.py`` for the stub-side half
of each of these.
"""

from __future__ import annotations

import os
import subprocess
import sys
from functools import partial
from pathlib import Path
from typing import Iterator
from unittest.mock import Mock

import pytest
from pytest_httpserver import HTTPServer
from rich.prompt import Prompt
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.service import reload as reload_config
from indexed.connectors.notion import connector as notion_connector
from indexed.connectors.notion.notion_document_reader import NotionDocumentReader
from indexed.connectors.slack import connector as slack_connector
from indexed.connectors.slack.slack_reader import SlackReader

from tests.fixtures.connectors import payloads, stub_routes
from tests.integration._v2_storage import stored_chunks
from tests.unit.indexed.connectors.notion.fake_notion import FakeNotion
from tests.unit.indexed.connectors.slack.fake_slack import FakeSlack

pytestmark = [
    pytest.mark.connectors,
    # #397: this e2e pins connector -> index -> search plumbing on synthetic
    # pages; the abstention floor is exercised in
    # tests/unit/indexed/mcp/test_search_abstention.py.
    pytest.mark.usefixtures("no_relevance_floor"),
]

_STUB_TOKEN = "stub-token"


# --------------------------------------------------------------------------- #
# Isolation fixture                                                            #
# --------------------------------------------------------------------------- #
@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate global storage (``~/.indexed``) AND cwd-based local-mode
    auto-detection to a throwaway tmp dir for the duration of one test.

    ``ConfigService`` is a cached singleton (``config/service.py``); ``reload()``
    drops it so a freshly-set ``HOME`` is actually picked up. Storage-mode
    auto-detection also inspects the *current working directory* for a local
    ``.indexed/config.toml`` (``config/storage.py``), so ``HOME`` alone is not
    sufficient isolation -- the cwd must move too, or a stray local
    ``.indexed/`` at the repo root would silently redirect writes there.

    The embedding model cache (``~/.cache/huggingface``) is HOME-relative too,
    so faking ``HOME`` would hide the already-downloaded model and force an
    (offline-blocked) re-download. Indexed's own cache check
    (``model_manager._get_hf_cache_dir``) reads ``HF_HOME`` via
    ``os.environ.get`` at call time and appends ``/hub`` itself, so it wants
    the *parent* ``huggingface`` dir. ``SentenceTransformer.__init__`` reads
    ``SENTENCE_TRANSFORMERS_HOME`` separately (also at call time) and passes
    it straight through as ``cache_dir`` to the HF loader, which expects the
    ``hub`` subdirectory directly -- passing the parent dir there silently
    breaks the offline cache lookup (verified empirically: it falls through
    to a live network HEAD request that fails under ``HF_HUB_OFFLINE=1``,
    misreported as "couldn't connect"). Point each var at the directory level
    its own reader expects.

    The real home directory MUST be read via ``os.environ["HOME"]`` (or
    ``os.path.expanduser``), NOT ``Path.home()`` -- the session-scoped
    ``isolate_config_paths`` autouse fixture in ``tests/conftest.py`` already
    monkeypatches ``Path.home`` to a sandbox dir for the whole test session,
    so calling ``Path.home()`` here would silently capture that sandbox
    (which has no cached model) instead of the real cache location.

    Storage root resolution (``config/storage.py:get_global_root`` ->
    ``Path.home() / ".indexed"``) itself calls ``Path.home()``, which the
    session fixture has already patched to its own sandbox -- setting the
    ``HOME`` env var here has NO effect on it (``Path.home()`` on POSIX does
    consult ``HOME``, but the session fixture's ``monkeypatch.setattr``
    replaces the method entirely, short-circuiting env-var resolution). Since
    every test still shares the *same* session sandbox, collections from
    different tests in this module would collide there. Re-patch
    ``Path.home`` (on top of the session patch; function-scoped ``monkeypatch``
    auto-reverts to the session sandbox after this test) to point at
    ``tmp_path`` for true per-test isolation.
    """
    real_hf_home = Path(os.environ["HOME"]) / ".cache" / "huggingface"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", str(real_hf_home / "hub"))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    reload_config()
    yield tmp_path
    reload_config()


def _collection_dir(home: Path, name: str) -> Path:
    return home / ".indexed" / "data" / "collections" / name


def _assert_pipeline_artifacts(
    coll: Path, *, expected_doc_id: str, seed_phrase: str
) -> list[str]:
    """Reopen the persisted v2 store and check its connector content."""
    manifest, documents = stored_chunks(coll)
    assert manifest.version == "2"
    assert manifest.number_of_documents == 1
    assert manifest.number_of_chunks >= 1
    chunks = documents[expected_doc_id]
    assert any(seed_phrase in text for text in chunks)
    return chunks


def _assert_auth_failure(collection: Path, *args: str) -> None:
    """Run the CLI error boundary that maps typed engine errors to statuses."""
    result = subprocess.run(
        [sys.executable, "-m", "indexed.cli.app", "index", "create", *args],
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "401" in output and "unauthorized" in output.lower(), output
    assert not (collection / "manifest.json").exists()


# --------------------------------------------------------------------------- #
# Outline (self-hosted shape; cloud+self-hosted share the same reader)         #
# --------------------------------------------------------------------------- #
def test_outline_e2e_create_and_search(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url = httpserver.url_for("").rstrip("/")

    doc_info = payloads.outline_document_info()
    stub_routes.register_outline(
        httpserver,
        documents=[doc_info],
        expected_token=_STUB_TOKEN,
    )

    monkeypatch.setenv("OUTLINE_API_TOKEN", _STUB_TOKEN)

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "outline",
            "--collection",
            "ol-e2e",
            "--url",
            base_url,
            "--collection-id",
            "col1",
            "--no-include-attachments",
            "--no-ocr",
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "ol-e2e")
    _assert_pipeline_artifacts(
        coll,
        expected_doc_id=doc_info["id"],
        seed_phrase="rotate the vault token",
    )

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            "rotate the vault token",
            "--collection",
            "ol-e2e",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert doc_info["id"] in search_result.stdout


def test_outline_e2e_wrong_auth_fails(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request carrying the wrong bearer token must fail the create, not
    silently succeed.

    Regression guard: the stub used to answer every request regardless of
    the ``Authorization`` header, so a misconfigured/rotated token would
    "index successfully" against the stub while a real Outline instance
    would reject it with 401 -- a false-green gap.
    """
    base_url = httpserver.url_for("").rstrip("/")

    doc_info = payloads.outline_document_info()
    stub_routes.register_outline(
        httpserver,
        documents=[doc_info],
        expected_token=_STUB_TOKEN,
    )

    monkeypatch.setenv("OUTLINE_API_TOKEN", "wrong-token")

    _assert_auth_failure(
        _collection_dir(isolated_home, "ol-e2e-badauth"),
        "outline",
        "--collection",
        "ol-e2e-badauth",
        "--url",
        base_url,
        "--collection-id",
        "col1",
        "--no-include-attachments",
        "--no-ocr",
        "--no-cache",
        "--force",
    )


def test_outline_e2e_attachments_and_redirect(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--include-attachments`` exercises the ``attachments.list`` ->
    ``attachments.redirect`` (real 302, followed to a same-origin bytes
    route) download path end to end.

    Regression guard: these two routes were previously unregistered, so any
    attempt to write this test against the old stub would fail outright
    (``attachments.list``/``attachments.redirect`` are hit unconditionally
    when ``include_attachments=True``, which is also the connector's
    default).
    """
    base_url = httpserver.url_for("").rstrip("/")

    doc_info = payloads.outline_document_info()
    attachment_stub = payloads.outline_attachment_stub(att_id="att1", name="notes.txt")
    attachment_seed = "quarterly key rotation checklist lives in this attachment"
    stub_routes.register_outline(
        httpserver,
        documents=[doc_info],
        expected_token=_STUB_TOKEN,
        attachments_by_doc_id={doc_info["id"]: [attachment_stub]},
        attachment_bytes_by_id={
            "att1": (attachment_seed.encode("utf-8"), "text/plain")
        },
    )

    monkeypatch.setenv("OUTLINE_API_TOKEN", _STUB_TOKEN)

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "outline",
            "--collection",
            "ol-e2e-attach",
            "--url",
            base_url,
            "--collection-id",
            "col1",
            "--include-attachments",
            "--no-ocr",
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "ol-e2e-attach")
    chunks = _assert_pipeline_artifacts(
        coll,
        expected_doc_id=doc_info["id"],
        seed_phrase="rotate the vault token",
    )
    assert any(attachment_seed in text for text in chunks), (
        "attachment bytes downloaded via attachments.redirect were never chunked"
    )

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            attachment_seed,
            "--collection",
            "ol-e2e-attach",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert doc_info["id"] in search_result.stdout


def test_outline_e2e_pagination_multi_page(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dataset larger than one stub page must be read across multiple
    ``documents.list`` requests, and the read must terminate with every
    document accounted for.

    Regression guard: the stub used to echo the same static first page for
    every request regardless of the requested offset, so a >1-page dataset
    would come back truncated/duplicated instead of exercising real
    pagination. A batch size of 1 forces one request per document, plus the
    empty page that ends the listing.
    """
    base_url = httpserver.url_for("").rstrip("/")

    docs = [
        payloads.outline_document_info(
            doc_id=f"page-doc-{i}", text=f"unique offset marker number {i} of three"
        )
        for i in range(1, 4)
    ]
    stub_routes.register_outline(
        httpserver,
        documents=docs,
        expected_token=_STUB_TOKEN,
    )

    monkeypatch.setenv("OUTLINE_API_TOKEN", _STUB_TOKEN)
    monkeypatch.setenv("INDEXED__SOURCES__OUTLINE__BATCH_SIZE", "1")

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "outline",
            "--collection",
            "ol-e2e-paged",
            "--url",
            base_url,
            "--collection-id",
            "col1",
            "--no-include-attachments",
            "--no-ocr",
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "ol-e2e-paged")
    manifest, chunks = stored_chunks(coll)
    assert manifest.number_of_documents == len(docs)
    assert set(chunks) == {d["id"] for d in docs}

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            "unique offset marker number 3 of three",
            "--collection",
            "ol-e2e-paged",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert "page-doc-3" in search_result.stdout


# --------------------------------------------------------------------------- #
# Jira Server/DC                                                               #
# --------------------------------------------------------------------------- #
def test_jira_server_e2e_create_and_search(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url = httpserver.url_for("").rstrip("/")

    issue = payloads.jira_server_issue(base_url=base_url)
    stub_routes.register_jira_server(
        httpserver, issues=[issue], expected_token=_STUB_TOKEN
    )

    monkeypatch.setenv("JIRA_TOKEN", _STUB_TOKEN)

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "jira",
            "--collection",
            "jira-e2e",
            "--url",
            base_url,
            "--jql",
            "project = SRV",
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "jira-e2e")
    _assert_pipeline_artifacts(
        coll,
        expected_doc_id=issue["key"],
        seed_phrase="database timeout on staging",
    )

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            "database timeout on staging",
            "--collection",
            "jira-e2e",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert issue["key"] in search_result.stdout


def test_jira_server_e2e_wrong_auth_fails(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request carrying the wrong bearer token must fail the create.

    Jira auth goes through ``atlassian-python-api`` (a different HTTP code
    path than Confluence/Outline's direct ``requests`` calls), so this is a
    separate regression guard on the same stub gap.
    """
    base_url = httpserver.url_for("").rstrip("/")

    issue = payloads.jira_server_issue(base_url=base_url)
    stub_routes.register_jira_server(
        httpserver, issues=[issue], expected_token=_STUB_TOKEN
    )

    monkeypatch.setenv("JIRA_TOKEN", "wrong-token")

    _assert_auth_failure(
        _collection_dir(isolated_home, "jira-e2e-badauth"),
        "jira",
        "--collection",
        "jira-e2e-badauth",
        "--url",
        base_url,
        "--jql",
        "project = SRV",
        "--no-cache",
        "--force",
    )


# --------------------------------------------------------------------------- #
# Confluence Server/DC                                                        #
# --------------------------------------------------------------------------- #
def test_confluence_server_e2e_create_and_search(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url = httpserver.url_for("").rstrip("/")

    page = payloads.confluence_server_page(base_url=base_url)
    stub_routes.register_confluence_server(
        httpserver, pages=[page], expected_token=_STUB_TOKEN
    )

    monkeypatch.setenv("CONF_TOKEN", _STUB_TOKEN)

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "confluence",
            "--collection",
            "conf-e2e",
            "--url",
            base_url,
            "--cql",
            "type=page",
            "--first-level-comments",
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "conf-e2e")
    _assert_pipeline_artifacts(
        coll,
        expected_doc_id=page["id"],
        seed_phrase="Install the package with pip",
    )

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            "Install the package with pip",
            "--collection",
            "conf-e2e",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert page["id"] in search_result.stdout


def test_confluence_server_e2e_wrong_auth_fails(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request carrying the wrong bearer token must fail the create."""
    base_url = httpserver.url_for("").rstrip("/")

    page = payloads.confluence_server_page(base_url=base_url)
    stub_routes.register_confluence_server(
        httpserver, pages=[page], expected_token=_STUB_TOKEN
    )

    monkeypatch.setenv("CONF_TOKEN", "wrong-token")

    _assert_auth_failure(
        _collection_dir(isolated_home, "conf-e2e-badauth"),
        "confluence",
        "--collection",
        "conf-e2e-badauth",
        "--url",
        base_url,
        "--cql",
        "type=page",
        "--first-level-comments",
        "--no-cache",
        "--force",
    )


def test_confluence_server_e2e_default_read_all_comments(
    isolated_home: Path, httpserver: HTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connector's *default* comment mode (``read_all_comments=True``,
    i.e. no ``--first-level-comments`` flag) issues a separate paginated
    request to ``/rest/api/content/{id}/child/comment`` and must fold that
    comment body into the indexed document.

    Regression guard: previously only ``--first-level-comments``
    (``read_all_comments=False``) was tested, so the default mode's separate
    comment-fetch request path was never exercised -- writing this test
    against the old stub would fail outright since that endpoint wasn't
    registered at all.
    """
    base_url = httpserver.url_for("").rstrip("/")

    page = payloads.confluence_server_page(base_url=base_url, comment_count=1)
    comment_seed = "escalate to the platform team if retries are exhausted"
    stub_routes.register_confluence_server(
        httpserver,
        pages=[page],
        expected_token=_STUB_TOKEN,
        comments_by_page_id={
            page["id"]: [payloads.confluence_comment(f"<p>{comment_seed}</p>")]
        },
    )

    monkeypatch.setenv("CONF_TOKEN", _STUB_TOKEN)

    runner = CliRunner()
    create_result = runner.invoke(
        app,
        [
            "index",
            "create",
            "confluence",
            "--collection",
            "conf-e2e-allcomments",
            "--url",
            base_url,
            "--cql",
            "type=page",
            # No --first-level-comments / --read-all-comments flag: exercises
            # the connector's default (read_all_comments=True).
            "--no-cache",
            "--force",
        ],
        catch_exceptions=False,
    )
    assert create_result.exit_code == 0, create_result.stdout

    coll = _collection_dir(isolated_home, "conf-e2e-allcomments")
    chunks = _assert_pipeline_artifacts(
        coll,
        expected_doc_id=page["id"],
        seed_phrase="Install the package with pip",
    )
    assert any(comment_seed in text for text in chunks), (
        "comment fetched via the default read_all_comments=True endpoint "
        "was never folded into the document text"
    )

    search_result = runner.invoke(
        app,
        [
            "index",
            "search",
            comment_seed,
            "--collection",
            "conf-e2e-allcomments",
            "--compact",
            "--verbose",
        ],
        catch_exceptions=False,
    )
    assert search_result.exit_code == 0, search_result.stdout
    assert page["id"] in search_result.stdout


# --------------------------------------------------------------------------- #
# Notion (no base URL: the stub replaces the SDK's HTTP transport)             #
# --------------------------------------------------------------------------- #
def test_notion_e2e_create_search_update(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeNotion()
    page = fake.add_page("Runbook", markdown="Always rotate the vault token monthly.")
    monkeypatch.setenv("NOTION_TOKEN", _STUB_TOKEN)
    monkeypatch.setattr(
        notion_connector,
        "NotionDocumentReader",
        partial(NotionDocumentReader, transport=fake.transport),
    )
    runner = CliRunner()

    def run(*args: str) -> str:
        result = runner.invoke(app, ["index", *args], catch_exceptions=False)
        assert result.exit_code == 0, result.stdout
        return result.stdout

    run("create", "notion", "--collection", "nt-e2e", "--no-cache", "--force")
    coll = _collection_dir(isolated_home, "nt-e2e")
    _assert_pipeline_artifacts(
        coll, expected_doc_id=page, seed_phrase="rotate the vault token"
    )
    assert _STUB_TOKEN not in (coll / "manifest.json").read_text()
    search = ("search", "vault token", "--collection", "nt-e2e", "--compact")
    assert page in run(*search, "--verbose")

    fake.edit(page, markdown="The deploy window opens on Tuesdays.")
    run("update", "nt-e2e")

    _assert_pipeline_artifacts(coll, expected_doc_id=page, seed_phrase="Tuesdays")


# --------------------------------------------------------------------------- #
# Slack (no base URL: the stub replaces the reader's HTTP transport)          #
# --------------------------------------------------------------------------- #
def test_slack_e2e_create_search_update(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSlack()
    channel = fake.add_channel("ops")
    root = fake.post(channel, "Always rotate the vault token monthly.")
    monkeypatch.setenv("SLACK_TOKEN", _STUB_TOKEN)
    monkeypatch.setattr(
        slack_connector,
        "SlackReader",
        partial(SlackReader, transport=fake.transport, clock=fake.time),
    )
    runner = CliRunner()

    def run(*args: str) -> str:
        result = runner.invoke(app, ["index", *args], catch_exceptions=False)
        assert result.exit_code == 0, result.stdout
        return result.stdout

    run("create", "slack", "-ch", "ops", "-c", "sl-e2e", "--no-cache", "--force")
    coll = _collection_dir(isolated_home, "sl-e2e")
    doc_id = f"slack:{channel}:day:2026-01-01"
    _assert_pipeline_artifacts(
        coll, expected_doc_id=doc_id, seed_phrase="rotate the vault token"
    )
    assert _STUB_TOKEN not in (coll / "manifest.json").read_text()
    search = ("search", "vault token", "--collection", "sl-e2e", "--compact")
    assert doc_id in run(*search, "--verbose")

    fake.edit(channel, root, "The deploy window opens on Tuesdays.")
    run("update", "sl-e2e")

    _assert_pipeline_artifacts(coll, expected_doc_id=doc_id, seed_phrase="Tuesdays")


def test_slack_local_simple_update_finds_the_saved_token(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSlack()
    fake.post(fake.add_channel("ops"), "Always rotate the vault token monthly.")
    monkeypatch.setenv("SLACK_TOKEN", _STUB_TOKEN)
    monkeypatch.setattr(
        slack_connector,
        "SlackReader",
        partial(SlackReader, transport=fake.transport, clock=fake.time),
    )
    runner = CliRunner()

    def run(*args: str, flags: tuple[str, ...] = ()) -> str:
        result = runner.invoke(
            app, ["--local", *flags, "index", *args], catch_exceptions=False
        )
        assert result.exit_code == 0, result.stdout
        return result.stdout

    run("create", "slack", "-ch", "ops", "-c", "sl-env", "--no-cache", "--force")
    (isolated_home / ".indexed" / ".env").write_text(f"SLACK_TOKEN={_STUB_TOKEN}\n")
    monkeypatch.delenv("SLACK_TOKEN")
    prompt = Mock(return_value="")
    monkeypatch.setattr(Prompt, "ask", prompt)
    reload_config()

    reset_simple_output()
    try:
        output = run("update", "sl-env", flags=("--simple-output",))
    finally:
        reset_simple_output()

    prompt.assert_not_called()
    assert '"status": "updated"' in output
