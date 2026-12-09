"""Mornye Link's ``downloads.jobs`` (core/connect/link_bridge.py) on the
persisted download queue (core/job_queue.py): whole jobs with their real
progress, pause/resume/cancel/retry per job, pushes as snapshot then deltas,
each account seeing only its own jobs, and the flat ``downloads`` list left
exactly as the apps that predate it read it."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mornye.core import db
from mornye.core.connect.hub import reset_connect_hubs
from mornye.core.connect.link_bridge import (
    DOWNLOAD_JOBS_LIMIT,
    LinkConnect,
    download_job_json,
)
from mornye.core.connect.model import CommandError
from mornye.core.job_queue import JobQueue, JobStatus, current_job

OWNER = "alice"


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition never became true within timeout")


class Handler:
    """A download handler that reports tracks and waits to be let go.

    Binds the job's stop and finish switches the way app.py does, and
    returns as soon as either is flipped, as a stopped batch does.
    """

    def __init__(self) -> None:
        self.release = threading.Event()
        self.running = threading.Event()
        self.switched: list[str] = []
        self.runs = 0

    def __call__(self, payload: dict) -> dict:
        self.runs += 1
        job = current_job()
        assert job is not None
        job.bind(
            stop=lambda: (self.switched.append("stop"), self.release.set()),
            finish=lambda: (self.switched.append("finish"), self.release.set()),
        )
        for outcome in payload.get("report") or []:
            job.track_finished(
                SimpleNamespace(
                    success=outcome != "failed", skipped=outcome == "skipped"
                ),
                None,
            )
        self.running.set()
        if payload.get("block", True):
            # A job's own gate, or the one every job shares.
            assert (payload.get("gate") or self.release).wait(5)
        return {"tracks": len(payload.get("tracks") or [])}


def _tracks(*titles, album="Album"):
    return [{"title": t, "artists": "Ann", "album": album} for t in titles]


@pytest.fixture
def setup(tmp_path):
    reset_connect_hubs()
    frames: list[tuple[str, dict]] = []
    phones: list[str] = []
    handler = Handler()
    queue = JobQueue(handler, max_pending_per_owner=None)
    bridge = LinkConnect(
        lambda device, message: frames.append((device, message)),
        lambda: list(phones),
        received_dir=lambda: tmp_path / "received",
        catalog=lambda: None,
        owner=lambda: OWNER,
    )
    bridge.configure_download_queue(
        queue, lambda _owner: SimpleNamespace(_session_id="s")
    )
    yield SimpleNamespace(
        bridge=bridge, queue=queue, handler=handler, frames=frames, phones=phones
    )
    handler.release.set()
    bridge.close()
    reset_connect_hubs()


def _op(bridge, op, method="POST", args=None, device="p1"):
    return bridge.op(op, method, args or {}, device)


def _jobs(bridge):
    return _op(bridge, "downloads", "GET", {"jobs": "1"})["jobs"]


def _job(bridge, job_id):
    return next(job for job in _jobs(bridge) if job["id"] == job_id)


def _of(frames, kind, device="p1"):
    return [m for d, m in list(frames) if d == device and m.get("type") == kind]


# ── snapshot ──────────────────────────────────────────────────────────────


def test_post_returns_the_job_and_the_snapshot_counts_real_progress(setup):
    bridge, queue, handler = setup.bridge, setup.queue, setup.handler
    # Something already running, so the request below waits its turn and
    # can be given what its handler will report.
    queue.submit(OWNER, {"tracks": _tracks("Before")})
    handler.running.wait(5)
    result = _op(
        bridge,
        "downloads",
        args={
            "tracks": [
                {"id": "t1", "name": "One", "artistName": "Ann", "albumName": "Live"},
                {"id": "t2", "name": "Two", "artistName": "Ann", "albumName": "Live"},
                {"id": "t3", "name": "Three", "artistName": "Ann", "albumName": "Live"},
            ],
            "playlistName": "Road trip",
        },
    )
    assert result["queued"] == 3
    job_id = result["job"]
    assert queue.get(job_id).owner == OWNER
    assert _job(bridge, job_id)["status"] == "queued"

    gate = threading.Event()
    with queue._lock:
        queue._jobs[job_id].payload["report"] = ["completed", "skipped"]
        queue._jobs[job_id].payload["gate"] = gate
    handler.release.set()
    _wait_until(lambda: _job(bridge, job_id)["skipped"] == 1)
    job = _job(bridge, job_id)
    assert job == {
        "id": job_id,
        "title": "Road trip",
        "kind": "playlist",
        "cover": "",
        "status": "downloading",
        "total": 3,
        "completed": 1,
        "failed": 0,
        "skipped": 1,
        "current": "Three",
        "created_at": job["created_at"],
        "finished_at": None,
        "error": None,
    }
    assert isinstance(job["created_at"], float)

    gate.set()
    _wait_until(lambda: _job(bridge, job_id)["status"] == "completed")
    done = _job(bridge, job_id)
    assert done["current"] == ""
    assert done["finished_at"] is not None


def test_jobs_are_newest_first_and_capped(setup):
    bridge = setup.bridge
    fake = SimpleNamespace(
        list_for=lambda owner: [
            SimpleNamespace(
                id=f"j{n}",
                status=JobStatus.DONE,
                payload={"tracks": _tracks(f"Song {n}")},
                created_at=float(n),
                finished_at=float(n) + 1,
                error=None,
            )
            for n in range(DOWNLOAD_JOBS_LIMIT + 20)
        ],
    )
    bridge.download_queue = fake
    jobs = _jobs(bridge)
    assert len(jobs) == DOWNLOAD_JOBS_LIMIT == 100
    assert jobs[0]["id"] == f"j{DOWNLOAD_JOBS_LIMIT + 19}"
    assert jobs[-1]["id"] == "j20"
    # A queue without counters still answers: nothing counted.
    assert jobs[0]["completed"] == 0 and jobs[0]["kind"] == "track"
    assert jobs[0]["status"] == "completed"


def test_title_kind_and_cover_come_from_the_payload():
    def job(payload):
        return download_job_json(
            SimpleNamespace(
                id="j", status=JobStatus.QUEUED, payload=payload, created_at=1.0
            )
        )

    album = job(
        {
            "tracks": [
                {"title": "A", "album": "Blue", "cover_url": "https://c/1.jpg"},
                {"title": "B", "album": "Blue"},
            ],
            "source_url": "https://open.spotify.com/album/xyz",
        }
    )
    assert (album["title"], album["kind"], album["cover"]) == (
        "Blue",
        "album",
        "https://c/1.jpg",
    )
    loose = job({"tracks": _tracks("A", "B", album="") + _tracks("C", album="X")})
    assert (loose["title"], loose["kind"]) == ("A + 2", "tracks")
    assert job({"tracks": [], "url": "https://x/y"})["title"] == "https://x/y"


# ── actions ───────────────────────────────────────────────────────────────


def test_each_action_on_a_waiting_job(setup):
    bridge, queue, handler = setup.bridge, setup.queue, setup.handler
    running = queue.submit(OWNER, {"tracks": _tracks("A")})
    handler.running.wait(5)
    waiting = queue.submit(OWNER, {"tracks": _tracks("B"), "block": False})

    paused = _op(bridge, f"downloads/{waiting.id}/pause")
    assert paused["id"] == waiting.id and paused["status"] == "paused"
    assert _op(bridge, f"downloads/{waiting.id}/pause")["status"] == "paused"
    assert _op(bridge, f"downloads/{waiting.id}/resume")["status"] == "queued"
    cancelled = _op(bridge, f"downloads/{waiting.id}/cancel")
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"] == "Cancelled."
    assert cancelled["finished_at"] is not None
    with pytest.raises(CommandError) as err:
        _op(bridge, f"downloads/{waiting.id}/pause")
    assert err.value.code == "conflict"
    retried = _op(bridge, f"downloads/{waiting.id}/retry")
    assert (retried["status"], retried["error"], retried["finished_at"]) == (
        "queued",
        None,
        None,
    )

    handler.release.set()
    _wait_until(lambda: queue.get(waiting.id).status is JobStatus.DONE)
    assert queue.get(running.id).status is JobStatus.DONE
    # A finished job without failed tracks takes none of them.
    for action in ("pause", "resume", "cancel", "retry"):
        with pytest.raises(CommandError) as err:
            _op(bridge, f"downloads/{waiting.id}/{action}")
        assert err.value.code == "conflict", action


def test_pause_and_cancel_flip_a_running_jobs_switches(setup):
    bridge, queue, handler = setup.bridge, setup.queue, setup.handler
    job = queue.submit(OWNER, {"tracks": _tracks("A", "B"), "report": ["completed"]})
    handler.running.wait(5)

    still = _op(bridge, f"downloads/{job.id}/pause")
    assert still["status"] == "downloading"
    _wait_until(lambda: queue.get(job.id).status is JobStatus.PAUSED)
    assert handler.switched == ["finish"]
    paused = _job(bridge, job.id)
    assert (paused["status"], paused["completed"], paused["finished_at"]) == (
        "paused",
        1,
        None,
    )

    handler.release.clear()
    handler.running.clear()
    assert _op(bridge, f"downloads/{job.id}/resume")["status"] == "queued"
    handler.running.wait(5)
    _op(bridge, f"downloads/{job.id}/cancel")
    _wait_until(lambda: queue.get(job.id).status is JobStatus.CANCELLED)
    assert handler.switched == ["finish", "stop"]
    assert _job(bridge, job.id)["error"] == "Cancelled."
    assert handler.runs == 2


def test_a_switch_asked_for_before_the_handler_binds_fires_on_bind(setup):
    queue = setup.queue
    seen: list[str] = []
    started = threading.Event()
    go = threading.Event()

    def handler(_payload):
        started.set()
        assert go.wait(5)
        current_job().bind(stop=lambda: seen.append("stop"))

    queue._handler = handler
    job = queue.submit(OWNER, {"tracks": _tracks("A")})
    started.wait(5)
    queue.cancel(job.id, OWNER)
    go.set()
    _wait_until(lambda: queue.get(job.id).status is JobStatus.CANCELLED)
    assert seen == ["stop"]


def test_unknown_actions_and_methods_are_refused(setup):
    bridge, queue = setup.bridge, setup.queue
    job = queue.submit(OWNER, {"tracks": _tracks("A"), "block": False})
    with pytest.raises(CommandError) as err:
        _op(bridge, f"downloads/{job.id}/delete")
    assert err.value.code == "not_found"
    with pytest.raises(CommandError) as err:
        _op(bridge, f"downloads/{job.id}/pause", "GET")
    assert err.value.code == "invalid"
    with pytest.raises(CommandError) as err:
        _op(bridge, "downloads/nope/pause")
    assert err.value.code == "not_found"
    # A queue without per-job controls has none to offer.
    setup.bridge.download_queue = SimpleNamespace(list_for=lambda _owner: [])
    with pytest.raises(CommandError) as err:
        _op(bridge, f"downloads/{job.id}/pause")
    assert err.value.code == "not_found"


# ── owners ────────────────────────────────────────────────────────────────


def test_another_accounts_job_is_not_found_and_not_listed(setup):
    bridge, queue = setup.bridge, setup.queue
    theirs = queue.submit("bob", {"tracks": _tracks("Secret"), "block": False})
    _wait_until(lambda: queue.get(theirs.id).status is JobStatus.DONE)
    with queue._lock:
        queue._jobs[theirs.id].failed = 1  # retryable, were it ours
    mine = queue.submit(OWNER, {"tracks": _tracks("Mine"), "block": False})
    _wait_until(lambda: queue.get(mine.id).status is JobStatus.DONE)
    assert [job["id"] for job in _jobs(bridge)] == [mine.id]
    for action in ("pause", "resume", "cancel", "retry"):
        with pytest.raises(CommandError) as err:
            _op(bridge, f"downloads/{theirs.id}/{action}")
        assert err.value.code == "not_found", action
    assert queue.get(theirs.id).status is JobStatus.DONE


# ── pushes ────────────────────────────────────────────────────────────────


def test_jobs_subscription_gets_a_snapshot_then_deltas(setup):
    bridge, queue, handler, frames = (
        setup.bridge,
        setup.queue,
        setup.handler,
        setup.frames,
    )
    setup.phones.extend(["p1", "p2"])
    bridge.phone_message("p1", {"type": "downloads.subscribe", "jobs": 1})
    bridge.phone_message("p2", {"type": "downloads.subscribe", "deltas": 1})
    assert _of(frames, "downloads.jobs.changed") == [
        {"type": "downloads.jobs.changed", "jobs": []}
    ]
    assert _of(frames, "downloads.changed", "p2") == [
        {"type": "downloads.changed", "items": []}
    ]

    first = queue.submit(OWNER, {"tracks": _tracks("A", "B")})
    handler.running.wait(5)
    _wait_until(
        lambda: any(
            m["jobs"] and m["jobs"][0]["status"] == "downloading"
            for m in _of(frames, "downloads.jobs.delta")
        )
    )
    frames.clear()

    second = queue.submit(OWNER, {"tracks": _tracks("C"), "block": False})
    deltas = _of(frames, "downloads.jobs.delta")
    assert len(deltas) == 1
    assert [job["id"] for job in deltas[0]["jobs"]] == [second.id]
    assert deltas[0]["removed"] == []
    assert deltas[0]["order"] == [second.id, first.id]
    # The jobs phone gets no flat frames, the flat phone no jobs frames.
    assert not _of(frames, "downloads.delta", "p1")
    assert not _of(frames, "downloads.jobs.delta", "p2")
    flat = _of(frames, "downloads.delta", "p2")
    assert flat[-1]["items"] == [
        {
            "id": f"{second.id}:0",
            "title": "C",
            "artist": "Ann",
            "status": "queued",
            "progress": 0.0,
        }
    ]

    frames.clear()
    queue._count(first.id, "completed")
    deltas = _of(frames, "downloads.jobs.delta")
    assert len(deltas) == 1 and "order" not in deltas[0]
    assert [(j["id"], j["completed"], j["current"]) for j in deltas[0]["jobs"]] == [
        (first.id, 1, "B")
    ]
    # Progress the flat list cannot show sends it nothing.
    assert not _of(frames, "downloads.delta", "p2")

    # Subscribing again (a reconnect) starts over with a snapshot.
    frames.clear()
    bridge.phone_message("p1", {"type": "downloads.subscribe", "jobs": True})
    snapshot = _of(frames, "downloads.jobs.changed")
    assert [j["id"] for j in snapshot[0]["jobs"]] == [second.id, first.id]

    # A disconnect forgets the phone's baseline.
    bridge.phone_disconnected("p1")
    assert "p1" not in bridge._download_job_baselines
    handler.release.set()


def test_flat_list_keeps_its_old_shape_and_states(setup):
    bridge, queue, handler = setup.bridge, setup.queue, setup.handler
    running = queue.submit(OWNER, {"tracks": _tracks("A"), "report": ["completed"]})
    handler.running.wait(5)
    paused = queue.submit(OWNER, {"tracks": _tracks("B")})
    queue.pause(paused.id, OWNER)
    cancelled = queue.submit(OWNER, {"tracks": _tracks("C")})
    queue.cancel(cancelled.id, OWNER)

    flat = _op(bridge, "downloads", "GET")
    assert set(flat) == {"items"}
    assert flat["items"] == [
        {
            "id": f"{running.id}:0",
            "title": "A",
            "artist": "Ann",
            "status": "downloading",
            "progress": 0.0,
        },
        # States an old app has never seen read as the nearest it knows.
        {
            "id": f"{paused.id}:0",
            "title": "B",
            "artist": "Ann",
            "status": "queued",
            "progress": 0.0,
        },
        {
            "id": f"{cancelled.id}:0",
            "title": "C",
            "artist": "Ann",
            "status": "failed",
            "progress": 0.0,
        },
    ]
    handler.release.set()


# ── announcement ──────────────────────────────────────────────────────────


def test_feature_is_announced_only_with_a_queue_that_has_controls(tmp_path):
    from mornye.link_server import LinkServer

    server = LinkServer(tmp_path / "link", advertise=False)
    try:
        features = server.announce({})["features"]
        assert "downloads" not in features and "downloads.jobs" not in features

        # A queue without per-job controls (an older embedding) keeps the
        # flat list only.
        server.connect.configure_download_queue(
            SimpleNamespace(list_for=lambda _owner: [], submit=lambda *_: None),
            lambda _owner: SimpleNamespace(_session_id="s"),
        )
        features = server.announce({})["features"]
        assert "downloads" in features and "downloads.jobs" not in features

        server.connect.configure_download_queue(
            JobQueue(lambda _payload: None),
            lambda _owner: SimpleNamespace(_session_id="s"),
        )
        features = server.announce({})["features"]
        assert {"downloads", "downloads.jobs"} <= set(features)
    finally:
        server.connect.close()


# ── the queue itself ──────────────────────────────────────────────────────


def test_progress_survives_a_restart():
    def handler(_payload):
        job = current_job()
        job.track_finished(SimpleNamespace(success=True, skipped=False))
        job.track_finished(SimpleNamespace(success=False, skipped=False))
        job.track_finished(SimpleNamespace(success=True, skipped=True))

    queue = JobQueue(handler, persist=True, kind="jobs-test")
    job = queue.submit("", {"tracks": _tracks("A", "B", "C")})
    _wait_until(lambda: queue.get(job.id).status is JobStatus.DONE)

    restored = JobQueue(lambda _payload: None, persist=True, kind="jobs-test")
    again = restored.get(job.id)
    assert again is not None and again.status is JobStatus.DONE
    assert again.progress() == {"completed": 1, "failed": 1, "skipped": 1}
    db.close_thread_connection()


def test_retry_drops_the_stop_generation_and_reruns(setup):
    queue, handler = setup.queue, setup.handler
    job = queue.submit(
        OWNER, {"tracks": _tracks("A"), "_stop_generation": 3, "block": False}
    )
    _wait_until(lambda: queue.get(job.id).status is JobStatus.DONE)
    with pytest.raises(ValueError):
        queue.retry(job.id, OWNER)
    # A finished job with failed tracks can be run again.
    with queue._lock:
        queue._jobs[job.id].failed = 1
    retried = queue.retry(job.id, OWNER)
    assert "_stop_generation" not in retried.payload
    assert retried.progress() == {"completed": 0, "failed": 0, "skipped": 0}
    _wait_until(lambda: handler.runs == 2)
    assert queue.retry("missing", OWNER) is None


def test_a_handler_that_binds_nothing_runs_to_its_end(setup):
    queue = setup.queue
    started = threading.Event()
    go = threading.Event()

    def handler(_payload):
        started.set()
        assert go.wait(5)

    queue._handler = handler
    paused = queue.submit(OWNER, {"tracks": _tracks("A")})
    started.wait(5)
    queue.pause(paused.id, OWNER)
    go.set()
    _wait_until(lambda: queue.get(paused.id).status is JobStatus.DONE)

    started.clear()
    go.clear()
    cancelled = queue.submit(OWNER, {"tracks": _tracks("B")})
    started.wait(5)
    queue.cancel(cancelled.id, OWNER)
    go.set()
    _wait_until(lambda: queue.get(cancelled.id).status is JobStatus.DONE)
