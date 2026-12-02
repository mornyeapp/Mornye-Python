"""Reissue ISRCs accepted via MusicBrainz, and per-track bars released on return."""

from __future__ import annotations

import asyncio

import pytest

from mornye.core import musicbrainz
from mornye.core.progress import ProgressManager


@pytest.fixture(autouse=True)
def _fresh_pair_cache(monkeypatch):
    monkeypatch.setattr(musicbrainz, "_isrc_pair_cache", {})
    monkeypatch.setattr(musicbrainz, "should_skip_mb", lambda: False)
    monkeypatch.setattr(musicbrainz, "mb_skip_remaining", lambda: 0.0)
    # No waiting unless a test asks for it.
    monkeypatch.setattr(musicbrainz, "_ISRC_PAIR_WAIT_S", 0.0)


def _answer(monkeypatch, recordings=None, exc=None):
    calls = []

    async def fake_query(query: str) -> dict:
        calls.append(query)
        if exc is not None:
            raise exc
        return {"recordings": recordings or []}

    monkeypatch.setattr(musicbrainz, "_query_recordings_async", fake_query)
    return calls


def test_two_isrcs_on_one_recording_are_the_same_recording(monkeypatch) -> None:
    # Michael Bublé, "Holly Jolly Christmas": 2011 album vs 2013 deluxe.
    calls = _answer(
        monkeypatch,
        [{"title": "Holly Jolly Christmas", "isrcs": ["USRE11300228", "USRE11100705"]}],
    )
    shared = asyncio.run(
        musicbrainz.isrcs_share_recording_async("USRE11100705", "usre11300228")
    )
    assert shared is True
    assert calls == ["isrc:USRE11100705"]
    # Cached per pair, in either order.
    assert asyncio.run(
        musicbrainz.isrcs_share_recording_async("USRE11300228", "USRE11100705")
    )
    assert len(calls) == 1


def test_isrcs_on_separate_recordings_are_not_merged(monkeypatch) -> None:
    _answer(
        monkeypatch,
        [
            {"isrcs": ["USUM70504267"]},
            {"isrcs": ["USIR10300033"]},
        ],
    )
    assert (
        asyncio.run(
            musicbrainz.isrcs_share_recording_async("USUM70504267", "USIR10300033")
        )
        is False
    )


def test_an_unreachable_musicbrainz_is_unknown_not_a_match(monkeypatch) -> None:
    _answer(monkeypatch, exc=RuntimeError("offline"))
    assert (
        asyncio.run(musicbrainz.isrcs_share_recording_async("AAA111", "BBB222")) is None
    )


def test_a_pause_longer_than_the_wait_is_not_asked(monkeypatch) -> None:
    calls = _answer(monkeypatch, [{"isrcs": ["AAA111", "BBB222"]}])
    monkeypatch.setattr(musicbrainz, "mb_skip_remaining", lambda: 60.0)
    monkeypatch.setattr(musicbrainz, "_ISRC_PAIR_WAIT_S", 45.0)
    assert (
        asyncio.run(musicbrainz.isrcs_share_recording_async("AAA111", "BBB222")) is None
    )
    assert calls == []


def _no_sleep(monkeypatch) -> list[float]:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(musicbrainz.asyncio, "sleep", fake_sleep)
    return slept


def test_a_short_pause_is_waited_out_before_the_file_is_judged(monkeypatch) -> None:
    # The tag lookup's 503 a moment earlier paused MusicBrainz, and the
    # reissue check behind a downloaded 24-bit file used to give up at once.
    calls = _answer(monkeypatch, [{"isrcs": ["ITQ002400396", "ITQ002400822"]}])
    pauses = iter([12.0, 0.0])
    monkeypatch.setattr(musicbrainz, "mb_skip_remaining", lambda: next(pauses))
    monkeypatch.setattr(musicbrainz, "_ISRC_PAIR_WAIT_S", 45.0)
    slept = _no_sleep(monkeypatch)

    shared = asyncio.run(
        musicbrainz.isrcs_share_recording_async("ITQ002400396", "ITQ002400822")
    )

    assert shared is True
    assert slept == [12.0]
    assert calls == ["isrc:ITQ002400396"]


def test_a_503_is_tried_again(monkeypatch) -> None:
    answers = [RuntimeError("HTTP 503"), {"recordings": [{"isrcs": ["A1", "B2"]}]}]
    calls = []

    async def fake_query(query: str) -> dict:
        calls.append(query)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(musicbrainz, "_query_recordings_async", fake_query)
    monkeypatch.setattr(musicbrainz, "_ISRC_PAIR_WAIT_S", 45.0)
    slept = _no_sleep(monkeypatch)

    assert asyncio.run(musicbrainz.isrcs_share_recording_async("A1", "B2")) is True
    assert len(calls) == 2
    assert slept == [musicbrainz._MB_THROTTLE_COOLDOWN]


def test_a_bar_whose_total_was_overestimated_is_released_on_return(
    monkeypatch,
) -> None:
    """The extension said 89 MB, delivered 87: the bar never reaches its
    total, so only clear_item() can remove it — and a progress event still
    queued when it is called must not bring it back.
    """
    import mornye.core.progress as progress

    monkeypatch.setattr(progress, "progress_bars_enabled", lambda: True)
    monkeypatch.setattr(progress, "sink_active", lambda: False)
    ProgressManager._bars.clear()
    ProgressManager._slot_map.clear()
    ProgressManager._event_queue = None
    ProgressManager._worker_task = None
    ProgressManager._queue_loop = None

    async def scenario() -> None:
        ProgressManager.enqueue_progress("t1", "Track", 10, 89)
        await asyncio.sleep(0.01)
        assert "t1" in ProgressManager._bars
        ProgressManager.enqueue_progress("t1", "Track", 87, 89)
        ProgressManager.clear_item("t1")
        await asyncio.sleep(0.01)
        assert "t1" not in ProgressManager._bars
        await ProgressManager.clear_all()

    asyncio.run(scenario())
