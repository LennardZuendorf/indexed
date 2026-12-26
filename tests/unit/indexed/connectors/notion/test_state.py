import copy

import httpx
import pytest
from loguru import logger

from indexed.config import ConfigurationError
from indexed.connectors.notion.notion_document_reader import (
    NotionAPIError,
    NotionDocumentReader,
)
from indexed.connectors.notion.notion_state import (
    NotionState,
    PageRecord,
    digest,
    page_token,
)
from indexed.core.v2.sync import plan_sync
from indexed.protocols import Listing

from .fake_notion import FakeNotion

_LATER = "2026-06-01T00:00:00+00:00"
_FILTER = {"property": "Status", "status": {"does_not_equal": "Draft"}}


@pytest.fixture
def fake() -> FakeNotion:
    return FakeNotion()


def take(fake, known=None, **options):
    reader = NotionDocumentReader("secret-token", transport=fake.transport, **options)
    return reader.take_inventory(known)


def state_of(inventory, synced_at=_LATER) -> NotionState:
    """The state a run that fetched every page would have written."""
    records = {}
    for id, page in inventory.pages.items():
        shown, above = {}, inventory.parents.get(id)
        while above and above not in shown:
            shown[above] = inventory.titles.get(above, "")
            above = inventory.parents.get(above)
        records[id] = PageRecord(
            id,
            page["last_edited_time"],
            inventory.parents.get(id),
            [],
            shown,
            inventory.ancestors[id],
        )
    return NotionState(synced_at, "ws", records)


def diff(inventory, state) -> tuple[list[str], list[str]]:
    """``(fetch, delete candidates)`` as the engine plans them from tokens."""
    items = {}
    for id in inventory.pages:
        record = state.pages.get(id)
        shown = record.shown_titles if record else {}
        items[id] = page_token(inventory, id, shown, state.synced_at)
    stored = {
        id: digest(r.last_edited_time, r.ancestors, r.shown_titles)
        for id, r in state.pages.items()
    }
    listing = Listing(items, {}, unsure=frozenset(inventory.unsure))
    plan = plan_sync(listing, stored, set(state.pages))
    return plan.fetch, plan.candidates


@pytest.fixture
def warnings():
    found: list[str] = []
    handle = logger.add(found.append, level="WARNING", format="{message}")
    yield found
    logger.remove(handle)


def status(name: str) -> dict:
    return {"Status": {"id": "st", "type": "status", "status": {"name": name}}}


def add_rows(fake, *statuses, parent=None):
    database, source = fake.add_database("Tasks", parent=parent)
    rows = [
        fake.add_page(f"row{i}", parent=source, properties=status(name))
        for i, name in enumerate(statuses)
    ]
    return database, source, rows


def queried(fake) -> list[str]:
    return [r.url.path for r in fake.requests if r.url.path.endswith("/query")]


def test_no_selection_takes_everything(fake):
    page = fake.add_page("a")
    child = fake.add_page("b", parent=page)
    database, _, rows = add_rows(fake, "Done", parent=page)

    inventory = take(fake)

    assert set(inventory.pages) == {page, child, *rows}
    assert inventory.parents[rows[0]] == database
    assert inventory.parents[database] == page
    assert inventory.titles[database] == "Tasks"
    assert inventory.titles[rows[0]] == "row0"
    assert inventory.unsure == set()


def test_pages_and_databases_are_a_union(fake):
    tree = fake.add_page("tree")
    child = fake.add_page("child", parent=tree)
    fake.add_page("other")
    database, _, rows = add_rows(fake, "Done", "Done")

    inventory = take(fake, pages=[tree], databases=[database])

    assert set(inventory.pages) == {tree, child, *rows}


def test_exclude_wins_at_any_depth(fake):
    tree = fake.add_page("tree")
    middle = fake.add_page("middle", parent=tree)
    leaf = fake.add_page("leaf", parent=middle)
    fake.add_page("deeper", parent=leaf)
    database, source, _ = add_rows(fake, "Done", parent=tree)

    inventory = take(fake, pages=[tree, leaf], exclude=[middle, database])

    assert set(inventory.pages) == {tree}
    assert set(take(fake, exclude=[source, middle]).pages) == {tree}


