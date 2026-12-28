"""Tests for core/job_queue.py (--web-multiuser's queued downloads)."""

from __future__ import annotations

import threading
import time

import pytest

from mornye.core.job_queue import JobQueue, JobStatus, current_job, QueueFullError


def _wait_until(predicate, timeout=2.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition never became true within timeout")


def test_job_runs_and_records_result():
    q = JobQueue(handler=lambda payload: payload["x"] * 2)
    job = q.submit("alice", {"x": 21})

    _wait_until(lambda: q.get(job.id).status == JobStatus.DONE)
    done = q.get(job.id)
    assert done.result == 42
    assert done.owner == "alice"
    assert done.error is None
    assert done.started_at is not None
    assert done.finished_at is not None


def test_change_listener_receives_each_owner_transition():
    changes = []
    q = JobQueue(handler=lambda payload: payload)
    q.add_change_listener(changes.append)
    job = q.submit("alice", {"x": 1})

    _wait_until(lambda: q.get(job.id).status == JobStatus.DONE)
    _wait_until(lambda: changes.count("alice") >= 3)
    assert set(changes) == {"alice"}


def test_job_failure_is_captured_not_raised():
    def handler(_payload):
        raise RuntimeError("boom")

    q = JobQueue(handler=handler)
    job = q.submit("alice", {})

    _wait_until(lambda: q.get(job.id).status == JobStatus.FAILED)
    failed = q.get(job.id)
    assert failed.error == "boom"
    assert failed.result is None


def test_jobs_run_in_submission_order_with_one_worker() -> None:
    order: list[int] = []
    lock = threading.Lock()

    def handler(payload):
        with lock:
            order.append(payload["n"])

    q = JobQueue(handler=handler, workers=1)
    jobs = [q.submit("alice", {"n": i}) for i in range(10)]

    def done() -> bool:
        return all(
            (job := q.get(j.id)) is not None and job.status == JobStatus.DONE
            for j in jobs
        )

    _wait_until(done)
    assert order == list(range(10))


def test_list_for_filters_by_owner():
    q = JobQueue(handler=lambda p: p)
    j1 = q.submit("alice", {"n": 1})
    j2 = q.submit("bob", {"n": 2})
    j3 = q.submit("alice", {"n": 3})

    _wait_until(lambda: all(q.get(j.id).status == JobStatus.DONE for j in (j1, j2, j3)))

    alice_jobs = q.list_for("alice")
    assert {j.id for j in alice_jobs} == {j1.id, j3.id}
    bob_jobs = q.list_for("bob")
    assert {j.id for j in bob_jobs} == {j2.id}


def test_list_all_is_sorted_by_creation_order():
    q = JobQueue(handler=lambda p: p)
    jobs = [q.submit("alice", {"n": i}) for i in range(5)]
    _wait_until(lambda: all(q.get(j.id).status == JobStatus.DONE for j in jobs))

    all_jobs = q.list_all()
    assert [j.id for j in all_jobs] == [j.id for j in jobs]


def test_get_unknown_job_returns_none():
    q = JobQueue(handler=lambda p: p)
    assert q.get("does-not-exist") is None


def test_job_to_dict_shape():
    q = JobQueue(handler=lambda p: p)
    job = q.submit("alice", {"url": "https://example.com"})
    _wait_until(lambda: q.get(job.id).status == JobStatus.DONE)

    d = q.get(job.id).to_dict()
    assert d["owner"] == "alice"
    assert d["status"] == "done"
    assert d["payload"] == {"url": "https://example.com"}
    assert "result" not in d  # deliberately omitted — see Job.to_dict()


def test_multiple_workers_process_concurrently():
    started = threading.Event()
    release = threading.Event()
    concurrent_count = {"value": 0, "max": 0}
    lock = threading.Lock()

    def handler(_payload):
        with lock:
            concurrent_count["value"] += 1
            concurrent_count["max"] = max(
                concurrent_count["max"], concurrent_count["value"]
            )
        started.set()
        release.wait(timeout=2.0)
        with lock:
            concurrent_count["value"] -= 1

    q = JobQueue(handler=handler, workers=3)
    jobs = [q.submit("alice", {}) for _ in range(3)]
    started.wait(timeout=2.0)
    time.sleep(0.1)  # let all 3 workers pick up a job
    release.set()

    _wait_until(lambda: all(q.get(j.id).status == JobStatus.DONE for j in jobs))
    assert concurrent_count["max"] >= 2


def _blocked_queue(**kwargs) -> tuple[JobQueue, threading.Event]:
    """A queue whose single worker is stuck on the first job until released."""
    release = threading.Event()
    queue = JobQueue(lambda _payload: release.wait(5), workers=1, **kwargs)
    return queue, release


def test_the_pending_cap_refuses_past_the_limit() -> None:
    queue, release = _blocked_queue(max_pending_per_owner=2)
    try:
        queue.submit("alice", {})  # picked up by the worker
        _wait_until(lambda: queue.list_all()[0].status is JobStatus.RUNNING)
        queue.submit("alice", {})
        queue.submit("alice", {})
        with pytest.raises(QueueFullError) as exc:
            queue.submit("alice", {})
        assert (exc.value.pending, exc.value.limit) == (2, 2)
    finally:
        release.set()


def test_no_cap_accepts_any_number_of_pending_jobs() -> None:
    """Issue #271: single-user mode has nobody to crowd out."""
    queue, release = _blocked_queue(max_pending_per_owner=None)
    try:
        for _ in range(120):
            queue.submit("me", {})
        assert len(queue.list_all()) == 120
    finally:
        release.set()


def test_a_submit_can_skip_the_pending_cap_but_not_the_quota() -> None:
    refused: list[str] = []

    def quota(owner: str) -> None:
        if owner == "over":
            refused.append(owner)
            raise RuntimeError("quota")

    queue, release = _blocked_queue(max_pending_per_owner=1, quota_check=quota)
    try:
        for _ in range(5):
            queue.submit("bob", {}, enforce_pending_limit=False)
        assert len(queue.list_all()) == 5
        with pytest.raises(RuntimeError):
            queue.submit("over", {}, enforce_pending_limit=False)
        assert refused == ["over"]
    finally:
        release.set()


def _held_queue(kind: str) -> tuple[JobQueue, threading.Event]:
    release = threading.Event()

    def handler(payload: dict) -> None:
        job = current_job()
        assert job is not None
        job.bind(stop=lambda: None, finish=lambda: None)
        release.wait(5)

    return JobQueue(handler, persist=True, kind=kind), release


@pytest.mark.parametrize(
    ("action", "status"), [("cancel", "cancelled"), ("pause", "paused")]
)
def test_a_cancel_or_pause_of_a_running_job_survives_a_crash(
    action: str, status: str
) -> None:
    queue, release = _held_queue(f"crash-{action}")
    job = queue.submit("", {"n": 1})
    _wait_until(lambda: queue.get(job.id).status is JobStatus.RUNNING)
    getattr(queue, action)(job.id, "")
    ran: list = []
    # The process "dies" here; the next one reads what was written.
    after = JobQueue(ran.append, persist=True, kind=f"crash-{action}")
    try:
        time.sleep(0.2)
        assert ran == []
        assert after.get(job.id).status.value == status
    finally:
        release.set()


def test_a_pause_taken_back_is_not_restored_as_paused() -> None:
    queue, release = _held_queue("crash-resume")
    job = queue.submit("", {"n": 1})
    _wait_until(lambda: queue.get(job.id).status is JobStatus.RUNNING)
    queue.pause(job.id, "")
    queue.resume(job.id, "")
    ran: list = []
    JobQueue(ran.append, persist=True, kind="crash-resume")
    try:
        _wait_until(lambda: ran)
        assert ran == [{"n": 1}]
    finally:
        release.set()


def test_a_job_paused_before_a_stop_resumes_without_its_marks() -> None:
    seen: list = []
    release = threading.Event()

    def handler(payload: dict) -> None:
        seen.append(dict(payload))
        job = current_job()
        assert job is not None
        job.bind(stop=lambda: None, finish=lambda: None)
        release.wait(5)

    queue = JobQueue(handler)
    job = queue.submit("", {"n": 1, "_stop_generation": 0})
    _wait_until(lambda: seen)
    queue.pause(job.id, "")
    queue.mark_stopped("")
    release.set()
    _wait_until(lambda: queue.get(job.id).status is JobStatus.PAUSED)
    queue.resume(job.id, "")
    _wait_until(lambda: len(seen) == 2)
    assert seen[1] == {"n": 1}


def test_a_stop_takes_back_a_resume_of_a_job_still_finishing() -> None:
    queue, release = _held_queue("stop-resume")
    job = queue.submit("", {"n": 1})
    _wait_until(lambda: queue.get(job.id).status is JobStatus.RUNNING)
    queue.pause(job.id, "")
    queue.resume(job.id, "")
    queue.mark_stopped("")
    assert not queue.will_run_again(job.id)
    release.set()
    _wait_until(lambda: queue.get(job.id).status is JobStatus.DONE)
