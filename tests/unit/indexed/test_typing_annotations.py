"""Generator annotations must spell all three type arguments.

typing.Generator only gained defaults in Python 3.13; a one-argument form raises
TypeError at import time on 3.11 and 3.12.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "indexed"


def _short_generator_annotations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript):
            continue
        name = getattr(node.value, "id", None) or getattr(node.value, "attr", None)
        if name == "Generator" and not isinstance(node.slice, ast.Tuple):
            hits.append(f"{path.relative_to(SRC.parents[1])}:{node.lineno}")
    return hits


def test_generator_annotations_spell_all_type_arguments() -> None:
    hits = [
        hit for path in SRC.rglob("*.py") for hit in _short_generator_annotations(path)
    ]
    assert hits == []
