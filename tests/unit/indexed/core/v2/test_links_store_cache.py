"""The parsed graph is reused until its files change."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from indexed.core.v2 import links_store
from indexed.core.v2.links_store import LinksStore, write_links
from tests.unit.indexed.core.trail_fixtures import issue, item


@pytest.fixture
def loads(monkeypatch) -> list[Path]:
    seen: list[Path] = []
    real = links_store._load

    def load(path: Path):
        seen.append(path)
        return real(path)

    monkeypatch.setattr(links_store, "_load", load)
    return seen


def test_unchanged_files_are_parsed_once(tmp_path: Path, loads):
    write_links(tmp_path, None, [issue(1)], [], created=True)

    with ThreadPoolExecutor(8) as pool:
        stores = list(pool.map(lambda _: LinksStore.open(tmp_path), range(32)))
    after = LinksStore.open(tmp_path)

    assert after is LinksStore.open(tmp_path)
    assert all(store.node(item(1)) for store in stores)
    assert len(loads) < 32


def test_a_rewrite_is_read_again(tmp_path: Path, loads):
    write_links(tmp_path, None, [issue(1)], [], created=True)
    assert LinksStore.open(tmp_path).node(item(2)) is None

    write_links(tmp_path, tmp_path, [issue(2)], [], created=False)

    assert LinksStore.open(tmp_path).node(item(2)) is not None


def test_the_cache_is_bounded(tmp_path: Path):
    for number in range(links_store._CACHE_SIZE + 3):
        storage = tmp_path / str(number)
        write_links(storage, None, [issue(number + 1)], [], created=True)
        LinksStore.open(storage)

    assert len(links_store._cache) == links_store._CACHE_SIZE


def test_damage_is_not_remembered(tmp_path: Path, monkeypatch):
    write_links(tmp_path, None, [issue(1)], [], created=True)
    links_store._cache.clear()
    with monkeypatch.context() as broken:
        broken.setattr(links_store, "_load", lambda path: {}[path])
        assert not LinksStore.open(tmp_path).complete

    assert LinksStore.open(tmp_path).complete
