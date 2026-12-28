"""api_mixins/dedup.py — the duplicate finders' GUI/web surface.

Two of them, for two sizes of question:

  - `scan_for_duplicates()` fingerprints a folder outright (see
    core/audio_fingerprint.py). Exact, and quadratic — the right answer for
    a folder, the wrong one for a library.
  - `scan_library_duplicates()` runs the metadata pass in
    core/library_dedup.py, which is what scales to a real library, and can
    then *resolve* what it found: quarantine, delete, restore.

Both mirror LocalTaggingMixin.scan_local()'s shape — background thread,
results delivered via a push event — since both are folder scans that take
a while and must not block the UI thread.

The resolving half keeps the last report on the instance. That is the same
place `current_tracks` lives and has the same lifetime (one instance per
account in --web-multiuser mode), and it is what lets the UI say "remove
these three" without re-walking the library to find out what they were.
"""

from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING, Any
from pathlib import Path

from ..core.paths import inside_roots

#: Groups pushed to the frontend in one message. A library can produce
#: thousands, and a browser handed all of them at once has to parse and lay
#: out megabytes before it can show the first one. The report keeps the lot;
#: the UI says how many it is not showing.
_MAX_GROUPS_PUSHED = 500

#: Clean-ups remembered per account, newest last.
_MAX_RUNS = 200
_runs_lock = threading.Lock()


def _runs_key(owner: str) -> str:
    return f"dedup_runs:{owner}"


def _runs(owner: str) -> list:
    from ..core import db

    return db.loads(db.get_meta(_runs_key(owner)), None) or []


def _record_run(owner: str, manifests: list[dict]) -> None:
    from ..core import db

    run = {"date": time.strftime("%Y-%m-%d %H:%M"), "manifests": manifests}
    with _runs_lock:
        db.set_meta(_runs_key(owner), db.dumps([*_runs(owner), run][-_MAX_RUNS:]))


def _settle_run(owner: str, manifest: str, fallback: dict[str, int]) -> None:
    """Records, once a clean-up or an undo is over, how many files each folder
    of that run still has set aside ("aside"). `fallback` answers for a folder
    that can no longer be looked at, by manifest."""
    from ..core import db
    from ..core.library_dedup import quarantined

    with _runs_lock:
        runs = _runs(owner)
        for run in reversed(runs):
            if manifest not in [e["manifest"] for e in run["manifests"]]:
                continue
            for entry in run["manifests"]:
                left = quarantined(entry["manifest"])
                if left is None:
                    left = fallback.get(entry["manifest"])
                if left is not None:
                    entry["aside"] = left
            db.set_meta(_runs_key(owner), db.dumps(runs))
            return


def last_cleanup(owner: str) -> dict | None:
    """The newest clean-up with something left that can be put back now: its
    manifest, date, number of files and the folders that are not there. When
    every file left is in a folder that is away, the newest such. None when
    there is none."""
    from ..core import db
    from ..core.library_dedup import quarantined

    offer = away = None
    absent: list[str] = []
    with _runs_lock:
        runs = _runs(owner)
        changed = False
        for run in reversed(runs):
            files = reachable = 0
            missing: list[str] = []
            manifest = elsewhere = ""
            for entry in run["manifests"]:
                known = entry.get("aside")
                if known == 0:
                    continue  # over, nothing left
                left = quarantined(entry["manifest"])
                if left is None:
                    # Only what was recorded: a stopped run's plan says nothing.
                    missing.append(entry["root"])
                    files += known or 0
                    elsewhere = elsewhere or entry["manifest"]
                    continue
                if known is not None and left != known:
                    entry["aside"], changed = left, True
                files += left
                reachable += left
                if left:
                    manifest = manifest or entry["manifest"]
            found = {"date": run["date"], "files": files}
            if reachable:
                found["manifest"] = manifest
                found["missing"] = list(dict.fromkeys([*missing, *absent]))
                offer = found
                break
            if files:
                absent.extend(missing)
                away = away or {**found, "manifest": elsewhere, "missing": missing}
        if changed:
            db.set_meta(_runs_key(owner), db.dumps(runs))
    return offer or away


