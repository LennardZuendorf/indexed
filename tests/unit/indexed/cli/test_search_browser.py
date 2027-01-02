"""`index search -i`: browse hits with a scripted picker (cli-experience R2)."""

from __future__ import annotations

import inspect
import io
import shlex
import webbrowser
from types import SimpleNamespace

import pytest
import typer
from rich.console import Console

from indexed.cli import search_browser
from indexed.cli.app import app
from indexed.cli.knowledge.commands import expand as expand_command
from indexed.cli.knowledge.commands import search as search_command
from indexed.cli.knowledge.commands import search_render
from indexed.cli.usage_errors import run_cli
from indexed.cli.utils import prompts
from indexed.protocols.reference import decode_reference

pytestmark = pytest.mark.unit


def _hit(url="", *, meta=None, number=1, collection="demo", path=""):
    return {
        "collection": collection,
        "doc_id": "a.md",
        "path": path,
        "url": url,
        "heading": "Secrets",
        "score": 0.5,
        "chunk": {
            "chunkNumber": number,
            "content": {"indexedData": "Body text.", "metadata": meta or {}},
        },
    }


class Script:
    """Scripted picks and typed text; records what was offered."""

    def __init__(self, monkeypatch, *picks, texts=()):
        self.picks = list(picks)
        self.texts = list(texts)
        self.offered: list[list[str]] = []
        monkeypatch.setattr(prompts, "select", self._select)
        monkeypatch.setattr(prompts, "text", lambda *a, **kw: self.texts.pop(0))

    def _select(self, message, choices, default=None):
        self.offered.append([value for value, _ in choices])
        assert self.picks, f"unexpected select: {message}"
        pick = self.picks.pop(0)
        if pick is KeyboardInterrupt:
            raise typer.Exit(prompts.CANCEL_EXIT_CODE)
        assert pick in self.offered[-1]
        return pick


@pytest.fixture
def output(monkeypatch):
    target = Console(record=True, file=io.StringIO(), width=200)
    monkeypatch.setattr(search_browser, "console", target)
    monkeypatch.setattr(expand_command, "console", target)
    monkeypatch.setattr(search_browser, "print_error", target.print)
    return target


@pytest.fixture
def opened(monkeypatch):
    calls = SimpleNamespace(web=[], run=[])
    monkeypatch.setattr(webbrowser, "open", lambda url: calls.web.append(url) or True)
    monkeypatch.setattr(
        search_browser.subprocess,
        "run",
        lambda args, **kwargs: (
            calls.run.append((args, kwargs)) or SimpleNamespace(returncode=0)
        ),
    )
    monkeypatch.setattr(search_browser.shutil, "which", lambda name: name)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", "vim")
    return calls


def _browse(hits, *, root=None, local_store=False):
    ctx = SimpleNamespace(obj={}, meta={}, params={}, command=None)
    search_browser.browse(ctx, hits, local_store=local_store, root_of=lambda name: root)


def test_quit_from_the_list_and_from_a_hit(monkeypatch, output):
    for picks in (("quit",), ("0", "quit")):
        script = Script(monkeypatch, *picks)
        _browse([_hit()])
        assert not script.picks


def test_back_returns_to_the_list(monkeypatch, output):
    script = Script(monkeypatch, "0", "back", "quit")
    _browse([_hit()])
    assert script.offered[0] == ["0", "new", "quit"]
    assert script.offered[1] == [
        "expand",
        "open",
        "reference",
        "new",
        "back",
        "quit",
    ]
    assert script.offered[2] == script.offered[0]


def test_cancel_exits_130(monkeypatch, output):
    Script(monkeypatch, KeyboardInterrupt)
    with pytest.raises(typer.Exit) as exc:
        _browse([_hit()])
    assert exc.value.exit_code == 130


def test_reference_prints_the_expand_command(monkeypatch, output):
    Script(monkeypatch, "0", "reference", "quit")
    _browse([_hit()], local_store=True)
    assert "indexed --local index expand iref1." in output.export_text()


def test_a_hit_without_a_reference_offers_neither(monkeypatch, output):
    script = Script(monkeypatch, "0", "quit")
    _browse([_hit(number=None)])
    assert script.offered[1] == ["open", "new", "back", "quit"]


def test_expand_uses_the_expand_command(monkeypatch, output):
    seen = []

    def expand(ctx, reference, **kwargs):
        seen.append(reference)
        raise typer.Exit(1)

    monkeypatch.setattr(expand_command, "expand", expand)
    Script(monkeypatch, "0", "expand", "quit")
    _browse([_hit()])
    assert seen[0].startswith("iref1.")


