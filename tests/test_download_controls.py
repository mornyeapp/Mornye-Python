"""Pause, order and dropped songs for downloads already sent to the backend."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mornye.api_mixins.player_playlists import _download_track
from mornye.app import MornyeAPI, _attach_desktop_queue
from mornye.application import download_engine, metadata_service, pipeline
from mornye.core import failed_tracks, staged_queue
from mornye.core.job_queue import JobQueue, JobStatus, current_job
from mornye.core.models import DownloadResult, TrackMetadata
from mornye.webapp import ALLOWED_METHODS

PLAYLIST = "https://tidal.com/browse/playlist/x"


@pytest.fixture(autouse=True)
def _staged_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "staged-queue.json"
    monkeypatch.setattr(staged_queue, "_file", lambda: path)


def _wait(predicate, timeout: float = 10.0) -> None:
    end = time.time() + timeout
    while not predicate():
        assert time.time() < end, "timed out"
        time.sleep(0.005)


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


def _payload(*numbers: int, batch: str = "b1", **extra: Any) -> dict:
    numbers = numbers or (0, 1, 2)
    return {
        "indices": list(range(len(numbers))),
        "tracks": [_track(n).model_dump(mode="json") for n in numbers],
        "config": {"batch_id": batch},
        **extra,
    }


def _items(job_id: str, *numbers: int, batch: str = "b1") -> list[dict]:
    return [{"batch": batch, "job": job_id, "id": f"sp{n}"} for n in numbers]


class _Held:
    """A handler that claims each job's tracks as told to, and holds it."""

    def __init__(self) -> None:
        self.ran: list[int] = []
        self.release = threading.Semaphore(0)
        self.finishing = threading.Event()

    def __call__(self, payload: dict) -> None:
        job = current_job()
        assert job is not None
        job.bind(finish=self.finishing.set, stop=self.finishing.set)
        self.ran.append(payload.get("n", -1))
        assert self.release.acquire(timeout=10)


def _api(queue: JobQueue | None = None, owner: str = "") -> MornyeAPI:
    api = MornyeAPI()
    api.owner = owner
    api._download_queue = queue
    api.log = lambda *a, **k: None
    api.pushed = []
    api._push = lambda name, *args: api.pushed.append((name, args))
    return api


def _ends(api: MornyeAPI) -> list[dict]:
    return [
        args[0]
        for name, args in api.pushed
        if name == "app_download_batch_ended" and args[0]["rest"] != "running"
    ]


def test_the_web_page_may_call_the_controls() -> None:
    assert {
        "pause_downloads",
        "resume_downloads",
        "move_downloads_first",
        "drop_download_tracks",
    } <= ALLOWED_METHODS


def test_without_a_queue_the_controls_do_nothing() -> None:
    api = _api()
    assert api.pause_downloads() == {"ok": True, "changed": 0}
    assert api.resume_downloads() == {"ok": True, "changed": 0}
    assert api.move_downloads_first(["x"], []) == {"ok": True, "changed": 0}
    item = {"batch": "b1", "job": "j", "id": "sp0"}
    assert api.drop_download_tracks([item]) == {
        "ok": True,
        "changed": [],
        "late": [item],
    }


# ── Dropping songs ────────────────────────────────────────────────────


def test_a_drop_racing_the_start_is_never_both() -> None:
    held = _Held()
    queue = JobQueue(held)
    job = queue.submit("", _payload(*range(200)))
    _wait(lambda: held.ran)
    ids = [f"sp{n}" for n in range(200)]
    started: set[str] = set()
    changed: set[str] = set()

    def start() -> None:
        started.update(i for i in ids if queue._claim(job.id, i))

    def drop() -> None:
        for i in reversed(ids):
            changed.update(queue.drop_tracks(job.id, "", {i}))

    threads = [threading.Thread(target=f) for f in (start, drop)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not started & changed
    assert started | changed == set(ids)
    held.release.release()


def test_a_drop_is_taken_back_until_the_songs_turn_has_passed() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    job = queue.submit("", _payload(0, 1, 2))
    _wait(lambda: held.ran)
    assert queue._claim(job.id, "sp0")

    res = api.drop_download_tracks(_items(job.id, 0, 1, 2))
    assert [i["id"] for i in res["changed"]] == ["sp1", "sp2"]
    assert [i["id"] for i in res["late"]] == ["sp0"]
    assert not queue._claim(job.id, "sp1")

    res = api.drop_download_tracks(_items(job.id, 1, 2), False)
    assert [i["id"] for i in res["changed"]] == ["sp2"]
    assert [i["id"] for i in res["late"]] == ["sp1"]
    assert queue._claim(job.id, "sp2")
    held.release.release()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)
    assert api.drop_download_tracks(_items(job.id, 2))["changed"] == []


def test_queued_and_paused_jobs_lose_songs_and_stay_so_on_retry() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", _payload(9, batch="first"))
    waiting = queue.submit("", _payload(0, 1, 2))
    paused = queue.submit("", _payload(3, 4, batch="b2"))
    queue.pause(paused.id, "")

    # Named by batch alone, as a row the page has no job id for yet.
    res = api.drop_download_tracks(
        [{"batch": "b1", "id": "sp1"}, {"batch": "b2", "job": paused.id, "id": "sp3"}]
    )
    assert len(res["changed"]) == 2 and not res["late"]
    listed = {j["id"]: j for j in api.get_download_queue()["jobs"]}
    assert [t["id"] for t in listed[waiting.id]["tracks"]] == ["sp0", "sp2"]
    assert [t["id"] for t in listed[paused.id]["tracks"]] == ["sp4"]
    # Positions are untouched: the payload keeps every track.
    assert len(queue.get(waiting.id).payload["tracks"]) == 3

    queue.cancel(waiting.id, "")
    queue.retry(waiting.id, "")
    assert not queue._claim(waiting.id, "sp1")
    held.release.release(3)


