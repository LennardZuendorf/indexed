"""``version = 2`` of ``indexed.toml``: declared sources as data (#476)."""

from __future__ import annotations

import json
import traceback
from pathlib import Path

import pytest

from indexed.cli.utils.credentials import SOURCE_CREDENTIAL_ENV_VARS
from indexed.config.collections_registry import CollectionRegistry
from indexed.config.source_declarations import (
    CREDENTIAL_ENV_VARS,
    SOURCE_KEYS,
    SourceDeclaration,
)
from indexed.config.workspace_selection import (
    SELECTION_FILENAME,
    WorkspaceSelectionError,
    load_definition,
    load_selection,
    read_definition,
)
from indexed.connectors.confluence.schema import (
    ConfluenceCloudConfig,
    ConfluenceConfig,
)
from indexed.connectors.files.schema import FileSystemConfig
from indexed.connectors.github.schema import GitHubConfig
from indexed.connectors.jira.schema import JiraCloudConfig, JiraConfig
from indexed.connectors.notion.schema import NotionConfig
from indexed.connectors.slack.schema import SlackConfig
from indexed.connectors.outline.schema import OutlineConfig

SECRET = "s3ntinel-hunter2"


def write(root: Path, body: str) -> Path:
    path = root / SELECTION_FILENAME
    path.write_text(body, encoding="utf-8")
    return path


def v2(body: str) -> str:
    return f"version = 2\n{body}"


def source(body: str, name: str = "s") -> str:
    return v2(f"[sources.{name}]\n{body}\n")


def refused(root: Path, body: str) -> str:
    """The message, after checking it names the file and leaks nothing."""
    path = write(root, body)
    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_definition(path)
    message = str(excinfo.value)
    assert str(path) in message
    assert SECRET not in message
    assert SECRET not in "".join(traceback.format_exception(excinfo.value))
    return message


# --- refresh -----------------------------------------------------------------


@pytest.mark.parametrize(
    "written, seconds",
    [('"30m"', 1800), ('"6h"', 21600), ('"5m"', 300), ('"off"', "off")],
)
def test_refresh_parses_to_seconds_and_is_not_a_build_option(
    tmp_path: Path, written: str, seconds: object
):
    body = source(f'type = "outline"\nrefresh = {written}')

    (declared,) = load_definition(write(tmp_path, body)).sources

    assert declared.refresh == seconds
    assert declared.options == {}


def test_refresh_is_unset_by_default(tmp_path: Path):
    path = write(tmp_path, source('type = "outline"'))

    assert load_definition(path).sources[0].refresh is None


@pytest.mark.parametrize(
    "written",
    ['"4m"', '"299s"', '"0m"', '"soon"', '""', "1800", "false", f'"{SECRET}"'],
)
def test_a_bad_refresh_is_refused(tmp_path: Path, written: str):
    message = refused(tmp_path, source(f'type = "outline"\nrefresh = {written}'))

    assert "'refresh'" in message
    assert "five minutes" in message


@pytest.mark.parametrize("written", ['"30m"', '"off"'])
def test_refresh_on_a_files_source_points_to_watching(tmp_path: Path, written: str):
    body = source(f'type = "files"\npath = "."\nrefresh = {written}')

    assert "watch_enabled" in refused(tmp_path, body)


def test_load_selection_carries_the_declared_refresh(tmp_path: Path):
    write(
        tmp_path,
        source('type = "outline"\nrefresh = "30m"', "paced")
        + '[sources.stopped]\ntype = "outline"\nrefresh = "off"\n'
        + '[sources.plain]\ntype = "outline"\n',
    )
    store = tmp_path / "store"

    selection = load_selection(
        tmp_path,
        registry=CollectionRegistry(tmp_path / "registry.json"),
        collections_path=store,
        strict=False,
    )

    assert selection is not None
    assert dict(selection.refresh) == {"paced": 1800, "stopped": "off"}


# --- accepted ----------------------------------------------------------------


def test_the_product_example_parses_in_file_order(tmp_path: Path):
    spec = (
        Path(__file__).parents[4] / "docs/spec/features/project-init/product.md"
    ).read_text(encoding="utf-8")
    path = write(tmp_path, spec.split("```toml\n", 1)[1].split("```", 1)[0])

    definition = load_definition(path)

    assert definition.path == path
    assert definition.version == 2
    assert definition.sources == (
        SourceDeclaration("acme-api", "files", {"path": "."}),
        SourceDeclaration("acme-issues", "github", {"repos": ["acme/api", "acme/web"]}),
        SourceDeclaration(
            "acme-wiki",
            "confluence",
            {"url": "https://acme.atlassian.net/wiki", "query": "space = ENG"},
        ),
    )
    assert definition.use == ("acme-web",)
    assert definition.entries == ("acme-api", "acme-issues", "acme-wiki", "acme-web")
    assert read_definition(path) == definition.entries