def test_open_a_web_url(monkeypatch, output, opened):
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit("https://example.test/wiki/a?x=1&y=2")])
    assert opened.web == ["https://example.test/wiki/a?x=1&y=2"]
    assert opened.run == []


def test_open_prefers_the_comment_url(monkeypatch, output, opened):
    Script(monkeypatch, "0", "open", "quit")
    _browse(
        [
            _hit(
                "https://example.test/issue",
                meta={"commentUrl": "https://example.test/issue#c1"},
            )
        ]
    )
    assert opened.web == ["https://example.test/issue#c1"]


@pytest.mark.parametrize(
    ("editor", "expected"),
    [
        ("vim", ["vim", "+5", "{path}"]),
        ("code --wait", ["code", "--wait", "--goto", "{path}:5"]),
        ("subl", ["subl", "{path}:5"]),
        ("ed", ["ed", "{path}"]),
    ],
)
def test_open_a_local_file_at_the_line(
    monkeypatch, output, opened, tmp_path, editor, expected
):
    file = tmp_path / "a b;$(x).py"
    file.write_text("x\n")
    monkeypatch.setenv("VISUAL", editor)
    Script(monkeypatch, "0", "open", "quit")
    _browse(
        [_hit(f"file://{file}", meta={"start_line": 4, "end_line": 6})],
        root=str(tmp_path),
    )
    args, kwargs = opened.run[0]
    assert args == [word.format(path=file) for word in expected]
    assert not kwargs.get("shell")
    assert opened.web == []


def test_open_without_a_line_passes_only_the_file(
    monkeypatch, output, opened, tmp_path
):
    file = tmp_path / "a.md"
    file.write_text("x\n")
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(f"file://{file}")], root=str(tmp_path))
    assert opened.run[0][0] == ["vim", str(file)]


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://example.test/a",
        "data:text/html,x",
        "https://",
        "https://exa mple.test/a",
        "https://example.test/\x1b]0;x",
        "file://relative/a.md",
        "file:////server/share/a.md",
        "/no/such/file",
        "-c:!id",
        "",
    ],
)
def test_hostile_targets_are_refused(monkeypatch, output, opened, tmp_path, url):
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(url)], root=str(tmp_path))
    assert opened.web == [] and opened.run == []
    assert "Cannot open" in output.export_text()


@pytest.mark.parametrize("where", ["outside", "remote", "directory"])
def test_local_files_need_a_files_source_that_holds_them(
    monkeypatch, output, opened, tmp_path, where
):
    root = tmp_path / "docs"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    url = {
        "outside": f"file://{root}/../secret.txt",
        "remote": f"file://{outside}",
        "directory": f"file://{root}",
    }[where]
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(url)], root=None if where == "remote" else str(root))
    assert opened.run == []
    assert "Cannot open" in output.export_text()


@pytest.mark.parametrize("editor", [None, 'vim "', "missing-editor"])
def test_open_without_a_usable_editor_says_so(
    monkeypatch, output, opened, tmp_path, editor
):
    file = tmp_path / "a.md"
    file.write_text("x\n")
    if editor is None:
        monkeypatch.delenv("EDITOR")
    else:
        monkeypatch.setenv("EDITOR", editor)
    if editor == "missing-editor":
        monkeypatch.setattr(search_browser.shutil, "which", lambda name: None)
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(f"file://{file}")], root=str(tmp_path))
    assert opened.run == []
    assert str(file) in output.export_text()


def test_new_search_loops_without_nesting(monkeypatch, output):
    invoked, depth = [], []

    def invoke(callback, **kwargs):
        depth.append(len(inspect.stack(0)))
        invoked.append((callback, kwargs["query"]))
        search_browser.browse(ctx, [_hit()], local_store=False, root_of=lambda n: None)

    ctx = SimpleNamespace(
        obj={},
        meta={},
        params={"query": "old", "interactive": True},
        command=SimpleNamespace(callback="callback"),
        invoke=invoke,
    )
    script = Script(monkeypatch, "new", "0", "new", "quit", texts=["two", "three"])
    search_browser.browse(ctx, [_hit()], local_store=False, root_of=lambda n: None)
    assert invoked == [("callback", "two"), ("callback", "three")]
    assert depth[0] == depth[1]
    assert not script.picks


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #
def _run(capsys, *args):
    code = 0
    try:
        run_cli(app, ["--local", "--log-level", "ERROR", *args])
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def person(monkeypatch, local_workspace, seed_v2_collection):
    """A person at a wide terminal; call it with the collections to seed."""
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)

    def seed(*names):
        for name in names:
            seed_v2_collection(local_workspace.collections_dir, name, documents=[])

    return seed


