"""Declared dependency ceilings that keep dependency updates resolvable."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_tree_sitter_is_capped_where_docling_refuses_it():
    """An unbounded parsing requirement silently killed every dependency update.

    ``docling-core[chunking]`` requires ``tree-sitter <0.27.0`` in every release
    that accepts our ``pillow>=13.0.0`` security floor, so a requirement of
    ``>=0.26.0`` alone is unsatisfiable at 0.27.0. The weekly Dependabot run
    proposed 0.27.0, failed to resolve and aborted the whole job — no dependency
    update landed between 2025-10-28 and 2026-12-23. The declared ceiling is what
    keeps that job alive: raise it in the same change that raises docling's.
    """
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    (requirement,) = [
        entry
        for entry in pyproject["project"]["dependencies"]
        if re.match(r"tree-sitter\s*[><=]", entry)
    ]
    ceiling = re.search(r"<\s*([0-9]+)\.([0-9]+)\.([0-9]+)", requirement)
    assert ceiling, requirement
    assert tuple(int(part) for part in ceiling.groups()) <= (0, 27, 0), requirement
