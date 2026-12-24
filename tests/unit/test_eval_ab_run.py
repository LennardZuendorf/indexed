from pathlib import Path
import pytest
from scripts.eval_ab_run import measure


def test_partial_fixture_is_invalid():
    with pytest.raises(ValueError, match="together"):
        measure(Path("."), "", "", cases_path=Path("eval/cases.json"))
