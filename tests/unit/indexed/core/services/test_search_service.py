"""Tests for search service."""

from unittest.mock import Mock, patch

import pytest

from indexed.config.errors import StorageError
from indexed.core.v1.engine.services.search_service import SearchService, search
from indexed.core.v1.engine.services.models import SourceConfig


class TestSearchService:
    """Test SearchService class."""

    def test_init(self):
        """Test initialization."""
        service = SearchService()

        assert service._persister is not None
        assert service._searcher_cache == {}

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_get_searcher_creates_new(self, mock_factory):
        """Test _get_searcher creates new searcher when not cached."""
        mock_searcher = Mock()
        mock_factory.return_value = mock_searcher

        service = SearchService()

        searcher = service._get_searcher(
            collection_name="test-collection", index_name="test-indexer"
        )

        assert searcher == mock_searcher
        mock_factory.assert_called_once()
        # Verify the key arguments (collections_path may vary based on config)
        call_kwargs = mock_factory.call_args.kwargs
        assert call_kwargs["collection_name"] == "test-collection"
        assert call_kwargs["index_name"] == "test-indexer"

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_get_searcher_uses_cache(self, mock_factory):
        """Test _get_searcher uses cached searcher."""
        mock_searcher = Mock()
        mock_factory.return_value = mock_searcher

        service = SearchService()

        # First call creates
        searcher1 = service._get_searcher(
            collection_name="test-collection", index_name="test-indexer"
        )

        # Second call uses cache
        searcher2 = service._get_searcher(
            collection_name="test-collection", index_name="test-indexer"
        )

        assert searcher1 == searcher2
        mock_factory.assert_called_once()  # Only called once
        assert len(service._searcher_cache) == 1  # One cached instance

    def test_discover_collections(self):
        """Test _discover_collections when collections exist."""
        service = SearchService()

        # Mock persister methods - read_folder_files returns file paths
        service._persister.read_folder_files = Mock(
            return_value=[
                "collection1/manifest.json",
                "collection1/data.json",
                "collection2/manifest.json",
                "collection2/data.json",
                "not-a-collection/data.json",
            ]
        )

        # Mock is_path_exists to return True for manifests
        def mock_is_path_exists(path):
            return path in ["collection1/manifest.json", "collection2/manifest.json"]

        service._persister.is_path_exists = Mock(side_effect=mock_is_path_exists)

        result = service._discover_collections()

        assert sorted(result) == ["collection1", "collection2"]

    def test_discover_collections_none_exist(self):
        """Test _discover_collections when no collections exist."""
        service = SearchService()
        service._persister.read_folder_files = Mock(return_value=[])

        result = service._discover_collections()

        assert result == []

    def test_get_default_indexer(self):
        """Test _get_default_indexer constructs correct name."""
        service = SearchService()

        # Read manifest content
        def mock_read_json(path):
            if path.endswith("manifest.json"):
                return {
                    "indexer": "FAISS_IndexFlatL2",
                    "embeddings": "all-MiniLM-L6-v2",
                }
            return {}

        service._persister.read_json = Mock(side_effect=mock_read_json)

        result = service._get_default_indexer("test-collection")

        assert result == "indexer_FAISS_IndexFlatL2__embeddings_all-MiniLM-L6-v2"

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_search_with_configs(self, mock_factory):
        """Test search with explicit configs."""
        mock_searcher = Mock()
        mock_searcher.search.return_value = {"hits": []}
        mock_factory.return_value = mock_searcher

        service = SearchService()
        configs = [
            SourceConfig(
                name="test-collection",
                type="localFiles",
                base_url_or_path="./docs",
                indexer="test-indexer",
            )
        ]

        result = service.search(
            query="test query",
            configs=configs,
            max_chunks=10,
            max_docs=5,
            include_full_text=True,
            include_all_chunks=True,
            include_matched_chunks=True,
        )

        assert "test-collection" in result
        assert result["test-collection"] == {"hits": []}

        # Verify searcher creation (collections_path may vary based on config)
        mock_factory.assert_called_once()
        call_kwargs = mock_factory.call_args.kwargs
        assert call_kwargs["collection_name"] == "test-collection"
        assert call_kwargs["index_name"] == "test-indexer"

        # Verify search parameters (implementation uses 'text' not 'query')
        mock_searcher.search.assert_called_once_with(
            text="test query",
            max_number_of_chunks=10,
            max_number_of_documents=5,
            include_text_content=True,
            include_all_chunks_content=True,
            include_matched_chunks_content=True,
        )

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_search_with_score_threshold_overfetches_and_backfills(self, mock_factory):
        """A5: when score_threshold is set, the searcher must be asked for more
        than max_docs documents so that documents dropped by the filter can be
        backfilled from the next-best surviving ones, then the final result is
        truncated back to max_docs (filter-before-truncate + backfill)."""
        mock_searcher = Mock()
        # 4 candidate docs ranked best (lowest score) to worst; rank-1 fails
        # the threshold, so rank-4 must backfill into the top-2 result.
        mock_searcher.search.return_value = {
            "results": [
                {"id": "doc-1", "matchedChunks": [{"score": 3.0}]},  # filtered out
                {"id": "doc-2", "matchedChunks": [{"score": 0.5}]},
                {"id": "doc-3", "matchedChunks": [{"score": 0.6}]},
                {"id": "doc-4", "matchedChunks": [{"score": 0.7}]},
            ]
        }
        mock_factory.return_value = mock_searcher

        service = SearchService()
        configs = [
            SourceConfig(
                name="test-collection",
                type="localFiles",
                base_url_or_path="./docs",
                indexer="test-indexer",
            )
        ]

        result = service.search(
            query="test query",
            configs=configs,
            max_docs=2,
            score_threshold=1.0,
        )

        # Searcher must be over-fetched (more than the requested max_docs=2)
        # so filtering has candidates left to backfill from.
        call_kwargs = mock_searcher.search.call_args.kwargs
        assert call_kwargs["max_number_of_documents"] > 2

        # Final result is truncated to max_docs AFTER filtering: doc-1 is
        # dropped by the threshold and doc-3 backfills its slot.
        doc_ids = [doc["id"] for doc in result["test-collection"]["results"]]
        assert doc_ids == ["doc-2", "doc-3"]

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_search_auto_discovery(self, mock_factory):
        """Test search with auto-discovery (configs=None)."""
        mock_searcher = Mock()
        mock_searcher.search.return_value = {"hits": []}
        mock_factory.return_value = mock_searcher

        service = SearchService()
        service._persister.read_folder_files = Mock(
            return_value=["collection1/manifest.json"]
        )
        service._persister.is_path_exists = Mock(return_value=True)
        service._persister.read_json = Mock(
            return_value={
                "indexer": "FAISS_IndexFlatL2",
                "embeddings": "all-MiniLM-L6-v2",
            }
        )

        result = service.search(
            query="test query",
            configs=None,  # Auto-discover
            max_chunks=10,
            max_docs=5,
            include_full_text=True,
            include_all_chunks=True,
            include_matched_chunks=True,
        )

        assert "collection1" in result
        assert result["collection1"] == {"hits": []}

        # Verify searcher creation with discovered collection (collections_path may vary)
        mock_factory.assert_called_once()
        call_kwargs = mock_factory.call_args.kwargs
        assert call_kwargs["collection_name"] == "collection1"
        assert (
            call_kwargs["index_name"]
            == "indexer_FAISS_IndexFlatL2__embeddings_all-MiniLM-L6-v2"
        )

        # Verify search parameters (implementation uses 'text' not 'query')
        mock_searcher.search.assert_called_once_with(
            text="test query",
            max_number_of_chunks=10,
            max_number_of_documents=5,
            include_text_content=True,
            include_all_chunks_content=True,
            include_matched_chunks_content=True,
        )

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_search_error_handling(self, mock_factory):
        """Test search handles errors gracefully."""
        mock_searcher = Mock()
        mock_searcher.search.side_effect = Exception("Search failed")
        mock_factory.return_value = mock_searcher

        service = SearchService()
        configs = [
            SourceConfig(
                name="test-collection",
                type="localFiles",
                base_url_or_path="./docs",
                indexer="test-indexer",
            )
        ]

        result = service.search("test query", configs=configs)

        assert "test-collection" in result
        assert "error" in result["test-collection"]
        assert "Search failed" in result["test-collection"]["error"]


