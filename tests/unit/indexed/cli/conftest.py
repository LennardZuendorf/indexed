"""Fixtures shared by the CLI experience tests."""

from pathlib import Path

import pytest
import questionary

from indexed.cli import output
from indexed.cli.utils import simple_output
from indexed.config import reload as reload_config


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home, and an empty ``work`` directory as cwd."""
    home, work = tmp_path / "home", tmp_path / "work"
    (home / ".indexed").mkdir(parents=True)
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    # CI runners set it, which would point host configs outside the fake home.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.chdir(work)
    monkeypatch.setattr(Path, "home", lambda: home)
    simple_output.reset_simple_output()
    reload_config()
    yield home
    assert not output.active()
    simple_output.reset_simple_output()
    reload_config()


class _Cancelled:
    def unsafe_ask(self):
        raise KeyboardInterrupt


@pytest.fixture
def cancel(monkeypatch):
    """Ctrl+C at every questionary prompt of the named kinds."""

    def at(*kinds):
        for kind in kinds:
            monkeypatch.setattr(questionary, kind, lambda *a, **k: _Cancelled())

    return at
