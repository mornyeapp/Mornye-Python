"""Failed tracks outlive the run, and a --web download outlives a restart.

Before, a download started from the web UI lived in a bare thread: a
container update halfway through a 1,800-track playlist lost the batch, and
nothing remembered which tracks had failed — the only way to find them again
was to run the whole playlist. These tests pin the two halves of the fix: a
download job carries its own tracks (not positions in a tracklist that is
gone after a restart), and failures stay listed until they download.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mornye.app import MornyeAPI
from mornye.core import db, failed_tracks, staged_queue
from mornye.core.job_queue import JobQueue
from mornye.core.models import DownloadResult, TrackMetadata

PLAYLIST = "https://open.spotify.com/playlist/p"


def _track(n: int) -> TrackMetadata:
    return TrackMetadata(
        id=f"sp{n}",
        title=f"Song {n}",
        artists="Artist",
        album="Album",
        album_artist="Artist",
        isrc=f"ITAAA000000{n}",
        external_url=f"https://open.spotify.com/track/sp{n}",
    )


class _RecordingQueue:
    """Stands in for the persisted JobQueue: keeps what was submitted."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    def submit(self, owner: str, payload: dict) -> None:
        self.jobs.append((owner, payload))


@pytest.fixture()
def calls(monkeypatch) -> Any:
    seen: list[dict] = []

    class FakeDownloadService:
        def __init__(self, *, provider_executor=None, **_kwargs):
            self.provider_executor = provider_executor

        async def download(self, request):
            seen.append(
                {
                    "url": list(request.sources),
                    "prefetched_tracks": dict(request.prefetched or {}),
                    "m3u_playlist_tracks": getattr(
                        getattr(self.provider_executor, "_options", None),
                        "m3u_playlist_tracks",
                        None,
                    ),
                }
            )
            return None

    monkeypatch.setattr("mornye.application.DownloadService", FakeDownloadService)
    return seen


def _api(tmp_path, tracks: int = 3) -> MornyeAPI:
    api = MornyeAPI()
    api.download_dir = str(tmp_path)
    api.current_tracks = [_track(n) for n in range(tracks)]
    api.current_url = PLAYLIST
    return api


# ── core/failed_tracks.py ─────────────────────────────────────────────────


def test_a_failure_is_listed_and_a_later_success_clears_it(tmp_path):
    hook = failed_tracks.hook(source_url=PLAYLIST)
    hook(DownloadResult.fail("tidal", "no stream"), _track(1))
    hook(DownloadResult.fail("qobuz", "not found"), _track(1))

    [item] = failed_tracks.list_for()
    assert item["title"] == "Song 1"
    assert item["attempts"] == 2
    assert item["error"] == "not found"

    target = tmp_path / "song.m4a"
    target.write_bytes(b"x")
    hook(DownloadResult.ok("tidal", str(target)), _track(1))
    assert failed_tracks.list_for() == []


def test_a_skip_means_the_track_is_there(tmp_path):
    hook = failed_tracks.hook()
    hook(DownloadResult.fail("tidal", "boom"), _track(2))
    hook(DownloadResult.skipped_result("tidal", str(tmp_path / "x.m4a")), _track(2))
    assert failed_tracks.list_for() == []


def test_each_account_has_its_own_list():
    failed_tracks.hook(owner="alice")(DownloadResult.fail("t", "e"), _track(3))
    assert len(failed_tracks.list_for("alice")) == 1
    assert failed_tracks.list_for("bob") == []


def test_retry_groups_keep_the_source_and_clear_takes_keys():
    failed_tracks.hook(source_url=PLAYLIST)(DownloadResult.fail("t", "e"), _track(4))
    tidal = "https://tidal.com/browse/playlist/b"
    failed_tracks.hook(source_url=tidal)(DownloadResult.fail("t", "e"), _track(5))

    groups = {url: tracks for url, _, tracks in failed_tracks.retry_groups()}
    assert set(groups) == {PLAYLIST, tidal}
    assert groups[PLAYLIST][0]["id"] == "sp4"

    assert failed_tracks.clear(keys=[failed_tracks.track_key(_track(4))]) == 1
    assert [i["key"] for i in failed_tracks.list_for()] == [
        failed_tracks.failure_key(failed_tracks.track_key(_track(5)), tidal)
    ]
    assert failed_tracks.clear() == 1