@pytest.mark.parametrize(
    "body",
    [
        source('type = "files"\npath = "."'),
        source('type = "files"\npath = "."') + "[collections]\n",
        source('type = "files"\npath = "."') + "[collections]\nuse = []\n",
        v2('[collections]\nuse = ["s"]\n'),
        source(
            'type = "files"\npath = "docs"\ninclude = ["*.md"]\n'
            'exclude = ["drafts/"]\nrespect_gitignore = false'
        ),
        source('type = "github"\nrepos = ["a/b"]\nurl = "https://ghe.example.com"'),
        source('type = "jira"\nurl = "http://jira.local:8080/j"\nquery = "p = A"'),
        source('type = "outline"'),
        source('type = "outline"\nurl = "https://[::1]:3000"'),
        source('type = "notion"'),
        source('type = "slack"\nchannels = ["#general", "C0123"]'),
        source(
            'type = "slack"\nchannels = ["a"]\nmax_age_days = 0\n'
            "max_threads = 5\ninclude_files = false"
        ),
        source(
            'type = "notion"\npages = ["a"]\ndatabases = ["b"]\nexclude = ["c"]\n'
            'database_filters = { d = { property = "Status" } }'
        ),
    ],
)
def test_valid_definitions(tmp_path: Path, body: str):
    assert load_definition(write(tmp_path, body)).entries == ("s",)


def test_v1_definition_has_no_sources_and_ignores_unknown_keys(tmp_path: Path):
    path = write(tmp_path, 'version = 1\nx = 1\n[collections]\nuse = [" a "]\n')

    definition = load_definition(path)

    assert (definition.version, definition.sources, definition.use) == (1, (), ("a",))


def test_load_selection_resolves_declared_names_then_use(tmp_path: Path):
    store = tmp_path / "store"
    for name in ("declared", "used"):
        (store / name).mkdir(parents=True)
        (store / name / "manifest.json").write_text(json.dumps({"name": name}))
    write(
        tmp_path,
        source('type = "files"\npath = "."', "declared")
        + '[collections]\nuse = ["used"]\n',
    )

    selection = load_selection(
        tmp_path,
        registry=CollectionRegistry(global_root=tmp_path / "global"),
        collections_path=store,
        home=tmp_path.parent,
    )

    assert selection is not None
    assert selection.names == ("declared", "used")


# --- refused -----------------------------------------------------------------