def test_filter_drops_rows_and_their_subpages(fake):
    database, _, (done, draft) = add_rows(fake, "Done", "Draft")
    kept = fake.add_page("kept", parent=done)
    sub = fake.add_page("sub", parent=draft)
    fake.add_page("subsub", parent=sub)

    inventory = take(fake, database_filters={database: _FILTER})

    assert set(inventory.pages) == {done, kept}


def test_filtered_row_found_by_search_stays_out(fake):
    database, source, (done, draft) = add_rows(fake, "Done", "Draft")

    inventory = take(fake, databases=[database], database_filters={source: _FILTER})

    assert set(inventory.pages) == {done}
    assert draft not in inventory.unsure


def test_row_that_stops_matching_is_deleted(fake):
    database, _, (first, second) = add_rows(fake, "Done", "Done")
    options = {"database_filters": {database: _FILTER}}
    state = state_of(take(fake, **options))

    fake.edit(second, properties=status("Draft"))

    assert diff(take(fake, state, **options), state) == ([], [second])


def test_filter_outside_scope_is_an_error(fake):
    tree = fake.add_page("tree")
    database, _, _ = add_rows(fake, "Done")

    with pytest.raises(ConfigurationError, match=database):
        take(fake, pages=[tree], database_filters={database: _FILTER})
    with pytest.raises(ConfigurationError, match=database):
        take(fake, exclude=[database], database_filters={database: _FILTER})
    with pytest.raises(ConfigurationError, match=tree):
        take(fake, database_filters={tree: _FILTER})


@pytest.mark.parametrize("option", ["pages", "databases"])
@pytest.mark.parametrize("lose", ["unshare", "trash"])
def test_missing_listed_id_aborts_and_names_it(fake, option, lose):
    fake.add_page("other")
    gone = fake.add_page("gone")
    getattr(fake, lose)(gone)

    with pytest.raises(ConfigurationError, match=gone):
        take(fake, **{option: [gone]})


def test_listed_id_of_the_wrong_kind_is_still_found(fake):
    database, _, rows = add_rows(fake, "Done")
    fake.fail(f"pages/{database}", 400, "validation_error")

    assert set(take(fake, pages=[database]).pages) == set(rows)


def test_incomplete_query_deletes_nothing(fake):
    database, _, (first, second, third) = add_rows(fake, "Done", "Done", "Done")
    sub = fake.add_page("sub", parent=third)
    options = {"database_filters": {database: _FILTER}}
    state = state_of(take(fake, **options))

    fake.query_limit = 1
    inventory = take(fake, state, **options)

    assert set(inventory.pages) == {first}
    assert inventory.unsure == {second, third, sub}
    assert diff(inventory, state) == ([], [])


def test_exclude_still_deletes_during_an_incomplete_query(fake):
    database, _, (first, second) = add_rows(fake, "Done", "Done")
    options = {"database_filters": {database: _FILTER}}
    state = state_of(take(fake, **options))

    fake.query_limit = 1
    inventory = take(fake, state, exclude=[second], **options)

    assert diff(inventory, state) == ([], [second])


def test_rows_come_from_data_sources(fake):
    database, source, rows = add_rows(fake, "Done")
    second = fake._add("data_source", fake._new_id(), database, title=[])
    fake.objects[database]["data_sources"].append({"id": second, "name": "two"})
    more = fake.add_page("more", parent=second)
    for id in [*rows, more, second]:
        fake.hide_from_search(id)

    assert set(take(fake, databases=[database]).pages) == {*rows, more}
    assert set(take(fake, databases=[source]).pages) == set(rows)
    assert set(take(fake).pages) == {*rows, more}


def test_out_of_scope_data_sources_are_not_queried(fake):
    tree = fake.add_page("tree")
    add_rows(fake, "Done")

    take(fake, pages=[tree])

    assert queried(fake) == []


