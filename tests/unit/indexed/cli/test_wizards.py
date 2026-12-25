"""Bare commands ask on a terminal and keep today's error without one (R4)."""

import os
import shlex
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
import questionary

from indexed.cli.app import app
from indexed.cli.usage_errors import run_cli
from indexed.cli.utils import prompts

pytestmark = pytest.mark.unit

_EXECUTE = "indexed.cli.knowledge.commands.create.execute_create_command"


@pytest.fixture
def workspace(local_workspace, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    home = local_workspace.root / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    return local_workspace


@pytest.fixture
def terminal(workspace, monkeypatch):
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    return workspace


@pytest.fixture
def executed(monkeypatch):
    run = Mock()
    monkeypatch.setattr(_EXECUTE, run)
    return run


class Script:
    """Scripted answers for the prompt module, recording what was asked."""

    def __init__(self, monkeypatch, *answers):
        self.answers = list(answers)
        self.asked: list[tuple[str, str, tuple, dict]] = []
        for kind in (
            "select",
            "checkbox",
            "text",
            "secret",
            "confirm",
            "autocomplete",
        ):
            monkeypatch.setattr(prompts, kind, self._fake(kind))

    def _fake(self, kind):
        def ask(message, *args, **kwargs):
            self.asked.append((kind, message, args, kwargs))
            assert self.answers, f"unexpected {kind}: {message}"
            return self.answers.pop(0)

        return ask

    @property
    def kinds(self):
        return [kind for kind, *_ in self.asked]


def _run(capsys, *args):
    code = 0
    try:
        # A fixed program name: pytest's own would otherwise show in usage errors.
        run_cli(
            partial(app, prog_name="indexed"),
            ["--local", "--log-level", "ERROR", *args],
        )
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _files(workspace) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes()
        for path in workspace.root.rglob("*")
        if path.is_file() and not {"logs", ".indexed-locks"} & set(path.parts)
    }


def _seed(seed_v2_collection, workspace, *names):
    for name in names:
        seed_v2_collection(workspace.collections_dir, name, documents=[])


def _usage(route, reason):
    return f"⌜▪⌟ indexed {route}\n✗ Error  {reason}\n  Help  indexed {route} --help\n"


_SOURCES = "files, jira, confluence, outline, notion, github, slack"


@pytest.mark.parametrize(
    ("args", "code", "out", "err"),
    [
        *[
            (
                route,
                2,
                "",
                f"⌜▪⌟ indexed {' '.join(route)}\n✗ Error  Choose a collection source\n"
                f"  Sources  {_SOURCES}\n  Help     indexed {' '.join(route)} --help\n",
            )
            for route in (["index", "create"], ["create"], ["knowledge", "create"])
        ],
        *[
            (
                route,
                2,
                "",
                _usage(" ".join(route), f"Missing argument '{name}'."),
            )
            for route, name in (
                (["index", "search"], "query"),
                (["search"], "query"),
                (["index", "expand"], "reference"),
                (["expand"], "reference"),
                (["config", "get"], "key"),
                (["config", "set"], "key"),
            )
        ],
        (
            ["config", "set", "mcp.host"],
            2,
            "",
            _usage("config set", "Missing argument 'value'."),
        ),
        *[
            (
                route,
                1,
                "✗ Error  Missing collection name — pass it as a positional argument "
                "or with --collection/-c.\n",
                "",
            )
            for route in (["index", "remove"], ["remove"])
        ],
        *[
            (
                route,
                1,
                "✗ Error  Name the collection to watch: indexed index watch "
                "<collection>\n",
                "",
            )
            for route in (["index", "watch"], ["watch"])
        ],
    ],
)
def test_piped_run_keeps_todays_error(workspace, capsys, args, code, out, err):
    assert _run(capsys, *args) == (code, out, err)


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #


def _equivalent(output: str) -> list[str]:
    line = next(
        line for line in output.splitlines() if line.strip().startswith("indexed ")
    )
    return shlex.split(line.strip())


@pytest.mark.parametrize("route", [["index", "create"], ["create"]])
def test_wizard_creates_a_files_collection(
    executed, terminal, capsys, monkeypatch, route
):
    docs = terminal.root / "my docs"
    docs.mkdir()
    script = Script(monkeypatch, "files", str(docs), "my-docs", True)

    code, out, _ = _run(capsys, *route)

    assert code == 0, out
    assert script.kinds == ["select", "text", "text", "confirm"]
    assert ("files", "Files") in script.asked[0][2][0]
    assert script.asked[2][3]["default"] == "my-docs"
    assert executed.call_args.kwargs["collection"] == "my-docs"
    assert executed.call_args.kwargs["cli_overrides"] == {"path": str(docs)}
    assert executed.call_args.kwargs["force"] is False
    assert _equivalent(out) == [
        "indexed",
        "--local",
        "index",
        "create",
        "files",
        "--collection",
        "my-docs",
        "--path",
        str(docs),
    ]