def test_a_track_missing_from_two_playlists_is_two_failures():
    """Issue #277: each playlist gets its own retry, folder and M3U."""
    other = "https://open.spotify.com/playlist/other"
    failed_tracks.hook(source_url=PLAYLIST, playlist_name="Top 50 - India")(
        DownloadResult.fail("t", "e"), _track(8)
    )
    failed_tracks.hook(source_url=other, playlist_name="Top 50 - Global")(
        DownloadResult.fail("t", "e"), _track(8)
    )

    groups = {name: url for url, name, _ in failed_tracks.retry_groups()}
    assert groups == {"Top 50 - India": PLAYLIST, "Top 50 - Global": other}

    # Downloaded for one playlist: the other one's failure stays.
    failed_tracks.hook(source_url=PLAYLIST)(
        DownloadResult.ok("t", "/x.flac"), _track(8)
    )
    [left] = failed_tracks.list_for()
    assert left["key"] == failed_tracks.failure_key(
        failed_tracks.track_key(_track(8)), other
    )

    # Its list key picks that one failure only.
    assert failed_tracks.clear(keys=[left["key"]]) == 1
    assert failed_tracks.list_for() == []


# ── Persisted download jobs ───────────────────────────────────────────────


def test_a_web_download_is_written_down_as_tracks_not_positions(tmp_path, calls):
    api = _api(tmp_path)
    setattr(api, "_download_queue", _RecordingQueue())

    api.download_tracks([0, 2], {"services": ["tidal"]})

    [(_, payload)] = api._download_queue.jobs
    assert calls == [], "nothing runs until the queue picks the job up"
    assert payload["indices"] == [0, 2]
    assert [t["id"] for t in payload["tracks"]] == ["sp0", "sp2"]
    assert payload["whole"] is False
    assert payload["source_url"] == PLAYLIST


def test_a_job_resumes_after_a_restart_without_the_tracklist(tmp_path, calls) -> None:
    before = _api(tmp_path)
    setattr(before, "_download_queue", _RecordingQueue())
    before.download_tracks([0, 2], {"services": ["tidal"]})
    # Exactly what the jobs table hands back to the next process.
    queue = getattr(before, "_download_queue")
    assert queue is not None
    payload = db.loads(db.dumps(queue.jobs[0][1]))

    after = MornyeAPI()  # empty tracklist, new session
    after.download_dir = str(tmp_path)
    pushed: list[tuple[str, tuple]] = []
    setattr(after, "_push", lambda name, *args: pushed.append((name, args)))
    after.run_download_job(payload)

    [call] = calls
    assert call["url"] == [
        "https://open.spotify.com/track/sp0",
        "https://open.spotify.com/track/sp2",
    ]
    assert set(call["prefetched_tracks"]) == set(call["url"])
    names = [name for name, _ in pushed]
    assert "app_background_download_finished" in names
    assert (
        "app_download_finished" not in names
    ), "a restored job must not close a batch the new page dispatched"


def test_a_followed_playlist_job_keeps_the_full_listing_for_m3u_refresh(
    tmp_path, calls
):
    api = _api(tmp_path)
    current_playlist = [_track(0), _track(1), _track(2)]
    payload = {
        "indices": [0],
        "tracks": [_track(2).model_dump(mode="json")],
        "playlist_tracks": [
            track.model_dump(mode="json") for track in current_playlist
        ],
        "source_url": PLAYLIST,
        "whole": False,
        "playlist_name": "My Playlist",
        "config": {"services": ["tidal"]},
    }

    api.run_download_job(payload)

    [call] = calls
    assert [track.id for track in call["m3u_playlist_tracks"]] == [
        "sp0",
        "sp1",
        "sp2",
    ]