def test_page_hidden_from_search_is_kept(fake):
    page = fake.add_page("a")
    hidden = fake.add_page("hidden", parent=page)
    state = state_of(take(fake))
    fake.hide_from_search(hidden)

    inventory = take(fake, state)

    assert set(inventory.pages) == {page, hidden}
    assert diff(inventory, state) == ([], [])


def test_child_pages_in_state_are_found(fake):
    page = fake.add_page("a")
    database, _, rows = add_rows(fake, "Done", parent=page)
    child = fake.add_page("child", parent=page)
    gone = fake.add_page("gone", parent=page)
    for id in [child, gone, *rows, fake.objects[database]["data_sources"][0]["id"]]:
        fake.hide_from_search(id)
    fake.unshare(gone)
    record = PageRecord(page, "x", None, [child, gone, database], {}, [])

    inventory = take(fake, NotionState(_LATER, "ws", {page: record}))

    assert set(inventory.pages) == {page, child, *rows}


def test_trashed_and_unshared_are_deleted(fake):
    stays, trashed, unshared = [fake.add_page(t) for t in "abc"]
    state = state_of(take(fake))
    fake.trash(trashed)
    fake.unshare(unshared)

    inventory = take(fake, state)

    assert diff(inventory, state) == ([], [trashed, unshared])


@pytest.mark.parametrize("path", ["search", "query", "pages/{}"])
def test_forbidden_aborts(fake, path):
    page = fake.add_page("a")
    add_rows(fake, "Done")
    state = state_of(take(fake))
    fake.hide_from_search(page)
    fake.fail(path.format(page), 403, "restricted_resource")

    with pytest.raises(NotionAPIError):
        take(fake, state)


def test_all_gone_lists_nothing_and_leaves_it_to_the_guard(fake):
    """The engine refuses an empty listing, and ``--allow-deletions`` lifts that."""
    pages = [fake.add_page(t) for t in "ab"]
    state = state_of(take(fake))
    for page in pages:
        fake.unshare(page)

    assert diff(take(fake, state), state) == ([], pages)


def test_every_row_filtered_out_is_not_gone(fake):
    database, _, (row,) = add_rows(fake, "Done")
    options = {"database_filters": {database: _FILTER}}
    state = state_of(take(fake, **options))
    fake.edit(row, properties=status("Draft"))

    assert diff(take(fake, state, **options), state) == ([], [row])


def test_duplicate_listing_is_one_page(fake):
    tree = fake.add_page("tree")
    child = fake.add_page("child", parent=tree)

    inventory = take(fake, pages=[tree, tree, child], databases=[tree])

    assert set(inventory.pages) == {tree, child}


def test_block_parents_are_walked(fake):
    tree = fake.add_page("tree")
    outer = fake._add("block", fake._new_id(), tree)
    inner = fake._add("block", fake._new_id(), outer)
    nested = fake.add_page("nested", parent=inner)

    inventory = take(fake, pages=[tree])

    assert set(inventory.pages) == {tree, nested}
    assert inventory.parents[nested] == tree


def test_unreadable_parent_block_keeps_stored_parent(fake):
    tree = fake.add_page("tree")
    block = fake._add("block", fake._new_id(), tree)
    nested = fake.add_page("nested", parent=block)
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(block)

    inventory = take(fake, state, pages=[tree])

    assert inventory.parents[nested] == tree
    assert diff(inventory, state) == ([], [])
    assert set(take(fake, pages=[tree]).pages) == {tree}


def test_unchanged_is_not_changed(fake):
    page = fake.add_page("a")
    child = fake.add_page("b", parent=page)
    state = state_of(take(fake))

    assert diff(take(fake, state), state) == ([], [])

    fake.edit(child, markdown="new")
    new = fake.add_page("c")
    assert diff(take(fake, state), state) == ([child, new], [])


