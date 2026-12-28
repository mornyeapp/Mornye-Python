"""Issue #309: a reloaded --web page rebuilds its Queue from the jobs the
backend is still running."""

from __future__ import annotations

from types import SimpleNamespace

from mornye.app import MornyeAPI
from mornye.core.job_queue import JobStatus
from mornye.webapp import ALLOWED_METHODS


def _job(job_id, status, tracks):
    return SimpleNamespace(
        id=job_id,
        status=status,
        payload={"tracks": tracks, "config": {"token": "secret"}},
    )


def test_only_live_jobs_come_back_without_their_config():
    jobs = [
        _job(
            "a",
            JobStatus.RUNNING,
            [{"id": "1", "title": "Song", "artists": "Artist", "album": "Al"}],
        ),
        _job(
            "b",
            JobStatus.QUEUED,
            [{"id": "2", "title": "Other", "artists": ["X", "Y"]}],
        ),
        _job("c", JobStatus.DONE, [{"id": "3", "title": "Done"}]),
    ]
    api = SimpleNamespace(
        owner="",
        _download_queue=SimpleNamespace(list_for=lambda owner: jobs),
        _follow_download_jobs=lambda: None,
    )
    res = MornyeAPI.get_download_queue(api)
    assert [j["id"] for j in res["jobs"]] == ["a", "b"]
    assert res["jobs"][0]["tracks"] == [
        {"id": "1", "title": "Song", "artist": "Artist", "album": "Al", "n": 0}
    ]
    assert res["jobs"][1]["tracks"][0]["artist"] == "X, Y"
    assert "secret" not in repr(res)


def test_no_queue_means_nothing_to_restore():
    api = SimpleNamespace(owner="", _download_queue=None)
    assert MornyeAPI.get_download_queue(api) == {"jobs": [], "controls": False}


def test_the_web_page_may_call_it():
    assert "get_download_queue" in ALLOWED_METHODS
