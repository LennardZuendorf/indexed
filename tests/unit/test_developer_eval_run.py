import pytest
from scripts.developer_eval_run import schedule, inspect_payload


def test_balanced_pairs():
    rows = schedule(["a", "b", "c", "d", "e", "f"], 220)
    assert len(rows) == 18
    assert sum(order[0] == "assisted" for _, _, order in rows) == 9


def test_failure_never_scores_as_abstention():
    with pytest.raises(ValueError):
        inspect_payload(
            {"schema": "indexed.search/1", "collection_errors": [{"error": "broken"}]},
            "trial",
        )


def test_history_diagnostic_and_locator(tmp_path):
    from scripts import developer_eval_run as trial

    (tmp_path / "scorer").mkdir()
    trial._save(tmp_path / "scorer/crosswalk.json", {"a": "a.tsx", "b": "b.tsx"})
    trial._save(
        tmp_path / "scorer/claims.json",
        {
            "SH-01a": {"bundles": [["a:2-2"]], "current_source_gap": True},
            "SH-01b": {"bundles": [["b:2-2"]], "current_source_gap": True},
        },
    )
    (tmp_path / "current-source/evidence").mkdir(parents=True)
    root = tmp_path / "augmented/evidence"
    root.mkdir(parents=True)
    origins = []
    for name in ("a.tsx", "b.tsx"):
        (root / name).write_text("header\nremove()\n")
        origins.append(
            dict(file=name, repo="shards", revision=name[0] * 40, path="BulkBar.tsx")
        )
    trial._save(root.parent / "origins.json", origins)
    hit = dict(
        text="remove()", locator=dict(kind="line_span", start_line=2, end_line=2)
    )
    payload = dict(documents=[dict(id="b.tsx", hits=[hit])])
    scores = trial.grade(tmp_path, "augmented", "SH-01", payload)
    assert scores["SH-01b"]["hit"] and not scores["SH-01a"]["hit"]
    rows = trial.history_rows(tmp_path, "augmented", scores, scores)
    assert rows[1]["rank"] == 1 and rows[1]["revision"] == "b" * 40
    assert rows[1]["opens"] == ["no_handle"]
    hit["locator"]["start_line"] = 1
    hit["locator"]["end_line"] = 1
    bad = trial.grade(tmp_path, "augmented", "SH-01", payload)
    assert bad["SH-01b"]["bundles"][0][0]["status"] == "invalid_locator"
    absent = trial.grade(tmp_path, "current-source", "SH-01", dict(documents=[]))
    assert absent["SH-01b"]["bundles"][0][0]["status"] == "absent"


def test_installed_hashes_ignore_bytecode_only(tmp_path):
    from scripts import developer_eval_run as trial

    runtime = tmp_path / "run"
    runtime.mkdir()
    fixture = tmp_path / "data"
    fixture.mkdir()
    wheel = tmp_path / "candidate.whl"
    wheel.write_bytes(b"wheel")
    lib = runtime / "UV_TOOL_DIR/indexed-sh/lib"
    lib.mkdir(parents=True)
    site = lib / "python3.13/site-packages"
    package = site / "indexed/__init__.py"
    metadata = site / "indexed_sh-1.0.dist-info/METADATA"
    for path in (package, metadata):
        path.parent.mkdir(parents=True)
    metadata.write_text("version")
    dependency = site / "other.py"
    dependency.write_text("original")
    package.write_text("first")
    trial._save(
        runtime / "setup.json",
        dict(
            wheel=str(wheel),
            sha256=trial._digest(wheel),
            fixture={},
            installed=trial._inventory(lib),
            augmented=dict(workspace={}, collection={}),
        ),
    )
    (lib / "__pycache__").mkdir()
    (lib / "__pycache__/installed.pyc").write_bytes(b"cache")
    trial._verify(runtime, fixture, "augmented")
    dependency.write_text("changed")
    trial._verify(runtime, fixture, "augmented", candidate_only=True)
    with pytest.raises(ValueError, match="dependency"):
        trial._verify(runtime, fixture, "augmented")
    dependency.write_text("original")
    metadata.write_text("tampered")
    with pytest.raises(ValueError, match="dependency"):
        trial._verify(runtime, fixture, "augmented", candidate_only=True)
    metadata.write_text("version")
    package.write_text("changed")
    with pytest.raises(ValueError, match="dependency"):
        trial._verify(runtime, fixture, "augmented", candidate_only=True)
    with pytest.raises(ValueError, match="dependency"):
        trial._verify(runtime, fixture, "augmented")
    wheel.write_bytes(b"other")
    with pytest.raises(ValueError, match="wheel"):
        trial._verify(runtime, fixture, "augmented")