def test_edit_within_two_minutes_of_sync_is_changed(fake):
    page = fake.add_page("a")
    edited = fake.objects[page]["last_edited_time"]  # 00:10

    near = state_of(take(fake), synced_at="2026-01-01T00:12:00+00:00")
    far = state_of(take(fake), synced_at="2026-01-01T00:12:01+00:00")

    assert edited == "2026-01-01T00:10:00.000Z"
    assert diff(take(fake, near), near) == ([page], [])
    assert diff(take(fake, far), far) == ([], [])


def test_renamed_parent_changes_children(fake):
    parent = fake.add_page("a")
    child = fake.add_page("b", parent=parent)
    leaf = fake.add_page("c", parent=child)
    state = state_of(take(fake))

    fake.edit(parent, title="renamed")

    assert diff(take(fake, state), state) == ([parent, child, leaf], [])


def test_renamed_relation_target_outside_scope_changes_the_page(fake):
    tree = fake.add_page("tree")
    target = fake.add_page("target")
    state = state_of(take(fake, pages=[tree]))
    state.pages[tree].shown_titles[target] = "target"
    fake.hide_from_search(target)

    assert diff(take(fake, state, pages=[tree]), state) == ([], [])

    fake.edit(target, title="renamed")
    assert diff(take(fake, state, pages=[tree]), state) == ([tree], [])


def test_moved_ancestor_changes_descendants(fake):
    old, new = fake.add_page("old"), fake.add_page("new")
    middle = fake.add_page("middle", parent=old)
    leaf = fake.add_page("leaf", parent=middle)
    state = state_of(take(fake))

    fake.objects[middle]["parent"] = {"type": "page_id", "page_id": new}

    assert diff(take(fake, state), state) == ([middle, leaf], [])


def test_page_moved_up_to_an_ancestor_refetches_its_subtree(fake):
    a = fake.add_page("a")
    b = fake.add_page("b", parent=a)
    c = fake.add_page("c", parent=b)
    d = fake.add_page("d", parent=c)
    state = state_of(take(fake))

    fake.objects[c]["parent"] = {"type": "page_id", "page_id": a}

    assert diff(take(fake, state), state) == ([c, d], [])


def test_state_round_trips(fake, tmp_path):
    page = fake.add_page("a")
    fake.add_page("b", parent=page)
    state = state_of(take(fake))

    state.save(tmp_path)
    state.save(tmp_path)

    assert NotionState.load(tmp_path) == state
    assert [p.name for p in tmp_path.iterdir()] == ["notion_state.json"]


@pytest.mark.parametrize("content", [None, "{", '{"pages": {}}'])
def test_missing_state_is_an_error(tmp_path, content):
    if content is not None:
        (tmp_path / "notion_state.json").write_text(content)

    with pytest.raises(ConfigurationError, match="index create"):
        NotionState.load(tmp_path)


def test_stored_parent_is_read_when_nothing_else_names_it(fake):
    tree = fake.add_page("tree")
    middle = fake.add_page("middle", parent=tree)
    block = fake._add("block", fake._new_id(), middle)
    nested = fake.add_page("nested", parent=block)
    shown = {middle: "middle", tree: "tree"}
    record = PageRecord(nested, "x", middle, [], shown, [middle, tree])
    fake.unshare(block)
    fake.hide_from_search(middle)

    inventory = take(fake, NotionState(_LATER, "ws", {nested: record}), pages=[tree])

    assert set(inventory.pages) == {tree, nested}
    assert inventory.titles[middle] == "middle"


def updates(fake, state, times=2, **options):
    """Run ``times`` updates, saving as the connector would; return the deletions."""
    deleted = []
    for _ in range(times):
        inventory = take(fake, state, **options)
        deleted.append(diff(inventory, state)[1])
        kept = {i: state.pages[i] for i in inventory.unsure if i in state.pages}
        state = state_of(inventory)
        state.pages.update(kept)
    return deleted, inventory


def test_row_under_an_unreadable_block_stays_in_scope(fake):
    tree = fake.add_page("tree")
    block = fake._add("block", fake._new_id(), tree)
    _, _, (row,) = add_rows(fake, "Done", parent=block)
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(block)

    deleted, inventory = updates(fake, state, pages=[tree])

    assert deleted == [[], []]
    assert set(inventory.pages) == {tree, row}


