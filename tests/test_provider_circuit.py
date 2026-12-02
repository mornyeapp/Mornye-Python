"""The per-provider circuit breaker (core/provider_circuit.py).

An extension whose API is down fails every track the same way, after its
own timeout. Three failures in a row take it out of the rotation for a
while, so the rest of the queue goes straight to the provider that works.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from mornye.application import download_engine as dl
from mornye.core import provider_circuit as pc
from mornye.core.models import DownloadResult, TrackMetadata


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_it_opens_after_the_threshold_and_half_opens_after_the_cooldown() -> None:
    clock = _Clock()
    breaker = pc.CircuitBreaker(3, 60, clock)

    assert not breaker.failure()
    assert not breaker.failure()
    assert breaker.state == "closed"
    assert breaker.failure()
    assert breaker.state == "open"
    assert not breaker.allow()

    clock.now += 60
    assert breaker.state == "half_open"
    assert breaker.allow()  # the one probe
    assert not breaker.allow()  # the tracks alongside it wait


def test_a_failing_probe_reopens_and_a_working_one_closes() -> None:
    clock = _Clock()
    breaker = pc.CircuitBreaker(2, 60, clock)
    breaker.failure()
    breaker.failure()
    clock.now += 60
    assert breaker.allow()

    assert breaker.failure()  # one failure is enough once it has opened
    assert breaker.state == "open"

    clock.now += 60
    assert breaker.allow()
    breaker.success()
    assert breaker.state == "closed"
    assert breaker.failures == 0


class _P:
    def __init__(self, name: str) -> None:
        self.name = name


def test_an_open_provider_is_skipped_and_the_order_kept() -> None:
    broken, other, third = _P("ext:broken"), _P("ext:other"), _P("ext:third")
    for _ in range(3):
        pc.record_failure("ext:broken", "HTTP 502")

    assert pc.usable_providers([broken, other, third]) == [other, third]
    assert pc.status()["ext:broken"]["state"] == "open"


def test_a_success_in_between_resets_the_count() -> None:
    p = _P("ext:flaky")
    pc.record_failure("ext:flaky")
    pc.record_failure("ext:flaky")
    pc.record_success("ext:flaky")
    pc.record_failure("ext:flaky")

    assert pc.usable_providers([p]) == [p]
    assert pc.status()["ext:flaky"]["failures"] == 1


def test_all_open_means_all_tried() -> None:
    a, b = _P("a"), _P("b")
    for _ in range(3):
        pc.record_failure("a")
        pc.record_failure("b")

    assert pc.usable_providers([a, b]) == [a, b]


def test_a_threshold_of_zero_turns_it_off(monkeypatch) -> None:
    monkeypatch.setenv(pc.THRESHOLD_ENV, "0")
    p = _P("ext:broken")
    for _ in range(10):
        pc.record_failure("ext:broken")

    assert pc.usable_providers([p]) == [p]
    assert pc.status() == {}


def test_the_threshold_and_cooldown_come_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv(pc.THRESHOLD_ENV, "1")
    monkeypatch.setenv(pc.COOLDOWN_ENV, "42")
    pc.record_failure("ext:once")

    status = pc.status()["ext:once"]
    assert status["state"] == "open"
    assert 0 < int(status["retry_in_s"]) <= 42


# ---------------------------------------------------------------------------
# In the download loop
# ---------------------------------------------------------------------------


def _track(track_id: str) -> TrackMetadata:
    return TrackMetadata(
        id=track_id,
        title=f"Song {track_id}",
        artists="Artist",
        album="Album",
        album_artist="Artist",
        isrc="",
        duration_ms=200000,
    )


class _Down:
    """An extension whose API is down: every track fails the same way."""

    name = "ext:down"

    def __init__(self, error: str = "HTTP 502 Bad Gateway") -> None:
        self.error = error
        self.calls = 0

    def set_progress_callback(self, cb) -> None:
        pass

    async def download_track_async(self, metadata, output_dir, **kwargs):
        self.calls += 1
        return DownloadResult.fail(self.name, self.error)


class _Works:
    name = "ext:works"

    def __init__(self, tmp_path: Path) -> None:
        self._dir = tmp_path
        self.calls = 0

    def set_progress_callback(self, cb) -> None:
        pass

    async def download_track_async(self, metadata, output_dir, **kwargs):
        self.calls += 1
        path = self._dir / f"{metadata.id}.flac"
        path.write_bytes(b"audio")
        return DownloadResult.ok(self.name, str(path))


@pytest.fixture()
def _engine(monkeypatch):
    async def no_lookup(isrc):
        return None

    monkeypatch.setattr("mornye.core.recording_guard._lookup_isrc_async", no_lookup)
    monkeypatch.setattr(dl, "_schedule_hires_check", lambda *a, **k: None)


def _run(tmp_path: Path, providers: list, count: int) -> list[DownloadResult]:
    opts = dl.DownloadOptions(output_dir=str(tmp_path), embed_lyrics=False)
    return [
        asyncio.run(
            dl.download_one_async(
                _track(str(i)), str(tmp_path), cast(Any, providers), opts
            )
        )
        for i in range(count)
    ]


def test_after_three_failures_the_queue_goes_straight_to_the_working_one(
    tmp_path, _engine
) -> None:
    down, works = _Down(), _Works(tmp_path)

    results = _run(tmp_path, [down, works], 6)

    assert all(r.success for r in results)
    assert down.calls == 3
    assert works.calls == 6


def test_not_found_does_not_count_as_broken(tmp_path, _engine) -> None:
    down, works = _Down("Track not found on this service"), _Works(tmp_path)

    _run(tmp_path, [down, works], 6)

    assert down.calls == 6
    assert pc.status().get("ext:down", {"failures": 0})["failures"] == 0


def test_open_remaining_matches_every_spelling_of_a_service(monkeypatch) -> None:
    pc.reset()
    monkeypatch.delenv(pc.THRESHOLD_ENV, raising=False)
    try:
        for _ in range(3):
            pc.record_failure("ext:deezer", "HTTP 503")
        assert pc.open_remaining("deezer") > 0
        assert pc.open_remaining("ext:deezer-web") > 0
        assert pc.open_remaining("ext:tidal-web") == 0.0
    finally:
        pc.reset()
