"""Tests for the one module that asks a person for input."""

import io
from types import SimpleNamespace

import pytest
import questionary
import typer

from indexed.cli.utils import prompts
from indexed.cli.utils.simple_output import set_simple_output

pytestmark = pytest.mark.unit


class _Stream:
    def __init__(self, tty: bool):
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("INDEXED_NO_INPUT", raising=False)
    set_simple_output(False)
    # Pytest swaps the real streams per phase, so fake the module's ``sys``.
    fake = SimpleNamespace(stdin=_Stream(True), stdout=_Stream(True))
    monkeypatch.setattr(prompts, "sys", fake)


def test_a_terminal_can_prompt(terminal):
    assert prompts.can_prompt() is True


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_a_pipe_on_either_side_cannot_prompt(terminal, monkeypatch, stream):
    monkeypatch.setattr(prompts.sys, stream, _Stream(False))
    assert prompts.can_prompt() is False


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_a_missing_or_closed_stream_cannot_prompt(terminal, monkeypatch, stream):
    # ``<&-`` leaves the stream None; a closed file object raises instead.
    monkeypatch.setattr(prompts.sys, stream, None)
    assert prompts.can_prompt() is False
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(prompts.sys, stream, closed)
    assert prompts.can_prompt() is False


@pytest.mark.parametrize("name", ["CI", "INDEXED_NO_INPUT"])
@pytest.mark.parametrize(
    ("value", "allowed"),
    [("1", False), ("true", False), ("", True), ("0", True), ("false", True)],
)
def test_environment_switches(terminal, monkeypatch, name, value, allowed):
    monkeypatch.setenv(name, value)
    assert prompts.can_prompt() is allowed


def test_simple_output_cannot_prompt(terminal):
    set_simple_output(True)
    assert prompts.can_prompt() is False


class _Question:
    def __init__(self, answer):
        self.answer = answer

    def unsafe_ask(self):
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.fixture
def ask(monkeypatch):
    """Replace one questionary question type; records how it was built."""

    def install(kind: str, answer):
        calls: list[tuple] = []

        def build(*args, **kwargs):
            calls.append((args, kwargs))
            return _Question(answer)

        monkeypatch.setattr(questionary, kind, build)
        return calls

    return install


def test_select_strips_control_characters_from_labels(ask):
    calls = ask("select", "b")
    assert prompts.select("Pick", [("a", "A\x1b[31m"), ("b", "B")]) == "b"
    titles = [choice.title for choice in calls[0][1]["choices"]]
    assert "\x1b" not in titles[0]


def test_checkbox_needs_at_least_one(ask):
    calls = ask("checkbox", ["a"])
    assert prompts.checkbox("Pick", [("a", "A")]) == ["a"]
    validate = calls[0][1]["validate"]
    assert validate(["a"]) is True
    assert validate([]) == "Pick at least one (space)"


def test_checkbox_may_allow_none_and_preselect(ask):
    calls = ask("checkbox", [])
    choices = [("a", "A"), ("b", "B")]
    assert prompts.checkbox("Pick", choices, required=False, checked=("b",)) == []
    assert calls[0][1]["validate"]([]) is True
    assert [choice.checked for choice in calls[0][1]["choices"]] == [False, True]


def test_text_strips_and_validates_required(ask):
    calls = ask("text", "  value  ")
    assert prompts.text("Name:", required=True) == "value"
    validate = calls[0][1]["validate"]
    assert validate("x") is True
    assert validate("  ") == "A value is required"


def test_text_path_uses_path_completion(ask):
    calls = ask("path", "/tmp/docs")
    assert prompts.text("Path:", path=True) == "/tmp/docs"
    assert calls[0][1]["validate"]("") is True


def test_secret_is_masked_and_stripped(ask):
    calls = ask("password", " s3cret ")
    assert prompts.secret("Token:") == "s3cret"
    validate = calls[0][1]["validate"]
    assert validate("x") is True
    assert validate("") == "A value is required"
    assert validate("   ") == "A value is required"


def test_confirm_passes_default(ask):
    calls = ask("confirm", True)
    assert prompts.confirm("Sure?", default=True) is True
    assert calls[0][1]["default"] is True


def test_autocomplete_accepts_only_listed_values(ask):
    calls = ask("autocomplete", "beta")
    assert prompts.autocomplete("Key", ["alpha", "beta"]) == "beta"
    validate = calls[0][1]["validate"]
    assert validate("alpha") is True
    assert validate("nope") == "Pick one from the list (tab)"


@pytest.mark.parametrize("cancel", [KeyboardInterrupt(), EOFError()])
def test_cancel_exits_130(ask, cancel, capsys):
    ask("confirm", cancel)
    with pytest.raises(typer.Exit) as stopped:
        prompts.confirm("Sure?")
    assert stopped.value.exit_code == 130
    assert "Cancelled" in capsys.readouterr().out


def test_refuse_reports_and_exits_1(capsys):
    with pytest.raises(typer.Exit) as stopped:
        prompts.refuse("Missing thing: pass --thing.")
    assert stopped.value.exit_code == 1
    assert "pass --thing." in capsys.readouterr().out


def test_refuse_keeps_stdout_clean_in_simple_output(capsys):
    set_simple_output(True)
    with pytest.raises(typer.Exit):
        prompts.refuse("Missing thing: pass --thing.")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "pass --thing." in captured.err


def test_missing_argument_is_the_parser_error():
    app = typer.Typer()
    seen: list[Exception] = []

    @app.command()
    def run(ctx: typer.Context, name: str = typer.Argument(None)) -> None:
        seen.append(prompts.missing_argument(ctx, "name"))

    from typer.testing import CliRunner

    assert CliRunner().invoke(app, []).exit_code == 0
    assert str(seen[0].format_message()) == "Missing argument 'name'."  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", ["MY_DOCS", "my--docs"])
def test_an_explicit_hint_wins_over_a_name_in_the_message(monkeypatch, name):
    reported = []
    monkeypatch.setattr(prompts.output, "error", lambda *a: reported.append(a[2]))

    with pytest.raises(typer.Exit):
        prompts.refuse(f"'{name}' exists; pass --force.", hint="--force")

    assert reported == ["--force"]
