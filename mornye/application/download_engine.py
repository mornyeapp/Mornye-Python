"""Downloader — main orchestrator (100% Async Native).
Changes compared to the original:
  - DownloadOptions: +track_max_retries, +post_download_action, +post_download_command
  - download_one_async(): per-track retry with exponential backoff and pure async flow
  - DownloadWorker.run_async(): async semaphores for concurrent task orchestration
  - MornyeDownloader.run_async(): fully async batch processing and metadata fetching
  - 100% Asynchronous I/O wrappers for filesystem operations.
"""

from __future__ import annotations

import asyncio
import contextlib
import glob
import inspect
import logging
import math
import os
import re
import shlex
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ..core.console import (
    print_csv_resolved,
    print_playlist_resolved,
    print_playlist_summary,
    print_run_header,
    print_summary,
    print_sync_plan,
    print_track_done,
    print_track_header,
    print_track_skipped,
    print_quality_fallback,
)
from ..core.animated_artwork import (
    artwork_api_url,
    animated_artworks_enabled_by_default,
)
from ..core.clean_edit import clean_edit_reason_async
from ..core.disk_space import low_space_message
from ..core.errors import (
    NOT_FOUND_KINDS,
    ErrorKind,
    MornyeError,
    error_kind_of,
)
from ..core.hooks import Hook, load_hooks, run_hooks
from ..core.http import AsyncHttpClient
from ..core.isrc_helper import IsrcHelper
from ..core.isrc_utils import normalize_isrc
from ..core.models import (
    DownloadResult,
    ProviderFailure,
    TrackMetadata,
    album_dir_name,
    build_filename,
    common_error_kind,
    fit_name_bytes,
    provider_failure,
    safe_dir_name,
    sanitize,
)
from ..core.playlist_sync import (
    M3U_FORMATS,
    AudioIndex,
    PlaylistSource,
    SyncPlan,
    append_m3u,
    build_plan,
    entry_for,
    find_existing_track,
    index_audio_files,
    mark_existing,
    render_m3u,
    track_stem,
    write_if_changed_async,
)
from ..core.progress import (
    DownloadManager,
    ProgressCallback,
    ProgressManager,
    batch_owner,
    install_console_interception,
    safe_tqdm_write,
    uninstall_console_interception,
)
from ..core.rate_limiting import (
    DownloadStopRequested,
    await_or_stop,
    download_rate_limiter,
)
from ..core.quality import (
    normalize_quality,
    quality_fallback_chain,
    quality_for_provider,
)
from ..core.recording_guard import wrong_recording_reason_async
from ..core.transcode import (
    DEFAULT_MP3_BITRATE,
    ensure_ffmpeg_available,
    extension_for,
    normalize_bitrate,
    normalize_dither,
    normalize_transcode_format,
    result_format_for,
    transcoded_file_exists,
)
from ..core.url_utils import url_host_matches
from .post_processing import PostProcessingService, apply_post_processing
from .download_worker import ApplicationDownloadWorker
from .batch_finalizer import BatchFinalizer

if TYPE_CHECKING:
    from ..core.base import BaseProvider
    from ..core.spotify_metadata import SpotifyMetadataClient

logger = logging.getLogger(__name__)


async def _call_metadata_get_url(client, url: str, **kwargs):
    """Call an async metadata method, or offload its sync counterpart."""
    fn = getattr(client, "get_url_async", None) or client.get_url
    if inspect.iscoroutinefunction(fn):
        return await fn(url, **kwargs)
    return await asyncio.to_thread(fn, url, **kwargs)


def _provider_quality(provider: Any, opts: Any) -> str:
    """The quality a provider is asked for.

    A JS extension picks from its own manifest ``qualityOptions``
    (``JSExtensionProvider.select_quality``), so it gets the canonical tier
    and keeps everything it says — Atmos included. A Python extension keeps
    its native token from ``quality_for_provider``.
    """
    canonical = normalize_quality(opts.quality)
    if hasattr(provider, "select_quality"):
        return canonical
    return quality_for_provider(provider.name, canonical)


def _quality_for_provider_tier(
    provider: Any,
    opts: Any,
    tier: str,
    *,
    use_extension_override: bool,
) -> str:
    """Translate a canonical fallback tier into the provider's quality token."""
    if hasattr(provider, "select_quality"):
        override = (
            _extension_quality_override(provider, opts)
            if use_extension_override
            else None
        )
        return provider.select_quality(tier, override)
    return quality_for_provider(provider.name, tier)


def _extension_quality_override(provider: Any, opts: Any) -> str | None:
    """The user's per-service quality for a JS provider, if any."""
    choices = getattr(opts, "extension_quality", None) or {}
    if not choices or not hasattr(provider, "select_quality"):
        return None
    from ..extensions.catalog import canonical_service_name

    ext_name = str(getattr(provider, "name", "")).removeprefix("ext:")
    for key in (ext_name, canonical_service_name(ext_name)):
        if key and choices.get(key):
            return str(choices[key])
    return None


def _is_http_502(error: str | None) -> bool:
    return bool(re.search(r"(?<!\d)502(?!\d)", str(error or "")))


def _adapt_js_metadata_response(response):
    if isinstance(response, (tuple, list)):
        return response
    if isinstance(response, dict):
        collection_name = response.get("collection_name", "Unknown")
        tracks = response.get("tracks", [])
        collection_cover = response.get("collection_cover")
        if collection_cover:
            return (collection_name, tracks, collection_cover)
        return (collection_name, tracks)
    return response


@dataclass
class DownloadOptions:
    output_dir: str
    services: list[str] = field(default_factory=lambda: ["ext:tidal-web"])
    filename_format: str | Callable[..., str] = "{title} - {artist}"
    use_track_numbers: bool = False
    use_album_track_numbers: bool = False
    use_artist_subfolders: bool = False
    use_album_subfolders: bool = False
    #: "Album [2017]" for the album subfolder when the year is known (#291).
    album_folder_year: bool = False
    create_playlist_subfolders: bool = True
    first_artist_only: bool = False
    artist_separator: str | None = None
    include_featuring: bool = True
    quality: str = "LOSSLESS"
    # Per-service (or per-extension) quality picked from the extension's own
    # manifest ``qualityOptions``, e.g. {"amazon": "ac4", "tidal": "LOSSLESS"}.
    # Overrides the global tier for that service's JS extension only; an id
    # the extension does not declare is ignored.
    extension_quality: dict[str, str] = field(default_factory=dict)
    allow_fallback: bool = True
    #: True while a strict pass is one of the quality tiers that fallback
    #: walks (Hi-Res from every service, then Lossless): fallback is on, the
    #: pass is strict only so a 16-bit file cannot win over a 24-bit one from
    #: the next service. A file below that tier is then an expected answer,
    #: not a provider failure (issue #300).
    quality_tier_pass: bool = False
    #: The services DownloadService asks after this run, when it hands the
    #: engine one service at a time. A track whose services all have an
    #: open circuit fails at once when one of these is working, so the next
    #: service gets it, rather than waiting for this one to come back.
    next_services: list[str] = field(default_factory=list)
    preferred_service: str | None = None
    fallback_services: bool = True
    inter_track_delay_s: float = 1.0
    is_album: bool = False
    output_path: str | None = None

    embed_lyrics: bool = True
    lyrics_providers: list[str] = field(
        default_factory=lambda: ["apple", "binilyrics", "lrclib"],
    )
    # Apple times every syllable, so its lyrics are written word-by-word
    # (enhanced LRC with inline <mm:ss.xx> tags) by default. Set False to get
    # plain line-synced LRC from Apple instead — for players/overlays that
    # only understand line-level timing, or for users who prefer it.
    apple_lyrics_word_by_word: bool = True

    # Write the lyrics out as an .lrc file as well as into the tag. No player
    # on macOS renders a *word-by-word* lyric out of an embedded tag — Apple
    # Music strips the timing and shows flat text — so the synced display
    # everyone actually wants comes from an overlay app (LyricsX and the like)
    # reading a file on disk.
    #
    # `save_lrc` puts it next to the track under the audio file's own name,
    # which is the convention players pair sidecars by. `lrc_library_dir`
    # additionally collects every lyric into one folder as
    # "Artist - Title.lrc", which is the convention the overlay apps look up
    # by. The two answer different questions, so they are separate switches.
    save_lrc: bool = False
    lrc_library_dir: str | None = None

    # Spotify Canvas — the 3-8 second silent loop the mobile app plays
    # instead of the cover. Saved as a sidecar next to the track — .mp4,
    # or .jpg for the canvases that are a still image — never embedded:
    # FLAC has no video stream to hold one, and muxing it into an .m4a
    # produces files players refuse to open.
    #
    # Off by default, and not only because it is a nicety: no media server
    # reads these on its own (Jellyfin's music scanner walks audio
    # extensions and steps over the file), so this is for archiving the
    # track complete rather than for something downstream to display.
    # `save_canvas` and `canvas_library_dir` split the same way save_lrc
    # and lrc_library_dir do — beside the audio under its own name, and/or
    # collected in one folder as "Artist - Title".
    save_canvas: bool = False
    canvas_library_dir: str | None = None
    canvas_providers: list[str] = field(
        default_factory=lambda: ["spotify", "paxsenix"],
    )

    enrich_metadata: bool = True
    # SoundCloud isn't checked by default — still selectable (GUI checklist,
    # --enrich-providers, the terminal UI), just opt-in now.
    enrich_providers: list[str] = field(
        default_factory=lambda: ["deezer", "apple"],
    )
    qobuz_token: str | None = None
    qobuz_local_api_url: str | None = None

    # Post-download conversion: None = keep the provider format, otherwise
    # one of core.transcode.SUPPORTED_FORMATS — a lossless target
    # ("flac", "alac", "wav", "aiff", "wavpack", "tta") re-encodes without
    # touching the samples, "mp3" encodes at `transcode_bitrate`.
    # The converted file uses the same name with a different extension so
    # skipping already-downloaded tracks still works (the converted file is
    # looked for directly before contacting providers).
    transcode_to: str | None = None
    transcode_bitrate: str = DEFAULT_MP3_BITRATE
    transcode_keep_original: bool = False
    # Caps for the converted file (0 = none): a source above them is brought
    # down — sample rate within its 44.1k/48k family, bit depth with
    # dither — even when it is already in the target format.
    transcode_max_sample_rate: int = 0
    transcode_max_bit_depth: int = 0
    #: "tpdf" or "tpdf_hp" (core/transcode.py DITHER_METHODS).
    transcode_dither: str = "tpdf"
    # On by default: a Dolby Digital (AC-3 5.1, 640 kb/s) copy of every Dolby Digital Plus
    # download, for a receiver on S/PDIF (coaxial, or optical from a TV),
    # which carries Dolby Digital but not Dolby Digital Plus. Only E-AC-3
    # files are touched. The original stays beside it unless told otherwise.
    dolby_to_ac3: bool = True
    dolby_ac3_keep_original: bool = True

    track_max_retries: int = 0
    metadata_delay_min_s: float = 0.0
    metadata_delay_max_s: float = 0.0
    provider_delay_min_s: float = 0.0
    provider_delay_max_s: float = 0.0
    auto_rate_limit_cooldown: bool = True
    stop_event: threading.Event | None = None
    # The gentle stop: once set, no further track is started, while the ones
    # already downloading finish normally. stop_event is the hard one.
    finish_event: threading.Event | None = None
    #: Asked with a track's id just before it starts; False leaves it out
    #: (the user dropped it, core/job_queue.py).
    claim_track: Callable[[str, str], bool] | None = None
    #: (id, url): True for a dropped track, before it is even looked up.
    leave_out: Callable[[str, str], bool] | None = None
    post_download_action: str = "none"
    post_download_command: str = ""
    tidal_custom_api: str | None = None
    timeout_s: int | None = None
    ext_dir: str | None = None
    # Phase 2: maximum concurrent downloads managed by the semaphore
    # asyncio.Semaphore in DownloadWorker._run_downloads_async(). Previously
    # this was a hardcoded constant (MAX_CONCURRENT_DOWNLOADS = 2) — now it is
    # configurable by the caller (CLI/API), while preserving the same default.
    max_concurrent_downloads: int = 2

    # Resume interrupted downloads instead of restarting them. The HTTP side
    # sends a Range header when a .part file survives (see
    # AsyncHttpClient.stream_to_file); this flag also stops the end-of-run
    # cleanup from deleting the .part files that make that possible. Turn it
    # off (--no-resume) to get the previous behaviour: every run starts each
    # file from zero and leaves nothing behind.
    resume: bool = True

    # Dotted "module:function" specs called after every finished track, with
    # the DownloadResult and TrackMetadata as typed objects. The safe,
    # structured counterpart to post_download_action="command" — see
    # core/hooks.py for why a shell string is a poor interface for this.
    post_download_hooks: Sequence[str | Hook] = field(default_factory=list)

    # Optional post-download QA check: flags files that declare a high
    # sample rate but whose actual spectral content stops at, or just
    # above, standard-definition limits, and files whose declared bit depth
    # is padding (see core/hires_check.py). Off by default: it adds a few
    # seconds
    # of analysis per track. Never blocks or fails a download — a finding
    # is only logged/printed as a warning.
    verify_hires: bool = False

    # What to do with a file `verify_hires` flags as fake Hi-Res. Off: the
    # finding is only a warning and the file stays. On: the flagged file is
    # set aside and the track is downloaded again at LOSSLESS, which is what
    # it actually was before somebody upsampled it — the CD-rate original is
    # both smaller and honest about what it contains. The flagged file is
    # only deleted once the replacement has actually arrived; if every
    # provider fails at LOSSLESS it is put back, so this can never leave the
    # track missing. Requires verify_hires=True and a Hi-Res request
    # (-q HI_RES / HI_RES_LOSSLESS): asking for LOSSLESS and getting
    # standard-definition audio is not a fake, it is the request.
    redownload_fake_hires: bool = False

    # For a track requested as explicit: compare the downloaded audio with
    # short iTunes/Deezer previews and refuse a censored version (see
    # core/clean_edit.py). Needs ffmpeg and adds some seconds per track.
    check_clean_edits: bool = False

    # Playlist file written next to a playlist download ("m3u8", "m3u", or
    # "none"). A whole-playlist run rewrites it in playlist order; a run of
    # loose tracks that belong to a playlist folder appends unless the full
    # current listing is supplied for a followed-playlist refresh.
    m3u_format: str = "m3u8"
    m3u_playlist_tracks: list[TrackMetadata] | None = None
    # Set when only the missing tracks of a playlist are downloaded: {id of
    # each track not selected: its file, or ""}. The M3U is then only ever
    # rewritten complete, else added to.
    m3u_owned_paths: dict[str, str] | None = None

    # The library root when `output_dir` is one playlist's subfolder inside
    # it. Loose tracks are then looked up across the whole library first: a
    # track another playlist already downloaded is linked from this one's
    # M3U instead of being downloaded a second time (issue #267).
    library_dir: str | None = None

    # Folders that already hold music from elsewhere (an older library,
    # another downloader's output). Playlists and loose tracks are looked up
    # in them too: a track found there is not downloaded again, and a
    # playlist's M3U links to it where it is (issue #272). Albums are not —
    # a release folder with holes in it is not what anyone asked for.
    library_scan_dirs: list[str] = field(default_factory=list)
    save_animated_artwork: bool = field(
        default_factory=animated_artworks_enabled_by_default,
    )
    animated_artwork_api_url: str = field(default_factory=artwork_api_url)

    def __post_init__(self) -> None:
        # Normalize immediately so the rest of the code can do `if opts.transcode_to`
        # and an unsupported format fails where it is configured, not midway
        # through a download batch.
        self.transcode_to = normalize_transcode_format(self.transcode_to)
        self.transcode_bitrate = normalize_bitrate(self.transcode_bitrate)
        self.transcode_max_sample_rate = max(
            0, int(self.transcode_max_sample_rate or 0)
        )
        self.transcode_max_bit_depth = max(0, int(self.transcode_max_bit_depth or 0))
        if self.transcode_max_bit_depth and self.transcode_max_bit_depth not in (
            16,
            24,
        ):
            msg = "transcode_max_bit_depth must be 16 or 24"
            raise ValueError(msg)
        self.transcode_dither = normalize_dither(self.transcode_dither)
        # Replacing a fake Hi-Res file means first knowing it is one, so
        # asking for the replacement is asking for the check. Resolved here
        # rather than at each entry point (CLI, profile, TUI, API) so no
        # caller can enable one without the other by omission.
        if self.redownload_fake_hires:
            self.verify_hires = True
        for field_name in (
            "metadata_delay_min_s",
            "metadata_delay_max_s",
            "provider_delay_min_s",
            "provider_delay_max_s",
        ):
            value = float(getattr(self, field_name) or 0.0)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{field_name} must be a finite number >= 0")
            setattr(self, field_name, value)
        if self.metadata_delay_max_s < self.metadata_delay_min_s:
            raise ValueError("metadata_delay_max_s must be >= metadata_delay_min_s")
        if self.provider_delay_max_s < self.provider_delay_min_s:
            raise ValueError("provider_delay_max_s must be >= provider_delay_min_s")


def _build_providers_for_name(name: str, opts: DownloadOptions) -> list[BaseProvider]:
    """Build the provider list for a service name.

    Returns a list with the native Python extension (if installed) first,
    followed by the JavaScript extension as a fallback.
    Respects explicit requests like 'ext:qobuz-web' or 'ext:qobuz-py'.
    """
    from .provider_factory import build_providers_for_name

    return build_providers_for_name(name, opts)


def _no_providers_error_message(services: list[str]) -> str:
    """Builds an actionable error when no provider (Python or JS extension)
    could be resolved for any requested service.

    Mornye now downloads exclusively through installed extensions — there
    are no built-in native providers anymore. The most common cause of an
    empty provider list is that no extension registry is configured at all,
    so nothing was ever installed. Distinguish that case (fixable by setting
    MORNYE_REGISTRIES) from the case where registries ARE configured but
    still failed to produce a usable extension for these specific services
    (network issue, registry doesn't list them, etc.).
    """
    services_str = ", ".join(services)

    urls: list[str] = []
    try:
        from .extensions import registry_config

        urls = registry_config.effective_urls()
    except Exception as e:
        logger.debug("[downloader] Unable to inspect registry config: %s", e)

    if not urls:
        return (
            f"No extensions found for: [{services_str}]. Mornye downloads "
            "exclusively through installed extensions, and no extension "
            "registry is currently configured, so none were ever installed.\n"
            "Fix: export a registry URL with MORNYE_REGISTRIES, or add it "
            "to a .env file (in the project folder or ~/.mornye_env), e.g.:\n"
            '  export MORNYE_REGISTRIES="https://your-registry-url/registry.json"\n'
            "or in .env:\n"
            "  MORNYE_REGISTRIES=https://your-registry-url/registry.json\n"
            "(comma-separate multiple registry URLs)."
        )

    registry_word = "registry is" if len(urls) == 1 else "registries are"
    return (
        f"No valid providers found in: [{services_str}]. {len(urls)} extension "
        f"{registry_word} configured but none of them produced a working "
        "extension for these services. Check your network connection, or that "
        "these services are actually listed in the registry."
    )


# ---------------------------------------------------------------------------
# Optional post-download Hi-Res verification (opts.verify_hires)
# ---------------------------------------------------------------------------

# Lossy formats never carry genuine ultrasonic content, so checking them for
# a "fake Hi-Res" spectral cutoff would either be meaningless or flag the
# format conversion itself rather than the source. Skip them outright.
_HIRES_CHECK_SKIP_FORMATS = {"mp3", "aac", "ogg", "opus", "m4a-lossy", "mp4"}