def test_wizard_asks_again_for_a_missing_path_and_a_bad_name(
    executed, terminal, capsys, monkeypatch
):
    script = Script(
        monkeypatch,
        "files",
        str(terminal.root / "nope"),
        str(terminal.root),
        "a/b",
        "ok",
        True,
    )

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert "does not exist" in out
    assert "Invalid collection name" in out
    assert not script.answers


@pytest.mark.parametrize("overwrite", [True, False])
def test_wizard_over_an_existing_name(
    executed, terminal, seed_v2_collection, capsys, monkeypatch, overwrite
):
    _seed(seed_v2_collection, terminal, "taken")
    answers = ["files", str(terminal.root), "taken", overwrite]
    answers += [True] if overwrite else ["fresh", True]
    Script(monkeypatch, *answers)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert executed.call_args.kwargs["collection"] == (
        "taken" if overwrite else "fresh"
    )
    assert executed.call_args.kwargs["force"] is overwrite
    assert ("--force" in _equivalent(out)) is overwrite


def test_wizard_jira_prints_no_secrets(executed, terminal, capsys, monkeypatch):
    monkeypatch.setenv("ATLASSIAN_TOKEN", "s3cret-token")
    script = Script(
        monkeypatch,
        "jira",
        "https://me:hunter2@x.atlassian.net",
        'project = "DT" AND status != Done',
        "DT",
        True,
    )

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert script.asked[3][3]["default"] == "DT"
    assert "hunter2" not in out and "s3cret" not in out
    assert _equivalent(out)[-4:] == [
        "--url",
        "https://x.atlassian.net",
        "--jql",
        'project = "DT" AND status != Done',
    ]


@pytest.mark.parametrize(
    ("source", "answers", "default_name", "overrides"),
    [
        (
            "confluence",
            ["https://wiki.test", "space = ENG"],
            "ENG",
            {"query": "space = ENG", "url": "https://wiki.test"},
        ),
        (
            "outline",
            ["https://app.getoutline.com"],
            "outline",
            {"url": "https://app.getoutline.com"},
        ),
        ("notion", [], "notion", {}),
        (
            "github",
            ["github.com", "acme/app, acme/web"],
            "app",
            {"host": "github.com", "repos": ["acme/app", "acme/web"]},
        ),
        (
            "github",
            ["github.com", "", "acme/7"],
            "acme-7",
            {"host": "github.com", "project": "acme/7"},
        ),
        (
            "slack",
            ["general, C0123ABC"],
            "slack",
            {"channels": ["general", "C0123ABC"]},
        ),
    ],
)
def test_wizard_fields_per_source(
    executed, terminal, capsys, monkeypatch, source, answers, default_name, overrides
):
    script = Script(monkeypatch, source, *answers, "name", True)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert script.asked[-2][3]["default"] == default_name
    assert executed.call_args.kwargs["cli_overrides"] == overrides
    assert _equivalent(out)[:5] == ["indexed", "--local", "index", "create", source]


def test_wizard_review_can_be_declined(executed, terminal, capsys, monkeypatch):
    Script(monkeypatch, "notion", "notion", False)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0
    assert "Cancelled" in out
    executed.assert_not_called()


def test_wizard_keeps_the_engine_flag(executed, terminal, capsys, monkeypatch):
    Script(monkeypatch, "notion", "notion", True)

    code, out, _ = _run(capsys, "index", "create", "--engine", "v2")

    assert code == 0, out
    assert _equivalent(out)[-2:] == ["--engine", "2"]


def test_wizard_sources_and_fields_match_the_subcommands():
    from typer.main import get_command

    from indexed.cli.knowledge.commands._create_commands import app as create_app
    from indexed.cli.knowledge.commands._create_schema import SOURCE_SPECS

    commands = get_command(create_app).commands
    assert set(SOURCE_SPECS) == set(commands)
    for key, spec in SOURCE_SPECS.items():
        params = {p.name for p in commands[key].params}
        wanted = {field.param for field in spec.wizard_fields}
        if spec.has_url:
            wanted.add(spec.url_flag.lstrip("-"))
        assert wanted <= params, key


