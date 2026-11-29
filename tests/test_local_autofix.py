"""core/local_autofix.py and its use in Fix Local Files: sure matches that
need fixing are retagged on their own, "Check" matches never are, and a file
is fixed once until it changes."""

from __future__ import annotations

import threading


from mornye.api_mixins.local_tagging import LocalTaggingMixin
from mornye.core import local_autofix as af


def _entry(path, *, safe=True, issues=("lyrics_missing",)):
    return {
        "file_path": str(path),
        "issues": list(issues),
        "candidates": [{"is_safe": safe, "metadata": {"id": "x", "title": "T"}}],
    }


def test_only_sure_matches_that_need_fixing_are_picked(tmp_path) -> None:
    entries = [
        _entry(tmp_path / "ready.flac"),
        _entry(tmp_path / "check.flac", safe=False),
        _entry(tmp_path / "healthy.flac", issues=()),
        {
            "file_path": str(tmp_path / "nomatch.flac"),
            "issues": ["missing_cover"],
            "candidates": [],
        },
        _entry(tmp_path / "ready.flac"),  # listed twice
    ]
    items = af.pick(entries, skip=lambda _p: False)
    assert [i["file_path"] for i in items] == [str(tmp_path / "ready.flac")]
    assert items[0]["backup"] is True
    assert items[0]["metadata"] == {"id": "x", "title": "T"}


def test_a_fixed_file_is_left_alone_until_it_changes(tmp_path, monkeypatch) -> None:
    store: dict = {}
    monkeypatch.setattr(af.response_cache, "get", lambda ns, k, ttl: store.get((ns, k)))
    monkeypatch.setattr(
        af.response_cache, "put", lambda ns, k, v: store.__setitem__((ns, k), v)
    )
    song = tmp_path / "song.flac"
    song.write_bytes(b"audio")

    assert not af.already_fixed(str(song))
    af.mark_fixed(str(song))
    assert af.already_fixed(str(song))
    assert af.pick([_entry(song)]) == []

    song.write_bytes(b"audio, retagged by hand")
    assert not af.already_fixed(str(song))


def test_the_schedule_is_due_by_interval() -> None:
    assert not af.due({af.INTERVAL_KEY: 0})
    assert af.due({af.INTERVAL_KEY: 6, af.LAST_RUN_KEY: 0}, now=6 * 3600)
    assert not af.due({af.INTERVAL_KEY: 6, af.LAST_RUN_KEY: 1000}, now=1000 + 3600)
    assert not af.due({af.INTERVAL_KEY: 5})  # not an offered interval


class FakeApi(LocalTaggingMixin):
    def __init__(self, settings=None) -> None:
        self.settings = dict(settings or {})
        self.pushed: list = []
        self.applied: list = []
        self.download_dir = "/music"
        self.done = threading.Event()

    def load_settings(self):
        return dict(self.settings)

    def _update_settings(self, changes):
        self.settings.update(changes)

    def log(self, *a, **k):
        pass

    def _push(self, name, *args):
        self.pushed.append((name, args))

    def _apply_local_tags_thread(self, items, remember=False):
        self.applied.append((items, remember))
        self.done.set()


def test_a_scan_retags_its_sure_matches_only_with_auto_fix_on(monkeypatch) -> None:
    monkeypatch.setattr(af, "already_fixed", lambda _p: False)
    results = [_entry("/m/a.flac"), _entry("/m/b.flac", safe=False)]

    off = FakeApi()
    assert off._autofix_after_scan(results) == 0
    assert off.applied == []

    on = FakeApi({af.ENABLED_KEY: True})
    assert on._autofix_after_scan(results) == 1
    assert on.done.wait(2)
    [(items, remember)] = on.applied
    assert [i["file_path"] for i in items] == ["/m/a.flac"]
    assert remember is True
    assert on.pushed == [("app_local_autofix_started", ({"count": 1},))]


def test_the_settings_round_trip() -> None:
    api = FakeApi()
    state = api.set_local_autofix(True, 24)
    assert state["enabled"] is True and state["interval_hours"] == 24
    assert api.set_local_autofix(True, 5)["status"] == "error"


def test_the_scheduled_run_scans_the_download_folder_and_fixes(
    tmp_path, monkeypatch
) -> None:
    import mornye.core.local_processor as lp
    import mornye.core.local_scan_cache as cache
    import mornye.core.local_scanner as ls

    new = tmp_path / "new.flac"
    new.write_bytes(b"a")
    monkeypatch.setattr(ls, "list_audio_files", lambda path: [new])
    monkeypatch.setattr(cache, "stored", lambda path: {})
    stored = []
    monkeypatch.setattr(cache, "store", lambda rows: stored.extend(rows))
    monkeypatch.setattr(af, "already_fixed", lambda _p: False)

    async def scan(paths, *, on_batch, acoustid_key="", cancelled=None):
        on_batch(paths)

    monkeypatch.setattr(lp, "scan_and_match_files_async", scan)
    api = FakeApi({af.ENABLED_KEY: True, af.INTERVAL_KEY: 24})
    api.download_dir = str(tmp_path)
    api._acoustid_key = lambda: ""
    api._serialize_scan_entry = lambda path: _entry(path)

    assert api._autofix_scheduled_run() == 1
    [(items, remember)] = api.applied
    assert items[0]["file_path"] == str(new) and remember
    assert len(stored) == 1  # the scan result is kept for the next visit
    assert api.settings[af.LAST_RUN_KEY] > 0
