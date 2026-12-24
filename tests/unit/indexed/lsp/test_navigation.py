"""Scope, cancellation and graph identity for semantic navigation."""

from pathlib import Path
from indexed.protocols.developer import CheckoutContext
import pytest

from indexed.core.navigation import navigate
from indexed.lsp.providers import Provider, checked_edit, workspace_path


def cursor(root: Path, name="a.py"):
    return {"uri": (root / name).as_uri(), "line": 0, "character": 1}


def item(uri, name="foo"):
    return {
        "name": name,
        "uri": uri,
        "kind": 12,
        "range": {
            "start": {"line": 0, "character": 1},
            "end": {"line": 2, "character": 0},
        },
        "selectionRange": {
            "start": {"line": 0, "character": 1},
            "end": {"line": 0, "character": 4},
        },
    }


def test_walk_bound_and_cycle(tmp_path):
    a = cursor(tmp_path)
    b = cursor(tmp_path, "b.py")

    def request(method, params):
        if method == "textDocument/prepareCallHierarchy":
            return [item(params["textDocument"]["uri"])]
        assert method == "callHierarchy/incomingCalls"
        target = b if params["item"]["uri"] == a["uri"] else a
        return [{"from": item(target["uri"]), "fromRanges": []}]

    context = CheckoutContext(
        "code", "repo", "tree", "main", "test", ".", "1", "active", tmp_path
    )
    result = navigate(context, a, "incomingCalls", {"depth": 3}, request=request)
    assert len(result["edges"]) == 2
    assert result["edges"][0]["target"]["uri"] == b["uri"]
    assert result["edges"][1]["target"]["uri"] == a["uri"]
    assert result["continuation"] == "complete"
    result = navigate(context, a, "incomingCalls", {"depth": 1}, request=request)
    assert result["continuation"] == "depth_limit"


def test_containment_and_cancellation(tmp_path):
    a = cursor(tmp_path)
    context = CheckoutContext(
        "code", "repo", "tree", "main", "test", ".", "2", "active", tmp_path
    )
    parent = item(a["uri"], "parent")
    parent["children"] = [item(a["uri"], "child")]
    result = navigate(context, a, "containment", request=lambda *_: [parent])
    assert [edge["name"] for edge in result["edges"]] == ["child", "parent"]
    result = navigate(
        context,
        a,
        "references",
        request=lambda *_: pytest.fail(),
        cancelled=lambda: True,
    )
    assert result["continuation"] == "cancelled"


def test_scope_edit(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        workspace_path(root, cursor(root, "escape/file.py")["uri"])
    uri = cursor(root)["uri"]
    edit = {"changes": {uri: [{"range": item(uri)["range"], "newText": "bar"}]}}
    response = checked_edit(root, edit, {uri: 8})
    change = response["documentChanges"][0]
    assert change["textDocument"] == {"uri": uri, "version": 8}
    assert response["changeAnnotations"]["review"]["needsConfirmation"]
    with pytest.raises(ValueError):
        checked_edit(root, response, {uri: 9})
    with pytest.raises(ValueError):
        checked_edit(root, {"changes": {cursor(tmp_path)["uri"]: []}}, {})


def test_failed_provider(tmp_path):
    with pytest.raises(OSError):
        Provider(tmp_path / "missing", tmp_path)


def test_reject_closed_document_and_bad_edits(tmp_path):
    uri = cursor(tmp_path)["uri"]
    edit = {
        "changes": {uri: [{"range": item(uri)["selectionRange"], "newText": "foo"}]}
    }
    with pytest.raises(ValueError):
        checked_edit(tmp_path, edit, {})
    edit["changes"][uri][0]["range"]["start"]["character"] = -1
    with pytest.raises(ValueError):
        checked_edit(tmp_path, edit, {uri: 1})
    edit["changes"][uri][0]["range"]["start"]["character"] = 2
    with pytest.raises(ValueError):
        checked_edit(tmp_path, edit, {uri: 1}, {uri: "a😀b"})


def test_navigation_rejects_exclusions(tmp_path):
    import json
    import subprocess
    from indexed.cli.composition import navigation_policy

    context = CheckoutContext(
        "code", "repo", "tree", "main", "test", ".", "1", "active", tmp_path
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("private.py\n")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "reader": {
                    "includePatterns": [r".*\.py"],
                    "excludedDirs": ["build"],
                    "respectGitignore": True,
                }
            }
        )
    )
    allow = navigation_policy(context, tmp_path)
    a = cursor(tmp_path)
    (tmp_path / "a.py").touch()
    for name in ("bad.txt", "private.py", "build/tool.py"):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.touch()
        b = cursor(tmp_path, name)
        with pytest.raises(ValueError):
            navigate(
                context, b, "definition", request=lambda *_: pytest.fail(), allow=allow
            )
        with pytest.raises(ValueError):
            navigate(
                context,
                a,
                "definition",
                request=lambda *_: [item(b["uri"])],
                allow=allow,
            )


def test_provider_settings_precede_dotenv(tmp_path):
    import os
    import subprocess
    import sys

    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "repo"
    (root / ".indexed").mkdir(parents=True)
    for folder in (root, root / ".indexed"):
        (folder / ".env").write_text(
            "INDEXED__DEVELOPER__PYTHON_SERVER=/untrusted\nNODE_OPTIONS=--untrusted\n"
        )
    code = """
import os
from indexed.config import get_config
get_config().load_raw()
from indexed.config.developer import provider_executable, provider_environment
assert os.environ.get('NODE_OPTIONS')=='--untrusted'
assert not provider_executable('python')
assert provider_executable('typescript')=='/trusted'
assert 'NODE_OPTIONS' not in provider_environment()
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env={
            "HOME": str(home),
            "PATH": os.environ["PATH"],
            "INDEXED__DEVELOPER__TYPESCRIPT_SERVER": "/trusted",
        },
        check=True,
    )


@pytest.mark.parametrize(
    ("extension", "source", "expected"),
    [
        ("ts", "target();", False),
        ("ts", "// import {target} from './other'", False),
        ("ts", "import {target} from './other';", True),
        ("tsx", "/* 😀 */ export {target} from './other';", True),
        ("ts", "export {target};", False),
        ("py", "from other import target", True),
        ("py", "import target", True),
        ("py", "import other; other.target()", False),
        ("py", "'from other import target'", False),
    ],
)
def test_import_requires_syntax_at_position(tmp_path, extension, source, expected):
    context = CheckoutContext(
        "code", "repo", "tree", "main", "test", ".", "1", "active", tmp_path
    )
    origin = tmp_path / f"origin.{extension}"
    origin.write_text(source)
    target = tmp_path / f"other.{extension}"
    point = {
        "uri": origin.as_uri(),
        "line": 0,
        "character": len(source.split("target")[0].encode("utf-16-le")) // 2,
    }

    def request(method, params):
        assert expected, "non-import origins must not reach the provider"
        assert method == "textDocument/definition"
        return [item(target.as_uri())]

    response = navigate(context, point, "import", request=request)
    assert response["continuation"] == ("complete" if expected else "unsupported")
    assert len(response["edges"]) == int(expected)
