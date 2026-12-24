import json
from scripts.developer_eval_run import (
    schedule,
    _command,
    _digest,
    _save,
    summarize_turn,
)

import pytest

from scripts.developer_eval_score import score_pairs


@pytest.fixture
def pilot(tmp_path):
    claims = {}
    for n, case in enumerate(("IX-01", "IX-02", "IX-03", "SH-01", "SH-02", "SH-03")):
        for i in range((3, 3, 2, 4, 3, 2)[n]):
            key = case + chr(97 + i)
            claims[key] = {
                "kind": "absence" if key == "IX-03b" or case == "SH-03" else "evidence"
            }
    (tmp_path / "claims.json").write_text(json.dumps(claims))
    labels = {}
    rows = []
    cases = sorted({c[:-1] for c in claims})
    order = schedule(cases, 220)
    (tmp_path / "models").write_text("models")
    commands = {
        arm: _command(tmp_path, tmp_path / "codex", arm)
        for arm in ("baseline", "assisted")
    }
    _save(
        tmp_path / "schedule.json",
        dict(
            seed=220,
            order=order,
            wheel="a" * 64,
            codex="1",
            smoke=False,
            commands=commands,
            prompts={c: "b" * 64 for c in cases},
            claims_sha256=_digest(tmp_path / "claims.json"),
        ),
    )
    for run, case, arms in order:
        for arm in arms:
            uid = f"{len(rows):08x}"
            target = tmp_path / uid
            target.mkdir()
            _save(target / "command.json", commands[arm])
            item = dict(type="command_execution", id="cmd", command="ls")
            events = [
                dict(type="turn.started"),
                dict(type="item.started", item=item),
                dict(
                    type="item.completed",
                    item=dict(
                        item, status="completed", aggregated_output="abc", exit_code=0
                    ),
                ),
                dict(
                    type="item.completed",
                    item=dict(type="agent_message", text="answer"),
                ),
                dict(
                    type="turn.completed", usage=dict(input_tokens=2, output_tokens=1)
                ),
            ]
            records = [dict(elapsed_s=i * 0.1, event=e) for i, e in enumerate(events)]
            (target / "events.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in records)
            )
            (target / "answer.txt").write_text("answer")
            row = {
                "pass": run,
                "id": uid,
                "arm": arm,
                "case": case,
                "wheel": "a" * 64,
                "prompt_sha256": "b" * 64,
                "trace_sha256": _digest(target / "events.jsonl"),
                "command_sha256": _digest(target / "command.json"),
                "schedule_sha256": _digest(tmp_path / "schedule.json"),
                **summarize_turn(records, arm, 0, 1.0),
            }
            _save(target / "receipt.json", row)
            row["receipt_sha256"] = _digest(target / "receipt.json")
            rows.append(row)
            labels[uid] = {}
            for key, claim in claims.items():
                if key[:-1] != case:
                    continue
                present = claim["kind"] == "evidence"
                labels[uid][key] = {
                    "response": "answer" if present else "abstain",
                    "correct": True,
                    "sufficient": present,
                    "citations": [
                        {"target": "old.py", "span": "2-3", "supported": True}
                    ]
                    if present
                    else [],
                }

    def score():
        (tmp_path / "labels.json").write_text(json.dumps(labels))
        (tmp_path / "index.json").write_text(json.dumps(rows))
        return score_pairs(tmp_path, tmp_path / "labels.json", tmp_path / "claims.json")

    return score, rows, labels


def test_ceiling_and_win(pilot):
    score, rows, labels = pilot
    assert score()["verdict"] == "ceiling"
    for row in rows:
        if row["arm"] == "baseline" and row["case"] == "IX-01":
            for key in ("IX-01a", "IX-01b"):
                labels[row["id"]][key].update(
                    response="omitted", correct=False, sufficient=False, citations=[]
                )
    report = score()
    assert report["verdict"] == "pilot_gain"
    assert report["passes"][0]["baseline"]["complete"] == 12
    assert report["passes"][0]["assisted"]["complete"] == 14
    labels[rows[0]["id"]]["IX-01c"]["citations"][0]["supported"] = False
    assert score()["verdict"] == "inconclusive"


def test_invalid_budget_refusal_and_unavailable(pilot):
    score, rows, labels = pilot
    labels[rows[8]["id"]]["IX-02a"].update(
        response="abstain", correct=False, sufficient=False, citations=[]
    )
    labels[rows[9]["id"]]["IX-02a"].update(
        response="omitted", correct=False, sufficient=False, citations=[]
    )
    labels[rows[3]["id"]]["IX-03b"].update(response="answer", correct=False)
    first = score()["passes"][0]
    assert first["baseline"]["credit"] == 16
    assert first["baseline"]["false_refusals"] == 0
    assert first["assisted"]["false_refusals"] == 1
    assert first["assisted"]["false_absences"] == 1
    for key, value in (("calls", 13), ("seconds", 121), ("status", "invalid")):
        previous = rows[0][key]
        rows[0][key] = value
        with pytest.raises(ValueError):
            score()
        rows[0][key] = previous


def test_incomplete_or_untraceable(pilot, tmp_path):
    score, rows, labels = pilot
    (tmp_path / rows[0]["id"] / "events.jsonl").unlink()
    with pytest.raises(ValueError):
        score()
    rows.pop(0)
    with pytest.raises(ValueError):
        score()


@pytest.mark.parametrize(
    "file", ["events.jsonl", "receipt.json", "command.json", "schedule.json"]
)
def test_tampered_trial_is_rejected(pilot, tmp_path, file):
    score, rows, labels = pilot
    root = tmp_path if file == "schedule.json" else tmp_path / rows[0]["id"]
    (root / file).write_text("{}\n")
    with pytest.raises(ValueError):
        score()


def test_missing_claim_is_rejected(pilot):
    score, rows, labels = pilot
    labels[rows[0]["id"]].popitem()
    with pytest.raises(ValueError):
        score()


@pytest.mark.parametrize(
    "event", [{}, {"elapsed_s": 0.0, "event": {"type": "turn.failed"}}]
)
def test_rehashed_fabricated_trace_rejected(pilot, tmp_path, event):
    score, rows, _ = pilot
    row = rows[0]
    target = tmp_path / row["id"]
    (target / "events.jsonl").write_text(json.dumps(event) + "\n")
    row["trace_sha256"] = _digest(target / "events.jsonl")
    del row["receipt_sha256"]
    _save(target / "receipt.json", row)
    row["receipt_sha256"] = _digest(target / "receipt.json")
    with pytest.raises(ValueError):
        score()