class TestDiscoverCollectionsFailsLoud:
    """A directory-scan I/O error must fail loud, not silently return zero
    collections (tech.md "fail loud, never zero-filled"). Per-collection
    search errors (search() try/except) stay tolerated — only the top-level
    scan swallow is the bug."""

    def test_discover_collections_raises_on_scan_error(self):
        service = SearchService()
        service._persister.read_folder_files = Mock(
            side_effect=OSError("permission denied")
        )

        with pytest.raises(StorageError, match="permission denied"):
            service._discover_collections()

    def test_discover_collections_returns_empty_on_missing_dir(self, tmp_path):
        """R3: a fresh install with no collections directory yet must not
        crash the MCP ``search`` tool (auto-discover path) — a missing top
        dir (ENOENT) is a normal, empty state, not a scan failure."""
        service = SearchService(collections_path=str(tmp_path / "does-not-exist"))

        assert service._discover_collections() == []

    def test_discover_collections_filters_staging_dirs(self):
        """R3: internal build-aside staging dirs (``<name>.tmp-<pid>-<hex>``)
        must never surface as discovered collections — this filter already
        exists in InspectService._discover_collections but was missing here."""
        service = SearchService()
        service._persister.read_folder_files = Mock(
            return_value=[
                "mycol.tmp-12345-abcd1234/manifest.json",
                "real/manifest.json",
            ]
        )
        service._persister.is_path_exists = Mock(return_value=True)

        result = service._discover_collections()

        assert result == ["real"]


