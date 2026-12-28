from __future__ import annotations

from pathlib import Path

import pytest

from mornye.api_mixins.spoken import SpokenMixin
from mornye.core import podcast_downloads as pd
from mornye.core import spoken
from mornye.webapp import ALLOWED_METHODS


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))


def _episode(show: str, n: int) -> dict:
    return {
        "key": spoken.episode_key(show, f"g{n}"),
        "title": f"Episode {n}",
        "published_ms": 1_000 * n,
        "url": f"https://feed.example/{show}/{n}.mp3",
        "type": "audio/mpeg",
    }


def _state(shows=("a",), episodes=5, **auto) -> dict:
    state = spoken._empty()
    for sid in shows:
        state["podcasts"][sid] = {
            "id": sid,
            "title": f"Show {sid.upper()}",
            "feed_url": f"https://feed.example/{sid}",
            # Newest first, as parse_feed keeps them.
            "episodes": [_episode(sid, n) for n in range(episodes, 0, -1)],
        }
    state["auto_download"] = {"shows": list(shows), **auto}
    return state


def _titles(pairs) -> list[str]:
    return [e["title"] for _, e in pairs]


def test_the_newest_unplayed_episodes_are_planned():
    state = _state(keep=2)
    to_get, remove = pd.plan(state)
    assert _titles(to_get) == ["Episode 5", "Episode 4"]
    assert remove == []
    state["progress"][_episode("a", 5)["key"]] = {"played": True}
    to_get, _ = pd.plan(state)
    assert _titles(to_get) == ["Episode 4", "Episode 3"]


def test_played_and_dropped_episodes_are_removed():
    state = _state(keep=1)
    five, four = _episode("a", 5)["key"], _episode("a", 4)["key"]
    state["downloads"] = {
        five: {"path": "/x/5.mp3", "bytes": 10},
        four: {"path": "/x/4.mp3", "bytes": 10},
    }
    to_get, remove = pd.plan(state)
    assert to_get == [] and remove == [four]  # no longer among the newest 1

    state["progress"][five] = {"played": True, "updated_ms": 1_000}
    state["auto_download"]["delete_played"] = False
    _, remove = pd.plan(state)
    assert five not in remove  # heard, kept by choice

    state["auto_download"]["delete_played"] = True
    _, remove = pd.plan(state)
    assert five in remove

    # Marked played in its last 30 seconds, while it still plays: kept a while.
    state["progress"][five]["updated_ms"] = spoken.now_ms()
    _, remove = pd.plan(state)
    assert five not in remove
    _, remove = pd.plan(state, now_ms=spoken.now_ms() + pd.PLAYED_GRACE_MS)
    assert five in remove


def test_a_show_turned_off_loses_its_downloads():
    state = _state()
    key = _episode("a", 5)["key"]
    state["downloads"] = {key: {"path": "/x/5.mp3", "bytes": 10}}
    state["auto_download"]["shows"] = []
    assert pd.plan(state) == ([], [key])


def test_a_lowered_space_limit_drops_the_oldest_files_first():
    state = _state(keep=3, max_mb=50)
    big = 30 * 1024 * 1024
    keys = [_episode("a", n)["key"] for n in (5, 4, 3)]
    state["downloads"] = {
        k: {"path": f"/x/{i}.mp3", "bytes": big, "published_ms": 1000 * (5 - i)}
        for i, k in enumerate(keys)
    }
    to_get, remove = pd.plan(state)
    assert to_get == []
    assert remove == [keys[2], keys[1]]  # 90 MB → 30 MB, oldest first


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"keep": 0, "max_mb": 1}, (1, pd.MIN_MAX_MB)),
        ({"keep": 999, "max_mb": 10**9}, (pd.MAX_KEEP, pd.MAX_MAX_MB)),
        ({"keep": "x", "max_mb": True}, (pd.DEFAULT_KEEP, pd.DEFAULT_MAX_MB)),
    ],
)
def test_limits_are_kept_in_range(raw, expected):
    cfg = pd.settings({"auto_download": raw})
    assert (cfg["keep"], cfg["max_mb"]) == expected


def _fake_fetch(sizes: dict[str, int], seen: list[str]):
    def fetch(url: str, target: Path, limit: int) -> int:
        seen.append(url)
        size = sizes.get(url, 1000)
        if size > limit:
            raise spoken.SpokenError(pd._TOO_LARGE)
        target.write_bytes(b"x" * size)
        return size

    return fetch