# --------------------------------------------------------------------------- #
# search, expand
# --------------------------------------------------------------------------- #


@pytest.fixture
def searched(monkeypatch):
    run = Mock(return_value={})
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.search.svc_search", run, raising=False
    )
    return run


@pytest.mark.parametrize("route", [["index", "search"], ["search"]])
@pytest.mark.parametrize(("picked", "searched_names"), [("", ["a", "b"]), ("b", ["b"])])
def test_bare_search_asks_query_and_collection(
    terminal,
    seed_v2_collection,
    searched,
    capsys,
    monkeypatch,
    route,
    picked,
    searched_names,
):
    _seed(seed_v2_collection, terminal, "a", "b")
    script = Script(monkeypatch, "needle", picked)

    code, out, _ = _run(capsys, *route)

    assert code == 0, out
    assert script.kinds == ["text", "select"]
    assert script.asked[1][2][0][0] == ("", "All collections")
    assert searched.call_args.args == ("needle",)
    assert [c.name for c in searched.call_args.kwargs["configs"]] == searched_names


@pytest.mark.parametrize("extra", [[], ["-c", "a"]])
def test_bare_search_skips_the_collection_question(
    terminal, seed_v2_collection, searched, capsys, monkeypatch, extra
):
    _seed(seed_v2_collection, terminal, *(["a", "b"] if extra else ["a"]))
    script = Script(monkeypatch, "needle")

    code, out, _ = _run(capsys, "index", "search", *extra)

    assert code == 0, out
    assert script.kinds == ["text"]


@pytest.mark.parametrize(
    "args", [["index", "search"], ["index", "remove"], ["index", "watch"]]
)
def test_no_collections_shows_the_hint_without_asking(
    terminal, capsys, monkeypatch, args
):
    script = Script(monkeypatch)

    code, out, _ = _run(capsys, *args)

    assert code == 0, out
    assert "No collections found" in out
    assert "index create" in out
    assert not script.asked


@pytest.mark.parametrize("route", [["index", "expand"], ["expand"]])
def test_bare_expand_asks_for_a_reference(terminal, capsys, monkeypatch, route):
    expand = Mock(return_value={})
    monkeypatch.setattr("indexed.cli.knowledge.commands.expand.svc_expand", expand)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.expand._render", lambda *a, **k: None
    )
    script = Script(monkeypatch, "ref-1")

    code, out, _ = _run(capsys, *route)

    assert code == 0, out
    assert script.kinds == ["text"]
    assert expand.call_args.args == ("ref-1",)


# --------------------------------------------------------------------------- #
# remove, watch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("route", [["index", "remove"], ["remove"]])
def test_bare_remove_picks_then_confirms(
    terminal, seed_v2_collection, capsys, monkeypatch, route
):
    _seed(seed_v2_collection, terminal, "a", "b")
    script = Script(monkeypatch, "b", True)

    code, out, _ = _run(capsys, *route)

    assert code == 0, out
    assert script.kinds == ["select", "confirm"]
    label = dict(script.asked[0][2][0])["b"]
    assert "b · 0 documents · " in label
    assert "updated 2026-01-01" in label
    assert not (terminal.collections_dir / "b").exists()
    assert (terminal.collections_dir / "a").exists()


@pytest.mark.parametrize("route", [["index", "watch"], ["watch"]])
def test_bare_watch_offers_only_local_collections(
    terminal, seed_v2_collection, capsys, monkeypatch, route
):
    _seed(seed_v2_collection, terminal, "docs")
    seed_v2_collection(
        terminal.collections_dir, "tickets", reader_type="jiraCloud", documents=[]
    )
    script = Script(monkeypatch, "docs")

    code, out, err = _run(capsys, *route, "--once")

    assert [value for value, _ in script.asked[0][2][0]] == ["docs"]
    # The seeded source directory does not exist, so the command stops there.
    assert "docs" in out


def test_bare_watch_with_nothing_local(
    terminal, seed_v2_collection, capsys, monkeypatch
):
    seed_v2_collection(
        terminal.collections_dir, "tickets", reader_type="jiraCloud", documents=[]
    )
    script = Script(monkeypatch)

    code, out, _ = _run(capsys, "index", "watch")

    assert code == 1
    assert "local directory" in out
    assert not script.asked


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #


