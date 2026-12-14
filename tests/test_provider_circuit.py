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


# ---------------------------------------------------------------------------
# Every provider out: wait for one, or give up on it
# ---------------------------------------------------------------------------


def test_each_opening_in_a_row_is_counted_and_a_success_clears_them() -> None:
    clock = _Clock()
    breaker = pc.CircuitBreaker(2, 60, clock)
    breaker.failure()
    breaker.failure()
    assert breaker.openings == 1
    clock.now += 60
    breaker.allow()
    breaker.failure()
    assert breaker.openings == 2

    breaker.success()
    assert breaker.openings == 0


def test_select_waits_when_every_provider_is_out(monkeypatch) -> None:
    monkeypatch.setenv(pc.COOLDOWN_ENV, "60")
    a, b = _P("a"), _P("b")
    for _ in range(3):
        pc.record_failure("a")
        pc.record_failure("b")

    usable, wait_s, given_up = pc.select([a, b])

    assert usable == []
    assert 0 < wait_s <= 60
    assert given_up == []


def test_select_keeps_the_working_providers_as_usable_providers_does() -> None:
    broken, other = _P("ext:broken"), _P("ext:other")
    for _ in range(3):
        pc.record_failure("ext:broken")

    assert pc.select([broken, other]) == ([other], 0.0, [])


def test_select_lets_one_track_probe_and_the_others_wait(monkeypatch) -> None:
    clock = _Clock()
    breaker = pc._breakers["ext:down"] = pc.CircuitBreaker(1, 60, clock)
    breaker.failure()
    clock.now += 60
    p = _P("ext:down")

    assert pc.select([p]) == ([p], 0.0, [])
    usable, wait_s, _ = pc.select([p])
    assert usable == [] and wait_s == 60


def test_select_gives_up_after_the_openings_set_in_the_environment(
    monkeypatch,
) -> None:
    monkeypatch.setenv(pc.GIVE_UP_ENV, "2")
    clock = _Clock()
    breaker = pc._breakers["ext:down"] = pc.CircuitBreaker(1, 60, clock)
    p = _P("ext:down")
    breaker.failure()
    assert pc.select([p])[1] > 0  # once: wait

    clock.now += 60
    breaker.allow()
    breaker.failure()  # the probe fails too

    assert pc.select([p]) == ([], 0.0, ["ext:down"])


def test_a_give_up_of_zero_waits_forever(monkeypatch) -> None:
    monkeypatch.setenv(pc.GIVE_UP_ENV, "0")
    p = _P("ext:down")
    for _ in range(20):
        pc.record_failure("ext:down")

    usable, wait_s, given_up = pc.select([p])
    assert usable == [] and wait_s > 0 and given_up == []


class _Timeouts(_Down):
    """The qobuz-web of the log: every call times out after 180 s."""

    name = "ext:qobuz-web"

    def __init__(self, recover_after: int | None = None, tmp_path=None) -> None:
        super().__init__(
            "[ext:qobuz-web] NETWORK_ERROR: Timeout (180s) calling checkAvailability"
        )
        self.recover_after = recover_after
        self._dir = tmp_path

    async def download_track_async(self, metadata, output_dir, **kwargs):
        self.calls += 1
        if self.recover_after is not None and self.calls > self.recover_after:
            path = self._dir / f"{metadata.id}.flac"
            path.write_bytes(b"audio")
            return DownloadResult.ok(self.name, str(path))
        return DownloadResult.fail(self.name, self.error)


class _ProbeThenLongCooldown(_Timeouts):
    """A short cooldown lets track 4 probe without a real wait; after that
    probe the cooldown is a real one, as in production.

    Left at 0.05 s, a slow CI runner spends longer than that on each
    track, the circuit half-opens again before every one of them and each
    takes another probe (5 or 6 calls instead of 4).
    """

    async def download_track_async(self, metadata, output_dir, **kwargs):
        result = await super().download_track_async(metadata, output_dir, **kwargs)
        if self.calls == 4:
            pc._breakers[self.name].cooldown = 600.0
        return result


@pytest.fixture()
def _short_cooldown(monkeypatch):
    monkeypatch.setenv(pc.COOLDOWN_ENV, "0.05")
    monkeypatch.setattr(dl, "_CIRCUIT_POLL_S", 0.01)


