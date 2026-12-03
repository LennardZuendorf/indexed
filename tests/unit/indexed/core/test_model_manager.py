"""Tests for model_manager — HuggingFace cache-aware model management."""

import fnmatch
import json
import sys
import types

import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock


def _make_hf_cache_structure(
    tmp_path: Path, model_name: str = "all-MiniLM-L6-v2"
) -> Path:
    """Create a realistic HuggingFace hub cache directory for a model."""
    repo_dir = tmp_path / f"models--sentence-transformers--{model_name}"
    blobs = repo_dir / "blobs"
    refs = repo_dir / "refs"
    snap = repo_dir / "snapshots" / "abc123deadbeef"

    blobs.mkdir(parents=True)
    refs.mkdir(parents=True)
    snap.mkdir(parents=True)

    (blobs / "fakehash1").write_text("{}")
    (blobs / "fakehash2").write_bytes(b"\x00" * 1024)
    (snap / "config.json").write_text('{"model_type": "bert"}')
    (snap / "model.safetensors").write_bytes(b"\x00" * 2048)
    (refs / "main").write_text("abc123deadbeef")

    return repo_dir


class TestGetHfCacheDir:
    def test_default_location(self):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _get_hf_cache_dir,
        )

        with patch.dict("os.environ", {}, clear=True):
            result = _get_hf_cache_dir()
            assert result == Path.home() / ".cache" / "huggingface" / "hub"

    def test_respects_hf_hub_cache_env(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _get_hf_cache_dir,
        )

        with patch.dict("os.environ", {"HF_HUB_CACHE": str(tmp_path)}):
            assert _get_hf_cache_dir() == tmp_path

    def test_respects_hf_home_env(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _get_hf_cache_dir,
        )

        with patch.dict("os.environ", {"HF_HOME": str(tmp_path)}, clear=True):
            result = _get_hf_cache_dir()
            assert result == tmp_path / "hub"

    def test_hf_hub_cache_takes_priority(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _get_hf_cache_dir,
        )

        custom = tmp_path / "custom"
        with patch.dict(
            "os.environ",
            {"HF_HUB_CACHE": str(custom), "HF_HOME": str(tmp_path / "other")},
        ):
            assert _get_hf_cache_dir() == custom


class TestModelRepoId:
    def test_short_name_gets_prefixed(self):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _model_repo_id,
        )

        assert (
            _model_repo_id("all-MiniLM-L6-v2")
            == "sentence-transformers/all-MiniLM-L6-v2"
        )

    def test_already_qualified_unchanged(self):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _model_repo_id,
        )

        assert _model_repo_id("custom-org/my-model") == "custom-org/my-model"