def test_a_run_downloads_then_cleans_up(tmp_path: Path):
    spoken.save("", _state(keep=2))
    seen: list[str] = []
    result = pd.run("", tmp_path, fetcher=_fake_fetch({}, seen))
    assert result["downloaded"] == 2 and result["errors"] == []
    state = spoken.load("")
    files = sorted(Path(v["path"]).name for v in pd.downloads(state).values())
    assert len(files) == 2 and all(name.startswith("Episode") for name in files)
    assert all((tmp_path / "Podcasts" / "Show A" / n).is_file() for n in files)
    assert pd.usage(state) == {"episodes": 2, "bytes": 2000}

    # Played: removed on the next run, and the next episode takes its place.
    five = _episode("a", 5)["key"]
    old_file = Path(pd.downloads(state)[five]["path"])
    state["progress"][five] = {"played": True, "updated_ms": 1_000}
    spoken.save("", state)
    result = pd.run("", tmp_path, fetcher=_fake_fetch({}, seen))
    assert result == {"busy": False, "downloaded": 1, "removed": 1, "errors": []}
    assert not old_file.exists()
    assert pd.local_path(spoken.load(""), five) == ""


def test_the_space_limit_stops_the_downloads(tmp_path: Path):
    spoken.save("", _state(keep=5, max_mb=50))
    mb = 1024 * 1024
    sizes = {f"https://feed.example/a/{n}.mp3": 20 * mb for n in range(1, 6)}
    result = pd.run("", tmp_path, fetcher=_fake_fetch(sizes, []))
    assert result["downloaded"] == 2  # 40 MB of 50; a third would not fit
    assert pd.usage(spoken.load(""))["bytes"] == 40 * mb


def test_files_outside_the_podcasts_folder_are_never_removed(tmp_path: Path):
    outside = tmp_path / "keep-me.mp3"
    outside.write_bytes(b"x")
    state = _state()
    state["auto_download"]["shows"] = []
    state["downloads"] = {"podcast:a:zz": {"path": str(outside), "bytes": 1}}
    spoken.save("", state)
    pd.run("", tmp_path / "lib", fetcher=_fake_fetch({}, []))
    assert outside.exists()
    assert pd.downloads(spoken.load("")) == {}


class _Api(SpokenMixin):
    owner = ""

    def __init__(self, base: Path) -> None:
        self.download_dir = str(base)
        self.started = 0

    def _podcast_download_soon(self, refresh: bool = False) -> None:
        self.started += 1


def test_the_api_keeps_choices_and_shows_downloads(tmp_path: Path):
    spoken.save("", _state(shows=("a", "b")))
    api = _Api(tmp_path)
    status = api.podcast_set_auto_download("b", False)
    assert status["shows"] == ["a"] and api.started == 1
    assert api.podcast_set_auto_download("zz", True)["status"] == "error"
    status = api.podcast_set_download_limits(keep=999, max_mb=200, delete_played=False)
    assert (status["keep"], status["max_mb"], status["delete_played"]) == (
        pd.MAX_KEEP,
        200,
        False,
    )
    assert status["folder"] == str(tmp_path / "Podcasts")

    target = tmp_path / "Podcasts" / "ep.mp3"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    state = spoken.load("")
    key = _episode("a", 5)["key"]
    state["downloads"] = {key: {"path": str(target), "bytes": 1}}
    spoken.save("", state)
    show = api.podcast_show("a")["show"]
    assert show["auto_download"] is True
    assert show["episodes"][0]["local_path"] == str(target)
    assert show["episodes"][1]["local_path"] == ""
    summary = {p["id"]: p for p in api.spoken_status()["podcasts"]}
    assert summary["a"]["auto_download"] and not summary["b"]["auto_download"]


def test_the_methods_reach_the_page():
    assert {
        "podcast_downloads_status",
        "podcast_set_auto_download",
        "podcast_set_download_limits",
        "podcast_download_now",
    } <= ALLOWED_METHODS


@pytest.mark.parametrize("how", ["unfollow", "off"])
def test_the_files_go_at_once_even_while_a_run_is_on(tmp_path, monkeypatch, how):
    class Api(SpokenMixin):
        download_dir = str(tmp_path)

    episode = pd.folder(tmp_path) / "Show A" / "5.mp3"
    episode.parent.mkdir(parents=True)
    episode.write_bytes(b"x")
    state = _state()
    state["downloads"] = {
        _episode("a", 5)["key"]: {"path": str(episode), "bytes": 1, "show_id": "a"}
    }
    spoken.save("", state)
    # A run is on: the background removal cannot start.
    monkeypatch.setattr(Api, "_podcast_running", lambda self: True)
    if how == "unfollow":
        Api().podcast_unfollow("a")
    else:
        Api().podcast_set_auto_download("a", False)
    saved = spoken.load("")
    assert not episode.exists()
    assert saved["downloads"] == {}
    assert pd.settings(saved)["shows"] == []
