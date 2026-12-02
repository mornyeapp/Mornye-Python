"""Link file jobs are bounded, per-device and idempotent."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from mornye.core.connect.link_library_jobs import ACTIONS, LinkLibraryJobs
from mornye.core.connect.model import CommandError


class _Catalog:
    def __init__(self):
        self.index = SimpleNamespace(
            songs={
                "one": SimpleNamespace(id="one", path="/library/one.flac", title="One")
            }
        )


class _API:
    def __init__(self):
        self.saved = []

    def _is_approved_path(self, path):
        return path.startswith("/library/")

    def read_file_tags(self, path):
        assert path == "/library/one.flac"
        return {"status": "ok", "tags": {"TITLE": "One"}, "lyrics": ""}

    def save_file_tags(self, path, edits, **kwargs):
        self.saved.append((path, edits, kwargs))
        return {"status": "ok"}


def _jobs(api=None, changed=None):
    sent = []
    api = api or _API()
    jobs = LinkLibraryJobs(
        lambda device, message: sent.append((device, message)),
        lambda: ["phone"],
        lambda: "alice",
        lambda _owner: api,
        lambda: _Catalog(),
        changed or (lambda: None),
    )
    return jobs, api, sent


def _wait_done(jobs, job_id):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        snapshot = jobs.op("GET", {}, "phone")["jobs"]
        if (
            snapshot
            and snapshot[0]["id"] == job_id
            and snapshot[0]["status"]
            in {
                "completed",
                "cancelled",
            }
        ):
            return snapshot[0]
        time.sleep(0.01)
    raise AssertionError("file job did not finish")


def test_job_actions_are_limited_to_implemented_operations():
    jobs, _api, _sent = _jobs()
    try:
        assert jobs.op("GET", {}, "phone")["actions"] == list(ACTIONS)
        assert "convert" not in ACTIONS
        assert "reEnrich" not in ACTIONS
    finally:
        jobs.close()


def test_library_job_reads_metadata_and_keeps_results_private_per_device():
    jobs, _api, _sent = _jobs()
    try:
        started = jobs.op(
            "POST",
            {"id": "read-job-1", "action": "readMetadata", "songIds": ["l:one"]},
            "phone",
        )
        assert started["status"] == "queued"
        done = _wait_done(jobs, "read-job-1")
        assert done["status"] == "completed"
        assert done["results"][0]["metadata"] == {"TITLE": "One"}
        assert jobs.op("GET", {}, "another-phone")["jobs"] == []
    finally:
        jobs.close()


def test_job_id_retry_is_idempotent_and_reuse_with_new_payload_is_rejected():
    gate = threading.Event()
    jobs, _api, _sent = _jobs(changed=lambda: gate.wait(1))
    args = {
        "id": "edit-job-1",
        "action": "editMetadata",
        "songIds": ["l:one"],
        "options": {"metadata": {"title": "New"}},
    }
    try:
        first = jobs.op("POST", args, "phone")
        retry = jobs.op("POST", args, "phone")
        assert retry["id"] == first["id"]
        with pytest.raises(CommandError):
            jobs.op(
                "POST",
                {**args, "options": {"metadata": {"title": "Different"}}},
                "phone",
            )
    finally:
        gate.set()
        jobs.close()


def test_edit_metadata_uses_tag_editor_and_notifies_catalog_change():
    api = _API()
    changed = threading.Event()
    jobs, api, _sent = _jobs(api, changed.set)
    try:
        jobs.op(
            "POST",
            {
                "id": "edit-job-2",
                "action": "editMetadata",
                "songIds": ["l:one"],
                "options": {"metadata": {"title": "Updated"}},
            },
            "phone",
        )
        done = _wait_done(jobs, "edit-job-2")
        assert done["results"][0].get("error") is None
        assert api.saved[0][1] == {"TITLE": "Updated"}
        assert changed.wait(1)
    finally:
        jobs.close()


def test_invalid_catalog_ids_and_unsupported_actions_are_rejected():
    jobs, _api, _sent = _jobs()
    try:
        with pytest.raises(CommandError):
            jobs.op(
                "POST",
                {"id": "bad-job-01", "action": "convert", "songIds": ["l:one"]},
                "phone",
            )
        with pytest.raises(CommandError):
            jobs.op(
                "POST",
                {"id": "bad-job-02", "action": "delete", "songIds": ["/etc/passwd"]},
                "phone",
            )
    finally:
        jobs.close()
