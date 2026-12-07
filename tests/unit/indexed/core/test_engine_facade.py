"""Unit tests for the version-dispatching facade ``indexed.core.engine``.

Covers plan.md scenarios: surface parity with v1, unmarked collections routing
to v1 for every op, and an explicit ``--engine v2`` selector raising
``EngineMismatchError`` before any I/O (v2 not yet implemented).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _make_collection(base: Path, name: str, payload: dict | None = None) -> Path:
    coll = base / name
    coll.mkdir(parents=True, exist_ok=True)
    body = {"collectionName": name, "numberOfDocuments": 1}
    if payload:
        body.update(payload)
    (coll / "manifest.json").write_text(json.dumps(body), encoding="utf-8")
    return coll


# --- surface parity ----------------------------------------------------------


def test_facade_all_matches_v1_exports() -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine as v1

    # ``expand`` is facade-only: both engines implement ``expand_document``
    # behind the facade, but the v1 engine surface itself does not route it.
    assert set(facade.__all__) == set(v1._EXPORTS) | {"expand"}


def test_facade_dir_matches_v1_exports() -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine as v1

    assert set(dir(facade)) == set(v1._EXPORTS) | {"expand"}


def test_shared_types_are_reexported_from_v1() -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    for name in (
        "SourceConfig",
        "CollectionStatus",
        "CollectionInfo",
        "PhasedProgressCallback",
        "SearchService",
        "InspectService",
    ):
        assert getattr(facade, name) is getattr(v1_services, name)


def test_routed_callables_exist() -> None:
    import indexed.core.engine as facade

    for name in (
        "create",
        "update",
        "clear",
        "collection_exists",
        "search",
        "status",
        "inspect",
        "expand",
    ):
        assert callable(getattr(facade, name))


# --- default path routes to v1 unchanged (engine=None) -----------------------


def test_clear_without_engine_routes_to_v1(monkeypatch, tmp_path: Path) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    calls = []
    monkeypatch.setattr(
        v1_services,
        "clear",
        lambda names, collections_path=None: calls.append((names, collections_path)),
    )

    facade.clear(["c"], collections_path=str(tmp_path))

    assert calls == [(["c"], str(tmp_path))]


def test_status_without_engine_routes_to_v1(monkeypatch, tmp_path: Path) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    sentinel = object()
    monkeypatch.setattr(
        v1_services,
        "status",
        lambda collection_names=None, **kw: sentinel,
    )

    result = facade.status(["c"], collections_path=str(tmp_path))

    assert result is sentinel


def test_collection_exists_without_engine_does_not_detect(tmp_path: Path) -> None:
    """A create-gate existence check on a non-existent collection must return
    False, never raise — engine=None must not trigger detection I/O."""
    import indexed.core.engine as facade

    assert facade.collection_exists("nope", collections_path=str(tmp_path)) is False


def test_create_without_engine_routes_to_v1(monkeypatch, tmp_path: Path) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    captured = {}

    def fake_create(configs, **kwargs):
        captured["configs"] = configs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(v1_services, "create", fake_create)

    facade.create(
        ["cfg"],
        connector_factory=lambda c: None,
        collections_path=str(tmp_path),
    )

    assert captured["configs"] == ["cfg"]
    assert "engine" not in captured["kwargs"]


def test_search_rerank_not_forwarded_to_v1(monkeypatch, tmp_path: Path) -> None:
    """v1's ``search`` has no ``rerank`` param (core-v2-discoverability/2, R2)
    — an explicit ``rerank=True``/``False`` on an all-v1 search must never be
    forwarded, or v1's ``search`` would raise ``TypeError`` on the unexpected
    kwarg."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    captured = {}

    def fake_search(query, **kwargs):
        captured["kwargs"] = kwargs
        return {}

    monkeypatch.setattr(v1_services, "search", fake_search)

    facade.search(
        "q",
        configs=[type("Cfg", (), {"name": "legacy"})()],
        collections_path=str(tmp_path),
        rerank=True,
    )

    assert "rerank" not in captured["kwargs"]