@pytest.mark.parametrize("source_too", [False, True])
def test_row_of_an_unshared_database_stays_in_scope(fake, source_too):
    tree = fake.add_page("tree")
    database, source, (row,) = add_rows(fake, "Done", parent=tree)
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(database)
    if source_too:
        fake.unshare(source)

    deleted, inventory = updates(fake, state, pages=[tree])

    assert deleted == [[], []]
    assert set(inventory.pages) == {tree, row}
    assert inventory.ancestors[row] == [source, database, tree]


def test_child_of_an_unshared_page_stays_on_the_second_update(fake):
    tree = fake.add_page("tree")
    middle = fake.add_page("middle", parent=tree)
    child = fake.add_page("child", parent=middle)
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(middle)

    deleted, inventory = updates(fake, state, pages=[tree])

    assert deleted == [[middle], []]
    assert set(inventory.pages) == {tree, child}


def test_exclude_applies_to_the_stored_ancestors(fake):
    tree = fake.add_page("tree")
    middle = fake.add_page("middle", parent=tree)
    child = fake.add_page("child", parent=middle)
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(middle)

    inventory = take(fake, state, pages=[tree], exclude=[tree])

    assert child in diff(inventory, state)[1]


def test_move_under_something_unreadable_is_not_deleted(fake):
    tree = fake.add_page("tree")
    child = fake.add_page("child", parent=tree)
    hidden = fake.add_page("hidden")
    state = state_of(take(fake, pages=[tree]))
    fake.objects[child]["parent"] = {"type": "page_id", "page_id": hidden}
    fake.unshare(hidden)

    deleted, inventory = updates(fake, state, pages=[tree])

    assert deleted == [[], []]
    assert inventory.unsure == {child}


def stale_search(fake, *changed):
    """Answer the next search with these out-of-date objects in place."""
    old = {obj["id"]: obj for obj in changed}
    found = [
        old.get(id, obj)
        for id, obj in fake.objects.items()
        if obj["object"] in ("page", "data_source")
    ]
    body = {"results": found, "has_more": False, "next_cursor": None}
    fake.fail("search", exc=httpx.Response(200, json=body))


def test_stale_trash_flag_in_search_is_checked(fake):
    tree = fake.add_page("tree")
    child = fake.add_page("child", parent=tree)
    state = state_of(take(fake))
    stale_search(fake, {**fake.objects[tree], "in_trash": True})

    inventory = take(fake, state)

    assert diff(inventory, state) == ([], [])
    assert set(inventory.pages) == {tree, child}


@pytest.mark.parametrize("moved", ["row", "parent"])
def test_stale_parent_in_search_is_checked(fake, moved):
    tree = fake.add_page("tree")
    database, _, (row,) = add_rows(fake, "Done", parent=tree)
    mover = row if moved == "row" else fake.add_page("mover")
    if moved == "parent":
        fake.objects[mover]["parent"] = fake.objects[row]["parent"]
        child = fake.add_page("child", parent=mover)
    options = {"database_filters": {database: _FILTER}}
    if moved == "parent":
        fake.objects[mover]["properties"].update(status("Done"))
    before = copy.deepcopy(fake.objects[mover])
    state = state_of(take(fake, **options))
    fake.objects[mover]["parent"] = {"type": "page_id", "page_id": tree}
    fake.edit(mover, properties=status("Draft"))
    stale_search(fake, before)

    inventory = take(fake, state, **options)

    assert diff(inventory, state)[1] == []
    assert mover in inventory.pages
    assert moved == "row" or child in inventory.pages


def test_exclude_alone_indexes_new_pages_of_a_shared_subtree(fake):
    parent = fake.add_page("parent")
    top = fake.add_page("top", parent=parent)
    private = fake.add_page("private", parent=top)
    fake.unshare(parent)
    state = state_of(take(fake, exclude=[private]))
    child = fake.add_page("child", parent=top)
    fake.add_page("secret", parent=private)

    inventory = take(fake, state, exclude=[private])

    assert set(inventory.pages) == {top, child}
    assert diff(inventory, state) == ([child], [])
    assert take(fake, state, exclude=[parent]).pages == {}