def test_a_whole_playlist_resumes_as_the_playlist(tmp_path, calls):
    api = _api(tmp_path)
    setattr(api, "_download_queue", _RecordingQueue())
    api.download_tracks([0, 1, 2], {"services": ["tidal"]})
    payload = api._download_queue.jobs[0][1]
    assert payload["whole"] is True

    fresh = MornyeAPI()
    fresh.download_dir = str(tmp_path)
    fresh.run_download_job(payload)
    assert calls[-1]["url"] == [PLAYLIST]


def test_this_sessions_job_still_closes_its_own_batch(tmp_path, calls) -> None:
    api = _api(tmp_path)
    setattr(api, "_download_queue", _RecordingQueue())
    api.download_tracks([1], {"services": ["tidal"]})
    pushed: list[tuple[str, tuple]] = []
    setattr(api, "_push", lambda name, *args: pushed.append((name, args)))

    queue = getattr(api, "_download_queue")
    assert queue is not None
    api.run_download_job(queue.jobs[0][1])

    assert ("app_download_finished", (True, [1])) in pushed


def test_the_desktop_window_still_downloads_straight_away(tmp_path, calls) -> None:
    api = _api(tmp_path)  # no queue: what the desktop build gets
    api.download_tracks([0], {"services": ["tidal"]})
    deadline = time.time() + 3
    while not calls and time.time() < deadline:
        time.sleep(0.01)
    assert calls, "without a queue the batch runs as it always has"


def test_a_batchs_failures_are_listed_with_their_source(tmp_path, monkeypatch):
    class FailingDownloadService:
        def __init__(self, *, provider_executor=None, **_kwargs):
            self.provider_executor = provider_executor

        async def download(self, _request):
            options = self.provider_executor.downloader._opts
            for hook in options.post_download_hooks:
                hook(DownloadResult.fail("tidal", "no stream"), _track(1))
            return SimpleNamespace()

    monkeypatch.setattr("mornye.application.DownloadService", FailingDownloadService)
    _api(tmp_path)._download_task([1], {"services": ["tidal"]})

    [item] = failed_tracks.list_for()
    assert item["title"] == "Song 1"
    [(source, _, _)] = failed_tracks.retry_groups()
    assert source == PLAYLIST


def test_retry_submits_the_missing_tracks_as_a_background_job(monkeypatch):
    failed_tracks.hook(source_url=PLAYLIST)(DownloadResult.fail("t", "e"), _track(7))
    api = MornyeAPI()
    api._download_queue = _RecordingQueue()
    # The playlist cannot be read here, so it keeps no name.
    monkeypatch.setattr(api, "_playlist_name_for", lambda url: "")

    assert api.retry_failed_tracks({"services": ["tidal"]})["queued"] == 1

    [(_, payload)] = api._download_queue.jobs
    assert payload["whole"] is False
    assert payload["tracks"][0]["id"] == "sp7"
    assert "session" not in payload, "no open page dispatched a retry"
    # Still listed: only an actual download takes a track off the list.
    assert len(api.get_failed_tracks()["tracks"]) == 1
    assert "playlist_name" not in payload, "no playlist was recorded"


def test_a_retry_goes_back_to_the_playlist_folder_it_failed_in():
    """Issue #277: a retried playlist track landed loose, off the M3U."""
    failed_tracks.hook(source_url=PLAYLIST, playlist_name="Top 50 - India")(
        DownloadResult.fail("t", "e"), _track(8)
    )
    api = MornyeAPI()
    api._download_queue = _RecordingQueue()

    api.retry_failed_tracks({"services": ["tidal"]})

    [(_, payload)] = api._download_queue.jobs
    assert payload["playlist_name"] == "Top 50 - India"
    assert payload["whole"] is False