def test_search_changed_since_marks_v1_results_unfiltered(
    monkeypatch, tmp_path: Path
) -> None:
    """v1 ignores ``changed_since`` (documented) — so its results must SAY so.

    Otherwise an all-v1 search under ``--changed-since`` is byte-identical to
    an unfiltered one and the caller cannot tell (#279 review, finding 1).
    """
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    captured = {}

    def fake_search(query, **kwargs):
        captured["kwargs"] = kwargs
        return {"legacy": {"results": []}}

    monkeypatch.setattr(v1_services, "search", fake_search)

    result = facade.search(
        "q",
        configs=[type("Cfg", (), {"name": "legacy"})()],
        collections_path=str(tmp_path),
        changed_since="HEAD~1",
    )

    assert "changed_since" not in captured["kwargs"]
    assert result["legacy"]["gitFilter"] == {
        "ref": "HEAD~1",
        "applied": False,
        "reason": "v1-engine",
    }


def test_search_git_annotation_flags_mark_v1_results_unannotated(
    monkeypatch, tmp_path: Path
) -> None:
    """v1 ignores ``git_provenance``/``git_line_blame`` — so its results must SAY so.

    ``changed_since`` and ``git_rerank`` already report their skip per
    collection (#279 review, #144). Provenance and line blame are the same
    class of degrade: the rows arrive without the attribution that was asked
    for, and both surfaces said nothing at all (dogfood report M7).
    """
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    monkeypatch.setattr(
        v1_services, "search", lambda query, **kw: {"legacy": {"results": []}}
    )

    result = facade.search(
        "q",
        configs=[type("Cfg", (), {"name": "legacy"})()],
        collections_path=str(tmp_path),
        git_provenance=True,
        git_line_blame=True,
    )

    assert result["legacy"]["gitProvenance"] == {
        "applied": False,
        "reason": "v1-engine",
    }
    assert result["legacy"]["gitLineBlame"] == {
        "applied": False,
        "reason": "v1-engine",
    }