def test_bare_config_get_picks_a_registered_key(terminal, capsys, monkeypatch):
    script = Script(monkeypatch, "mcp.host")

    code, out, _ = _run(capsys, "config", "get")

    assert code == 0, out
    assert script.kinds == ["autocomplete"]
    keys = script.asked[0][2][0]
    assert {"mcp.host", "core.v2.search.max_docs", "sources.jira.api_token"} <= set(
        keys
    )
    assert "mcp.host" in out


@pytest.mark.parametrize(
    ("args", "answers", "kinds"),
    [
        (["config", "set"], ["mcp.host", "0.0.0.0"], ["autocomplete", "text"]),
        (["config", "set", "mcp.host"], ["0.0.0.0"], ["text"]),
        (
            ["config", "set"],
            ["sources.outline.api_token", "s3cret"],
            ["autocomplete", "secret"],
        ),
    ],
)
def test_bare_config_set_asks_for_key_and_value(
    terminal, capsys, monkeypatch, args, answers, kinds
):
    monkeypatch.delenv("OUTLINE_API_TOKEN", raising=False)
    script = Script(monkeypatch, *answers)

    code, out, _ = _run(capsys, *args)

    assert code == 0, out
    assert script.kinds == kinds
    assert "s3cret" not in out
    saved = b"".join(_files(terminal).values())
    assert answers[-1].encode() in saved


# --------------------------------------------------------------------------- #
# install
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("apply", [True, False])
def test_bare_install_previews_then_installs(terminal, capsys, monkeypatch, apply):
    script = Script(monkeypatch, ["droid", "pi"], apply)

    code, out, _ = _run(capsys, "install")

    assert code == 0, out
    assert script.kinds == ["checkbox", "confirm"]
    assert [value for value, _ in script.asked[0][2][0]][:2] == [
        "claude-code",
        "codex",
    ]
    assert out.count("Preview only") == 2
    home = terminal.root / "home"
    if apply:
        assert (home / ".factory" / "mcp.json").exists()
        assert (home / ".pi" / "agent" / "mcp.json").exists()
    else:
        assert not list(home.rglob("*.json"))


def test_bare_install_skips_a_host_it_cannot_plan(terminal, capsys, monkeypatch):
    from indexed.cli.installer.spec import HOSTS, config_path

    broken = config_path(HOSTS["droid"])
    broken.parent.mkdir(parents=True)
    broken.write_text("{ not json", encoding="utf-8")
    Script(monkeypatch, ["droid", "pi"], True)

    code, out, _ = _run(capsys, "install")

    assert code == 1, out
    assert broken.read_text(encoding="utf-8") == "{ not json"
    assert config_path(HOSTS["pi"]).exists()


# --------------------------------------------------------------------------- #
# cancel
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "args",
    [
        ["index", "create"],
        ["index", "search"],
        ["index", "remove"],
        ["index", "watch"],
        ["index", "expand"],
        ["config", "get"],
        ["config", "set"],
        ["install"],
    ],
)
def test_cancel_writes_nothing(terminal, seed_v2_collection, capsys, cancel, args):
    _seed(seed_v2_collection, terminal, "docs")
    cancel("select", "checkbox", "text", "confirm", "autocomplete")
    before = _files(terminal)

    code, out, _ = _run(capsys, *args)

    assert code == 130, out
    assert "Cancelled" in out
    assert _files(terminal) == before


# --------------------------------------------------------------------------- #
# review fixes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", ["~nosuchuser/docs", "a\0b", "x" * 300])
def test_wizard_asks_again_for_an_unusable_path(
    executed, terminal, capsys, monkeypatch, bad
):
    script = Script(monkeypatch, "files", bad, str(terminal.root), "ok", True)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert "Error" in out
    assert not script.answers
    assert executed.call_args.kwargs["cli_overrides"] == {"path": str(terminal.root)}


def test_the_root_path_survives_the_path_prompt(monkeypatch):
    # questionary drops the trailing separator, so "/" comes back empty.
    answer = Mock()
    answer.unsafe_ask.return_value = ""
    monkeypatch.setattr(questionary, "path", lambda *a, **k: answer)

    assert prompts.text("Path:", required=True, path=True) == os.sep
    assert prompts.text("Path:", path=True) == ""


@pytest.mark.parametrize(
    ("source", "bad", "rest"),
    [
        ("jira", "http://[abc", ["https://x.atlassian.net", "project = DT"]),
        ("github", "[abc", ["github.com", "a/b"]),
    ],
)
def test_wizard_asks_again_for_an_unparsable_url(
    executed, terminal, capsys, monkeypatch, source, bad, rest
):
    script = Script(monkeypatch, source, bad, *rest, "ok", True)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert "Error" in out
    assert not script.answers