def test_a_failure_saved_without_its_playlist_is_retried_into_the_playlist(
    monkeypatch,
):
    """Issue #277: rows from before the fix had no playlist name, so their
    retries still landed loose. The retry now asks the playlist its name
    and keeps it on the rows."""
    failed_tracks.hook(source_url=PLAYLIST)(DownloadResult.fail("t", "e"), _track(9))
    api = MornyeAPI()
    api._download_queue = _RecordingQueue()
    asked: list[str] = []
    monkeypatch.setattr(
        api, "_playlist_name_for", lambda url: asked.append(url) or "RAP 91 Hindi"
    )

    api.retry_failed_tracks({})

    [(_, payload)] = api._download_queue.jobs
    assert payload["playlist_name"] == "RAP 91 Hindi"
    assert asked == [PLAYLIST]
    [(_, name, _tracks)] = failed_tracks.retry_groups()
    assert name == "RAP 91 Hindi", "kept, so the next retry needs no lookup"


def test_a_lookup_is_only_made_for_a_playlist(monkeypatch):
    album = "https://open.spotify.com/album/a"
    failed_tracks.hook(source_url=album)(DownloadResult.fail("t", "e"), _track(10))
    api = MornyeAPI()
    api._download_queue = _RecordingQueue()
    monkeypatch.setattr(
        api, "_playlist_name_for", lambda url: pytest.fail("albums have no folder")
    )

    api.retry_failed_tracks({})

    [(_, payload)] = api._download_queue.jobs
    assert "playlist_name" not in payload


def test_a_failure_without_a_name_keeps_the_name_already_known():
    failed_tracks.hook(source_url=PLAYLIST, playlist_name="Top 50 - India")(
        DownloadResult.fail("t", "e"), _track(11)
    )
    # The same track fails again from a run that does not know the playlist.
    failed_tracks.hook(source_url=PLAYLIST)(DownloadResult.fail("t", "e2"), _track(11))

    [(_, name, _tracks)] = failed_tracks.retry_groups()
    assert name == "Top 50 - India"


def test_is_playlist_url():
    assert failed_tracks.is_playlist_url(PLAYLIST)
    assert failed_tracks.is_playlist_url("https://music.youtube.com/playlist?list=PL1")
    assert not failed_tracks.is_playlist_url("https://open.spotify.com/album/a")
    assert not failed_tracks.is_playlist_url(
        "https://music.youtube.com/playlist?list=OLAK5uy_album"
    )


def test_a_whole_playlist_job_records_its_name_only_for_failures(tmp_path):
    api = _api(tmp_path)
    api.current_playlist_name = "Hot Hits Hindi"
    payload = api._download_job_payload([0], {})
    assert payload["collection_name"] == "Hot Hits Hindi"
    assert "playlist_name" not in payload, "would nest the folder twice"


# ── webapp.py wiring ──────────────────────────────────────────────────────


def test_single_user_web_resumes_a_job_the_last_process_left(monkeypatch) -> None:
    pytest.importorskip("fastapi")
    from mornye import webapp

    ran: list[dict] = []
    monkeypatch.setattr(
        MornyeAPI, "run_download_job", lambda self, payload: ran.append(payload)
    )
    # What the previous process left behind: its own job, running when it
    # died, next to one a multi-user run left in the same table.
    single = db.dumps({"indices": [], "session": "old"})
    multi = db.dumps({"owner": "alice", "selected_indices": [0]})
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO jobs (id, owner, payload, status, created_at, kind) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("j1", "", single, "running", 1.0, "single-user"),
                ("m1", "alice", multi, "queued", 2.0, "multiuser"),
            ],
        )

    app = webapp.create_app(token=None)

    assert app.state.download_queue is not None
    assert app.state.job_queue is None, "single-user must not look multi-user"
    deadline = time.time() + 3
    while not ran and time.time() < deadline:
        time.sleep(0.01)
    assert [payload.get("session") for payload in ran] == ["old"]
    assert app.state.download_queue.get("m1") is None, "not this queue's job"


