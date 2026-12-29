"""``index update --allow-deletions`` and the report of a refused deletion."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.knowledge.commands import update as update_cmd
from indexed.cli.knowledge.commands import update_service as svc
from indexed.core.errors import UnsafeDeletionError

STATUS = SimpleNamespace(name="c1", source_type="jiraCloud", indexers=["default"])


def _loop(tmp_path, names, update_service, *, simple):
    errors: list[str] = []
    cmd = SimpleNamespace(
        svc_status=lambda names=None, **kw: [STATUS],
        SourceConfig=lambda **kw: SimpleNamespace(**kw),
        is_verbose_mode=lambda: False,
        update_service=update_service,
        print_error=errors.append,
        console=SimpleNamespace(print=lambda *a, **kw: None),
        inspect=lambda names=None, **kw: [STATUS],
    )
    outcome = svc.run_update_loop(
        cmd,
        collections=names,
        before_data={name: STATUS for name in names},
        update_wiring={},
        collections_path=str(tmp_path),
        config_service=SimpleNamespace(clear_overlay=lambda: None),
        simple=simple,
        noop_context=contextlib.nullcontext,
        create_phased_progress=lambda **_: contextlib.nullcontext(),
        ensure_credentials=lambda *a, **kw: None,
    )
    return outcome, errors


@pytest.mark.parametrize("simple", [True, False])
def test_a_refusal_fails_that_collection_and_names_the_flag(
    tmp_path, monkeypatch, capsys, simple
) -> None:
    monkeypatch.setattr("indexed.core.engine.require_live_source", lambda *a, **k: None)
    attempted: list[str] = []

    def refuse(configs, **kwargs):
        attempted.append(configs[0].name)
        raise UnsafeDeletionError(configs[0].name, "the source lists nothing")

    outcome, errors = _loop(tmp_path, ["c1", "c2"], refuse, simple=simple)

    assert attempted == ["c1", "c2"]
    assert outcome.failed_collections == ["c1", "c2"]
    reported = capsys.readouterr().err if simple else "".join(errors)
    assert "--allow-deletions" in reported


@pytest.mark.parametrize(
    ("args", "expected"),
    [([], None), (["--allow-deletions"], True)],
)
def test_flag_reaches_the_update(tmp_path, monkeypatch, args, expected) -> None:
    monkeypatch.setattr("indexed.core.engine.require_live_source", lambda *a, **k: None)
    service = MagicMock()
    info = SimpleNamespace(
        number_of_documents=1, number_of_chunks=1, disk_size_bytes=1, updated_time=""
    )
    monkeypatch.setattr(update_cmd, "update_service", service, raising=False)
    monkeypatch.setattr(
        update_cmd, "svc_status", lambda *a, **k: [STATUS], raising=False
    )
    monkeypatch.setattr(update_cmd, "inspect", lambda *a, **k: [info], raising=False)
    monkeypatch.setattr(update_cmd, "ensure_credentials_for_source", lambda *a: None)

    result = CliRunner().invoke(app, ["index", "update", "c1", *args])

    assert result.exit_code == 0, result.output
    assert service.call_args.kwargs.get("allow_deletions") is expected


def test_the_flag_needs_a_named_collection(monkeypatch) -> None:
    service = MagicMock()
    monkeypatch.setattr(update_cmd, "update_service", service, raising=False)

    result = CliRunner().invoke(app, ["index", "update", "--allow-deletions"])

    assert result.exit_code == 1
    assert "collection" in result.output
    service.assert_not_called()