class DedupMixin:
    if TYPE_CHECKING:
        download_dir: str
        log: Any
        _push: Any
        _library_dedup_report: Any
        _dedup_roots: list[str]

    def _approved_path(self, path: str) -> tuple[str, str]:
        """(usable path, error). Empty error means the path may be used.

        The same approved-roots confinement scan_local() applies: a request
        must not be able to point a scan — let alone a *deletion* — at an
        arbitrary place on the filesystem.
        """
        if not path:
            return "", "No path given"
        from ..core.network_paths import (
            is_unc_path,
            network_roots,
            resolve_library_path,
        )

        path, share_error = resolve_library_path(path)
        if share_error:
            return "", share_error
        # A limited account is checked first, so the answer does not say
        # whether an outside path exists.
        roots = getattr(self, "account_roots", None)
        if roots is not None and not inside_roots(path, roots):
            return "", "Access denied: path is outside approved directories"
        if not os.path.exists(path):
            return "", f"Path does not exist: {path}"
        if roots is not None:
            return path, ""
        try:
            resolved = Path(path).resolve()
            approved_roots = [
                Path(self.download_dir).resolve(),
                Path.home().resolve(),
                *(root.resolve() for root in network_roots()),
            ]
            if not is_unc_path(path) and not any(
                _is_within(resolved, root) for root in approved_roots
            ):
                return "", "Access denied: path is outside approved directories"
        except Exception as e:
            return "", f"Path validation failed: {e}"
        return path, ""

    def get_dedup_status(self) -> dict:
        """Whether duplicate detection can run at all on this machine —
        call this before offering the feature in the UI, same idea as
        get_ffmpeg_status().
        """
        try:
            # can_compare(), not is_available(): grouping duplicates needs
            # decoded fingerprints, which needs libchromaprint on top of the
            # fpcalc binary. Identifying a single file (acoustid_lookup) has
            # the lower bar and is checked separately.
            from ..core.audio_fingerprint import can_compare

            available = can_compare()
        except Exception:
            available = False
        return {
            "available": available,
            "install_hint": (
                None
                if available
                else "Install Chromaprint, which provides both the 'fpcalc' "
                "tool and the libchromaprint library this needs: "
                "'brew install chromaprint' on macOS, 'libchromaprint-tools' "
                "and 'libchromaprint1' on Debian/Ubuntu. Then restart Mornye. "
                "The Python side ships with Mornye — there is nothing to pip "
                "install."
            ),
        }

    def scan_for_duplicates(
        self, path: str, recursive: bool = True, threshold: float = 0.95
    ) -> dict:
        """Scans `path` for audio files that are acoustically the same
        recording, in a background thread. Results arrive via the
        'app_dedup_results' push event as
        {"groups": [[file_path, ...], ...]}; 'app_dedup_error' on failure.
        """
        path, error = self._approved_path(path)
        if error:
            return {"status": "error", "error": error}

        threading.Thread(
            target=self._scan_for_duplicates_thread,
            args=(path, recursive, threshold),
            daemon=True,
        ).start()
        return {"status": "started"}

    def _scan_for_duplicates_thread(
        self, path: str, recursive: bool, threshold: float
    ) -> None:
        try:
            from pathlib import Path

            from ..core.audio_fingerprint import (
                AudioFingerprintError,
                can_compare,
                compute_fingerprint,
                find_duplicate_groups,
            )
            from ..core.local_scanner import SUPPORTED_EXTENSIONS

            # can_compare(), not is_available(): with fpcalc but no
            # libchromaprint every fingerprint comes back with an empty
            # `raw`, so the scan would run to completion and report zero
            # duplicates — a silently wrong answer, which is worse than
            # saying the feature is unavailable.
            if not can_compare():
                self._push(
                    "app_dedup_error",
                    "Duplicate detection requires the optional 'pyacoustid' "
                    "package, the 'fpcalc' binary AND the libchromaprint "
                    "library — see get_dedup_status().",
                )
                return

            p = Path(path)
            files = (
                sorted(
                    f
                    for f in p.glob("**/*" if recursive else "*")
                    if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
                )
                if p.is_dir()
                else [p]
            )

            fingerprints = []
            skipped = 0
            for f in files:
                try:
                    fingerprints.append(compute_fingerprint(f))
                except AudioFingerprintError as e:
                    # Quiet: a scan over a large library can skip a lot of
                    # files, and one toast each would bury the window. Each
                    # is still named in the Logs view; the count below is
                    # what the user is told up front.
                    skipped += 1
                    self.log(f"[dedup] skipped {f.name}: {e}", "warn-quiet")
            if skipped:
                self.log(
                    f"[dedup] skipped {skipped} unreadable file(s) — "
                    "see the Logs view for which.",
                    "warn",
                )

            groups = find_duplicate_groups(fingerprints, similarity_threshold=threshold)
            self._push(
                "app_dedup_results",
                {"groups": [[str(p) for p in g] for g in groups]},
            )
        except Exception as e:
            self.log(f"[dedup] scan failed: {e}", "error")
            self._push("app_dedup_error", str(e))

    # ── Library-wide duplicates (core/library_dedup.py) ─────────────────────

    def scan_library_duplicates(
        self,
        path: str | list[str],
        recursive: bool = True,
        match: str = "both",
        tolerance: float = 4.0,
        verify: bool = False,
        threshold: float = 0.95,
        export_db: bool = False,
    ) -> dict:
        """Scans a whole library for duplicate recordings, in a background
        thread. Results arrive via the 'app_library_dedup_results' push
        event as the report's to_dict(); 'app_library_dedup_error' on
        failure.

        `path` is one folder, or a list naming the whole library's folders:
        copies are then found across them, and the upkeep count is updated.
        Folders of the list that could not be read are named in the report's
        `skipped_folders` and notes.

        Nothing is removed here. The report names a keeper per group, and
        resolve_library_duplicates() is the separate call that acts on it —
        two decisions, as on the command line.
        """
        skipped: list[str] = []
        if isinstance(path, list):
            target: str | list[str]
            target, skipped, error = self._library_roots(path)
        else:
            target, error = self._approved_path(path)
        if error:
            return {"status": "error", "error": error}
        if match not in ("isrc", "tags", "both"):
            return {"status": "error", "error": f"Unknown match mode: {match}"}

        threading.Thread(
            target=self._scan_library_duplicates_thread,
            args=(
                target,
                recursive,
                match,
                tolerance,
                verify,
                threshold,
                export_db,
                skipped,
            ),
            daemon=True,
        ).start()
        return {"status": "started"}

    def _library_roots(self, paths: list) -> tuple[list[str], list[str], str]:
        """(folders to compare, folders left out, error). A network library
        read without a mount and a folder that is not there have no files to
        compare; a folder inside another is walked once. The phone's library
        is not this computer's, and is not reported."""
        skipped: list[str] = []
        found: list[tuple[Path, str]] = []
        for item in paths:
            text = str(item).strip()
            if text.startswith("phone://"):
                continue
            if text.lower().startswith("http"):
                skipped.append(text)
                continue
            local, error = self._approved_path(text)
            if error:
                if error.startswith("Access denied"):
                    return [], [], error
                skipped.append(text)
                continue
            found.append((Path(local).resolve(), local))
        roots: list[str] = []
        kept: list[Path] = []
        for resolved, local in sorted(found, key=lambda f: len(f[0].parts)):
            if not any(_covers(root, resolved) for root in kept):
                kept.append(resolved)
                roots.append(local)
        if roots:
            return roots, skipped, ""
        error = "No folder on this computer to compare."
        if skipped:
            error += f" Not available: {', '.join(skipped)}"
        return [], skipped, error

    def _scan_library_duplicates_thread(
        self,
        path: str | list[str],
        recursive: bool,
        match: str,
        tolerance: float,
        verify: bool,
        threshold: float,
        export_db: bool,
        skipped: list[str] | None = None,
    ) -> None:
        skipped = skipped or []
        try:
            from ..core.library_dedup import (
                TRASH_DIRNAME,
                export_sqlite,
            )

            def progress(done: int, total: int, current: str) -> None:
                # One event per file would be thousands of WebSocket frames
                # for a library; the UI only needs to see the bar move.
                if done % 250 == 0 or done == total:
                    self._push(
                        "app_library_dedup_progress",
                        {"done": done, "total": total},
                    )

            roots = path if isinstance(path, list) else [path]
            report = _scan_roots(
                roots,
                recursive=recursive,
                match=match,
                duration_tolerance_s=float(tolerance),
                verify=bool(verify),
                similarity_threshold=float(threshold),
                progress=progress,
            )
            self._library_dedup_report = report
            self._dedup_roots = roots
            unread = [*report.unreadable_paths, *self._unmounted(report, roots)]
            skipped = [*skipped, *dict.fromkeys(unread)]
            if recursive:
                # A list is the whole library by the caller's own account.
                self._remember_duplicates(
                    report,
                    None if isinstance(path, list) else path,
                    skipped=skipped,
                )
            if skipped:
                named = ", ".join(skipped[:5])
                if len(skipped) > 5:
                    named += f" and {len(skipped) - 5} more"
                report.notes.append(f"Not compared (could not be read): {named}")

            database = ""
            if export_db:
                try:
                    database = str(
                        export_sqlite(
                            report,
                            Path(roots[0]) / TRASH_DIRNAME / "library-index.db",
                        )
                    )
                except OSError as e:
                    # The index is a convenience; the scan it describes is
                    # not, and it has already succeeded by this point.
                    self.log(f"[dedup] could not write the index: {e}", "warn")

            payload = report.to_dict()
            payload["duplicate_groups"] = payload["duplicate_groups"][
                :_MAX_GROUPS_PUSHED
            ]
            payload["shown_groups"] = len(payload["duplicate_groups"])
            payload["database"] = database
            payload["skipped_folders"] = skipped
            self._push("app_library_dedup_results", payload)
        except Exception as e:
            self.log(f"[dedup] library scan failed: {e}", "error")
            self._push("app_library_dedup_error", str(e))

    def _unmounted(self, report: Any, roots: list[str]) -> list[str]:
        """Folders that are empty although the library has songs under them:
        a share that is not mounted leaves just that behind."""
        from ..core import player_library
        from ..core.owner_scope import owner_filter

        out = []
        for root in roots:
            try:
                empty = os.path.isdir(root) and not any(os.scandir(root))
            except OSError:
                continue  # already named by the walk
            if empty:
                under = owner_filter("scan", root)
                if any(under(p) for p, _size, _row in player_library.all_rows()):
                    out.append(root)
        return out

    def _remember_duplicates(
        self, report: Any, root: str | None, *, skipped: list[str] | None = None
    ) -> None:
        """For the upkeep summary, which outlives the report. Only a scan of
        the whole library says how many copies it has. One that left something
        out keeps what was known there, and never says there are none."""
        from ..core import db, player_library
        from ..core.owner_scope import owner_filter
        from .upkeep import duplicates_key

        owner = getattr(self, "owner", "") or ""
        if root is not None:
            mine = owner_filter(
                owner,
                getattr(self, "download_dir", ""),
                getattr(self, "account_roots", None),
            )
            under = owner_filter("scan", root)
            rows = [p for p, _size, _row in player_library.all_rows() if mine(p)]
            if not rows or not all(under(p) for p in rows):
                return
        found = {f.path for g in report.groups for f in g.duplicates}
        if skipped:
            before = db.loads(db.get_meta(duplicates_key(owner)), None) or []
            out = [s.rstrip(os.sep) for s in skipped]
            found |= {
                p
                for p in before
                if any(p == s or p.startswith(s + os.sep) for s in out)
            }
        # "" reads as "not checked".
        db.set_meta(
            duplicates_key(owner),
            db.dumps(sorted(found)) if found or not skipped else "",
        )

    def _forget_resolved_duplicates(self, resolved: set[str]) -> None:
        """Only what was removed: a copy on a drive that is away is still
        a copy."""
        from ..core import db
        from .upkeep import duplicates_key

        key = duplicates_key(getattr(self, "owner", "") or "")
        stored = db.loads(db.get_meta(key), None)
        if isinstance(stored, list):
            db.set_meta(key, db.dumps([p for p in stored if p not in resolved]))

    def resolve_library_duplicates(
        self,
        paths: list | None = None,
        keep_paths: list | None = None,
        action: str = "trash",
        dry_run: bool = False,
    ) -> dict:
        """Resolves duplicates from the last scan_library_duplicates() run.

        `paths` are the redundant copies to act on — what the UI's
        checkboxes selected; omitted, every duplicate in the report is
        acted on. `keep_paths` overrides which copy survives in the groups
        it names.

        Deliberately synchronous: it is a filesystem move per file, it is
        fast, and its result is the confirmation the UI has to show before
        the user believes their library changed.
        """
        report = getattr(self, "_library_dedup_report", None)
        if report is None:
            return {
                "status": "error",
                "error": "No scan to resolve — run a library duplicate scan first.",
            }
        if action not in ("trash", "delete"):
            return {"status": "error", "error": f"Unknown action: {action}"}

        # The paths are the ones the last scan reported, which were found
        # under an approved root; anything else the request made up is not
        # in the report and cannot be selected into the run. Where the user
        # keeps another copy, the ranking's choice becomes removable.
        kept = set(keep_paths or [])
        known = {
            f.path
            for group in report.groups
            for f in group.files
            if f not in ([k for k in group.files if k.path in kept] or [group.keeper])
        }
        selected = None if paths is None else {p for p in paths if p in known}
        if paths and not selected:
            return {
                "status": "error",
                "error": "None of those files are duplicates in the current scan.",
            }

        from ..core.library_dedup import resolve_duplicates

        owner = getattr(self, "owner", "") or ""
        planned: list[dict] = []

        def record(manifests: list[dict]) -> None:
            planned.extend(manifests)
            _record_run(owner, manifests)

        try:
            result = resolve_duplicates(
                report,
                action=action,
                dry_run=bool(dry_run),
                keep_paths=set(keep_paths or []) or None,
                only_paths=selected,
                roots=getattr(self, "_dedup_roots", None),
                on_planned=record,
            )
        except Exception as e:
            self.log(f"[dedup] resolve failed: {e}", "error")
            return {"status": "error", "error": str(e)}

        if planned:
            moved = [a.path for a in result.resolved if action == "trash"]
            _settle_run(
                owner,
                planned[0]["manifest"],
                {
                    entry["manifest"]: sum(
                        Path(entry["root"]) in Path(p).resolve().parents for p in moved
                    )
                    for entry in planned
                },
            )

        if not dry_run and result.resolved:
            # The report describes a library that no longer exists: acting
            # on it twice would report every file it just moved as "gone
            # since the scan". A fresh scan is the only honest next step.
            self._library_dedup_report = None
            self._forget_resolved_duplicates({a.path for a in result.resolved})
            self.log(
                f"[dedup] {len(result.resolved)} file(s) resolved, "
                f"{result.action}; manifest: {result.manifest_path or 'none'}",
                "info",
            )
        return self._cleanup_answer(result)

    def _cleanup_answer(self, result: Any) -> dict:
        owner = getattr(self, "owner", "") or ""
        return {
            "status": "ok",
            **result.to_dict(),
            "last_cleanup": last_cleanup(owner),
        }

    def _restored(self, result: Any) -> None:
        """Copies are back, so the count on the Overview no longer holds."""
        from ..core import db
        from .upkeep import duplicates_key

        self._library_dedup_report = None
        if result.resolved:
            db.set_meta(duplicates_key(getattr(self, "owner", "") or ""), "")

    def restore_library_duplicates(self, manifest: str) -> dict:
        """Undoes a clean-up from one of the manifests it wrote, in every
        folder it covered."""
        from ..core.library_dedup import restore_manifest

        manifest = str(manifest)
        owner = getattr(self, "owner", "") or ""
        # The folder of the named manifest may be the one that is away: the
        # same run's others then stand in for it.
        others = next(
            (
                [entry["manifest"] for entry in run["manifests"]]
                for run in reversed(_runs(owner))
                if manifest in [entry["manifest"] for entry in run["manifests"]]
            ),
            [],
        )
        first_error = ""
        for candidate in [manifest, *others]:
            path, error = self._approved_path(candidate)
            if not error:
                break
            first_error = first_error or error
        else:
            return {"status": "error", "error": first_error}
        try:
            result = restore_manifest(
                path,
                own_folder_only=True,
                allow=lambda p: not self._approved_path(p)[1],
                also=others,
            )
        except (OSError, ValueError) as e:
            return {"status": "error", "error": str(e)}
        _settle_run(owner, manifest, {})
        self._restored(result)
        return self._cleanup_answer(result)