@pytest.fixture
def no_search(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("searched")

    monkeypatch.setattr(search_command, "status", fail, raising=False)
    monkeypatch.setattr(search_command, "svc_search", fail, raising=False)


@pytest.mark.parametrize(
    ("args", "terminal", "reason"),
    [
        (["index", "search", "q", "-i"], False, "needs a terminal"),
        (["search", "-i"], False, "needs a terminal"),
        (["index", "search", "q", "-i", "--json"], True, "--json"),
        (["--simple-output", "index", "search", "q", "-i"], True, "--json"),
    ],
)
def test_i_without_a_person_exits_2_before_searching(
    monkeypatch, capsys, local_workspace, no_search, args, terminal, reason
):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(prompts, "can_prompt", lambda: terminal)
    code, out, err = _run(capsys, *args)
    assert code == 2
    assert reason in err
    assert out == ""


def test_i_browses_the_rendered_hits(monkeypatch, capsys, person):
    person("demo")
    data = {
        "demo": {
            "scoreKind": "cosine",
            "results": [
                {
                    "id": "a.md",
                    "url": "https://example.test/a",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.9,
                            "content": {"indexedData": "Secrets live in .env."},
                        }
                    ],
                }
            ],
        }
    }
    monkeypatch.setattr(
        search_command, "svc_search", lambda *a, **kw: data, raising=False
    )
    seen = []
    monkeypatch.setattr(
        search_browser, "browse", lambda ctx, hits, **kw: seen.append(hits)
    )

    code, out, _ = _run(capsys, "index", "search", "secrets", "-i")
    assert code == 0
    assert [hit["doc_id"] for hit in seen[0]] == ["a.md"]
    assert "-i to browse" not in out

    code, out, _ = _run(capsys, "index", "search", "secrets")
    assert code == 0
    assert len(seen) == 1
    assert "-i to browse" in out

    monkeypatch.setattr(prompts, "can_prompt", lambda: False)
    code, out, _ = _run(capsys, "index", "search", "secrets")
    assert code == 0
    assert "Next  " in out and "-i to browse" not in out


@pytest.mark.parametrize("capped", [True, False])
def test_next_line_offers_browsing_only_when_asked(monkeypatch, capped):
    target = Console(record=True, file=io.StringIO(), width=200)
    monkeypatch.setattr(search_render, "console", target)
    data = {"demo": {"results": [{"id": "a", "matchedChunks": [{"chunkNumber": 1}]}]}}
    for offer in (True, False):
        search_render.format_search_results(
            "secrets", data, show_content=False, capped=capped, offer_browse=offer
        )
        output = target.export_text()
        assert ("-l 10 secrets  -  -i to browse" in output) is (capped and offer)
        assert ("Next  " in output) is capped


def test_the_wider_search_the_footer_offers_actually_runs(monkeypatch, capsys, person):
    """The wrapped Next line is a command, not a flag: run exactly what it says."""
    person("demo")
    monkeypatch.setenv("COLUMNS", "80")
    data = {
        "demo": {
            "scoreKind": "cosine",
            "results": [
                {
                    "id": "a.md",
                    "url": "https://example.test/a",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.9,
                            "content": {"indexedData": "Secrets live in .env."},
                        }
                    ],
                },
                {
                    "id": "b.md",
                    "url": "https://example.test/b",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.8,
                            "content": {"indexedData": "Another secret."},
                        }
                    ],
                },
            ],
        }
    }
    monkeypatch.setattr(
        search_command, "svc_search", lambda *a, **kw: data, raising=False
    )
    # No picker, so the line is the command alone (no `-i to browse` hint).
    monkeypatch.setattr(prompts, "can_prompt", lambda: False)

    code, out, _ = _run(capsys, "index", "search", "secrets", "-l", "1")

    assert code == 0
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Next  "))
    continuation = lines[start + 1].strip()
    assert continuation.startswith("or "), continuation
    argv = shlex.split(continuation.removeprefix("or "))[1:]  # drop `indexed`
    if argv and argv[0] == "--local":
        argv = argv[1:]

    code, _, err = _run(capsys, *argv)

    assert code == 0, err
    assert "No such option" not in err