class TestIsModelCached:
    def test_false_when_nothing_exists(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False

    def test_false_when_dir_exists_but_no_snapshots(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        model_dir = tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        model_dir.mkdir(parents=True)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False

    def test_false_when_snapshots_empty(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        model_dir = tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        (model_dir / "snapshots" / "abc123").mkdir(parents=True)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False

    def test_true_when_properly_cached(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is True

    def test_false_when_snapshot_has_only_config(self, tmp_path):
        """A config-only snapshot is interrupted-download residue, not a cache."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        (repo / "snapshots" / "abc123deadbeef" / "model.safetensors").unlink()
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False

    def test_true_only_when_active_revision_has_weights(self, tmp_path):
        """refs/main names the active revision; a config-only active one is not cached."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        (repo / "snapshots" / "rev-b").mkdir()
        (repo / "snapshots" / "rev-b" / "config.json").write_text("{}")
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            # Active revision rev-b is config-only → not cached (stale ignored).
            (repo / "refs" / "main").write_text("rev-b\n")
            assert is_model_cached("all-MiniLM-L6-v2") is False

            # Active revision holds weights → cached.
            (repo / "refs" / "main").write_text("abc123deadbeef")
            assert is_model_cached("all-MiniLM-L6-v2") is True

            # No refs/main → fall back to any snapshot with weights → cached.
            (repo / "refs" / "main").unlink()
            assert is_model_cached("all-MiniLM-L6-v2") is True

    def test_handles_custom_org_model(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            is_model_cached,
        )

        model_dir = tmp_path / "models--custom-org--my-model"
        snap = model_dir / "snapshots" / "abc123"
        snap.mkdir(parents=True)
        (snap / "config.json").write_text("{}")
        (snap / "model.safetensors").write_bytes(b"\x00" * 8)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("custom-org/my-model") is True


class TestResolveSnapshotPath:
    def test_resolves_via_refs_main(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
        )

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            path = _resolve_snapshot_path("all-MiniLM-L6-v2")
            assert "abc123deadbeef" in path

    def test_fallback_to_first_snapshot(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        (repo / "refs" / "main").unlink()
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            path = _resolve_snapshot_path("all-MiniLM-L6-v2")
            assert Path(path).exists()

    def test_skips_config_only_fallback_snapshot(self, tmp_path):
        """refs/main absent: pick the weighted snapshot, not the first non-empty.

        The selected snapshot must agree with ``is_model_cached`` — otherwise a
        config-only residue (sorts first) would be reported as a cached model.
        """
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
            is_model_cached,
        )

        repo = tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        aaa = repo / "snapshots" / "aaa"
        bbb = repo / "snapshots" / "bbb"
        aaa.mkdir(parents=True)
        (aaa / "config.json").write_text("{}")  # config-only, sorts first
        bbb.mkdir(parents=True)
        (bbb / "model.safetensors").write_bytes(b"\x00" * 8)

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is True
            path = _resolve_snapshot_path("all-MiniLM-L6-v2")
            assert Path(path).name == "bbb"
            assert (Path(path) / "model.safetensors").exists()

    def test_active_revision_without_weights_is_not_cached(self, tmp_path):
        """refs/main → config-only rev: predicate False AND resolver raises.

        A stale complete alternative revision must not be silently loaded
        (that would be a false cached success for the active revision).
        """
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
            is_model_cached,
        )

        repo = tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        rev_a = repo / "snapshots" / "rev-a"  # complete
        rev_b = repo / "snapshots" / "rev-b"  # config-only (active)
        rev_a.mkdir(parents=True)
        (rev_a / "model.safetensors").write_bytes(b"\x00" * 8)
        rev_b.mkdir(parents=True)
        (rev_b / "config.json").write_text("{}")
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text("rev-b\n")

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False
            with pytest.raises(FileNotFoundError, match="no valid snapshot"):
                _resolve_snapshot_path("all-MiniLM-L6-v2")

    def test_raises_when_only_config_only_snapshot(self, tmp_path):
        """A config-only cache is not a loadable snapshot — no false success."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
            is_model_cached,
        )

        snap = (
            tmp_path
            / "models--sentence-transformers--all-MiniLM-L6-v2"
            / "snapshots"
            / "aaa"
        )
        snap.mkdir(parents=True)
        (snap / "config.json").write_text("{}")

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            assert is_model_cached("all-MiniLM-L6-v2") is False
            with pytest.raises(FileNotFoundError, match="no valid snapshot"):
                _resolve_snapshot_path("all-MiniLM-L6-v2")

    def test_raises_when_no_valid_snapshot(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _resolve_snapshot_path,
        )

        model_dir = tmp_path / "models--sentence-transformers--broken-model"
        (model_dir / "snapshots").mkdir(parents=True)
        (model_dir / "refs").mkdir(parents=True)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with pytest.raises(FileNotFoundError, match="no valid snapshot"):
                _resolve_snapshot_path("broken-model")


def _allow_patterns() -> list[str]:
    """The module's download allow-list (the embedder's own file set)."""
    from indexed.core.v1.engine.indexes.embeddings.model_manager import (
        _MODEL_ALLOW_PATTERNS,
    )

    return _MODEL_ALLOW_PATTERNS


# Every path a first `index create` puts in a clean HF cache for
# sentence-transformers/all-MiniLM-L6-v2, plus the pooling config that lives
# one level down. `indexed init` exists to leave exactly this cache behind —
# not the 889 MB full repository snapshot. The fp32 ONNX export is on the list
# because the embedder now loads it PREFERENTIALLY (no torch import), so the
# set is ~178 MB: the 88 MB of torch weights plus the 90 MB export.
_MEASURED_LOADED_FILES = (
    "1_Pooling/config.json",
    "config.json",
    "config_sentence_transformers.json",
    "model.safetensors",
    "modules.json",
    "onnx/model.onnx",
    "sentence_bert_config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
)

# Tokenizer artifacts for other tokenizer classes: a repo ships the one its
# tokenizer needs, and a filter that only knows tokenizer.json/vocab.txt
# leaves a sentencepiece-only repo cached-but-unloadable.
_OTHER_TOKENIZER_ARTIFACTS = (
    "merges.txt",
    "sentencepiece.bpe.model",
    "spiece.model",
    "spm.model",
    "tokenizer.model",
    "vocab.json",
)

# Module payload shapes: sentence-transformers module dirs are named per model
# (1_Pooling, 2_Dense, ...), so the filter must cover any of them, not just
# the default model's layout.
_MODULE_PAYLOADS = (
    "1_Pooling/config.json",
    "2_Dense/config.json",
    "2_Dense/model.safetensors",
    "2_Dense/pytorch_model.bin",
)

# Runtime variants in the same repository that no Indexed code path loads.
_UNUSED_VARIANTS = (
    "onnx/model_qint8_avx512.onnx",
    "openvino/openvino_model.xml",
    "tf_model.h5",
    "rust_model.ot",
    "pytorch_model.bin",
    "data_config.json",
    "train_script.py",
    "README.md",  # documentation only: no code path reads it
)


def _matches_any(path: str, patterns: list[str]) -> bool:
    """Hub's pattern semantics: fnmatch over the repo-relative path."""
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


class TestDownloadAllowPatterns:
    def test_covers_the_files_a_first_create_downloads(self):
        """The allow-list must match every file the embedder really loads."""
        missing = [
            f for f in _MEASURED_LOADED_FILES if not _matches_any(f, _allow_patterns())
        ]
        assert missing == []

    def test_excludes_runtime_variants_nobody_loads(self):
        """OpenVINO / TF / Rust / torch-.bin variants stay out."""
        leaked = [f for f in _UNUSED_VARIANTS if _matches_any(f, _allow_patterns())]
        assert leaked == []

    def test_weights_are_fetched_in_a_form_the_predicate_accepts(self):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _WEIGHT_FILES,
        )

        assert any(_matches_any(w, _allow_patterns()) for w in _WEIGHT_FILES)

    def test_covers_every_tokenizer_artifact_class(self):
        """A sentencepiece-only repo must not come back cached-but-unloadable."""
        missing = [
            f
            for f in _OTHER_TOKENIZER_ARTIFACTS
            if not _matches_any(f, _allow_patterns())
        ]
        assert missing == []

    def test_covers_module_payloads_under_any_module_name(self):
        """The filter follows module payload shapes, not one model's layout."""
        missing = [
            f for f in _MODULE_PAYLOADS if not _matches_any(f, _allow_patterns())
        ]
        assert missing == []

    def test_patterns_are_non_empty_strings(self):
        patterns = _allow_patterns()
        assert patterns
        assert all(isinstance(p, str) and p for p in patterns)


def _repo_publishes_no_export():
    """The snapshot's repository ships no ONNX export: the top-up is a no-op.

    Every synthetic cache below holds weights but no ``onnx/`` directory, so
    the miss path would otherwise reach the Hub. This stub is the answer a
    repository without an export gives — the case unit tests must stay in. Both
    seams are patched: `ensure_model` calls the model-level wrapper,
    `_load_onnx_backend` the snapshot-level fetch.
    """
    import contextlib

    import indexed.core.model_acquisition as ma

    target = "indexed.core.v1.engine.indexes.embeddings.model_manager"
    stack = contextlib.ExitStack()
    stack.enter_context(patch(f"{target}.ensure_onnx_export", return_value=False))
    stack.enter_context(
        patch(f"{target}.fetch_onnx_export", return_value=ma.ONNX_ABSENT)
    )
    return stack


def _hub_answers():
    """The bounded Hub probe succeeds; only ``snapshot_download`` is faked."""
    return patch("indexed.core.model_acquisition._hub_reachable", return_value=True)


def _weighted_snapshot(base: Path, model_name: str = "all-MiniLM-L6-v2") -> Path:
    """A bare snapshot holding weights (no refs/main, not under a cache dir)."""
    snap = base / "snapshot" / f"models--sentence-transformers--{model_name}"
    snap.mkdir(parents=True)
    (snap / "model.safetensors").write_bytes(b"\x00" * 8)
    return snap


def _snapshot_with(base: Path, files: dict[str, str | bytes]) -> Path:
    """A snapshot laid out exactly like the hub's: one symlink-free file tree."""
    snap = base / "snapshot"
    for rel, content in files.items():
        target = snap / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)
    return snap


