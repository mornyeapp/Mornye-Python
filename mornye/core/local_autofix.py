"""Fix Local Files on its own: retag the sure matches that need it.

A scan already says, per file, whether its match is sure ("Ready":
``is_safe``) and what is wrong with the file as it is (``issues``, from
core/library_health.py). With auto-fix on, the files that are both — a sure
match *and* something to fix — are retagged without a click. "Check"
matches never are: a live take or a remix matched to the studio version is
exactly the mistake nobody would notice afterwards.

Censored words in lyrics are put back for every file that has them, sure
match or not (core/local_uncensor.py): nothing else in the file changes, so
they alone are no reason to retag it.

A file is fixed once. Its size and modification time after the retag are
remembered, and it is left alone until it changes again: a track no
service has lyrics for still "needs fixing" after the retag, and would
otherwise be rewritten on every scheduled run.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import response_cache

#: Settings keys (gui-settings.json).
ENABLED_KEY = "local_autofix"
INTERVAL_KEY = "local_autofix_interval_hours"
LAST_RUN_KEY = "local_autofix_last_run"

#: Intervals the page offers for the scheduled check of the download folder.
INTERVALS_HOURS = (0, 6, 24, 168)

_NAMESPACE = "local-autofix"
_CENSORED_NAMESPACE = "local-censored"
_CENSORED = "lyrics_censored"
#: How long a fix is remembered. Long: forgetting only costs one more retag.
_REMEMBER_S = 365 * 24 * 3600


def _stamp(path: str) -> str | None:
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return f"{st.st_mtime_ns}:{st.st_size}"


def already_fixed(path: str) -> bool:
    """Whether `path` was auto-fixed and has not changed since."""
    stamp = _stamp(path)
    return stamp is not None and (
        response_cache.get(_NAMESPACE, path, _REMEMBER_S) == stamp
    )


def mark_fixed(path: str) -> None:
    stamp = _stamp(path)
    if stamp is not None:
        response_cache.put(_NAMESPACE, path, stamp)


def censored_tried(path: str) -> bool:
    """Whether `path`'s censored words were looked up and it has not changed."""
    stamp = _stamp(path)
    return stamp is not None and (
        response_cache.get(_CENSORED_NAMESPACE, path, _REMEMBER_S) == stamp
    )


def mark_censored_tried(path: str) -> None:
    stamp = _stamp(path)
    if stamp is not None:
        response_cache.put(_CENSORED_NAMESPACE, path, stamp)


def repoint_marks(
    moved: dict[str, str], restamped: dict[str, tuple[int, int, int]]
) -> None:
    """Carries "already fixed" and "censored lyrics tried" to files that moved
    (`moved`: old path to new), so an undone change is not applied again. A
    mark of a file that had changed since is left behind. `restamped` as
    edit_history.repoint_paths."""
    for namespace in (_NAMESPACE, _CENSORED_NAMESPACE):
        # All read first: one file may move to where another just was.
        marks = [
            (new, mark)
            for old, new in moved.items()
            if (mark := response_cache.get(namespace, old, _REMEMBER_S))
        ]
        for new, mark in marks:
            stamp = _stamp(new)
            was = restamped.get(os.path.realpath(new)) if restamped else None
            if stamp and (mark == stamp or was and mark == f"{was[0]}:{was[2]}"):
                response_cache.put(namespace, new, stamp)


def pick_censored(
    entries: Iterable[dict[str, Any]],
    *,
    skip: Callable[[str], bool] = censored_tried,
) -> list[str]:
    """The scanned files whose censored words are worth looking up."""
    paths = (
        str(e.get("file_path") or "")
        for e in entries
        if isinstance(e, dict) and _CENSORED in (e.get("issues") or ())
    )
    return [p for p in dict.fromkeys(paths) if p and not skip(p)]


def pick(
    entries: Iterable[dict[str, Any]],
    *,
    skip: Callable[[str], bool] = already_fixed,
) -> list[dict]:
    """The apply items for every sure match that needs fixing.

    `entries` are scan results as the page gets them
    (LocalTaggingMixin._serialize_scan_entry); the items are what
    apply_local_tags takes.
    """
    items: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("file_path") or "")
        candidates = entry.get("candidates") or []
        issues = set(entry.get("issues") or ()) - {_CENSORED}
        if not path or path in seen or not candidates or not issues:
            continue
        best = candidates[0]
        if not isinstance(best, dict) or not best.get("is_safe"):
            continue
        if skip(path):
            continue
        seen.add(path)
        items.append(
            {"file_path": path, "metadata": best.get("metadata") or {}, "backup": True}
        )
    return items


def interval_hours(settings: dict) -> int:
    try:
        hours = int(settings.get(INTERVAL_KEY) or 0)
    except (TypeError, ValueError):
        return 0
    return hours if hours in INTERVALS_HOURS else 0


def due(settings: dict, now: float | None = None) -> bool:
    """Whether the scheduled check of the download folder should run now."""
    hours = interval_hours(settings)
    if not hours:
        return False
    try:
        last = float(settings.get(LAST_RUN_KEY) or 0)
    except (TypeError, ValueError):
        last = 0.0
    return (time.time() if now is None else now) - last >= hours * 3600