@pytest.mark.parametrize("route", [["index", "search"], ["search"]])
def test_new_search_through_the_real_command(monkeypatch, capsys, person, route):
    person("demo")
    queries = []

    def svc_search(query, **kwargs):
        queries.append((query, kwargs["max_docs"]))
        return {"demo": {"results": []}}

    monkeypatch.setattr(search_command, "svc_search", svc_search, raising=False)
    script = Script(monkeypatch, "new", "quit", texts=["second"])

    code, _, _ = _run(capsys, *route, "first", "-l", "3", "-i")

    assert code == 0
    assert queries == [("first", 3), ("second", 3)]
    assert not script.picks


def test_new_search_keeps_the_collection_picked_in_the_wizard(
    monkeypatch, capsys, person
):
    person("demo", "other")
    searched = []

    def svc_search(query, *, configs, **kwargs):
        searched.append((query, [c.name for c in configs]))
        return {"demo": {"results": []}}

    monkeypatch.setattr(search_command, "svc_search", svc_search, raising=False)
    script = Script(monkeypatch, "demo", "new", "quit", texts=["first", "second"])

    code, _, _ = _run(capsys, "index", "search", "-i")

    assert code == 0
    assert searched == [("first", ["demo"]), ("second", ["demo"])]
    assert not script.picks


@pytest.mark.parametrize("link", ["file", "directory"])
def test_a_symlink_cannot_leave_the_source(monkeypatch, output, opened, tmp_path, link):
    root = tmp_path / "docs"
    root.mkdir()
    secrets = tmp_path / "private"
    secrets.mkdir()
    (secrets / "key.txt").write_text("x")
    if link == "file":
        (root / "a.md").symlink_to(secrets / "key.txt")
        file = root / "a.md"
    else:
        (root / "sub").symlink_to(secrets)
        file = root / "sub" / "key.txt"
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(f"file://{file}")], root=str(root))
    assert opened.run == []
    assert "outside" in output.export_text()


def test_a_linked_root_and_a_relative_root_still_open(
    monkeypatch, output, opened, tmp_path
):
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.md").write_text("x")
    (tmp_path / "linked").symlink_to(real)
    monkeypatch.chdir(tmp_path)
    for root in (str(tmp_path / "linked"), "linked"):
        Script(monkeypatch, "0", "open", "quit")
        _browse([_hit(f"file://{tmp_path}/linked/a.md")], root=root)
    assert [args for args, _ in opened.run] == [["vim", str(real / "a.md")]] * 2


def test_a_root_that_cannot_be_resolved_refuses(monkeypatch, output, opened, tmp_path):
    file = tmp_path / "a.md"
    file.write_text("x")
    monkeypatch.chdir(tmp_path)
    Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(f"file://{file}")], root="gone")
    assert opened.run == []
    assert "Cannot open" in output.export_text()


def test_ctrl_c_in_the_editor_returns_to_the_menu(
    monkeypatch, output, opened, tmp_path
):
    file = tmp_path / "a.md"
    file.write_text("x")

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(search_browser.subprocess, "run", interrupted)
    script = Script(monkeypatch, "0", "open", "quit")
    _browse([_hit(f"file://{file}")], root=str(tmp_path))
    assert not script.picks


def test_labels_drop_bidi_and_line_separators(monkeypatch, output):
    hostile = "a\u202eb\u2066c\u2069d\u061ce\u2028f\u2029g"
    labels = []
    monkeypatch.setattr(
        prompts,
        "select",
        lambda message, choices, default=None: (
            labels.extend(label for _, label in choices) or "quit"
        ),
    )
    _browse([_hit(meta={"headings": [hostile]}, collection=hostile)])
    assert labels[0] == "1. abcdefg · a.md · abcdefg"


_GENERATION = "a" * 32


def test_every_reference_carries_the_checkout_generation(monkeypatch, output):
    rendered = Console(record=True, file=io.StringIO(), width=500)
    monkeypatch.setattr(search_render, "console", rendered)
    expanded = []
    monkeypatch.setattr(
        expand_command, "expand", lambda ctx, ref, **kw: expanded.append(ref)
    )
    chunk = {"chunkNumber": 1, "content": {"indexedData": "Body text."}}
    hits = search_render.format_search_results(
        "body",
        {
            "demo": {
                "generation": _GENERATION,
                "results": [{"id": "a.md", "matchedChunks": [chunk]}],
            }
        },
    )
    Script(monkeypatch, "0", "expand", "reference", "quit")

    _browse(hits)

    words = rendered.export_text().split()
    (token,) = expanded
    assert words[words.index("expand") + 1] == token
    assert token in output.export_text()
    assert decode_reference(token).generation == _GENERATION
