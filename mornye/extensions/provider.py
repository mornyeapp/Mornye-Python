"""extensions/provider.py — JSExtensionProvider.

Adapts a JavaScript extension to the Mornye BaseProvider contract.

Download flow via extension:
  1. checkAvailability(isrc, title, artist, options)
       → { available, track_id } or { available: False }
  2. download(track_id, quality, output_path, onProgress)
       → { success, file_path, title, artist, ... }
  3. Convert the result to DownloadResult and apply tags if absent.

Direct URL flow (e.g. user pastes a SoundCloud link):
  1. handleURL(url) → { type: "track"|"album", ... }
  2. download(...)

The provider is registered in PROVIDER_REGISTRY with key "ext:{name}",
e.g. "ext:soundcloud", "ext:pandora".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import queue
import re
import shutil
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from typing import Self

from mornye.core.base import BaseProvider
from mornye.core.errors import ErrorKind, MornyeError, error_kind_of
from mornye.core.models import DownloadResult, TrackMetadata
from mornye.core.output_lock import output_path_lock
from mornye.core.quality import normalize_quality
from mornye.core.link_resolver import LinkResolver
from mornye.core.loop_runner import spawn
from mornye.core.text_match import track_identity_mismatch
from mornye.core.signed_session_mobile import SignedSessionClient

from .manager import ExtensionManager, InstalledExtension
from . import local_network
from .sandbox import network_grants
from .storage import ExtensionStorage
from .runtime import ExtensionRuntimeError, JSRuntime
from .runtime_features import signed_fetch, signed_session_client

logger = logging.getLogger(__name__)


def complete_url_track(
    item: dict, get_track: Callable[[str], Any], ext_name: str = ""
) -> dict:
    """The song itself when handleUrl answered with a stand-in.

    YouTube Music's handleUrl, written for the mobile app that asks again,
    answers a video link it has not cached with
    `{"title": "Loading...", "artist": "", "duration": 0}` and fetches the
    rest in the background. Taken as the answer, that named the song
    "Loading..." by "Unknown". A track with neither artist nor duration is
    asked for again through getTrack, which waits for the data; the stand-in
    stays only when that brings nothing better.
    """
    has_artist = any(item.get(key) for key in ("artists", "artist"))
    has_duration = any(item.get(key) for key in ("duration_ms", "duration"))
    track_id = str(item.get("id") or "").strip()
    if has_artist or has_duration or not track_id:
        return tidy_youtube_track(item)
    try:
        full = get_track(track_id)
    except Exception as exc:
        logger.debug("[%s] getTrack(%s) failed: %s", ext_name, track_id, exc)
        return item
    if isinstance(full, dict) and (full.get("name") or full.get("title")):
        return tidy_youtube_track(full)
    return item


#: What a music video's title says about the upload rather than the song.
_YT_TITLE_NOISE = re.compile(
    r"\s*[(\[](?:official\s+)?(?:music\s+|lyrics?\s+|hd\s+|4k\s+)?"
    r"(?:video|audio|visuali[sz]er|lyrics?)(?:\s+ufficiale|\s+oficial)?"
    r"(?:\s+(?:hd|4k))?[)\]]"
    r"|\s*[(\[]video\s+ufficiale[)\]]",
    re.IGNORECASE,
)
_YT_TITLE_SEPARATOR = re.compile(r"\s+[-–—]\s+")
_ARTIST_SPLIT = re.compile(r"\s*(?:,|&|\bx\b|\bfeat\.?|\bft\.?|\bwith\b)\s*", re.I)


def _artist_names(value: Any) -> set[str]:
    if isinstance(value, list):
        value = ", ".join(
            str(v.get("name") if isinstance(v, dict) else v) for v in value if v
        )
    return {n.casefold() for n in _ARTIST_SPLIT.split(str(value or "")) if n}


def tidy_youtube_track(item: dict) -> dict:
    """A YouTube video's title as the song's title.

    A video found through the YouTube search, not a song of YouTube Music's
    own catalogue, is titled the way its uploader typed it:
    "Enzo Dong - Higuain (Official Video)". Its artist is already the
    channel's, so the title kept the artist twice and the upload's labels,
    on screen and in the downloaded file's tags and name. The leading
    "Artist - " goes when every name in it is one of the track's artists;
    anything else in the title is left as it was.
    """
    source = str(item.get("source") or item.get("provider_id") or "").lower()
    if "youtube" not in source and not source.startswith("ytmusic"):
        return item
    key = "name" if item.get("name") else "title"
    title = str(item.get(key) or "")
    tidy = _YT_TITLE_NOISE.sub("", title).strip()
    parts = _YT_TITLE_SEPARATOR.split(tidy, maxsplit=1)
    if len(parts) == 2 and parts[1].strip():
        credited = _artist_names(item.get("artists") or item.get("artist"))
        named = _artist_names(parts[0])
        if named and credited and named <= credited:
            tidy = parts[1].strip()
    tidy = tidy or title
    # A video has no album: it is released as a single, named after itself,
    # so the album tag and the album subfolder say "Higuain", not "Unknown".
    album = item.get("album_name") or item.get("album")
    if isinstance(album, dict):
        album = album.get("name")
    has_album = isinstance(album, str) and album.strip() not in ("", "Unknown")
    if tidy == title and has_album:
        return item
    return {
        **item,
        key: tidy,
        **({} if has_album or not tidy else {"album_name": tidy}),
    }


def _human_bytes(size: float) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


#: Setting values applied on top of what is saved for an extension, for
#: the running process only. Filled from the legacy ``--tidal-api`` /
#: ``--qobuz-local-api`` options by ``apply_legacy_endpoint_options``.
_SETTING_OVERRIDES: dict[str, dict[str, Any]] = {}

#: Legacy download option -> (extension, setting) it now stands for.
LEGACY_ENDPOINT_SETTINGS: dict[str, tuple[str, str]] = {
    "tidal_custom_api": ("tidal-web", "customEndpoint"),
    "qobuz_local_api_url": ("qobuz-web", "customEndpoint"),
}


def set_setting_override(ext_name: str, key: str, value: Any) -> None:
    """Override one setting of ``ext_name`` for this process; ``None`` or an
    empty string removes the override."""
    overrides = _SETTING_OVERRIDES.setdefault(ext_name, {})
    if value is None or (isinstance(value, str) and not value.strip()):
        overrides.pop(key, None)
    else:
        overrides[key] = value.strip() if isinstance(value, str) else value


def apply_legacy_endpoint_options(options: object) -> None:
    """Point tidal-web / qobuz-web at the endpoints in the legacy options.

    ``tidal_custom_api`` and ``qobuz_local_api_url`` used to configure
    built-in providers. They now set the extensions' ``customEndpoint``
    setting for this process, without touching the saved settings; an
    empty value removes the override again.
    """
    for attr, (ext_name, key) in LEGACY_ENDPOINT_SETTINGS.items():
        set_setting_override(ext_name, key, str(getattr(options, attr, None) or ""))


def _concatenate_files(parts: list[Any], destination: Path) -> None:
    """Appends `parts` in order into `destination`, one buffer at a time."""
    with open(destination, "wb") as out_f:
        for part in parts:
            with open(part, "rb") as part_f:
                shutil.copyfileobj(part_f, out_f, 1024 * 1024)


#: One percent: a progress fraction cut down to a whole percent can be up
#: to this far below the real one; a rounded one, half of it either way.
_PERCENT_STEP = 0.01


class _TransferProgress:
    """What is actually known about one download's byte counts.

    Two things report on the same transfer — the bridge's `progress`
    messages and the disk poller — and they know different amounts. The
    bridge has the Content-Length when the extension streams through
    `global.file.download`; the poller only ever has the size on disk. This
    holds whichever is better, so the progress bar is fed real bytes and the
    poller stops guessing the moment the bridge starts reporting.
    """

    __slots__ = (
        "bridge_reporting",
        "bytes_on_disk",
        "estimate",
        "estimate_range",
        "first_byte_at",
        "total_bytes",
    )

    def __init__(self) -> None:
        self.bytes_on_disk = 0
        self.total_bytes = 0
        #: The bridge has sent at least one event carrying real byte counts.
        self.bridge_reporting = False
        #: time.monotonic() when the first audio byte was seen, by the bridge
        #: or on disk. Before it, the extension was still asking its service
        #: for the stream (tickets, URLs, keys, rate-limit waits): the
        #: "Download finished" line keeps that apart from the transfer.
        self.first_byte_at: float | None = None
        #: The last size estimate_total() gave, kept while new reports agree,
        #: and the sizes every report so far allows.
        self.estimate = 0
        self.estimate_range: tuple[float, float] = (0.0, math.inf)

    def saw_bytes(self, received: int | None) -> None:
        """Note when the first byte of the transfer arrived."""
        if self.first_byte_at is None and int(received or 0) > 0:
            self.first_byte_at = time.monotonic()

    def note(
        self, received: int, total: int | None, *, from_bridge: bool = False
    ) -> None:
        """Record a report. `from_bridge` marks it as the bridge's own bytes.

        The flag is separate from `total` because a chunked response has no
        Content-Length: the bridge still knows exactly how many bytes it has
        received, and that it is reporting at all is what tells the disk
        poller to stand down. Tying the two together let a total-less
        transfer be overwritten by the poller's guesses.
        """
        self.saw_bytes(received)
        self.bytes_on_disk = max(self.bytes_on_disk, int(received or 0))
        if total:
            self.total_bytes = int(total)
        if from_bridge or total:
            self.bridge_reporting = True

    def estimate_total(self, fraction: float) -> int:
        """The full size implied by `fraction` of the bytes written so far.

        Only useful for an extension that reports a fraction without a
        Content-Length. Below 1% the division amplifies noise into a wildly
        wrong total, and a wrong total is worse than none: it draws a bar
        that fills and then keeps going. Unknown (0) is the honest answer
        there, and it renders as an indeterminate bar.
        """
        if self.total_bytes:
            return self.total_bytes
        if fraction < 0.01 or self.bytes_on_disk <= 0:
            return 0
        fraction = min(1.0, fraction)
        # Extensions report whole percents, rounded or cut down, so "27%" is
        # anything from 26.5 to 28, and dividing by it moved the total at
        # every event (37.9, 35.7, 36.8 MB for one file). Each report gives a
        # range of sizes; the ranges of all of them narrow around the real
        # one, and the shown total moves only when it falls outside.
        low = self.bytes_on_disk / min(1.0, fraction + _PERCENT_STEP)
        high = self.bytes_on_disk / max(fraction - _PERCENT_STEP / 2, 1e-9)
        lo, hi = self.estimate_range
        lo, hi = max(lo, low), min(hi, high)
        if lo > hi:
            # The reports disagree (a percent that does not follow the
            # bytes): this one alone decides.
            lo, hi = low, high
        self.estimate_range = (lo, hi)
        if not (self.estimate and lo <= self.estimate <= hi):
            # This report's own figure when every report allows it, the
            # middle of what they allow otherwise.
            point = self.bytes_on_disk / fraction
            self.estimate = int(point if lo <= point <= hi else (lo + hi) / 2)
        return max(self.estimate, self.bytes_on_disk)


def _timing_note(
    written: int,
    elapsed: float,
    started_at: float,
    first_byte_at: float | None,
    ended_at: float,
) -> str:
    """The bracket after "Download finished: … in N s".

    The extension's download() first asks its service for the stream
    (tickets, URLs, decryption keys, rate-limit waits) and only then moves
    bytes. Dividing the file by the whole call made a 3-second transfer
    after 10 seconds of waiting read as 2 MB/s. When the first byte was
    seen, the two are reported apart and the speed is the transfer's own.
    """
    if not written or elapsed <= 0:
        return ""
    mb = written / (1024 * 1024)
    if first_byte_at is None or not started_at <= first_byte_at < ended_at:
        return f" ({mb / elapsed:.1f} MB/s)"
    preparing = first_byte_at - started_at
    transfer = ended_at - first_byte_at
    return (
        f" (preparing {preparing:.1f}s, transfer {transfer:.1f}s "
        f"at {mb / transfer:.1f} MB/s)"
    )


class JSExtensionProvider(BaseProvider):
    """Provider that delegates downloads and metadata to a JavaScript extension.

    Supports PARALLEL DOWNLOADS thanks to a Process Pool of JSRuntime.
    Instead of a single blocking Node.js process, creates up to `max_runtimes`
    simultaneous processes to download tracks at the same speed as native providers.
    """

    # This provider embeds service-response release fields (label, UPC,
    # credits, MusicBrainz matches) before returning. The host fallback tagger
    # must not overwrite those fields.
    handles_metadata_injection = True

    def __init__(
        self,
        ext_id: str,
        settings: dict | None = None,
        ext_dir: str | None = None,
        node_executable: str = "node",
        timeout_s: int = 180,
        signed_requests: bool = True,
    ) -> None:
        """`signed_requests=False` gives the extension no signed session:
        ``session.signedFetch`` answers with an error, so the extension is
        left with whatever public sources it falls back to. Nothing is
        signed, no verification starts."""
        super().__init__(timeout_s=timeout_s)

        self._timeout_s = timeout_s
        self._node_executable = node_executable
        self._progress_cb = None
        self._stop_event = None

        self._mgr = ExtensionManager(ext_dir=ext_dir)
        self._ext: InstalledExtension = self._load_extension(ext_id)
        self.name = f"ext:{self._ext.name}"

        # Merge settings
        self._settings = self._ext.default_settings()
        if settings:
            self._settings.update(settings)
        disk_settings = self._mgr.load_settings(ext_id)
        self._settings.update(disk_settings)
        self._settings.update(_SETTING_OVERRIDES.get(self._ext.name, {}))
        if settings:
            self._settings.update(settings)

        # signedSession configuration
        self._signed_session: SignedSessionClient | None = None
        if signed_requests:
            self._signed_session = signed_session_client(self._ext.manifest)

        # Shared by every runtime in the pool below: what the extension saved
        # with storage.set survives restarts, encrypted (extensions/storage.py).
        self._storage = ExtensionStorage(self._ext.name)

        # --- RUNTIME POOL CONFIGURATION ---
        self._max_runtimes = 2
        self._runtimes_created = 0
        self._idle_runtimes: queue.Queue[Any] = queue.Queue()
        self._all_runtimes: list[Any] = []
        self._runtime_lock = threading.Lock()
        self._active_calls = 0
        self._active_calls_condition = threading.Condition(self._runtime_lock)

    # ─────────────────────── BaseProvider overrides ───────────

    def set_progress_callback(self, cb) -> None:
        """Saves the progress callback provided by the Downloader."""
        super().set_progress_callback(cb)

    def set_stop_event_async(self, event: asyncio.Event) -> None:
        """Saves the stop event (timeout/cancellation) provided by the Downloader."""
        self._stop_event = event

    def set_stop_event(self, event) -> None:
        """Synchronous backward compatibility."""
        self._stop_event = event

    def _stop_requested(self) -> bool:
        """Whether the run that owns this provider has been called off.

        Read from the pool's worker threads as well as the event loop, which
        is safe: `asyncio.Event.is_set()` only reads a flag. Setting it is
        the download loop's job (see downloader.download_one_async), and what
        this gates is starting *new* work — a node process already streaming
        a file runs to its own end.
        """
        event = self._stop_event
        return event is not None and event.is_set()

    # ─────────────────────── quality ──────────────────────────

    @property
    def quality_options(self) -> list[dict]:
        """The ``qualityOptions`` this extension's manifest declares."""
        from .quality_options import quality_options

        manifest = getattr(getattr(self, "_ext", None), "manifest", None) or {}
        return quality_options(manifest)

    def select_quality(self, requested: Any, override: str | None = None) -> Any:
        """The declared quality id for a Mornye tier, token or user pick.

        See ``quality_options.pick_quality_option``. With no declared
        options the request passes through unchanged.
        """
        from .quality_options import pick_quality_option

        return pick_quality_option(
            self.quality_options,
            None if requested is None else str(requested),
            override,
        )

    # ─────────────────────── helpers ──────────────────────────

    def _load_extension(self, ext_id: str) -> InstalledExtension:
        ext = self._mgr.get_installed(ext_id)
        if ext is None:
            msg = (
                f"Extension '{ext_id}' not installed. "
                f"Use ExtensionManager().install('{ext_id}') first."
            )
            raise ValueError(
                msg,
            )
        return ext

    async def _session_signed_fetch_handler(
        self,
        method: str,
        path: str,
        body: Any,
        headers: dict,
    ) -> dict:
        return await signed_fetch(self._ext.manifest, method, path, body, headers)

    def _create_runtime(self) -> JSRuntime:
        """Creates a new isolated instance of the Node.js process."""
        rt = JSRuntime(
            ext_path=self._ext.index_js,
            settings=self._settings,
            node_executable=self._node_executable,
            startup_timeout=30.0,
            session_handler=(
                self._session_signed_fetch_handler
                if self._signed_session is not None
                else None
            ),
            cancelled_probe=self._stop_requested,
            ext_name=self._ext.name,
            granted_hosts=network_grants(
                self._ext.manifest,
                self._settings,
                local_network=local_network.is_allowed(self._ext.name),
            ),
            storage=self._storage,
        )
        rt.start()
        return rt

    @contextlib.contextmanager
    def _acquire_runtime(self):
        """Pool manager: provides an available Node.js runtime, creating it if necessary."""
        rt = None
        try:
            # Try to get an already-started and free Node process
            rt = self._idle_runtimes.get_nowait()
        except queue.Empty:
            # If all are busy, can we create a new one?
            with self._runtime_lock:
                if self._runtimes_created < self._max_runtimes:
                    rt = self._create_runtime()
                    self._runtimes_created += 1
                    self._all_runtimes.append(rt)

        # If we're at the max process limit, we need to wait for one to free up
        if rt is None:
            try:
                rt = self._idle_runtimes.get(timeout=self._timeout_s)
            except queue.Empty:
                raise MornyeError(
                    kind=ErrorKind.NETWORK_ERROR,
                    message="Timeout: all extension processes are busy.",
                    provider=self.name,
                ) from None

        try:
            yield rt
        finally:
            # After work is done (e.g. download finished), put the process back in the pool
            self._idle_runtimes.put(rt)

    def _call(
        self, method: str, *args, call_timeout_s: float | None = None, **kw
    ) -> Any:
        """Calls `method` in the extension. `call_timeout_s` overrides the
        provider's timeout for this one call: one runtime serves quick
        per-track calls and slow whole-page ones (a home feed built from a
        dozen pages), and a single limit fitted one of them only."""
        if self._stop_requested():
            # Refused rather than queued: this runs in a pool thread, and by
            # the time one is free the run it belongs to may be long gone.
            raise MornyeError(
                kind=ErrorKind.UNAVAILABLE,
                message="the run was cancelled",
                provider=self.name,
            )
        with self._active_calls_condition:
            self._active_calls += 1
        try:
            # Acquire a "worker" from the Pool and assign it the task
            with self._acquire_runtime() as rt:
                timeout = self._timeout_s if call_timeout_s is None else call_timeout_s
                return rt.call(method, *args, timeout=timeout, **kw)
        except ExtensionRuntimeError as e:
            # An extension that has no such function is not a network
            # problem: nothing was sent, and trying again cannot help.
            missing = f"No method: {method}" in str(e)
            raise MornyeError(
                kind=ErrorKind.UNAVAILABLE if missing else ErrorKind.NETWORK_ERROR,
                message=(
                    f"the extension does not implement {method}()"
                    if missing
                    else str(e)
                ),
                provider=self.name,
            ) from e
        finally:
            with self._active_calls_condition:
                self._active_calls -= 1
                self._active_calls_condition.notify_all()

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        """Waits until timed-out background extension calls have returned."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._active_calls_condition:
            while self._active_calls:
                if deadline is None:
                    self._active_calls_condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._active_calls_condition.wait(remaining)
            return True

    async def wait_for_idle_async(self, timeout: float | None = None) -> bool:
        return await asyncio.to_thread(self.wait_for_idle, timeout)

    def close(self) -> None:
        """Forcefully closes all Node.js processes in the Pool."""
        self.wait_for_idle(5.0)
        with self._runtime_lock:
            for rt in self._all_runtimes:
                with contextlib.suppress(Exception):
                    rt.stop()
            self._all_runtimes.clear()
            self._runtimes_created = 0

            # Empty the waiting room
            while not self._idle_runtimes.empty():
                try:
                    self._idle_runtimes.get_nowait()
                except queue.Empty:
                    break

        if self._signed_session is not None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(self._signed_session.aclose())
            else:
                spawn(self._signed_session.aclose())

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # ─────────────────────── API estesa ───────────────────────

    def check_availability(
        self,
        isrc: str,
        track_name: str,
        artist_name: str,
        options: dict | None = None,
    ) -> dict:
        return self._call(
            "checkAvailability",
            isrc,
            track_name,
            artist_name,
            options or {},
        ) or {"available": False}

    def _provider_key(self) -> str:
        """The catalog name understood by the cross-platform resolver."""
        return re.sub(
            r"-(?:web|py)$",
            "",
            self._ext.name.removeprefix("ext:").lower(),
        )

    @staticmethod
    def _spotify_track_url(metadata: TrackMetadata) -> str:
        """Return a Spotify URL only when the metadata really identifies Spotify.

        Provider-native ids such as ``apple_123`` or ``deezer_456`` must not
        be interpolated into a Spotify URL: the resolver would then return a
        plausible but unrelated cross-catalogue match.
        """
        external_url = str(metadata.external_url or "").strip()
        match = re.search(
            r"https?://open\.spotify\.com/track/([A-Za-z0-9]{22})(?:[/?#]|$)",
            external_url,
            re.IGNORECASE,
        )
        if not match:
            match = re.fullmatch(
                r"spotify:track:([A-Za-z0-9]{22})",
                external_url,
                re.IGNORECASE,
            )
        if match:
            return f"https://open.spotify.com/track/{match.group(1)}"

        raw_id = str(metadata.id or "").strip()
        uri_match = re.fullmatch(
            r"spotify:track:([A-Za-z0-9]{22})",
            raw_id,
            re.IGNORECASE,
        )
        if uri_match:
            raw_id = uri_match.group(1)
        elif raw_id.lower().startswith("spotify_"):
            raw_id = raw_id[8:]
        if re.fullmatch(r"[A-Za-z0-9]{22}", raw_id):
            return f"https://open.spotify.com/track/{raw_id}"
        return ""

    @staticmethod
    def _provider_track_id(provider: str, url: str) -> str:
        """Extract a native track id from a resolver URL."""
        value = str(url or "").strip()
        if not value:
            return ""
        if provider in {"tidal", "qobuz", "deezer"}:
            match = re.search(r"/track/(\d+)(?:[/?#]|$)", value, re.IGNORECASE)
            return match.group(1) if match else ""
        if provider == "amazon":
            match = re.search(
                r"/tracks?/(B[0-9A-Z]{9})(?:[/?#]|$)", value, re.IGNORECASE
            )
            if match:
                return match.group(1).upper()
            match = re.search(
                r"[?&]trackAsin=([A-Z0-9]{10})(?:[&#]|$)", value, re.IGNORECASE
            )
            return match.group(1).upper() if match else ""
        return ""

    async def _provider_match_options(
        self, metadata: TrackMetadata, *, resolve_links: bool = True
    ) -> dict[str, Any]:
        """Build provider-specific match hints without changing extensions.

        The resolver is best effort.  Every JavaScript provider already has
        its own ISRC/title/artist fallback, so a resolver outage must never
        make a previously downloadable track unavailable.
        """
        source = (
            str((metadata.extra_info or {}).get("provider_id") or "").strip().lower()
        )
        track_hint: dict[str, Any] = {
            "name": metadata.title,
            "artists": metadata.artists,
            "album_name": metadata.album,
            "duration_ms": metadata.duration_ms,
            "isrc": metadata.isrc,
        }
        if source:
            track_hint["provider_id"] = source
        options: dict[str, Any] = {
            "duration_ms": metadata.duration_ms,
            "spotify_id": metadata.id,
            "track": track_hint,
        }
        # A track this extension's own catalog listed: ask it with its own
        # track ID, not only by ISRC and name (Mornye mobile asks the source
        # provider this way during fallback too).
        own = str((metadata.extra_info or {}).get("source_extension") or "").strip()
        if own and metadata.id and own == self.name.removeprefix("ext:"):
            track_hint["id"] = metadata.id
            return options
        spotify_url = self._spotify_track_url(metadata)
        if not spotify_url:
            return options
        options["spotify_url"] = spotify_url

        provider = self._provider_key()
        if not resolve_links or provider not in {"tidal", "qobuz", "deezer", "amazon"}:
            return options
        try:
            target_url = await LinkResolver().resolve_provider_url_async(
                spotify_url,
                provider,
            )
        except Exception as exc:
            logger.warning(
                "[%s] cross-catalogue link resolution failed for %s: %s",
                self.name,
                provider,
                exc,
            )
            return options
        if not target_url:
            return options

        options[f"{provider}_url"] = target_url
        native_id = self._provider_track_id(provider, target_url)
        if native_id:
            if provider == "amazon":
                # The Amazon extension already treats spotify_id as a native
                # ASIN when it has the ASIN shape.  Keep this compatibility
                # path so no JavaScript change is needed.
                options["amazon_id"] = native_id
                options["spotify_id"] = native_id
            else:
                options[f"{provider}_id"] = native_id
        return options

    def handle_url(self, url: str) -> dict:
        return self._call("handleUrl", url) or {}

    @staticmethod
    def _url_metadata_cover(item: dict) -> str:
        images = item.get("images")
        image: Any
        if isinstance(images, str):
            image = images
        elif isinstance(images, list) and images:
            first = images[0]
            image = (
                first.get("url") or first.get("uri")
                if isinstance(first, dict)
                else first
            )
        else:
            image = ""
        return str(item.get("cover_url") or image or "")

    @classmethod
    def _url_metadata_track(
        cls,
        item: dict,
        *,
        collection: dict | None = None,
        position: int = 0,
        from_album: bool = False,
    ) -> TrackMetadata:
        if not isinstance(item, dict):
            raise MornyeError(
                ErrorKind.METADATA_ERROR,
                "Extension returned a non-object track",
            )
        track_id = str(item.get("id") or "").strip()
        title = str(item.get("name") or item.get("title") or "").strip()
        if not track_id or not title:
            raise MornyeError(
                ErrorKind.METADATA_ERROR,
                "Extension returned a track without an id or title",
            )

        collection = collection or {}
        artists = (
            item.get("artists") or item.get("artist") or collection.get("artists") or ""
        )
        album = item.get("album_name") or ""
        if from_album:
            album = album or collection.get("name") or ""
        total_tracks = len(collection.get("tracks") or []) if from_album else 0
        provider_id = str(item.get("provider_id") or "").strip().lower()
        album_artist = item.get("album_artist") or (
            collection.get("artists") if from_album else ""
        )
        return TrackMetadata(
            id=track_id,
            title=title,
            artists=artists,
            album=album,
            album_artist=album_artist or artists,
            isrc=str(item.get("isrc") or "").strip().upper(),
            track_number=item.get("track_number") or (position if from_album else 0),
            disc_number=item.get("disc_number") or 1,
            total_tracks=item.get("total_tracks") or total_tracks,
            total_discs=item.get("total_discs") or 1,
            duration_ms=item.get("duration_ms") or 0,
            release_date=str(item.get("release_date") or ""),
            cover_url=cls._url_metadata_cover(item)
            or cls._url_metadata_cover(collection),
            external_url=str(
                item.get("external_urls") or item.get("external_url") or ""
            ),
            copyright=str(item.get("copyright") or ""),
            publisher=str(item.get("label") or item.get("publisher") or ""),
            composer=str(item.get("composer") or ""),
            genre=str(item.get("genre") or ""),
            # The album's barcode, for the card's UPC row. Extensions that
            # know it (Qobuz, Beatport, YT Music...) send it on the track or
            # on the collection; it used to be dropped here.
            upc=str(
                item.get("upc")
                or item.get("barcode")
                or (
                    collection.get("upc") or collection.get("barcode")
                    if from_album
                    else ""
                )
                or ""
            ).strip(),
            is_explicit=bool(item.get("explicit")),
            preview_url=str(item.get("preview_url") or ""),
            extra_info={"provider_id": provider_id} if provider_id else {},
            album_id=str(
                item.get("album_id")
                or (collection.get("id") if from_album else "")
                or ""
            ),
            album_url=str(item.get("album_url") or ""),
            artist_id=str(item.get("artist_id") or ""),
            artist_url=str(item.get("artist_url") or ""),
        )

    def get_url(
        self, url: str, **_: Any
    ) -> (
        tuple[str, list[TrackMetadata], str]
        | tuple[str, list[TrackMetadata], str, dict[str, Any]]
    ):
        """Adapt an extension's handleUrl result to the metadata client contract."""
        response = self.handle_url(url)
        if not isinstance(response, dict) or response.get("success") is False:
            reason = response.get("error") if isinstance(response, dict) else ""
            raise MornyeError(
                ErrorKind.TRACK_NOT_FOUND,
                str(reason or "Extension could not resolve the URL"),
                self.name,
            )

        kind = str(response.get("type") or "")
        if kind == "track":
            item = response.get("track")
            if not isinstance(item, dict):
                raise MornyeError(
                    ErrorKind.METADATA_ERROR,
                    "Extension returned no track metadata",
                    self.name,
                )
            item = self._complete_url_track(item)
            track = self._url_metadata_track(item)
            return track.title, [track], track.cover_url

        collection = (
            response.get(kind) if kind in {"album", "playlist", "artist"} else None
        )
        if not isinstance(collection, dict):
            raise MornyeError(
                ErrorKind.METADATA_ERROR,
                f"Extension returned unsupported URL metadata: {kind or 'unknown'}",
                self.name,
            )
        raw_tracks = (
            collection.get("top_tracks")
            if kind == "artist"
            else collection.get("tracks")
        )
        if not isinstance(raw_tracks, list):
            raise MornyeError(
                ErrorKind.METADATA_ERROR,
                "Extension returned no collection tracks",
                self.name,
            )
        tracks = [
            self._url_metadata_track(
                item,
                collection=collection,
                position=position,
                from_album=kind == "album",
            )
            for position, item in enumerate(raw_tracks, start=1)
        ]
        collection_name = str(
            collection.get("name") or collection.get("title") or "Unknown"
        )
        collection_cover = self._url_metadata_cover(collection) or (
            tracks[0].cover_url if tracks else ""
        )
        if kind == "artist":
            from ..core.concerts import normalize_concerts

            concerts = normalize_concerts(collection.get("concerts"))
            if concerts:
                # The artist card's concerts badge reads this.
                return (
                    collection_name,
                    tracks,
                    collection_cover,
                    {"concerts": concerts},
                )
        return collection_name, tracks, collection_cover

    def _complete_url_track(self, item: dict) -> dict:
        return complete_url_track(item, self.get_track, self.name)

    def get_track(self, track_id: str) -> dict:
        return self._call("getTrack", track_id) or {}

    def get_album(self, album_id: str) -> dict:
        return self._call("getAlbum", album_id) or {}

    def get_artist(self, artist_id: str) -> dict:
        return self._call("getArtist", artist_id) or {}

    def get_playlist(self, playlist_id: str) -> dict:
        return self._call("getPlaylist", playlist_id) or {}

    def search_tracks(self, query: str, options: dict | None = None) -> dict:
        return self._call("searchTracks", query, options or {}) or {}

    def custom_search(self, query: str, options: dict | None = None) -> dict:
        return self._call("customSearch", query, options or {}) or {}

    def enrich_track(self, track: dict, options: dict | None = None) -> dict:
        return self._call("enrichTrack", track, options or {}) or {}

    # ─────────────────────── BaseProvider (async, richiesto da 1.3.x) ─────

    def _catalog_below_requested(
        self, avail: dict, requested: str, allow_fallback: bool
    ) -> str:
        """Why a strict Hi-Res request stops before the download, or "".

        The catalogue metadata checkAvailability() already fetched says
        what the service has, and failing that the ``quality`` object the
        extension reports (core/catalog_quality.availability_hires). When
        it explicitly lists the track at 16-bit, the file would only be
        downloaded for the engine to delete it, so the same "Quality below
        requested" answer is given up front. A listing that is missing or
        ambiguous changes nothing.
        """
        if allow_fallback or requested not in ("HI_RES_LOSSLESS", "HI_RES"):
            return ""
        from mornye.core.catalog_quality import availability_hires, service_of

        hires, listing = availability_hires(service_of(self.name), avail)
        if hires is not False:
            return ""
        logger.info(
            "[%s] Catalogue lists the track at %s, wanted %s: skipped before "
            "download (quality fallback is off)",
            self.name,
            listing,
            requested,
        )
        return (
            f"Quality below requested: catalogue lists {listing}, "
            f"wanted {requested} (nothing downloaded)"
        )

    async def download_track_async(
        self,
        metadata: TrackMetadata,
        output_dir: str,
        *,
        filename_format: str | Callable[..., str] = "{title} - {artist}",
        position: int = 1,
        include_track_num: bool = False,
        use_album_track_num: bool = False,
        first_artist_only: bool = False,
        artist_separator: str | None = None,
        allow_fallback: bool = True,
        embed_lyrics: bool = False,
        lyrics_providers: list[str] | None = None,
        apple_lyrics_word_by_word: bool = True,
        enrich_metadata: bool = False,
        enrich_providers: list[str] | None = None,
        qobuz_token: str | None = None,
        is_album: bool = False,
        quality: str = "best",
        transcode_to: str | None = None,
        **kwargs,
    ) -> DownloadResult:
        try:
            if callable(filename_format):
                filename_format = filename_format(metadata)
            # Native provider tokens are not necessarily extension tokens:
            # Qobuz's JS extension treats an unrecognised "27" as CD quality.
            # Always hand the extension one of the ids its manifest declares.
            extension_quality = kwargs.pop("extension_quality", None)
            # The tier before it becomes an id of the extension's own: Amazon
            # declares a single lossless id ("best") for CD and Hi-Res alike.
            requested_quality = normalize_quality(quality)
            quality = self.select_quality(quality, extension_quality)
            if extension_quality:
                # A per-service quality is the user's choice, and the host
                # keeps whatever it delivers (_reject_quality_downgrade_async
                # skips it), so the extension may still step down its ladder.
                allow_fallback = True
            return await self._do_download_async(
                metadata,
                output_dir,
                filename_format=filename_format,
                position=position,
                include_track_num=include_track_num,
                use_album_track_num=use_album_track_num,
                first_artist_only=first_artist_only,
                artist_separator=artist_separator,
                quality=quality,
                requested_quality=requested_quality,
                allow_fallback=allow_fallback,
                embed_lyrics=embed_lyrics,
                lyrics_providers=lyrics_providers,
                apple_lyrics_word_by_word=apple_lyrics_word_by_word,
                enrich_metadata=enrich_metadata,
                enrich_providers=enrich_providers,
                qobuz_token=qobuz_token,
                is_album=is_album,
                transcode_to=transcode_to,
            )
        except MornyeError as e:
            return DownloadResult.fail(self.name, str(e), e.kind)
        except Exception as e:
            logger.exception("[%s] Unexpected error", self.name)
            return DownloadResult.fail(
                self.name, f"Unexpected error: {e}", error_kind_of(e)
            )

    async def _do_download_async(
        self,
        metadata: TrackMetadata,
        output_dir: str,
        *,
        filename_format: str,
        position: int,
        include_track_num: bool,
        use_album_track_num: bool,
        first_artist_only: bool,
        quality: str,
        requested_quality: str | None = None,
        artist_separator: str | None = None,
        allow_fallback: bool = True,
        embed_lyrics: bool = False,
        lyrics_providers: list | None = None,
        apple_lyrics_word_by_word: bool = True,
        enrich_metadata: bool = False,
        enrich_providers: list | None = None,
        qobuz_token: str | None = None,
        is_album: bool = False,
        transcode_to: str | None = None,
    ) -> DownloadResult:
        """Match and download a track through the JavaScript extension.

        Forward provider hints and prepared context, serialize output writes,
        and return a success, skip, or failure result after post-processing.
        """
        availability_options = await self._provider_match_options(metadata)
        # What was asked for and whether less is acceptable, so an extension
        # can turn a track down before spending quota or bandwidth on a file
        # the engine would delete. download() receives the same three keys.
        request_options = {
            "quality": quality,
            "requestedQuality": requested_quality or normalize_quality(quality),
            # Extensions that walk their own quality ladder (TIDAL: Atmos →
            # Hi-Res → CD) need this to stop at the requested tier. Without it
            # a failed Atmos request downloads a stereo file the host then
            # deletes, instead of moving straight on to the next provider.
            "allowFallback": bool(allow_fallback),
        }
        avail = await asyncio.to_thread(
            self.check_availability,
            isrc=metadata.isrc,
            track_name=metadata.title,
            artist_name=metadata.artists,
            options={**availability_options, **request_options},
        )

        if not avail.get("available"):
            reason = avail.get("reason", "not found")
            wanted = requested_quality or normalize_quality(quality)
            listed = avail.get("quality")
            if (
                not allow_fallback
                and wanted in ("HI_RES_LOSSLESS", "HI_RES")
                and isinstance(listed, dict)
                and listed.get("hires") is False
            ):
                # The service has the track, only not in Hi-Res. "Not
                # available" would leave it out of the Lossless pass too.
                return DownloadResult.fail(
                    self.name, f"Quality below requested: {reason}"
                )
            return DownloadResult.fail(
                self.name, f"Track not available: {reason}", _answer_kind(avail)
            )

        track_id = avail.get("track_id", "")
        if not track_id:
            return DownloadResult.fail(
                self.name,
                "checkAvailability returned no track_id",
            )

        listed_below = self._catalog_below_requested(
            avail, requested_quality or normalize_quality(quality), allow_fallback
        )
        if listed_below:
            return DownloadResult.fail(self.name, listed_below)

        # The JS contract accepts the same provider-specific hints in
        # download() as in checkAvailability().  Forward both the resolver
        # hints and the verified context returned by the extension.  The old
        # bridge discarded them after availability, forcing extensions to
        # look up the track a second time and, for some catalogues, losing a
        # match that had already been found.
        download_options = {**availability_options, **request_options}
        prepared_context = avail.get("prepared_context")
        if isinstance(prepared_context, dict):
            download_options["preparedContext"] = prepared_context

        ext_hint = _quality_to_ext(quality)
        output_path = self._build_output_path(
            metadata=metadata,
            output_dir=output_dir,
            filename_format=filename_format,
            position=position,
            include_track_num=include_track_num,
            use_album_track_num=use_album_track_num,
            first_artist_only=first_artist_only,
            extension=ext_hint,
            native_id=str(track_id),
        )
        existing_atmos: Path | None = None
        if _is_atmos_quality(quality):
            output_path, existing_atmos = await _resolve_atmos_target(
                output_path, self._file_exists
            )

        # Everything below writes to output_path, so one download of a
        # given destination happens at a time. Two tracks can resolve to
        # the same filename — a playlist listing a track twice, an album
        # queued alongside its single — and without this they stream into
        # the same .part and rename over each other, leaving a file that
        # looks complete and is not. See core/output_lock.py.
        async with output_path_lock(output_path):
            try:
                for stale in output_path.parent.glob(f"{output_path.stem}.*"):
                    if stale.suffix.lower() in (".flac", ".mp3", ".m4a", ".mp4"):
                        if stale.exists() and stale.stat().st_size == 0:
                            stale.unlink()
                            logger.debug(
                                "[%s] Removed stale zero-byte file: %s",
                                self.name,
                                stale.name,
                            )
            except Exception:
                pass

            if existing_atmos is not None:
                return DownloadResult.skipped_result(
                    self.name,
                    str(existing_atmos),
                    fmt=cast(Any, _ext_to_fmt(existing_atmos.suffix)),
                )
            if not _is_atmos_quality(quality) and self._file_exists(output_path):
                return DownloadResult.skipped_result(
                    self.name,
                    str(output_path),
                    fmt=cast(Any, _ext_to_fmt(output_path.suffix)),
                )

            # Shared between the bridge's real progress events and the disk
            # poller below, so whichever of the two is actually reporting,
            # the other stops guessing over the top of it.
            transfer = _TransferProgress()

            def _progress_adapter(
                fraction: float,
                bytes_received: int | None = None,
                bytes_total: int | None = None,
            ) -> None:
                """Real byte counts from the bridge, when it has them.

                This used to take only the fraction and report it as
                `(percent, 100)` — but the callback's contract is
                `(current_bytes, total_bytes)`, so a 30 MB FLAC drew a bar
                that filled to "97B / 100B" and a transfer speed computed
                from a percentage. `nodeFileDownload` has been emitting
                `bytesReceived`/`bytesTotal` all along and JSRuntime already
                offers them here; nothing was accepting them.
                """
                # Timed even with nobody listening: the finish line uses it.
                transfer.saw_bytes(bytes_received)
                if self._progress_cb is None or self._stop_requested():
                    # Nothing is listening to a cancelled run, and the UI
                    # that was has already given the terminal back.
                    return
                # Whether the bridge counted the bytes is a separate question
                # from whether it knows the total. A chunked response has no
                # Content-Length, so `bytes_total` is 0 while `bytes_received`
                # is exact — treating the two as one condition threw those
                # real counts away and replaced them with the disk poller's,
                # which is the worse number of the two.
                if bytes_received is not None:
                    transfer.note(bytes_received, bytes_total, from_bridge=True)
                    # An estimate is still better than an indeterminate bar,
                    # and estimate_total() declines to make one when the
                    # fraction is too small to divide by.
                    bytes_total = bytes_total or transfer.estimate_total(fraction)
                    if not bytes_received and not bytes_total:
                        # The opening event of a chunked transfer: no bytes
                        # yet and no total. It says nothing the bar can draw,
                        # but noting it above is what stands the poller down.
                        return
                else:
                    # An extension that streams through global.file.download
                    # produces two progress streams for one download: the
                    # bridge's, carrying real byte counts, and its own
                    # onProgress, carrying a bare 0..1. Once the first is
                    # running it is strictly better, so the second is
                    # dropped rather than re-emitting stale numbers over it
                    # and flattening the transfer speed to zero.
                    if transfer.bridge_reporting:
                        return
                    # Otherwise: an extension that writes its own file. Fall
                    # back to what is on disk, which is at least a real
                    # number of bytes.
                    bytes_received = transfer.bytes_on_disk
                    bytes_total = transfer.estimate_total(fraction)
                    if not bytes_received:
                        return
                    transfer.note(bytes_received, bytes_total)
                try:
                    result = self._progress_cb(bytes_received, bytes_total or 0)
                    # If the callback is async and returns a coroutine, we can't await it here
                    # (we're in a sync context via to_thread), so we need to close it to prevent warnings
                    if asyncio.iscoroutine(result):
                        result.close()
                except Exception:
                    pass

            logger.info(
                "[%s] Download starting: '%s' — %s · quality=%s · track_id=%s → %s",
                self.name,
                metadata.title,
                metadata.artists,
                quality,
                track_id,
                output_path.name,
            )
            download_started_at = time.monotonic()

            if self._stop_requested():
                return DownloadResult.fail(self.name, "the run was cancelled")

            # ── Progress fallback via disk polling ──────────────────────────
            # Covers the case where the extension bypasses global.file.download
            # (e.g., writing segments manually via file.writeBytes) and thus
            # never generates real "progress" events from the bridge. If instead
            # real events arrive (now emitted by nodeFileDownload in
            # _bridge.js), this fallback is simply redundant and harmless.
            poll_stop = asyncio.Event()
            poll_task = asyncio.create_task(
                self._poll_file_progress_async(output_path, poll_stop, transfer),
            )

            try:
                dl_result = await asyncio.to_thread(
                    self._call,
                    "download",
                    track_id,
                    quality,
                    str(output_path),
                    None,
                    download_options,
                    progress_cb=_progress_adapter,
                )
            finally:
                poll_stop.set()
                poll_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poll_task

            download_ended_at = time.monotonic()
            elapsed = download_ended_at - download_started_at

            if not dl_result or not dl_result.get("success"):
                err = (dl_result or {}).get("error_message", "download failed")
                # The extension's own words, at a level that is visible by
                # default. This is the answer to "it said nothing and no
                # file appeared": either the call never returned a result at
                # all, or it returned one saying why.
                logger.warning(
                    "[%s] Download FAILED for '%s' after %.1fs: %s",
                    self.name,
                    metadata.title,
                    elapsed,
                    err if dl_result else "the extension returned no result",
                )
                if (
                    not allow_fallback
                    and dl_result
                    and dl_result.get("error_type") == "quality_unavailable"
                ):
                    # The same answer the engine gives a file it had to
                    # delete, so the provider is not asked again on retry
                    # (_definitive_failure): each attempt can cost quota.
                    err = f"Quality below requested: {err}"
                return DownloadResult.fail(self.name, err, _answer_kind(dl_result))

            # ── Reassemble any segments (e.g., Tidal DASH via extension) ──
            actual_path = await self._finalize_segments_async(dl_result, output_path)
            if actual_path is None:
                return DownloadResult.fail(
                    self.name,
                    "Download returned no usable audio (segments unmergeable)",
                )

            # Logged after the segments are merged: a segmenting extension
            # leaves nothing at output_path until then, so the size read
            # before it was always "0 B".
            written = transfer.bytes_on_disk
            with contextlib.suppress(OSError):
                if Path(actual_path).is_file():
                    written = Path(actual_path).stat().st_size
            logger.info(
                "[%s] Download finished: '%s' — %s in %.1fs%s",
                self.name,
                metadata.title,
                _human_bytes(written),
                elapsed,
                _timing_note(
                    written,
                    elapsed,
                    download_started_at,
                    transfer.first_byte_at,
                    download_ended_at,
                ),
            )

            if Path(actual_path).suffix.lower() in [".m4a", ".mp4"]:
                codec = await _get_codec_async(actual_path)
                d_key = dl_result.get("decryption_key") or dl_result.get(
                    "decryptionKey",
                )
                if codec == "flac" and _m4a_is_the_final_container(transcode_to, d_key):
                    # The download is already in the container the run is
                    # heading for, so extracting the FLAC would only be
                    # undone: m4a → flac → m4a, two full encodes to arrive
                    # where one gets us. The transcode step reads
                    # FLAC-in-MP4 perfectly well and encodes ALAC straight
                    # from it.
                    logger.info(
                        "[%s] FLAC inside M4A, and M4A is the requested "
                        "output — leaving the container alone for the "
                        "transcode step.",
                        self.name,
                    )
                elif codec == "flac":
                    logger.info(
                        "[%s] FLAC hidden inside M4A container detected. Starting extraction (remux)...",
                        self.name,
                    )
                    flac_path = str(Path(actual_path).with_suffix(".flac"))

                    if await _remux_to_flac_async(actual_path, flac_path, d_key):
                        import os

                        with contextlib.suppress(OSError):
                            os.remove(actual_path)
                        actual_path = flac_path
                        logger.info(
                            "[%s] FLAC extraction completed successfully.",
                            self.name,
                        )
                    else:
                        logger.warning(
                            "[%s] FLAC extraction failed, keeping the original file.",
                            self.name,
                        )
                elif d_key:
                    # AC-4 Atmos, E-AC-3 and Opus arrive CENC-encrypted
                    # too, with the key beside them. Only the FLAC branch
                    # above used to pass it to ffmpeg, so these were kept
                    # encrypted — reported as a success, and unplayable.
                    # Decrypted by stream copy: nothing is re-encoded (and
                    # ffmpeg has no AC-4 encoder to re-encode with).
                    if await _decrypt_mp4_async(actual_path, d_key):
                        logger.info(
                            "[%s] Decrypted %s stream (stream copy).",
                            self.name,
                            codec or "audio",
                        )
                    else:
                        logger.warning(
                            "[%s] Could not decrypt the %s stream; the file "
                            "is left encrypted and will not play.",
                            self.name,
                            codec or "audio",
                        )

            if Path(actual_path).suffix.lower() in _VIDEO_CONTAINERS:
                actual_path = await _drop_video_async(actual_path, self.name)

            fmt = _ext_to_fmt(Path(actual_path).suffix)

            # A strict run (quality fallback off) that got less than it asked
            # for is deleted by the engine as soon as this returns
            # (_reject_quality_downgrade_async). Looking it up first cost
            # MusicBrainz, every enrichment service — each extension's own
            # signed session and its captcha — and the lyrics servers, for a
            # file nobody keeps.
            if not allow_fallback and await asyncio.to_thread(
                _below_requested_tier, actual_path, quality
            ):
                logger.debug(
                    "[%s] below the requested quality: skipping enrichment "
                    "and lyrics for a file the host will discard",
                    self.name,
                )
                enrich_metadata = False
                embed_lyrics = False

            # ── MusicBrainz, like in native providers (tidal.py, qobuz.py, etc.) ──
            mb_tags: dict[str, str] = {}
            if enrich_metadata and metadata.isrc:
                try:
                    from mornye.core.isrc_utils import normalize_isrc
                    from mornye.core.musicbrainz import (
                        fetch_mb_metadata_async,
                        mb_result_to_tags,
                    )

                    isrc_clean = normalize_isrc(metadata.isrc)
                    if isrc_clean:
                        # Title/artist/duration are only consulted when the
                        # ISRC turns out not to be linked on MusicBrainz —
                        # which is most of some national catalogues. See
                        # musicbrainz._pick_fallback_recording().
                        # album/total_tracks/release_date decide which of
                        # the recording's releases the release-scoped tags
                        # come from; without them a compilation reprint can
                        # win and rewrite ALBUM and TRACKNUMBER, and two
                        # editions of the one album cannot be told apart.
                        mb_data = await fetch_mb_metadata_async(
                            isrc_clean,
                            title=metadata.title,
                            artist=metadata.first_artist or metadata.artists,
                            duration_ms=metadata.duration_ms,
                            album=metadata.album,
                            total_tracks=metadata.total_tracks,
                            release_date=metadata.release_date,
                        )
                        mb_tags = mb_result_to_tags(mb_data)
                except Exception as e:
                    logger.debug(
                        "[%s] MusicBrainz lookup failed (non-fatal): %s",
                        self.name,
                        e,
                    )

            try:
                from mornye.core.download_validation import (
                    validate_downloaded_track_async,
                )
                from mornye.core.tagger import EmbedOptions, embed_metadata_async

                expected_s = metadata.duration_ms // 1000
                valid, err_msg = await validate_downloaded_track_async(
                    actual_path,
                    expected_s,
                )
                if not valid:
                    logger.warning("[%s] Validation failed: %s", self.name, err_msg)
                    return DownloadResult.fail(
                        self.name, f"Validation failed: {err_msg}"
                    )

                # The duration check above proves the file is a whole track. It
                # cannot prove it is *this* track: a cover, a re-recording or a
                # different artist's song of the same name all run the right
                # length. checkAvailability() returns only {available, track_id},
                # so what the provider resolved is not knowable before the
                # download — but download() reports the title/artist/album it
                # actually fetched, which is enough to catch a wrong match here,
                # before the requested track's tags are written over it.
                identity = {
                    "expected_title": metadata.title,
                    "expected_artist": metadata.artists,
                    "expected_album": metadata.album,
                    "found_title": str(
                        dl_result.get("title") or dl_result.get("name") or ""
                    ),
                    "found_artist": str(
                        dl_result.get("artist") or dl_result.get("artists") or ""
                    ),
                    "found_album": str(
                        dl_result.get("album") or dl_result.get("album_name") or ""
                    ),
                }
                found_isrc = str(dl_result.get("isrc") or "")
                mismatch = track_identity_mismatch(
                    **identity,
                    expected_isrc=metadata.isrc,
                    found_isrc=found_isrc,
                )
                # A conflicting ISRC is often a reissue of the same master
                # (deluxe edition, remaster, compilation) rather than another
                # take. When the names agree in every other respect, ask
                # MusicBrainz whether one recording carries both ISRCs; only a
                # positive answer overrides the rejection.
                if mismatch.startswith(
                    "different recording"
                ) and not track_identity_mismatch(**identity):
                    from mornye.core.musicbrainz import (
                        isrcs_share_recording_async,
                    )

                    if await isrcs_share_recording_async(metadata.isrc, found_isrc):
                        logger.info(
                            "[%s] ISRC %s differs from requested %s, but "
                            "MusicBrainz lists both on the same recording — "
                            "accepting.",
                            self.name,
                            found_isrc,
                            metadata.isrc,
                        )
                        mismatch = ""
                if mismatch:
                    logger.warning("[%s] Wrong track: %s", self.name, mismatch)
                    with contextlib.suppress(OSError):
                        Path(actual_path).unlink()
                    return DownloadResult.fail(self.name, f"Wrong track: {mismatch}")

                # The same result also says what the service knows about the
                # track it served — label, ℗ line, composers, UPC — which used
                # to be read for the identity check above and then dropped.
                source_tags: dict[str, str] = {}
                if enrich_metadata:
                    from mornye.core.extension_enrichment import (
                        enriched_from_track,
                    )

                    source_tags = enriched_from_track(
                        dl_result,
                        title=metadata.title,
                        isrc=metadata.isrc,
                        source=self.name,
                    ).as_tags()

                await embed_metadata_async(
                    Path(actual_path),
                    metadata,
                    EmbedOptions(
                        cover_url=metadata.cover_url or "",
                        first_artist_only=first_artist_only,
                        artist_separator=artist_separator,
                        embed_lyrics=embed_lyrics,
                        lyrics_providers=lyrics_providers or [],
                        apple_lyrics_word_by_word=apple_lyrics_word_by_word,
                        enrich=enrich_metadata,
                        enrich_providers=enrich_providers,
                        enrich_qobuz_token=qobuz_token or "",
                        is_album=is_album,
                        extra_tags=mb_tags,
                        source_tags=source_tags,
                        source_extension=self.name.removeprefix("ext:"),
                    ),
                )
            except Exception as e:
                logger.warning("[%s] Tagging failed (non-fatal): %s", self.name, e)

            try:
                for stale in output_path.parent.glob(f"{output_path.stem}.*"):
                    if (
                        stale.suffix.lower() in (".flac", ".mp3", ".m4a", ".mp4")
                        and stale.exists()
                        and stale.stat().st_size == 0
                        and str(stale) != str(actual_path)
                    ):
                        stale.unlink()
                        logger.info(
                            "[%s] Removed leftover zero-byte file: %s",
                            self.name,
                            stale.name,
                        )
            except Exception as exc:
                logger.warning("[%s] Post-download cleanup failed: %s", self.name, exc)

            return DownloadResult.ok(self.name, actual_path, cast(Any, fmt))

    # ─────────────────────── Segment reassembly ────────────────────────

    def _sanctioned_output(
        self,
        file_path: str | None,
        output_path: Path,
    ) -> Path | None:
        """`file_path` as reported by the extension, if it is ours to touch.

        The host chose where this download goes and told the filesystem
        guard about that one directory (see _bridge.js and _fsguard.js).
        What comes back is just a string in the extension's result, and
        everything downstream treats it as the downloaded track: tags are
        written into it, and a track-identity mismatch deletes it. A path
        outside the output directory — a bug in an extension building it
        from unsanitised metadata, or one that means harm — would have that
        happen to a file nobody asked about.

        Symlinks are resolved before the check, so a link planted inside the
        output directory cannot stand in for a file outside it.

        None when there is no usable path, which sends the caller on to the
        segment reassembly below and, failing that, to a failed download —
        the honest outcome, and a loud one.
        """
        if not file_path:
            return None
        try:
            resolved = Path(file_path).resolve()
            allowed = output_path.parent.resolve()
            resolved.relative_to(allowed)
        except ValueError:
            logger.warning(
                "[%s] Extension reported a file outside the output folder; "
                "ignoring it: %s",
                self.name,
                file_path,
            )
            return None
        except OSError as exc:
            logger.warning(
                "[%s] Could not check the reported file path (%s): %s",
                self.name,
                file_path,
                exc,
            )
            return None
        return resolved

    async def _finalize_segments_async(
        self,
        dl_result: dict,
        output_path: Path,
    ) -> str | None:
        """Some extensions (e.g., tidal-web, which downloads via DASH/fMP4) may
        return downloaded segments instead of a single ready audio file.
        Expected contract, in order of priority:

          1. dl_result["file_path"] is a non-empty file inside the output
             directory → no extra work, original behavior. See
             _sanctioned_output() for why the location is checked.
          2. dl_result["segments"] is an ordered list of absolute paths
             (init segment included, if present) → concatenate them as
             raw bytes into a temp file and then remux with ffmpeg
             (same schema as TidalProvider._download_from_manifest_async
             + _mux_audio_async, generalized for any extension).
          3. Defensive fallback: if neither 1 nor 2 apply, but residual files
             exist next to output_path matching the pattern
             "<stem>.partNN" or "<stem>.segNN" left by the extension,
             order them and treat them as (2).

        Returns the path (str) of the final audio file ready for tagging,
        or None if it was not possible to rebuild a valid file.
        """
        file_path = self._sanctioned_output(dl_result.get("file_path"), output_path)
        if file_path and file_path.is_file() and file_path.stat().st_size > 0:
            return str(file_path)

        import re

        def _natural_sort_key(p) -> tuple:
            m = re.search(r"(\d+)(?!.*\d)", p.stem)
            return (int(m.group(1)) if m else 0, p.name)

        segments: list[str] = list(dl_result.get("segments") or [])

        logger.debug(
            "[%s] bridge-provided segments (count=%d): %s",
            self.name,
            len(segments),
            [*segments[:3], "..."] if len(segments) > 3 else segments,
        )

        if not segments:
            parent = output_path.parent
            stem = output_path.stem

            init_candidates = sorted(parent.glob(f"{stem}.init*"))
            media_candidates = sorted(
                parent.glob(f"{stem}.part*"),
                key=_natural_sort_key,
            ) or sorted(
                parent.glob(f"{stem}.seg*"),
                key=_natural_sort_key,
            )

            ordered = [
                p
                for p in (init_candidates + media_candidates)
                if p.exists() and p.stat().st_size > 0
            ]
            segments = [str(p) for p in ordered]

            logger.debug(
                "[%s] fallback glob found %d segment file(s) (init=%d, media=%d), first=%s last=%s",
                self.name,
                len(segments),
                len(init_candidates),
                len(media_candidates),
                segments[0] if segments else None,
                segments[-1] if segments else None,
            )

        if not segments:
            return None

        logger.info(
            "[%s] Reassembling %d segment(s) into a single stream…",
            self.name,
            len(segments),
        )

        raw_concat = output_path.with_suffix(".raw.tmp")
        try:
            # Off the event loop: this copies the whole track, and on the
            # loop it would freeze every other download's progress meanwhile.
            await asyncio.to_thread(_concatenate_files, segments, raw_concat)
        except Exception as e:
            logger.exception("[%s] Segment concatenation failed: %s", self.name, e)
            if raw_concat.exists():
                raw_concat.unlink(missing_ok=True)
            return None

        codec = "flac"
        try:
            rc, stdout, stderr = await self._run_ffprobe(
                "ffprobe",
                "-v",
                "quiet",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(raw_concat),
            )
            if rc == 0 and stdout.strip():
                codec = stdout.strip().lower()
            else:
                logger.warning(
                    "[%s] ffprobe failed on reassembled stream, guessing codec: %s",
                    self.name,
                    stderr.strip()[:150],
                )
        except Exception:
            logger.warning(
                "[%s] ffprobe failed to detect codec after reassembly",
                self.name,
            )

        is_lossy = codec not in ("flac", "alac")
        final_dest = (
            output_path.with_suffix(".m4a")
            if is_lossy
            else output_path.with_suffix(".flac")
        )

        cmd = ["ffmpeg", "-y", "-i", str(raw_concat), "-vn"]
        cmd.extend(["-c:a", "copy"] if is_lossy else ["-c:a", "flac"])
        cmd.append(str(final_dest))

        try:
            rc, stdout, stderr = await self._run_ffmpeg(*cmd)
        finally:
            if raw_concat.exists():
                raw_concat.unlink(missing_ok=True)
            for seg_path in segments:
                with contextlib.suppress(Exception):
                    Path(seg_path).unlink(missing_ok=True)

        if rc != 0:
            logger.error("[%s] ffmpeg mux failed: %s", self.name, stderr[:15000])
            if final_dest.exists():
                final_dest.unlink(missing_ok=True)
            return None

        logger.info("[%s] Segments merged into: %s", self.name, final_dest.name)
        return str(final_dest)

    # ─────────────────────── Progress polling fallback ─────────────────

    async def _poll_file_progress_async(
        self,
        output_path: Path,
        stop_event: asyncio.Event,
        transfer: _TransferProgress,
    ) -> None:
        """Monitors the growth of output_path (or its common temporary variants:
        .part, .tmp, .download) and feeds self._progress_cb with the real
        number of bytes on disk when no "progress" events arrive from the JS
        bridge (e.g., extensions that write their own files without passing
        through global.file.download).

        It reports bytes rather than a made-up percentage. The old version
        emitted `1 - 1/(1 + polls * 0.15)` as a percent-of-100 "byte" count,
        which moved the bar on a timer whether or not anything was being
        transferred, and told the bar the file was 100 bytes long. Bytes on
        disk are a real measurement; the total stays unknown unless the
        bridge supplies one, and an unknown total draws an indeterminate bar
        instead of a wrong one.
        """
        if self._progress_cb is None:
            return

        candidates = [
            output_path,
            output_path.with_suffix(output_path.suffix + ".part"),
            output_path.with_suffix(output_path.suffix + ".tmp"),
            output_path.with_suffix(output_path.suffix + ".download"),
        ]

        last_size = 0

        try:
            while not stop_event.is_set():
                await asyncio.sleep(0.3)

                size = 0
                for cand in candidates:
                    try:
                        if cand.exists():
                            size = max(size, cand.stat().st_size)
                    except OSError:
                        continue

                if size <= 0:
                    continue

                transfer.saw_bytes(size)
                transfer.bytes_on_disk = size

                # The bridge is reporting real byte counts for this
                # download, so it owns the bar; polling would only fight it.
                if transfer.bridge_reporting:
                    continue

                if size != last_size:
                    last_size = size
                    try:
                        result = self._progress_cb(size, transfer.total_bytes)
                        # If the callback is async, await it
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:
                        pass
        except asyncio.CancelledError:
            pass