def test_a_job_with_every_song_dropped_is_cancelled() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    api._submit_download_job(_payload(9, batch="first"))
    api._submit_download_job(_payload(0, 1))
    job = queue.list_for("")[-1]

    api.drop_download_tracks(_items(job.id, 0, 1))

    assert queue.get(job.id).status is JobStatus.CANCELLED
    [end] = _ends(api)
    assert end["results"] == {"sp0": "dropped", "sp1": "dropped"}
    assert end["rest"] == "dropped"
    held.release.release()


@pytest.mark.parametrize("paused", [False, True])
def test_undo_brings_back_a_job_the_drop_cancelled(paused) -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    api._submit_download_job(_payload(9, batch="first", n=0))
    _wait(lambda: held.ran)
    api._submit_download_job(_payload(0, 1, n=1))
    api._submit_download_job(_payload(2, batch="b2", n=2))
    _, job, after = queue.list_for("")
    if paused:
        queue.pause(job.id, "")
    api.drop_download_tracks(_items(job.id, 0, 1))
    assert len(_ends(api)) == 1

    res = api.drop_download_tracks(_items(job.id, 0), False)

    assert len(res["changed"]) == 1
    assert queue.get(job.id).status is (
        JobStatus.PAUSED if paused else JobStatus.QUEUED
    )
    assert [j.id for j in queue.in_run_order("")][1:] == [job.id, after.id]
    assert queue.get(job.id).payload["_dropped"] == ["sp1"]
    state = api.get_download_queue()
    assert "b1" in state["open"] and "ended" not in state
    # Dropped again, it is announced again.
    api.drop_download_tracks(_items(job.id, 0))
    assert len(_ends(api)) == 2
    held.release.release(3)


@pytest.mark.parametrize("how", ["cancel", "stop"])
def test_a_job_the_user_cancelled_or_stopped_is_not_revived(how) -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", _payload(9, batch="first"))
    job = queue.submit("", _payload(0))
    api.drop_download_tracks(_items(job.id, 0))
    if how == "cancel":
        queue.cancel(job.id, "")
    else:
        api.stop_all_downloads()

    assert api.drop_download_tracks(_items(job.id, 0), False)["changed"] == []
    assert queue.get(job.id).status is JobStatus.CANCELLED
    held.release.release(2)


def test_an_undone_staged_item_runs_as_a_plain_download() -> None:
    release = threading.Event()
    api = _api()
    ran: list = []

    def batch(indices, config, *, tracks_by_index, **_):
        ran.extend(t.id for t in tracks_by_index.values())

    def handler(payload):
        if payload.get("hold"):
            assert release.wait(10)
            return None
        return api.run_download_job(payload)

    api._run_download_batch = batch
    queue = api._download_queue = JobQueue(handler)
    queue.submit("", {"hold": True})
    _staged(1, 0)
    api.start_staged_items()
    api._staged_runner.join(5)
    job = queue.list_for("")[-1]
    api.drop_download_tracks(_items(job.id, 0))
    assert api.get_staged_queue()["items"] == []

    api.drop_download_tracks(_items(job.id, 0), False)
    release.set()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)
    assert ran == ["sp0"]
    assert api.get_staged_queue()["items"] == []


@pytest.mark.parametrize("stop", ["stop_all_downloads", "finish_current_downloads"])
def test_a_stop_takes_paused_and_pausing_downloads_too(stop) -> None:
    release = threading.Event()
    api = _api()
    started = threading.Event()

    def batch(indices, config, **_):
        started.set()
        assert release.wait(10)

    api._run_download_batch = batch
    queue = api._download_queue = JobQueue(api.run_download_job)
    api._submit_download_job(_payload(9))
    assert started.wait(5)
    _staged(1, 0, 1)
    api.start_staged_items()
    api._staged_runner.join(5)
    running, waiting = queue.list_for("")
    assert api.pause_downloads()["changed"] == 2

    assert getattr(api, stop)()["cancelled_pending"] == 1
    release.set()
    _wait(lambda: queue.get(running.id).status is JobStatus.DONE)

    assert queue.get(waiting.id).status is JobStatus.FAILED
    assert [e["rest"] for e in _ends(api)] == ["dropped", "dropped"]
    assert all(e["stopped"] for e in _ends(api))
    [item] = api.get_staged_queue()["items"]
    assert (item["status"], item["track_count"]) == ("pending", 2)


def test_an_account_cannot_touch_anothers_downloads() -> None:
    held = _Held()
    queue = JobQueue(held)
    queue.submit("alice", _payload(9, batch="first"))
    job = queue.submit("alice", _payload(0, 1))
    bob = _api(queue, "bob")

    assert bob.drop_download_tracks(_items(job.id, 0))["changed"] == []
    assert bob.pause_downloads()["changed"] == 0
    assert bob.move_downloads_first([job.id])["changed"] == 0
    assert "_dropped" not in queue.get(job.id).payload
    assert queue.get(job.id).status is JobStatus.QUEUED
    held.release.release(2)


