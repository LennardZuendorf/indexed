from pathlib import Path
from hashlib import sha256
import re
import json
import pytest
from scripts.developer_eval_fixture import materialize


def test_missing_repository_cannot_publish(tmp_path):
    with pytest.raises(ValueError):
        materialize(tmp_path / "out", Path("eval/developer"), {})
    assert not (tmp_path / "out").exists()


@pytest.fixture()
def captures(tmp_path):
    root = tmp_path / "captures"
    tracker = root / "tracker"
    tracker.mkdir(parents=True)
    records = []
    for alias in ("ix-cli-search.py", "shards-204.md"):
        raw = (alias + "\n").encode()
        (tracker / alias).write_bytes(raw)
        records.append(
            dict(
                kind="tracker",
                alias=alias,
                current=alias.endswith(".py"),
                revision="a" * 40,
                repo="indexed" if alias.endswith(".py") else "shards",
                bytes=len(raw),
                sha256=sha256(raw).hexdigest(),
            )
        )
    questions = {
        f"{project}-{index:02}": "Question"
        for project in ("IX", "SH")
        for index in range(1, 4)
    }
    claims = {
        case + letter: {"bundles": [["ix-cli-search.py:1-1"]]}
        for case in questions
        for letter in ("ab" if case == "SH-03" else "abc")
    }
    for name, payload in [
        ("capture", records),
        ("questions", questions),
        ("claims", claims),
    ]:
        (root / f"{name}.json").write_text(json.dumps(payload))
    (root / "prompt.txt").write_text("Prompt")
    return root


@pytest.mark.parametrize("kind", ["unsafe", "duplicate", "drift"])
def test_capture_drift_rejected(captures, tmp_path, kind):
    path = captures / "capture.json"
    records = json.loads(path.read_text())
    if kind == "unsafe":
        records[0]["alias"] = "../capture.json"
    elif kind == "duplicate":
        records.append(records[0])
    else:
        (captures / "tracker" / records[0]["alias"]).write_text("source has changed")
    path.write_text(json.dumps(records))
    with pytest.raises(
        ValueError,
        match={
            "drift": "source drift",
            "unsafe": "unsafe source",
            "duplicate": "duplicate alias",
        }[kind],
    ):
        materialize(
            tmp_path / "out", captures, {"indexed": tmp_path, "shards": tmp_path}
        )
    assert not (tmp_path / "out").exists()


def test_neutral_names_and_reproducible_receipt(captures, tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root in (first, second):
        materialize(root, captures, {"indexed": tmp_path, "shards": tmp_path})
        for profile, count in (("current-source", 1), ("augmented", 2)):
            names = list((root / profile / "evidence").iterdir())
            assert len(names) == count
            assert all(
                re.fullmatch(r"(indexed|shards)-[a-f0-9]{12}\.(py|md)", p.name)
                for p in names
            )
            assert "alias" not in (root / profile / "origins.json").read_text()
        entries = (root / "frozen.sha256").read_text().splitlines()
        assert len(entries) == len([p for p in root.rglob("*") if p.is_file()]) - 1
        for line in entries:
            digest, relative = line.split("  ", 1)
            assert sha256((root / relative).read_bytes()).hexdigest() == digest
    assert (first / "frozen.sha256").read_bytes() == (
        second / "frozen.sha256"
    ).read_bytes()
