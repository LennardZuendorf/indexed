"""``typing.Generator[X]`` raises at import on 3.11 and 3.12; CI runs 3.13."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def test_typing_generator_always_gets_three_arguments() -> None:
    bad = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if not any(
            isinstance(node, ast.ImportFrom)
            and node.module == "typing"
            and any(alias.name == "Generator" for alias in node.names)
            for node in ast.walk(tree)
        ):
            continue
        bad += [
            f"{path}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "Generator"
            and not (isinstance(node.slice, ast.Tuple) and len(node.slice.elts) == 3)
        ]
    assert not bad