#: The canonical qualities that actually *claim* Hi-Res. A LOSSLESS request
#: answered with CD-range audio is not a fake — it is exactly what was asked
#: for — so the redownload path below only ever engages for these.
_HIRES_QUALITY_TIERS = {"HI_RES_LOSSLESS", "HI_RES"}

#: What a flagged file is replaced with. An upsampled 24/96 file has no more
#: information in it than the CD-rate master it was made from, so LOSSLESS is
#: not a downgrade here — it is the same audio, honestly labelled and smaller.
_FAKE_HIRES_FALLBACK_QUALITY = "LOSSLESS"

#: The flagged file is renamed with this suffix, not deleted, while the
#: replacement is fetched: if every provider fails at LOSSLESS it is put back.
#: Losing the only copy of a track to a *heuristic* would be a far worse
#: outcome than keeping a file whose top octave is empty.
_FAKE_HIRES_QUARANTINE_SUFFIX = ".fake-hires.bak"

# Keeps strong references to fire-and-forget background tasks so they are
# not garbage-collected mid-flight (a well-known asyncio footgun), while
# `add_done_callback` cleans each one up as soon as it finishes.
_hires_check_tasks: set[asyncio.Task] = set()


async def _analyze_hires_async(file_path: str):
    """The spectral verdict for one finished file, or None if it can't be had.

    Best-effort and completely non-fatal by design: a missing optional
    dependency, an unreadable file or an analysis error is logged at debug
    level and reported as None. A QA check must never turn a download that
    already succeeded into a failure — every caller here treats None as
    "not verified" and leaves the file exactly as it found it.
    """
    from ..core.hires_check import HiResCheckError, check_file_async, is_available

    if not is_available():
        logger.debug(
            "[hires-check] skipped for '%s': numpy/soundfile could not be "
            "imported (they are install dependencies, so this means a "
            "broken environment rather than a missing extra)",
            file_path,
        )
        return None

    try:
        return await check_file_async(file_path)
    except HiResCheckError as exc:
        logger.debug("[hires-check] skipped for '%s': %s", file_path, exc)
        return None
    except Exception as exc:  # noqa: BLE001 - a QA check must never crash the pipeline
        logger.debug(
            "[hires-check] unexpected error analyzing '%s': %s", file_path, exc
        )
        return None


def _report_hires_result(file_path: str, result) -> None:
    """Prints/logs one verdict. Warns on the console only for a finding."""
    if result.is_suspicious:
        reason = result.reason or "does not measure as Hi-Res"
        # A suspect may be a genuine master low-pass filtered in mastering;
        # saying "fake" about it would overstate what was measured.
        verdict = (
            "possibly upsampled / fake Hi-Res"
            if result.redownload_safe
            else "may be fake Hi-Res, or a filtered master"
        )
        safe_tqdm_write(
            f"  \u26a0\ufe0f  Hi-Res check: '{Path(file_path).name}' "
            f"{reason} — {verdict}.",
            file=sys.stderr,
        )
        logger.warning(
            "[hires-check] possible fake Hi-Res (%s): %s (%s)",
            result.confidence or "unknown",
            file_path,
            reason,
        )
    else:
        logger.debug(
            "[hires-check] %s -> verdict=%s (declared %d Hz / %s-bit, "
            "cutoff ~%.0f Hz, %s bits in use)",
            file_path,
            result.verdict,
            result.declared_sample_rate,
            result.declared_bit_depth or "?",
            result.cutoff_frequency_hz,
            result.effective_bit_depth or "?",
        )


async def _run_hires_check_background(file_path: str) -> None:
    """Runs the optional Hi-Res spectral check for one finished download.

    The report-only half of the feature: it looks, it warns, it changes
    nothing on disk. `--redownload-fake-hires` takes the other path (see
    _replace_fake_hires_async), which has to run inline because it acts on
    the verdict.
    """
    result = await _analyze_hires_async(file_path)
    if result is None:
        return
    _report_hires_result(file_path, result)


def _hires_check_candidate(opts: DownloadOptions, result: DownloadResult) -> bool:
    """Whether this finished download is worth analyzing at all."""
    if not opts.verify_hires or not result.file_path:
        return False
    if not result.success or result.skipped:
        return False
    return (result.format or "").lower() not in _HIRES_CHECK_SKIP_FORMATS


def _fake_hires_redownload_applies(
    opts: DownloadOptions,
    result: DownloadResult,
) -> bool:
    """Whether the inline redownload path owns this result.

    When it does, `_schedule_hires_check` stands down: the file would
    otherwise be decoded and analyzed twice, once by each path, and the
    background copy could still be reading a file the inline one has
    already replaced.
    """
    if not opts.redownload_fake_hires or not _hires_check_candidate(opts, result):
        return False
    return normalize_quality(opts.quality) in _HIRES_QUALITY_TIERS


def _schedule_hires_check(opts: DownloadOptions, result: DownloadResult) -> None:
    """Fires the report-only Hi-Res check for a successful download.

    Scheduled as a background task rather than awaited inline: the
    analysis takes a few CPU-bound seconds, and blocking here would stall
    this track's slot (and any progress output) for every download, opt-in
    feature or not. Requires a running event loop — always true here, since
    this is only ever called from within the async download pipeline.
    """
    if not _hires_check_candidate(opts, result):
        return
    if _fake_hires_redownload_applies(opts, result):
        return

    file_path = result.file_path
    if not file_path:
        return
    try:
        task = asyncio.create_task(_run_hires_check_background(file_path))
    except RuntimeError:
        # No running event loop (shouldn't happen in practice here) — skip
        # rather than raise, consistent with this check's non-fatal contract.
        logger.debug(
            "[hires-check] could not schedule check for '%s': no running event loop",
            result.file_path,
        )
        return

    _hires_check_tasks.add(task)
    task.add_done_callback(_hires_check_tasks.discard)


class _TransferActivity:
    """Wraps a provider progress callback and remembers when bytes last moved.

    `timeout_s` used to be a wall-clock limit on the whole provider attempt,
    transfer included: a large Hi-Res file on a slow line was cancelled while
    data was still arriving, and the fallback then started the next provider
    from zero. This lets `_await_with_stall_timeout` tell a stalled attempt
    from one that is merely slow. Called from the event loop or from the JS
    runtime's reader thread; a float assignment is safe from either.
    """

    def __init__(self, cb: Any) -> None:
        self._cb = cb
        self._last_bytes = -1
        self.last_activity: float | None = None

    def __call__(self, written: int, total: int) -> Any:
        try:
            current = int(written or 0)
        except (TypeError, ValueError):
            current = 0
        if current != self._last_bytes:
            self._last_bytes = current
            self.last_activity = time.monotonic()
        return self._cb(written, total)


async def _await_with_stall_timeout(
    awaitable: Any,
    timeout_s: float,
    activity: _TransferActivity | None,
    *,
    poll_s: float = 0.5,
) -> Any:
    """Awaits a provider attempt, bounding stalls rather than total time.

    Until the first byte arrives the attempt has `timeout_s` to resolve its
    stream (ticket, manifest, signed URL). Once data is flowing, it is
    cancelled only after `timeout_s` with no progress at all. Raises
    `asyncio.TimeoutError` like `asyncio.wait_for`, so callers keep their
    existing handling.
    """
    task = asyncio.ensure_future(awaitable)
    started = time.monotonic()
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=min(poll_s, timeout_s))
            if done:
                return task.result()
            last = activity.last_activity if activity is not None else None
            reference = started if last is None else max(last, started)
            if time.monotonic() - reference >= timeout_s:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                raise TimeoutError
    except asyncio.CancelledError:
        task.cancel()
        raise


async def _await_pending_hires_checks(timeout_s: float = 30.0) -> None:
    """Waits for any in-flight background `--verify-hires` tasks.

    Called once at the end of a run so their findings are printed before
    the process exits, instead of being silently dropped when a short job
    finishes faster than the analysis. Bounded by `timeout_s` so a stuck
    check can never hang the whole program; never raises.
    """
    pending = [t for t in _hires_check_tasks if not t.done()]
    if not pending:
        return
    with contextlib.suppress(Exception):
        await asyncio.wait(pending, timeout=timeout_s)


#: Containers a provider can deliver. Used to find the untranscoded source
#: that `transcode_keep_original` leaves beside the converted file — the
#: DownloadResult only ever names the converted one.
_PROVIDER_AUDIO_SUFFIXES = (
    ".flac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".aiff",
    ".wv",
    ".tta",
)


def _retained_transcode_sources(result_path: str, opts: DownloadOptions) -> list[str]:
    """The provider's own file(s) kept beside `result_path`, or [].

    With `transcode_keep_original` the source survives the conversion under
    the same stem and its own extension. It has to be set aside along with
    the converted file: the replacement pass asks the providers again, and
    BaseProvider._file_exists() would find that leftover and report the
    track as already downloaded — so the flagged file would be restored and
    nothing would ever be replaced.

    Probed by extension rather than by listing the folder: an album
    directory can be large, and a stem is free to contain glob characters.
    """
    if not (opts.transcode_to and opts.transcode_keep_original):
        return []

    target = Path(result_path)
    current = target.suffix.lower()
    retained = []
    for suffix in _PROVIDER_AUDIO_SUFFIXES:
        if suffix == current:
            continue
        candidate = target.with_suffix(suffix)
        with contextlib.suppress(OSError):
            if candidate.is_file():
                retained.append(str(candidate))
    return retained


async def _quarantine_file_async(path: str) -> str | None:
    """Moves `path` aside and returns where it went, or None if it couldn't.

    A rename inside the same folder: atomic, instant whatever the file's
    size, and it frees the name so the replacement download lands exactly
    where the flagged file was (and so no provider's "already downloaded"
    check sees the old file and skips).
    """
    quarantined = path + _FAKE_HIRES_QUARANTINE_SUFFIX

    def _do_move() -> str:
        # A leftover from an interrupted earlier run would make os.replace
        # silently drop it; it is a stale copy of this same track, so
        # letting the new one take its place is the right resolution.
        os.replace(path, quarantined)
        return quarantined

    try:
        return await asyncio.to_thread(_do_move)
    except OSError as exc:
        logger.warning(
            "[hires-check] could not set '%s' aside for replacement: %s", path, exc
        )
        return None


async def _restore_quarantined_file_async(quarantined: str, original: str) -> None:
    """Puts a quarantined file back under its own name. Never raises."""

    def _do_restore() -> None:
        os.replace(quarantined, original)

    try:
        await asyncio.to_thread(_do_restore)
    except OSError as exc:
        logger.warning(
            "[hires-check] could not restore '%s' to '%s': %s",
            quarantined,
            original,
            exc,
        )


async def _discard_quarantined_file_async(quarantined: str) -> None:
    """Deletes a quarantined file once its replacement is on disk."""

    def _do_unlink() -> None:
        os.unlink(quarantined)

    try:
        await asyncio.to_thread(_do_unlink)
    except OSError as exc:
        # The replacement is already in place, so this is untidy, not
        # broken: say where the leftover is and carry on.
        logger.warning(
            "[hires-check] replacement downloaded but could not delete '%s': %s",
            quarantined,
            exc,
        )


async def _move_file_async(src: str, dst: str) -> None:
    """Async thread-safe helper to rename/move files."""

    def _do_move() -> None:
        os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
        if os.path.abspath(src) != os.path.abspath(dst):
            if os.path.exists(dst):
                os.remove(dst)
            shutil.move(src, dst)

    await asyncio.to_thread(_do_move)


async def _get_file_size_mb_async(path: str) -> float:
    """Async thread-safe helper to calculate file size in MB."""

    def _do_get():
        if path and os.path.exists(path):
            return os.path.getsize(path) / (1024 * 1024)
        return 0.0

    return await asyncio.to_thread(_do_get)


def transcode_target_path(
    metadata: TrackMetadata,
    output_dir: str,
    opts: DownloadOptions,
    position: int = 1,
) -> Path | None:
    """Final path a track will have once transcoded, or None if transcoding is off.

    Mirrors the naming used by `BaseProvider._build_output_path()` — same
    template, same options, only a different extension — so the file can be
    looked up before any provider is contacted.
    """
    if not opts.transcode_to:
        return None
    # Dolby audio is never transcoded (core/transcode.py keeps it as it
    # arrives), so an Atmos download has no transcoded file to look for.
    # Looked for anyway, the ALAC .m4a of the same track's Hi-Res download
    # answered "already downloaded as ALAC" and the Atmos request was skipped
    # before any provider was asked.
    if normalize_quality(opts.quality) == "DOLBY_ATMOS":
        return None

    extension = extension_for(opts.transcode_to)
    if opts.output_path:
        base, _ = os.path.splitext(opts.output_path)
        return Path(base + extension)

    filename = build_filename(
        metadata,
        fmt=opts.filename_format,
        position=position,
        include_track_number=opts.use_track_numbers,
        use_album_track_number=opts.use_album_track_numbers,
        first_artist_only=opts.first_artist_only,
        extension=extension,
    )
    return Path(output_dir) / filename


async def _transcode_result_async(
    result: DownloadResult,
    opts: DownloadOptions,
) -> DownloadResult:
    """Compatibility wrapper for the application post-processing service."""
    from .post_processing import _transcode_result

    return await _transcode_result(result, opts)


#: The fields that say *which recording* this is, as opposed to the ones a
#: provider is welcome to improve (cover art, label, release date).
_IDENTITY_FIELDS = ("isrc", "title", "artists", "album", "duration_ms", "is_explicit")


async def _write_lrc_sidecars_async(
    result: DownloadResult,
    metadata: TrackMetadata,
    opts: DownloadOptions,
) -> None:
    from .post_processing import _write_lrc_sidecars

    await _write_lrc_sidecars(result, metadata, opts)


async def _write_canvas_sidecars_async(
    result: DownloadResult,
    metadata: TrackMetadata,
    opts: DownloadOptions,
) -> None:
    from .post_processing import _write_canvas_sidecars

    await _write_canvas_sidecars(result, metadata, opts)
    return


async def _write_animated_artwork_sidecar_async(
    result: DownloadResult,
    metadata: TrackMetadata,
    opts: DownloadOptions,
) -> None:
    from .post_processing import _write_animated_artwork_sidecar

    await _write_animated_artwork_sidecar(result, metadata, opts)

    """Save the track's Spotify Canvas beside it, if asked for.

    Runs after transcoding and after any move, so the clip lands next to
    the file the user ends up with. An existing sidecar is left alone
    rather than re-fetched, which is what makes a re-run cheap.

    Also runs for a track that was *skipped* — one already in the output
    folder, or already present in the transcode target format. That is
    deliberate, and unlike the .lrc sidecars: lyrics are read back out of
    the finished file, so a skipped track's .lrc can be written at any
    time, while a canvas has to be fetched and so is only ever written
    here. Without this, switching --save-canvas on over a library that is
    already downloaded did nothing at all — every track skips, and the
    canvases were never collected.

    Never raises. A track with no canvas is the normal case, not an error,
    and neither it nor an unwritable folder may turn a finished download
    into a failed one.
    """
    if not (opts.save_canvas or opts.canvas_library_dir) or not result.file_path:
        return

    from ..core.canvas import (
        CANVAS_SUFFIXES,
        download_canvas_async,
        fetch_canvas_async,
    )

    audio = Path(result.file_path)
    artist = metadata.first_artist if opts.first_artist_only else metadata.artists
    stem = fit_name_bytes(f"{sanitize(artist)} - {sanitize(metadata.title)}")

    def _destinations(suffix: str) -> list[Path]:
        out: list[Path] = []
        if opts.save_canvas:
            out.append(audio.with_suffix(suffix))
        if opts.canvas_library_dir:
            out.append(Path(opts.canvas_library_dir).expanduser() / f"{stem}{suffix}")
        # Belt and braces: no canvas extension collides with an audio one
        # today, but a sidecar must never be able to land on the track.
        return [dest for dest in out if dest != audio]

    try:
        # Cheap pre-check, so an album that was already fetched costs no
        # requests at all — which is what makes this affordable on the
        # skip paths, where it runs for every track of a re-run.
        #
        # Every extension, not just .mp4: an image canvas lands as .jpg,
        # and a pre-check that only knew about video would miss it and go
        # back to the network for that track on every single run. The real
        # check, against the suffix the URL turns out to carry, still
        # happens once the canvas is known.
        if any(
            all(dest.exists() for dest in _destinations(suffix))
            for suffix in CANVAS_SUFFIXES
        ):
            return

        canvas = await fetch_canvas_async(
            metadata.id,
            providers=opts.canvas_providers or None,
        )
        if not canvas:
            logger.debug("[canvas] none for %s", metadata.title)
            return

        destinations = [
            dest for dest in _destinations(canvas.suffix) if not dest.exists()
        ]
        if not destinations:
            return

        payload = await download_canvas_async(canvas)
        if not payload:
            return

        def _write() -> list[str]:
            written: list[str] = []
            for dest in destinations:
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Written under a temporary name in the destination's own
                # folder and renamed into place: a canvas interrupted
                # halfway would otherwise leave a truncated video that the
                # "already there" check above would then trust forever.
                partial = dest.with_name(dest.name + ".part")
                partial.write_bytes(payload)
                partial.replace(dest)
                written.append(str(dest))
            return written

        for written in await asyncio.to_thread(_write):
            logger.info("[canvas] wrote %s (via %s)", written, canvas.provider)

    except Exception as exc:
        logger.warning("[canvas] could not save one for %s: %s", metadata.title, exc)


async def _apply_post_processing_async(
    result: DownloadResult,
    metadata: TrackMetadata,
    opts: DownloadOptions,
) -> DownloadResult:
    return await apply_post_processing(result, metadata, opts)

    """Apply output transforms after provider execution.

    The ordering lives behind the application post-processing boundary; the
    legacy helpers remain implementation details until their extraction is
    complete.
    """
    if opts.transcode_to and not result.skipped:
        result = await _transcode_result_async(result, opts)
        if not result.success:
            return result
    if result.success and not result.skipped:
        await _write_lrc_sidecars_async(result, metadata, opts)
    if result.success:
        await _write_canvas_sidecars_async(result, metadata, opts)
    return result


async def _inject_provider_metadata_async(
    provider: BaseProvider,
    result: DownloadResult,
    metadata: TrackMetadata,
    opts: DownloadOptions,
    is_album: bool,
) -> None:
    """Ensure provider-produced files carry the requested metadata.

    JavaScript extensions historically do this themselves because they also
    expose release-specific fields from their response. Python extensions
    implement the smaller ``BaseProvider`` contract and normally return audio
    only, so the host must tag their result before post-processing/transcoding.
    """
    if (
        getattr(provider, "handles_metadata_injection", False)
        or result.skipped
        or not result.file_path
    ):
        return

    path = Path(result.file_path)
    if not path.is_file():
        return

    try:
        from ..core.tagger import EmbedOptions, embed_metadata_async

        await embed_metadata_async(
            path,
            metadata,
            EmbedOptions(
                cover_url=metadata.cover_url or "",
                first_artist_only=opts.first_artist_only,
                artist_separator=opts.artist_separator,
                embed_lyrics=opts.embed_lyrics,
                lyrics_providers=opts.lyrics_providers,
                apple_lyrics_word_by_word=opts.apple_lyrics_word_by_word,
                enrich=opts.enrich_metadata,
                enrich_providers=opts.enrich_providers,
                enrich_qobuz_token=opts.qobuz_token or "",
                is_album=is_album,
                source_url=str(getattr(result, "source", "") or ""),
            ),
        )
    except Exception as exc:
        logger.warning(
            "[%s] Host metadata injection failed (non-fatal): %s",
            provider.name,
            exc,
        )


