"""api_mixins/subscriptions.py — "Following" GUI/web surface.

See core/subscriptions.py for what a subscription is and why a first check
watermarks rather than backfills. This mixin only adapts that module's plain
functions to the pywebview/`--web` calling convention (see
api_mixins/__init__.py): {"ok": True, ...} / {"ok": False, "error": ...},
matching add_registry()/remove_registry() since this is the same kind of
operation — adding and removing an entry from a persisted list.

`check_subscriptions()` is the one long-running call here (it talks to
Spotify for every followed artist or playlist), so it follows scan_local()'s
shape: a background thread, results delivered to the frontend via a push
event, and an immediate {"status": "started"} to the caller.

Everything is scoped to `self.owner`: in multi-user mode each account has its
own Api instance, and one account's subscriptions — and the downloads they
trigger — are not another's. The scheduler (core/subscription_scheduler.py)
calls `_run_scheduled_check()` on the owner's instance for the same reason.
"""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING, Any

from ..core.loop_runner import run_sync
from ..core.paths import inside_roots


class SubscriptionsMixin:
    if TYPE_CHECKING:
        download_dir: str
        _follow_dir: Any
        log: Any
        _push: Any
        _start_download_job: Any

    def _subscription_owner(self) -> str:
        return getattr(self, "owner", "") or ""

    def _owned_subscription(self, subscription_id: str):
        """The caller's own subscription with this id, or None.

        Every method here takes an id, and in multi-user mode ids from one
        account must not act on another's rows — get_subscriptions() only
        ever shows an account its own.
        """
        from ..core.subscriptions import get

        sub = get(subscription_id)
        if sub is None or sub.owner != self._subscription_owner():
            return None
        return sub

    def _start_subscription_scheduler(self, api_for_owner=None):
        """Starts the scheduler for scheduled subscriptions, once per instance.

        `api_for_owner(owner)` is the Api instance that checks and downloads
        for that owner — multi-user --web passes its per-account registry.
        Without it (the desktop window, single-user --web) this instance does
        it all. Safe to call again: the desktop calls it on every page load.
        """
        from ..core.subscription_scheduler import SubscriptionScheduler

        existing = getattr(self, "_subscription_scheduler", None)
        if existing is not None:
            return existing

        def resolve(owner: str):
            return api_for_owner(owner) if api_for_owner is not None else self

        scheduler = SubscriptionScheduler(
            lambda sub: resolve(sub.owner)._run_scheduled_check(sub)
        )
        scheduler.start()
        self._subscription_scheduler = scheduler
        return scheduler

    def get_subscriptions(self) -> list | dict:
        """Every followed artist and playlist, with its last check and schedule."""
        try:
            from ..core.subscriptions import list_all

            return [s.to_dict() for s in list_all(owner=self._subscription_owner())]
        except Exception as e:
            return {"error": str(e)}

    def add_subscription(
        self,
        url: str,
        name: str = "",
        include_groups: str | None = None,
        output_dir: str = "",
        interval_minutes: int = 0,
        config: dict | None = None,
    ) -> dict:
        roots = getattr(self, "account_roots", None)
        if (
            output_dir
            and roots is not None
            and not inside_roots(os.path.expanduser(output_dir), roots)
        ):
            return {
                "ok": False,
                "error": "Access denied: path is outside approved directories",
            }
        try:
            from ..core.subscriptions import add

            sub = add(
                url,
                name=name,
                include_groups=include_groups,
                # Falls back to whatever folder this Api instance downloads
                # into, which in multi-user mode is the caller's own — a
                # subscription must not write into someone else's directory.
                output_dir=output_dir or self._follow_dir(),
                owner=self._subscription_owner(),
                interval_minutes=interval_minutes,
                download_config=config,
            )
            # Its picture and description, so the row is more than a link.
            # Best effort: following works without them, and the page asks
            # again (refresh_subscription_details) for a row still lacking.
            sub = self._describe_subscription(sub) or sub
            return {"ok": True, "subscription": sub.to_dict()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _describe_subscription(self, sub):
        """Reads and stores `sub`'s name, picture and description. Returns
        the updated subscription, or None when the lookup failed."""
        from ..core.loop_runner import run_sync
        from ..core.subscriptions import describe_async, set_details

        try:
            details = run_sync(describe_async(sub.url))
        except Exception as exc:
            self.log(f"Could not read details for {sub.url}: {exc}", "debug")
            return None
        return set_details(
            sub.id,
            name=details.get("name", ""),
            image_url=details.get("image_url", ""),
            subtitle=details.get("subtitle", ""),
        )

    def refresh_subscription_details(self, subscription_id: str) -> dict:
        """Looks up the picture and description of a followed artist or
        playlist again, for a row followed before they were stored."""
        sub = self._owned_subscription(subscription_id)
        if sub is None:
            return {"ok": False, "error": "No such subscription."}
        updated = self._describe_subscription(sub)
        if updated is None:
            return {"ok": False, "error": "Could not read its details."}
        return {"ok": True, "subscription": updated.to_dict()}

    def remove_subscription(self, subscription_id: str) -> dict:
        try:
            from ..core.subscriptions import remove

            if self._owned_subscription(subscription_id) is None:
                return {"ok": False, "error": "No such subscription."}
            return {"ok": True, "removed": remove(subscription_id)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_subscription_enabled(self, subscription_id: str, enabled: bool) -> dict:
        try:
            from ..core.subscriptions import set_enabled

            if self._owned_subscription(subscription_id) is None:
                return {"ok": False, "error": "No such subscription."}
            return {"ok": True, "updated": set_enabled(subscription_id, bool(enabled))}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_subscription_interval(
        self,
        subscription_id: str,
        interval_minutes: int,
        config: dict | None = None,
    ) -> dict:
        """Checks this subscription every `interval_minutes` (0: only on
        demand), downloading what is new with `config` — the page's current
        download settings, saved for checks that run with no page open.
        """
        try:
            from ..core.subscriptions import get, set_schedule

            if self._owned_subscription(subscription_id) is None:
                return {"ok": False, "error": "No such subscription."}
            set_schedule(subscription_id, interval_minutes, config)
            subscription = get(subscription_id)
            if subscription is None:
                return {"ok": False, "error": "No such subscription."}
            return {"ok": True, "subscription": subscription.to_dict()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def reset_subscription(self, subscription_id: str) -> dict:
        """Forgets what this subscription has seen, so the whole back
        catalogue counts as new on the next check with backfill on.
        """
        try:
            from ..core.subscriptions import forget_seen

            if self._owned_subscription(subscription_id) is None:
                return {"ok": False, "error": "No such subscription."}
            forget_seen(subscription_id)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def check_subscriptions(
        self, download: bool = False, config: dict | None = None
    ) -> dict:
        """Checks every enabled subscription in the background.

        `download=False` (the default) only reports what is new — the same
        "show me before you fetch it" step the local-tagging scan offers,
        and for the same reason: a discography's worth of downloads should
        be something you agreed to. `config` is the page's download settings;
        it is also saved on the subscriptions, so scheduled downloads follow
        settings changed since they were scheduled.
        """
        threading.Thread(
            target=self._check_subscriptions_thread,
            args=(bool(download), config),
            daemon=True,
        ).start()
        return {"status": "started"}

    def redownload_subscriptions(
        self, subscription_ids: list | None = None, config: dict | None = None
    ) -> dict:
        """Queues the whole catalogue of the chosen subscriptions (issue #303).

        "Check & download" fetches only what is new since the last check, so
        an artist followed before Mornye had seen its back catalogue never
        had most of its tracks downloaded. This forgets what each chosen
        subscription has seen and downloads everything it lists. Tracks that
        are already in the library are skipped by the downloader, as on any
        re-run, so pressing it twice costs lookups, not transfers.

        `subscription_ids` empty or None means every enabled subscription.
        """
        from ..core.subscriptions import list_all

        owner = self._subscription_owner()
        wanted = {str(i) for i in (subscription_ids or []) if str(i).strip()}
        subs = [
            sub
            for sub in list_all(owner=owner, enabled_only=not wanted)
            if not wanted or sub.id in wanted
        ]
        if not subs:
            return {"ok": False, "error": "Nothing selected to download."}
        threading.Thread(
            target=self._redownload_subscriptions_thread,
            args=(subs, config),
            daemon=True,
        ).start()
        return {"ok": True, "status": "started", "count": len(subs)}

    def _redownload_subscriptions_thread(self, subs, config: dict | None) -> None:
        from ..core.subscriptions import (
            check_async,
            forget_seen,
            update_download_config,
        )

        owner = self._subscription_owner()
        results = []
        try:
            if config:
                update_download_config(owner, config)
            for sub in subs:
                forget_seen(sub.id)
                results.append(run_sync(check_async(sub, backfill=True)))
        except Exception as e:
            self.log(f"Download of followed catalogues failed: {e}", "error")
            self._push("subscriptionsChecked", {"error": str(e)})
            return
        total = sum(len(r.new) for r in results)
        self.log(
            f"Queueing the full catalogue of {len(results)} subscription(s): "
            f"{total} item(s).",
            "info",
        )
        self._push(
            "subscriptionsChecked",
            {"results": [r.to_dict() for r in results], "new": total},
        )
        self._download_subscription_results(results, config)

    def _check_subscriptions_thread(
        self, download: bool, config: dict | None = None
    ) -> None:
        from ..core.subscriptions import check_all_async, update_download_config

        owner = self._subscription_owner()
        try:
            if config:
                update_download_config(owner, config)
            results = run_sync(check_all_async(owner=owner))
        except Exception as e:
            self.log(f"Subscription check failed: {e}", "error")
            self._push("subscriptionsChecked", {"error": str(e)})
            return

        payload = [r.to_dict() for r in results]
        total_new = sum(len(r.new) for r in results)
        self.log(
            f"Checked {len(results)} subscription(s): {total_new} new item(s).",
            "info",
        )
        self._push("subscriptionsChecked", {"results": payload, "new": total_new})

        if download:
            # Also with nothing new: a followed playlist that only lost or
            # reordered tracks still gets its M3U rewritten (issue #280).
            self._download_subscription_results(results, config)

    def _run_scheduled_check(self, sub) -> None:
        """One subscription's turn on the scheduler: check, report, download.

        Always downloads what it finds — putting a subscription on a timer is
        the agreement the manual "Check & download" button asks for each time.
        """
        from ..core.subscriptions import check_async

        result = run_sync(check_async(sub))
        label = result.artist_name or sub.name or sub.url
        if result.error:
            self.log(f"Scheduled check of {label} failed: {result.error}", "warn-quiet")
        elif result.new:
            self.log(f"{label}: {len(result.new)} new item(s) — downloading.", "info")
        self._push(
            "subscriptionsChecked",
            {"results": [result.to_dict()], "new": len(result.new), "scheduled": True},
        )
        if not result.error:
            self._download_subscription_results([result])

    def _download_subscription_results(
        self, results, config: dict | None = None
    ) -> None:
        """Queues every new item for download, on the ordinary download path.

        A playlist's new tracks go as one job, with the metadata the check
        already fetched. An artist's new releases go one job each, whole —
        each release's tracks are looked up first, which is what the GUI's
        own fetch does before a download.
        """
        unfetched = 0
        unqueued = 0
        for result in results:
            sub = result.subscription
            settings = dict(config or sub.download_config or {})
            if result.error:
                continue
            if (
                sub.kind == "playlist"
                and result.playlist_tracks
                and not result.new_tracks
            ):
                # Nothing to download, but the playlist may have lost or
                # reordered tracks since the last check: its M3U follows the
                # current listing, as the download job does when tracks were
                # added (issue #280).
                self._refresh_subscription_m3u(
                    settings,
                    result.artist_name or sub.name or "",
                    result.playlist_tracks,
                )
                continue
            if result.new_tracks:
                if not self._queue_subscription_tracks(
                    result.new_tracks,
                    sub.url,
                    settings,
                    whole=False,
                    playlist_name=result.artist_name or sub.name or "",
                    playlist_tracks=result.playlist_tracks,
                ):
                    unqueued += 1
                continue
            for release in result.new:
                try:
                    tracks = self._release_tracks(release.url)
                    if tracks and not self._queue_subscription_tracks(
                        tracks, release.url, settings, whole=True
                    ):
                        unqueued += 1
                except Exception as e:
                    # Quiet, then counted: a check that covers many
                    # subscriptions can fail on many releases at once.
                    unfetched += 1
                    self.log(f"Could not fetch {release.title}: {e}", "warn-quiet")
        if unfetched:
            self.log(
                f"{unfetched} new release(s) could not be fetched — "
                "see the Logs view for which.",
                "warn",
            )
        if unqueued:
            # One line for the whole check, like `unfetched` above: a large
            # sync used to log an error per release it could not queue
            # (issue #271).
            self.log(
                f"{unqueued} new release(s) could not be queued for download — "
                "see the Logs view for why.",
                "error",
            )

    def _refresh_subscription_m3u(
        self, settings: dict, playlist_name: str, tracks: list
    ) -> None:
        """Rewrites a followed playlist's M3U to its current listing.

        Never fails the check: a playlist not downloaded yet, or one with
        playlist files switched off, simply has no M3U to rewrite.
        """
        writer = getattr(self, "_write_playlist_m3u", None)
        if writer is None or not playlist_name.strip():
            return
        try:
            result = writer(settings, playlist_name, tracks, quiet=True)
        except Exception as exc:
            self.log(
                f"Could not update the playlist file of {playlist_name}: {exc}",
                "warn-quiet",
            )
            return
        if not result.get("ok"):
            self.log(
                f"Playlist file of {playlist_name} not updated: {result.get('error')}",
                "debug",
            )

    def _release_tracks(self, url: str) -> list:
        from ..core.tracklist import metadata_client_for
        from ..application.download_engine import _call_metadata_get_url

        result = run_sync(_call_metadata_get_url(metadata_client_for(url), url))
        return list(result[1] or [])

    def _queue_subscription_tracks(
        self,
        tracks: list,
        source_url: str,
        config: dict,
        *,
        whole: bool,
        playlist_name: str = "",
        playlist_tracks: list | None = None,
    ) -> bool:
        """Queues one batch; False when it could not be queued.

        Failures are logged quietly here and summed up by the caller, so a
        check that finds many releases reports one line, not one each.
        """
        # A self-contained job (see MornyeAPI.run_download_job): queued in
        # --web mode, where it survives a restart, and run right away
        # otherwise. No "session", so it finishes as a background download —
        # no page asked for it.
        payload = {
            "indices": list(range(len(tracks))),
            "tracks": [t.model_dump(mode="json") for t in tracks],
            "source_url": source_url,
            "whole": whole,
            "config": dict(config),
        }
        if playlist_name:
            # Only the added tracks are downloaded, so the batch runs as
            # loose tracks and never learns it came from a playlist: the
            # name rides along so they land in the same playlist subfolder
            # a full download of it would have made (issue #263).
            payload["playlist_name"] = playlist_name
        if playlist_tracks is not None:
            payload["playlist_tracks"] = [
                track.model_dump(mode="json") for track in playlist_tracks
            ]
        queue = getattr(self, "_subscription_download_queue", None)
        if queue is None:
            self._start_download_job(payload)
            return True

        # Multi-user --web: through the account-aware queue, so a scheduled
        # download is quota-checked and survives a restart like every other
        # one. `owner` rides in the payload because the queue thread has no
        # request to read it from (see webapp._run_queued_download).
        #
        # Deliberately not self._download_queue: download_tracks() submits to
        # that one and the multi-user handler calls download_tracks(), so a
        # job set on these instances would re-queue itself forever.
        owner = self._subscription_owner()
        try:
            # Past the per-owner pending cap, which guards the submit
            # endpoint against a looping client, not the scheduler: the
            # account quota still applies (issue #271).
            queue.submit(
                owner, {**payload, "owner": owner}, enforce_pending_limit=False
            )
        except Exception as exc:
            self.log(
                f"Could not queue {len(tracks)} new track(s) for download: {exc}",
                "warn-quiet",
            )
            return False
        return True