def test_multi_user_web_leaves_single_user_jobs_alone():
    pytest.importorskip("fastapi")
    from mornye import webapp

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO jobs (id, owner, payload, status, created_at, kind) "
            "VALUES ('j1', '', ?, 'running', 1.0, 'single-user')",
            (db.dumps({"indices": [0], "tracks": [{}], "session": "old"}),),
        )

    app = webapp.create_app(token=None, multiuser=True)

    assert app.state.download_queue is None
    assert app.state.job_queue.get("j1") is None
    row = db.connection().execute("SELECT status FROM jobs WHERE id = 'j1'").fetchone()
    assert row["status"] == "running", "left for single-user mode to resume"


def test_a_key_ending_in_a_bar_names_only_the_failure_with_no_collection():
    failed_tracks.record_failure("", _track(1), "e", "")
    failed_tracks.record_failure("", _track(1), "e", "https://x/playlist/1")
    listed = {t["source_url"]: t["key"] for t in failed_tracks.list_for("")}
    exact = f"{listed['']}|"

    assert [url for url, *_ in failed_tracks.retry_batches("", [exact])] == [""]
    assert failed_tracks.clear("", [exact]) == 1
    assert [t["source_url"] for t in failed_tracks.list_for("")] == [
        "https://x/playlist/1"
    ]


# ── What the page is told about a batch ──────────────────────────────────


def _batch_api(tmp_path, monkeypatch, run):
    api = _api(tmp_path)
    pushed: list = []
    api._push = lambda name, *args: pushed.append((name, args))
    monkeypatch.setattr(api, "_run_download_batch", run)

    def ended() -> list:
        return [a[0] for n, a in pushed if n == "app_download_batch_ended"]

    return api, pushed, ended


def _payload(n: int = 3, **extra) -> dict:
    tracks = [_track(i).model_dump(mode="json") for i in range(n)]
    return {
        "indices": list(range(n)),
        "tracks": tracks,
        "config": {"batch_id": "b1"},
        **extra,
    }


def test_a_finished_batch_reports_each_track_and_drops_the_unstarted(
    tmp_path, monkeypatch
):
    def run(indices, config, *, outcomes, finish_event, **_):
        outcomes(DownloadResult.ok("t", "/a"), _track(0))
        finish_event.set()

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    api.run_download_job(_payload())
    assert ended() == [
        {"batch": "b1", "job": None, "results": {"sp0": "done"}, "rest": "dropped"}
    ]


def test_a_stopped_track_is_not_a_result_and_a_broken_batch_fails_the_rest(
    tmp_path, monkeypatch
):
    def run(indices, config, *, outcomes, stop_event, **_):
        outcomes(DownloadResult.fail("t", "x"), _track(0))
        if config.get("stop"):
            stop_event.set()
        outcomes(DownloadResult.fail("t", "stopped"), _track(1))

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    api.run_download_job(_payload())
    api.run_download_job(_payload(config={"batch_id": "b2", "stop": True}))
    assert [(e["results"], e["rest"]) for e in ended()] == [
        ({"sp0": "failed", "sp1": "failed"}, "failed"),
        ({"sp0": "failed"}, "dropped"),
    ]


def test_a_batch_cancelled_before_it_started_is_reported(tmp_path, monkeypatch):
    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="Cancelled before starting"):
        api.run_download_job(_payload(_stop_generation=99))
    assert [e["rest"] for e in ended()] == ["dropped"]


