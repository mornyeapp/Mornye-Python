"""Debounced audio-file watching for a running Link host."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
MIN_SCAN_INTERVAL_S = 30.0
DEBOUNCE_S = 2.0
RETRY_SCAN_S = 10.0


class LinkLibraryWatcher:
    """Watch configured roots and refresh the phone catalog after file edits."""

    def __init__(self, roots: Callable[[], list[str]], scan: Callable[[], bool]):
        self.roots = roots
        self.scan = scan
        self.lock = threading.RLock()
        self.observer: Any = None
        self.timer: threading.Timer | None = None
        self.last_scan = 0.0
        self.closed = False

    def start(self) -> None:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer
        from ..tagger import SUPPORTED_SUFFIXES

        suffixes = {suffix.lower() for suffix in SUPPORTED_SUFFIXES}
        suffixes.update({".lrc", ".jpg", ".jpeg", ".png", ".webp"})
        watcher = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if event.is_directory or event.event_type not in {
                    "created",
                    "modified",
                    "deleted",
                    "moved",
                }:
                    return
                paths = [getattr(event, "src_path", "")]
                paths.append(getattr(event, "dest_path", ""))
                if any(Path(path).suffix.lower() in suffixes for path in paths if path):
                    watcher.request_scan()

        observer = Observer()
        seen: list[Path] = []
        roots = sorted(
            self.roots(), key=lambda value: len(Path(value).expanduser().parts)
        )
        for root in roots:
            try:
                path = Path(root).expanduser().resolve()
                if any(
                    path == parent or path.is_relative_to(parent) for parent in seen
                ):
                    continue
                if not path.is_dir():
                    continue
                observer.schedule(Handler(), str(path), recursive=True)
                seen.append(path)
            except Exception:
                logger.warning(
                    "[link] could not watch library root %s", root, exc_info=True
                )
        if not seen:
            return
        try:
            observer.start()
        except Exception:
            observer.stop()
            logger.warning("[link] library file watching did not start", exc_info=True)
            return
        self.observer = observer
        logger.info("[link] watching %d library root(s) for file changes", len(seen))

    def request_scan(self) -> None:
        with self.lock:
            if self.closed or self.timer is not None:
                return
            wait = max(
                DEBOUNCE_S, MIN_SCAN_INTERVAL_S - (time.monotonic() - self.last_scan)
            )
            self.timer = threading.Timer(wait, self._run_scan)
            self.timer.daemon = True
            self.timer.start()

    def _run_scan(self) -> None:
        with self.lock:
            self.timer = None
            if self.closed:
                return
        try:
            started = self.scan()
        except Exception:
            logger.warning("[link] library scan request failed", exc_info=True)
            started = False
        if started:
            with self.lock:
                self.last_scan = time.monotonic()
            return
        # A Subsonic scan may already be running. Preserve the file change and
        # retry after a short delay instead of silently losing the update.
        with self.lock:
            if not self.closed:
                self.timer = threading.Timer(RETRY_SCAN_S, self._run_scan)
                self.timer.daemon = True
                self.timer.start()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            timer, self.timer = self.timer, None
            observer, self.observer = self.observer, None
        if timer is not None:
            timer.cancel()
        if observer is not None:
            observer.stop()
            observer.join(timeout=3)


__all__ = ["DEBOUNCE_S", "LinkLibraryWatcher", "MIN_SCAN_INTERVAL_S"]
