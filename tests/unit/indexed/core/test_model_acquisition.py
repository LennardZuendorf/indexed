"""Unit tests for the bounded, categorized model-acquisition seam."""

import socket

import pytest

from indexed.core import model_acquisition as ma
from indexed.core.errors import ModelAcquisitionError


class _StatusError(Exception):
    def __init__(self, status: int, headers: dict | None = None) -> None:
        self.response = type(
            "R", (), {"status_code": status, "headers": headers or {}}
        )()


class TestCategorize:
    def test_network_for_oserror(self):
        assert ma.categorize(ConnectionError("dns")) == ma.NETWORK
        assert ma.categorize(OSError("socket reset")) == ma.NETWORK

    def test_rate_limit_for_429(self):
        assert ma.categorize(_StatusError(429)) == ma.RATE_LIMIT

    def test_auth_for_401_403_and_gated(self):
        assert ma.categorize(_StatusError(401)) == ma.AUTH
        assert ma.categorize(_StatusError(403)) == ma.AUTH
        gated = type("GatedRepoError", (Exception,), {})("gated")
        assert ma.categorize(gated) == ma.AUTH

    def test_missing_for_404_and_repo_not_found(self):
        assert ma.categorize(_StatusError(404)) == ma.MISSING
        not_found = type("RepositoryNotFoundError", (Exception,), {})("nope")
        assert ma.categorize(not_found) == ma.MISSING

    def test_unknown_for_other(self):
        assert ma.categorize(ValueError("weird")) == ma.UNKNOWN

    def test_retryable_only_transient(self):
        assert ma.is_retryable(ma.NETWORK)
        assert ma.is_retryable(ma.RATE_LIMIT)
        assert not ma.is_retryable(ma.AUTH)
        assert not ma.is_retryable(ma.MISSING)
        assert not ma.is_retryable(ma.UNKNOWN)


class TestRedact:
    def test_strips_hf_token(self):
        # Built at runtime so the literal is not token-shaped in the source.
        fake_token = "hf_" + "A" * 24
        out = ma.redact(f"using token {fake_token}")
        assert fake_token not in out
        assert "hf_***" in out

    def test_strips_authorization_header(self):
        fake_token = "B" * 24
        out = ma.redact(f"Authorization: Bearer {fake_token}")
        assert fake_token not in out
        assert "***" in out

    def test_strips_url_credentials(self):
        fake = "user" + ":" + "pass"
        out = ma.redact(f"https://{fake}@huggingface.co/model")
        assert fake not in out


class TestAcquireWithRetry:
    def test_returns_on_success(self):
        result = ma.acquire_with_retry(
            lambda: 42,
            model_name="m",
            action="download",
            cache_dir="/c",
            cache_state=lambda: "not cached",
        )
        assert result == 42

    def test_retries_transient_then_succeeds(self):
        attempts: list[int] = []
        slept: list[float] = []

        def flaky() -> str:
            attempts.append(1)
            if len(attempts) < 2:
                raise ConnectionError("blip")
            return "ok"

        result = ma.acquire_with_retry(
            flaky,
            model_name="m",
            action="download",
            cache_dir="/c",
            cache_state=lambda: "not cached",
            sleep=slept.append,
        )
        assert result == "ok"
        assert len(attempts) == 2
        assert slept == [ma.BASE_DELAY_SECONDS]

    def test_exhausts_budget_and_wraps(self):
        def boom() -> None:
            raise ConnectionError("down")

        with pytest.raises(ModelAcquisitionError) as excinfo:
            ma.acquire_with_retry(
                boom,
                model_name="m",
                action="download",
                cache_dir="/c",
                cache_state=lambda: "not cached",
                sleep=lambda seconds: None,
            )
        assert excinfo.value.attempts == ma.MAX_ATTEMPTS
        assert excinfo.value.category == ma.NETWORK

    def test_permanent_failure_not_retried(self):
        calls: list[int] = []

        def boom() -> None:
            calls.append(1)
            raise _StatusError(401)

        with pytest.raises(ModelAcquisitionError) as excinfo:
            ma.acquire_with_retry(
                boom,
                model_name="m",
                action="download",
                cache_dir="/c",
                cache_state=lambda: "not cached",
                sleep=lambda seconds: None,
            )
        assert len(calls) == 1
        assert excinfo.value.category == ma.AUTH

    def test_honors_retry_after(self):
        def boom() -> None:
            raise _StatusError(429, headers={"Retry-After": "5"})

        slept: list[float] = []
        with pytest.raises(ModelAcquisitionError):
            ma.acquire_with_retry(
                boom,
                model_name="m",
                action="download",
                cache_dir="/c",
                cache_state=lambda: "not cached",
                base_delay=1.0,
                sleep=slept.append,
            )
        assert slept == [5.0, 5.0]  # Retry-After overrides the shorter backoff


class TestModelAcquisitionError:
    def test_message_names_model_cache_and_remedy(self):
        err = ModelAcquisitionError(
            "all-MiniLM-L6-v2",
            action="download",
            category="network",
            cache_dir="/cache",
            cache_state="not cached",
            attempts=3,
        )
        message = str(err)
        assert "all-MiniLM-L6-v2" in message
        assert "/cache" in message
        assert "not cached" in message
        assert "3 attempts" in message
        assert "indexed init" in message