# ─────────────────────────────────────────────────────────────
#  Helpers & Factory
# ─────────────────────────────────────────────────────────────


#: What a Dolby Atmos download is once it is on disk: E-AC-3 (with JOC) from
#: TIDAL in an .m4a, AC-4 from Amazon in an .mp4. Only a file holding one of
#: these codecs answers an Atmos request; see _resolve_atmos_target().
_ATMOS_CODECS = frozenset({"eac3", "ac4"})
_ATMOS_CONTAINERS = (".m4a", ".mp4")
#: Added to the filename when its plain .m4a is already taken by a stereo
#: file (an ALAC or AAC download of the same track).
_ATMOS_NAME_SUFFIX = " (Dolby Atmos)"


def _is_atmos_quality(quality: str) -> bool:
    """True for the Atmos tier under any of the names it travels by.

    core/quality.py accepts DOLBY_ATMOS, ATMOS, DOLBY, EAC3, EC3 and EAC3_JOC
    for it, and extensions may report it as plain "atmos".
    """
    q = (quality or "").lower()
    return "atmos" in q or q in {"dolby", "eac3", "ec3", "eac3_joc"}


async def _resolve_atmos_target(
    output_path: Path, file_exists: Callable[[Path], bool]
) -> tuple[Path, Path | None]:
    """Where an Atmos download goes, and the Atmos file already there, if any.

    The "already downloaded" check used to look for output_path as built from
    the quality, and _quality_to_ext() had no Atmos case, so it fell back to
    .flac: asking for a track in Atmos found its Hi-Res FLAC under the same
    name and skipped the download. A stereo .m4a (ALAC or AAC) of the same
    track would have done the same once the extension was right. So a file
    counts as the Atmos download only when ffprobe says it is E-AC-3 or AC-4,
    and when the plain .m4a name is taken by something else the download gets
    a name of its own instead of overwriting it.
    """
    names = (output_path.stem, output_path.stem + _ATMOS_NAME_SUFFIX)
    for stem in names:
        for suffix in _ATMOS_CONTAINERS:
            candidate = output_path.with_name(stem + suffix)
            if file_exists(candidate) and (
                await _get_codec_async(str(candidate)) in _ATMOS_CODECS
            ):
                return candidate, candidate
    if file_exists(output_path.with_suffix(".m4a")):
        return output_path.with_name(names[1] + ".m4a"), None
    return output_path.with_suffix(".m4a"), None