def test_drops_survive_a_restart() -> None:
    kind = uuid.uuid4().hex
    held = _Held()
    before = JobQueue(held, persist=True, kind=kind)
    before.submit("", _payload(9, batch="first"))
    job = before.submit("", _payload(0, 1))
    _wait(lambda: held.ran)
    before.drop_tracks(job.id, "", {"sp0"})
    before.pause(job.id, "")

    after = JobQueue(_Held(), persist=True, kind=kind)
    assert after.get(job.id).status is JobStatus.PAUSED
    assert after.get(job.id).payload["_dropped"] == ["sp0"]
    assert not after._claim(job.id, "sp0")


# ── Through the engine ────────────────────────────────────────────────


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The whole download path, with only metadata and the transfer faked."""
    tracks = {t.external_url: t for t in map(_track, range(3))}
    run = SimpleNamespace(started=[], positions={}, on_start=lambda track: None)

    async def metadata(self, url):
        if url == PLAYLIST:
            return "Mix", list(tracks.values()), {"type": "playlist"}
        return "Album", [tracks[url]], {"type": "track"}

    async def download_one(track, output_dir, providers, opts, position=1, is_al=False):
        run.started.append(track.id)
        run.positions[track.id] = position
        run.on_start(track)
        path = Path(output_dir) / f"{track.title}.flac"
        path.write_bytes(b"x")
        return DownloadResult.ok("tidal", str(path))

    async def same(self, found):
        return found

    async def nothing(*args, **kwargs):
        return None

    async def valid(self, context):
        return context

    async def unresolved(self, request, **kwargs):
        return []

    downloader = download_engine.MornyeDownloader
    monkeypatch.setattr(metadata_service.MetadataService, "resolve", unresolved)
    monkeypatch.setattr(pipeline.ValidateStep, "execute", valid)
    monkeypatch.setattr(downloader, "_resolve_metadata_async", metadata)
    monkeypatch.setattr(downloader, "_resolve_isrc_bulk_async", same)
    monkeypatch.setattr(downloader, "_record_history_async", nothing)
    monkeypatch.setattr(
        downloader, "_with_composer_async", lambda self, t, s: same(None, t)
    )
    monkeypatch.setattr(download_engine, "download_one_async", download_one)
    monkeypatch.setattr(
        download_engine,
        "_build_providers_for_name",
        lambda name, opts: [SimpleNamespace(name=name)],
    )
    run.dir = tmp_path / "music"
    return run


def _engine_job(
    engine,
    *numbers: int,
    whole: bool,
    dropped: tuple = (),
    services: tuple | list = ("tidal",),
):
    """Runs a job through a real queue, its songs `dropped` before it starts."""
    release = threading.Event()
    api = _api()
    api.download_dir = str(engine.dir)

    def handler(payload):
        if payload.get("hold"):
            assert release.wait(10)
            return None
        return api.run_download_job(payload)

    queue = api._download_queue = JobQueue(handler)
    queue.submit("", {"hold": True})
    payload = _payload(*numbers, source_url=PLAYLIST, whole=whole)
    payload["config"] |= {"services": list(services), "lyrics": False}
    api._submit_download_job(payload)
    job = queue.list_for("")[-1]
    if dropped:
        api.drop_download_tracks(_items(job.id, *dropped))
    release.set()
    _wait(lambda: queue.get(job.id).status is not JobStatus.QUEUED)
    _wait(lambda: queue.get(job.id).status is not JobStatus.RUNNING)
    return api, queue.get(job.id)


def _m3u(engine) -> list[str]:
    [path] = engine.dir.rglob("*.m3u8")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Path(line).name for line in lines if line and not line.startswith("#")]


@pytest.mark.parametrize("whole", [True, False])
def test_a_dropped_song_is_neither_downloaded_nor_counted(engine, whole) -> None:
    api, job = _engine_job(engine, 0, 1, 2, whole=whole, dropped=(1,))

    assert sorted(engine.started) == ["sp0", "sp2"]
    [end] = _ends(api)
    assert end["results"] == {"sp0": "done", "sp1": "dropped", "sp2": "done"}
    assert job.status is JobStatus.DONE
    assert (job.completed, job.failed, job.skipped) == (2, 0, 0)
    assert failed_tracks.list_for() == []
    if whole:
        assert engine.positions == {"sp0": 1, "sp2": 3}
        assert _m3u(engine) == ["Song 0.flac", "Song 2.flac"]


def test_songs_dropped_while_the_batch_runs(engine) -> None:
    def drop_the_rest(track) -> None:
        [job] = [j for j in queue.list_for("") if j.status is JobStatus.RUNNING]
        queue.drop_tracks(job.id, "", {"sp1", "sp2"} - {track.id})

    api = _api()
    api.download_dir = str(engine.dir)
    queue = api._download_queue = JobQueue(api.run_download_job)
    engine.on_start = drop_the_rest
    payload = _payload(0, 1, 2, source_url=PLAYLIST, whole=False)
    payload["config"] |= {"services": ["tidal"], "max_concurrent_downloads": 1}
    api._submit_download_job(payload)
    _wait(lambda: _ends(api))

    assert engine.started == ["sp0"]
    assert _ends(api)[0]["results"] == {
        "sp0": "done",
        "sp1": "dropped",
        "sp2": "dropped",
    }


@pytest.mark.parametrize("whole", [True, False])
def test_a_batch_with_every_song_dropped_is_not_an_error(engine, whole) -> None:
    api = _api()
    api.download_dir = str(engine.dir)
    queue = api._download_queue = JobQueue(api.run_download_job)

    # Dropped once it runs, so the job is not cancelled but goes through.
    real = api._run_download_batch

    def run(*args, **kwargs):
        [job] = queue.list_for("")
        queue.drop_tracks(job.id, "", {"sp0", "sp1", "sp2"})
        return real(*args, **kwargs)

    api._run_download_batch = run
    if whole:
        engine.dir.joinpath("Mix").mkdir(parents=True)
        engine.dir.joinpath("Mix", "Mix.m3u8").write_text("#EXTM3U\nold.flac\n")
    payload = _payload(0, 1, 2, source_url=PLAYLIST, whole=whole)
    payload["config"] |= {"services": ["tidal"]}
    api._submit_download_job(payload)
    _wait(lambda: _ends(api))
    _wait(lambda: queue.list_for("")[0].status is JobStatus.DONE)

    assert engine.started == []
    finished = [a for n, a in api.pushed if n == "app_background_download_finished"]
    assert finished == [(True, 3)]
    if whole:
        assert _m3u(engine) == ["old.flac"]


def test_a_dropped_song_stays_out_of_the_next_services_pass(
    engine, monkeypatch
) -> None:
    fake = download_engine.download_one_async
    asked: list[tuple[str, str]] = []

    async def first_lacks_one(track, output_dir, providers, opts, *args):
        asked.append((providers[0].name, track.id))
        if providers[0].name == "tidal" and track.id == "sp0":
            return DownloadResult.fail("tidal", "not found")
        return await fake(track, output_dir, providers, opts, *args)

    monkeypatch.setattr(download_engine, "download_one_async", first_lacks_one)
    api, _job = _engine_job(
        engine, 0, 1, 2, whole=True, dropped=(1,), services=["tidal", "qobuz"]
    )

    assert ("qobuz", "sp0") in asked
    assert not [a for a in asked if a[1] == "sp1"]
    assert _ends(api)[0]["results"]["sp1"] == "dropped"


def test_a_dropped_song_already_on_disk_stays_in_the_m3u(engine) -> None:
    engine.dir.joinpath("Mix").mkdir(parents=True)
    engine.dir.joinpath("Mix", "Song 1 - Artist.flac").write_bytes(b"x")

    api, _job = _engine_job(engine, 0, 1, 2, whole=True, dropped=(1,))

    assert sorted(engine.started) == ["sp0", "sp2"]
    assert _ends(api)[0]["results"]["sp1"] == "dropped"
    assert _m3u(engine) == ["Song 0.flac", "Song 1 - Artist.flac", "Song 2.flac"]


# ── Staged items ──────────────────────────────────────────────────────


def _staged(n: int, *numbers: int) -> dict:
    return staged_queue.add(
        kind="album",
        title=f"Item {n}",
        tracks=[_track(i).model_dump(mode="json") for i in numbers],
    )


@pytest.mark.parametrize("running", [False, True])
def test_a_stopped_staged_item_does_not_get_dropped_songs_back(running) -> None:
    release = threading.Event()
    api = _api()
    started = threading.Event()

    def batch(indices, config, *, stop_event, **_):
        started.set()
        assert stop_event.wait(10)

    api._run_download_batch = batch

    def handler(payload):
        if payload.get("hold"):
            assert release.wait(10)
            return None
        return api.run_download_job(payload)

    queue = api._download_queue = JobQueue(handler)
    if not running:
        queue.submit("", {"hold": True})
    item = _staged(1, 0, 1, 2)
    api.start_staged_items()
    api._staged_runner.join(5)
    job = queue.list_for("")[-1]
    if running:
        assert started.wait(5)
    api.drop_download_tracks(_items(job.id, 1))
    api.stop_all_downloads()
    release.set()
    _wait(lambda: api.get_staged_queue()["items"][0]["status"] == "pending")

    stored = staged_queue.get(item["id"])
    assert [t["id"] for t in stored["tracks"]] == ["sp0", "sp2"]


def test_a_staged_item_with_every_song_dropped_is_gone() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", {"n": 0})
    _staged(1, 0)
    api.start_staged_items()
    api._staged_runner.join(5)
    api.drop_download_tracks(_items(queue.list_for("")[-1].id, 0))

    assert api.get_staged_queue()["items"] == []
    held.release.release()


# ── Pause ─────────────────────────────────────────────────────────────


def test_pause_and_resume_keep_the_order_the_running_one_first() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    first = queue.submit("", {"n": 1})
    _wait(lambda: held.ran == [1])
    ahead = queue.submit("", {"n": 2})
    queue.submit("", {"n": 3})
    queue.pause(ahead.id, "")

    assert api.pause_downloads() == {"ok": True, "changed": 2}
    assert held.finishing.is_set()
    jobs = api.get_download_queue()["jobs"]
    assert [(j["id"], j["status"], j["pausing"]) for j in jobs][0] == (
        first.id,
        "running",
        True,
    )
    assert [j["status"] for j in jobs[1:]] == ["paused", "paused"]
    held.release.release()
    _wait(lambda: queue.get(first.id).status is JobStatus.PAUSED)
    assert api.get_download_queue()["jobs"][0]["pausing"] is False

    assert api.resume_downloads() == {"ok": True, "changed": 3}
    held.release.release(3)
    _wait(lambda: all(j.status is JobStatus.DONE for j in queue.list_for("")))
    assert held.ran == [1, 1, 2, 3]


def test_resume_while_still_finishing_keeps_the_place() -> None:
    held = _Held()
    queue = JobQueue(held)
    queue.submit("", {"n": 1})
    _wait(lambda: held.ran == [1])
    queue.submit("", {"n": 2})
    assert queue.pause_all("") == 2
    assert queue.resume_all("") == 2
    held.release.release(3)
    _wait(lambda: len(held.ran) == 3)
    assert held.ran == [1, 1, 2]


def test_a_paused_staged_item_is_left_waiting() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", {"n": 0})
    _staged(1, 0)
    api.start_staged_items()
    api._staged_runner.join(5)
    api.pause_downloads()

    [item] = api.get_staged_queue()["items"]
    assert (item["status"], item["waiting"]) == ("running", True)
    held.release.release()


# ── Order ─────────────────────────────────────────────────────────────


def _numbers(queue: JobQueue, owner: str) -> list[int]:
    return [j.payload["n"] for j in queue.in_run_order(owner)]


def test_moving_first_only_trades_the_owners_own_places() -> None:
    held = _Held()
    queue = JobQueue(held)
    queue.submit("x", {"n": 0})
    _wait(lambda: held.ran)
    jobs = {
        n: queue.submit("alice" if n in (1, 3, 4) else "bob", {"n": n})
        for n in range(1, 6)
    }
    queue.pause(jobs[4].id, "alice")

    api = _api(queue, "alice")
    res = api.move_downloads_first([jobs[4].id, jobs[3].id, jobs[2].id], [])
    assert res == {"ok": True, "changed": 3}
    assert _numbers(queue, "alice") == [3, 4, 1]
    queue.resume(jobs[4].id, "alice")  # one job alone goes to the back
    assert _numbers(queue, "alice") == [3, 1, 4]
    queue.move_first("alice", {jobs[4].id})
    held.release.release(6)
    _wait(lambda: len(held.ran) == 6)
    # Bob's 2 and 5 keep their places; alice's trade among 1, 3 and the end.
    assert held.ran[1:] == [4, 2, 3, 5, 1]


def test_the_order_survives_a_restart() -> None:
    kind = uuid.uuid4().hex
    held = _Held()
    before = JobQueue(held, persist=True, kind=kind)
    before.submit("", {"n": 0})
    _wait(lambda: held.ran)
    jobs = [before.submit("", {"n": n}) for n in (1, 2, 3)]
    before.move_first("", {jobs[2].id})

    again = _Held()
    again.release.release(4)
    after = JobQueue(again, persist=True, kind=kind)
    _wait(lambda: len(again.ran) == 4)
    assert again.ran == [0, 3, 1, 2]
    assert after.get(jobs[2].id) is not None


def test_pending_staged_items_move_among_the_owners_own() -> None:
    ids = [
        staged_queue.add(kind="track", title=t, tracks=[{"title": t}], owner=o)["id"]
        for t, o in (("a1", "alice"), ("b1", "bob"), ("a2", "alice"), ("a3", "alice"))
    ]
    staged_queue.set_status(ids[0], "running")
    api = _api(owner="alice")

    assert api.move_downloads_first([], [ids[3], ids[1], ids[0]]) == {
        "ok": True,
        "changed": 2,
    }
    assert [i["title"] for i in staged_queue.list_items()] == ["a1", "b1", "a3", "a2"]


# ── Desktop ───────────────────────────────────────────────────────────


def test_the_desktop_queue_runs_batches_one_at_a_time_and_keeps_nothing() -> None:
    api = _api()
    ran: list = []
    api._run_download_batch = lambda indices, config, **_: ran.append(
        config["batch_id"]
    )
    _attach_desktop_queue(api)
    queue = api._download_queue
    assert not queue._persist and queue._max_pending_per_owner is None
    assert api.get_download_queue() == {"jobs": [], "controls": True}
    assert _api().get_download_queue()["controls"] is False
    api.current_tracks = [_track(0)]
    api.download_tracks([0], {"batch_id": "one"})
    api.download_tracks([0], {"batch_id": "two"})
    _wait(lambda: len(_ends(api)) == 2)
    assert ran == ["one", "two"]
    assert [bool(e["job"]) for e in _ends(api)] == [True, True]


def test_a_staged_item_of_a_closed_window_waits_again() -> None:
    release = threading.Event()
    api = _api()
    api._run_download_batch = lambda *a, **k: release.wait(10)
    _attach_desktop_queue(api)
    api._download_queue.submit("", _payload(9))
    item = _staged(1, 0)
    api.start_staged_items()
    api._staged_runner.join(5)
    assert staged_queue.get(item["id"])["status"] == "running"

    staged_queue.recover_interrupted()  # the next start
    stored = staged_queue.get(item["id"])
    assert stored["status"] == "pending" and "job_id" not in stored
    release.set()


def test_a_staged_item_of_a_persisted_queue_is_left_to_its_job() -> None:
    item = _staged(1, 0)
    staged_queue.set_status(item["id"], "running")
    staged_queue.set_job(item["id"], "job")
    staged_queue.recover_interrupted()
    assert staged_queue.get(item["id"])["status"] == "running"


# ── Review findings ───────────────────────────────────────────────────


def _queued_engine_api(engine) -> tuple[MornyeAPI, JobQueue, threading.Event]:
    """An API whose queue is held by a first job until the event is set."""
    release = threading.Event()
    api = _api()
    api.download_dir = str(engine.dir)

    def handler(payload):
        if payload.get("hold"):
            assert release.wait(10)
            return None
        return api.run_download_job(payload)

    queue = api._download_queue = JobQueue(handler)
    queue.submit("", {"hold": True})
    return api, queue, release


def test_a_drop_holds_when_the_payload_names_songs_by_url(engine) -> None:
    api, queue, release = _queued_engine_api(engine)
    tracks = [
        _download_track(
            {"title": f"Song {n}", "source_url": _track(n).external_url},
        )
        for n in (0, 1)
    ]
    api._start_download_job(
        {
            "indices": [0, 1],
            "tracks": tracks,
            "source_url": "",
            "config": {"services": ["tidal"]},
        }
    )
    job = queue.list_for("")[-1]
    second = _track(1).external_url
    res = api.drop_download_tracks([{"job": job.id, "id": second}])
    release.set()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)

    assert res["changed"] and engine.started == ["sp0"]
    assert _ends(api)[-1]["results"][second] == "dropped"


def test_a_claim_by_id_or_url_answers_for_the_payloads_name() -> None:
    held = _Held()
    queue = JobQueue(held)
    url = _track(0).external_url
    job = queue.submit("", {"tracks": [{"id": "", "external_url": url}]})
    _wait(lambda: held.ran)
    assert queue._claim(job.id, "engine-id", url)
    assert queue.drop_tracks(job.id, "", {url}) == set()
    held.release.release()


def test_songs_that_match_nothing_are_not_reported_dropped(engine, monkeypatch) -> None:
    others = [
        _track(n).model_copy(update={"id": f"x{n}", "external_url": f"u{n}"})
        for n in range(3)
    ]

    async def metadata(self, url):
        return "Mix", others, {"type": "playlist"}

    monkeypatch.setattr(
        download_engine.MornyeDownloader, "_resolve_metadata_async", metadata
    )
    api, queue, release = _queued_engine_api(engine)
    logged: list = []
    api.log = lambda message, *a: logged.append(message)
    payload = _payload(0, 1, 2, source_url=PLAYLIST, whole=True)
    payload["config"] |= {"services": ["tidal"]}
    api._submit_download_job(payload)
    job = queue.list_for("")[-1]
    api.drop_download_tracks(_items(job.id, 1))
    release.set()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)

    assert "sp1" not in _ends(api)[-1]["results"]
    assert any("could not be matched" in m for m in logged)


def test_pause_all_holds_what_is_submitted_later() -> None:
    held = _Held()
    queue = JobQueue(held)
    assert queue.pause_all("") == 0
    first = queue.submit("", {"n": 1})
    _wait(lambda: held.ran)
    queue.pause_all("")
    later = queue.submit("", {"n": 2})
    other = queue.submit("bob", {"n": 3})
    assert later.status is JobStatus.PAUSED and other.status is JobStatus.QUEUED
    assert queue.resume_all("") == 2
    held.release.release(4)  # the first runs again
    _wait(lambda: len(held.ran) == 4)

    queue.submit("", {"n": 4})
    _wait(lambda: held.ran[-1] == 4)
    queue.pause_all("")
    queue.cancel_pending("")
    assert queue.submit("", {"n": 5}).status is JobStatus.QUEUED
    queue.pause_all("")
    for job in queue.list_for(""):
        if job.status in (JobStatus.RUNNING, JobStatus.PAUSED, JobStatus.QUEUED):
            queue.cancel(job.id, "")
    held.release.release(3)
    _wait(lambda: queue.get(first.id).status is JobStatus.DONE)
    _wait(lambda: not any(j.status is JobStatus.RUNNING for j in queue.list_for("")))
    assert queue.submit("", {"n": 6}).status is not JobStatus.PAUSED


def test_a_phone_pause_does_not_hold_new_downloads() -> None:
    held = _Held()
    queue = JobQueue(held)
    queue.submit("", {"n": 1})
    waiting = queue.submit("", {"n": 2})
    queue.pause(waiting.id, "")
    assert queue.submit("", {"n": 3}).status is JobStatus.QUEUED
    held.release.release(3)


def test_dropping_thousands_of_songs_by_batch_is_quick() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", {"n": 0})
    ids = [f"t{n}" for n in range(11_000)]
    job = queue.submit(
        "", {"tracks": [{"id": i} for i in ids], "config": {"batch_id": "big"}}
    )
    items = [{"batch": "big", "id": i} for i in ids[1:]]

    started = time.monotonic()
    assert len(api.drop_download_tracks(items)["changed"]) == 10_999
    assert not any(queue._claim(job.id, i) for i in ids[1:])
    assert time.monotonic() - started < 2  # was several seconds
    held.release.release(2)


@pytest.mark.parametrize("mid_run", [False, True])
def test_a_dropped_song_is_not_looked_up(engine, monkeypatch, mid_run) -> None:
    looked: list[str] = []

    async def composer(self, track, semaphore):
        looked.append(track.id)
        return track

    monkeypatch.setattr(
        download_engine.MornyeDownloader, "_with_composer_async", composer
    )
    api, queue, release = _queued_engine_api(engine)
    payload = _payload(0, 1, 2, source_url=PLAYLIST, whole=False)
    payload["config"] |= {"services": ["tidal"], "max_concurrent_downloads": 1}
    api._submit_download_job(payload)
    job = queue.list_for("")[-1]
    if mid_run:
        engine.on_start = lambda _t: queue.drop_tracks(job.id, "", {"sp2"})
    else:
        api.drop_download_tracks(_items(job.id, 2))
    release.set()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)

    assert looked == ["sp0", "sp1"]
    assert _ends(api)[-1]["results"]["sp2"] == "dropped"


def test_retrying_a_finished_staged_item_leaves_dropped_songs_out() -> None:
    release = threading.Event()
    api = _api()
    api._run_download_batch = lambda *a, **k: release.wait(10)
    queue = api._download_queue = JobQueue(api.run_download_job)
    item = _staged(1, 0, 1, 2)
    api.start_staged_items()
    api._staged_runner.join(5)
    job = queue.list_for("")[-1]
    api.drop_download_tracks(_items(job.id, 1))
    release.set()
    _wait(lambda: api.get_staged_queue()["items"][0]["status"] == "done")

    # Finished: still matched to its job, and counted as it was.
    stored = staged_queue.get(item["id"])
    assert (stored["job_id"], stored["track_count"]) == (job.id, 3)
    assert "dropped" not in api.get_staged_queue()["items"][0]
    api.retry_staged_items([item["id"]])
    stored = staged_queue.get(item["id"])
    assert [t["id"] for t in stored["tracks"]] == ["sp0", "sp2"]
    assert stored["status"] == "pending" and "job_id" not in stored


def _paused_after_first_song(staged: bool = False):
    """A job that downloaded sp0 and was then paused."""
    api = _api()
    started = threading.Event()

    def batch(indices, config, *, finish_event, **_):
        assert current_job().claim_track("sp0")
        started.set()
        assert finish_event.wait(10)

    api._run_download_batch = batch
    queue = api._download_queue = JobQueue(api.run_download_job)
    if staged:
        _staged(1, 0, 1)
        api.start_staged_items()
        api._staged_runner.join(5)
    else:
        api._submit_download_job(_payload(0, 1))
    assert started.wait(5)
    job = queue.list_for("")[0]
    api.pause_downloads()
    _wait(lambda: queue.get(job.id).status is JobStatus.PAUSED)
    return api, queue, job


@pytest.mark.parametrize("how", ["stop", "cancel"])
def test_a_job_paused_after_running_announces_its_end(how) -> None:
    api, queue, job = _paused_after_first_song()
    assert queue.get(job.id).started_at is None
    if how == "stop":
        api.stop_all_downloads()
    else:
        queue.cancel(job.id, "")

    assert [e["rest"] for e in _ends(api)] == ["paused", "dropped"]
    assert [e["rest"] for e in api.get_download_queue()["ended"]] == ["dropped"]


@pytest.mark.parametrize("staged", [False, True])
def test_dropping_the_rest_of_a_paused_job_ends_it_as_done(staged) -> None:
    api, queue, job = _paused_after_first_song(staged)

    api.drop_download_tracks(_items(job.id, 1))

    ended = queue.get(job.id)
    assert (ended.status, ended.error) == (JobStatus.DONE, None)
    end = _ends(api)[-1]
    assert (end["rest"], end["results"]) == ("dropped", {"sp1": "dropped"})
    if staged:
        [item] = api.get_staged_queue()["items"]
        assert (item["status"], item["error"]) == ("done", "")

    assert api.drop_download_tracks(_items(job.id, 1), False)["changed"]
    assert queue.get(job.id).status is JobStatus.PAUSED


def test_songs_dropped_before_the_batch_are_not_among_its_sources(
    engine, monkeypatch
) -> None:
    """A list from no link: the service would look every source up first."""
    asked: list[str] = []

    async def resolve(self, request, **kwargs):
        asked.extend(request.sources)
        return []

    monkeypatch.setattr(metadata_service.MetadataService, "resolve", resolve)
    api, queue, release = _queued_engine_api(engine)
    payload = _payload(0, 1, 2)
    payload["config"] |= {"services": ["tidal"]}
    api._submit_download_job(payload)
    job = queue.list_for("")[-1]
    api.drop_download_tracks(_items(job.id, 1))
    release.set()
    _wait(lambda: queue.get(job.id).status is JobStatus.DONE)

    assert asked == [_track(0).external_url, _track(2).external_url]


def _finish(job, n: int, outcome: str = "done") -> None:
    """One song claimed and over, as a running batch reports it."""
    assert job.claim_track(f"sp{n}")
    result = SimpleNamespace(success=outcome != "failed", skipped=outcome == "skipped")
    job.track_finished(result, _track(n))


def _listed(api: MornyeAPI) -> list[str]:
    [job] = api.get_download_queue()["jobs"]
    return [t["id"] for t in job["tracks"]]


def test_finished_songs_are_no_longer_listed_until_a_retry() -> None:
    done, finish = threading.Event(), threading.Event()

    def handler(payload) -> None:
        job = current_job()
        assert job is not None
        job.bind(finish=finish.set)
        if done.is_set():
            assert finish.wait(10)
            return
        for n, outcome in enumerate(("done", "skipped", "failed")):
            _finish(job, n, outcome)
        assert job.claim_track("sp3")  # being downloaded
        done.set()
        assert finish.wait(10)

    queue = JobQueue(handler)
    api = _api(queue)
    job = queue.submit("", _payload(0, 1, 2, 3, 4))
    assert done.wait(5)
    assert _listed(api) == ["sp3", "sp4"]

    queue.pause(job.id, "")
    _wait(lambda: queue.get(job.id).status is JobStatus.PAUSED)
    assert _listed(api) == ["sp3", "sp4"]
    # A failed song tried again is waiting or downloading once more.
    assert queue._claim(job.id, "sp2")
    assert _listed(api) == ["sp2", "sp3", "sp4"]

    queue.cancel(job.id, "")
    finish.clear()
    queue.retry(job.id, "")
    assert _listed(api) == ["sp0", "sp1", "sp2", "sp3", "sp4"]
    finish.set()


def test_finished_songs_are_still_known_after_a_restart() -> None:
    kind = uuid.uuid4().hex
    done, release = threading.Event(), threading.Event()

    def handler(payload) -> None:
        job = current_job()
        assert job is not None
        job.bind(finish=lambda: None)
        _finish(job, 0)
        done.set()
        assert release.wait(10)

    before = JobQueue(handler, persist=True, kind=kind)
    job = before.submit("", _payload(0, 1))
    assert done.wait(5)
    before.pause(job.id, "")

    after = JobQueue(_Held(), persist=True, kind=kind)
    api = _api(after)
    assert _listed(api) == ["sp1"]
    res = api.drop_download_tracks(_items(job.id, 0, 1))
    assert [i["id"] for i in res["late"]] == ["sp0"]
    # What was left is dropped: the job is over, its one song done.
    assert after.get(job.id).status is JobStatus.DONE
    release.set()


@pytest.mark.parametrize("queued", [True, False])
def test_results_name_each_song_as_the_job_does(queued) -> None:
    """A player playlist sends no ids; the downloader looks them up."""
    api = _api()

    def batch(indices, config, *, outcomes, **_):
        for n in (0, 1):
            outcomes(DownloadResult.ok("tidal", "/x"), _track(n))

    api._run_download_batch = batch
    tracks = [
        _download_track({"title": "Song", "source_url": _track(n).external_url})
        for n in (0, 1)
    ]
    payload = {"indices": [0, 1], "tracks": tracks, "config": {"batch_id": "b"}}
    if queued:
        api._download_queue = JobQueue(api.run_download_job)
        api._submit_download_job(payload)
        _wait(lambda: _ends(api))
    else:
        api.run_download_job(payload)

    assert _ends(api)[0]["results"] == {
        _track(0).external_url: "done",
        _track(1).external_url: "done",
    }


@pytest.mark.parametrize("action", ["resume", "retry"])
def test_resuming_or_retrying_one_job_ends_the_hold(action) -> None:
    held = _Held()
    queue = JobQueue(held)
    failed = queue.submit("", {"n": 0})
    queue.cancel(failed.id, "")
    queue.submit("", {"n": 1})
    waiting = queue.submit("", {"n": 2})
    queue.pause_all("")
    assert queue.submit("", {"n": 3}).status is JobStatus.PAUSED

    if action == "resume":
        queue.resume(waiting.id, "")
    else:
        queue.retry(failed.id, "")

    assert queue.submit("", {"n": 4}).status is JobStatus.QUEUED
    held.release.release(9)


@pytest.mark.parametrize("staged", [False, True])
def test_a_pause_during_the_last_song_lets_the_job_end(staged) -> None:
    api = _api()
    started, go = threading.Event(), threading.Event()

    def batch(indices, config, *, finish_event, outcomes, **_):
        job = current_job()
        assert job is not None and job.claim_track("sp0")
        started.set()
        assert go.wait(10)
        result = DownloadResult.ok("tidal", "/x")
        outcomes(result, _track(0))
        job.track_finished(result, _track(0))

    api._run_download_batch = batch
    queue = api._download_queue = JobQueue(api.run_download_job)
    if staged:
        _staged(1, 0)
        api.start_staged_items()
        api._staged_runner.join(5)
    else:
        api._submit_download_job(_payload(0))
    assert started.wait(5)
    job = queue.list_for("")[0]
    api.pause_downloads()
    go.set()
    _wait(lambda: queue.get(job.id).status is not JobStatus.RUNNING)

    assert queue.get(job.id).status is JobStatus.DONE
    assert _ends(api)[0]["rest"] != "paused"
    if staged:
        [item] = api.get_staged_queue()["items"]
        assert item["status"] == "done"
    # Nothing unfinished left, so nothing is held.
    # A free worker may have picked it up already.
    assert queue.submit("", _payload(1)).status is not JobStatus.PAUSED


def test_each_listed_song_keeps_its_place_in_the_job() -> None:
    held = _Held()
    queue = JobQueue(held)
    api = _api(queue)
    queue.submit("", {"n": 0})
    job = queue.submit("", _payload(0, 1, 2))
    api.drop_download_tracks(_items(job.id, 1))

    tracks = api.get_download_queue()["jobs"][-1]["tracks"]
    assert [(t["id"], t["n"]) for t in tracks] == [("sp0", 0), ("sp2", 2)]
    held.release.release(2)
