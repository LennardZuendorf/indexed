"""Create and update of a connector that implements partial sync."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from indexed.core import engine
from indexed.core.errors import CoreV2Error, UnsafeDeletionError
from indexed.core.v2 import ingestion, services
from indexed.protocols import MIN_ABSENCE, SourceConfig
from indexed.utils.strict_reads import IncompleteReadError, strict_reads
from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
    mock_embedding,
    recording_embedding,
)
from tests.unit.indexed.core.v2._sync_helpers import FakeSource, corpus

CFG = SourceConfig(name="c1", type="jiraCloud", base_url_or_path="u")


def _create(cols: Path, source: FakeSource) -> None:
    with mock_embedding():
        ingestion.create(
            [CFG],
            connector_factory=source.connector_factory,
            collections_path=str(cols),
        )
    source.fetched.clear()


def _update(cols: Path, source: FakeSource, **kwargs) -> list[str]:
    with recording_embedding() as embedded:
        ingestion.update(
            [CFG],
            collections_path=str(cols),
            manifest_factory=source.manifest_factory,
            **kwargs,
        )
    return embedded


def _docstore(cols: Path) -> dict:
    return json.loads((cols / "c1" / "storage" / "docstore.json").read_text())


def _ids(cols: Path) -> set[str]:
    return {k.split("::")[0] for k in _docstore(cols)["docstore/data"]}


def _state(cols: Path) -> dict:
    return json.loads((cols / "c1" / "sync_state.json").read_text())


def _manifest(cols: Path) -> dict:
    return json.loads((cols / "c1" / "manifest.json").read_text())


def _files(cols: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(p.relative_to(cols)): (p.stat().st_ino, p.read_bytes())
        for p in sorted(cols.rglob("*"))
        if p.is_file() and p.suffix == ".json"
    }


def test_create_writes_the_listing_tokens(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    source.containers = {"a00": "P", "a01": "P", "a02": "Q"}
    source.incomplete = {"a02"}
    _create(tmp_path, source)

    assert _ids(tmp_path) == {"a00", "a01", "a02"}
    state = _state(tmp_path)
    assert state["tokens"] == {"a00": "t1", "a01": "t1"}
    assert state["containers"] == source.containers
    assert source.strict == [True]


def test_create_leaves_out_an_item_gone_before_the_fetch(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    source.vanished = {"a01"}
    _create(tmp_path, source)
    assert _ids(tmp_path) == {"a00"}
    assert _state(tmp_path)["tokens"] == {"a00": "t1"}


def test_create_refuses_a_missing_container(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    source.missing = {"acme/gone"}
    with pytest.raises(CoreV2Error, match="acme/gone"):
        _create(tmp_path, source)
    assert not (tmp_path / "c1").exists()


def test_update_fetches_only_new_and_changed(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    source.docs["a01"] = ("t2", ["edited"])
    source.docs["new"] = ("t1", ["brand new"])

    embedded = _update(tmp_path, source)

    assert source.fetched == ["a01", "new"]
    assert sorted(embedded) == ["brand new", "edited"]
    assert _state(tmp_path)["tokens"] == {
        "a00": "t1",
        "a01": "t2",
        "a02": "t1",
        "new": "t1",
    }
    assert _manifest(tmp_path)["numberOfDocuments"] == 4
    assert source.saved == 1


def test_no_change_leaves_storage_and_embeds_nothing(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    before = _files(tmp_path)

    assert _update(tmp_path, source) == []

    after = _files(tmp_path)
    assert source.fetched == []
    assert source.confirmed == []
    for name, stamp in before.items():
        if "storage" in name:
            assert after[name] == stamp, name
    assert _state(tmp_path)["tokens"] == {"a00": "t1", "a01": "t1", "a02": "t1"}


def test_only_confirmed_candidates_are_deleted(tmp_path: Path) -> None:
    source = FakeSource(corpus(4))
    _create(tmp_path, source)
    del source.docs["a01"]  # really gone
    source.hidden = {"a02"}  # listing lag

    assert _update(tmp_path, source) == []

    ((asked, since),) = source.confirmed
    assert asked == ["a01", "a02"]
    assert source.strict == [True, True, True]
    assert _ids(tmp_path) == {"a00", "a02", "a03"}
    state = _state(tmp_path)
    assert set(state["tokens"]) == {"a00", "a02", "a03"}
    assert state["absent_since"] == {"a02": since["a02"].isoformat()}
    assert _manifest(tmp_path)["numberOfDocuments"] == 3

    _update(tmp_path, source)
    assert source.confirmed[-1] == (["a02"], {"a02": since["a02"]})


def test_ids_the_connector_was_not_asked_about_are_not_deleted(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    source.hidden = {"a01"}
    source.confirm_result = {"a00", "a02"}
    _update(tmp_path, source)
    assert _ids(tmp_path) == {"a00", "a01", "a02"}


def test_unsure_is_kept_without_asking(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.unsure = {"a01"}
    _update(tmp_path, source)
    assert source.confirmed == []
    assert _ids(tmp_path) == {"a00", "a01"}
    assert set(_state(tmp_path)["tokens"]) == {"a00", "a01"}


def test_a_document_without_chunks_is_known_and_deletable(tmp_path: Path) -> None:
    source = FakeSource(corpus(2) | {"empty": ("t1", []), "other": ("t1", [])})
    _create(tmp_path, source)

    _update(tmp_path, source)
    assert source.fetched == []

    del source.docs["empty"]
    _update(tmp_path, source)
    assert "empty" not in _state(tmp_path)["tokens"]
    assert "empty" not in _docstore(tmp_path)["docstore/metadata"]
    _update(tmp_path, source)
    assert len(source.confirmed) == 1


def test_incomplete_and_vanished_items_get_no_new_token(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["a00 partial"])
    source.docs["a01"] = ("t2", ["a01 new text"])
    source.incomplete = {"a00"}
    source.vanished = {"a01"}

    _update(tmp_path, source)

    tokens = _state(tmp_path)["tokens"]
    assert "a00" not in tokens
    assert tokens["a01"] == "t1"
    assert _ids(tmp_path) == {"a00", "a01", "a02"}
    source.incomplete, source.vanished = set(), set()
    source.fetched.clear()
    _update(tmp_path, source)
    assert source.fetched == ["a00", "a01"]


def test_incomplete_but_unchanged_document_loses_its_token(tmp_path: Path) -> None:
    source = FakeSource(corpus(1))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["text of a00"])
    source.incomplete = {"a00"}
    _update(tmp_path, source)
    assert _state(tmp_path)["tokens"] == {}


def test_a_collection_without_state_fetches_once_and_embeds_nothing(
    tmp_path: Path,
) -> None:
    docs = [make_doc(i, [f"text of {i}"]) for i in ("a00", "a01")]
    docs.append(make_doc("empty", []))
    with mock_embedding():
        ingestion.create(
            [CFG],
            connector_factory=make_connector_factory(docs),
            collections_path=str(tmp_path),
        )
    before = _files(tmp_path)
    source = FakeSource(corpus(2) | {"empty": ("t1", [])})

    assert _update(tmp_path, source) == []

    assert source.fetched == ["a00", "a01", "empty"]
    after = _files(tmp_path)
    assert all(after[n] == s for n, s in before.items() if "storage" in n)
    assert set(_state(tmp_path)["tokens"]) == {"a00", "a01", "empty"}
    source.fetched.clear()
    _update(tmp_path, source)
    assert source.fetched == []


def test_changed_metadata_with_equal_text_is_published(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["text of a00"])
    source.modified["a00"] = "2026-03-01T00:00:00+00:00"

    assert _update(tmp_path, source) == []

    node = _docstore(tmp_path)["docstore/data"]["a00::chunk_0"]["__data__"]
    assert node["metadata"]["modified_time"] == "2026-03-01T00:00:00+00:00"
    assert _manifest(tmp_path)["lastModifiedDocumentTime"].startswith("2026-03-01")
    vectors = json.loads(
        (tmp_path / "c1" / "storage" / "default__vector_store.json").read_text()
    )
    assert set(vectors["embedding_dict"]) == {"a00::chunk_0", "a01::chunk_0"}


@pytest.mark.parametrize("step", ["listing_error", "confirm_error"])
def test_a_failing_source_changes_no_file(tmp_path: Path, step: str) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    del source.docs["a01"]
    source.docs["a00"] = ("t2", ["edited"])
    setattr(source, step, IncompleteReadError("boom"))
    before = _files(tmp_path)

    with pytest.raises(IncompleteReadError):
        _update(tmp_path, source)

    assert _files(tmp_path) == before
    assert source.saved == 0


def test_guard_runs_before_confirmation_and_keeps_the_index(tmp_path: Path) -> None:
    source = FakeSource(corpus(20))
    _create(tmp_path, source)
    for i in range(11):
        del source.docs[f"a{i:02d}"]
    before = _files(tmp_path)

    with pytest.raises(UnsafeDeletionError, match="--allow-deletions"):
        _update(tmp_path, source)
    assert source.confirmed == []
    assert source.fetched == []
    assert _files(tmp_path) == before

    _update(tmp_path, source, allow_deletions=True)
    assert len(_ids(tmp_path)) == 9
    assert _manifest(tmp_path)["numberOfDocuments"] == 9


def test_kept_candidates_do_not_block_later_updates(tmp_path: Path) -> None:
    source = FakeSource(corpus(20))
    _create(tmp_path, source)
    for i in range(11):
        del source.docs[f"a{i:02d}"]
    source.confirm_result = set()  # the source cannot prove any of them gone

    _update(tmp_path, source, allow_deletions=True)
    source.docs["a19"] = ("t2", ["edited"])
    _update(tmp_path, source)

    assert len(_ids(tmp_path)) == 20
    assert source.fetched[-1] == "a19"
    assert len(source.confirmed[-1][0]) == 11


def test_allow_deletions_still_confirms_each_one(tmp_path: Path) -> None:
    source = FakeSource(corpus(3))
    _create(tmp_path, source)
    source.hidden = {"a00", "a01", "a02"}
    _update(tmp_path, source, allow_deletions=True)
    assert len(source.confirmed) == 1
    assert len(_ids(tmp_path)) == 3


def test_every_document_can_be_deleted(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.docs = {}
    _update(tmp_path, source, allow_deletions=True)
    assert _ids(tmp_path) == set()
    assert _manifest(tmp_path)["numberOfDocuments"] == 0


@pytest.mark.parametrize("stateless", [False, True])
def test_guard_uses_containers_of_documents_no_longer_listed(
    tmp_path: Path, stateless: bool
) -> None:
    # Without state the connector's ``container_of`` names the container.
    source = FakeSource(corpus(20, "big-") | corpus(40, "rest-"))
    source.containers = {i: i.split("-")[0] for i in source.docs}
    _create(tmp_path, source)
    if stateless:
        (tmp_path / "c1" / "sync_state.json").unlink()
    for i in [i for i in source.docs if i.startswith("big-")]:
        del source.docs[i]

    with pytest.raises(UnsafeDeletionError, match="'big'"):
        _update(tmp_path, source)


def test_engine_facade_passes_allow_deletions(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.docs = {}
    with pytest.raises(UnsafeDeletionError):
        engine.update(
            [CFG],
            collections_path=str(tmp_path),
            manifest_factory=source.manifest_factory,
        )
    with mock_embedding():
        engine.update(
            [CFG],
            collections_path=str(tmp_path),
            manifest_factory=source.manifest_factory,
            allow_deletions=True,
        )
    assert _ids(tmp_path) == set()
    assert services.update.__kwdefaults__["allow_deletions"] is False


def test_a_fetched_id_must_match_the_converted_document(tmp_path: Path) -> None:
    source = FakeSource(corpus(1))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["x"])
    source._doc = lambda doc_id: make_doc("renamed", ["x"])  # type: ignore[method-assign]
    with pytest.raises(CoreV2Error, match="renamed"):
        _update(tmp_path, source)


def test_fetching_an_unrequested_id_fails(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["x"])
    original = source.fetch
    source.fetch = lambda ids: original([*ids, "a01"])  # type: ignore[method-assign]
    with pytest.raises(CoreV2Error, match="a01"):
        _update(tmp_path, source)


def test_a_run_without_sync_drops_no_longer_true_state(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    with mock_embedding():
        ingestion.update(
            [CFG],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [make_doc("a00", ["rewritten"])]
            ),
        )
    assert not (tmp_path / "c1" / "sync_state.json").exists()


def test_absence_keeps_its_first_time_until_the_item_is_listed_again(
    tmp_path: Path,
) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.hidden = {"a01"}
    before = datetime.now(timezone.utc)

    _update(tmp_path, source)
    first = source.confirmed[-1][1]["a01"]
    assert before <= first <= datetime.now(timezone.utc)
    assert MIN_ABSENCE == timedelta(hours=1)

    old = first - timedelta(hours=2)
    path = tmp_path / "c1" / "sync_state.json"
    state = json.loads(path.read_text())
    state["absent_since"]["a01"] = old.isoformat()
    path.write_text(json.dumps(state))
    _update(tmp_path, source)
    assert source.confirmed[-1][1] == {"a01": old}
    assert _state(tmp_path)["absent_since"] == {"a01": old.isoformat()}

    source.hidden = set()
    _update(tmp_path, source)
    assert _state(tmp_path)["absent_since"] == {}


def test_listing_receives_the_indexed_ids(tmp_path: Path) -> None:
    source = FakeSource(corpus(2) | {"empty": ("t1", [])})
    _create(tmp_path, source)
    _update(tmp_path, source)
    assert source.known == [set(), {"a00", "a01", "empty"}]


def test_an_incomplete_item_fails_under_strict_reads(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["partial"])
    source.incomplete = {"a00"}
    before = _files(tmp_path)

    with strict_reads(), pytest.raises(IncompleteReadError, match="a00"):
        _update(tmp_path, source)

    assert _files(tmp_path) == before


def test_a_fetched_token_replaces_the_listing_token(tmp_path: Path) -> None:
    source = FakeSource(corpus(2))
    source.fetch_tokens = {"a00": "seen"}
    _create(tmp_path, source)
    assert _state(tmp_path)["tokens"] == {"a00": "seen", "a01": "t1"}


def test_an_item_converting_to_nothing_fails(tmp_path: Path) -> None:
    source = FakeSource(corpus(1))
    _create(tmp_path, source)
    source.docs["a00"] = ("t2", ["edited"])

    class _Nothing:
        def convert(self, raw):
            return []

    run = source.manifest_factory
    with pytest.raises(CoreV2Error, match="a00"), mock_embedding():
        ingestion.update(
            [CFG],
            collections_path=str(tmp_path),
            manifest_factory=lambda m, p: run(m, p)._replace(converter=_Nothing()),
        )


def test_a_handled_missing_container_stops_refusing(tmp_path: Path) -> None:
    source = FakeSource(corpus(2, "acme-") | corpus(2, "kept-"))
    source.containers = {i: i.split("-")[0] for i in source.docs}
    _create(tmp_path, source)
    for i in ("acme-00", "acme-01"):
        del source.docs[i]
    source.missing = {"acme"}

    with pytest.raises(UnsafeDeletionError, match="'acme'"):
        _update(tmp_path, source)
    _update(tmp_path, source, allow_deletions=True)
    _update(tmp_path, source)
    assert _ids(tmp_path) == {"kept-00", "kept-01"}


def test_usable_state_check(tmp_path: Path) -> None:
    source = FakeSource(corpus(1))
    _create(tmp_path, source)
    assert engine.has_sync_state("c1", str(tmp_path))
    (tmp_path / "c1" / "sync_state.json").write_text('{"version": 99}')
    assert not engine.has_sync_state("c1", str(tmp_path))
    (tmp_path / "c1" / "sync_state.json").unlink()
    assert not engine.has_sync_state("c1", str(tmp_path))


@pytest.mark.parametrize("sync_run", [False, True])
def test_notion_state_survives_the_swap(tmp_path: Path, sync_run: bool) -> None:
    """The swap itself carries it: ``post_run`` may never happen."""
    source = FakeSource(corpus(1))
    _create(tmp_path, source)
    (tmp_path / "c1" / "notion_state.json").write_text("kept")
    source.docs["a00"] = ("t2", ["edited"])
    factory = source.manifest_factory
    if not sync_run:
        factory = make_update_manifest_factory([make_doc("a00", ["edited"])])

    with mock_embedding():
        ingestion.update(
            [CFG], collections_path=str(tmp_path), manifest_factory=factory
        )

    assert (tmp_path / "c1" / "notion_state.json").read_text() == "kept"
