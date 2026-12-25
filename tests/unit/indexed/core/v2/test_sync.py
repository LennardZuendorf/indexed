"""plan_sync, the sync state file and the deletion guard (pure)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from indexed.core.errors import CoreV2Error, UnsafeDeletionError
from indexed.core.v2 import sync
from indexed.protocols import Listing, SyncPlan
from tests.unit.indexed.core.v2._engine_helpers import _FakeConverter
from tests.unit.indexed.core.v2._sync_helpers import FakeSource


def _listing(items: dict[str, str], **kwargs) -> Listing:
    kwargs.setdefault("containers", {})
    return Listing(items=items, **kwargs)


def test_plan_fetches_new_unstated_and_changed_documents() -> None:
    listing = _listing({"new": "1", "nostate": "1", "changed": "2", "same": "1"})
    plan = sync.plan_sync(
        listing,
        {"changed": "1", "same": "1", "new": "1"},
        {"nostate", "changed", "same", "gone"},
    )
    assert plan == SyncPlan(fetch=["changed", "new", "nostate"], candidates=["gone"])
    fetch, candidates = plan
    assert (fetch, candidates) == (plan.fetch, plan.candidates)


def test_unsure_is_never_a_candidate() -> None:
    listing = _listing({"a": "1"}, unsure=frozenset({"redacted"}))
    plan = sync.plan_sync(listing, {"a": "1"}, {"a", "redacted"})
    assert plan == SyncPlan([], [])


def _guard(
    known: set[str],
    listing: Listing,
    containers: dict[str, str] | None = None,
    kept: set[str] | None = None,
):
    plan = sync.plan_sync(listing, {}, known)
    sync.check_deletions(
        "c1", listing, plan, known, containers or {}, kept=kept or set()
    )


def _ids(n: int, prefix: str = "a") -> set[str]:
    return {f"{prefix}{i:02d}" for i in range(n)}


def _listed(ids) -> Listing:
    return _listing({i: "1" for i in ids})


def test_guard_refuses_an_empty_listing_of_a_filled_index() -> None:
    with pytest.raises(UnsafeDeletionError, match="--allow-deletions") as info:
        _guard({"a"}, _listed([]))
    assert "c1" in str(info.value)
    assert isinstance(info.value, CoreV2Error)


def test_guard_allows_an_empty_listing_of_an_empty_index() -> None:
    _guard(set(), _listed([]))


@pytest.mark.parametrize(
    ("total", "gone", "refused"),
    [(20, 11, True), (20, 10, False), (19, 18, False), (21, 11, True)],
)
def test_guard_more_than_half_of_at_least_twenty(
    total: int, gone: int, refused: bool
) -> None:
    known = _ids(total)
    listing = _listed(sorted(known)[gone:])
    if not refused:
        _guard(known, listing)
        return
    with pytest.raises(UnsafeDeletionError, match=f"{gone} of {total}"):
        _guard(known, listing)


@pytest.mark.parametrize(("kept", "refused"), [(1, True), (2, False)])
def test_guard_share_compares_only_what_is_not_pending(
    kept: int, refused: bool
) -> None:
    known = _ids(20)
    listing = _listed(sorted(known)[11:])
    earlier = set(sorted(known)[:kept])
    if not refused:
        _guard(known, listing, kept=earlier)
        return
    with pytest.raises(UnsafeDeletionError, match="10 of 19"):
        _guard(known, listing, kept=earlier)


@pytest.mark.parametrize(("kept", "refused"), [(20, True), (21, False)])
def test_guard_vanished_container_needs_one_new_candidate(
    kept: int, refused: bool
) -> None:
    big, rest = _ids(21, "big"), _ids(40, "rest")
    containers = {i: "BIG" for i in big} | {i: "REST" for i in rest}
    listing = _listing({i: "1" for i in rest}, containers={i: "REST" for i in rest})
    earlier = set(sorted(big)[:kept])
    if not refused:
        _guard(big | rest, listing, containers, kept=earlier)
        return
    with pytest.raises(UnsafeDeletionError, match="'BIG' with 21"):
        _guard(big | rest, listing, containers, kept=earlier)


@pytest.mark.parametrize("container", ["acme/api", None])
def test_guard_missing_container_ignores_kept_candidates(container: str | None) -> None:
    listing = _listing({"a": "1"}, missing=frozenset({"acme/api"}))
    containers = {"a": "x"} | ({"b": container, "c": container} if container else {})
    _guard({"a", "b", "c"}, listing, containers, kept={"b", "c"})
    with pytest.raises(UnsafeDeletionError, match="acme/api"):
        _guard({"a", "b", "c"}, listing, containers, kept={"b"})


def test_guard_refuses_an_empty_listing_even_if_all_were_kept() -> None:
    with pytest.raises(UnsafeDeletionError, match="lists nothing"):
        _guard({"a"}, _listed([]), kept={"a"})


@pytest.mark.parametrize(("size", "refused"), [(20, True), (19, False)])
def test_guard_refuses_a_vanished_container(size: int, refused: bool) -> None:
    big, rest = _ids(size, "big"), _ids(40, "rest")
    containers = {i: "BIG" for i in big} | {i: "REST" for i in rest}
    listing = _listing({i: "1" for i in rest}, containers={i: "REST" for i in rest})
    if not refused:
        _guard(big | rest, listing, containers)
        return
    with pytest.raises(UnsafeDeletionError, match="'BIG'"):
        _guard(big | rest, listing, containers)


def test_guard_keeps_a_container_that_still_lists_something() -> None:
    big, rest = _ids(20, "big"), _ids(40, "rest")
    containers = {i: "BIG" for i in big}
    # Only a new document is left in BIG.
    listing = _listing({i: "1" for i in rest} | {"new": "1"}, containers={"new": "BIG"})
    _guard(big | rest, listing, containers)
    # One old document is left, listed without its container.
    _guard(big | rest, _listed(rest | {"big00"}), containers)


@pytest.mark.parametrize(
    ("containers", "refused"),
    [
        ({"a": "x", "b": "acme/api"}, True),  # a candidate in the missing one
        ({"a": "x"}, True),  # a candidate whose container is unknown
        ({"a": "x", "b": "acme/web"}, False),
        ({"a": "acme/api", "b": "acme/web"}, False),  # the listed one only
    ],
)
def test_guard_and_a_missing_configured_container(
    containers: dict[str, str], refused: bool
) -> None:
    listing = _listing({"a": "1"}, missing=frozenset({"acme/api"}))
    if not refused:
        _guard({"a", "b"}, listing, containers)
        return
    with pytest.raises(UnsafeDeletionError, match="acme/api"):
        _guard({"a", "b"}, listing, containers)


@pytest.mark.parametrize(
    ("missing", "containers"),
    [
        ("Acme/Api", {"a": "x", "b": "acme/api"}),  # configured case differs
        ("acme/api", {"a": "x", "b": "Acme/Api"}),  # held case differs
    ],
)
def test_a_missing_container_matches_case_insensitively(
    missing: str, containers: dict[str, str]
) -> None:
    listing = _listing({"a": "1"}, missing=frozenset({missing}))
    with pytest.raises(UnsafeDeletionError, match=missing):
        _guard({"a", "b"}, listing, containers)


def test_a_missing_container_without_candidates_passes() -> None:
    _guard({"a"}, _listing({"a": "1"}, missing=frozenset({"acme/api"})))


def test_refusal_suggests_the_command_for_the_collection() -> None:
    with pytest.raises(UnsafeDeletionError) as info:
        _guard({"a"}, _listed([]))
    assert "`indexed index update c1 --allow-deletions`" in str(info.value)


def _run(source: FakeSource, state: sync.SyncState) -> sync.SyncResult:
    indexed = dict.fromkeys(state.tokens, "")
    return sync.read_changes("c1", source, _FakeConverter(), state, indexed)


def _indexed(source: FakeSource) -> sync.SyncState:
    return sync.SyncState(
        tokens={i: token for i, (token, _) in source.docs.items()},
        containers=dict(source.containers),
    )


def _keep(
    source: FakeSource, ids: list[str], state: sync.SyncState | None = None
) -> sync.SyncState:
    """One run in which ``ids`` vanish and the source does not confirm them."""
    state = state or _indexed(source)
    for doc_id in ids:
        del source.docs[doc_id]
    source.confirm_result = set()
    result = _run(source, state)
    assert result.deletions == []
    assert set(ids) <= set(result.state.absent_since)
    source.confirm_result = None
    return result.state


@pytest.mark.parametrize(
    ("batches", "last"),
    [([50], 49), ([30, 30], 39)],  # half of them, then the rest; 60 stuck as kept
)
def test_pending_documents_do_not_dilute_the_half_rule(
    batches: list[int], last: int
) -> None:
    source = FakeSource({f"a{i:03d}": ("1", ["x"]) for i in range(100)})
    ids = sorted(source.docs)
    state, pending = _indexed(source), 0
    for size in batches:
        state = _keep(source, ids[pending : pending + size], state)
        pending += size
    for doc_id in ids[pending : pending + last]:
        del source.docs[doc_id]  # confirmed gone this time

    with pytest.raises(UnsafeDeletionError, match=f"{last} of {100 - pending}"):
        _run(source, state)


def test_a_container_cannot_vanish_over_two_runs() -> None:
    big = [f"BIG-{i:02d}" for i in range(25)]
    rest = [f"REST-{i:02d}" for i in range(100)]
    source = FakeSource({i: ("1", ["x"]) for i in big + rest})
    source.containers = {i: i.split("-")[0] for i in big + rest}
    state = _keep(source, big[:6])
    for doc_id in big[6:]:
        del source.docs[doc_id]

    with pytest.raises(UnsafeDeletionError, match="'BIG' with 25"):
        _run(source, state)


def test_state_round_trips(tmp_path: Path) -> None:
    state = sync.SyncState(
        tokens={"a": "1"},
        containers={"a": "P"},
        absent_since={"b": datetime(2026, 1, 1, tzinfo=timezone.utc)},
    )
    state.save(tmp_path)
    assert (tmp_path / "sync_state.json").is_file()
    assert sync.SyncState.load(tmp_path) == state
    assert [p.name for p in tmp_path.iterdir()] == ["sync_state.json"]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "not json",
        "[]",
        '{"version": 99, "tokens": {"a": "1"}}',
        '{"version": 1, "tokens": []}',
        '{"version": 1, "tokens": {}, "containers": {}, "absent_since": {"a": "x"}}',
    ],
)
def test_unusable_state_reads_as_none(tmp_path: Path, text: str | None) -> None:
    if text is not None:
        (tmp_path / "sync_state.json").write_text(text, encoding="utf-8")
    assert sync.SyncState.load(tmp_path) == sync.SyncState()
