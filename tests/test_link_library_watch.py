"""Link library watching debounces and throttles external file changes."""

from __future__ import annotations

import threading
import time

from mornye.core.connect import library_watch


def test_watch_requests_one_scan_for_a_burst(monkeypatch):
    calls = []
    done = threading.Event()
    monkeypatch.setattr(library_watch, "DEBOUNCE_S", 0.02)
    monkeypatch.setattr(library_watch, "MIN_SCAN_INTERVAL_S", 0)
    watcher = library_watch.LinkLibraryWatcher(
        lambda: [], lambda: calls.append(1) or done.set() or True
    )
    try:
        watcher.request_scan()
        watcher.request_scan()
        watcher.request_scan()
        assert done.wait(1)
        time.sleep(0.04)
        assert calls == [1]
    finally:
        watcher.close()


def test_busy_scan_is_retried_and_closed_watcher_does_not_schedule(monkeypatch):
    calls = []
    done = threading.Event()
    monkeypatch.setattr(library_watch, "DEBOUNCE_S", 0.01)
    monkeypatch.setattr(library_watch, "MIN_SCAN_INTERVAL_S", 0)
    monkeypatch.setattr(library_watch, "RETRY_SCAN_S", 0.01)

    def scan():
        calls.append(1)
        done.set()
        return len(calls) > 1

    watcher = library_watch.LinkLibraryWatcher(lambda: [], scan)
    try:
        watcher.request_scan()
        assert done.wait(1)
        deadline = time.monotonic() + 1
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(calls) == 2
    finally:
        watcher.close()
    watcher.request_scan()
    assert len(calls) == 2