def test_search_without_git_annotation_flags_adds_no_status(
    monkeypatch, tmp_path: Path
) -> None:
    """An unrequested (or explicitly off) annotation leaves the result untouched."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    monkeypatch.setattr(
        v1_services, "search", lambda query, **kw: {"legacy": {"results": []}}
    )

    result = facade.search(
        "q",
        configs=[type("Cfg", (), {"name": "legacy"})()],
        collections_path=str(tmp_path),
        git_provenance=False,
    )

    assert "gitProvenance" not in result["legacy"]
    assert "gitLineBlame" not in result["legacy"]


def test_search_without_changed_since_adds_no_git_filter(
    monkeypatch, tmp_path: Path
) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    monkeypatch.setattr(
        v1_services, "search", lambda query, **kw: {"legacy": {"results": []}}
    )

    result = facade.search(
        "q",
        configs=[type("Cfg", (), {"name": "legacy"})()],
        collections_path=str(tmp_path),
    )

    assert "gitFilter" not in result["legacy"]


# --- explicit engine="1" confirms and routes to v1 ---------------------------


def test_status_engine_one_on_unmarked_collection_routes_to_v1(
    monkeypatch, tmp_path: Path
) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy")
    sentinel = object()
    monkeypatch.setattr(v1_services, "status", lambda *a, **kw: sentinel)

    result = facade.status(["legacy"], collections_path=str(tmp_path), engine="1")

    assert result is sentinel


# --- explicit engine="2" on a v1 collection raises mismatch ------------------


def test_clear_engine_two_on_unmarked_raises_mismatch(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")

    with pytest.raises(EngineMismatchError) as excinfo:
        facade.clear(["legacy"], collections_path=str(tmp_path), engine="2")

    message = str(excinfo.value)
    assert "legacy" in message
    assert "v1 collection" in message
    assert "--engine v1" in message
    assert "indexed index migrate legacy" in message


def test_status_engine_two_on_unmarked_raises_mismatch(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")

    with pytest.raises(EngineMismatchError):
        facade.status(["legacy"], collections_path=str(tmp_path), engine="2")


def test_inspect_engine_two_on_unmarked_raises_mismatch(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")

    with pytest.raises(EngineMismatchError):
        facade.inspect(["legacy"], collections_path=str(tmp_path), engine="2")


def test_search_blank_query_raises_before_touching_the_store(tmp_path: Path) -> None:
    """A blank query is a failed request, not a search that found nothing.

    v1 answered it with its 20 nearest neighbours and v2 died on the empty
    text's missing vector (reported as a *collection* failure) — both at exit
    0. The facade refuses it before enumerating or reading anything, so a
    caller with no collections and no valid query still gets the real reason.
    """
    import indexed.core.engine as facade
    from indexed.core.errors import EmptyQueryError

    with pytest.raises(EmptyQueryError):
        facade.search("", configs=None, collections_path=str(tmp_path / "absent"))
    with pytest.raises(EmptyQueryError):
        facade.search(
            "   \n\t", configs=None, collections_path=str(tmp_path / "absent")
        )


def test_search_engine_two_on_unmarked_raises_mismatch(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")
    cfg = facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path="")

    with pytest.raises(EngineMismatchError):
        facade.search("q", configs=[cfg], collections_path=str(tmp_path), engine="2")


def test_update_engine_two_on_unmarked_raises_mismatch(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")
    cfg = facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path="")

    with pytest.raises(EngineMismatchError):
        facade.update(
            [cfg],
            collections_path=str(tmp_path),
            manifest_factory=lambda m, p: None,
            engine="2",
        )


# --- default path (engine=None) is manifest-authoritative ---------------------


def test_status_omits_unknown_marker_but_returns_the_rest(
    monkeypatch, tmp_path: Path
) -> None:
    """issue #186: one collection with an unrecognized manifest version must
    not break status()/inspect() for every OTHER collection in the batch —
    it should be omitted (like every other unreadable-collection case in this
    module), not fail the whole call.

    The spy records what ``collection_names`` v1 actually received — a mock
    that ignores its argument (as an earlier version of this test did) cannot
    tell a real omission from a leak-through: post-review fix for issue #186,
    the ``len(groups) <= 1`` shortcut used to forward the caller's original,
    unfiltered name list straight to v1 instead of the survivor group's own
    names, so "future" reached v1 anyway despite being "omitted" upstream."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy", {"version": "1"})
    _make_collection(tmp_path, "future", {"version": "3"})
    sentinel = object()
    captured: dict = {}

    def fake_status(collection_names=None, **kw):
        captured["collection_names"] = collection_names
        return [sentinel]

    monkeypatch.setattr(v1_services, "status", fake_status)

    result = facade.status(["legacy", "future"], collections_path=str(tmp_path))

    assert result == [sentinel]
    # The proof: v1 never sees "future" — only the survivor group's own names.
    assert captured["collection_names"] == ["legacy"]


def test_status_two_collections_one_unknown_omits_only_the_bad_one(
    tmp_path: Path,
) -> None:
    """Real end-to-end repro (no mocks): a batch with one good v1 collection
    and one unknown-version collection must return status for ONLY the good
    one — the unknown one must not leak through with fabricated v1 data."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "legacy", {"version": "1"})
    _make_collection(tmp_path, "future", {"version": "3"})

    result = facade.status(["legacy", "future"], collections_path=str(tmp_path))

    assert [s.name for s in result] == ["legacy"]


def test_search_two_collections_one_unknown_surfaces_error_entry(
    tmp_path: Path,
) -> None:
    """Final-review Finding #2: search() CAN carry a per-collection error (its
    return type is a dict keyed by collection name, unlike status()/inspect()'s
    plain lists) — so an unrecognized-version collection in a batch comes back
    as an ``{"error": ...}`` entry, not a missing key. The other collection's
    real result is unaffected."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "legacy", {"version": "1"})
    _make_collection(tmp_path, "future", {"version": "3"})
    cfgs = [
        facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path=""),
        facade.SourceConfig(name="future", type="localFiles", base_url_or_path=""),
    ]

    result = facade.search("q", configs=cfgs, collections_path=str(tmp_path))

    assert "legacy" in result
    assert "future" in result
    assert set(result["future"]) == {"error"}
    assert "3" in result["future"]["error"]


