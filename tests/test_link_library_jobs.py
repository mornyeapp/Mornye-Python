"""Link file jobs are bounded, per-device and idempotent."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.core.connect.link_library_jobs import ACTIONS, LinkLibraryJobs
from mornye.core.connect.model import CommandError

# What the job resolves song paths to: on Windows "/library" becomes
# "D:\\library", so every path the tests compare is derived from it.
LIBRARY = Path("/library").resolve()
ONE = str(LIBRARY / "one.flac")
ONE_MP3 = str(LIBRARY / "one.mp3")


class _Catalog:
    def __init__(self):
        self.index = SimpleNamespace(
            songs={"one": SimpleNamespace(id="one", path=ONE, title="One")}
        )


class _API:
    def __init__(self):
        self.saved = []

    def _is_approved_path(self, path):
        return path.startswith(str(LIBRARY) + os.sep)

    def read_file_tags(self, path):
        assert path == ONE
        return {"status": "ok", "tags": {"TITLE": "One"}, "lyrics": ""}

    def save_file_tags(self, path, edits, **kwargs):
        self.saved.append((path, edits, kwargs))
        return {"status": "ok"}


def _jobs(api=None, changed=None, catalog=None):
    sent = []
    api = api or _API()
    jobs = LinkLibraryJobs(
        lambda device, message: sent.append((device, message)),
        lambda: ["phone"],
        lambda: "alice",
        lambda _owner: api,
        catalog or (lambda: _Catalog()),
        changed or (lambda: None),
    )
    return jobs, api, sent


def _wait_done(jobs, job_id):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        snapshot = jobs.op("GET", {}, "phone")["jobs"]
        found = next((job for job in snapshot if job["id"] == job_id), None)
        if found is not None and found["status"] in {
            "completed",
            "cancelled",
        }:
            return found
        time.sleep(0.01)
    raise AssertionError("file job did not finish")


def test_job_actions_are_limited_to_implemented_operations():
    jobs, _api, _sent = _jobs()
    try:
        assert jobs.op("GET", {}, "phone")["actions"] == list(ACTIONS)
        assert "convert" in ACTIONS
        assert "reEnrich" in ACTIONS
    finally:
        jobs.close()


def test_convert_job_uses_shared_transcoder_and_notifies_catalog_change(monkeypatch):
    import mornye.core.transcode as transcode

    async def convert(path, **options):
        assert str(path) == ONE
        assert options["fmt"] == "mp3"
        assert options["keep_original"] is True
        return ONE_MP3

    monkeypatch.setattr(transcode, "normalize_transcode_format", lambda value: value)
    monkeypatch.setattr(transcode, "normalize_bitrate", lambda value: "192k")
    monkeypatch.setattr(transcode, "normalize_dither", lambda value: "tpdf")
    monkeypatch.setattr(transcode, "is_lossless", lambda _fmt: False)
    monkeypatch.setattr(transcode, "ensure_ffmpeg_available", lambda _fmt: None)
    monkeypatch.setattr(transcode, "source_is_lossless", lambda _path: True)
    monkeypatch.setattr(transcode, "transcode_file_async", convert)
    changed = threading.Event()
    jobs, _api, _sent = _jobs(changed=changed.set)
    try:
        jobs.op(
            "POST",
            {
                "id": "convert-job-1",
                "action": "convert",
                "songIds": ["l:one"],
                "options": {"format": "mp3", "keep_original": True},
            },
            "phone",
        )
        done = _wait_done(jobs, "convert-job-1")
        assert done["results"][0]["outputPath"] == ONE_MP3
        assert changed.wait(1)
    finally:
        jobs.close()


def test_convert_job_refuses_lossy_source_to_lossless_target(monkeypatch):
    import mornye.core.transcode as transcode

    monkeypatch.setattr(transcode, "normalize_transcode_format", lambda value: value)
    monkeypatch.setattr(transcode, "normalize_bitrate", lambda value: "192k")
    monkeypatch.setattr(transcode, "normalize_dither", lambda value: "tpdf")
    monkeypatch.setattr(transcode, "is_lossless", lambda _fmt: True)
    monkeypatch.setattr(transcode, "ensure_ffmpeg_available", lambda _fmt: None)
    monkeypatch.setattr(transcode, "source_is_lossless", lambda _path: False)
    jobs, _api, _sent = _jobs()
    try:
        jobs.op(
            "POST",
            {
                "id": "convert-job-2",
                "action": "convert",
                "songIds": ["l:one"],
                "options": {"format": "flac"},
            },
            "phone",
        )
        done = _wait_done(jobs, "convert-job-2")
        assert done["results"][0]["error"] == "lossy_source"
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


def test_re_enrich_preview_is_reviewed_before_it_writes(tmp_path, monkeypatch):
    api = _API()
    path = tmp_path / "one.flac"
    path.write_bytes(b"audio")
    api._is_approved_path = lambda _path: True

    def read_file_tags(_path):
        return {"status": "ok", "tags": {"TITLE": "Old title"}, "lyrics": ""}

    api.read_file_tags = read_file_tags

    def catalog():
        return SimpleNamespace(
            index=SimpleNamespace(
                songs={"one": SimpleNamespace(id="one", path=str(path), title="One")}
            )
        )

    jobs, api, _sent = _jobs(api, catalog=catalog)
    jobs._metadata_candidates = lambda _path: [
        SimpleNamespace(
            title="New title",
            artists="Artist",
            album="Album",
            album_artist="Artist",
            release_date="2024",
            track_number=2,
            total_tracks=10,
            disc_number=1,
            total_discs=1,
            genre="Rock",
            isrc="USABC2400001",
            composer="Composer",
            publisher="Label",
            copyright="Copyright",
        )
    ]
    try:
        jobs.op(
            "POST",
            {
                "id": "preview-job-1",
                "action": "reEnrichPreview",
                "songIds": ["l:one"],
                "options": {"mode": "selectedFields", "fields": ["basic_tags"]},
            },
            "phone",
        )
        preview = _wait_done(jobs, "preview-job-1")
        assert preview["results"][0]["changes"]
        assert api.saved == []

        jobs.op(
            "POST",
            {
                "id": "apply-job-01",
                "action": "reEnrich",
                "songIds": ["l:one"],
                "options": {"previewJobId": "preview-job-1"},
            },
            "phone",
        )
        applied = _wait_done(jobs, "apply-job-01")
        assert applied["results"][0].get("error") is None
        assert api.saved[0][1]["TITLE"] == "New title"
    finally:
        jobs.close()


def test_invalid_catalog_ids_and_unsupported_actions_are_rejected():
    jobs, _api, _sent = _jobs()
    try:
        with pytest.raises(CommandError):
            jobs.op(
                "POST",
                {"id": "bad-job-01", "action": "runShell", "songIds": ["l:one"]},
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