def test_listed_page_under_an_unshared_parent_is_indexed_with_exclude(fake):
    parent = fake.add_page("parent")
    root = fake.add_page("root", parent=parent)
    child = fake.add_page("child", parent=root)
    other = fake.add_page("other")
    fake.unshare(parent)

    inventory = take(fake, pages=[root], exclude=[other])

    assert set(inventory.pages) == {root, child}


def test_trashed_data_source_takes_its_rows(fake):
    database, _, (first,) = add_rows(fake, "Done")
    second = fake._add("data_source", fake._new_id(), database, title=[])
    fake.objects[database]["data_sources"].append({"id": second, "name": "two"})
    row = fake.add_page("late", parent=second, properties=status("Done"))
    options = {"database_filters": {database: _FILTER}}
    state = state_of(take(fake, **options))
    fake.trash(second)
    stale_search(fake)  # lists it as trashed, so it is never queried

    inventory = take(fake, state, **options)

    assert set(inventory.pages) == {first}
    assert inventory.unsure == set()
    assert diff(inventory, state) == ([], [row])


@pytest.mark.parametrize("child", ["new", "moved in"])
def test_break_above_another_known_page_uses_its_ancestors(fake, child):
    tree = fake.add_page("tree")
    block = fake._add("block", fake._new_id(), tree)
    middle = fake.add_page("middle", parent=block)
    mover = fake.add_page("mover", parent=tree) if child == "moved in" else None
    state = state_of(take(fake, pages=[tree]))
    fake.unshare(block)
    if mover:
        fake.objects[mover]["parent"] = {"type": "page_id", "page_id": middle}
    else:
        mover = fake.add_page("new", parent=middle)

    inventory = take(fake, state, pages=[tree])

    assert set(inventory.pages) == {tree, middle, mover}
    assert inventory.unsure == set()
    assert inventory.ancestors[mover] == [middle, tree]
    assert diff(inventory, state) == ([mover], [])


def test_empty_filter_is_allowed(fake):
    database, _, rows = add_rows(fake, "Done", "Draft")

    assert set(take(fake, database_filters={database: {}}).pages) == set(rows)


@pytest.mark.parametrize("gone", ["page", "database", "data source"])
def test_trashed_ancestor_takes_its_descendants(fake, gone):
    tree = fake.add_page("tree")
    middle = fake.add_page("middle", parent=tree)
    database, source, (row,) = add_rows(fake, "Done", parent=middle)
    sub = fake.add_page("sub", parent=row)
    state = state_of(take(fake))
    trashed = {"page": middle, "database": database, "data source": source}[gone]
    fake.trash(trashed)  # the descendants still say in_trash false
    for id in [row, sub, source]:
        fake.hide_from_search(id)

    inventory = take(fake, state)

    lost = [middle, row, sub] if gone == "page" else [row, sub]
    assert sorted(diff(inventory, state)[1]) == sorted(lost)
    assert inventory.unsure == set()
    assert not set(take(fake).pages) & set(lost)


@pytest.mark.parametrize("option", ["pages", "databases"])
def test_listed_id_under_a_trashed_page_aborts(fake, option):
    parent = fake.add_page("parent")
    database, _, (row,) = add_rows(fake, "Done", parent=parent)
    listed = row if option == "pages" else database
    fake.trash(parent)

    with pytest.raises(ConfigurationError, match=listed):
        take(fake, **{option: [listed]})