FILES = 'type = "files"\npath = "."\n'
GITHUB = 'type = "github"\nrepos = ["a/b"]\n'
JIRA = 'type = "jira"\nurl = "https://j.example.com"\nquery = "q"\n'


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (v2(""), "[sources."),
        (v2("[collections]\nuse = []\n"), "[sources."),
        (source(FILES) + '[collections]\nuse = ["s"]\n', "'s'"),
        ('version = 2.0\n[collections]\nuse = ["s"]\n', "version"),
        ('version = 3\n[collections]\nuse = ["s"]\n', "versions 1 and 2"),
        # D3: unknown keys
        (v2('[source.x]\ntype = "files"\n[collections]\nuse = ["a"]\n'), "'source'"),
        (v2('[collections]\nuse = ["a"]\nusing = 1\n'), "'using'"),
        (source(FILES + 'exlude = ["a"]'), "'exlude'"),
        (source(FILES + 'query = "q"'), "'query'"),
        (v2('sources = 1\n[collections]\nuse = ["a"]\n'), "'sources'"),
        (v2('collections = 1\n[sources.s]\ntype = "outline"\n'), "'collections'"),
        (v2('[sources]\ns = 1\n[collections]\nuse = ["a"]\n'), "[sources.s]"),
        (v2('[collections]\nuse = "a"\n'), "[collections].use"),
        (v2('[collections]\nuse = [""]\n'), "[collections].use"),
        # D4: keys and types
        (source('path = "."'), "'type'"),
        (source('type = "nope"'), "'type'"),
        (source("type = 1"), "'type'"),
        (source('type = "files"'), "'path'"),
        (source('type = "files"\npath = " "'), "'path'"),
        (source(FILES + 'include = "*.md"'), "'include'"),
        (source(FILES + 'exclude = [""]'), "'exclude'"),
        (source(FILES + 'respect_gitignore = "no"'), "'respect_gitignore'"),
        (source('type = "github"'), "'repos'"),
        (source('type = "github"\nrepos = []'), "'repos'"),
        (source('type = "github"\nrepos = ["acme"]'), "'repos'"),
        (source('type = "github"\nrepos = ["a/b/c"]'), "'repos'"),
        (source('type = "jira"\nquery = "q"'), "'url'"),
        (source('type = "confluence"\nurl = "https://c.example.com"'), "'query'"),
        (source('type = "notion"\npages = "a"'), "'pages'"),
        (source('type = "slack"'), "'channels'"),
        (source('type = "slack"\nchannels = []'), "'channels'"),
        (source('type = "slack"\nchannels = ["#"]'), "'channels'"),
        (
            source('type = "slack"\nchannels = ["a"]\nmax_age_days = -1'),
            "'max_age_days'",
        ),
        (
            source('type = "slack"\nchannels = ["a"]\nmax_threads = true'),
            "'max_threads'",
        ),
        (
            source('type = "slack"\nchannels = ["a"]\ninclude_files = 1'),
            "'include_files'",
        ),
        (source('type = "slack"\nchannels = ["a"]\nurl = "https://x.test"'), "'url'"),
        (source('type = "notion"\ndatabases = [""]'), "'databases'"),
        (source('type = "notion"\ndatabase_filters = ["a"]'), "'database_filters'"),
        (source('type = "notion"\ndatabase_filters = { a = 1 }'), "'database_filters'"),
        (source('type = "outline"\nurl = ""'), "'url'"),
        (source('type = "outline"\nurl = "ftp://x.example.com"'), "'url'"),
        (source('type = "outline"\nurl = "https://"'), "'url'"),
        (source('type = "outline"\nurl = "https://a b"'), "'url'"),
        (source('type = "outline"\nurl = "https://x.example.com#a"'), "'url'"),
        # D7: names
        (source(FILES, '"a/b"'), "a/b"),
        (source(FILES, '".."'), ".."),
        (source(FILES, '"x.v1-backup"'), "x.v1-backup"),
        (source(FILES, "0" * 32), "0" * 32),
        (source(FILES, '" a"'), "' a'"),
        (source(FILES, '"a "'), "'a '"),
        (source(FILES, '"a\\u0007b"'), r"'a\x07b'"),
        (source('token = "x"', '"a\\nb"'), r"'a\nb'"),
        (source('type = "github"\nrepos = ["./b"]'), "'repos'"),
        (source('type = "github"\nrepos = ["a/.."]'), "'repos'"),
        ('version = "2"\n', "whole number"),
        ("version = false\n", "whole number"),
        (f"version = 0x{'f' * 5000}\n", "whole number"),
    ],
)
def test_rules_are_loud(tmp_path: Path, body: str, fragment: str):
    assert fragment in refused(tmp_path, body)


@pytest.mark.parametrize(
    "authority",
    [
        "localhost",
        "localhost:1",
        "my-host.example-corp.com:65535",
        "jira_internal",
        "example.com.",
        "10.0.0.1:8080",
        "[::1]",
        "[2001:db8::1]:443",
        "[::ffff:10.0.0.1]",
        "1password.com",
    ],
)
def test_url_accepts_a_real_host_and_port(tmp_path: Path, authority: str):
    body = source(f'type = "outline"\nurl = "https://{authority}/x"')
    assert load_definition(write(tmp_path, body)).entries == ("s",)


@pytest.mark.parametrize(
    "authority",
    [
        "",
        ":8080",
        ".",
        "...",
        "a..b",
        ".hidden",
        "-",
        "-a.example",
        "a-.example",
        "a" * 64,
        "999.1.1.1",
        "1.2.3",
        "[]",
        "[::::]",
        "[10.0.0.1]",
        "[::1",
        "::1",
        "zzhost:",
        "zzhost:abc",
        "zzhost:0",
        "zzhost:00",
        "zzhost:65536",
        "zzhost:99999",
        "zzhost:-1",
        "zzhost:80:80",
    ],
)
def test_url_refuses_a_malformed_host_or_port(tmp_path: Path, authority: str):
    message = refused(
        tmp_path, source(f'type = "outline"\nurl = "https://{authority}/x"')
    )
    assert "needs 'url' to be 'http(s)://host[:port][/path]'" in message
    assert "zzhost" not in message


@pytest.mark.parametrize("options", [FILES, f'type = "files"\npassword = "{SECRET}"'])
@pytest.mark.parametrize("name", [f"u:{SECRET}@host", f"https://u:{SECRET}@host/x"])
def test_a_declared_name_with_credentials_is_refused_unprinted(
    tmp_path: Path, name: str, options: str
):
    message = refused(tmp_path, source(options, f'"{name}"'))
    assert "[sources.<name>]" in message