def test_inspect_two_collections_one_unknown_omits_only_the_bad_one(
    tmp_path: Path,
) -> None:
    """Real end-to-end repro (no mocks): inspecting a good v1 collection plus
    an unknown-version one must return info for ONLY the good one."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "legacy", {"version": "1"})
    _make_collection(tmp_path, "future", {"version": "3"})

    result = facade.inspect(["legacy", "future"], collections_path=str(tmp_path))

    assert [info.name for info in result] == ["legacy"]


def test_status_without_engine_on_unknown_marker_is_omitted(tmp_path: Path) -> None:
    """issue #186: a solo readable ``version:"3"`` collection is omitted from
    the result (never a silent v1 fallback), leaving the collection untouched
    on disk — it no longer aborts the whole call."""
    import indexed.core.engine as facade

    coll = _make_collection(tmp_path, "future", {"version": "3"})
    before = (coll / "manifest.json").read_bytes()

    result = facade.status(["future"], collections_path=str(tmp_path))

    assert result == []
    assert (coll / "manifest.json").read_bytes() == before


def test_clear_without_engine_on_unknown_marker_raises(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.core.errors import UnknownEngineVersionError

    coll = _make_collection(tmp_path, "future", {"version": "3"})
    assert coll.is_dir()

    with pytest.raises(UnknownEngineVersionError):
        facade.clear(["future"], collections_path=str(tmp_path))

    # Fail loud, touch nothing: the collection dir is still present.
    assert coll.is_dir()


def test_search_without_engine_on_unknown_marker_surfaces_error_entry(
    tmp_path: Path,
) -> None:
    """issue #186 + final-review Finding #2: a solo readable ``version:"3"``
    collection no longer aborts the whole search, and — since search()'s dict
    return type can carry a per-collection error — it comes back as an
    ``{"error": ...}`` entry rather than vanishing with no key at all."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "future", {"version": "3"})
    cfg = facade.SourceConfig(name="future", type="localFiles", base_url_or_path="")

    result = facade.search("q", configs=[cfg], collections_path=str(tmp_path))

    assert set(result) == {"future"}
    assert set(result["future"]) == {"error"}


def test_status_without_engine_on_v1_marker_routes_to_v1(
    monkeypatch, tmp_path: Path
) -> None:
    """A default-path op on a marked ``version:"1"`` collection detects v1 and
    routes to it (one extra manifest read is acceptable)."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy", {"version": "1"})
    sentinel = object()
    monkeypatch.setattr(v1_services, "status", lambda *a, **kw: sentinel)

    result = facade.status(["legacy"], collections_path=str(tmp_path))

    assert result is sentinel


def test_status_without_engine_on_corrupt_manifest_does_not_raise(
    monkeypatch, tmp_path: Path
) -> None:
    """A default-path op on a collection with a CORRUPT manifest must NOT raise
    from the facade — detection swallows the collection-level ``ValueError`` and
    falls through to v1's own corrupt-collection handling (R6)."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "manifest.json").write_text("{ not valid json", encoding="utf-8")

    sentinel = object()
    monkeypatch.setattr(v1_services, "status", lambda *a, **kw: sentinel)

    # No exception escapes the facade; it routes to v1 (default engine).
    result = facade.status(["corrupt"], collections_path=str(tmp_path))
    assert result is sentinel


def test_collection_exists_without_engine_on_unknown_marker_does_not_raise(
    tmp_path: Path,
) -> None:
    """``collection_exists`` stays engine-agnostic: a filesystem existence probe
    that must not fail loud even on a readable unknown marker."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "future", {"version": "3"})

    # Must not raise UnknownEngineVersionError — this is a pure existence check.
    assert facade.collection_exists("future", collections_path=str(tmp_path)) is True


# --- explicit engine="1" on a v1 collection is a regression check ------------


def test_update_engine_one_on_v1_marker_routes_to_v1(
    monkeypatch, tmp_path: Path
) -> None:
    """``update --engine v1`` on a v1 collection works (no TypeError) and routes
    to v1 — the retargeted update seam must accept ``engine=``."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    _make_collection(tmp_path, "legacy", {"version": "1"})
    captured = {}
    monkeypatch.setattr(
        v1_services,
        "update",
        lambda configs, **kw: captured.update({"configs": configs, "kw": kw}),
    )
    cfg = facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path="")

    facade.update(
        [cfg],
        collections_path=str(tmp_path),
        manifest_factory=lambda m, p: None,
        engine="1",
    )

    assert captured["configs"] == [cfg]
    # engine is resolved by the facade, never forwarded into v1's signature.
    assert "engine" not in captured["kw"]