class TestSearchFunctionalInterface:
    """Test functional search interface."""

    def setup_method(self):
        from indexed.core.v1.engine.services import search_service

        search_service._reset_service_cache()

    def teardown_method(self):
        from indexed.core.v1.engine.services import search_service

        search_service._reset_service_cache()

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_search_function_delegates_to_service(self, mock_service_cls):
        """Test that search function delegates every argument to the service."""
        mock_service = mock_service_cls.return_value
        mock_service.search.return_value = {"test": "result"}

        # Create test config
        config = SourceConfig(
            name="test-collection",
            type="localFiles",
            base_url_or_path="./docs",
            indexer="test-indexer",
        )

        # Call with all parameters
        result = search(
            query="test query",
            configs=[config],
            max_chunks=10,
            max_docs=5,
            score_threshold=1.5,
            include_full_text=True,
            include_all_chunks=True,
            include_matched_chunks=True,
        )

        assert result == {"test": "result"}
        mock_service.search.assert_called_once_with(
            query="test query",
            configs=[config],
            max_chunks=10,
            max_docs=5,
            score_threshold=1.5,
            include_full_text=True,
            include_all_chunks=True,
            include_matched_chunks=True,
        )

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_search_function_with_defaults(self, mock_service_cls):
        """Test search function with default parameters."""
        mock_service = mock_service_cls.return_value
        mock_service.search.return_value = {}

        # Call with minimal parameters
        result = search("test query")

        assert result == {}
        mock_service.search.assert_called_once_with(
            query="test query",
            configs=None,
            max_chunks=None,
            max_docs=None,
            score_threshold=None,
            include_full_text=False,
            include_all_chunks=False,
            include_matched_chunks=False,
        )