def _modules_json(*paths: str) -> str:
    return json.dumps(
        [
            {"idx": i, "name": str(i), "path": path, "type": "module"}
            for i, path in enumerate(paths)
        ]
    )


class TestSnapshotLoadSet:
    """The registry the loader reads, not a hardcoded model shape, decides."""

    @pytest.mark.parametrize(
        ("modules", "expected"),
        [
            (None, []),  # no modules.json: nothing to verify against
            ("not json", []),  # unreadable registry is the repo's bug
            ('{"modules": []}', []),  # wrong shape
            (
                '[{"path": ""}, {"path": "/"}, {"path": "1_Pooling"},'
                ' {"path": "2_Dense/"}, {"path": 3}, "x"]',
                ["1_Pooling", "2_Dense"],
            ),
        ],
    )
    def test_referenced_module_dirs(self, tmp_path, modules, expected):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _referenced_module_dirs,
        )

        if modules is not None:
            (tmp_path / "modules.json").write_text(modules)
        assert _referenced_module_dirs(tmp_path) == expected

    def test_tokenizer_artifacts(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            _tokenizer_missing,
        )

        assert _tokenizer_missing(tmp_path) is False  # no tokenizer declared
        (tmp_path / "tokenizer_config.json").write_text("{}")
        assert _tokenizer_missing(tmp_path) is True  # declared, nothing landed
        (tmp_path / "vocab.txt").write_text("x")
        assert _tokenizer_missing(tmp_path) is False