#: What an extension may put in ``error_type`` on a refusal.
_ANSWER_KINDS = {
    "not_found": ErrorKind.TRACK_NOT_FOUND,
    "track_not_found": ErrorKind.TRACK_NOT_FOUND,
    "rate_limited": ErrorKind.RATE_LIMITED,
    "network_error": ErrorKind.NETWORK_ERROR,
    "unavailable": ErrorKind.UNAVAILABLE,
    "auth_failed": ErrorKind.AUTH_FAILED,
}


def _answer_kind(answer: Any) -> ErrorKind | None:
    """The kind an extension's answer states; its free text is not read."""
    if not isinstance(answer, dict):
        return None
    return _ANSWER_KINDS.get(str(answer.get("error_type") or "").strip().lower())


def _quality_to_ext(quality: str) -> str:
    q = quality.lower()
    if _is_atmos_quality(q):
        return ".m4a"
    if "flac" in q:
        return ".flac"
    if "mp3" in q:
        return ".mp3"
    if "aac" in q or "m4a" in q:
        return ".m4a"
    if "opus" in q:
        return ".opus"
    return ".flac"


def _below_requested_tier(path: str, quality: str) -> bool:
    """Whether the file delivers less than `quality` asks for — the same
    test the engine's strict-quality check applies after the download."""
    from mornye.application.download_engine import (
        _TIER_RANK,
        _delivered_tier,
        _required_tier,
    )

    try:
        required = _required_tier(quality)
        if required is None:
            return False
        delivered = _delivered_tier(path)
        return delivered is not None and _TIER_RANK[delivered[0]] < _TIER_RANK[required]
    except Exception:
        return False