class TestProcessLifetimeSearcherReuse:
    """A long-lived process must not reload the index on every query.

    The MCP server answers many queries from one process and the spec says it
    "reuses the same SearchService as the CLI" (tech/app/app-mcp-server.md).
    A ``SearchService`` holds the only real cache — searcher instances carrying
    an mmapped FAISS index and a parsed document mapping. If the functional
    wrapper builds a new service per call, that cache is created and thrown away
    inside one query and every search re-reads the whole index. On the 25k-chunk
    dogfood scope that is ~0.1 s hidden by the OS page cache; it grows linearly
    with the corpus, which is what turns a fast search into a batch job.
    """

    def setup_method(self):
        from indexed.core.v1.engine.services import search_service

        # Pre-fix code has no process cache at all: nothing to reset, and the
        # test below must fail on the assertion rather than on a missing helper.
        reset = getattr(search_service, "_reset_service_cache", None)
        if reset is not None:
            reset()

    def teardown_method(self):
        from indexed.core.v1.engine.services import search_service

        reset = getattr(search_service, "_reset_service_cache", None)
        if reset is not None:
            reset()

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_second_search_reuses_the_same_service(self, mock_service_cls):
        """One process, one store: build the service once, not per query."""
        mock_service_cls.return_value.search.return_value = {}

        search("first query", collections_path="/tmp/store-a")
        search("second query", collections_path="/tmp/store-a")

        assert mock_service_cls.call_count == 1, (
            "a second search rebuilt SearchService, so its searcher cache — and "
            "the whole index reload — is paid again on every query"
        )

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_different_store_gets_its_own_service(self, mock_service_cls):
        """The cache is per collections root: two stores must not share one."""
        mock_service_cls.return_value.search.return_value = {}

        search("q", collections_path="/tmp/store-a")
        search("q", collections_path="/tmp/store-b")

        assert mock_service_cls.call_count == 2

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_searcher_is_reused_across_separate_searches(self, mock_factory):
        """The searcher — not just the service — must survive between queries."""
        from indexed.core.v1.engine.services import search_service

        first = search_service._default_service("/tmp/store-a")._get_searcher(
            "wiki", "idx"
        )
        second = search_service._default_service("/tmp/store-a")._get_searcher(
            "wiki", "idx"
        )

        assert first is second
        assert mock_factory.call_count == 1

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_a_relative_store_path_does_not_leak_across_directories(
        self, mock_service_cls, tmp_path, monkeypatch
    ):
        """A relative path must key on the absolute root, not the raw string.

        `search()` accepts a relative `collections_path`; the key is that string.
        A process that changes directory and asks for the same relative value
        must not get back a service whose persister is rooted in the old one.
        """
        mock_service_cls.return_value.search.return_value = {}
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()

        monkeypatch.chdir(tmp_path / "one")
        search("q", collections_path=".")
        monkeypatch.chdir(tmp_path / "two")
        search("q", collections_path=".")

        assert mock_service_cls.call_count == 2, (
            "a relative collections_path reused after a chdir handed back the "
            "service built against the previous directory"
        )

    @patch("indexed.core.v1.engine.services.search_service.create_collection_searcher")
    def test_rebuilt_index_invalidates_the_cached_searcher(
        self, mock_factory, tmp_path
    ):
        """`index update` rewrites the manifest: serve the new index, not the old."""
        from indexed.core.v1.engine.services import search_service

        collection = tmp_path / "wiki"
        collection.mkdir()
        manifest = collection / "manifest.json"
        manifest.write_text("{}")

        service = search_service._default_service(str(tmp_path))
        service._get_searcher("wiki", "idx")
        assert mock_factory.call_count == 1

        # A write replaces the manifest — that is the rebuild signal.
        manifest.write_text('{"documentCount": 2}')
        service._get_searcher("wiki", "idx")

        assert mock_factory.call_count == 2, "a rewritten index kept serving stale data"

    @patch("indexed.core.v1.engine.services.search_service.SearchService")
    def test_service_cache_is_bounded(self, mock_service_cls):
        """A server asked about many repositories must not pin every index."""
        from indexed.core.v1.engine.services import search_service

        for i in range(search_service._SERVICE_CACHE_MAX + 2):
            search("q", collections_path=f"/tmp/store-{i}")

        assert len(search_service._service_cache) == search_service._SERVICE_CACHE_MAX
        # The oldest store is the one dropped.
        assert "/tmp/store-0" not in search_service._service_cache