@pytest.mark.parametrize("name", ["docs@v2", "team:docs", "docs@v2:latest"])
def test_a_declared_name_may_hold_a_colon_or_an_at_sign(tmp_path: Path, name: str):
    path = write(tmp_path, source(FILES, f'"{name}"'))
    assert load_definition(path).entries == (name,)


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("entry", ["{n}", "[{n}]", "{{ a = {n} }}"])
def test_an_integer_too_large_to_print_is_refused(
    tmp_path: Path, version: int, entry: str
):
    use = entry.format(n=f"0x{'f' * 5000}")
    body = f"version = {version}\n[collections]\nuse = [{use}]\n"
    assert "invalid '[collections].use' entry:" in refused(tmp_path, body)


@pytest.mark.parametrize(
    ("body", "key", "remedy"),
    [
        (GITHUB, "token", "set GITHUB_TOKEN"),
        (JIRA, "token", "ATLASSIAN_TOKEN (Cloud) or JIRA_TOKEN (Server)"),
        (JIRA, "api_token", "ATLASSIAN_TOKEN (Cloud) or JIRA_TOKEN (Server)"),
        (JIRA, "email", "ATLASSIAN_EMAIL (Cloud)"),
        (JIRA, "login", "JIRA_LOGIN (Server)"),
        (JIRA, "password", "JIRA_PASSWORD (Server)"),
        ('type = "confluence"\n', "token", "CONF_TOKEN (Server)"),
        ('type = "outline"\n', "api_token", "OUTLINE_API_TOKEN"),
        ('type = "notion"\n', "token", "NOTION_TOKEN"),
        ('type = "slack"\n', "token", "SLACK_TOKEN"),
        (FILES, "password", "remove it"),
        # checked before every other source rule
        ('type = "nope"\nbogus = 1\n', "token", "GITHUB_TOKEN"),
    ],
)
def test_credential_keys_name_the_variable(
    tmp_path: Path, body: str, key: str, remedy: str
):
    message = refused(tmp_path, source(f'{body}{key} = "{SECRET}"'))

    assert f"'{key}'" in message
    assert remedy in message


@pytest.mark.parametrize(
    ("body", "key"),
    [
        (source(f'{GITHUB}token = "{SECRET}"'), "token"),
        (source(f'type = "outline"\nurl = "https://u:{SECRET}@x.example.com"'), "url"),
        (source(f'type = "outline"\nurl = "https://{SECRET}@x.example.com"'), "url"),
        (source(f'type = "outline"\nurl = "u:{SECRET}@x.example.com"'), "url"),
        (source(f'type = "outline"\nurl = "{SECRET}.example.com"'), "url"),
        (
            source(f'type = "outline"\nurl = "https://x.example.com?token={SECRET}"'),
            "url",
        ),
        (source(f'type = "outline"\nurl = "https://{SECRET}<.example.com"'), "url"),
        (source(f'type = "files"\npath = "/{SECRET}"'), "path"),
        (source(f'type = "files"\npath = "../{SECRET}"'), "path"),
        (source(f'type = "github"\nrepos = ["{SECRET}"]'), "repos"),
        (source(f'type = "{SECRET}"'), "type"),
        (source(f'{FILES}include = "{SECRET}"'), "include"),
        (source(f'{FILES}exclude = [["{SECRET}"]]'), "exclude"),
        (source(f'{FILES}respect_gitignore = "{SECRET}"'), "respect_gitignore"),
        (source(f'type = "jira"\nurl = "https://x.io"\nquery = ["{SECRET}"]'), "query"),
        (v2(f'[collections]\nuse = [{{ a = "{SECRET}" }}]\n'), "[collections].use"),
        (v2(f'[collections]\nuse = "{SECRET}"\n'), "[collections].use"),
        (v2(f'sources = "{SECRET}"\n'), "sources"),
        (v2(f'collections = "{SECRET}"\n'), "collections"),
        (v2(f'[sources]\ns = "{SECRET}"\n'), "[sources.s]"),
        (f'version = "{SECRET}"\n', "version"),
        (f'version = ["{SECRET}"]\n', "version"),
    ],
)
def test_no_value_is_echoed(tmp_path: Path, body: str, key: str):
    assert key in refused(tmp_path, body)


# --- paths (D5) --------------------------------------------------------------


def files_at(value: str) -> str:
    return source(f"type = \"files\"\npath = '{value}'")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (root / "docs").mkdir()
    (tmp_path / "outside").mkdir()
    return root