def _restore_identity(metadata: TrackMetadata, requested: TrackMetadata) -> None:
    """Undo any change a provider made to what names the recording.

    Providers write their findings onto the TrackMetadata they are handed,
    and the same object goes to the next provider in the list — so one
    provider's mistake becomes the next provider's brief. The tidal
    extension resolves an ISRC through Qobuz and writes it back *before* it
    finds out it has no API to download from; the karaoke ISRC it collected
    for "Like Him" then travelled to qobuz, which matched it exactly and was
    waved through.

    Only fields the request actually had are put back. A provider that fills
    in an ISRC nobody knew is doing the next one a favour, and that survives.
    """
    for name in _IDENTITY_FIELDS:
        wanted = getattr(requested, name)
        if wanted and getattr(metadata, name) != wanted:
            setattr(metadata, name, wanted)


def _restore_metadata(metadata: TrackMetadata, snapshot: TrackMetadata) -> None:
    """Put `metadata` back the way it was before a provider touched it.

    The whole object, not just the identity fields: this runs when a
    download has been rejected outright, so the cover, label and release
    date the rejected provider supplied describe the wrong recording too.
    """
    for name in type(metadata).model_fields:
        setattr(metadata, name, getattr(snapshot, name))


async def _reject_wrong_recording_async(
    metadata: TrackMetadata,
    snapshot: TrackMetadata,
    result: DownloadResult,
    provider_name: str,
) -> DownloadResult:
    """`result` unchanged, or a failure if the provider fetched another take.

    See core/recording_guard.py. The file is deleted rather than kept and
    renamed: it carries the requested track's tags, so a copy left on disk
    is indistinguishable from the real thing on the next run.
    """
    reason = await wrong_recording_reason_async(
        requested_isrc=snapshot.isrc,
        resolved_isrc=metadata.isrc,
        title=snapshot.title,
        artist=snapshot.artists,
        duration_ms=snapshot.duration_ms,
        is_explicit=snapshot.is_explicit,
    )
    if not reason:
        return result

    return _refuse_recording(metadata, snapshot, result, provider_name, reason)


def _refuse_recording(
    metadata: TrackMetadata,
    snapshot: TrackMetadata,
    result: DownloadResult,
    provider_name: str,
    reason: str,
) -> DownloadResult:
    """Removes the refused file and fails this provider's attempt."""
    logger.warning("[%s] Wrong recording: %s", provider_name, reason)
    if result.file_path:
        with contextlib.suppress(OSError):
            Path(result.file_path).unlink()
    _restore_metadata(metadata, snapshot)
    return DownloadResult.fail(provider_name, f"Wrong recording: {reason}")


async def _reject_clean_edit_async(
    metadata: TrackMetadata,
    snapshot: TrackMetadata,
    result: DownloadResult,
    provider_name: str,
    opts: DownloadOptions,
) -> DownloadResult:
    """`result` unchanged, or a failure if the audio of an explicit track is
    decisively a censored version. See core/clean_edit.py.
    """
    if not (opts.check_clean_edits and snapshot.is_explicit and result.file_path):
        return result
    delivered = await asyncio.to_thread(_delivered_tier, result.file_path)
    if delivered and delivered[0] == "ATMOS":
        # Another mix than the stereo previews: a comparison proves nothing.
        return result
    try:
        reason = await clean_edit_reason_async(
            file_path=result.file_path,
            title=snapshot.title,
            artist=(snapshot.artist_names or snapshot.artists.split(","))[0],
            isrc=normalize_isrc(snapshot.isrc),
            duration_ms=snapshot.duration_ms,
        )
    except Exception as exc:  # noqa: BLE001 - a check must never fail a download
        logger.debug("[clean-edit] skipped for '%s': %s", result.file_path, exc)
        return result
    if not reason:
        return result
    return _refuse_recording(metadata, snapshot, result, provider_name, reason)


#: Ranks for the "is this at least what was asked for" check below.
_TIER_RANK = {"ENCRYPTED": -1, "LOSSY": 0, "LOSSLESS": 1, "HI_RES": 2, "ATMOS": 3}
_LOSSLESS_SUFFIXES = frozenset({".flac", ".wav", ".aif", ".aiff", ".alac"})
_MP4_SUFFIXES = frozenset({".m4a", ".mp4", ".m4b"})
#: Dolby codecs an Atmos stream arrives in: E-AC-3 + JOC (Tidal) or AC-4
#: (Amazon), as mutagen spells the MP4 sample entries.
_DOLBY_CODECS = ("ec-3", "ac-3", "ac-4")
_DOLBY_SUFFIXES = frozenset({".ec3", ".eac3", ".ac3", ".ac4"})


def _offers_atmos(provider: Any, opts: Any) -> bool:
    """Whether a provider would be asked for an actual Dolby Atmos stream.

    A JS extension answers through the quality options its manifest
    declares (Tidal's ``DOLBY_ATMOS``, Amazon's ``ac4``); one with none
    silently maps an Atmos request onto lossless stereo. A per-service
    quality the user picked counts, so an Amazon override of ``best`` is
    not Atmos (the caller keeps such a provider anyway, as a choice).
    """
    if hasattr(provider, "select_quality"):
        from ..extensions.quality_options import is_atmos_option

        chosen = str(
            provider.select_quality(
                "DOLBY_ATMOS", _extension_quality_override(provider, opts)
            )
        )
        options = getattr(provider, "quality_options", None) or []
        return any(
            str(option.get("id")) == chosen and is_atmos_option(option)
            for option in options
            if isinstance(option, dict)
        )
    return quality_for_provider(provider.name, "DOLBY_ATMOS") == "DOLBY_ATMOS"


def _strict_atmos_providers(providers: list[Any], opts: Any) -> list[Any]:
    """With Dolby Atmos requested and quality fallback off, only the
    providers that can serve Atmos; otherwise `providers` unchanged."""
    if opts.allow_fallback or normalize_quality(opts.quality) != "DOLBY_ATMOS":
        return providers
    # A quality picked for one service (Amazon's Dolby Digital Plus, say) is
    # the user's own choice for it, not a fallback: that provider stays.
    kept = [
        provider
        for provider in providers
        if _extension_quality_override(provider, opts) or _offers_atmos(provider, opts)
    ]
    skipped = [provider.name for provider in providers if provider not in kept]
    if skipped:
        logger.info(
            "[quality] Dolby Atmos without fallback: skipping %s (no Atmos option)",
            ", ".join(skipped),
        )
    return kept


_TIER_LABELS = {
    "DOLBY_ATMOS": "Dolby Atmos",
    "HI_RES_LOSSLESS": "Hi-Res Lossless",
    "HI_RES": "Hi-Res",
    "LOSSLESS": "Lossless",
}
_HI_RES_OPTION_IDS = {"HI_RES_LOSSLESS", "HI_RES"}
_HI_RES_OPTION_HINTS = ("hi-res", "hires", "24-bit", "24bit")


def _quality_passes(opts: DownloadOptions) -> list[str] | None:
    """The tiers to try one after the other, every service at each, when
    quality fallback is on and there is something to fall back to.

    None leaves the track to a single pass, as before: fallback off (every
    service at the requested tier only), or a request with no lower tier.
    """
    if not opts.allow_fallback:
        return None
    chain = quality_fallback_chain(opts.quality)
    return chain if len(chain) > 1 else None


def _offers_tier(provider: Any, tier: str, opts: DownloadOptions) -> bool:
    """Whether a strict pass at `tier` should ask `provider` at all.

    Only a service that declares its qualities and has none at that tier is
    left out — asked anyway it would serve its best (a 16-bit file for a
    Hi-Res request) only for the file to be thrown away. A service that
    declares nothing, or for which the user picked a quality, is asked.
    Dolby Atmos is narrowed inside the pass (_strict_atmos_providers).

    One exception to the picked quality: in a Hi-Res pass of the quality
    fallback (DownloadService walking the tiers), a pick that is plainly not
    Hi-Res — Deezer set to "FLAC 16-bit" — is left out too. Asked, it could
    only answer with a 16-bit file that ends the search before a later
    service gets to offer the 24-bit one; the Lossless pass asks it anyway.
    """
    if tier not in _HI_RES_OPTION_IDS:
        return True
    options = getattr(provider, "quality_options", None)
    override = _extension_quality_override(provider, opts)
    if override:
        if not getattr(opts, "quality_tier_pass", False) or not isinstance(
            options, list
        ):
            return True
        picked = next(
            (
                option
                for option in options
                if isinstance(option, dict)
                and str(option.get("id") or "").lower() == override.lower()
            ),
            None,
        )
        return picked is None or _is_hi_res_option(picked)
    if not isinstance(options, list) or not options:
        return True
    return any(
        isinstance(option, dict) and _is_hi_res_option(option) for option in options
    )


def _is_hi_res_option(option: dict) -> bool:
    option_id = str(option.get("id") or "").upper()
    # Amazon's "FLAC Best Available" says "up to 24-bit/192kHz" only in
    # its description, so that is read too.
    text = " ".join(
        str(option.get(key) or "") for key in ("label", "description")
    ).lower()
    return option_id in _HI_RES_OPTION_IDS or any(
        h in text for h in _HI_RES_OPTION_HINTS
    )


async def _download_by_tier_async(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int,
    is_album: bool,
    snapshot: TrackMetadata,
    tiers: list[str],
) -> DownloadResult:
    """Quality fallback, best tier first across every service.

    Hi-Res Lossless is asked of Tidal, Qobuz, Amazon and Deezer in turn, and
    only when none of them has it does the track go back to the first
    service for Lossless, and so on down the tiers. Each tier but the last
    is strict (a quieter file is discarded, as with fallback off), so a
    16-bit file from the first service never wins over a 24-bit one from
    the second. The last tier keeps the fallback the services do themselves.
    """
    failures: list[str] = []
    asked: list[ProviderFailure] = []
    for index, tier in enumerate(tiers):
        last = index == len(tiers) - 1
        if index:
            # The previous pass's providers wrote their findings onto the
            # shared TrackMetadata; this pass gets the request, not those.
            _restore_metadata(metadata, snapshot)
            previous = _TIER_LABELS.get(tiers[index - 1], tiers[index - 1])
            current = _TIER_LABELS.get(tier, tier)
            safe_tqdm_write(
                f"  ↓  [#{position}] No service has '{metadata.title}' in "
                f"{previous} — trying {current} from the first service.",
            )
            logger.info(
                "[quality] %s — %s: no %s on any service, trying %s",
                metadata.artists,
                metadata.title,
                previous,
                current,
            )
        pass_providers = (
            providers if last else [p for p in providers if _offers_tier(p, tier, opts)]
        )
        if not pass_providers:
            failures.append(f"{_TIER_LABELS.get(tier, tier)}: no service offers it")
            continue
        result = await _download_one_pass_async(
            metadata,
            output_dir,
            pass_providers,
            replace(
                opts, quality=tier, allow_fallback=last, quality_tier_pass=not last
            ),
            position,
            is_album,
        )
        if result.success:
            return result
        failures.append(f"{_TIER_LABELS.get(tier, tier)}: {result.error}")
        asked.extend(f for f in result.provider_failures if f not in asked)
    return DownloadResult.fail(
        "none", " | ".join(failures), common_error_kind(asked), asked
    )


def _required_tier(quality: str) -> str | None:
    """The minimum delivered tier a strict (no-fallback) run accepts, or
    None when the request is not one the file itself can be checked
    against: HIGH/LOW never asked for lossless."""
    requested = normalize_quality(quality)
    if requested == "DOLBY_ATMOS":
        return "ATMOS"
    if requested in ("HI_RES_LOSSLESS", "HI_RES"):
        return "HI_RES"
    if requested == "LOSSLESS":
        return "LOSSLESS"
    return None


def _delivered_tier(path: str) -> tuple[str, str] | None:
    """`(tier, description)` of a downloaded file, or None when it cannot
    be read — an unreadable file is never rejected on a guess."""
    try:
        from mutagen import File as MutagenFile

        src = Path(path)
        info = getattr(MutagenFile(str(src)), "info", None)
        if info is None:
            return None
        rate = int(getattr(info, "sample_rate", 0) or 0)
        depth = int(getattr(info, "bits_per_sample", 0) or 0)
        channels = int(getattr(info, "channels", 0) or 0)
        suffix = src.suffix.lower()
        codec = ""
        if suffix in _MP4_SUFFIXES:
            codec = str(getattr(info, "codec", "") or "").lower()
            lossless = codec.startswith(("alac", "flac"))
        else:
            lossless = suffix in _LOSSLESS_SUFFIXES
        dolby = codec.startswith(_DOLBY_CODECS) or suffix in _DOLBY_SUFFIXES
    except Exception as exc:
        logger.debug("[quality] could not probe %s: %s", path, exc)
        return None
    if codec.startswith(("enca", "encv")):
        # A CENC sample entry: the key was never applied, so no player can
        # read it whatever is inside.
        return "ENCRYPTED", "a still-encrypted file"
    if dolby:
        return "ATMOS", f"Dolby {codec or suffix.lstrip('.')}"
    if not rate:
        return None
    desc = f"{depth}-bit/{rate / 1000:g} kHz" if depth else f"{rate / 1000:g} kHz"
    if channels > 2:
        # Multichannel lossless (a 5.1 FLAC) is spatial, not a downgrade.
        return "ATMOS", f"{channels}-channel {desc}"
    if channels:
        desc = f"{desc} {'stereo' if channels == 2 else 'mono'}"
    if not lossless:
        return "LOSSY", f"lossy {desc}"
    if depth > 16 or rate > 48000:
        return "HI_RES", desc
    return "LOSSLESS", desc


# ── Files a strict tier pass turned down ────────────────────────────────────
# Quality fallback asks every service for Hi-Res before any for Lossless
# (DownloadService walks the tiers). A 16-bit file served in the Hi-Res pass
# used to be deleted, and the Lossless pass then downloaded the same 16-bit
# song again from the first service: 20 MB thrown away per track, and a
# second chance to hit a 429. The file is now set aside next to where it was
# written, and the next pass whose tier it meets takes it before asking any
# service. Process-wide, because each service runs in its own engine.


@dataclass
class _HeldFile:
    held_path: str
    original_path: str
    provider: str
    tier: str
    fmt: str | None
    handles_metadata_injection: bool


_HELD: dict[str, _HeldFile] = {}
_HELD_LOCK = threading.Lock()
_HELD_PREFIX = ".mornye-held-"


def _hold_key(metadata: Any, output_dir: str) -> str:
    """One track in one folder: the same song downloaded into two folders
    (two accounts, a playlist subfolder) never shares a held file."""
    # The id before the ISRC: an extension can write an ISRC it found back
    # onto the metadata (see _download_one_pass_async), the id stays put.
    ident = (
        getattr(metadata, "id", "")
        or getattr(metadata, "isrc", "")
        or f"{getattr(metadata, 'title', '')}|{getattr(metadata, 'artists', '')}"
    )
    return f"{os.path.abspath(output_dir)}::{ident}"


def _discard_held(key: str | None) -> None:
    if not key:
        return
    with _HELD_LOCK:
        held = _HELD.pop(key, None)
    if held is not None:
        with contextlib.suppress(OSError):
            Path(held.held_path).unlink()


def _hold_below_tier_file(
    key: str, result: DownloadResult, provider: Any, tier: str
) -> bool:
    """Sets the file aside for a later pass; False when it was not kept (a
    better one is already held, or it could not be moved)."""
    path = Path(str(result.file_path))
    held_path = path.with_name(f"{_HELD_PREFIX}{uuid.uuid4().hex}{path.suffix}")
    with _HELD_LOCK:
        current = _HELD.get(key)
        if current is not None and _TIER_RANK[current.tier] >= _TIER_RANK[tier]:
            return False
        try:
            os.replace(path, held_path)
        except OSError:
            return False
        _HELD[key] = _HeldFile(
            held_path=str(held_path),
            original_path=str(path),
            provider=str(getattr(provider, "name", result.provider or "")),
            tier=tier,
            fmt=result.format,
            handles_metadata_injection=bool(
                getattr(provider, "handles_metadata_injection", False)
            ),
        )
    if current is not None:
        with contextlib.suppress(OSError):
            Path(current.held_path).unlink()
    return True


def _take_held(key: str, opts: DownloadOptions) -> _HeldFile | None:
    """The held file, when this pass accepts its tier: any tier in the last,
    permissive pass, otherwise one at least as good as the pass asks for."""
    with _HELD_LOCK:
        held = _HELD.get(key)
        if held is None:
            return None
        if not Path(held.held_path).is_file():
            _HELD.pop(key, None)
            return None
        if not opts.allow_fallback:
            required = _required_tier(opts.quality)
            if required is not None and _TIER_RANK[held.tier] < _TIER_RANK[required]:
                return None
        return _HELD.pop(key)


