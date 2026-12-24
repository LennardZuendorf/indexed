"""Checkout measurements must fail closed on incorrect answers."""

import pytest
from scripts.developer_eval_workflows import check_hit


def test_check_hit():
    hit = {
        "text": "def lookup():\n    return 'left'",
        "locator": {"kind": "line_span", "start_line": 1, "end_line": 2},
    }
    response = {
        "schema": "indexed.search/1",
        "collections": ["checkout"],
        "documents": [{"id": "api.py", "hits": [hit]}],
    }
    check_hit(response, "left")
    with pytest.raises(ValueError):
        check_hit(response, "right")
    hit["locator"]["end_line"] = 1
    with pytest.raises(ValueError):
        check_hit(response, "left")


def test_cache_workload(tmp_path, monkeypatch):
    from collections import OrderedDict
    from indexed.core.v2 import loaded
    from scripts.developer_eval_workflows import cache_workload

    monkeypatch.setattr(loaded, "_collections", OrderedDict())
    result = cache_workload(tmp_path)
    assert result["overflow_chunks"] == 50001
    assert result["evicted"] == "left"
    assert result["verified"] == 180
    assert len(result["runs"]) == 3
    assert all(len(run["pairs"]) == 30 for run in result["runs"])


def test_wrong_evidence_is_never_timed(tmp_path, monkeypatch):
    from indexed.core.v2 import loaded
    from scripts.developer_eval_workflows import cache_workload
    from collections import OrderedDict

    monkeypatch.setattr(loaded, "_collections", OrderedDict())
    monkeypatch.setattr(
        loaded.LoadedCollection, "nearest", lambda *args: [("wrong", 1.0)]
    )
    with pytest.raises(ValueError, match="evidence"):
        cache_workload(tmp_path)


def _watch_runs():
    def arm(enabled):
        return dict(
            enabled=enabled,
            clients=2,
            warm_ns=[1000] * 30,
            idle_seconds=10.0,
            cpu_fraction=0.005,
            idle_writes=0,
            idle_embeddings=0,
            stale=0,
            verified=30,
            builds=int(enabled),
            build_ns=[1] if enabled else [],
            publish_ns=[7_000_000_000] if enabled else [],
            first_ns=[1, 2],
            publications=int(enabled),
            fresh_ns=8_000_000_000 if enabled else None,
            fresh_clients=2 if enabled else 0,
            peak_rss_bytes=200,
            read_blocks=0,
            init_ns=1,
            poll_seconds=2.0,
            quiet_seconds=5.0,
        )

    return [[arm(bool((i + j) % 2)) for j in range(2)] for i in range(3)]


def test_watch_requires_both_profiles():
    from scripts.developer_eval_workflows import watch_budget, default_eligible

    reports: list[dict] = [
        dict(
            profile=p,
            sha256="a" * 64,
            chunks=c,
            runs=_watch_runs(),
            defaults=dict(enabled=False, quiet_seconds=5, poll_seconds=2),
        )
        for p, c in [("small", 2), ("large", 50001)]
    ]
    assert all(watch_budget(r["runs"]) for r in reports)
    assert default_eligible(reports)
    assert not default_eligible(reports[:1])
    assert not default_eligible(reports * 2)
    reports[1]["chunks"] = 50000
    assert not default_eligible(reports)
    reports[1]["chunks"] = 50001
    settings = reports[1].pop("defaults")
    assert not default_eligible(reports)
    for field, value in (
        ("enabled", "false"),
        ("quiet_seconds", 2),
        ("poll_seconds", 5),
    ):
        reports[1]["defaults"] = {**settings, field: value}
        assert not default_eligible(reports)
    reports[1]["defaults"] = settings
    for report in reports:
        report["sha256"] = "z" * 64
    assert not default_eligible(reports)
    reports[0]["sha256"] = "a" * 64
    reports[1]["sha256"] = "b" * 64
    assert not default_eligible(reports)


@pytest.mark.parametrize(
    "key,value",
    [
        ("cpu_fraction", 0.01),
        ("cpu_fraction", float("nan")),
        ("idle_embeddings", 1),
        ("idle_writes", 1),
        ("stale", 1),
        ("builds", 2),
        ("build_ns", []),
        ("first_ns", []),
        ("publish_ns", [1]),
        ("publish_ns", [9_000_000_000]),
        ("publications", 0),
        ("publications", 2),
        ("fresh_ns", None),
        ("fresh_ns", 1),
        ("fresh_clients", 1),
        ("clients", 1),
        ("warm_ns", [1051] * 30),
        ("warm_ns", [1000] * 29),
        ("verified", 29),
        ("quiet_seconds", 0.1),
        ("idle_seconds", 1),
    ],
)
def test_watch_denies_failures(key, value):
    from scripts.developer_eval_workflows import watch_budget

    runs = _watch_runs()
    runs[1][0][key] = value
    assert not watch_budget(runs)
    del runs[1][0][key]
    assert not watch_budget(runs)


def test_pinned_history_fixture(tmp_path):
    import os
    from scripts.developer_eval_workflows import seed_history

    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    first = seed_history(tmp_path / "a", env)
    assert first == seed_history(tmp_path / "b", env)
    assert first[-1]["commit"] == "709f35938fd87a7ec6738bcce744cbf80272ce65"
    assert len({k["author"] for k in first}) >= 3
    assert len({k["commit"] for k in first}) >= 3


def test_measures_sidecar_disk_growth(tmp_path):
    from scripts.developer_eval_workflows import _history_sizes

    (tmp_path / "history.json").write_bytes(b"[]")
    (tmp_path / "attribution.json").write_bytes(b"{}")
    with pytest.raises(FileNotFoundError):
        _history_sizes(tmp_path)
    (tmp_path / "attribution.npy").write_bytes(b"1234")
    assert _history_sizes(tmp_path) == dict(
        history_bytes=2, attribution_bytes=6, index_bytes=8
    )