@pytest.mark.parametrize("value", [".", "..", "../docs", "not/there/yet"])
def test_path_inside_the_git_root_is_accepted(repo: Path, value: str):
    assert load_definition(write(repo / "docs", files_at(value))).sources


def test_without_git_the_files_directory_is_the_boundary(tmp_path: Path):
    (tmp_path / "plain").mkdir()

    assert "'path'" in refused(tmp_path / "plain", files_at(".."))


@pytest.mark.parametrize(
    "value",
    [
        "../..",
        "../../outside",
        "escape",
        "escape/x",
        "loop",
        "loop/x",
        "loop/../escape",
        "loop/../escape/x",
        "l2/../escape",
        "l3",
        "~",
        "~/x",
        "/etc",
        "//server/share",
        "C:/x",
        "C:x",
        r"a\b",
        r"\\server\share",
    ],
)
def test_path_outside_or_unportable_is_refused(repo: Path, value: str):
    (repo / "docs" / "escape").symlink_to(repo.parent / "outside")
    (repo / "docs" / "loop").symlink_to("loop")
    (repo / "docs" / "l2").symlink_to("l3")
    (repo / "docs" / "l3").symlink_to("l2/../escape")

    assert "'path'" in refused(repo / "docs", files_at(value))


def test_unstable_path_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch):
    target = repo.resolve() / "target"
    (repo / "link").symlink_to(target)
    resolve = Path.resolve

    def changed_target(path: Path, strict: bool = False) -> Path:
        if path == target:
            return target.with_name("changed")
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", changed_target)
    assert "'path'" in refused(repo, files_at("link"))


def test_nul_in_a_path_is_refused(repo: Path):
    assert "'path'" in refused(repo, source('type = "files"\npath = "a\\u0000b"'))


def test_invalid_utf8_is_a_selection_error(tmp_path: Path):
    path = tmp_path / SELECTION_FILENAME
    path.write_bytes(b"version = 2\n# \xff\n")

    with pytest.raises(WorkspaceSelectionError, match="UTF-8"):
        load_definition(path)


# --- unparseable files -------------------------------------------------------


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    ("line", "position"),
    [
        (f"x = {{ {SECRET} = 1, {SECRET} = 2 }}", " at line 2, column "),
        (f'x = "{SECRET}', " at end of document."),
        (f"x = {'1' * 5000}", ""),
        (f"x = {'[' * 5000}{']' * 5000}", ""),
    ],
    ids=["duplicate-key", "unterminated", "huge-integer", "deep-nesting"],
)
def test_parser_failures_give_only_a_position(
    tmp_path: Path, version: int, line: str, position: str
):
    message = refused(tmp_path, f"version = {version}\n{line}")

    assert f"is not valid TOML{position}" in message
    assert "Duplicate" not in message


# --- drift -------------------------------------------------------------------

_SCHEMAS = {
    "files": (FileSystemConfig,),
    "github": (GitHubConfig,),
    "jira": (JiraConfig, JiraCloudConfig),
    "confluence": (ConfluenceConfig, ConfluenceCloudConfig),
    "outline": (OutlineConfig,),
    "notion": (NotionConfig,),
    "slack": (SlackConfig,),
}
_FIELD_NAMES = {
    ("files", "include"): "include_patterns",
    ("files", "exclude"): "exclude_patterns",
    ("github", "url"): "host",
}


def test_every_allowed_key_is_a_connector_field():
    assert set(SOURCE_KEYS) == set(_SCHEMAS)
    for type_, (required, optional) in SOURCE_KEYS.items():
        for schema in _SCHEMAS[type_]:
            for key in required | optional:
                field = _FIELD_NAMES.get((type_, key), key)
                assert field in schema.model_fields, (type_, key, schema)


def test_credential_variables_match_the_cli():
    for type_, keys in CREDENTIAL_ENV_VARS.items():
        cli_types = [
            t for t in (f"{type_}Cloud", type_) if t in SOURCE_CREDENTIAL_ENV_VARS
        ]
        assert set(keys) == {
            k for t in cli_types for k in SOURCE_CREDENTIAL_ENV_VARS[t]
        }
        for key, variables in keys.items():
            # `token` and `api_token` name the same secret on either deployment.
            aliases = {"token", "api_token"} if key in ("token", "api_token") else {key}
            expected = {
                SOURCE_CREDENTIAL_ENV_VARS[t][alias]
                for t in cli_types
                for alias in aliases
                if alias in SOURCE_CREDENTIAL_ENV_VARS[t]
            }
            assert {variable for variable, _ in variables} == expected, (type_, key)
    assert set(CREDENTIAL_ENV_VARS) == set(SOURCE_KEYS) - {"files"}
