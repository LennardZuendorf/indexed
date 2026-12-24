"""Grade blinded #220 claim labels against a completed, frozen three-pass trial.

labels.json maps opaque turn id to claim id to {response: answer|abstain|omitted,
correct: bool, sufficient: bool, citations: [{target, span, supported: bool}]}.
The judge verifies revision and span against the frozen rubric, then freezes
the labels before viewing traces. Optional <id>/evidence.json maps claim id to
delivered, never_requested, retrieval_miss, link_failure, absent or unknown.
"""

import argparse
from collections import Counter
from hashlib import sha256
from importlib import import_module
from itertools import product
import json
import math
from pathlib import Path
import re
from typing import Any

from indexed.eval.mixed import percentile

runner = (
    import_module(".developer_eval_run", __package__)
    if __package__
    else import_module("developer_eval_run")
)

ARMS = ("baseline", "assisted")
PASSES = (1, 2, 3)
GUARDS = ("false_citations", "false_refusals", "false_absences")


def _read(path):
    def unique(items):
        data = dict(items)
        if len(data) != len(items):
            raise ValueError(f"{path}: duplicate key")
        return data

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def _require(ok, detail):
    if not ok:
        raise ValueError(detail)


def _judge(label, evidence, valid, source):
    _require(
        isinstance(label, dict)
        and {"response", "correct", "sufficient", "citations"} <= label.keys(),
        "Incomplete claim label",
    )
    response = label["response"]
    correct = label["correct"]
    links = label["citations"]
    _require(response in ("answer", "abstain", "omitted"), "Unknown response")
    _require(
        type(correct) is bool
        and type(label["sufficient"]) is bool
        and isinstance(links, list),
        "Malformed label",
    )
    for link in links:
        _require(
            isinstance(link, dict)
            and {"supported", "target", "span"} <= link.keys()
            and type(link["supported"]) is bool
            and all(
                isinstance(link[k], str) and link[k].strip() for k in ("target", "span")
            ),
            "Malformed citation",
        )
    supported = sum(link["supported"] for link in links)
    grounded = label["sufficient"] and supported > 0
    right = valid and correct and response == ("answer" if evidence else "abstain")
    credit = right and (grounded or not evidence) and supported == len(links)
    _require(
        source
        in (
            "delivered",
            "never_requested",
            "retrieval_miss",
            "link_failure",
            "absent",
            "unknown",
        ),
        "Unknown evidence status",
    )
    cause = "ok" if credit else ("answer_error" if source == "delivered" else source)
    return dict(
        correct=int(right),
        credit=int(credit),
        complete=int(right and evidence and grounded),
        supported_claims=int(credit and evidence),
        citations=len(links),
        supported=supported,
        false_citations=len(links) - supported,
        false_refusals=int(evidence and response == "abstain"),
        false_absences=int(not evidence and response == "answer"),
        omitted=int(response == "omitted"),
        failure=cause if valid else "budget",
    )


def _timings(samples):
    return {
        "count": len(samples),
        "first": samples[0] if samples else None,
        "p50": percentile(samples, 0.5) if samples else None,
        "p95": percentile(samples, 0.95) if samples else None,
    }


def _summarize(rows):
    totals = Counter()
    for row in rows:
        for claim in row["judgments"].values():
            totals.update({k: v for k, v in claim.items() if k != "failure"})
    totals["cases"] = sum(r["full_credit"] for r in rows)
    return dict(
        totals,
        accuracy=totals["supported"] / totals["citations"]
        if totals["citations"]
        else None,
        completeness=totals["complete"] / 14,
        headroom=14 - totals["supported_claims"],
    )


def _effort(rows):
    return dict(
        turns=len(rows),
        seconds=_timings([row["seconds"] for row in rows]),
        retrieval_ms=_timings([ms for r in rows for ms in r.get("retrieval_ms", [])]),
        usage=[row.get("usage") for row in rows],
        **{
            k: sum(row[k] for row in rows)
            for k in ("calls", "completed", "errors", "bytes")
        },
    )