def _scan_roots(roots: list[str], **options: Any) -> Any:
    """One report over several folders: each is walked, then everything
    found is grouped together, so copies in different folders meet."""
    from ..core.library_dedup import group_duplicates, scan_duplicates, verify_groups

    if len(roots) == 1:
        return scan_duplicates(roots[0], **options)
    # Audio confirmation runs once, on the combined groups.
    reports = [scan_duplicates(r, **{**options, "verify": False}) for r in roots]
    report = reports[0]
    for other in reports[1:]:
        report.files.extend(other.files)
        for entry in other.files:
            report.stats.observe(entry)
        report.cache_hits += other.cache_hits
        report.elapsed_s += other.elapsed_s
        report.notes.extend(other.notes)
        report.unreadable_paths.extend(other.unreadable_paths)
    report.groups = group_duplicates(
        report.files,
        match=options["match"],
        duration_tolerance_s=options["duration_tolerance_s"],
    )
    if options["verify"] and report.groups:
        report.groups, notes = verify_groups(
            report.groups,
            similarity_threshold=options["similarity_threshold"],
            duration_tolerance_s=options["duration_tolerance_s"],
            progress=options["progress"],
        )
        report.notes.extend(notes)
        report.verified = not any("skipped" in n for n in notes)
    return report


def _covers(root: Path, folder: Path) -> bool:
    """Whether `folder` is `root` or inside it, however either is spelled."""
    for candidate in (folder, *folder.parents):
        try:
            if os.path.samefile(root, candidate):
                return True
        except OSError:
            pass
    return False


def _is_within(path, root) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