def test_update_engine_two_mismatch_message_names_both_engines_and_remedy(
    tmp_path: Path,
) -> None:
    """``update --engine v2`` on a v1 collection raises ``EngineMismatchError``
    whose message names both engines and the migrate remedy (R2 surfacing)."""
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy", {"version": "1"})
    cfg = facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path="")

    with pytest.raises(EngineMismatchError) as excinfo:
        facade.update(
            [cfg],
            collections_path=str(tmp_path),
            manifest_factory=lambda m, p: None,
            engine="2",
        )

    message = str(excinfo.value)
    assert "v1" in message and "v2" in message
    assert "indexed index migrate legacy" in message


# --- create with engine="2": v2 is now available (core-v2/2c) -----------------


def test_create_engine_two_routes_to_v2(monkeypatch, tmp_path: Path) -> None:
    """``create --engine v2`` now routes to the real v2 engine services."""
    import indexed.core.engine as facade
    import indexed.core.v2.services as v2_services

    captured: dict = {}
    monkeypatch.setattr(
        v2_services,
        "create",
        lambda configs, **kw: captured.update({"configs": configs, "kw": kw}),
    )

    facade.create(
        ["cfg"],
        engine="2",
        connector_factory=lambda c: None,
        collections_path=str(tmp_path),
    )

    assert captured["configs"] == ["cfg"]
    # engine is resolved by the facade, never forwarded into the engine signature.
    assert "engine" not in captured["kw"]


def test_create_engine_two_on_v1_marker_raises_mismatch(tmp_path: Path) -> None:
    """``create --engine v2`` against an EXISTING v1 collection must raise
    ``EngineMismatchError`` before any I/O, not silently overwrite it (#185)."""
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy", {"version": "1"})
    cfg = facade.SourceConfig(name="legacy", type="localFiles", base_url_or_path="")

    with pytest.raises(EngineMismatchError) as excinfo:
        facade.create(
            [cfg],
            engine="2",
            connector_factory=lambda c: None,
            collections_path=str(tmp_path),
        )

    message = str(excinfo.value)
    assert "v1" in message and "v2" in message
    assert "indexed index migrate legacy" in message


def test_create_without_engine_on_existing_v2_collection_routes_to_v2(
    monkeypatch, tmp_path: Path
) -> None:
    """Re-running ``create`` with no ``--engine`` against an existing v2
    collection must route to v2 (matching the on-disk manifest), not silently
    dispatch to the v1 default and replace the collection (#185)."""
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services
    import indexed.core.v2.services as v2_services

    _make_collection(tmp_path, "flip-test", {"version": "2"})
    captured: dict = {}
    monkeypatch.setattr(
        v2_services,
        "create",
        lambda configs, **kw: captured.update({"configs": configs, "kw": kw}),
    )
    monkeypatch.setattr(
        v1_services,
        "create",
        lambda *a, **kw: pytest.fail("must not route to v1"),
    )
    cfg = facade.SourceConfig(name="flip-test", type="localFiles", base_url_or_path="")

    facade.create(
        [cfg],
        connector_factory=lambda c: None,
        collections_path=str(tmp_path),
    )

    assert captured["configs"] == [cfg]