class _HeldFileProvider:
    """Hands back a held file as if its service had just downloaded it, so it
    goes through the same checks, tagging and transcode as any download."""

    def __init__(self, held: _HeldFile) -> None:
        self._held = held
        self.name = held.provider
        self.handles_metadata_injection = held.handles_metadata_injection

    def select_quality(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ARG002
        return None

    def set_progress_callback(self, callback: Any) -> None:  # noqa: ARG002
        return None

    async def download_track_async(
        self,
        metadata: Any,
        output_dir: str,  # noqa: ARG002
        **kwargs: Any,  # noqa: ARG002
    ) -> DownloadResult:
        held = self._held
        try:
            await asyncio.to_thread(os.replace, held.held_path, held.original_path)
        except OSError as exc:
            return DownloadResult.fail(
                held.provider, f"Held file is gone: {exc}", ErrorKind.FILE_IO
            )
        logger.info(
            "[%s] Using the file already downloaded in the stricter pass: %s — %s",
            held.provider,
            getattr(metadata, "artists", ""),
            getattr(metadata, "title", ""),
        )
        return DownloadResult.ok(
            held.provider, held.original_path, cast(Any, held.fmt or "flac")
        )


async def _reject_quality_downgrade_async(
    result: DownloadResult,
    opts: DownloadOptions,
    provider: Any,
    hold_key: str | None = None,
) -> DownloadResult:
    """`result` unchanged, or a failure when quality fallback is off and the
    provider quietly served less than the requested quality.

    Most services hand back their best available stream instead of refusing
    a tier they lack — a 16-bit file for a Hi-Res request — so the
    extension reports success either way. With fallback off the file is
    deleted and the next provider gets the same request at the same
    quality; the track fails only when none of them has it.
    """
    if opts.allow_fallback or not result.file_path:
        return result
    # A quality picked for this one service (Settings → per-extension
    # quality) is the user's choice, not a fallback.
    if _extension_quality_override(provider, opts):
        return result
    required = _required_tier(opts.quality)
    if required is None:
        return result
    delivered = await asyncio.to_thread(_delivered_tier, result.file_path)
    if delivered is None or _TIER_RANK[delivered[0]] >= _TIER_RANK[required]:
        return result

    wanted = normalize_quality(opts.quality)
    reason = _strict_reason(opts)
    log = logger.info if opts.quality_tier_pass else logger.warning
    log(
        "[%s] Quality below requested (%s, wanted %s): %s",
        provider.name,
        delivered[1],
        wanted,
        reason,
    )
    # In a tier pass the file is what a later, lower pass would download
    # again: kept for it (see _HeldFile). With fallback really off it is
    # not wanted at all.
    kept = (
        bool(getattr(opts, "quality_tier_pass", False))
        and hold_key is not None
        and _hold_below_tier_file(hold_key, result, provider, delivered[0])
    )
    if not kept:
        with contextlib.suppress(OSError):
            Path(result.file_path).unlink()
    return DownloadResult.fail(
        provider.name,
        f"Quality below requested: got {delivered[1]}, wanted {wanted} ({reason})",
    )


def _strict_reason(opts: Any) -> str:
    """Why a strict pass discards a lower-quality file, in the user's terms."""
    if getattr(opts, "quality_tier_pass", False):
        return "trying the other services at this quality before a lower one"
    return "quality fallback is off"


def _is_tier_miss(opts: Any, error: str | None) -> bool:
    """A strict tier pass where the provider simply lacks that tier: an
    expected step of quality fallback, not a provider failure."""
    return bool(getattr(opts, "quality_tier_pass", False)) and str(
        error or ""
    ).startswith("Quality below requested")


async def _record_provider_outcome(
    provider_name: str,
    success: bool,
    duration_s: float,
    error: str = "",
) -> None:
    """Feeds core/provider_stats so /api/metrics and the extension health
    panel have something to show. Never raises — see that module's
    record_provider_attempt_async().
    """
    try:
        from ..core.provider_stats import record_provider_attempt_async

        await record_provider_attempt_async(provider_name, success, duration_s, error)
    except Exception:
        logger.debug(
            "[stats] could not record %s outcome", provider_name, exc_info=True
        )


#: What a provider says when the track simply is not there. Asking it again
#: a few seconds later gets the same answer: unlike a 503, a timeout or a
#: dropped connection, these are not worth a retry.
_DEFINITIVE_FAILURE = re.compile(
    r"not available|not found|no verified|no match|unavailable in|"
    r"\bHTTP 404\b|\b404 Not Found\b|TRACK_NOT_FOUND|"
    # The provider's file is another recording, or a different length: the
    # same request returns the same file, which is downloaded only to be
    # removed again (issue #284). A *truncated* short track is not in here:
    # that one can be a dropped transfer.
    r"\bWrong track:|\bWrong duration: file is|"
    # Fallback off and the provider only has a lower tier: asking again
    # returns the same lower-tier stream.
    r"\bQuality below requested:",
    re.IGNORECASE,
)


def _definitive_failure(error: str | None) -> bool:
    """Whether a provider's failure is an answer ("not there") rather than
    a hiccup. A 503 or a timeout is never definitive."""
    text = str(error or "")
    # A refused file (see _refuse_recording): the same request returns the
    # same one. Asked first, since the reason may quote any title or length.
    if text.startswith("Wrong recording:"):
        return True
    if re.search(r"\b(5\d\d|429)\b|timed? ?out|timeout|connection", text, re.I):
        return False
    return bool(_DEFINITIVE_FAILURE.search(text))


# ── "Not there", remembered from one quality tier to the next ──────────────
# Quality fallback asks every service for Hi-Res, then every service again
# for Lossless. A service that answered "the track is not there" in the
# Hi-Res pass was asked again in the Lossless one, with its whole chain of
# extensions: the log of a song only Apple Music carries showed Qobuz
# repeating 18 s of searches for the same "Track not available". The
# answer is kept per track and skipped by a later pass at a *lower* tier
# only, so a fresh attempt (which starts at the top tier again) still asks
# everyone, and "Quality below requested" is never kept: that one is the
# reason the next tier is tried at all.

#: How long an answer is trusted: well past one tier walk.
_NOT_THERE_TTL_S = 15 * 60
#: key -> provider name -> (tier rank it was asked at, monotonic time, answer)
_NOT_THERE: dict[str, dict[str, tuple[int, float, ProviderFailure]]] = {}
_NOT_THERE_LOCK = threading.Lock()


def _pass_rank(opts: DownloadOptions) -> int | None:
    tier = _required_tier(opts.quality)
    return _TIER_RANK.get(tier) if tier else None


def _carried_not_there(key: str, opts: DownloadOptions) -> dict[str, ProviderFailure]:
    """{provider name: its answer} for the providers this pass can skip."""
    rank = _pass_rank(opts)
    if rank is None:
        return {}
    now = time.monotonic()
    with _NOT_THERE_LOCK:
        known = _NOT_THERE.get(key) or {}
        return {
            name: answer
            for name, (asked_rank, at, answer) in known.items()
            if asked_rank > rank and now - at < _NOT_THERE_TTL_S
        }


def _remember_answers(
    key: str, opts: DownloadOptions, answers: dict[str, ProviderFailure]
) -> None:
    """Keeps the "not there" answers of a pass, and forgets an older one
    for a provider that answered anything else this time."""
    rank = _pass_rank(opts)
    if rank is None:
        return
    now = time.monotonic()
    with _NOT_THERE_LOCK:
        known = _NOT_THERE.setdefault(key, {})
        for name, answer in answers.items():
            error = answer.reason
            if _definitive_failure(error) and not str(error).startswith(
                "Quality below requested"
            ):
                known[name] = (rank, now, answer)
            else:
                known.pop(name, None)
        stale = [
            k
            for k, v in _NOT_THERE.items()
            if all(now - at >= _NOT_THERE_TTL_S for _, at, _ in v.values())
        ]
        for k in stale:
            _NOT_THERE.pop(k, None)


def _forget_answers(key: str) -> None:
    with _NOT_THERE_LOCK:
        _NOT_THERE.pop(key, None)


async def _download_one_pass_async(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int = 1,
    is_album: bool = False,
) -> DownloadResult:
    """One pass, with the file an earlier tier pass set aside (_HeldFile).

    Taken here, so it is accounted for however the pass ends: a held file
    the pass did not get to use (its service left out by the circuit, the
    run stopped) goes back for the next pass, and a track that ends up
    downloaded leaves nothing held behind.
    """
    key = _hold_key(metadata, output_dir)
    carried = _carried_not_there(key, opts)
    if carried:
        asked = [p for p in providers if getattr(p, "name", "") not in carried]
        skipped = len(providers) - len(asked)
        if skipped:
            logger.info(
                "[quality] %s — %s: not asking %d service(s) that already said "
                "the track is not there",
                metadata.artists,
                metadata.title,
                skipped,
            )
        providers = asked
    held = _take_held(key, opts)
    if not providers and held is None:
        return DownloadResult.fail(
            "none",
            "; ".join(f"{name}: {a.reason}" for name, a in carried.items())
            or "No provider left to ask",
            common_error_kind(carried.values()),
            carried.values(),
        )
    result: DownloadResult | None = None
    answers: dict[str, ProviderFailure] = {}
    try:
        result = await _download_one_pass_inner_async(
            metadata,
            output_dir,
            providers,
            opts,
            position,
            is_album,
            hold_key=key,
            held=held,
            answers=answers,
        )
        if result.success:
            _forget_answers(key)
        else:
            _remember_answers(key, opts, answers)
            if carried:
                earlier = [
                    a for a in carried.values() if a not in result.provider_failures
                ]
                result.provider_failures[:0] = earlier
                result.error_kind = (
                    common_error_kind(result.provider_failures)
                    if result.provider_failures
                    else result.error_kind
                )
        return result
    finally:
        if held is not None and Path(held.held_path).is_file():
            with _HELD_LOCK:
                current = _HELD.get(key)
                if current is None:
                    _HELD[key] = held
            if current is not None:
                with contextlib.suppress(OSError):
                    Path(held.held_path).unlink()
        if result is not None and result.success:
            _discard_held(key)


#: How often a track waiting on open circuits checks for a stop or a probe.
_CIRCUIT_POLL_S = 5.0


def _working_next_service(opts: DownloadOptions) -> str | None:
    """The first service DownloadService asks after this run whose circuit
    is closed, or None when there is none to hand the track to."""
    from ..core import provider_circuit

    for name in getattr(opts, "next_services", None) or []:
        if provider_circuit.is_closed(name):
            return name
    return None


async def _wait_for_a_working_provider_async(
    providers: list[BaseProvider], opts: DownloadOptions, position: int
) -> tuple[list, str | None]:
    """The providers to try now, after waiting out open circuits if need be.

    `(providers, None)` to go ahead; `([], reason)` when the track should
    fail without asking anyone: every provider was given up on, the run was
    stopped while it waited, or a service DownloadService asks after this
    run is working (opts.next_services), which is then the one to ask.
    """
    from ..core import provider_circuit

    announced = False
    while True:
        usable, wait_s, given_up = provider_circuit.select(providers)
        if usable or not providers:
            return usable, None
        if not wait_s:
            return [], (
                f"{', '.join(given_up)} not answering (failed again after "
                "every pause): skipped, try this track again later"
            )
        for event in (opts.stop_event, opts.finish_event):
            if event is not None and event.is_set():
                return [], "Stopped while waiting for a failing service"
        handed_to = _working_next_service(opts)
        if handed_to is not None:
            names = ", ".join(p.name for p in providers)
            logger.info(
                "[circuit] [#%d] %s failing: left to the next service (%s)",
                position,
                names,
                handed_to,
            )
            return [], f"{names} failing: left to {handed_to}"
        if not announced:
            announced = True
            names = ", ".join(p.name for p in providers)
            logger.info(
                "[circuit] [#%d] every service is failing (%s): waiting %d s",
                position,
                names,
                round(wait_s),
            )
            safe_tqdm_write(
                f"  ⏸  [#{position}] {names} failing: waiting {round(wait_s)}s…"
            )
        await asyncio.sleep(min(wait_s, _CIRCUIT_POLL_S))


async def _download_one_pass_inner_async(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int = 1,
    is_album: bool = False,
    *,
    hold_key: str | None = None,
    held: _HeldFile | None = None,
    answers: dict[str, ProviderFailure] | None = None,
) -> DownloadResult:
    """One full pass over the providers for a single track.

    ``answers`` (when given) is filled with each provider's last error, for
    the "not there" memory between tier passes (_remember_answers).

    Attempts the download across all providers in order, with per-track
    retry if track_max_retries > 0. Called twice for the same track only by
    download_one_async(), when a Hi-Res file turns out to be upsampled and
    is fetched again at LOSSLESS.
    """
    from ..core import provider_circuit, provider_cooldown

    stop_event = asyncio.Event()
    DownloadManager()
    providers = _strict_atmos_providers(providers, opts)
    if not providers:
        return DownloadResult.fail(
            "none",
            "No enabled provider offers Dolby Atmos (quality fallback is off)",
        )
    # A strict Hi-Res run (fallback off, or one of the tiers DownloadService
    # walks) does not download from a service that declares no Hi-Res option
    # only to throw its 16-bit file away.
    requested_tier = normalize_quality(opts.quality)
    if not opts.allow_fallback and requested_tier in _HI_RES_OPTION_IDS:
        providers = [p for p in providers if _offers_tier(p, requested_tier, opts)]
        if not providers:
            return DownloadResult.fail(
                "none",
                f"No enabled provider offers {_TIER_LABELS[requested_tier]} "
                f"({_strict_reason(opts)})",
            )
    # A file an earlier, stricter tier pass set aside goes first when this
    # pass accepts it: no service is asked for the same song again.
    if held is not None:
        providers = [cast(Any, _HeldFileProvider(held)), *providers]
    errors: dict[str, str] = {}
    #: Each provider's last answer, kept across retries for the report.
    failures: dict[str, ProviderFailure] = {}

    def add_unasked(reason: str) -> list[ProviderFailure]:
        # A provider left out (paused, failing) may well have the track.
        for p in providers:
            if p.name not in failures:
                failures[p.name] = provider_failure(
                    p.name, reason, ErrorKind.UNAVAILABLE.name
                )
        return list(failures.values())

    #: Providers that answered "not there" (see _definitive_failure).
    settled: set[str] = set()
    started_at = time.monotonic()

    def pause_after_429(error: object, provider_name: str) -> None:
        if opts.auto_rate_limit_cooldown and download_rate_limiter.is_rate_limited(
            error
        ):
            seconds = download_rate_limiter.cooldown_after_429(error)
            logger.warning(
                "[rate-limit] Pausing all download requests for %.0f seconds "
                "after %s returned HTTP 429",
                seconds,
                provider_name,
            )

    # A provider that answered "503 … try again in about N minutes" is kept
    # out of the rotation until then (see core/provider_cooldown.py).
    provider_cooldown.watch_extension_logs()

    # What was asked for, before any provider gets to write its own findings
    # onto the shared TrackMetadata. Taken once for the whole track, not once
    # per provider: a provider that *fails* still leaves its mutations behind,
    # so a per-provider snapshot records the previous provider's mistakes as
    # if they were the request. That is not hypothetical — the tidal
    # extension resolves an ISRC through Qobuz ("[tidal] ISRC from Qobuz
    # (preferred)") and writes it back before discovering it has no API to
    # download from; the karaoke ISRC it picked up for "Like Him" was then
    # the thing the next provider, qobuz, was checked against. It matched,
    # of course, and the karaoke take was accepted a second time.
    requested = metadata.model_copy(deep=True)

    transcode_target = transcode_target_path(metadata, output_dir, opts, position)
    if transcode_target and transcoded_file_exists(transcode_target):
        target_format = opts.transcode_to
        if not target_format:
            return DownloadResult.fail("none", "Missing transcode target format")
        print_track_skipped(
            metadata.title,
            f"already downloaded as {target_format.upper()}",
        )
        logger.info(
            "[transcode] ⏭ already downloaded as %s: %s — %s",
            target_format.upper(),
            metadata.artists,
            metadata.title,
        )
        skipped = DownloadResult.skipped_result(
            providers[0].name if providers else "none",
            str(transcode_target),
            fmt=cast(Any, result_format_for(target_format)),
        )
        await _write_canvas_sidecars_async(skipped, metadata, opts)
        await _write_animated_artwork_sidecar_async(skipped, metadata, opts)
        return skipped

    attempts_made = 0
    for attempt in range(opts.track_max_retries + 1):
        if stop_event.is_set():
            return DownloadResult.fail(
                "none",
                f"Download timed out after {opts.timeout_s}s",
                ErrorKind.NETWORK_ERROR,
                failures.values(),
            )

        # Paused (said when it works again) or failing over and over (see
        # core/provider_circuit.py): left out of the rotation for a while.
        # When that is every provider, the track waits for one to come back
        # instead of asking it anyway, or fails at once once it is given up.
        usable, circuit_error = await _wait_for_a_working_provider_async(
            provider_cooldown.usable_providers(providers), opts, position
        )
        if circuit_error is not None:
            safe_tqdm_write(f"  ✗  [#{position}] {circuit_error}")
            asked = add_unasked(f"Not asked: {circuit_error}")
            return DownloadResult.fail(
                "none", circuit_error, common_error_kind(asked), asked
            )
        if attempt > 0:
            # A provider that answered "not there" is not asked again: the
            # log of a track no service carries showed every provider asked
            # three times for the same "Track not available". When that is
            # every provider, the retries stop here.
            retrying = [p for p in usable if p.name not in settled]
            if not retrying:
                break
            wait = min(2**attempt, 30)
            safe_tqdm_write(
                f"\n  ↺  [#{position}] Retry {attempt}/{opts.track_max_retries} in {wait}s…",
            )
            await asyncio.sleep(wait)
            for name in list(errors):
                if name not in settled:
                    del errors[name]
            usable = retrying

        attempts_made = attempt + 1
        # Per attempt, not per track: a pause that starts on the first
        # attempt already applies to the retries.
        for idx, provider in enumerate(usable):
            if idx > 0:
                is_ext = provider.name.startswith("ext:")
                target_type = "extension" if is_ext else "provider"
                safe_tqdm_write(
                    f"[#{position}] Switching to next extension: {target_type} ({provider.name})...",
                )

            logger.info(
                "[%s] Trying: %s — %s",
                provider.name,
                metadata.artists,
                metadata.title,
            )
            transfer_activity = _TransferActivity(
                ProgressCallback(item_id=metadata.id, track_name=metadata.title),
            )
            provider.set_progress_callback(transfer_activity)
            # Per-provider, not per-track: `started_at` above covers the whole
            # track including every provider that failed before this one, and
            # attributing that to whichever provider happened to succeed last
            # would make the slowest-looking extension the one that rescued
            # the download.
            provider_started_at = time.monotonic()

            # Cooperative shutdown propagation
            if hasattr(provider, "set_stop_event_async"):
                with contextlib.suppress(Exception):
                    provider.set_stop_event_async(stop_event)

            try:
                await download_rate_limiter.wait(
                    "provider",
                    opts.provider_delay_min_s,
                    opts.provider_delay_max_s,
                    stop_event=opts.stop_event,
                )
                # The timeout applies to each provider attempt. A JS provider
                # may spend time obtaining a ticket before the audio transfer
                # starts, and that startup time must not consume another
                # provider's timeout budget. Once bytes flow it bounds stalls,
                # not total duration — see _await_with_stall_timeout.

                # Check if provider supports artist_separator parameter
                download_kwargs = {
                    # Providers stream via AsyncHttpClient.stream_to_file,
                    # which resumes by default; this lets --no-resume reach
                    # them. BaseProvider takes **kwargs, so a provider that
                    # doesn't know the option simply ignores it.
                    "resume": opts.resume,
                    "filename_format": opts.filename_format,
                    "position": position,
                    "include_track_num": opts.use_track_numbers,
                    "use_album_track_num": opts.use_album_track_numbers,
                    "first_artist_only": opts.first_artist_only,
                    "allow_fallback": opts.allow_fallback,
                    "embed_lyrics": opts.embed_lyrics,
                    "lyrics_providers": opts.lyrics_providers,
                    "apple_lyrics_word_by_word": opts.apple_lyrics_word_by_word,
                    "enrich_metadata": opts.enrich_metadata,
                    "enrich_providers": opts.enrich_providers,
                    "is_album": is_album,
                    "quality": _provider_quality(provider, opts),
                    "qobuz_token": opts.qobuz_token,
                    # Lets a provider skip work the transcode step would
                    # only undo — see provider._m4a_is_the_final_container.
                    # Ignored by providers that do not take it.
                    "transcode_to": opts.transcode_to,
                }
                override = _extension_quality_override(provider, opts)
                if override:
                    download_kwargs["extension_quality"] = override

                # Use signature inspection to check if artist_separator is supported
                try:
                    sig = inspect.signature(provider.download_track_async)
                    if "artist_separator" in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        for p in sig.parameters.values()
                    ):
                        download_kwargs["artist_separator"] = opts.artist_separator
                except Exception:
                    # If inspection fails, try to include it anyway (default behavior)
                    download_kwargs["artist_separator"] = opts.artist_separator

                download_task = provider.download_track_async(
                    metadata,
                    output_dir,
                    **download_kwargs,
                )

                operation = (
                    _await_with_stall_timeout(
                        download_task,
                        opts.timeout_s,
                        transfer_activity,
                    )
                    if opts.timeout_s
                    else download_task
                )
                result = await await_or_stop(
                    operation,
                    opts.stop_event,
                    on_stop=stop_event.set,
                )

                if (
                    normalize_quality(opts.quality) == "DOLBY_ATMOS"
                    and not result.success
                    and _is_http_502(result.error)
                ):
                    if not opts.allow_fallback:
                        # This provider has no Atmos for the track; the next
                        # one may (TIDAL down, Amazon serving E-AC-3 JOC), so
                        # the track goes on to it rather than failing here.
                        result = DownloadResult.fail(
                            provider.name,
                            "Dolby Atmos is unavailable (HTTP 502 Bad Gateway)",
                            ErrorKind.UNAVAILABLE,
                        )
                    else:
                        attempted_qualities = {
                            _quality_for_provider_tier(
                                provider,
                                opts,
                                "DOLBY_ATMOS",
                                use_extension_override=True,
                            )
                        }
                        current_tier = "DOLBY_ATMOS"
                        for fallback_tier in quality_fallback_chain(opts.quality)[1:]:
                            fallback_quality = _quality_for_provider_tier(
                                provider,
                                opts,
                                fallback_tier,
                                use_extension_override=False,
                            )
                            if fallback_quality in attempted_qualities:
                                continue
                            attempted_qualities.add(fallback_quality)
                            print_quality_fallback(
                                provider.name,
                                current_tier,
                                fallback_tier,
                            )
                            fallback_kwargs = dict(download_kwargs)
                            fallback_kwargs["quality"] = (
                                fallback_tier
                                if hasattr(provider, "select_quality")
                                else fallback_quality
                            )
                            fallback_kwargs.pop("extension_quality", None)
                            try:
                                fallback_task = provider.download_track_async(
                                    metadata,
                                    output_dir,
                                    **fallback_kwargs,
                                )
                                if opts.timeout_s:
                                    transfer_activity.last_activity = None
                                    result = await await_or_stop(
                                        _await_with_stall_timeout(
                                            fallback_task,
                                            opts.timeout_s,
                                            transfer_activity,
                                        ),
                                        opts.stop_event,
                                        on_stop=stop_event.set,
                                    )
                                else:
                                    result = await await_or_stop(
                                        fallback_task,
                                        opts.stop_event,
                                        on_stop=stop_event.set,
                                    )
                            except DownloadStopRequested:
                                stop_event.set()
                                raise
                            except asyncio.CancelledError:
                                raise
                            except TimeoutError:
                                wait_for_idle = getattr(
                                    provider,
                                    "wait_for_idle_async",
                                    None,
                                )
                                if callable(wait_for_idle):
                                    await wait_for_idle(5.0)
                                logger.warning(
                                    "[downloader] provider '%s' timed out at "
                                    "fallback quality %s for track '%s'",
                                    provider.name,
                                    fallback_tier,
                                    metadata.title,
                                )
                                result = DownloadResult.fail(
                                    provider.name,
                                    f"Provider timed out after {opts.timeout_s}s",
                                    ErrorKind.NETWORK_ERROR,
                                )
                            except Exception as exc:
                                pause_after_429(exc, provider.name)
                                logger.warning(
                                    "[%s] fallback quality %s raised: %s",
                                    provider.name,
                                    fallback_tier,
                                    exc,
                                )
                                result = DownloadResult.fail(
                                    provider.name,
                                    str(exc) or type(exc).__name__,
                                    error_kind_of(exc),
                                )
                            if result.success:
                                break
                            current_tier = fallback_tier

            except DownloadStopRequested:
                stop_event.set()
                raise
            except asyncio.CancelledError:
                # The only thing that ever raises this event. It is handed to
                # every provider above ("cooperative shutdown propagation"),
                # is checked at the top of each retry — and was never set by
                # anything, so a cancelled run (the TUI's stop key, a closed
                # window) left the provider's own blocking work running,
                # still downloading and still printing, over a UI that had
                # already torn its output sink down.
                stop_event.set()
                raise
            except TimeoutError:
                wait_for_idle = getattr(provider, "wait_for_idle_async", None)
                if callable(wait_for_idle):
                    await wait_for_idle(5.0)
                logger.warning(
                    "[downloader] provider '%s' timed out for track '%s'",
                    provider.name,
                    metadata.title,
                )
                safe_tqdm_write(
                    f"\n  ⏱  Timeout reached for '{metadata.title}' on "
                    f"{provider.name} — trying next provider.",
                )
                result = DownloadResult.fail(
                    provider.name,
                    f"Provider timed out after {opts.timeout_s}s",
                    ErrorKind.NETWORK_ERROR,
                )
            except Exception as exc:
                # A well-behaved provider never raises — it returns
                # DownloadResult.fail(...) (see BaseProvider.download_track_async
                # in core/provider.py). But an extension can override
                # download_track_async directly instead of the intended
                # _do_download_async hook, bypassing that safety net. Treat
                # any such raise the same as an ordinary provider failure —
                # log one short line and fall through to the next provider —
                # instead of letting it surface as an unhandled crash with a
                # full traceback in the middle of the progress output.
                logger.warning(
                    "[%s] raised instead of failing cleanly: %s", provider.name, exc
                )
                pause_after_429(exc, provider.name)
                result = DownloadResult.fail(
                    provider.name, str(exc) or type(exc).__name__, error_kind_of(exc)
                )

            if not result.success:
                pause_after_429(result.error or "", provider.name)

            if result.success and not result.skipped:
                result = await _reject_wrong_recording_async(
                    metadata,
                    requested,
                    result,
                    provider.name,
                )

            if result.success and not result.skipped:
                result = await _reject_quality_downgrade_async(
                    result,
                    opts,
                    provider,
                    hold_key=hold_key,
                )
                if not result.success:
                    _restore_metadata(metadata, requested)

            # The provider's time, without our own analysis of its file.
            provider_elapsed = time.monotonic() - provider_started_at

            # After the quality check, so a file refused there is not analysed.
            if result.success and not result.skipped:
                result = await _reject_clean_edit_async(
                    metadata,
                    requested,
                    result,
                    provider.name,
                    opts,
                )

            if result.success and not result.skipped:
                await _inject_provider_metadata_async(
                    provider,
                    result,
                    metadata,
                    opts,
                    is_album,
                )

            if result.success and not result.skipped:
                # Record the provider outcome the moment its download settles,
                # before transcode/move post-processing: the latency sample
                # should measure the provider, and a post-processing failure
                # further down must not erase the fact that the provider itself
                # delivered the track. (The `skipped` case is recorded below
                # with a zero duration on purpose.)
                await _record_provider_outcome(
                    provider.name,
                    True,
                    provider_elapsed,
                )
                provider_circuit.record_success(provider.name)

            if result.success:
                if result.skipped:
                    print_track_skipped(metadata.title, "already in the output folder")
                    logger.info(
                        "[%s] ⏭ %s — %s",
                        provider.name,
                        metadata.artists,
                        metadata.title,
                    )
                    # Counted as a success — the provider did resolve the
                    # track — but with no duration: nothing was transferred,
                    # and folding a near-zero sample into the latency average
                    # would make a re-run of an already-complete album look
                    # like the provider had got dramatically faster.
                    await _record_provider_outcome(provider.name, True, 0.0)
                    provider_circuit.record_success(provider.name)
                    return result
                if opts.output_path and result.file_path:
                    _, ext = os.path.splitext(result.file_path)
                    base_target, _ = os.path.splitext(opts.output_path)
                    target = base_target + ext
                    # Move delegated to the async I/O
                    await _move_file_async(result.file_path, target)
                    result = DownloadResult.ok(
                        result.provider,
                        target,
                        result.format or "flac",
                    )

                print_track_done(
                    result.provider or provider.name,
                    metadata.title,
                    result.format or "flac",
                    await _get_file_size_mb_async(result.file_path) * 1024 * 1024,
                    time.monotonic() - started_at,
                )
                logger.info(
                    "[%s] ✓ %s — %s",
                    provider.name,
                    metadata.artists,
                    metadata.title,
                )
                _schedule_hires_check(opts, result)
                # Success already recorded above, at provider-settle time.
                return result

            _restore_identity(metadata, requested)

            errors[provider.name] = result.error or "unknown error"
            failures[provider.name] = provider_failure(
                provider.name,
                errors[provider.name],
                result.error_kind,
                not _definitive_failure(result.error),
            )
            if answers is not None:
                answers[provider.name] = failures[provider.name]
            if _definitive_failure(result.error):
                settled.add(provider.name)
                # "Not there" is an answer: the provider itself works.
                provider_circuit.record_success(provider.name)
            elif not _is_tier_miss(opts, result.error):
                provider_circuit.record_failure(provider.name, errors[provider.name])
            if not _is_tier_miss(opts, result.error):
                await _record_provider_outcome(
                    provider.name,
                    False,
                    provider_elapsed,
                    errors[provider.name],
                )
            safe_tqdm_write(
                f"  ✗  [#{position}] {provider.name}  ·  {result.error}",
                file=sys.stderr,
            )
            logger.debug("[%s] ✗ %s", provider.name, result.error)

    return _all_failed(
        errors, attempts_made, add_unasked("Not asked: failing or paused")
    )