def test_finishing_a_queued_item_leaves_the_songs_it_did_not_start(
    tmp_path, monkeypatch
):
    path = tmp_path / "staged.json"
    monkeypatch.setattr(staged_queue, "_file", lambda: path)

    def run(indices, config, *, outcomes, finish_event, **_):
        outcomes(DownloadResult.ok("t", "/a"), _track(0))
        api.finish_current_downloads()

    api, _pushed, _ended = _batch_api(tmp_path, monkeypatch, run)
    api._download_queue = None
    tracks = [_track(i).model_dump(mode="json") for i in range(3)]
    staged_queue.add(kind="playlist", title="P", tracks=tracks, whole=True)
    api.start_staged_items()
    api._staged_runner.join(timeout=5)
    [item] = staged_queue.list_items()
    assert (item["status"], item["track_count"], item["whole"]) == ("pending", 2, False)
    assert [t["id"] for t in item["tracks"]] == ["sp1", "sp2"]
    # Still the playlist's folder and listing when started again.
    assert item["playlist_name"] == "P"
    assert [t["id"] for t in item["listing"]] == ["sp0", "sp1", "sp2"]


def test_a_stop_before_a_restart_does_not_cancel_the_jobs_left(tmp_path) -> None:
    release = threading.Event()
    first = JobQueue(lambda p: release.wait(5), persist=True, kind="t")
    running = first.submit("", {"_stop_generation": 3, "n": 1})
    waiting = first.submit("", {"_stop_generation": 3, "n": 2})
    seen: list = []
    second = JobQueue(lambda p: seen.append(p), persist=True, kind="t")
    deadline = time.monotonic() + 5
    while len(seen) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    release.set()
    assert [p["n"] for p in seen] == [1, 2]
    assert all("_stop_generation" not in p for p in seen)
    assert second.get(running.id) and second.get(waiting.id)


def test_a_running_job_the_user_stopped_does_not_come_back(tmp_path) -> None:
    release = threading.Event()
    first = JobQueue(lambda p: release.wait(5), persist=True, kind="s")
    job = first.submit("", {"n": 1})
    deadline = time.monotonic() + 5
    while first.get(job.id).status.value != "running":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    first.mark_stopped("")
    seen: list = []
    second = JobQueue(lambda p: seen.append(p), persist=True, kind="s")
    time.sleep(0.2)
    release.set()
    assert seen == []
    assert second.get(job.id).status.value == "cancelled"


def test_a_song_cut_off_by_stop_is_not_a_failure(tmp_path, monkeypatch) -> None:
    api = _api(tmp_path, 1)

    class Stopped:
        def __init__(self, *, provider_executor=None, stop_event=None, **_kwargs):
            self.hooks = provider_executor._options.post_download_hooks
            self.stop_event = stop_event

        async def download(self, request):
            self.stop_event.set()
            for hook in self.hooks:
                hook(DownloadResult.fail("t", "Download stopped."), _track(0))

    monkeypatch.setattr("mornye.application.DownloadService", Stopped)
    api.run_download_job(_payload(1))

    assert failed_tracks.list_for("") == []
    assert api.get_download_history()["items"] == []


def test_a_job_paused_or_cancelled_elsewhere_reaches_the_page(tmp_path) -> None:
    api = _api(tmp_path)
    pushed: list = []
    api._push = lambda name, *args: pushed.append((name, args))
    release = threading.Event()
    api._download_queue = queue = JobQueue(lambda p: release.wait(5))
    api._submit_download_job(_payload(1))
    api._submit_download_job(_payload(1, config={"batch_id": "b2"}))
    second = queue.list_for("")[-1]
    try:
        queue.pause(second.id, "")
        [_, waiting] = api.get_download_queue()["jobs"]
        assert (waiting["status"], waiting["batch"]) == ("paused", "b2")
        assert ("app_download_jobs_changed", ({},)) in pushed

        queue.cancel(second.id, "")
        ended = [a[0] for n, a in pushed if n == "app_download_batch_ended"]
        assert ended == [
            {"batch": "b2", "job": second.id, "results": {}, "rest": "dropped"}
        ]
    finally:
        release.set()


