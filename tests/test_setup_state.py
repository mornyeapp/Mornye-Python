"""What the first run and Listen's empty state ask of the backend
(api_mixins/setup.py): every trace of an earlier use, a download folder set by
the server, and whether there is anything a scan would find."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mornye.app import MornyeAPI
from mornye.core.models import TrackMetadata
from mornye.core import (
    failed_tracks,
    history,
    network_destinations,
    session_memory,
    spoken,
    subscriptions,
)


@pytest.fixture(autouse=True)
def _scratch(tmp_path, monkeypatch):
    from mornye.extensions import registry_config

    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("MORNYE_DOWNLOAD_DIR", raising=False)
    monkeypatch.setattr(registry_config, "CONFIG_FILE", tmp_path / "registries.json")
    monkeypatch.setattr(registry_config, "ENV_FILES_TO_CHECK", ())
    monkeypatch.setattr(
        network_destinations.DESTINATIONS, "path", tmp_path / "destinations.json"
    )
    monkeypatch.setattr(session_memory, "_SESSION_FILE", tmp_path / "session.json")
    monkeypatch.setattr(history, "LEGACY_FILE", tmp_path / "recent-fetches.json")


def _api(tmp_path: Path, owner: str = "") -> Any:
    api = cast(Any, MornyeAPI())
    api.owner = owner
    api.download_dir = str(tmp_path / (owner or "music"))
    Path(api.download_dir).mkdir(parents=True, exist_ok=True)
    api._push = lambda *a: None
    return api


def _podcast(owner: str) -> None:
    state = spoken.load(owner)
    state["podcasts"] = {"https://example.invalid/feed": {"title": "A show"}}
    spoken.save(owner, state)


def _station(owner: str) -> None:
    state = spoken.load(owner)
    state["stations"] = [{"url": "https://example.invalid/live", "name": "A"}]
    spoken.save(owner, state)


def _follow(kind: str):
    def add(owner: str) -> None:
        subscriptions.add(
            f"https://example.invalid/{kind}/1", owner=owner, kind=kind, name="x"
        )

    return add


def _failed(owner: str) -> None:
    track = SimpleNamespace(
        id="t1", title="t", artists="a", model_dump=lambda mode: {"id": "t1"}
    )
    failed_tracks.record_failure(owner, track, "nope")
    assert failed_tracks.list_for(owner)


def _fetched(_owner: str) -> None:
    track = TrackMetadata(id="t1", title="t", artists="a", album="b", album_artist="a")
    history.HistoryManager().add(track)
    assert history.get_recent_fetches()


def _looked_up(_owner: str) -> None:
    session_memory._SESSION_FILE.write_text(
        '{"url_history": [{"url": "https://example.invalid/a"}]}', encoding="utf-8"
    )


def _destination(_owner: str) -> None:
    network_destinations.DESTINATIONS.save(
        {"name": "NAS", "host": "nas.invalid", "share": "music"}
    )


@pytest.mark.parametrize(
    "trace",
    [
        _follow("artist"),
        _follow("playlist"),
        _station,
        _podcast,
        _destination,
        _failed,
        _fetched,
        _looked_up,
    ],
    ids=[
        "followed-artist",
        "followed-playlist",
        "saved-station",
        "podcast",
        "network-destination",
        "failed-track",
        "fetch-history",
        "looked-up-link",
    ],
)
def test_any_earlier_trace_means_no_setup(tmp_path, trace):
    trace("")

    assert _api(tmp_path).get_setup_state()["needed"] is False


@pytest.mark.parametrize("trace", [_destination, _fetched, _looked_up])
def test_traces_without_an_owner_are_not_an_accounts(tmp_path, trace):
    trace("")

    assert _api(tmp_path, "alice").get_setup_state()["needed"] is True


def test_a_folder_set_by_the_server_cannot_be_chosen(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DOWNLOAD_DIR", str(tmp_path / "srv"))

    state = _api(tmp_path).get_setup_state()

    assert state["can_choose_folder"] is False
    assert state["folder_from_server"] is True
    monkeypatch.delenv("MORNYE_DOWNLOAD_DIR")
    assert _api(tmp_path).get_setup_state()["folder_from_server"] is False


def test_library_presence_sees_files_playlists_and_history(tmp_path):
    api = _api(tmp_path)
    nothing = {"has_files": False, "has_playlists": False, "has_history": False}
    assert api.get_library_presence() == {"status": "ok", **nothing}

    deep = Path(api.download_dir) / "Artist" / "Album"
    deep.mkdir(parents=True)
    (deep / "cover.jpg").write_bytes(b"x")
    assert api.get_library_presence()["has_files"] is False
    (deep / "song.FLAC").write_bytes(b"x")
    assert api.get_library_presence()["has_files"] is True

    api.create_player_playlist("Mine")
    assert api.get_library_presence()["has_playlists"] is True
    api.record_listening({"title": "a", "artist": "b", "ms": 1000})
    assert api.get_library_presence()["has_history"] is True


def test_the_web_build_serves_library_presence():
    from mornye.webapp import ALLOWED_METHODS

    assert "get_library_presence" in ALLOWED_METHODS