def _provider_label(name: str) -> str:
    """A provider's name as a person reads it: the extension without "ext:"."""
    return name.removeprefix("ext:")


def _all_failed(
    errors: dict[str, str],
    attempts_made: int,
    failures: Sequence[ProviderFailure] = (),
) -> DownloadResult:
    """The failure of a track no provider delivered.

    "On any service" is only true when more than one was asked: with Auto
    Fallback off, a preferred provider alone, or every other one paused, the
    one provider that was really asked is named (Mornye mobile 5.5.0).
    """
    logger.info("[downloader] providers tried: %d", len(errors))
    kind = common_error_kind(failures)
    if len(errors) == 1:
        ((name, error),) = errors.items()
        # A refused recording was found and downloaded: not "not found".
        if _definitive_failure(error) and not error.startswith("Wrong recording:"):
            return DownloadResult.fail(
                name, f"Not found on {_provider_label(name)}: {error}", kind, failures
            )
        return DownloadResult.fail(
            name,
            f"Download failed on {_provider_label(name)}: {error}",
            kind,
            failures,
        )
    attempts_str = f"{attempts_made} attempt(s)"
    summary = "; ".join(f"{k}: {v}" for k, v in errors.items())
    return DownloadResult.fail(
        "none",
        f"All providers failed after {attempts_str} — {summary}",
        kind,
        failures,
    )


async def _replace_fake_hires_async(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int,
    is_album: bool,
    snapshot: TrackMetadata,
    result: DownloadResult,
) -> DownloadResult:
    """Verifies a finished Hi-Res download and replaces it if it is fake.

    Runs the spectral check inline rather than in the background, unlike
    the report-only path: the verdict decides what happens to the file, so
    there is nothing useful to do with it after the track has been reported
    as done.

    A file that passes (or that cannot be analyzed at all) is returned
    untouched. A flagged one is set aside, the track is downloaded again at
    LOSSLESS, and only then is the flagged file deleted. If the replacement
    fails on every provider the original is put back and returned as it
    was: a heuristic is not a good enough reason to leave the user with no
    file at all.
    """
    # Guaranteed non-empty by _fake_hires_redownload_applies(), which is
    # the only caller; spelled out so the path is a plain `str` from here on.
    original_path = result.file_path or ""
    if not original_path:
        return result

    check = await _analyze_hires_async(original_path)
    if check is None:
        return result

    _report_hires_result(original_path, check)
    if not check.redownload_safe:
        # Genuine, or only a suspect: a LOSSLESS copy of a genuine master
        # filtered in mastering would cost it real bit depth. Report only.
        return result

    # The flagged file, plus whatever transcode kept beside it: every one
    # of them has to stop existing under its own name, or the replacement
    # pass finds a leftover and reports the track as already downloaded.
    to_set_aside = [original_path, *_retained_transcode_sources(original_path, opts)]

    quarantined: list[tuple[str, str]] = []
    for source in to_set_aside:
        moved = await _quarantine_file_async(source)
        if moved is None:
            # Could not free a name, so the replacement would either be
            # refused as "already downloaded" or overwrite the evidence
            # half-way. Undo what has already moved and leave everything as
            # it was; the warning has already gone out.
            for previous, origin in quarantined:
                await _restore_quarantined_file_async(previous, origin)
            return result
        quarantined.append((moved, source))

    safe_tqdm_write(
        f"  ↺  Re-downloading '{metadata.title}' at "
        f"{_FAKE_HIRES_FALLBACK_QUALITY} — the Hi-Res copy "
        f"{check.reason or 'does not measure as Hi-Res'}."
    )

    # The providers of the first pass wrote their findings onto the shared
    # TrackMetadata, including whatever led to the file being rejected.
    # The second pass gets the same brief the first one did, not the
    # first one's conclusions.
    _restore_metadata(metadata, snapshot)

    fallback_opts = replace(
        opts,
        quality=_FAKE_HIRES_FALLBACK_QUALITY,
        # One replacement attempt, never a chain: the LOSSLESS file is
        # expected to read as standard-definition, and a provider that
        # ignores the quality request would otherwise be asked again and
        # again for the same track.
        redownload_fake_hires=False,
    )

    retry = await _download_one_pass_async(
        metadata,
        output_dir,
        providers,
        fallback_opts,
        position,
        is_album,
    )

    if not retry.success or retry.skipped or not retry.file_path:
        for moved, origin in quarantined:
            await _restore_quarantined_file_async(moved, origin)
        safe_tqdm_write(
            f"  ⚠️  {_FAKE_HIRES_FALLBACK_QUALITY} re-download of "
            f"'{metadata.title}' failed ({retry.error or 'no file'}) — "
            "keeping the flagged Hi-Res file.",
            file=sys.stderr,
        )
        logger.warning(
            "[hires-check] kept flagged file '%s': %s re-download failed (%s)",
            original_path,
            _FAKE_HIRES_FALLBACK_QUALITY,
            retry.error or "no file",
        )
        return result

    for moved, _origin in quarantined:
        await _discard_quarantined_file_async(moved)
    logger.info(
        "[hires-check] replaced fake Hi-Res '%s' with %s from %s",
        original_path,
        retry.file_path,
        retry.provider,
    )
    return retry


def _installed_manifest(ext_name: str) -> dict:
    try:
        from ..extensions.manager import ExtensionManager

        ext = ExtensionManager(auto_install_downloads=False).get_installed(ext_name)
    except Exception as exc:
        logger.debug("[downloader] could not read extension %s: %s", ext_name, exc)
        return {}
    manifest = getattr(ext, "manifest", None) if ext is not None else None
    return manifest if isinstance(manifest, dict) else {}


def _own_source_extension_for(url: str) -> str | None:
    """The extension that reads a link no built-in client knows.

    Only for links outside Spotify, Apple Music and Tidal — those have
    clients of their own and merge with their extension elsewhere
    (core/metadata_fallback.get_url_with_fallback).
    """
    from ..core.metadata_fallback import fallback_extension_for, native_service_for

    if native_service_for(url) is not None:
        return None
    if url_host_matches(
        url,
        "soundcloud.com",
        "youtube.com",
        "youtu.be",
        "pandora.com",
        "pandora.app.link",
    ):
        return None
    try:
        return fallback_extension_for(url)
    except Exception as exc:
        logger.debug("[downloader] no extension for %s: %s", url, exc)
        return None


def _honour_source_extension(
    metadata: TrackMetadata,
    providers: list[BaseProvider],
    opts: DownloadOptions,
) -> tuple[list[BaseProvider], DownloadOptions]:
    """What the manifest of the extension a track came from asks of its download.

    ``skipBuiltInFallback``: the track is downloaded by that extension alone,
    never looked up on the other services — a song from the user's own
    Jellyfin library must come from that library, and when the server is
    down the right answer is a failure, not a near match from Tidal.
    ``skipMetadataEnrichment``: its tags are the source's own and are not
    "improved" from Deezer, Apple or Qobuz.
    """
    source = str((metadata.extra_info or {}).get("source_extension") or "").strip()
    if not source:
        return providers, opts
    manifest = _installed_manifest(source)
    if manifest.get("skipMetadataEnrichment") is True and opts.enrich_metadata:
        opts = replace(opts, enrich_metadata=False)
    if manifest.get("skipBuiltInFallback") is True:
        own_name = f"ext:{source}"
        own = [p for p in providers if getattr(p, "name", "") == own_name]
        if not own:
            try:
                own = list(_build_providers_for_name(own_name, opts))
            except Exception as exc:
                logger.debug("[downloader] could not build %s: %s", own_name, exc)
                own = []
        providers = own
    return providers, opts


def _low_space_reason(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int,
) -> str | None:
    """Why this track must not be downloaded for lack of space, or None.

    None too when its file seems to be there already, so that the providers
    can report it as skipped, and when a tier pass left a file to reuse.
    """
    folder = os.path.dirname(opts.output_path) if opts.output_path else output_dir
    reason = low_space_message(folder or ".")
    if reason is None or _hold_key(metadata, output_dir) in _HELD:
        return None

    any_id = "mornyeanyid"
    for provider in providers:
        if opts.output_path:
            target = Path(opts.output_path)
        else:
            platform = provider.name.lower().removeprefix("ext:")
            target = Path(output_dir) / build_filename(
                metadata,
                fmt=opts.filename_format,
                position=position,
                include_track_number=opts.use_track_numbers,
                use_album_track_number=opts.use_album_track_numbers,
                first_artist_only=opts.first_artist_only,
                platform=platform.removesuffix("-web").removesuffix("-py"),
                native_id=any_id,
            )
        # The provider's own id is not known yet: any one matches.
        stem = glob.escape(target.stem).replace(any_id, "*")
        for suffix in _PROVIDER_AUDIO_SUFFIXES:
            if any(p.stat().st_size for p in target.parent.glob(stem + suffix)):
                return None
    return reason


async def download_one_async(
    metadata: TrackMetadata,
    output_dir: str,
    providers: list[BaseProvider],
    opts: DownloadOptions,
    position: int = 1,
    is_album: bool = False,
) -> DownloadResult:
    """Downloads a single track, honouring `--redownload-fake-hires`.

    Thin wrapper over _download_one_pass_async(): without that option it is
    the pass, unchanged. With it, a Hi-Res download that the spectral check
    flags as upsampled is swapped for a LOSSLESS one before the track is
    reported as finished — so what the caller receives (and what the post
    -download hooks, the playlist writer and the run summary all see) is
    the file the user actually ends up with.
    """
    providers, opts = _honour_source_extension(metadata, providers, opts)

    low_space = await asyncio.to_thread(
        _low_space_reason, metadata, output_dir, providers, opts, position
    )
    if low_space:
        safe_tqdm_write(f"  ✗  [#{position}] {low_space}")
        logger.warning("[downloader] %s", low_space)
        return DownloadResult.fail("none", low_space, ErrorKind.FILE_IO)

    # Taken before any provider runs, so the replacement pass can be given
    # the request rather than the rejected download's version of it.
    snapshot = metadata.model_copy(deep=True)

    tiers = _quality_passes(opts)
    if tiers:
        result = await _download_by_tier_async(
            metadata,
            output_dir,
            providers,
            opts,
            position,
            is_album,
            snapshot,
            tiers,
        )
    else:
        result = await _download_one_pass_async(
            metadata,
            output_dir,
            providers,
            opts,
            position,
            is_album,
        )

    if not _fake_hires_redownload_applies(opts, result):
        return result

    return await _replace_fake_hires_async(
        metadata,
        output_dir,
        providers,
        opts,
        position,
        is_album,
        snapshot,
        result,
    )


# ---------------------------------------------------------------------------
# Post-download actions helpers (Async)
# ---------------------------------------------------------------------------


async def _send_system_notify_async(title: str, body: str) -> None:
    """Sends a system notification (core/desktop_notify.py). Never raises."""
    from ..core.desktop_notify import notify

    await notify(title, body)


async def _open_folder_async(path: str) -> None:
    """Opens the folder in the system file manager asynchronously."""
    try:
        if sys.platform == "darwin":
            await asyncio.create_subprocess_exec("open", path)
        elif sys.platform == "win32":
            await asyncio.create_subprocess_exec("explorer", os.path.normpath(path))
        else:
            await asyncio.create_subprocess_exec("xdg-open", path)
    except Exception as exc:
        logger.warning("[post-action] open_folder failed: %s", exc)


def _quote_for_shell(value: str) -> str:
    """Quotes a value being substituted into --post-command's template.

    The template itself is the operator's own shell snippet and is left
    alone, but the values interpolated into it are not: {folder} carries
    artist/album names straight from remote metadata (see
    use_artist_subfolders / use_album_subfolders), so an album literally
    titled `; rm -rf ~ #` would otherwise run as shell code inside an
    otherwise perfectly benign template.
    """
    if os.name == "nt":
        # cmd.exe doesn't understand POSIX single-quoting. Double quotes are
        # the only universal grouping there, and a value containing one can't
        # be escaped reliably across cmd.exe/PowerShell — so drop them along
        # with the other characters cmd.exe expands inside double quotes.
        return '"' + re.sub(r'[";%!^&|<>]', "", value) + '"'
    return shlex.quote(value)


# ---------------------------------------------------------------------------
# DownloadWorker
# ---------------------------------------------------------------------------