def test_a_background_batch_that_saves_nothing_still_ends(
    tmp_path, monkeypatch
) -> None:
    api = _api(tmp_path, 1)
    pushed: list = []
    api._push = lambda name, *args: pushed.append(name)

    class Nothing:
        def __init__(self, **_kwargs):
            pass

        async def download(self, request):
            return SimpleNamespace(
                success_count=0, failed=[], total=0, succeeded=[], skipped=[]
            )

    monkeypatch.setattr("mornye.application.DownloadService", Nothing)
    api.run_download_job(_payload(1))

    assert "app_background_download_finished" in pushed


def _stats_of(pushed: list) -> list:
    return [a[0] for n, a in pushed if n == "app_update_download_stats"]


def test_each_account_is_sent_only_its_own_batches(tmp_path) -> None:
    from mornye.core.loop_runner import run_sync
    from mornye.core.progress import DownloadManager, batch_tag

    manager = DownloadManager()

    def add(owner: str, batch: str, item: str, title: str) -> None:
        with batch_tag(owner, batch, None):
            run_sync(manager.reset())
            run_sync(manager.add_to_queue(item, title, "a", "b", item))
            run_sync(manager.complete_download(item, f"/music/{owner}.flac", 2.0))

    add("alice", "b1", "same", "Alice song")
    add("bob", "b2", "same", "Bob song")
    add("bob", "b3", "other", "Bob again")
    api = _api(tmp_path)
    pushed: list = []
    api._push = lambda name, *args: pushed.append((name, args))
    api.owner = "alice"
    api._push_download_stats()

    [stats] = _stats_of(pushed)
    assert [(i["track_name"], i["batch"]) for i in stats["queue"]] == [
        ("Alice song", "b1")
    ]
    assert stats["completed"] == 1
    assert stats["total_downloaded"] == 2.0
    assert [i["track_name"] for i in stats["latest_completed"]] == ["Alice song"]
    run_sync(manager.reset())


def test_a_running_batch_reports_each_track_as_it_finishes(
    tmp_path, monkeypatch
) -> None:
    seen: list = []

    def run(indices, config, *, outcomes, **_):
        outcomes(DownloadResult.ok("t", "/a"), _track(0))
        api._push_download_stats()
        api._push_download_stats()
        seen.extend(ended())

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    api.run_download_job(_payload(2))

    assert seen == [
        {"batch": "b1", "job": None, "results": {"sp0": "done"}, "rest": "running"}
    ]


def test_a_failed_network_upload_fails_the_tracks_and_lists_them(
    tmp_path, monkeypatch
) -> None:
    from mornye import application
    from mornye.core import network_destinations

    hooks: list = []

    class Backend:
        def test_connection(self) -> None:
            pass

        def upload_tree(self, *args, **kwargs):
            raise network_destinations.DestinationError("share is gone")

    class Service:
        def __init__(self, **_) -> None:
            pass

        async def download(self, request):
            staged = tmp_path / "stage" / "a.flac"
            staged.write_bytes(b"x")
            for n, result in enumerate(
                [
                    DownloadResult.ok("t", str(staged)),
                    DownloadResult.skipped_result("t", str(staged)),
                ]
            ):
                for hook in hooks:
                    await hook(result, _track(n))

    def from_options(options, **_):
        hooks.extend(options.post_download_hooks)

    (tmp_path / "stage").mkdir()
    profile = SimpleNamespace(username="u")
    destinations = network_destinations.DESTINATIONS
    monkeypatch.setattr(destinations, "get", lambda _id: profile)
    monkeypatch.setattr(destinations, "credentials", lambda *a, **k: "p")
    monkeypatch.setattr(network_destinations, "create_backend", lambda *a: Backend())
    monkeypatch.setattr(
        network_destinations,
        "create_staging_directory",
        lambda owner: tmp_path / "stage",
    )
    monkeypatch.setattr(application, "DownloadService", Service)
    monkeypatch.setattr(application.LegacyDownloadAdapter, "from_options", from_options)
    api = _api(tmp_path)
    pushed: list = []
    api._push = lambda name, *args: pushed.append((name, args))

    api.run_download_job(
        _payload(2, config={"batch_id": "b1", "network_destination_id": "d"})
    )

    [end] = [
        a[0]
        for n, a in pushed
        if n == "app_download_batch_ended" and a[0]["rest"] != "running"
    ]
    assert end["results"] == {"sp0": "failed", "sp1": "skipped"}
    [listed] = failed_tracks.list_for()
    assert listed["title"] == "Song 0"
    assert "share is gone" in listed["error"]