def test_v2_services_module_import_is_llama_index_lazy() -> None:
    """Resolving the v2 engine services module (what ``_engine_impl('2')`` does)
    must NOT import llama-index at module top, keeping CLI startup <1s."""
    import subprocess
    import sys

    code = (
        "import indexed.core.v2.services\n"
        "import sys\n"
        "bad = sorted(m for m in sys.modules if m.startswith('llama_index'))\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# --- routing edge cases ------------------------------------------------------


def test_invalid_engine_selector_raises_configuration_error(tmp_path: Path) -> None:
    import indexed.core.engine as facade
    from indexed.config.errors import ConfigurationError

    with pytest.raises(ConfigurationError):
        facade.clear(["x"], collections_path=str(tmp_path), engine="3")


def test_update_without_engine_routes_to_v1(monkeypatch, tmp_path: Path) -> None:
    import indexed.core.engine as facade
    import indexed.core.v1.engine.services as v1_services

    captured = {}
    monkeypatch.setattr(
        v1_services,
        "update",
        lambda configs, **kw: captured.update({"configs": configs, "kw": kw}),
    )
    cfg = facade.SourceConfig(name="c", type="localFiles", base_url_or_path="")

    facade.update(
        [cfg], collections_path=str(tmp_path), manifest_factory=lambda m, p: None
    )

    assert captured["configs"] == [cfg]
    assert "engine" not in captured["kw"]


def test_search_all_collections_engine_two_enumerates_and_mismatches(
    tmp_path: Path,
) -> None:
    """search(configs=None) with an explicit engine enumerates on-disk
    collections and raises on the v1 collection it finds."""
    import indexed.core.engine as facade
    from indexed.core.errors import EngineMismatchError

    _make_collection(tmp_path, "legacy")

    with pytest.raises(EngineMismatchError):
        facade.search("q", configs=None, collections_path=str(tmp_path), engine="2")


def test_clear_engine_two_on_missing_collection_routes_to_v2(
    tmp_path: Path,
) -> None:
    """An explicit engine on a non-existent collection skips detection (nothing
    to conflict with) and routes to v2, whose clear is a safe no-op."""
    import indexed.core.engine as facade

    # Must not raise: v2 clear of a non-existent dir is a no-op.
    facade.clear(["ghost"], collections_path=str(tmp_path), engine="2")
    assert not (tmp_path / "ghost").exists()


def test_internal_tmp_dirs_excluded_from_enumeration(tmp_path: Path) -> None:
    """Build-aside/trash dirs are skipped when enumerating for an explicit
    engine, so they don't spuriously trigger a mismatch and route cleanly to
    v2 (which discovers no real collection and returns an empty result set)."""
    import indexed.core.engine as facade

    _make_collection(tmp_path, "col.tmp-1234")
    _make_collection(tmp_path, "col.trash-99")

    result = facade.search(
        "q", configs=None, collections_path=str(tmp_path), engine="2"
    )
    assert result == {}


# --- v2 git-signal re-rank options (#144) -------------------------------------


def test_git_rerank_options_off_returns_none_without_reading_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``None``/``False`` mean off: no options object and no config access."""
    import indexed.config
    import indexed.core.engine as facade

    def _must_not_read():  # noqa: ANN202
        raise AssertionError("the config must not be read when the re-rank is off")

    monkeypatch.setattr(indexed.config, "get_config", _must_not_read)

    assert facade._git_rerank_options(None) is None
    assert facade._git_rerank_options(False) is None


def test_git_rerank_options_carry_the_configured_search_weights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The only path from ``[core.v1.search]`` to the scorer must forward every
    weight — a renamed key would otherwise silently fall back to defaults."""
    import indexed.config
    import indexed.core.engine as facade
    from indexed.core.v1.config_models import CoreV1SearchConfig

    search_cfg = CoreV1SearchConfig(
        git_rerank_recency_weight=0.3,
        git_rerank_churn_weight=0.2,
        git_rerank_author="Lennard",
        git_rerank_author_weight=0.4,
    )

    class _Config:
        def bind(self):  # noqa: ANN202
            return self

        def get(self, _model):  # noqa: ANN001, ANN202
            return search_cfg

    monkeypatch.setattr(indexed.config, "get_config", lambda: _Config())

    opts = facade._git_rerank_options(True)

    assert opts is not None
    assert opts.recency_weight == pytest.approx(0.3)
    assert opts.churn_weight == pytest.approx(0.2)
    assert opts.author == "Lennard"
    assert opts.author_weight == pytest.approx(0.4)


def test_git_rerank_options_fall_back_to_defaults_when_config_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unreadable config degrades to the documented defaults, not to an error."""
    import indexed.config
    import indexed.core.engine as facade
    from indexed.core.v2.retrieval import GitRerankOptions

    def _boom():  # noqa: ANN202
        raise RuntimeError("config exploded")

    monkeypatch.setattr(indexed.config, "get_config", _boom)

    assert facade._git_rerank_options(True) == GitRerankOptions()