def test_the_only_provider_down_is_given_up_on_instead_of_asked_every_track(
    tmp_path, _engine, _short_cooldown, monkeypatch
) -> None:
    monkeypatch.setenv(pc.GIVE_UP_ENV, "2")
    down = _ProbeThenLongCooldown()

    results = _run(tmp_path, [down], 8)

    # Three failures open it, one probe after the pause fails again: given
    # up. The other four tracks are not sent to it.
    assert down.calls == 4
    assert not any(r.success for r in results)
    assert all("not answering" in (r.error or "") for r in results[4:])


def test_a_track_waits_for_the_only_provider_and_gets_it_when_it_is_back(
    tmp_path, _engine, _short_cooldown
) -> None:
    flaky = _Timeouts(recover_after=3, tmp_path=tmp_path)

    results = _run(tmp_path, [flaky], 6)

    assert [r.success for r in results] == [False] * 3 + [True] * 3
    assert flaky.calls == 6
    assert pc.status()["ext:qobuz-web"]["openings"] == 0


def test_a_stop_ends_the_wait(tmp_path, _engine, monkeypatch) -> None:
    import threading

    monkeypatch.setenv(pc.COOLDOWN_ENV, "600")
    down = _Timeouts()
    for _ in range(3):
        pc.record_failure(down.name, down.error)
    stop = threading.Event()
    stop.set()
    opts = dl.DownloadOptions(
        output_dir=str(tmp_path), embed_lyrics=False, stop_event=stop
    )

    result = asyncio.run(
        dl.download_one_async(_track("x"), str(tmp_path), cast(Any, [down]), opts)
    )

    assert not result.success
    assert down.calls == 0


# ---------------------------------------------------------------------------
# One service per run (DownloadService): the tracks go on to the next one
# ---------------------------------------------------------------------------


class _TidalTimeouts(_Timeouts):
    name = "ext:tidal-web"


def _run_with_next(
    tmp_path: Path, providers: list, count: int, next_services: list[str]
) -> list[DownloadResult]:
    opts = dl.DownloadOptions(
        output_dir=str(tmp_path), embed_lyrics=False, next_services=next_services
    )
    return [
        asyncio.run(
            dl.download_one_async(
                _track(str(i)), str(tmp_path), cast(Any, providers), opts
            )
        )
        for i in range(count)
    ]


def test_a_failing_service_leaves_the_tracks_to_the_next_one_instead_of_waiting(
    tmp_path, _engine, monkeypatch
) -> None:
    # The Tidal of the log: its circuit opened partway through an artist,
    # and every track left waited 300 s for it although Qobuz, Deezer and
    # Amazon came after it.
    monkeypatch.setenv(pc.COOLDOWN_ENV, "600")
    down = _TidalTimeouts()

    results = _run_with_next(tmp_path, [down], 6, ["qobuz", "deezer"])

    assert down.calls == 3
    assert not any(r.success for r in results)
    assert all("left to qobuz" in (r.error or "") for r in results[3:])


def test_the_tracks_go_to_the_first_next_service_that_is_working(
    tmp_path, _engine, monkeypatch
) -> None:
    monkeypatch.setenv(pc.COOLDOWN_ENV, "600")
    for _ in range(3):
        pc.record_failure("ext:qobuz-web", "HTTP 503")
    down = _Down()
    for _ in range(3):
        pc.record_failure(down.name, down.error)

    results = _run_with_next(tmp_path, [down], 1, ["qobuz", "deezer"])

    assert down.calls == 0
    assert "left to deezer" in (results[0].error or "")


def test_it_still_waits_when_every_next_service_is_failing_too(
    tmp_path, _engine, _short_cooldown
) -> None:
    for _ in range(3):
        pc.record_failure("ext:qobuz-web", "HTTP 503")
    flaky = _TidalTimeouts(recover_after=3, tmp_path=tmp_path)
    # Its own name in the list (the same service at a lower tier) is not
    # somewhere else to go.
    flaky_name = flaky.name

    results = _run_with_next(tmp_path, [flaky], 5, ["qobuz-web", flaky_name])

    assert [r.success for r in results] == [False] * 3 + [True] * 2