async def _close_shared_browser_sessions() -> None:
    """Tears down the persistent Monochrome browser once a batch is over.

    The Amazon provider's mono path (amz.geeked.wtf) keeps a real Chrome
    alive on purpose: the JWT it gets back is tied to that browser's TLS
    session, so closing it between tracks would cost a Turnstile solve every
    time. Between *batches* there is nothing left to keep.

    It was never being closed at all, once. The session is a module-level
    singleton in the external ``utilities`` extension rather than a provider object, so
    `DownloadWorker._close_providers()` never saw it, and the only thing that
    ever shut it down was the `atexit` hook — i.e. the process exiting. The
    CLI exits after a run and got away with it; the TUI and the desktop
    window do not, so Chrome stayed on screen after the download finished.

    Called per batch, not per worker. It lived in `DownloadWorker.run_async`,
    which runs once per *collection*: three albums in one command therefore
    tore the browser down and stood it back up twice mid-run, paying a
    Turnstile solve each time — the exact cost the shared session exists to
    avoid. The batch entry points own it now.

    Read out of `sys.modules` rather than imported: `signed_session_mono`
    pulls in pydoll, and importing it here to ask whether a browser needs
    closing would load it for every run that never went near Amazon. If the
    module was never imported, no mono browser was ever started and there is
    nothing to close.

    Bounded and suppressed because a browser that will not close is not a
    reason to fail a download that already succeeded — and
    `close_mono_browser_session()` falls back to killing by profile directory
    when the polite stop fails.
    """
    mono = sys.modules.get("mornye.extensions_plugins.signed_session_mono")
    if mono is None:
        return
    with contextlib.suppress(Exception):
        await asyncio.wait_for(mono.close_mono_browser_session(), timeout=20.0)