class TestEnsureModel:
    def test_skips_download_when_cached(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch("huggingface_hub.snapshot_download") as mock_dl,
        ):
            path = ensure_model("all-MiniLM-L6-v2", force=False)

        assert "abc123deadbeef" in path
        mock_dl.assert_not_called()  # cached: no re-download of any kind

    def test_downloads_when_not_cached(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        snap = _weighted_snapshot(tmp_path)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path / "empty",
        ):
            with patch(
                "huggingface_hub.snapshot_download",
                return_value=str(snap),
            ) as mock_dl:
                path = ensure_model("all-MiniLM-L6-v2", force=False)
                mock_dl.assert_called_once_with(
                    repo_id="sentence-transformers/all-MiniLM-L6-v2",
                    allow_patterns=_allow_patterns(),
                )
                assert path == str(snap)

    def test_force_downloads_even_when_cached(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = _weighted_snapshot(tmp_path)
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch(
                "huggingface_hub.snapshot_download",
                return_value=str(snap),
            ) as mock_dl:
                ensure_model("all-MiniLM-L6-v2", force=True)
                mock_dl.assert_called_once()

    def test_transient_failure_is_bounded_and_actionable(self, tmp_path):
        """Injected network failure: 3 attempts, one actionable diagnostic."""
        import indexed.core.model_acquisition as ma
        from indexed.core.errors import ModelAcquisitionError
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        def boom(*a, **k):
            raise ConnectionError("Failed to resolve 'huggingface.co'")

        slept: list[float] = []
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch("huggingface_hub.snapshot_download", side_effect=boom) as mock_dl,
            patch.object(ma, "_sleep", lambda s: slept.append(s)),
        ):
            with pytest.raises(ModelAcquisitionError) as excinfo:
                ensure_model("all-MiniLM-L6-v2", force=False)

        assert mock_dl.call_count == ma.MAX_ATTEMPTS  # bounded retry budget
        assert slept == [1.0, 2.0]  # exponential backoff, no third sleep
        err = excinfo.value
        assert err.category == ma.NETWORK
        assert err.attempts == ma.MAX_ATTEMPTS
        message = str(err)
        assert "all-MiniLM-L6-v2" in message  # names the model
        assert str(tmp_path) in message  # names the cache
        assert "indexed init" in message  # honest remedy

    def test_auth_failure_is_not_retried(self, tmp_path):
        import indexed.core.model_acquisition as ma
        from indexed.core.errors import ModelAcquisitionError
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        class HfHubHTTPError(Exception):
            def __init__(self) -> None:
                self.response = type("R", (), {"status_code": 401})()

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch(
                "huggingface_hub.snapshot_download",
                side_effect=HfHubHTTPError(),
            ) as mock_dl:
                with pytest.raises(ModelAcquisitionError) as excinfo:
                    ensure_model("all-MiniLM-L6-v2", force=False)

        assert mock_dl.call_count == 1  # permanent failure → no retry
        assert excinfo.value.category == ma.AUTH
        assert excinfo.value.attempts == 1

    def test_weightless_download_is_not_false_success(self, tmp_path):
        """A 'successful' call with no weights must raise, never report cached."""
        from indexed.core.errors import ModelAcquisitionError
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        empty = tmp_path / "downloaded"
        empty.mkdir()
        (empty / "config.json").write_text("{}")  # config-only residue

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path / "empty",
        ):
            with patch("huggingface_hub.snapshot_download", return_value=str(empty)):
                with pytest.raises(ModelAcquisitionError) as excinfo:
                    ensure_model("all-MiniLM-L6-v2", force=False)

        assert excinfo.value.category == "corrupt"
        assert "indexed init --force" in str(excinfo.value)

    def test_falls_back_to_full_snapshot_when_filtered_set_has_no_weights(
        self, tmp_path
    ):
        """A repo publishing only an unprefetched variant must still initialize.

        The allow-list is bandwidth, not a correctness gate: when the filtered
        snapshot carries no weights, retry once without patterns instead of
        calling a perfectly downloadable custom model corrupt.
        """
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_model,
        )

        filtered = tmp_path / "filtered"
        filtered.mkdir()
        (filtered / "config.json").write_text("{}")  # no weights yet
        full = _weighted_snapshot(tmp_path)

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path / "empty",
            ),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=[str(filtered), str(full)],
            ) as mock_dl,
        ):
            path = ensure_model("custom-org/bin-only-model", force=False)

        assert path == str(full)
        assert mock_dl.call_count == 2
        first, second = (call.kwargs for call in mock_dl.call_args_list)
        assert first["allow_patterns"] == _allow_patterns()
        assert "allow_patterns" not in second  # last resort: whole repository

    def test_fetches_the_module_dirs_the_repo_modules_json_names(self, tmp_path):
        """A multi-module model gets its head, not just root weights.

        ``distiluse-base-multilingual-cased-v2`` and ``LaBSE`` ship root
        weights plus a ``2_Dense`` head. A filter that matched only the
        default model's ``1_Pooling`` left the head out — root weights made
        the cache predicate pass, so init said "setup complete" and every load
        raised "corrupt", with a --force remedy that rebuilt the same
        snapshot. The repo's own modules.json names the missing directory, so
        it is fetched before success is reported.
        """
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_model,
        )

        registry = _modules_json("", "1_Pooling", "2_Dense")
        filtered = _snapshot_with(
            tmp_path / "filtered",
            {
                "model.safetensors": b"\x00" * 8,
                "modules.json": registry,
                "1_Pooling/config.json": "{}",
                "tokenizer.json": "{}",
                "tokenizer_config.json": "{}",
            },
        )
        completed = _snapshot_with(
            tmp_path / "completed",
            {
                "model.safetensors": b"\x00" * 8,
                "modules.json": registry,
                "1_Pooling/config.json": "{}",
                "2_Dense/config.json": "{}",
                "2_Dense/model.safetensors": b"\x00" * 4,
                "tokenizer.json": "{}",
                "tokenizer_config.json": "{}",
            },
        )

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path / "empty",
            ),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=[str(filtered), str(completed)],
            ) as mock_dl,
        ):
            path = ensure_model("custom-org/distiluse-like", force=False)

        assert path == str(completed)
        assert (Path(path) / "2_Dense" / "model.safetensors").exists()
        assert mock_dl.call_count == 2
        first, second = (call.kwargs for call in mock_dl.call_args_list)
        assert first["allow_patterns"] == _allow_patterns()
        assert second["allow_patterns"] == _allow_patterns() + ["2_Dense/*"]

    def test_parameterless_module_dir_is_not_a_gap(self, tmp_path):
        """2_Normalize holds no files: no full re-download, no false corrupt.

        The default model's modules.json names ``2_Normalize``, which no
        repository populates. Treating an absent module dir as a gap would
        either loop (the full snapshot has no such dir either) or reject the
        cache for every user; the repo answered "no files there" when the
        module pattern matched nothing, and the snapshot is complete.
        """
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_model,
        )

        snapshot = _snapshot_with(
            tmp_path / "filtered",
            {
                "model.safetensors": b"\x00" * 8,
                "modules.json": _modules_json("", "1_Pooling", "2_Normalize"),
                "1_Pooling/config.json": "{}",
                "vocab.txt": "x",
                "tokenizer_config.json": "{}",
            },
        )

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path / "empty",
            ),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=[str(snapshot), str(snapshot)],
            ) as mock_dl,
        ):
            assert ensure_model("all-MiniLM-L6-v2", force=False) == str(snapshot)

        assert mock_dl.call_count == 2
        first, second = (call.kwargs for call in mock_dl.call_args_list)
        assert first["allow_patterns"] == _allow_patterns()
        # Still filtered: the full 889 MB repository is never the answer here.
        assert second["allow_patterns"] == _allow_patterns() + ["2_Normalize/*"]

    def test_declared_tokenizer_without_artifacts_falls_back(self, tmp_path):
        """A tokenizer layout the filter cannot name still gets one retry."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_model,
        )

        filtered = _snapshot_with(
            tmp_path / "filtered",
            {"model.safetensors": b"\x00" * 8, "tokenizer_config.json": "{}"},
        )
        full = _snapshot_with(
            tmp_path / "full",
            {
                "model.safetensors": b"\x00" * 8,
                "tokenizer_config.json": "{}",
                "tokenizer/tokenizer.json": "{}",
            },
        )

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path / "empty",
            ),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=[str(filtered), str(full)],
            ) as mock_dl,
        ):
            assert ensure_model("custom-org/exotic-tokenizer", force=False) == str(full)

        assert mock_dl.call_count == 2
        first, second = (call.kwargs for call in mock_dl.call_args_list)
        assert first["allow_patterns"] == _allow_patterns()
        assert "allow_patterns" not in second


class TestEnsureOnnxExport:
    """Completing an older cache with the export, without a --force re-download.

    The fetch itself (allow-list, revision pin, miss marker, probe) is unit-
    tested in ``test_model_acquisition.py``; these pin the model-level wrapper
    and the ``ensure_model`` cached path that `indexed init` runs.
    """

    def test_true_when_the_export_is_already_there(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        (repo / "snapshots" / "abc123deadbeef" / "onnx").mkdir()
        (repo / "snapshots" / "abc123deadbeef" / "onnx" / "model.onnx").write_bytes(
            b"x"
        )
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch("huggingface_hub.snapshot_download") as mock_dl:
                assert ensure_onnx_export("all-MiniLM-L6-v2") is True
            mock_dl.assert_not_called()

    def test_fetches_only_the_export_when_missing(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snapshot = repo / "snapshots" / "abc123deadbeef"

        def fake_download(*, repo_id, allow_patterns, revision):  # noqa: ANN001, ARG001
            (snapshot / "onnx").mkdir(exist_ok=True)
            (snapshot / "onnx" / "model.onnx").write_bytes(b"x")
            return str(snapshot)

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _hub_answers(),
            patch("huggingface_hub.snapshot_download", side_effect=fake_download) as dl,
        ):
            assert ensure_onnx_export("all-MiniLM-L6-v2") is True

        # Never the weights: the cache already holds them.
        assert dl.call_args.kwargs["allow_patterns"] == _EXPORT_ONLY_PATTERNS

    def test_offline_does_not_reach_for_the_network(self, tmp_path, monkeypatch):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")
        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch("huggingface_hub.snapshot_download") as mock_dl:
                assert ensure_onnx_export("all-MiniLM-L6-v2") is False
            mock_dl.assert_not_called()

    def test_repository_without_an_export_stays_on_torch(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _hub_answers(),
            # The download itself succeeds; the repo simply has no export to give.
            patch(
                "huggingface_hub.snapshot_download",
                return_value=str(repo / "snapshots" / "abc123deadbeef"),
            ),
        ):
            assert ensure_onnx_export("all-MiniLM-L6-v2") is False

    def test_a_failed_fetch_is_not_an_error(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _hub_answers(),
            patch(
                "huggingface_hub.snapshot_download",
                side_effect=OSError("connection reset"),
            ),
        ):
            assert ensure_onnx_export("all-MiniLM-L6-v2") is False

    def test_uncached_model_has_nothing_to_complete(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path / "empty",
        ):
            assert ensure_onnx_export("all-MiniLM-L6-v2") is False

    def test_a_corrupt_cache_is_left_to_ensure_model(self):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            ensure_onnx_export,
        )

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager.is_model_cached",
            return_value=True,
        ):
            with patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._resolve_snapshot_path",
                side_effect=FileNotFoundError("no valid snapshot"),
            ):
                assert ensure_onnx_export("all-MiniLM-L6-v2") is False

    def test_ensure_model_completes_a_cached_model(self, tmp_path):
        """The cached path of ``ensure_model`` (what `indexed init` runs)."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import ensure_model

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snapshot = repo / "snapshots" / "abc123deadbeef"

        def fake_download(*, repo_id, allow_patterns, revision):  # noqa: ANN001, ARG001
            (snapshot / "onnx").mkdir(exist_ok=True)
            (snapshot / "onnx" / "model.onnx").write_bytes(b"x")
            return str(snapshot)

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _hub_answers(),
            patch("huggingface_hub.snapshot_download", side_effect=fake_download) as dl,
        ):
            assert "abc123deadbeef" in ensure_model("all-MiniLM-L6-v2")

        # The weights were already cached: only the export was fetched.
        assert dl.call_count == 1
        assert dl.call_args.kwargs["allow_patterns"] == _EXPORT_ONLY_PATTERNS