def test_a_staged_item_resumed_while_finishing_is_not_put_back(
    tmp_path, monkeypatch
) -> None:
    def run(indices, config, *, outcomes, **_):
        queue = api._download_queue
        [job] = queue.list_for("")
        queue.pause(job.id, "")
        queue.resume(job.id, "")

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    kept: list = []
    monkeypatch.setattr(api, "_keep_unstarted", lambda *a: kept.append(a))
    release = threading.Event()

    def handler(payload):
        result = api.run_download_job(payload)
        release.set()
        return result

    api._download_queue = JobQueue(handler)
    api._download_queue.submit("", _payload(1, staged_id="s1"))

    assert release.wait(5)
    time.sleep(0.1)
    assert kept == []
    assert ended()[0]["rest"] == "paused"


def test_only_a_stop_is_told_apart_from_one_cancel(tmp_path, monkeypatch) -> None:
    def run(indices, config, **_):
        if config["batch_id"] == "stop":
            api.stop_all_downloads()
        else:
            [job] = [j for j in queue.list_for("") if j.status.value == "running"]
            queue.cancel(job.id, "")

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    api._download_queue = queue = JobQueue(api.run_download_job)
    for name in ("cancel", "stop"):
        api._submit_download_job(
            _payload(1, config={"batch_id": name}, retry_keys=None)
        )
        count = 1 if name == "cancel" else 2
        _wait_for(lambda count=count: len(ended()) == count)

    assert [(e["rest"], e.get("stopped", False)) for e in ended()] == [
        ("dropped", False),
        ("dropped", True),
    ]


def test_a_page_that_lost_the_socket_can_ask_for_the_ends(
    tmp_path, monkeypatch
) -> None:
    release = threading.Event()

    def run(indices, config, *, outcomes, **_):
        if config["batch_id"] == "held":
            release.wait(5)
        outcomes(DownloadResult.ok("t", "/a"), _track(0))

    api, _pushed, ended = _batch_api(tmp_path, monkeypatch, run)
    api.download_tracks([0], {"batch_id": "b1"})
    _wait_for(lambda: "open" not in api.get_download_queue())
    api.download_tracks([0], {"batch_id": "held"})
    try:
        state = api.get_download_queue()
        assert state["jobs"] == []
        assert state["open"] == ["held"]
        assert state["ended"] == [e for e in ended() if e["rest"] != "running"]
    finally:
        release.set()
    _wait_for(lambda: "open" not in api.get_download_queue())
    assert "open" not in api.get_download_queue()
    for n in range(200):
        api._end_batch(f"x{n}", None, {}, "failed")
    assert len(api.get_download_queue()["ended"]) == 100


def test_jobs_ended_before_the_start_are_not_announced(tmp_path) -> None:
    api = _api(tmp_path)
    pushed: list = []
    api._push = lambda name, *args: pushed.append((name, args))
    release = threading.Event()
    api._download_queue = queue = JobQueue(lambda p: release.wait(5))
    queue.submit("", _payload(1))
    old = queue.submit("", _payload(1, config={"batch_id": "old"}))
    queue.cancel(old.id, "")
    try:
        api.get_download_queue()
        queue.submit("", _payload(1, config={"batch_id": "b3"}))
        queue.pause(queue.list_for("")[-1].id, "")
        assert not [n for n, _ in pushed if n == "app_download_batch_ended"]
    finally:
        release.set()


def _wait_for(predicate, timeout: float = 5.0) -> None:
    end = time.time() + timeout
    while time.time() < end and not predicate():
        time.sleep(0.01)
    assert predicate()