def test_tracker_passage_survives_split_headings_and_inline_code(tmp_path):
    from scripts import developer_eval_run as trial

    (tmp_path / "scorer").mkdir()
    trial._save(tmp_path / "scorer/crosswalk.json", {"a": "a.md"})
    trial._save(tmp_path / "scorer/claims.json", {"IX-01a": {"bundles": [["a:1-3"]]}})
    root = tmp_path / "augmented/evidence"
    root.mkdir(parents=True)
    (root / "a.md").write_text("The floor changes.\n\nSee `code.foo` now.\n")
    hits = [
        dict(text=text, locator=dict(kind="headings"))
        for text in ["See \n```\ncode.foo\n```\n now.", "The floor changes."]
    ]
    payload = dict(documents=[dict(id="a.md", hits=hits)])
    assert trial.grade(tmp_path, "augmented", "IX-01", payload)["IX-01a"]["hit"]
    hits.pop()
    assert not trial.grade(tmp_path, "augmented", "IX-01", payload)["IX-01a"]["hit"]


@pytest.mark.parametrize("failure", [False, True])
def test_transport_failure_invalidates_turn_even_with_answer(failure):
    from scripts.developer_eval_run import summarize_turn

    item = dict(type="mcp_tool_call", id="m", server="indexed", tool="search")
    events = [
        dict(type="turn.started"),
        dict(type="item.started", item=item),
        dict(
            type="item.completed",
            item=dict(
                item,
                status="failed" if failure else "completed",
                error={"message": "broken"} if failure else None,
                result=None if failure else {"content": []},
            ),
        ),
        dict(type="item.completed", item=dict(type="agent_message", text="answer")),
        dict(type="turn.completed", usage=dict(input_tokens=2, output_tokens=1)),
    ]
    actual = summarize_turn(
        [dict(elapsed_s=i * 0.1, event=e) for i, e in enumerate(events)],
        "assisted",
        0,
        1.0,
    )
    assert actual["status"] == ("invalid" if failure else "ok")
    assert actual["retrieval_ms"] == [100.0]


@pytest.mark.parametrize(
    ("tool", "closing", "expected"),
    [
        ("exec", "exec", "ok"),
        ("wait", "wait", "ok"),
        ("exec", "wait", "invalid"),
        ("web_search", "web_search", "invalid"),
        ("mcp__other__foo", "mcp__other__foo", "invalid"),
    ],
)
def test_wrapper_counts_only_leaf_calls(tool, closing, expected):
    from scripts.developer_eval_run import summarize_turn

    warning = dict(
        type="error",
        severity="warning",
        message="Under-development features enabled: skip_host_skill_discovery. Set suppress_unstable_features_warning",
    )
    wrapper = dict(type="tool_call", id="wrapper", tool=tool)
    events = [
        dict(type="item.completed", item=warning),
        dict(type="turn.started"),
        dict(type="item.started", item=wrapper),
    ]
    for token in ("one", "two"):
        leaf = dict(id=token, type="command_execution")
        events.extend(
            [
                dict(type="item.started", item=leaf),
                dict(
                    type="item.completed",
                    item=dict(
                        leaf, aggregated_output="hi", status="completed", exit_code=0
                    ),
                ),
            ]
        )
    events.extend(
        [
            dict(type="item.completed", item=dict(wrapper, tool=closing)),
            dict(type="item.completed", item=dict(type="agent_message", text="answer")),
            dict(type="turn.completed", usage=dict(input_tokens=2, output_tokens=1)),
        ]
    )
    records = [dict(event=e, elapsed_s=i * 0.01) for i, e in enumerate(events)]
    actual = summarize_turn(records, "baseline", 0, 1.0)
    assert actual["status"] == expected
    assert actual["calls"] == actual["completed"] == 2
    warning["message"] = "other warning"
    assert summarize_turn(records, "baseline", 0, 1.0)["status"] == "invalid"