@pytest.mark.parametrize("flag", ["archived", "is_archived"])
@pytest.mark.parametrize("filtered", [False, True])
def test_archived_rows_and_pages_are_out_of_scope(fake, flag, filtered):
    database, _, (first, second) = add_rows(fake, "Done", "Done")
    page = fake.add_page("page")
    child = fake.add_page("child", parent=page)
    options = {"database_filters": {database: _FILTER}} if filtered else {}
    state = state_of(take(fake, **options))
    fake.archive(second, flag)
    fake.archive(page, flag)

    assert set(take(fake, **options).pages) == {first}
    inventory = take(fake, state, **options)
    assert sorted(diff(inventory, state)[1]) == sorted([second, page, child])
    with pytest.raises(ConfigurationError, match=page):
        take(fake, pages=[page])


def lose(fake, source, served_by) -> None:
    """``source`` is still named, by search or its database, but its query is gone."""
    if served_by == "database":
        fake.hide_from_search(source)
        fake.unshare(source)
    fake.fail(f"data_sources/{source}/query", 404, "object_not_found", times=99)


@pytest.mark.parametrize("served_by", ["search", "database"])
def test_unreadable_data_source_is_skipped_on_create(fake, warnings, served_by):
    other = fake.add_page("other")
    database, source, _ = add_rows(fake, "Done")
    lose(fake, source, served_by)
    # Only a listed database names a source that neither search nor a GET gives.
    listed = {"pages": [other], "databases": [database]}

    inventory = take(fake, **(listed if served_by == "database" else {}))

    assert other in inventory.pages
    assert any(source in line for line in warnings)


@pytest.mark.parametrize("served_by", ["search", "database"])
@pytest.mark.parametrize("filtered", [False, True])
def test_unreadable_data_source_deletes_only_what_is_gone(fake, served_by, filtered):
    database, source, (kept, gone) = add_rows(fake, "Done", "Done")
    options = {"database_filters": {database: _FILTER}} if filtered else {}
    state = state_of(take(fake, **options))
    lose(fake, source, served_by)
    fake.hide_from_search(kept)
    fake.unshare(gone)

    inventory = take(fake, state, **options)

    assert diff(inventory, state)[1] == [gone]
    assert kept in inventory.pages or kept in inventory.unsure


def test_unreadable_filtered_data_source_keeps_rows_on_doubt(fake):
    database, source, (row,) = add_rows(fake, "Done")
    options = {"database_filters": {source: _FILTER}}
    state = state_of(take(fake, **options))
    lose(fake, source, "search")

    inventory = take(fake, state, **options)

    assert inventory.unsure == {row}
    assert diff(inventory, state) == ([], [])


@pytest.mark.parametrize("update", [False, True])
def test_listed_data_source_with_an_unreadable_query_aborts(fake, update):
    _, source, _ = add_rows(fake, "Done")
    state = state_of(take(fake)) if update else None
    lose(fake, source, "search")

    with pytest.raises(ConfigurationError, match=source):
        take(fake, state, databases=[source])


def test_other_query_404_codes_still_abort(fake):
    _, source, _ = add_rows(fake, "Done")
    fake.fail(f"data_sources/{source}/query", 404, "invalid_request_url")

    with pytest.raises(NotionAPIError):
        take(fake)


def _lost_exclude(fake, how) -> str:
    if how == "missing":
        return "99999999-9999-9999-9999-999999999999"
    id = fake.add_page("private")
    getattr(fake, how)(id)
    return id


@pytest.mark.parametrize("how", ["missing", "trash", "unshare"])
def test_unreadable_exclude_id_aborts_a_create(fake, how):
    fake.add_page("a")
    id = _lost_exclude(fake, how)

    with pytest.raises(ConfigurationError, match=id):
        take(fake, exclude=[id])


@pytest.mark.parametrize("how", ["missing", "trash", "unshare"])
def test_unreadable_exclude_id_warns_on_update(fake, warnings, how):
    page = fake.add_page("a")
    state = state_of(take(fake))
    id = _lost_exclude(fake, how)

    assert set(take(fake, state, exclude=[id]).pages) == {page}
    assert any(id in line for line in warnings)


def test_unreadable_exclude_id_warns_on_update_of_an_empty_collection(fake):
    state = state_of(take(fake))

    assert take(fake, state, exclude=[_lost_exclude(fake, "missing")]).pages == {}