class LegacyDownloadWorker:
    def __init__(
        self,
        tracks: list[TrackMetadata],
        opts: DownloadOptions,
        collection_name: str = "",
        is_album: bool = False,
        is_playlist: bool = False,
        positions: list[int] | None = None,
        existing_paths: dict[str, Path] | None = None,
        post_processing: PostProcessingService | None = None,
    ) -> None:
        self._tracks = tracks
        self._opts = opts
        self._collection_name = collection_name
        self._is_album = is_album
        self._is_playlist = is_playlist
        # Track number used for the filename. By default it's the position in
        # the list; a caller that downloads only a subset (e.g. multi-playlist
        # sync that skips already-present tracks) passes original positions so
        # file names do not change between runs.
        self._positions = positions or list(range(1, len(tracks) + 1))
        self._existing_paths = existing_paths or {}
        self._post_processing = post_processing or PostProcessingService(
            _apply_post_processing_async
        )
        self._failed: list[tuple[str, str, str, str]] = []
        self._skipped: list[tuple[str, str]] = []
        self._completed: dict[str, str] = {}
        self._results: dict[str, DownloadResult] = {}
        self._providers: list[BaseProvider] = self._build_providers()
        self._base_out: str | None = None
        #: Ids of the tracks dropped by the user: not run, not failed.
        self.dropped: list[str] = []

    @property
    def completed_paths(self) -> dict[str, str]:
        """Track id → final file path, for every track available on disk.

        Includes the tracks that were skipped because they were already
        downloaded: from the caller's point of view the file is there either
        way.
        """
        return dict(self._completed)

    @property
    def results(self) -> dict[str, DownloadResult]:
        """Return the typed result for every track processed by this worker."""
        return dict(self._results)

    @property
    def output_dir(self) -> str | None:
        """The folder this run wrote into (the playlist subfolder, if any)."""
        return self._base_out

    def _build_providers(self) -> list[BaseProvider]:
        result = []
        for name in self._opts.services:
            result.extend(_build_providers_for_name(name, self._opts))
        if not result:
            raise ValueError(_no_providers_error_message(self._opts.services))
        return result

    def _close_providers(self) -> None:
        for provider in self._providers:
            close = getattr(provider, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()

    async def run_async(self) -> list[tuple[str, str, str, str]]:
        try:
            if self._opts.transcode_to:
                # It's better to fail fast than to download a whole album and
                # discover only at the end that conversion is not possible.
                await asyncio.to_thread(
                    ensure_ffmpeg_available,
                    self._opts.transcode_to,
                )

            manager = DownloadManager()
            # No reset here. The tracks were put in this queue by
            # _register_queue_async() just before the worker was built, and
            # resetting now threw them away — after which start_download(),
            # complete_download() and fail_download() all looked up ids that
            # were no longer in the queue and silently did nothing. That is
            # why every GUI download reported "0% · 0.00 MB/s" from start to
            # finish and the queue dock never moved: the numbers were real,
            # they were just being read off an empty queue. The reset now
            # happens where a batch actually begins — see
            # MornyeDownloader._register_queue_async().
            total = len(self._tracks)
            start = time.perf_counter()

            # Native async folder I/O delegation
            base_out = await self._resolve_output_dir_async()
            self._base_out = base_out

            print_run_header(
                total,
                self._opts.services,
                normalize_quality(self._opts.quality),
                base_out,
                max(1, self._opts.max_concurrent_downloads),
            )

            install_console_interception()
            ProgressManager.initialize_master_bar(total, description="Progress")
            try:
                return await self._run_downloads_async(manager, total, base_out, start)
            finally:
                await ProgressManager.clear_all()
                uninstall_console_interception()
                # Give any in-flight `--verify-hires` background checks a
                # chance to finish and print their findings before the run
                # (and possibly the whole process) exits, instead of
                # silently dropping them.
                await _await_pending_hires_checks()
        finally:
            # Providers only: the shared mono browser outlives one worker on
            # purpose, and is closed by whichever batch entry point started
            # this one (see _close_shared_browser_sessions).
            self._close_providers()

    async def _run_downloads_async(
        self,
        manager: DownloadManager,
        total: int,
        base_out: str,
        start: float,
    ) -> list[tuple[str, str, str, str]]:
        return await self._run_downloads_application_async(
            manager, total, base_out, start
        )

    async def _run_downloads_application_async(
        self,
        manager: DownloadManager,
        total: int,
        base_out: str,
        start: float,
    ) -> list[tuple[str, str, str, str]]:
        """Run the batch through the application worker boundary."""
        track_hooks = load_hooks(getattr(self._opts, "post_download_hooks", None))

        async def run_hook(result: DownloadResult, track: TrackMetadata) -> None:
            if track_hooks:
                await run_hooks(track_hooks, result, track)

        self._post_processing = PostProcessingService(
            apply_post_processing, hooks=[run_hook]
        )

        async def execute(
            track: TrackMetadata, output_dir: str, position: int
        ) -> DownloadResult:
            try:
                return await download_one_async(
                    track,
                    output_dir,
                    self._providers,
                    self._opts,
                    position,
                    self._is_album,
                )
            except Exception as exc:
                logger.exception(
                    "[worker] Unexpected exception downloading '%s'", track.title
                )
                return DownloadResult.fail(
                    "none", f"Unexpected error: {exc}", error_kind_of(exc)
                )

        async def output_directory(track: TrackMetadata) -> str:
            return await self._track_output_dir_async(base_out, track)

        async def on_start(track: TrackMetadata, index: int) -> None:
            print_track_header(
                index + 1,
                total,
                track.title,
                track.artists,
                track.album,
            )
            await manager.start_download(track.id)

        async def on_result(track: TrackMetadata, result: DownloadResult) -> None:
            if result.success and result.file_path:
                self._completed[track.id] = result.file_path
            if result.success and result.skipped:
                await manager.skip_download(track.id)
                self._skipped.append((track.id, track.title))
            elif result.success:
                await manager.complete_download(
                    track.id,
                    result.file_path or "",
                    await _get_file_size_mb_async(result.file_path or ""),
                )
            else:
                error = result.error or "unknown"
                self._failed.append((track.id, track.title, track.artists, error))
                await manager.fail_download(track.id, error)
            # Every outcome, not only failures: an extension's reported total
            # is often larger than the file it delivers, so a finished
            # track's bar never reaches 100% and would stay on screen.
            ProgressCallback.clear_item(track.id)
            ProgressManager.increment_master()

        worker = ApplicationDownloadWorker(
            self._tracks,
            max_concurrent=self._opts.max_concurrent_downloads,
            executor=execute,
            output_directory=output_directory,
            post_processing=self._post_processing,
            existing_paths=self._existing_paths,
            library_root=(
                self._opts.library_dir
                or (self._opts.output_dir if self._is_playlist else None)
            ),
            skipped_provider=self._providers[0].name,
            positions=self._positions,
            on_result=on_result,
            on_start=on_start,
        )
        report = await worker.run(self._opts)
        self._completed.update(report.completed)
        self._results.update(report.results)
        self.dropped = report.dropped
        for track_id in self.dropped:
            # Off the live list of what is waiting.
            await manager.skip_download(track_id)
            ProgressManager.increment_master()
        await BatchFinalizer(
            self._opts,
            self._completed,
            self._failed,
            self._skipped,
            total - len(self.dropped),
        ).finalize(base_out)
        self._print_summary(time.perf_counter() - start)
        return self._failed

    async def _resolve_output_dir_async(self) -> str:
        """Asynchronously resolves the output directory ensuring it exists."""

        def _do_resolve():
            if self._opts.output_path:
                out = os.path.normpath(
                    os.path.dirname(os.path.abspath(self._opts.output_path)),
                )
                os.makedirs(out, exist_ok=True)
                return out

            out = os.path.normpath(self._opts.output_dir)
            if (
                self._is_playlist
                and self._collection_name
                and getattr(self._opts, "create_playlist_subfolders", True)
            ):
                out = os.path.join(out, safe_dir_name(self._collection_name))

            os.makedirs(out, exist_ok=True)
            return out

        return await asyncio.to_thread(_do_resolve)

    async def _track_output_dir_async(self, base: str, track: TrackMetadata) -> str:
        """Asynchronously creates any subfolders based on artist or album."""

        def _do_track_dir():
            out = base
            if self._opts.use_artist_subfolders:
                out = os.path.join(out, safe_dir_name(track.first_artist))
            if self._opts.use_album_subfolders:
                out = os.path.join(
                    out,
                    album_dir_name(
                        track, getattr(self._opts, "album_folder_year", False)
                    ),
                )
            os.makedirs(out, exist_ok=True)
            return out

        return await asyncio.to_thread(_do_track_dir)

    def _print_summary(self, elapsed: float) -> None:
        total = len(self._tracks) - len(self.dropped)
        succeeded = total - len(self._failed) - len(self._skipped)
        skipped_count = len(self._skipped)
        display = [(t, a, e) for _, t, a, e in self._failed]
        print_summary(total, succeeded, skipped_count, display, elapsed)


# Public compatibility name. Batch orchestration lives in the application
# worker; this wrapper remains only for legacy imports and option wiring.
DownloadWorker = LegacyDownloadWorker


async def _match_in_libraries_async(
    dirs: list[str],
    tracks: list[TrackMetadata],
    opts: DownloadOptions,
    *,
    exclude: set[str] | None = None,
) -> dict[str, Path]:
    """Track id → file already present in one of `dirs`.

    `tracks` is the whole run, in order, so filename stems are numbered as
    the run numbers them; ids in `exclude` are not looked up. Earlier
    folders win: a track found in the first is not looked up in the next. A folder that does not exist (an unmounted share, a typo) is
    skipped with a warning rather than failing the run — the cost is a
    download that could have been avoided, never a missing one.
    """
    matches: dict[str, Path] = {}
    skip = exclude or set()
    seen: set[str] = set()
    for raw in dirs:
        if not raw:
            continue
        folder = os.path.abspath(os.path.expanduser(str(raw)))
        key = os.path.normcase(folder)
        if key in seen:
            continue
        seen.add(key)
        if not await asyncio.to_thread(os.path.isdir, folder):
            logger.warning("[library] Not a folder, skipped: %s", folder)
            continue
        wanted = {t.id for t in tracks if t.id} - skip - matches.keys()
        if not wanted:
            break
        index = await asyncio.to_thread(index_audio_files, folder)
        for position, track in enumerate(tracks, 1):
            if track.id not in wanted:
                continue
            existing = find_existing_track(
                index,
                track,
                track_stem(track, opts, position),
                opts.transcode_to,
                same_album=opts.is_album,
            )
            if existing is not None:
                matches[track.id] = existing
    return matches


# ---------------------------------------------------------------------------
# MornyeDownloader
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PlaylistFolder:
    """What the M3U writer reads off a worker, for a run that downloads nothing."""

    output_dir: str
    completed_paths: dict[str, str] = field(default_factory=dict)


class MornyeDownloader:
    def __init__(self, opts: DownloadOptions) -> None:
        self._opts = opts
        # Metadata is only needed for Spotify URLs.  Keeping it lazy prevents
        # construction from performing network work for extension URLs, tests,
        # and playlist operations that inject their own metadata source.
        self._client: SpotifyMetadataClient | None = None
        self._last_results: dict[str, DownloadResult] = {}
        #: How many tracks the runs so far left out as dropped by the user.
        self._dropped = 0

    def _metadata_client(self) -> SpotifyMetadataClient:
        if self._client is None:
            from ..core.spotify_metadata import SpotifyMetadataClient

            self._client = SpotifyMetadataClient()
        return self._client

    async def run_async(
        self,
        input_url: str | list[str],
        loop_minutes: int | None = None,
    ) -> None:
        """Starts downloading one or more URLs using the async worker pipeline."""
        urls = [input_url] if isinstance(input_url, str) else list(input_url)

        try:
            for _idx, url in enumerate(urls):
                if len(urls) > 1:
                    pass

                failed_tracks = None
                while True:
                    failed_tracks = await self._run_once_async(
                        url,
                        target_tracks=failed_tracks,
                    )
                    if not loop_minutes or loop_minutes <= 0 or not failed_tracks:
                        break
                    await asyncio.sleep(loop_minutes * 60)
        finally:
            await _close_shared_browser_sessions()

    #: How many metadata lookups run at once in run_tracks_async(). These
    #: are small JSON requests, but twenty of them fired simultaneously at
    #: the same host is how a run earns a 429 before it has downloaded
    #: anything.
    TRACK_RESOLVE_CONCURRENCY = 8
    #: Links resolved and downloaded per chunk in run_tracks_async (#302).
    TRACK_RUN_CHUNK = 100

    async def run_tracks_async(
        self,
        urls: list[str],
        loop_minutes: int | None = None,
        prefetched: dict[str, TrackMetadata] | None = None,
    ) -> None:
        """Downloads a set of *individual track* links as ONE run.

        run_async() reads a list as a list of collections: one
        _run_once_async() per URL, each with its own metadata fetch, its own
        DownloadWorker and its own summary. That is right for two playlists
        and wrong for twenty tracks picked out of one — the GUI's case, where
        a partial selection cannot be expressed as a collection URL (see
        app._download_task). Done that way, each track paid for a full
        pipeline of its own and max_concurrent_downloads meant nothing: a
        pool holding one track has nothing to run beside it.

        Here every link is resolved first, concurrently, and the tracks then
        go through a single worker: one [RUN] header, one progress bar, one
        summary, one queue for the GUI to read its stats off — and the
        semaphore finally doing what it is set to.

        Folder layout is deliberately unchanged: these tracks are downloaded
        as the individual tracks they are (is_album/is_playlist False),
        exactly as when they each had a run to themselves, so batching moves
        no files. The one visible difference is the numeric prefix under
        `use_track_numbers`: a run of one track always called it position 1,
        so a selection of twenty came out as twenty files all numbered 01;
        numbered as one batch they count 1..N in the order selected, which is
        what downloading the same tracks as a collection already did.
        """
        # The full current listing rewrites the M3U only inside a library:
        # without library_dir (playlist subfolders off) the tracks already
        # downloaded are never looked up, and the rewrite would leave the
        # playlist's M3U holding just this run's new tracks.
        current_playlist = (
            self._opts.m3u_playlist_tracks if self._opts.library_dir else None
        )
        playlist_file = (
            "rewrite"
            if current_playlist is not None
            else "append" if self._opts.library_dir else None
        )

        # Large selections go in chunks (issue #302). Every link used to be
        # resolved — composer, ISRC, release date, library match — before the
        # first download began: for 2,389 queued tracks that was 5–10 minutes
        # with nothing downloading and nothing said. Each chunk now starts
        # downloading as soon as its own tracks are resolved. Positions keep
        # counting across chunks, so use_track_numbers still numbers 1..N.
        chunk = max(1, int(self.TRACK_RUN_CHUNK))
        results: dict[str, DownloadResult] = {}
        failed: list[TrackMetadata] = []
        resolved_any = False
        position = 0
        seen_ids: set[str] = set()
        if self._opts.leave_out is not None:
            known = prefetched or {}
            asked, urls = urls, []
            for url in asked:
                track = known.get(url)
                if self._opts.leave_out(track.id if track else "", url):
                    self._dropped += 1
                else:
                    urls.append(url)
            if not urls:
                return
        try:
            for start in range(0, len(urls), chunk):
                tracks = [
                    t
                    for t in await self._resolve_track_list_async(
                        urls[start : start + chunk], prefetched
                    )
                    if t.id not in seen_ids
                ]
                seen_ids.update(t.id for t in tracks)
                if not tracks:
                    continue
                resolved_any = True
                pending = await self._resolve_isrc_bulk_async(tracks)
                existing_paths = await self._library_matches_async(pending)
                # Read again per chunk: the previous chunk's downloads are
                # in the library now, and the rewritten M3U must list them.
                playlist_existing_paths = (
                    await self._library_matches_async(current_playlist)
                    if current_playlist is not None
                    else None
                )
                positions = list(range(position + 1, position + len(pending) + 1))
                position += len(pending)
                failed += await self._run_worker_async(
                    pending,
                    "",
                    {},
                    False,
                    False,
                    existing_paths=existing_paths,
                    playlist_file=playlist_file,
                    playlist_tracks=current_playlist,
                    playlist_existing_paths=playlist_existing_paths,
                    positions=positions,
                )
                results.update(self._last_results)
                self._last_results = dict(results)
            if not resolved_any:
                logger.warning(
                    "[downloader] No track could be resolved from %d link(s)",
                    len(urls),
                )
                return
            while loop_minutes and loop_minutes > 0 and failed:
                await asyncio.sleep(loop_minutes * 60)
                failed = await self._run_worker_async(
                    failed,
                    "",
                    {},
                    False,
                    False,
                    existing_paths=await self._library_matches_async(failed),
                    playlist_file=playlist_file,
                    playlist_tracks=current_playlist,
                    playlist_existing_paths=(
                        await self._library_matches_async(current_playlist)
                        if current_playlist is not None
                        else None
                    ),
                )
                results.update(self._last_results)
                self._last_results = dict(results)
        finally:
            await _close_shared_browser_sessions()

    async def _library_matches_async(
        self, tracks: list[TrackMetadata]
    ) -> dict[str, Path]:
        """Tracks already in `opts.library_dir` or a scanned library, by id.

        `library_dir` is only set when `output_dir` is one playlist's folder
        inside a bigger library: followed playlist tracks are looked up across
        every playlist folder, so one that another playlist already has is
        linked from the M3U instead of downloaded twice (issue #267).
        `library_scan_dirs` are the user's other music folders (issue #272).
        """
        dirs = [self._opts.library_dir] if self._opts.library_dir else []
        dirs += list(self._opts.library_scan_dirs or [])
        return await _match_in_libraries_async(dirs, tracks, self._opts)

    async def _resolve_track_list_async(
        self,
        urls: list[str],
        prefetched: dict[str, TrackMetadata] | None = None,
    ) -> list[TrackMetadata]:
        """Metadata for every link in `urls`, in the order they were given.

        A link that cannot be resolved is logged and dropped rather than
        failing the batch: with one run per track a bad link cost that track
        only, and moving to a single run must not turn it into something that
        costs the other nineteen.

        A link in `prefetched` is taken as already resolved. The GUI fetched
        the whole list to show it, and looking each selected track up again
        cost a full metadata request apiece — the ISRC and release date it
        lacks are filled in by _resolve_isrc_bulk_async() either way.
        """
        semaphore = asyncio.Semaphore(self.TRACK_RESOLVE_CONCURRENCY)
        known = prefetched or {}

        # No recent-links entry for any of these tracks. They are a selection
        # out of a list whose own link the GUI recorded when it opened it,
        # and an entry per track (kept once so the list would look as it did
        # when every track had a run of its own) buried that link under one
        # line for every song downloaded from it.
        async def _resolve(url: str) -> list[TrackMetadata]:
            track = known.get(url)
            if track is not None:
                return [await self._with_composer_async(track, semaphore)]
            async with semaphore:
                try:
                    _name, tracks, _info = await self._resolve_metadata_async(url)
                except MornyeError as exc:
                    # A song the catalogue no longer has is one song skipped,
                    # not a failed batch: a warning, the rest carry on.
                    log = (
                        logger.warning if exc.kind in NOT_FOUND_KINDS else logger.error
                    )
                    log("[downloader] %s: %s", url, exc)
                    return []
                if not tracks:
                    logger.warning("[downloader] No track found at %s", url)
                    return []
                return tracks

        resolved = await asyncio.gather(*(_resolve(url) for url in urls))

        # The same track can arrive twice — a link selected in the list and
        # the same one already in the queue — and downloading it twice in
        # one pool means two workers writing the same file.
        seen: set[str] = set()
        ordered: list[TrackMetadata] = []
        for group in resolved:
            for track in group:
                if track.id in seen:
                    continue
                seen.add(track.id)
                ordered.append(track)
        return ordered

    # ------------------------------------------------------------------
    # Multi-playlist sync
    # ------------------------------------------------------------------

    async def run_playlists_async(
        self,
        urls: list[str],
        m3u_format: str = "m3u8",
    ) -> None:
        """Downloads several playlists into one folder, one M3U file each.

        A track shared by two playlists is downloaded once, tracks already in
        the output directory are never fetched again, and each playlist gets an
        M3U file rewritten only when its content changed — so running this
        again after a playlist gained a track only downloads that track.
        """
        opts = self._playlist_opts()
        output_dir = Path(opts.output_dir)
        await asyncio.to_thread(output_dir.mkdir, parents=True, exist_ok=True)
        index = await asyncio.to_thread(index_audio_files, output_dir)

        sources = await self._resolve_playlists_async(urls, index=index)
        if not sources:
            logger.warning("[playlists] No playlist could be resolved")
            return

        plan = build_plan(sources, m3u_format=m3u_format)
        plan = mark_existing(plan, index, opts)
        print_sync_plan(len(plan.tracks), len(plan.present), len(plan.pending))

        located: dict[str, Path] = {
            planned.key: planned.existing_path
            for planned in plan.present
            if planned.existing_path is not None
        }
        located.update(await self._download_pending_async(plan, opts))
        await self._write_playlist_files_async(plan, located, output_dir, m3u_format)

    # ------------------------------------------------------------------
    # CSV input
    # ------------------------------------------------------------------

    async def run_csv_async(
        self,
        csv_path: str,
        *,
        document: Any = None,
        resolution: Any = None,
        m3u_format: str = "m3u8",
        min_score: float = 0.62,
        resolve_concurrency: int = 4,
        name: str = "",
    ) -> dict:
        """Downloads every track a CSV file lists.

        A CSV is a playlist that happens to live on disk, so it is run
        through exactly the same machinery `--playlist` uses: one flat
        destination folder, a track listed twice fetched once, anything
        already in the folder never fetched again, and an M3U written
        alongside in file order. What is different is only the front of the
        pipeline — `core/csv_source.py` turns rows into links first, matching
        the ones that carry only text against the catalogue and reporting
        (never guessing at) the ones that don't match well enough.

        `document`/`resolution` let a caller that already has the parsed rows
        — the GUI, which is handed the file's *text* rather than a path, or a
        CLI dry run that has just resolved them — skip the work again.
        Returns a summary of the run for `--json` and for the GUI.
        """
        from ..core import csv_source

        if resolution is None:
            if document is None:
                document = await asyncio.to_thread(csv_source.read_rows, csv_path)
            resolution = await csv_source.resolve_rows(
                document.rows,
                document=document,
                min_score=min_score,
                concurrency=resolve_concurrency,
            )

        document = resolution.document
        summary: dict = {
            "file": document.path or csv_path,
            "rows": len(document.rows),
            "resolved": len(resolution.resolved),
            "unresolved": [entry.to_dict() for entry in resolution.unresolved],
            "tracks": 0,
            "already_present": 0,
            "downloaded": 0,
        }

        urls = resolution.urls
        print_csv_resolved(
            summary["file"],
            len(document.rows),
            len(resolution.resolved),
            len(resolution.unresolved),
        )
        if not urls:
            logger.warning("[csv] No row could be resolved to a link")
            return summary

        opts = self._playlist_opts()
        output_dir = Path(opts.output_dir)
        await asyncio.to_thread(output_dir.mkdir, parents=True, exist_ok=True)
        index = await asyncio.to_thread(index_audio_files, output_dir)

        tracks = await self._resolve_csv_tracks_async(urls, resolve_concurrency)
        if not tracks:
            logger.warning("[csv] No track could be fetched for the resolved links")
            return summary

        # Same reasoning as the playlist path: the ISRC is what dedups two
        # rows naming one recording, and resolving it for a track already on
        # disk is a request spent on a file nobody is going to download.
        pending_isrc = [
            track
            for position, track in enumerate(tracks, 1)
            if find_existing_track(
                index,
                track,
                track_stem(track, opts, position),
                opts.transcode_to,
            )
            is None
        ]
        resolved_isrc = await self._resolve_isrc_bulk_async(pending_isrc)
        resolved_by_id = {track.id: track for track in resolved_isrc}
        tracks = [resolved_by_id.get(track.id, track) for track in tracks]

        source = PlaylistSource(
            url=summary["file"],
            name=name or Path(summary["file"]).stem or "CSV",
            tracks=tuple(tracks),
        )
        plan = build_plan([source], m3u_format=m3u_format)
        plan = mark_existing(plan, index, opts)
        print_sync_plan(len(plan.tracks), len(plan.present), len(plan.pending))

        located: dict[str, Path] = {
            planned.key: planned.existing_path
            for planned in plan.present
            if planned.existing_path is not None
        }
        downloaded = await self._download_pending_async(plan, opts)
        located.update(downloaded)
        await self._write_playlist_files_async(plan, located, output_dir, m3u_format)

        summary.update(
            {
                "tracks": len(plan.tracks),
                "already_present": len(plan.present),
                "downloaded": len(downloaded),
            }
        )
        return summary

    async def _resolve_csv_tracks_async(
        self,
        urls: list[str],
        concurrency: int,
    ) -> list[TrackMetadata]:
        """Metadata for every link a CSV resolved to, in file order.

        Concurrent, unlike the playlist path: a CSV is typically hundreds of
        *track* links rather than a handful of playlist links, and fetching
        those one after another is the difference between a minute and half
        an hour. A link that fails is logged and dropped — one bad row does
        not cancel the rest of the file.
        """
        # Built once, up front, and only when something here actually needs
        # it: several coroutines racing to lazily create it would each open
        # their own Spotify session, and a CSV of links to other services
        # needs none at all.
        if any(
            url_host_matches(url, "open.spotify.com", "play.spotify.com")
            for url in urls
        ):
            with contextlib.suppress(Exception):
                self._metadata_client()
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def _fetch(url: str) -> list[TrackMetadata]:
            async with semaphore:
                try:
                    _name, tracks, _info = await self._resolve_metadata_async(url)
                    return tracks or []
                except MornyeError as exc:
                    logger.error("[csv] %s: %s", url, exc)
                except Exception as exc:
                    logger.error("[csv] %s: %s", url, exc)
                return []

        results = await asyncio.gather(*(_fetch(url) for url in urls))
        return [track for group in results for track in group]

    def _playlist_opts(self) -> DownloadOptions:
        """Options adjusted for a flat, multi-playlist run."""
        opts = self._opts
        if opts.output_path:
            logger.warning(
                "[playlists] --output-path ignored: every track is saved in the "
                "output directory with standard renaming.",
            )
            opts = replace(opts, output_path=None)

        uses_position = (
            isinstance(opts.filename_format, str)
            and "{position}" in opts.filename_format
        )
        if opts.use_track_numbers or uses_position:
            logger.warning(
                "[playlists] track numbers depend on the merged playlist order: "
                "filenames will change whenever a playlist does, and already "
                "downloaded tracks are then fetched again under the new name.",
            )
        return opts

    async def _resolve_playlists_async(
        self,
        urls: list[str],
        *,
        index: AudioIndex | None = None,
    ) -> list[PlaylistSource]:
        """Fetches every playlist, keeping the run alive when one fails."""
        sources: list[PlaylistSource] = []
        for url in urls:
            try:
                collection_name, tracks, info = await self._resolve_metadata_async(url)
            except MornyeError as exc:
                # An unreachable playlist shouldn't skip the others.
                logger.error("[playlists] %s: %s", url, exc)
                continue

            if not tracks:
                logger.warning("[playlists] No track found: %s", url)
                continue

            name = collection_name or "Playlist"
            # Before ISRC resolution: that can take a long time, and knowing
            # which playlist is being processed is useful right there.
            print_playlist_resolved(name, len(tracks), url)

            # SoundCloud and Pandora don't expose ISRC: bulk resolution
            # would just be wasted time (same as in _run_once_async).
            lowered = url.lower()
            if not any(
                host in lowered
                for host in ("soundcloud.com", "pandora.com", "pandora.app.link")
            ):
                if index is None:
                    tracks = await self._resolve_isrc_bulk_async(tracks)
                else:
                    playlist_opts = self._playlist_opts()
                    pending_isrc = [
                        track
                        for position, track in enumerate(tracks, 1)
                        if find_existing_track(
                            index,
                            track,
                            track_stem(track, playlist_opts, position),
                            playlist_opts.transcode_to,
                        )
                        is None
                    ]
                    resolved = await self._resolve_isrc_bulk_async(pending_isrc)
                    resolved_by_id = {track.id: track for track in resolved}
                    tracks = [resolved_by_id.get(track.id, track) for track in tracks]

            await self._record_history_async(url, collection_name, tracks, info)
            sources.append(
                PlaylistSource(url=url, name=name, tracks=tuple(tracks)),
            )
        return sources

    async def _download_pending_async(
        self,
        plan: SyncPlan,
        opts: DownloadOptions,
    ) -> dict[str, Path]:
        """Downloads the tracks not already on disk. Returns key → file path."""
        pending = plan.pending
        if not pending:
            logger.info("[playlists] Every track is already in the output directory")
            return {}

        tracks = await self._register_queue_async([p.track for p in pending])
        worker = DownloadWorker(
            tracks=tracks,
            opts=opts,
            # Single folder: no playlist subdirectory.
            collection_name="",
            is_album=False,
            is_playlist=False,
            positions=[p.position for p in pending],
        )
        try:
            await worker.run_async()
        finally:
            # The single batch of the --playlist and --csv paths, both of
            # which reach the worker only through here.
            await _close_shared_browser_sessions()

        completed = worker.completed_paths
        return {
            planned.key: Path(completed[track.id])
            for planned, track in zip(pending, tracks, strict=False)
            if track.id in completed
        }

    async def _write_playlist_files_async(
        self,
        plan: SyncPlan,
        located: dict[str, Path],
        output_dir: Path,
        m3u_format: str,
    ) -> None:
        """Refreshes one M3U file per playlist, skipping the unchanged ones."""
        planned_by_key = plan.track_by_key()
        rows: list[tuple[str, str, int, int]] = []

        for playlist in plan.playlists:
            entries = [
                entry_for(planned_by_key[key].track, located[key])
                for key in playlist.keys
                if key in located
            ]
            missing = len(playlist.keys) - len(entries)

            if m3u_format == "none":
                rows.append(
                    (playlist.source.name, "no playlist file", len(entries), missing)
                )
                continue

            target = output_dir / playlist.file_name
            content = render_m3u(entries, target)
            existed = await asyncio.to_thread(target.is_file)
            changed = await write_if_changed_async(target, content)

            if changed:
                status = "updated" if existed else "created"
            else:
                status = "unchanged"
            rows.append((playlist.file_name, status, len(entries), missing))

        print_playlist_summary(rows, len(plan.tracks), len(plan.present))

    async def _record_history_async(
        self,
        url: str,
        collection_name: str,
        tracks: list[TrackMetadata],
        info: dict,
    ) -> None:
        """Adds the resolved URL to the recent-links history. Never fatal."""
        try:
            from ..core.session_memory import add_url_to_history_async

            url_type = info.get("type", "")
            if url_type == "artist_discography":
                url_type = "artist"
            # The collection's own picture: an artist's photo, a playlist's
            # cover. The first track's cover only stands in for a track or an
            # album, where it is the same picture; for an artist it was the
            # cover of whichever song came first, which then replaced the
            # right one the fetch had stored.
            cover_url = str(info.get("cover") or "")
            if not cover_url and url_type in ("track", "album") and tracks:
                cover_url = tracks[0].cover_url or ""
            artist = tracks[0].artists if tracks and url_type == "track" else ""
            await add_url_to_history_async(
                url,
                label=collection_name,
                cover=cover_url,
                track_count=len(tracks),
                url_type=url_type,
                artist=artist,
                # The account the batch runs for, "" outside multi-user.
                owner=batch_owner() or "",
            )
        except Exception as exc:
            logger.debug("[downloader] Failed operation: %s", exc)

    async def _resolve_metadata_async(
        self,
        url: str,
    ) -> tuple[str, list[TrackMetadata], dict]:
        await download_rate_limiter.wait(
            "metadata",
            self._opts.metadata_delay_min_s,
            self._opts.metadata_delay_max_s,
            stop_event=self._opts.stop_event,
        )
        try:
            return await await_or_stop(
                self._resolve_metadata_impl_async(url),
                self._opts.stop_event,
            )
        except Exception as exc:
            if (
                self._opts.auto_rate_limit_cooldown
                and download_rate_limiter.is_rate_limited(exc)
            ):
                seconds = download_rate_limiter.cooldown_after_429(exc)
                logger.warning(
                    "[rate-limit] Pausing all download requests for %.0f seconds "
                    "after a metadata 429",
                    seconds,
                )
            raise

    async def _resolve_metadata_impl_async(
        self,
        url: str,
    ) -> tuple[str, list[TrackMetadata], dict]:
        from ..core.apple_music_metadata import (
            is_apple_music_url,
            parse_apple_music_url,
        )
        from ..core.tidal_metadata import is_tidal_url, parse_tidal_url

        is_tidal = is_tidal_url(url)
        is_apple = is_apple_music_url(url)
        is_soundcloud = url_host_matches(url, "soundcloud.com")
        is_youtube = url_host_matches(url, "youtube.com", "youtu.be")
        is_pandora = url_host_matches(url, "pandora.com", "pandora.app.link")

        from ..core.extension_metadata import (
            ExtensionMetadataClient,
            parse_catalogue_url,
        )

        catalogue = parse_catalogue_url(url)
        own_source = None if catalogue else _own_source_extension_for(url)
        own_meta: dict = {}
        #: What get_url returned after (name, tracks): the collection's own
        #: picture first. Kept for the recent-links history (see
        #: _record_history_async), which used the first track's cover.
        collection_cover: list = []

        try:
            client: Any
            if own_source:
                from ..core.metadata_fallback import ExtensionUrlClient

                # A link to a source no built-in client reads — a Jellyfin
                # server's `…/web/#/details?id=…` — that an installed
                # extension's urlHandler claims. Asking the Spotify client
                # first, as the last branch does, could only fail.
                (
                    collection_name,
                    tracks,
                    *own_rest,
                ) = await ExtensionUrlClient(
                    own_source, own_source
                ).get_url_async(url)
                if len(own_rest) > 1 and isinstance(own_rest[1], dict):
                    own_meta = own_rest[1]
                collection_cover = list(own_rest)
            elif catalogue:
                client = ExtensionMetadataClient.for_url(url)
                (
                    collection_name,
                    tracks,
                    *collection_cover,
                ) = await client.get_url_async(
                    url, include_featuring=self._opts.include_featuring
                )
            elif is_tidal:
                from ..core.metadata_fallback import get_url_with_fallback
                from ..core.tidal_metadata import TidalMetadataClient

                # Built-in client and the tidal-web extension, merged into
                # the most complete answer (core/metadata_merge.py).
                (
                    collection_name,
                    tracks,
                    *collection_cover,
                ) = await get_url_with_fallback(
                    url,
                    TidalMetadataClient,
                    include_featuring=self._opts.include_featuring,
                )
            elif is_apple:
                from ..core.apple_music_metadata import AppleMusicMetadataClient
                from ..core.metadata_fallback import get_url_with_fallback

                (
                    collection_name,
                    tracks,
                    *collection_cover,
                ) = await get_url_with_fallback(
                    url,
                    AppleMusicMetadataClient,
                    include_featuring=self._opts.include_featuring,
                )
            elif is_soundcloud:
                sc_providers = _build_providers_for_name("soundcloud", self._opts)
                if not sc_providers:
                    raise MornyeError(
                        ErrorKind.UNAVAILABLE, "SoundCloud provider not installed"
                    )
                response = await _call_metadata_get_url(sc_providers[0], url)
                collection_name, tracks, *collection_cover = (
                    _adapt_js_metadata_response(response)
                )
            elif is_youtube:
                yt_providers = _build_providers_for_name("youtube", self._opts)
                if not yt_providers:
                    raise MornyeError(
                        ErrorKind.UNAVAILABLE, "YouTube provider not installed"
                    )
                response = await _call_metadata_get_url(yt_providers[0], url)
                collection_name, tracks, *collection_cover = (
                    _adapt_js_metadata_response(response)
                )
            elif is_pandora:
                pd_providers = _build_providers_for_name("pandora", self._opts)
                if not pd_providers:
                    raise MornyeError(
                        ErrorKind.UNAVAILABLE, "Pandora provider not installed"
                    )
                response = await _call_metadata_get_url(pd_providers[0], url)
                collection_name, tracks, *collection_cover = (
                    _adapt_js_metadata_response(response)
                )
            else:
                from ..core.metadata_fallback import get_url_with_fallback

                (
                    collection_name,
                    tracks,
                    *collection_cover,
                ) = await get_url_with_fallback(
                    url,
                    self._metadata_client,
                    include_featuring=self._opts.include_featuring,
                )
        except MornyeError:
            raise
        except Exception as exc:
            raise MornyeError(
                ErrorKind.NETWORK_ERROR, f"Metadata fetch failed: {exc}", cause=exc
            ) from exc

        if not tracks:
            return collection_name, [], {}

        if own_source:
            info = {"type": str(own_meta.get("link_type") or "track"), "id": url}
        elif catalogue:
            info = {"type": catalogue.kind, "id": catalogue.item_id}
        elif is_tidal:
            info = parse_tidal_url(url)
        elif is_apple:
            info = parse_apple_music_url(url)
        elif is_soundcloud:
            from urllib.parse import urlparse as _urlparse

            _parts = [p for p in _urlparse(url).path.strip("/").split("/") if p]
            if len(_parts) >= 2 and _parts[1] == "sets":
                stype = "playlist"
            elif len(_parts) == 1:
                stype = "artist"
            else:
                stype = "track"
            info = {"type": stype, "id": url}
        elif is_youtube:
            stype = "track"
            if "list=" in url or "/playlist" in url:
                stype = "playlist"
            elif "/browse/" in url or "/channel/" in url:
                stype = "artist_discography"
            info = {"type": stype, "id": url}
        elif is_pandora:
            from urllib.parse import urlparse as _urlparse

            _parts = [p for p in _urlparse(url).path.strip("/").split("/") if p]
            stype = "track"
            if "playlist" in _parts:
                stype = "playlist"
            elif "album" in _parts:
                stype = "album"
            info = {"type": stype, "id": url}
        else:
            from ..core.spotify_metadata import parse_spotify_url

            info = parse_spotify_url(url)

        if not info:
            raise MornyeError(
                ErrorKind.INVALID_URL, f"Unsupported or invalid URL: {url}"
            )

        cover = collection_cover[0] if collection_cover else ""
        if isinstance(cover, str) and cover.strip():
            info = {**info, "cover": cover.strip()}
        return collection_name, tracks, info

    async def _resolve_isrc_bulk_async(
        self,
        tracks: list[TrackMetadata],
    ) -> list[TrackMetadata]:
        missing = [t for t in tracks if not t.isrc]

        from ..extensions.catalog import canonical_service_name

        only_youtube = (
            len(self._opts.services) == 1
            and canonical_service_name(self._opts.services[0]) == "youtube"
        )

        if only_youtube:
            return tracks

        # Only the ISRC lookup waits on something being missing. The release
        # date and disc number below are owed to every track, including one
        # that arrived with its ISRC already.
        if missing:
            try:
                resolver = IsrcHelper(AsyncHttpClient("isrc"))

                async def _resolve_one(i: int, track: TrackMetadata):
                    if track.isrc:
                        return i, track
                    resolved = await resolver.get_isrc_async(track.id)

                    if resolved:
                        return i, track.model_copy(update={"isrc": resolved})
                    return i, track

                tasks = [_resolve_one(i, t) for i, t in enumerate(tracks) if not t.isrc]
                results = await asyncio.gather(*tasks)

                for i, updated in results:
                    tracks[i] = updated

            except Exception as exc:
                logger.warning("[isrc] bulk resolution async failed: %s", exc)

        # A playlist's tracks arrive with no release date — the playlist query
        # does not carry one. It used to be filled in with a full
        # get_track_async() per track: a GraphQL query, a composer lookup and
        # the ISRC all over again, several requests a song for one date that
        # every track of an album shares. It is read from the album's native
        # metadata instead: one request per distinct album, and usually none
        # at all, because the ISRC lookup above goes through
        # get_native_track_metadata(), which fetches and caches the album.
        # Album native metadata fetched in this call, shared by the release-date
        # and disc-number steps so no album is asked for twice.
        albums: dict[str, dict] = {}
        try:
            missing_dates = [
                (idx, t)
                for idx, t in enumerate(tracks)
                if not t.release_date
                and "open.spotify.com/track/" in (t.external_url or "")
            ]
            if missing_dates:
                for i, date in await self._release_dates_async(missing_dates, albums):
                    tracks[i] = tracks[i].model_copy(update={"release_date": date})
        except Exception:
            # Non-fatal — keep original tracks if hydration fails
            pass

        # The disc number is missing from a playlist's track data too (it
        # reads 1 for every track). When the ISRC lookup above went to the
        # network it left each track's native metadata in memory, which
        # carries it; otherwise — an ISRC from the on-disk cache, or one the
        # track already had — the album's native metadata answers for every
        # track on it. The composer is read from the track cache as well when
        # present, but Spotify rarely puts credits in that response;
        # hand-picked tracks get theirs from _with_composer_async().
        try:
            tracks = self._fill_from_native_cache(tracks)
            tracks = await self._discs_from_album_async(tracks, albums)
        except Exception:
            pass

        return tracks

    @staticmethod
    def _fill_from_native_cache(tracks: list[TrackMetadata]) -> list[TrackMetadata]:
        """Disc number (and composer, if any) from cached native metadata."""
        from ..core.spotfetch import peek_native_track_metadata

        filled = []
        for track in tracks:
            update: dict[str, Any] = {}
            if "open.spotify.com/track/" in (track.external_url or "") and (
                not track.composer or track.disc_number <= 1
            ):
                native = peek_native_track_metadata(track.id) or {}
                if not track.composer and native.get("composer"):
                    update["composer"] = native["composer"]
                disc = int(native.get("disc_number") or 0)
                if disc > 1 and track.disc_number <= 1:
                    update["disc_number"] = disc
            filled.append(track.model_copy(update=update) if update else track)
        return filled

    async def _with_composer_async(
        self,
        track: TrackMetadata,
        semaphore: asyncio.Semaphore,
    ) -> TrackMetadata:
        """A hand-picked track with its composer filled in.

        The one field a track's own lookup brought that nothing cached has:
        Spotify's native metadata carries no credits, only the credits query
        does. One request, instead of the several a full lookup made.
        """
        if track.composer or "open.spotify.com/track/" not in (
            track.external_url or ""
        ):
            return track
        async with semaphore:
            try:
                web_client = self._metadata_client().web_client
                composer = await asyncio.to_thread(
                    web_client.get_track_composer, track.id
                )
            except Exception as exc:
                logger.debug("[metadata] no composer for %s: %s", track.id, exc)
                return track
        return track.model_copy(update={"composer": composer}) if composer else track

    async def _release_dates_async(
        self,
        missing: list[tuple[int, TrackMetadata]],
        albums: dict[str, dict] | None = None,
    ) -> list[tuple[int, str]]:
        """(index, release date) for the tracks in `missing` that have one.

        Per album where the track says which album it is on, per track (from
        the same native metadata, cached by the ISRC lookup) where it does
        not. `albums` receives the album metadata fetched, for the
        disc-number step to reuse.
        """
        albums = {} if albums is None else albums
        web_client = self._metadata_client().web_client
        semaphore = asyncio.Semaphore(10)

        async def _date(fetch, key: str) -> str:
            async with semaphore:
                try:
                    metadata = await asyncio.to_thread(fetch, key)
                except Exception as exc:
                    logger.debug("[metadata] no release date for %s: %s", key, exc)
                    return ""
            return (metadata or {}).get("release_date", "") or ""

        await self._album_metadata_async(
            {t.album_id for _, t in missing if t.album_id}, albums
        )
        album_dates = {
            album_id: (metadata or {}).get("release_date", "") or ""
            for album_id, metadata in albums.items()
        }

        without_album = [(i, t) for i, t in missing if not t.album_id]
        track_dates = await asyncio.gather(
            *(
                _date(web_client.get_native_track_metadata, t.id)
                for _, t in without_album
            )
        )
        by_track = {i: d for (i, _), d in zip(without_album, track_dates, strict=False)}

        found = []
        for i, track in missing:
            date = album_dates.get(track.album_id, "") if track.album_id else ""
            date = date or by_track.get(i, "")
            if date:
                found.append((i, date))
        return found

    async def _album_metadata_async(
        self,
        album_ids: set[str],
        albums: dict[str, dict],
    ) -> None:
        """Fetches into `albums` the native metadata of each album not in it.

        A failed fetch is stored as {} so it is not asked for again in the
        same call. Across calls spotfetch's own cache does the same job.
        """
        wanted = sorted(a for a in album_ids if a and a not in albums)
        if not wanted:
            return
        web_client = self._metadata_client().web_client
        semaphore = asyncio.Semaphore(10)

        async def _one(album_id: str) -> dict:
            async with semaphore:
                try:
                    metadata = await asyncio.to_thread(
                        web_client.get_native_album_metadata, album_id
                    )
                except Exception as exc:
                    logger.debug("[metadata] no album metadata %s: %s", album_id, exc)
                    return {}
            return metadata if isinstance(metadata, dict) else {}

        for album_id, metadata in zip(
            wanted, await asyncio.gather(*(_one(a) for a in wanted)), strict=False
        ):
            albums[album_id] = metadata

    async def _discs_from_album_async(
        self,
        tracks: list[TrackMetadata],
        albums: dict[str, dict],
    ) -> list[TrackMetadata]:
        """Disc numbers the track cache could not give, from album metadata.

        Only for Spotify tracks still at disc 1 with nothing cached for them:
        one album request each at most, and none for an album the date step
        has already fetched.
        """
        from ..core.spotfetch import peek_native_track_metadata

        need = [
            (i, track)
            for i, track in enumerate(tracks)
            if track.disc_number <= 1
            and track.album_id
            and "open.spotify.com/track/" in (track.external_url or "")
            and not (peek_native_track_metadata(track.id) or {}).get("disc_number")
        ]
        if not need:
            return tracks
        await self._album_metadata_async({t.album_id for _, t in need}, albums)

        filled = list(tracks)
        for i, track in need:
            discs = (albums.get(track.album_id) or {}).get("track_discs") or {}
            disc = int(discs.get(track.id) or 0)
            if disc > 1:
                filled[i] = track.model_copy(update={"disc_number": disc})
        return filled

    async def _register_queue_async(
        self,
        tracks: list[TrackMetadata],
    ) -> list[TrackMetadata]:
        """Adds the tracks to the download queue, giving an id to those without.

        Returns the tracks with their final ids: everything downstream (progress
        updates, per-track results) is keyed on them.

        This is where a batch begins, so this is where the previous batch's
        queue is cleared — doing it later, inside the worker, wiped the very
        rows this method had just added.
        """
        manager = DownloadManager()
        await manager.reset()
        updated_tracks = []
        for i, t in enumerate(tracks):
            track_item_id = t.id or t.external_url or f"queue-{i}-{uuid.uuid4().hex}"
            track_spotify_id = t.id or t.external_url or track_item_id
            await manager.add_to_queue(
                track_item_id,
                t.title,
                t.artists,
                t.album,
                track_spotify_id,
                getattr(t, "cover_url", "") or "",
            )
            if not t.id:
                t = t.model_copy(update={"id": track_item_id})
            updated_tracks.append(t)
        return updated_tracks

    async def _run_worker_async(
        self,
        tracks: list[TrackMetadata],
        collection_name: str,
        info: dict,
        is_album: bool,
        is_playlist: bool,
        opts: DownloadOptions | None = None,
        existing_paths: dict[str, Path] | None = None,
        playlist_file: str | None = None,
        playlist_tracks: list[TrackMetadata] | None = None,
        playlist_existing_paths: dict[str, Path] | None = None,
        positions: list[int] | None = None,
    ) -> list[TrackMetadata]:
        """Runs one worker over `tracks`.

        `playlist_file` is "rewrite" for a whole playlist or a followed
        playlist refresh (using its full current listing), and "append" for
        loose tracks that belong to a playlist folder.
        """
        effective = opts if opts is not None else self._opts
        updated_tracks = await self._register_queue_async(tracks)

        worker = DownloadWorker(
            tracks=updated_tracks,
            opts=effective,
            collection_name=collection_name,
            is_album=is_album,
            is_playlist=is_playlist,
            existing_paths=existing_paths,
            positions=positions,
        )

        failed_tuples = await worker.run_async()
        self._last_results = worker.results
        dropped = getattr(worker, "dropped", [])
        self._dropped += len(dropped)
        # A dropped song already on disk stays in the playlist file.
        ids = set(dropped)
        on_disk = {i: p for i, p in (existing_paths or {}).items() if i in ids}
        if on_disk:
            playlist_existing_paths = {**on_disk, **(playlist_existing_paths or {})}
        if playlist_file is not None:
            await self._write_run_playlist_file_async(
                effective,
                playlist_file,
                collection_name,
                updated_tracks,
                worker,
                playlist_tracks=playlist_tracks,
                existing_paths=playlist_existing_paths,
            )
        failed_ids = {f[0] for f in failed_tuples}
        return [t for t in updated_tracks if t.id in failed_ids]

    @staticmethod
    async def _write_run_playlist_file_async(
        opts: DownloadOptions,
        mode: str,
        collection_name: str,
        tracks: list[TrackMetadata],
        worker: LegacyDownloadWorker,
        *,
        playlist_tracks: list[TrackMetadata] | None = None,
        existing_paths: dict[str, Path] | None = None,
    ) -> tuple[Path, int] | None:
        """Writes the M3U for a playlist run. Never fails the download.

        Paths are relative to the playlist file, so a track that is already
        in another playlist's folder is listed as ``../Other/Track.flac``
        rather than downloaded again (issue #267). Returns the file and how
        many tracks it lists, or None when nothing was written.
        """
        fmt = (opts.m3u_format or "").lower()
        base_out = worker.output_dir
        if fmt not in M3U_FORMATS or opts.output_path or not base_out:
            return None
        from .download_worker import _inside, bring_into_library

        completed: dict[str, str] = {}
        owned = opts.m3u_owned_paths
        if owned is not None:
            existing_paths = dict(existing_paths or {})
            for track_id, known in owned.items():
                on_disk = bool(known) and await asyncio.to_thread(Path(known).is_file)
                if on_disk:
                    existing_paths[track_id] = Path(known)
        for track_id, path in (existing_paths or {}).items():
            # A listed track found in one of the user's other music folders
            # is placed beside the playlist first, as the worker does for
            # this run's tracks: a ../../elsewhere path is one a media server
            # scanning only the library cannot follow (issue #277).
            if opts.library_dir and not await asyncio.to_thread(
                _inside, Path(path), Path(opts.library_dir)
            ):
                path = await asyncio.to_thread(bring_into_library, Path(path), base_out)
            completed[track_id] = str(path)
        completed.update(worker.completed_paths)
        entries = [
            entry_for(track, Path(completed[track.id]))
            for track in (playlist_tracks if playlist_tracks is not None else tracks)
            if completed.get(track.id)
        ]
        name = collection_name.strip() or Path(base_out).name
        safe_name = re.sub(r'[<>:"/\\|?*]', "_", name).strip() or "playlist"
        target = Path(base_out) / f"{safe_name}.{fmt}"
        try:
            if owned is not None and mode == "rewrite":
                listed = 0
                exists = await asyncio.to_thread(target.is_file)
                if exists:
                    old = await asyncio.to_thread(target.read_text, encoding="utf-8")
                    listed = sum(
                        1
                        for line in old.splitlines()
                        if line.strip() and not line.startswith("#")
                    )
                unresolved = sum(1 for track_id in owned if track_id not in completed)
                if unresolved or len(entries) < listed:
                    logger.warning(
                        "[m3u] %s is not rewritten: %d of the playlist's songs "
                        "were not found and it lists %d, this run has %d.",
                        target.name,
                        unresolved,
                        listed,
                        len(entries),
                    )
                    if not exists:
                        return None
                    mode = "append"
            # Every song dropped: the file there is not emptied.
            if not entries and (mode != "rewrite" or getattr(worker, "dropped", None)):
                return None
            if mode == "append":
                existing = ""
                if await asyncio.to_thread(target.is_file):
                    existing = await asyncio.to_thread(
                        target.read_text, encoding="utf-8"
                    )
                content = append_m3u(existing, entries, target)
            else:
                content = render_m3u(entries, target)
            if await write_if_changed_async(target, content):
                logger.info("[m3u] Wrote %d track(s) to %s", len(entries), target)
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("[m3u] Could not write %s: %s", target, exc)
            return None
        return target, len(entries)

    @classmethod
    async def write_playlist_m3u_async(
        cls,
        opts: DownloadOptions,
        collection_name: str,
        tracks: list[TrackMetadata],
    ) -> tuple[Path | None, int]:
        """Writes a playlist's M3U from the files already on disk.

        Downloads nothing: a deleted or never-written M3U is rebuilt from the
        tracks found in `opts.output_dir` (the whole library, every playlist
        folder included) and in `opts.library_scan_dirs`, in the playlist's
        own order and exactly where a download of the playlist would have put
        it — ``<library>/<Playlist>/<Playlist>.m3u8``, with a track another
        playlist holds listed as ``../Other/Track.flac``. Returns the file
        (None when no track was found, so no empty playlist is left behind)
        and how many tracks it lists.
        """
        base = Path(opts.output_dir)
        folder = (
            base / safe_dir_name(collection_name)
            if collection_name.strip() and opts.create_playlist_subfolders
            else base
        )
        found = await _match_in_libraries_async(
            [str(base), *(opts.library_scan_dirs or [])], tracks, opts
        )
        if not found:
            return None, 0
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        written = await cls._write_run_playlist_file_async(
            # library_dir: a track found outside the library is brought
            # beside the playlist, as a download run does (issue #277).
            replace(opts, library_dir=str(base), output_path=None),
            "rewrite",
            collection_name,
            tracks,
            _PlaylistFolder(str(folder)),  # type: ignore[arg-type]
            existing_paths=found,
        )
        return written if written is not None else (None, 0)

    async def _run_once_async(
        self,
        url: str,
        target_tracks=None,
    ) -> list[TrackMetadata]:
        if target_tracks is not None:
            tracks = target_tracks
            collection_name = "Retry Failed Tracks"
            is_album = self._opts.is_album
            is_playlist = len(tracks) > 1
            return await self._run_worker_async(
                tracks,
                collection_name,
                {},
                is_album,
                is_playlist,
            )

        try:
            collection_name, tracks, info = await self._resolve_metadata_async(url)
        except MornyeError as exc:
            logger.exception("Metadata fetch failed: %s", exc)
            return []

        if not tracks:
            return []

        is_album = info.get("type") == "album"
        is_playlist = info.get("type") == "playlist"
        is_discography = info.get("type") in ("artist", "artist_discography")

        effective_opts = self._opts
        if self._opts.is_album != is_album:
            effective_opts = replace(self._opts, is_album=is_album)

        if (is_album or is_playlist or is_discography) and self._opts.output_path:
            logger.warning(
                "[downloader] --output-path ignored for %s: "
                "files will be saved with standard renaming.",
                info.get("type"),
            )
            effective_opts = replace(effective_opts, output_path=None)

        is_soundcloud = url_host_matches(url, "soundcloud.com")
        is_pandora = url_host_matches(url, "pandora.com", "pandora.app.link")

        existing_paths: dict[str, Path] = {}
        if not is_soundcloud and not is_pandora:
            if is_playlist:
                output_dir = Path(effective_opts.output_dir)
                await asyncio.to_thread(
                    output_dir.mkdir,
                    parents=True,
                    exist_ok=True,
                )
                index = await asyncio.to_thread(index_audio_files, output_dir)
                for position, track in enumerate(tracks, 1):
                    existing = find_existing_track(
                        index,
                        track,
                        track_stem(track, effective_opts, position),
                        effective_opts.transcode_to,
                    )
                    if existing is not None:
                        existing_paths[track.id] = existing
                pending_isrc = [
                    track
                    for position, track in enumerate(tracks, 1)
                    if find_existing_track(
                        index,
                        track,
                        track_stem(track, effective_opts, position),
                        effective_opts.transcode_to,
                    )
                    is None
                ]
                resolved = await self._resolve_isrc_bulk_async(pending_isrc)
                resolved_by_id = {track.id: track for track in resolved}
                tracks = [resolved_by_id.get(track.id, track) for track in tracks]
                # Then the user's other music folders (issue #272), for the
                # tracks the output folder does not already have — after the
                # ISRC lookup, since a file named some other way is most
                # reliably recognised by the ISRC in its tags.
                existing_paths.update(
                    await _match_in_libraries_async(
                        list(effective_opts.library_scan_dirs or []),
                        tracks,
                        effective_opts,
                        exclude=set(existing_paths),
                    )
                )
            else:
                tracks = await self._resolve_isrc_bulk_async(tracks)

        await self._record_history_async(url, collection_name, tracks, info)

        return await self._run_worker_async(
            tracks,
            collection_name,
            info,
            is_album,
            is_playlist,
            opts=effective_opts,
            existing_paths=existing_paths,
            playlist_file="rewrite" if is_playlist else None,
        )

    @staticmethod
    def _format_seconds(seconds: float) -> str:
        s = round(seconds)
        parts = []
        for unit, div in [("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]:
            val, s = divmod(s, div)
            if val:
                parts.append(f"{val}{unit}")
        return " ".join(parts) or "0s"