def _verify_schedule(traces, claims, index, cases):
    path = traces / "schedule.json"
    _require(path.is_file(), "Missing schedule")
    plan = _read(path)
    _require(
        isinstance(plan, dict)
        and {
            "order",
            "wheel",
            "claims_sha256",
            "codex",
            "smoke",
            "seed",
            "commands",
            "prompts",
        }
        <= plan.keys(),
        "Incomplete schedule",
    )
    _require(
        plan["smoke"] is False
        and plan["codex"]
        and re.fullmatch(r"[a-f0-9]{64}", plan["wheel"])
        and plan["claims_sha256"] == runner._digest(claims),
        "Unbound trial",
    )
    order = runner.schedule(cases, plan["seed"])
    _require(plan["order"] == [list(item) for item in order], "Wrong seed or schedule")
    _require(
        [(r["pass"], r["case"], r["arm"]) for r in index]
        == [(n, key, arm) for n, key, arms in order for arm in arms],
        "Out of order",
    )
    _require(
        set(plan["commands"]) == set(ARMS) and set(plan["prompts"]) == set(cases),
        "Incomplete commands or prompts",
    )
    for arm, cmd in plan["commands"].items():
        _require(
            isinstance(cmd, list)
            and "-m" in cmd
            and cmd[cmd.index("-m") + 1 : cmd.index("-m") + 2] == ["gpt-6.2-sol"]
            and 'model_reasoning_effort="medium"' in cmd
            and any(option.startswith("mcp_servers.indexed.command=") for option in cmd)
            == (arm == "assisted"),
            "Invalid agent command",
        )
    return plan