def test_wizard_asks_again_for_a_name_too_long_to_store(
    executed, terminal, capsys, monkeypatch
):
    script = Script(monkeypatch, "notion", "a" * 300, "ok", True)

    code, out, _ = _run(capsys, "index", "create")

    assert code == 0, out
    assert not script.answers
    assert executed.call_args.kwargs["collection"] == "ok"


@pytest.mark.parametrize("route", [["index", "create"], ["create"]])
def test_piped_bad_engine_without_a_source_reports_the_source(workspace, capsys, route):
    code, out, err = _run(capsys, *route, "--engine", "bogus")

    assert (code, out) == (2, "")
    assert "Choose a collection source" in err
    assert "bogus" not in err


@pytest.mark.parametrize(
    ("args", "name"),
    [(["index", "search"], "query"), (["index", "expand"], "reference")],
)
def test_json_never_prompts(terminal, capsys, monkeypatch, args, name):
    script = Script(monkeypatch)

    result = _run(capsys, *args, "--json")

    assert result == (2, "", _usage(" ".join(args), f"Missing argument '{name}'."))
    assert not script.asked


@pytest.mark.parametrize("also_readable", [True, False])
def test_remove_picker_offers_corrupt_collections(
    terminal, seed_v2_collection, capsys, monkeypatch, also_readable
):
    if also_readable:
        _seed(seed_v2_collection, terminal, "docs")
    broken = terminal.collections_dir / "broken"
    broken.mkdir()
    (broken / "manifest.json").write_text("{ not json", encoding="utf-8")
    script = Script(monkeypatch, "broken", True)

    code, out, _ = _run(capsys, "index", "remove")

    labels = dict(script.asked[0][2][0])
    assert labels["broken"] == "broken · unreadable"
    assert ("docs" in labels) is also_readable
    # From here it behaves like the typed name: confirm, then the core's answer.
    assert script.kinds == ["select", "confirm"]
    typed = _run(capsys, "index", "remove", "broken", "--force")
    assert code == typed[0] == 1, out
    assert "Failed to remove 'broken'" in out and "Failed to remove" in typed[1]


def test_config_set_requires_a_value(terminal, capsys, monkeypatch):
    script = Script(monkeypatch, "0.0.0.0")

    _run(capsys, "config", "set", "mcp.host")

    assert script.asked[0][3]["required"] is True


@pytest.mark.parametrize("answer", [True, False])
def test_force_does_not_skip_the_confirmation_of_a_picked_collection(
    terminal, seed_v2_collection, capsys, monkeypatch, answer
):
    _seed(seed_v2_collection, terminal, "docs")
    script = Script(monkeypatch, "docs", answer)

    code, out, _ = _run(capsys, "index", "remove", "-f")

    assert code == 0, out
    assert script.kinds == ["select", "confirm"]
    assert (terminal.collections_dir / "docs").exists() is not answer


@pytest.mark.parametrize(
    ("key", "secret"),
    [
        ("sources.jira.max_chunk_tokens", False),
        ("sources.x.max_password_tokens", True),
        ("sources.x.min_secret_tokens", True),
        ("sources.x.max_api_token_tokens", True),
        ("sources.jira.token", True),
        ("sources.jira.api_token", True),
        ("sources.x.api_tokens", True),
    ],
)
def test_token_counts_are_not_secrets(key, secret):
    from indexed.config.commands._helpers import _is_sensitive_key
    from indexed.config.env_writer import EnvFileWriter

    assert _is_sensitive_key(key) is secret
    assert EnvFileWriter.is_sensitive_field(key.rsplit(".", 1)[-1]) is secret


def test_every_registered_token_count_is_exempt():
    from indexed.cli.composition import register_app_config
    from indexed.config import ConfigService
    from indexed.config.env_writer import is_token_count

    config = ConfigService()
    register_app_config(config)
    names = {key.rsplit(".", 1)[-1] for key in config.registered_keys()}

    assert all(is_token_count(name) for name in names if name.endswith("_tokens"))


def test_config_set_keeps_a_token_count_in_config_toml(workspace, capsys):
    code, out, _ = _run(capsys, "config", "set", "sources.jira.max_chunk_tokens", "256")

    assert code == 0, out
    assert (
        "max_chunk_tokens = 256" in (workspace.local_root / "config.toml").read_text()
    )
    assert not (workspace.local_root / ".env").exists()