class TestFetchOnnxExport:
    """The one-file top-up: present / offline / fetched, and what it records."""

    def _snapshot(self, tmp_path):
        snap = tmp_path / "snapshots" / "rev1"
        (snap / "onnx").mkdir(parents=True)
        return snap

    def test_present_needs_no_network(self, tmp_path, monkeypatch):
        snap = self._snapshot(tmp_path)
        (snap / "onnx" / "model.onnx").write_bytes(b"\x00")

        def no_network(*args, **kwargs):
            raise AssertionError("the network must not be touched")

        monkeypatch.setattr(ma, "_hub_reachable", no_network)
        assert (
            ma.fetch_onnx_export(snap, model_name="m", repo_id="org/m")
            == ma.ONNX_PRESENT
        )

    def test_offline_mode_is_not_recorded_as_a_repository_answer(
        self, tmp_path, monkeypatch, caplog
    ):
        """HF_HUB_OFFLINE is the user's declaration, so no miss marker is left."""
        import logging

        snap = self._snapshot(tmp_path)
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")

        with caplog.at_level(logging.INFO):
            outcome = ma.fetch_onnx_export(snap, model_name="m", repo_id="org/m")

        assert outcome == ma.ONNX_SKIPPED
        assert "offline mode is set" in caplog.text
        assert not (snap / ".indexed-no-onnx").exists()

    def test_fetched_lands_in_the_cached_snapshot_and_clears_the_marker(
        self, tmp_path, monkeypatch
    ):
        import os
        import time

        snap = self._snapshot(tmp_path)
        marker = snap / ".indexed-no-onnx"
        marker.touch()  # an earlier miss, now past its TTL
        stale = time.time() - ma.ONNX_MISS_TTL_SECONDS - 60
        os.utime(marker, (stale, stale))
        seen: dict[str, object] = {}

        def fake_download(**kwargs):
            seen.update(kwargs)
            (snap / "onnx" / "model.onnx").write_bytes(b"\x00")
            return str(snap)

        monkeypatch.setattr("huggingface_hub.snapshot_download", fake_download)
        monkeypatch.setattr(ma, "offline_declared", lambda: False)
        monkeypatch.setattr(ma, "_hub_reachable", lambda: True)

        outcome = ma.fetch_onnx_export(snap, model_name="m", repo_id="org/m")

        assert outcome == ma.ONNX_FETCHED
        assert seen["repo_id"] == "org/m"
        assert seen["revision"] == "rev1"  # pinned: never move refs/main
        assert seen["allow_patterns"] == list(ma.ONNX_EXPORT_PATTERNS)
        assert not (snap / ".indexed-no-onnx").exists()

    def test_a_recent_miss_is_not_probed_again(self, tmp_path, monkeypatch):
        snap = self._snapshot(tmp_path)
        (snap / ".indexed-no-onnx").touch()
        monkeypatch.setattr(
            ma, "_hub_reachable", lambda: pytest.fail("a fresh miss must not probe")
        )

        assert (
            ma.fetch_onnx_export(snap, model_name="m", repo_id="org/m")
            == ma.ONNX_SKIPPED
        )

    def test_the_repository_publishing_none_is_recorded_as_absent(
        self, tmp_path, monkeypatch, caplog
    ):
        """The export is optional: a repo without one must not be an error."""
        import logging

        snap = self._snapshot(tmp_path)
        (snap / "onnx").rmdir()
        monkeypatch.setattr(ma, "offline_declared", lambda: False)
        monkeypatch.setattr(ma, "_hub_reachable", lambda: True)
        monkeypatch.setattr("huggingface_hub.snapshot_download", lambda **kw: str(snap))

        with caplog.at_level(logging.INFO):
            outcome = ma.fetch_onnx_export(snap, model_name="m", repo_id="org/m")

        assert outcome == ma.ONNX_ABSENT
        assert "publishes no ONNX export" in caplog.text
        assert (snap / ".indexed-no-onnx").exists()


class TestHubProbeDeadline:
    """One deadline for resolution *and* connect — never per resolved address."""

    def test_a_hung_probe_returns_within_the_deadline(self, monkeypatch):
        import time

        monkeypatch.setattr(ma, "HUB_PROBE_TIMEOUT_SECONDS", 0.05)

        def hang(*args, **kwargs):
            time.sleep(2.0)  # DNS or a black-holed connect
            raise OSError("never reached")

        monkeypatch.setattr(socket, "create_connection", hang)
        started = time.perf_counter()
        assert ma._hub_reachable() is False
        assert time.perf_counter() - started < 0.5  # deadline, not the hang

    def test_a_reachable_endpoint_is_true(self, monkeypatch):
        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: _Conn())
        assert ma._hub_reachable() is True

    def test_the_probe_honours_hf_endpoint(self, monkeypatch):
        seen: list[tuple[str, int]] = []
        monkeypatch.setenv("HF_ENDPOINT", "http://localhost:8080")

        def record(address, timeout=None):
            seen.append(address)
            raise OSError("refused")

        monkeypatch.setattr(socket, "create_connection", record)
        assert ma._hub_reachable() is False
        assert seen == [("localhost", 8080)]
