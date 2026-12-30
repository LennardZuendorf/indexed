"""Private acceptance checks. Run outside the agent submission workspace."""

from pathlib import Path
from runpy import run_path
from types import SimpleNamespace


def main(workspace: Path) -> None:
    resolve = run_path(str(workspace / "repo/scope.py"))["resolve_workspace"]
    good = SimpleNamespace(has_project_definition=lambda: True)
    empty = SimpleNamespace(has_project_definition=lambda: False)
    fallback = object()
    explicit = object()
    assert resolve(explicit, [good], fallback) is explicit
    assert resolve(None, [empty, good], fallback) is good
    assert resolve(None, [empty], fallback) is fallback
    assert resolve(None, [], fallback, allow_fallback=False) is None
    assert resolve(None, [empty, good], fallback, allow_fallback=False) is good
    assert resolve(explicit, [], fallback, allow_fallback=False) is explicit
    try:
        resolve(None, [], fallback, False)
    except TypeError:
        pass
    else:
        raise AssertionError("allow_fallback must be keyword-only")


if __name__ == "__main__":
    import sys

    main(Path(sys.argv[1]))