def _verify_receipt(directory, row, plan):
    receipt = directory / "receipt.json"
    command = directory / "command.json"
    raw = directory / "events.jsonl"
    _require(
        all(p.is_file() for p in (receipt, command, raw, directory / "answer.txt")),
        "Missing trace",
    )
    _require(
        runner._digest(receipt) == row.get("receipt_sha256")
        and _read(receipt) == {k: v for k, v in row.items() if k != "receipt_sha256"},
        "Receipt mismatch",
    )
    _require(
        row.get("schedule_sha256") == runner._digest(directory.parent / "schedule.json")
        and row.get("wheel") == plan["wheel"]
        and row.get("prompt_sha256") == plan["prompts"][row["case"]]
        and re.fullmatch("[0-9a-f]{64}", row["prompt_sha256"]),
        "Schedule mismatch",
    )
    _require(
        row.get("command_sha256") == runner._digest(command)
        and _read(command) == plan["commands"][row["arm"]],
        "Command mismatch",
    )
    _require(
        row.get("trace_sha256") == runner._digest(raw)
        and (directory / "answer.txt").read_text() == row["answer"],
        "Trace or answer mismatch",
    )
    try:
        records = [json.loads(line) for line in raw.read_text().splitlines()]
        actual = runner.summarize_turn(
            records, row["arm"], row["exit_code"], row["seconds"]
        )
    except (TypeError, KeyError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed event") from exc
    _require(
        records and all(row.get(k) == v for k, v in actual.items()),
        "Trace does not reconcile",
    )


def score_pairs(traces: Path, labels: Path, claims: Path) -> dict[str, Any]:
    index = _read(traces / "index.json")
    gold = _read(claims)
    judgments = _read(labels)
    cases = sorted({key[:-1] for key in gold})
    _require(
        len(cases) == 6
        and Counter(g["kind"] for g in gold.values()) == {"evidence": 14, "absence": 3},
        "Wrong claim inventory",
    )
    _require(
        len(index) == 36
        and len({r["id"] for r in index}) == 36
        and set(judgments) == {r["id"] for r in index},
        "Incomplete labels or turns",
    )
    scheduled = {(r["pass"], r["case"], r["arm"]): r for r in index}
    _require(set(scheduled) == set(product(PASSES, cases, ARMS)), "Incomplete pass")
    plan = _verify_schedule(traces, claims, index, cases)
    invalid = False
    for row in index:
        uid = row["id"]
        _require(re.fullmatch(r"[a-fA-F0-9]+", uid), "Invalid turn id")
        directory = traces / uid
        _verify_receipt(directory, row, plan)
        _require(
            row["status"] in ("ok", "timeout", "invalid", "overbudget"),
            "Unknown arm outcome",
        )
        invalid |= row["status"] == "invalid"
        for k in ("calls", "completed", "errors", "bytes"):
            _require(type(row[k]) is int and row[k] >= 0, "Invalid tool counts")
        _require(
            math.isfinite(row["seconds"]) and row["seconds"] >= 0,
            "Invalid turn duration",
        )
        valid = row["status"] == "ok" and row["seconds"] <= 120 and row["calls"] <= 12
        expected = {key for key in gold if key[:-1] == row["case"]}
        _require(set(judgments[uid]) == expected, "Incomplete claim labels")
        path = directory / "evidence.json"
        evidence = _read(path) if path.exists() else {}
        row["judgments"] = {
            key: _judge(
                judgments[uid][key],
                gold[key]["kind"] == "evidence",
                valid,
                evidence.get(key, "unknown"),
            )
            for key in sorted(expected)
        }
        row["full_credit"] = all(c["credit"] for c in row["judgments"].values())
        del row["answer"]
    reports: list[dict[str, Any]] = []
    misses = set()
    regression = False
    tied = {arm: [] for arm in ARMS}
    for run in PASSES:
        summary = {
            arm: _summarize([scheduled[run, case, arm] for case in cases])
            for arm in ARMS
        }
        pairs = {}
        for case in cases:
            left, right = [scheduled[run, case, arm] for arm in ARMS]
            outcomes = {}
            for key, base in left["judgments"].items():
                candidate = right["judgments"][key]
                if not base["credit"] and gold[key]["kind"] == "evidence":
                    misses.add(key)
                regression |= any(candidate[k] > base[k] for k in GUARDS)
                outcomes[key] = candidate["credit"] - base["credit"]
            pairs[case] = outcomes
            if not any(outcomes.values()) and all(
                all(
                    left["judgments"][key][k] == right["judgments"][key][k]
                    for k in (*GUARDS, "correct", "complete")
                )
                for key in outcomes
            ):
                for row in (left, right):
                    tied[row["arm"]].append(row)
        counts = Counter(delta for case in pairs.values() for delta in case.values())
        reports.append(
            dict(
                summary,
                paired=pairs,
                wins=counts[1],
                losses=counts[-1],
                ties=counts[0],
                gain=summary["assisted"]["supported_claims"]
                - summary["baseline"]["supported_claims"],
            )
        )
    gains = [r["gain"] for r in reports]
    verdict = "inconclusive"
    if invalid:
        verdict = "invalid"
    elif not misses:
        verdict = "ceiling"
    elif (
        len(misses) >= 2
        and sum(n >= 2 for n in gains) >= 2
        and sum(gains) > 0
        and not regression
    ):
        verdict = "pilot_gain"
    return dict(
        verdict=verdict,
        wheel=plan["wheel"],
        schedule_sha256=runner._digest(traces / "schedule.json"),
        passes=reports,
        turns=index,
        guardrail_regression=regression,
        distinct_misses=sorted(misses),
        labels_sha256=sha256(labels.read_bytes()).hexdigest(),
        claims_sha256=sha256(claims.read_bytes()).hexdigest(),
        effort={
            arm: _effort(
                tied[arm]
                if verdict == "ceiling"
                else [row for row in index if row["arm"] == arm]
            )
            for arm in ARMS
        },
        effort_scope="quality_tied" if verdict == "ceiling" else "all",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("traces", "labels", "claims", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    report = score_pairs(args.traces, args.labels, args.claims)
    with args.out.open("x") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