def _ext_to_fmt(suffix: str) -> str:
    # ".mp4" is what Amazon's AC-4 Dolby Atmos keeps as its name: calling it
    # "flac" printed "FLAC" for an Atmos download and sent it to the Hi-Res
    # spectral check.
    return {
        ".flac": "flac",
        ".mp3": "mp3",
        ".m4a": "m4a",
        ".mp4": "mp4",
        ".opus": "opus",
    }.get(suffix.lower(), "flac")


async def _get_codec_async(filepath: str) -> str:
    try:
        cmd = [
            "ffprobe",
            "-v",
            "quiet",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            filepath,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        return stdout.decode().strip().lower()
    except Exception:
        return "m4a"


def _m4a_is_the_final_container(
    transcode_to: str | None,
    decryption_key: str | None,
) -> bool:
    """Whether extracting the FLAC would only be undone by the transcode.

    A decryption key vetoes it however the run is configured: the remux is
    the only step that passes `-decryption_key` to ffmpeg, so skipping it
    would hand the transcode a file it cannot read.
    """
    if decryption_key:
        return False
    if not transcode_to:
        return False
    try:
        from mornye.core.transcode import (
            extension_for,
            normalize_transcode_format,
        )

        # Normalised here rather than trusted from the caller: "m4a" and
        # "Apple Lossless" are aliases of "alac", and extension_for() only
        # takes the canonical name.
        return extension_for(normalize_transcode_format(transcode_to)) == ".m4a"
    except Exception:
        # An unknown target is not a reason to change what we do with the
        # download; the old path still produces a file that plays.
        return False


def _decryption_key_candidates(raw_key: str) -> list[str]:
    """The forms a key may arrive in, most literal first.

    Same list as the Mornye app (lib/services/ffmpeg_decryption.dart): as
    given, without a 0x prefix, as bare hex, and decoded from base64.
    ffmpeg rejects a malformed key outright, so trying them in turn is safe.
    """
    import base64
    import binascii

    out: list[str] = []

    def add(key: str) -> None:
        key = key.strip()
        if key and key not in out:
            out.append(key)

    trimmed = str(raw_key or "").strip()
    if not trimmed:
        return out
    add(trimmed)
    no_prefix = trimmed[2:] if trimmed.lower().startswith("0x") else trimmed
    add(no_prefix)
    compact = re.sub(r"[^0-9a-fA-F]", "", no_prefix)
    if compact and len(compact) % 2 == 0:
        add(compact)
    with contextlib.suppress(binascii.Error, ValueError):
        decoded = base64.b64decode(re.sub(r"\s+", "", no_prefix), validate=True)
        if decoded:
            add(decoded.hex())
    return out


def _restore_codec_config(original: bytes, target: Path) -> None:
    """Put back the codec configuration ffmpeg's MOV muxer drops (AC-4's
    `dac4`); see core/mp4_config.py. A failure keeps the decrypted file."""
    from mornye.core.mp4_config import Mp4ConfigError, restore_codec_config

    try:
        added = restore_codec_config(original, target)
    except (Mp4ConfigError, OSError, struct.error) as exc:
        logger.warning("Could not restore the codec configuration: %s", exc)
        return
    if added:
        logger.info("Restored the codec configuration (%s).", ", ".join(added))


async def _decrypt_mp4_async(path: str, decryption_key: str) -> bool:
    """Decrypt an encrypted MP4/M4A by ffmpeg stream copy, under its name.

    The MP4 muxer first; then MOV, which accepts codecs the MP4 muxer
    refuses — AC-4, Amazon's Dolby Atmos, fails with "Could not find tag
    for codec ac4" — while the file keeps its .mp4/.m4a name. That is the
    order the Mornye app uses for its `ffmpeg.mov_key` strategy. The result
    is written beside the original and swapped in only on success, so a
    failure leaves the download exactly as it was.
    """
    src = Path(path)
    tmp = src.with_name(f"{src.stem}.decrypting{src.suffix}")
    last_error = ""
    try:
        for key in _decryption_key_candidates(decryption_key):
            for muxer in ("mp4", "mov"):
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-decryption_key",
                    key,
                    "-f",
                    "mov",
                    "-i",
                    str(src),
                    "-map",
                    "0:a:0",
                    "-c",
                    "copy",
                    "-f",
                    muxer,
                    str(tmp),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                # ffmpeg can exit 0 having written only a header (a demux
                # error mid-stream is a warning to it); stream copy keeps the
                # size close to the original, so far smaller is not the track.
                written = tmp.stat().st_size if tmp.is_file() else 0
                if proc.returncode == 0 and written >= src.stat().st_size // 2:
                    original = src.read_bytes() if muxer == "mov" else b""
                    os.replace(tmp, src)
                    if muxer == "mov":
                        logger.info(
                            "Decrypted into a MOV container (the codec is not "
                            "allowed in MP4)."
                        )
                        await asyncio.to_thread(_restore_codec_config, original, src)
                    return True
                last_error = stderr.decode(errors="ignore")[-200:].replace("\n", " ")
                tmp.unlink(missing_ok=True)
    except Exception as exc:
        last_error = str(exc)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    logger.warning("ffmpeg decryption failed: %s", last_error)
    return False


async def _remux_to_flac_async(
    input_path: str,
    output_path: str,
    decryption_key: str | None = None,
) -> bool:
    import logging

    logger = logging.getLogger(__name__)
    try:
        cmd = ["ffmpeg", "-y"]
        if decryption_key:
            cmd.extend(["-decryption_key", str(decryption_key).strip()])

        cmd.extend(["-i", input_path, "-map", "0:a:0", "-c:a", "flac", output_path])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        from pathlib import Path

        if proc.returncode != 0:
            err_msg = stderr.decode(errors="ignore")[-150:].replace("\n", " ")
            logger.warning("Errore FFMPEG: %s", err_msg)
            return False
        return Path(output_path).exists()
    except Exception as exc:
        logger.warning("FLAC remux error: %s", exc)
        return False


#: Containers that can carry a picture track as well as the sound.
_VIDEO_CONTAINERS = (".m4a", ".mp4", ".webm", ".mkv")

#: Where an audio stream goes once the picture is taken out: (extension,
#: ffmpeg muxer), by codec. A codec missing here is left alone.
_AUDIO_ONLY_CONTAINER = {
    "aac": (".m4a", "mp4"),
    "alac": (".m4a", "mp4"),
    "flac": (".m4a", "mp4"),
    "ac3": (".m4a", "mp4"),
    "eac3": (".m4a", "mp4"),
    "opus": (".opus", "ogg"),
    "vorbis": (".ogg", "ogg"),
    "mp3": (".mp3", "mp3"),
}


async def _drop_video_async(path: str, provider_name: str = "") -> str:
    """The download without its moving picture, by stream copy.

    YouTube Music falls back to format 18 when no audio-only format can be
    had — always the case for a song that exists only as a music video —
    and that format is the 360p video with its sound. Saved as it came, the
    "song" was the whole clip: H.264 frames beside the AAC, three times the
    size, opened as a film. The audio is copied out untouched; a cover
    (an attached picture) is not a video and does not trigger this, and the
    tagger embeds the cover again anyway. Returns the path to use, the
    original one whenever nothing was done or something failed.
    """
    import json
    import os

    try:
        probe = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "quiet",
            "-show_entries",
            "stream=codec_type,codec_name:stream_disposition=attached_pic",
            "-of",
            "json",
            path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await probe.communicate()
        streams = json.loads(stdout.decode() or "{}").get("streams") or []
    except Exception as exc:
        logger.debug("[%s] ffprobe on %s failed: %s", provider_name, path, exc)
        return path

    moving = [
        s
        for s in streams
        if s.get("codec_type") == "video"
        and not (s.get("disposition") or {}).get("attached_pic")
    ]
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not moving or audio is None:
        return path
    target = _AUDIO_ONLY_CONTAINER.get(str(audio.get("codec_name") or "").lower())
    if target is None:
        return path

    suffix, muxer = target
    source = Path(path)
    final = source.with_suffix(suffix)
    temp = source.with_name(f"{source.stem}.audio-only{suffix}")
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-map_metadata",
            "0",
            "-f",
            muxer,
            str(temp),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not temp.is_file() or temp.stat().st_size == 0:
            logger.warning(
                "[%s] Could not take the video out of %s: %s",
                provider_name,
                source.name,
                stderr.decode(errors="ignore")[-300:].strip(),
            )
            with contextlib.suppress(OSError):
                temp.unlink()
            return path
        os.replace(temp, final)
        if final != source:
            with contextlib.suppress(OSError):
                source.unlink()
    except Exception as exc:
        logger.warning("[%s] Video removal failed: %s", provider_name, exc)
        with contextlib.suppress(OSError):
            temp.unlink()
        return path
    logger.info(
        "[%s] The download was a video: kept its %s audio only.",
        provider_name,
        audio.get("codec_name"),
    )
    return str(final)


def make_extension_provider(
    ext_id: str,
    settings: dict | None = None,
    ext_dir: str | None = None,
    node_executable: str = "node",
    timeout_s: int = 180,
) -> JSExtensionProvider:
    return JSExtensionProvider(
        ext_id=ext_id,
        settings=settings,
        ext_dir=ext_dir,
        node_executable=node_executable,
        timeout_s=timeout_s,
    )
