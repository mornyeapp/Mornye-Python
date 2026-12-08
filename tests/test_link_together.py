"""Play together host operations and timed player cues."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mornye.core.connect.hub import reset_connect_hubs
from mornye.core.connect.link_together import LinkTogether
from mornye.core.connect.model import PlayerState, TrackRef, now_ms
from mornye.core.connect.router import LinkHostRouter


@pytest.fixture
def together():
    reset_connect_hubs()
    queue = [TrackRef(title="Alpha", artist="Ann", songId="song-a")]
    state = [
        PlayerState(
            track=queue[0],
            playing=True,
            positionMs=1200,
            durationMs=10000,
            updatedMs=now_ms(),
            queue=queue,
            index=0,
        )
    ]
    commands = []
    sent = []
    target = ["player"]
    subject = LinkTogether(
        lambda _device: (target[0], state[0]),
        lambda device, player, action, args: commands.append(
            (device, player, action, args)
        ),
        lambda device, frame: sent.append((device, frame)),
    )
    router = LinkHostRouter()
    subject.register(router)
    yield subject, router, state, commands, sent, target
    subject.close()
    reset_connect_hubs()


def test_time_reports_server_clock_and_player_state(together):
    _subject, router, _state, _commands, _sent, _target = together
    before = now_ms()
    report = router.dispatch("together/time", "GET", {}, "phone")
    assert abs(report["nowMs"] - before) < 1000
    assert report["track"]["title"] == "Alpha"
    assert report["playing"] is True
    assert report["canNudge"] is False


@pytest.mark.parametrize("role", ["leader", "follower"])
def test_start_accepts_leader_and_follower(together, role):
    _subject, router, _state, _commands, _sent, _target = together
    report = router.dispatch(
        "together/start", "POST", {"session": "s1", "role": role}, "phone"
    )
    assert report["session"] == "s1"
    assert router.dispatch("together/time", "GET", {}, "phone")["canNudge"] is False


def test_align_schedules_seek_and_play_to_active_account_player(together):
    subject, router, state, commands, _sent, target = together
    target[0] = "phone:active"
    now = now_ms()
    router.dispatch(
        "together/start", "POST", {"session": "s1", "role": "leader"}, "phone"
    )
    result = router.dispatch(
        "together/align",
        "POST",
        {
            "session": "s1",
            "rejoin": {
                "track": {"title": "Alpha", "artist": "Ann", "songId": "song-a"},
                "positionMs": 3000,
                "atMs": now + 5000,
                "playing": True,
            },
        },
        "phone",
    )
    assert result == {"found": True}
    assert [(c[2], c[3]) for c in commands] == [
        ("pause", {}),
        ("seek", {"positionMs": 3000}),
    ]
    assert all(c[1] == "phone:active" for c in commands)
    assert subject._timer is not None
    router.dispatch("together/stop", "POST", {"session": "s1"}, "phone")


def test_align_missing_song_returns_not_found(together):
    _subject, router, _state, commands, _sent, _target = together
    router.dispatch(
        "together/start", "POST", {"session": "s1", "role": "leader"}, "phone"
    )
    result = router.dispatch(
        "together/align",
        "POST",
        {
            "session": "s1",
            "rejoin": {
                "track": {"title": "Missing", "artist": "Nobody"},
                "positionMs": 0,
                "atMs": now_ms(),
                "playing": True,
            },
        },
        "phone",
    )
    assert result == {"found": False}
    assert commands[-1][2] == "pause"


def test_stop_pause_and_disconnect_end_session_without_pausing(together):
    subject, router, _state, commands, _sent, _target = together
    router.dispatch(
        "together/start", "POST", {"session": "s1", "role": "leader"}, "phone"
    )
    router.dispatch("together/stop", "POST", {"session": "s1"}, "phone")
    assert subject.active is False
    assert commands == []
    router.dispatch(
        "together/start", "POST", {"session": "s2", "role": "follower"}, "phone"
    )
    subject.disconnected("phone")
    assert subject.active is False
    assert commands == []


def test_follower_emits_state_and_action_frames(together):
    subject, router, state, _commands, sent, _target = together
    router.dispatch(
        "together/start", "POST", {"session": "s1", "role": "follower"}, "phone"
    )
    state[0] = replace(state[0], playing=False, updatedMs=now_ms())
    subject.on_change()
    assert any(
        frame["type"] == "together.action" and frame["action"] == "pause"
        for _, frame in sent
    )
    assert any(
        frame["type"] == "together.state" and frame["session"] == "s1"
        for _, frame in sent
    )


def test_invalid_nudge_is_not_applied(together):
    _subject, router, _state, commands, _sent, _target = together
    router.dispatch(
        "together/start", "POST", {"session": "s1", "role": "leader"}, "phone"
    )
    assert router.dispatch(
        "together/align",
        "POST",
        {"session": "s1", "nudge": {"factor": 1.01, "durationMs": 1000}},
        "phone",
    ) == {"ok": True}
    assert commands == []