class TestLoadModel:
    def test_loads_with_local_files_only_when_cached(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        mock_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=mock_model,
            ) as mock_cls,
        ):
            result = load_model("all-MiniLM-L6-v2")
            # Loads the VALIDATED snapshot path (not the repo id), offline.
            args, kwargs = mock_cls.call_args
            assert args[0].endswith("abc123deadbeef")
            assert kwargs == {"local_files_only": True}
            mock_cls.assert_called_once()
            assert result is mock_model

    def test_prefers_the_onnx_export_over_torch(self, tmp_path):
        """The fast backend is chosen whenever the snapshot ships an export."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = repo / "snapshots" / "abc123deadbeef"
        (snap / "onnx").mkdir()
        (snap / "onnx" / "model.onnx").write_bytes(b"\x00")
        onnx_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.utils.onnx_embedding.OnnxEmbeddingModel",
                return_value=onnx_model,
            ) as mock_onnx,
            patch("sentence_transformers.SentenceTransformer") as mock_torch,
        ):
            result = load_model("all-MiniLM-L6-v2")

        mock_onnx.assert_called_once_with(str(snap))
        mock_torch.assert_not_called()  # torch is never even imported for this
        assert result is onnx_model
        load_model.cache_clear()

    def test_falls_back_to_torch_when_the_onnx_export_will_not_load(
        self, tmp_path, caplog
    ):
        """A broken export is a LOUD fallback, never a swallowed optimisation."""
        import logging

        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = repo / "snapshots" / "abc123deadbeef"
        (snap / "onnx").mkdir()
        (snap / "onnx" / "model.onnx").write_bytes(b"\x00")
        mock_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.utils.onnx_embedding.OnnxEmbeddingModel",
                side_effect=RuntimeError("graph is not a valid model"),
            ),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=mock_model,
            ),
            caplog.at_level(logging.WARNING),
        ):
            result = load_model("all-MiniLM-L6-v2")

        assert "graph is not a valid model" in caplog.text
        assert "using the torch backend" in caplog.text
        assert result is mock_model
        load_model.cache_clear()

    def test_logs_the_reason_when_the_snapshot_has_no_onnx_export(
        self, tmp_path, caplog
    ):
        """The slow backend is named at WARNING, with the remedy, once.

        A repository that publishes no export is the ordinary fallback: the
        top-up answers `absent`, the load stays on torch, and the user is told
        which backend they got instead of silently paying 3 s per search.
        """
        import logging

        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=MagicMock(),
            ),
            caplog.at_level(logging.INFO),
        ):
            load_model("all-MiniLM-L6-v2")

        assert "torch backend: no ONNX export" in caplog.text
        assert "indexed init" in caplog.text  # the remedy, not just the symptom
        load_model.cache_clear()

    def test_loads_the_weighted_snapshot_not_config_only_residue(self, tmp_path):
        """Loader snapshot must equal the one the cache predicate approved."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        aaa = repo / "snapshots" / "aaa"  # config-only, sorts first
        bbb = repo / "snapshots" / "bbb"
        aaa.mkdir(parents=True)
        (aaa / "config.json").write_text("{}")
        bbb.mkdir(parents=True)
        (bbb / "model.safetensors").write_bytes(b"\x00" * 8)

        mock_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=mock_model,
            ) as mock_cls,
        ):
            result = load_model("all-MiniLM-L6-v2")
            args, _ = mock_cls.call_args
            assert Path(args[0]).name == "bbb"
            assert result is mock_model

    def test_warns_and_downloads_when_not_cached(self, tmp_path, caplog):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        mock_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model",
                return_value=str(tmp_path / "snapshot"),
            ),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=mock_model,
            ) as mock_cls,
        ):
            import logging

            with caplog.at_level(logging.WARNING):
                result = load_model("not-cached-model")

        assert "not found in cache" in caplog.text
        # The download goes through `ensure_model` (the allow-listed file set),
        # so a fresh install gets the ONNX export too.
        mock_cls.assert_called_once_with(
            str(tmp_path / "snapshot"), local_files_only=True
        )
        assert result is mock_model
        load_model.cache_clear()

    def test_download_lands_on_the_onnx_backend_when_the_export_landed(self, tmp_path):
        """A fresh install fetches the export, so the download path is fast too."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        snapshot = tmp_path / "snapshot"
        (snapshot / "onnx").mkdir(parents=True)
        (snapshot / "onnx" / "model.onnx").write_bytes(b"\x00")
        onnx_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model",
                return_value=str(snapshot),
            ),
            patch(
                "indexed.utils.onnx_embedding.OnnxEmbeddingModel",
                return_value=onnx_model,
            ),
            patch("sentence_transformers.SentenceTransformer") as mock_torch,
        ):
            result = load_model("all-MiniLM-L6-v2")

        mock_torch.assert_not_called()
        assert result is onnx_model
        load_model.cache_clear()

    def test_download_failure_is_actionable(self, tmp_path):
        """Uncached download failure: bounded retry + one actionable error."""
        import indexed.core.model_acquisition as ma
        from indexed.core.errors import ModelAcquisitionError
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.ensure_model",
                side_effect=ConnectionError("Failed to resolve 'huggingface.co'"),
            ),
            patch.object(ma, "_sleep", lambda s: None),
        ):
            with pytest.raises(ModelAcquisitionError) as excinfo:
                load_model("all-MiniLM-L6-v2")
        load_model.cache_clear()

        assert excinfo.value.category == ma.NETWORK
        assert excinfo.value.attempts == ma.MAX_ATTEMPTS
        assert "all-MiniLM-L6-v2" in str(excinfo.value)

    def test_cached_but_unloadable_is_corrupt(self, tmp_path):
        """Cached yet unloadable must blame the snapshot, not the network."""
        from indexed.core.errors import ModelAcquisitionError
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "sentence_transformers.SentenceTransformer",
                side_effect=OSError("broken weights"),
            ),
        ):
            with pytest.raises(ModelAcquisitionError) as excinfo:
                load_model("all-MiniLM-L6-v2")
        load_model.cache_clear()

        assert excinfo.value.category == "corrupt"
        assert "indexed init --force" in str(excinfo.value)

    def test_lru_cache_returns_same_instance(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        mock_model = MagicMock()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            _repo_publishes_no_export(),
            patch(
                "sentence_transformers.SentenceTransformer",
                return_value=mock_model,
            ),
        ):
            m1 = load_model("all-MiniLM-L6-v2")
            m2 = load_model("all-MiniLM-L6-v2")
            assert m1 is m2


class TestGetCacheInfo:
    def test_empty_cache(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            get_cache_info,
        )

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            info = get_cache_info()
            assert info["models"] == []
            assert info["total_size_mb"] == 0

    def test_reports_cached_models_via_scan(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            get_cache_info,
        )

        mock_repo = MagicMock()
        mock_repo.repo_type = "model"
        mock_repo.repo_id = "sentence-transformers/all-MiniLM-L6-v2"
        mock_repo.size_on_disk = 80 * 1024 * 1024
        mock_repo.revisions = [MagicMock()]
        mock_repo.last_modified = 1711000000.0
        mock_repo.repo_path = (
            tmp_path / "models--sentence-transformers--all-MiniLM-L6-v2"
        )

        mock_cache = MagicMock()
        mock_cache.repos = [mock_repo]

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch("huggingface_hub.scan_cache_dir", return_value=mock_cache):
                info = get_cache_info()
                assert len(info["models"]) == 1
                assert (
                    info["models"][0]["name"]
                    == "sentence-transformers/all-MiniLM-L6-v2"
                )
                assert info["models"][0]["size_mb"] == 80.0

    def test_filters_non_st_models(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            get_cache_info,
        )

        st_repo = MagicMock()
        st_repo.repo_type = "model"
        st_repo.repo_id = "sentence-transformers/all-MiniLM-L6-v2"
        st_repo.size_on_disk = 80 * 1024 * 1024
        st_repo.revisions = [MagicMock()]
        st_repo.last_modified = 1711000000.0
        st_repo.repo_path = tmp_path / "st"

        other_repo = MagicMock()
        other_repo.repo_type = "model"
        other_repo.repo_id = "openai/whisper-large"
        other_repo.size_on_disk = 3000 * 1024 * 1024

        mock_cache = MagicMock()
        mock_cache.repos = [st_repo, other_repo]

        with patch(
            "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
            return_value=tmp_path,
        ):
            with patch("huggingface_hub.scan_cache_dir", return_value=mock_cache):
                info = get_cache_info()
                assert len(info["models"]) == 1


#: The only files the self-heal fetches: the export the fast backend runs. The
#: weights (~88 MB) are already in the cache, so re-fetching them would make the
#: remedy cost as much as the `init --force` it replaces.
_EXPORT_ONLY_PATTERNS = ["onnx/model.onnx", "onnx/model.onnx_data"]


def _fake_sentence_transformers() -> tuple[types.ModuleType, MagicMock]:
    """A stand-in ``sentence_transformers`` module.

    Patching ``sentence_transformers.SentenceTransformer`` imports the real
    module (torch, 2.3 s); a fake module in ``sys.modules`` proves the torch
    backend was not imported at all, which is the point of the ONNX backend.
    """
    module = types.ModuleType("sentence_transformers")
    cls = MagicMock()
    module.SentenceTransformer = cls  # type: ignore[attr-defined]
    return module, cls


class TestOnnxExportSelfHeal:
    """A weights-only cache heals itself into the ONNX backend, once.

    A cache populated before the export rule — or by a torch-only download such
    as core.v2's first ``create`` — holds weights but no ``onnx/model.onnx``, so
    every search kept paying ``import sentence_transformers`` until the user ran
    ``indexed init --force`` and re-downloaded the whole 178 MB set. The miss
    path now fetches just the export, once, and a host that cannot reach the Hub
    keeps a working torch backend instead of a broken load.
    """

    def test_a_weights_only_cache_heals_into_the_onnx_backend(self, tmp_path):
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = repo / "snapshots" / "abc123deadbeef"
        onnx_model = MagicMock()

        def fake_snapshot_download(*, repo_id, allow_patterns, **kwargs):
            # The top-up writes only the export, exactly as the Hub would.
            assert repo_id == "sentence-transformers/all-MiniLM-L6-v2"
            (snap / "onnx").mkdir(exist_ok=True)
            (snap / "onnx" / "model.onnx").write_bytes(b"\x00")
            return str(snap)

        st_module, st_cls = _fake_sentence_transformers()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch("indexed.core.model_acquisition._hub_reachable", return_value=True),
            patch(
                "huggingface_hub.snapshot_download", side_effect=fake_snapshot_download
            ) as mock_dl,
            patch(
                "indexed.utils.onnx_embedding.OnnxEmbeddingModel",
                return_value=onnx_model,
            ),
            patch.dict(sys.modules, {"sentence_transformers": st_module}),
        ):
            first = load_model("all-MiniLM-L6-v2")
            assert mock_dl.call_args.kwargs["allow_patterns"] == _EXPORT_ONLY_PATTERNS
            load_model.cache_clear()
            second = load_model("all-MiniLM-L6-v2")

        st_cls.assert_not_called()  # torch is never imported, let alone built
        assert first is onnx_model
        assert second is onnx_model  # the next process needs no network at all
        assert mock_dl.call_count == 1
        load_model.cache_clear()

    def test_an_unreachable_network_leaves_the_torch_backend_working(
        self, tmp_path, caplog
    ):
        """The heal is best-effort: one INFO line, one attempt, torch still works."""
        import logging

        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        torch_model = MagicMock()

        def unreachable(*args, **kwargs):
            raise ConnectionError("Failed to resolve 'huggingface.co'")

        st_module, st_cls = _fake_sentence_transformers()
        st_cls.return_value = torch_model

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch("indexed.core.model_acquisition._hub_reachable", return_value=True),
            patch(
                "huggingface_hub.snapshot_download", side_effect=unreachable
            ) as mock_dl,
            patch.dict(sys.modules, {"sentence_transformers": st_module}),
            caplog.at_level(logging.INFO),
        ):
            result = load_model("all-MiniLM-L6-v2")
            load_model.cache_clear()
            again = load_model("all-MiniLM-L6-v2")

        assert result is torch_model
        assert again is torch_model
        # A miss is remembered, so a slow user is not charged a probe per search.
        assert mock_dl.call_count == 1
        fetch_lines = [
            record
            for record in caplog.records
            if "Could not fetch the ONNX export" in record.getMessage()
        ]
        assert len(fetch_lines) == 1
        assert fetch_lines[0].levelname == "INFO"
        assert "torch backend: no ONNX export" in caplog.text  # slow path is named
        load_model.cache_clear()

    def test_a_dead_hub_is_probed_once_not_retried_per_search(self, tmp_path, caplog):
        """A search must not pay the Hub client's retry budget for the top-up.

        Measured: an unreachable endpoint cost 27 s on the miss path, because
        the client retries a refused connection five times. The gate is one
        bounded TCP probe, and the miss is remembered like any other.
        """
        import logging

        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        torch_model = MagicMock()
        st_module, st_cls = _fake_sentence_transformers()
        st_cls.return_value = torch_model

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.core.model_acquisition._hub_reachable", return_value=False
            ) as probe,
            patch("huggingface_hub.snapshot_download") as mock_dl,
            patch.dict(sys.modules, {"sentence_transformers": st_module}),
            caplog.at_level(logging.INFO),
        ):
            assert load_model("all-MiniLM-L6-v2") is torch_model
            load_model.cache_clear()
            assert load_model("all-MiniLM-L6-v2") is torch_model

        mock_dl.assert_not_called()  # the dead endpoint is never dialled
        assert probe.call_count == 1  # and the miss is remembered, not re-probed
        assert "Hub unreachable" in caplog.text
        load_model.cache_clear()

    def test_a_present_but_unloadable_export_is_refetched_once(self, tmp_path):
        """An interrupted export (graph without its sidecar) repairs on load."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = repo / "snapshots" / "abc123deadbeef"
        (snap / "onnx").mkdir()
        (snap / "onnx" / "model.onnx").write_bytes(b"\x00")  # sidecar never landed

        onnx_model = MagicMock()
        attempts: list[str] = []

        def flaky(snapshot):
            attempts.append(snapshot)
            if len(attempts) == 1:
                raise RuntimeError("Can't load file: model.onnx_data not found")
            return onnx_model

        def repair(snapshot, **kwargs):
            assert kwargs["repair"] is True  # a present graph is re-fetched
            (snap / "onnx" / "model.onnx_data").write_bytes(b"\x00")
            return "fetched"

        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager.fetch_onnx_export",
                side_effect=repair,
            ) as mock_fetch,
            patch("indexed.utils.onnx_embedding.OnnxEmbeddingModel", side_effect=flaky),
            patch.dict(
                sys.modules, {"sentence_transformers": _fake_sentence_transformers()[0]}
            ),
        ):
            result = load_model("all-MiniLM-L6-v2")

        assert result is onnx_model
        assert mock_fetch.call_count == 1
        assert len(attempts) == 2  # failed once, retried after the repair
        load_model.cache_clear()

    def test_a_pipeline_the_export_cannot_reproduce_keeps_torch(self, tmp_path, caplog):
        """Weighted-mean pooling is NOT a drop-in: never fetched, never used."""
        import logging

        from indexed.core.v1.engine.indexes.embeddings.model_manager import load_model

        load_model.cache_clear()
        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        snap = repo / "snapshots" / "abc123deadbeef"
        (snap / "modules.json").write_text(
            json.dumps(
                [
                    {"path": "", "type": "sentence_transformers.models.Transformer"},
                    {
                        "path": "1_Pooling",
                        "type": "sentence_transformers.models.Pooling",
                    },
                ]
            )
        )
        (snap / "1_Pooling").mkdir()
        (snap / "1_Pooling" / "config.json").write_text(
            json.dumps(
                {
                    "word_embedding_dimension": 384,
                    "pooling_mode_weightedmean_tokens": True,
                }
            )
        )
        st_module, st_cls = _fake_sentence_transformers()
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            patch("indexed.core.model_acquisition._hub_reachable", return_value=True),
            patch("huggingface_hub.snapshot_download") as mock_dl,
            patch.dict(sys.modules, {"sentence_transformers": st_module}),
            caplog.at_level(logging.WARNING),
        ):
            load_model("all-MiniLM-L6-v2")

        st_cls.assert_called_once()  # torch, as before this change
        mock_dl.assert_not_called()  # and nothing was downloaded for it
        assert "not ONNX-compatible" in caplog.text
        load_model.cache_clear()

    def test_the_cache_report_names_the_missing_export(self, tmp_path):
        """`get_cache_info` (the init/inspect surface) says which backend a cache gets."""
        from indexed.core.v1.engine.indexes.embeddings.model_manager import (
            get_cache_info,
        )

        repo = _make_hf_cache_structure(tmp_path, "all-MiniLM-L6-v2")
        with (
            patch(
                "indexed.core.v1.engine.indexes.embeddings.model_manager._get_hf_cache_dir",
                return_value=tmp_path,
            ),
            # Force the manual fallback: the assertion is about the field, not scan.
            patch("huggingface_hub.scan_cache_dir", side_effect=OSError("no scan")),
        ):
            assert get_cache_info()["models"][0]["onnx_export"] is False
            (repo / "snapshots" / "abc123deadbeef" / "onnx").mkdir()
            (repo / "snapshots" / "abc123deadbeef" / "onnx" / "model.onnx").write_bytes(
                b"\x00"
            )
            assert get_cache_info()["models"][0]["onnx_export"] is True
