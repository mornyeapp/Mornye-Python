#!/usr/bin/env python3
"""CLI entry point for mornye.

=== Async migration ===
The entire entry point now runs on a single shared event loop instead of
delegating to `Mornye(...)` (a sync wrapper that opens its own
asyncio.run() internally). It uses `MornyeDownloader` directly, which is
already 100% async-native, and that is why `check_for_updates_async` and the
guided modes can now be awaited in the same loop instead of opening a new
one each time.

=== Guided mode ===
`--tui` is it. `--interactive` still parses and still warns, but it opens the
same screen: the old wizard is gone. A terminal that cannot host the TUI
should use the command line, which is better suited to that anyway — there is
deliberately no second wizard to fall back to.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
import threading
import time
import warnings
from collections.abc import Awaitable, Callable

from .check_update import check_for_updates_async
from .client import _CleanConsoleFormatter
from .core.library_notify import LIBRARY_TOKEN_ENV, LIBRARY_USER_ENV
from .core.library_notify import SUPPORTED as LIBRARY_SUPPORTED
from .core.animated_artwork import (
    artwork_api_url,
    animated_artworks_enabled_by_default,
)
from .core.notifiers import EVENTS as NOTIFY_EVENTS
from .core.notifiers import KINDS as NOTIFY_KINDS
from .core.notifiers import NOTIFY_TOKEN_ENV, NOTIFY_URL_ENV
from .core.notifiers import resolve_chat_id as resolve_notify_chat_id
from .core.notifiers import resolve_kind as resolve_notify_kind
from .core.notifiers import resolve_on as resolve_notify_on
from .core.output_sink import sink_active
from .core.playlist_sync import library_scan_dirs_from
from .core.report import RunReport
from .core.transcode import LOSSLESS_FORMATS, SUPPORTED_FORMATS
from .downloader import DownloadOptions
from .application import DownloadService, LegacyDownloadAdapter
from .core.config import DownloadRequest, MornyeConfig
from .core.web_users import ROLES as WEB_USER_ROLES
from .extensions.trust import TRUST_TIERS

# Test and embedding compatibility hook. Normal CLI construction goes through
# LegacyDownloadAdapter; hosts may still inject the historical factory.
MornyeDownloader: Any | None = None


#: Lyrics providers built in (core/lyrics.py). An installed extension of type
#: lyrics_provider is named ext:<name> (core/extension_lyrics.py).
_BUILTIN_LYRICS_PROVIDERS = (
    "spotify",
    "apple",
    "lyricsplus",
    "lrcred",
    "genius",
    "qq",
    "kugou",
    "lrclib",
    "binilyrics",
    "unison",
    "jiosaavn",
)
#: Names once accepted that no source answers to: scripts and saved profiles
#: still hold them, so they are warned about rather than refused.
_RETIRED_LYRICS_PROVIDERS = ("deezer", "netease", "youtube", "musixmatch", "amazon")
_DEFAULT_LYRICS_PROVIDERS = ("apple", "binilyrics", "lrclib")


def _lyrics_provider_arg(value: str) -> str:
    value = str(value).strip()
    if value in _BUILTIN_LYRICS_PROVIDERS + _RETIRED_LYRICS_PROVIDERS:
        return value
    for prefix in ("ext:", "flacora:"):
        if value.startswith(prefix) and len(value) > len(prefix):
            return value
    raise argparse.ArgumentTypeError(
        f"invalid choice: {value!r} (choose from "
        f"{', '.join(_BUILTIN_LYRICS_PROVIDERS)}, ext:<extension name> "
        "or flacora:<Flacora extension id>)"
    )


def _drop_retired_lyrics_providers(providers: list[str]) -> list[str]:
    """`providers` without the retired names, with a warning naming them;
    the defaults when nothing else was given."""
    retired = [p for p in providers if p in _RETIRED_LYRICS_PROVIDERS]
    if not retired:
        return providers
    print(
        f"Warning: ignoring lyrics provider(s) that no longer exist: "
        f"{', '.join(retired)}",
        file=sys.stderr,
    )
    kept = [p for p in providers if p not in retired]
    return kept or list(_DEFAULT_LYRICS_PROVIDERS)


def _enrich_provider_arg(value: str) -> str:
    value = str(value).strip()
    if value in ("deezer", "apple"):
        return value
    if value.startswith("flacora:") and len(value) > len("flacora:"):
        return value
    raise argparse.ArgumentTypeError(
        f"invalid choice: {value!r} (choose from deezer, apple, "
        "or flacora:<Flacora metadata extension id>)"
    )


def _legacy_adapter(options: DownloadOptions) -> LegacyDownloadAdapter:
    if MornyeDownloader is not None:
        return LegacyDownloadAdapter(MornyeDownloader(options), options=options)
    return LegacyDownloadAdapter.from_options(options)


def _match_score(value: str) -> float:
    """A --csv-min-score argparse type: a real number in 0…1.

    `type=float` alone accepts "-1", "5" and "nan". None of them mean
    anything as a threshold, and each fails in its own quiet way: a negative
    or a NaN makes every comparison against it behave as though no floor
    were set, so an export of messy titles downloads a wrong match under the
    right filename — which is precisely what the flag exists to prevent.
    """
    try:
        score = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
    # NaN fails both comparisons below, so it is rejected by the same test.
    if not 0.0 <= score <= 1.0:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a match score: expected a number from 0.0 "
            "(accept anything) to 1.0 (accept only an exact match)"
        )
    return score


def _early_urls_from_argv(flag: str) -> list[str]:
    """Best-effort scan of raw sys.argv for repeated `flag URL` occurrences.

    Runs before the full `argparse` parse (and before the early
    `ExtensionManager` bootstrap in `amain()`) so that any registry/directory
    passed on this invocation is persisted in time to affect the same run's
    automatic extension install, not just future ones. Mirrors the ad-hoc
    `--host`/`--port` mini-scan already used for `--web` below.

    Handles both space-separated (`flag URL`) and equals-sign (`flag=URL`)
    forms, mirroring argparse behavior. Shared by `--registries` and
    `--registry-directories`, which persist the same way.
    """
    urls: list[str] = []
    argv = sys.argv[1:]
    for i, token in enumerate(argv):
        if token == flag and i + 1 < len(argv):
            urls.append(argv[i + 1])
        elif token.startswith(f"{flag}="):
            urls.append(token.split("=", 1)[1])
    return urls


def _argv_has(*flags: str) -> bool:
    """True if any of `flags` is present in argv, bare or in `flag=value` form.

    The subcommand dispatch below routes on raw membership checks; without
    this, a flag that takes a value (`--upgrade-library=/music`) would slip
    past its own handler and fall through to the ordinary download path.
    argparse itself accepts either form, so only the routing check needs it.
    """
    return any(
        arg == flag or arg.startswith(f"{flag}=")
        for arg in sys.argv[1:]
        for flag in flags
    )


def build_cli_download_service(downloader: Any) -> DownloadService:
    """Build the CLI service while keeping the legacy downloader behind the
    application execution boundary.

    This is the CLI’s compatibility bridge: the public entry point still uses
    the same legacy engine, but all work runs through the app-layer service and
    the explicit legacy adapter contract.
    """
    return DownloadService(
        downloader=downloader,
        provider_executor=LegacyDownloadAdapter(downloader),
    )


def _is_help_invocation(argv: list[str] | None = None) -> bool:
    """Whether this run only wants the usage text and will then exit.

    argparse handles -h/--help itself, further down amain(), and everything
    before that point is startup work: an update check and the extension
    registry bootstrap, both of which reach the network. So `mornye
    --help` waited on three HTTP attempts per configured registry before
    printing a static string — and with a registry unreachable it appeared
    to hang outright, which is the first thing anyone installing this hits.

    Only -h/--help: there is no --version flag, and a subcommand that looks
    informational but is not would be worse to guess at than to leave alone.
    """
    args = sys.argv[1:] if argv is None else argv
    return any(arg in ("-h", "--help") for arg in args)


def _early_registries_from_argv() -> list[str]:
    return _early_urls_from_argv("--registries")


def _early_registry_directories_from_argv() -> list[str]:
    return _early_urls_from_argv("--registry-directories")


def _early_min_trust_from_argv() -> str | None:
    """Reads --min-trust-tier before argparse runs.

    The extension bootstrap happens near the top of amain(), well before the
    full parser is built — and the whole point of a trust floor is that it
    applies to that bootstrap, which is the code path that installs and then
    executes third-party code. Reading it late would enforce it everywhere
    except where it matters most.
    """
    # Last occurrence wins, because that is what argparse does with a
    # repeated option: stopping at the first one would bootstrap under
    # `--min-trust-tier unverified --min-trust-tier signed` with no floor at
    # all, while the parse further down reported "signed" — the bootstrap
    # being exactly the step that installs and runs the extension. An
    # unknown tier needs no check here: ExtensionManager rejects it (see
    # extensions/trust.py normalise_min_trust), the bootstrap is skipped,
    # and argparse's own `choices` reports it.
    argv = sys.argv[1:]
    found: str | None = None
    for i, token in enumerate(argv):
        if token == "--min-trust-tier" and i + 1 < len(argv):
            found = argv[i + 1]
        elif token.startswith("--min-trust-tier="):
            found = token.split("=", 1)[1]
    return found


def _register_cli_registries(urls: list[str]) -> None:
    """Persists `--registries` URLs via `extensions.registry_config`, so they
    are merged into `registry_config.effective_urls()` the same way
    `MORNYE_REGISTRIES`, `.env`-file, or GUI/Interactive-added ones are.
    """
    if not urls:
        return
    from .extensions import registry_config

    for url in urls:
        try:
            registry_config.add_registry(url)
        except Exception as e:
            print(f"Unable to add registry '{url}': {e}", file=sys.stderr)


def _register_cli_registry_directories(urls: list[str]) -> None:
    """Persists `--registry-directories` URLs the same way
    `_register_cli_registries` does for `--registries` — see
    extensions/directories.py.
    """
    if not urls:
        return
    from .extensions import directories

    for url in urls:
        try:
            directories.add_directory(url)
        except Exception as e:
            print(f"Unable to add registry directory '{url}': {e}", file=sys.stderr)


def _print_welcome_banner() -> None:
    """Print Mornye branding and project/community links once on startup.

    Suppressed entirely under --json: it goes to stdout, which in that mode
    carries the report document and nothing else. `mornye ... --json | jq`
    would otherwise be fed branding before the JSON. Console output from
    core/console._write already goes to stderr; this was the one thing that
    didn't.

    Shown for every launch mode (CLI, --tui, --gui, --web) since it
    runs as the very first thing in amain(), before any mode-specific setup.
    Colors and links are skipped for non-tty output (piped/redirected) or when
    NO_COLOR is set, matching the convention used elsewhere.
    """
    if "--json" in sys.argv:
        return

    no_color = not sys.stdout.isatty() or os.environ.get("NO_COLOR")

    def c(code: str, text: str) -> str:
        return text if no_color else f"\033[{code}m{text}\033[0m"

    def format_link(url: str) -> str:
        # Makes the URL clickable via OSC 8 and styles it underlined cyan (4;36)
        styled_url = url if no_color else f"\033[4;36m{url}\033[0m"
        return url if no_color else f"\033]8;;{url}\033\\{styled_url}\033]8;;\033\\"

    try:
        version = importlib.metadata.version("mornye")
    except importlib.metadata.PackageNotFoundError:
        version = "dev"

    print(c("38;2;128;201;197", "Mornye-Python"))

    # Crea un "Badge" con sfondo ciano (46), testo nero (30) e grassetto (1)
    version_badge = c("1;30;46", f" v{version} ")

    print()
    print(f"  {c('1;90', '▪')} {c('1;37', 'Version')}   {version_badge}")
    print(f"  {c('1;90', '▪')} {c('1;37', 'Author')}    {c('1;93', 'Mornye')}")
    print(
        f"  {c('1;90', '▪')} {c('1;37', 'GitHub')}    {format_link('https://github.com/mornyeapp/Mornye-Python')}"
    )
    print(
        f"  {c('1;90', '▪')} {c('1;37', 'Support')}   {format_link('https://ko-fi.com/bartolomeorusso9')}"
    )
    print()


def load_config() -> dict:
    config_path = "config.json"
    if os.path.exists(config_path):
        try:
            with open(config_path, encoding="utf-8") as f:
                raw = json.load(f)
            from .core.profiles import ProfileConfig

            return ProfileConfig.model_validate(raw).model_dump(exclude_none=True)
        except json.JSONDecodeError:
            pass
        except Exception:
            pass
    return {}


async def _load_profile_into_defaults(profile_name: str) -> dict:
    """Return profile data dict, or empty dict on failure."""
    try:
        from .core.profiles import get_profile_async

        data = await get_profile_async(profile_name)
        if data:
            return data
    except Exception:
        pass
    return {}


_LOG_LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _coerce_log_level(value: str | int) -> int:
    """Turns a level name, alias or number into a logging constant.

    Accepts what a profile stores (an int) as readily as what a user types
    (`debug`, `WARN`), so the same value survives a save/load round trip.
    """
    if isinstance(value, int):
        return value

    name = str(value).strip().upper()
    if not name:
        msg = "log level cannot be empty"
        raise argparse.ArgumentTypeError(msg)
    if name.isdigit():
        return int(name)

    name = {
        "WARN": "WARNING",
        "ERR": "ERROR",
        "CRIT": "CRITICAL",
        "FATAL": "CRITICAL",
    }.get(name, name)
    resolved = logging.getLevelName(name)
    if not isinstance(resolved, int):
        msg = f"invalid log level {value!r}; choose from {', '.join(_LOG_LEVEL_NAMES)}"
        raise argparse.ArgumentTypeError(msg)
    return resolved


#: Chatty libraries whose own INFO records say nothing about what Mornye
#: is doing — httpx alone emits a line per request. They are pinned to
#: WARNING so the default level can be INFO and stay readable; --verbose
#: lifts the pin, because a network problem is exactly when their frames
#: are worth reading.
_NOISY_LIBRARY_LOGGERS = (
    "httpx",
    "httpx2",
    "httpcore",
    "httpcore2",
    "hpack",
    "urllib3",
    "asyncio",
)

#: Loggers that copy httpx's per-request line ("HTTP Request: GET … 200 OK")
#: themselves. The utilities extension's signed session logs one at INFO for
#: every gateway call: a single Qobuz lookup printed 38 of them. Only those
#: lines are dropped, the rest of what these loggers say is kept.
_REQUEST_TRACE_LOGGERS = ("mornye.core.signed_session_mobile",)


class _RequestTraceFilter(logging.Filter):
    """Drops "HTTP Request:" lines below WARNING, as the httpx pin does."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or not str(record.msg).startswith(
            "HTTP Request:"
        )


_REQUEST_TRACE_FILTER = _RequestTraceFilter()


def _quiet_noisy_libraries(level: int) -> None:
    """Pins third-party loggers to WARNING unless we are debugging."""
    debugging = level <= logging.DEBUG
    pinned = logging.NOTSET if debugging else logging.WARNING
    for name in _NOISY_LIBRARY_LOGGERS:
        logging.getLogger(name).setLevel(pinned)
    for name in _REQUEST_TRACE_LOGGERS:
        logger = logging.getLogger(name)
        if debugging:
            logger.removeFilter(_REQUEST_TRACE_FILTER)
        elif _REQUEST_TRACE_FILTER not in logger.filters:
            logger.addFilter(_REQUEST_TRACE_FILTER)


def _resolve_log_level(
    verbose: bool,
    explicit: str | int | None = None,
    profile_default: str | int | None = None,
) -> int:
    """Report what the run is doing, and no more.

    Precedence: --log-level, then --verbose (a shorthand for DEBUG), then
    whatever a profile stored, then the default. A profile value ranks
    *below* --verbose on purpose: it is a saved preference, and a flag typed
    for this one run has to be able to win over it.

    The default is INFO, not ERROR: the milestones of a download — which
    provider was tried, the ticket, the audio fetch, the transcode — are all
    logged at info, and at ERROR a run that hung showed nothing at all until
    it gave up. The libraries that would flood that level are pinned
    separately, see _quiet_noisy_libraries().
    """
    if explicit is not None:
        return _coerce_log_level(explicit)
    if verbose:
        return logging.DEBUG
    if profile_default is not None:
        return _coerce_log_level(profile_default)
    return logging.INFO


def parse_args(profile_defaults: dict | None = None) -> argparse.Namespace:
    pd = profile_defaults or {}

    parser = argparse.ArgumentParser(
        prog="mornye",
        description="Download tracks in true FLAC/MP3 via Deezer, Tidal, Qobuz, SoundCloud, YouTube, Pandora and more.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "url",
        nargs="?",
        help="Spotify, Tidal, Apple Music, SoundCloud, YouTube or Pandora URL",
    )
    parser.add_argument(
        "output_dir",
        nargs="?",
        default=pd.get("output_dir"),
        help="Destination directory",
    )

    # ── Multi-playlist ──────────────────────────────────────────────────────
    playlists_grp = parser.add_argument_group("Multi-Playlist")
    playlists_grp.add_argument(
        "--playlist",
        "-p",
        action="append",
        dest="playlists",
        metavar="URL",
        help="Playlist to sync; repeat the flag for each one "
        "(mornye -p URL1 -p URL2 DEST). Every track lands in a single "
        "destination folder: tracks shared by several playlists are downloaded "
        "once, tracks already in the folder are never downloaded again, and "
        "each playlist gets an M3U file listing its own tracks in order.",
    )
    playlists_grp.add_argument(
        "--m3u",
        choices=["m3u8", "m3u", "none"],
        default=pd.get("m3u_format", "m3u8"),
        dest="m3u_format",
        help="Playlist file written for each --playlist, in the destination "
        "folder with paths relative to it (default: m3u8). It is rewritten "
        "only when its content changed. 'none' disables it.",
    )

    # ── CSV input ───────────────────────────────────────────────────────────
    csv_grp = parser.add_argument_group("CSV")
    csv_grp.add_argument(
        "--csv",
        dest="csv_path",
        default=None,
        metavar="FILE",
        help="Download every track listed in a CSV file "
        "(mornye --csv tracks.csv DEST). Rows carrying a link (a Spotify "
        "URL, a spotify:track: URI, or any other supported service URL) are "
        "used as they are; rows carrying only a title/artist — or only an "
        "ISRC — are matched against the catalogue. Exports from Exportify, "
        "Soundiiz, TuneMyMusic and a plain one-link-per-line file are all "
        "understood without configuration: the delimiter is detected and the "
        "columns are matched by name. An M3U/M3U8 playlist works too: links "
        "are kept, local files are identified by their tags, and other "
        "entries by their #EXTINF line or file name. The whole file is treated as one "
        "playlist (see --playlist): duplicated rows are downloaded once, "
        "tracks already in DEST are skipped, and an M3U named after the file "
        "is written next to them (--m3u none disables it).",
    )
    csv_grp.add_argument(
        "--csv-dry-run",
        dest="csv_dry_run",
        action="store_true",
        help="Resolve the CSV and print what would be downloaded — which row "
        "matched what, and with what confidence — without downloading "
        "anything. Worth doing once on an unfamiliar export.",
    )
    csv_grp.add_argument(
        "--csv-min-score",
        dest="csv_min_score",
        type=_match_score,
        default=None,
        metavar="0..1",
        help="How close a catalogue match has to be before a text-only row "
        "is downloaded (default: 0.62). Raise it if a file is producing "
        "wrong matches, lower it for an export with messy titles — a wrong "
        "match is a file with the right name and the wrong music in it, so "
        "unmatched rows are reported rather than guessed at.",
    )
    csv_grp.add_argument(
        "--csv-unresolved",
        dest="csv_unresolved",
        default=None,
        metavar="FILE",
        help="Write the rows that could not be matched to this CSV, in a "
        "shape you can correct (fix the title, paste a link) and feed "
        "straight back to --csv.",
    )
    csv_grp.add_argument(
        "--csv-concurrency",
        dest="csv_concurrency",
        type=int,
        default=4,
        metavar="N",
        help="How many rows are looked up at a time while resolving the file "
        "(default: 4). Unrelated to --max-concurrent, which governs the "
        "downloads themselves.",
    )
    csv_grp.add_argument(
        "--csv-delimiter",
        dest="csv_delimiter",
        default=None,
        metavar="CHAR",
        help="Column separator, when the automatic detection gets it wrong "
        r"(e.g. --csv-delimiter ';'). Use $'\t' for tab-separated files.",
    )

    def _service_type(value: str) -> str:
        from .extensions.catalog import known_service

        if known_service(value):
            return value
        msg = f"invalid service: '{value}'. Use ext:<name> or a supported compatibility alias."
        raise argparse.ArgumentTypeError(
            msg,
        )

    parser.add_argument(
        "--service",
        "-s",
        type=_service_type,
        nargs="+",
        default=pd.get("services", ["ext:tidal-web"]),
        metavar="SERVICE",
        help="Extension providers in priority order (default: ext:tidal-web). "
        "Use ext:<name>; historical service aliases remain supported.",
    )
    parser.add_argument(
        "--filename-format",
        "-f",
        default=pd.get("filename_format", "{title} - {artist}"),
        dest="filename_format",
        help="Filename template with placeholders",
    )
    parser.add_argument(
        "--output-path",
        "-o",
        default=pd.get("output_path", None),
        dest="output_path",
        metavar="FILE",
        help="Exact output file path for single track downloads",
    )
    parser.add_argument(
        "--network-destination",
        "--smb-destination",
        default=pd.get("network_destination", pd.get("smb_destination", None)),
        metavar="ID",
        help="Send completed files to a saved SMB, WebDAV or HTTP(S) upload destination. The password is "
        "prompted securely and is never accepted as a command-line argument.",
        dest="smb_destination",
    )
    parser.add_argument(
        "--quality",
        "-q",
        default=pd.get("quality", "LOSSLESS"),
        help="Quality: HI_RES_LOSSLESS (best available) or LOSSLESS. "
        "DOLBY_ATMOS is also accepted: services whose extension offers an "
        "Atmos quality use it, the others fall back to HI_RES_LOSSLESS. "
        "Each extension maps the tier onto its own quality options "
        "(see --ext-quality). Default: LOSSLESS",
    )
    # A pair rather than a lone --no-fallback: a profile can set
    # allow_fallback=False, and without --fallback there would be no way to
    # turn it back on for a single run.
    parser.add_argument(
        "--fallback",
        action="store_true",
        dest="allow_fallback",
        default=pd.get("allow_fallback", True),
        help="Let a provider serve a lower tier when the requested --quality "
        "is unavailable for a track; a Dolby Atmos HTTP 502 also tries "
        "HI_RES_LOSSLESS, then LOSSLESS (default: enabled).",
    )
    parser.add_argument(
        "--no-fallback",
        action="store_false",
        dest="allow_fallback",
        help="Never accept a lower tier than --quality: a provider that "
        "serves less (e.g. 16-bit for a Hi-Res request) has its file "
        "discarded and the next provider is tried at the same quality; the "
        "track fails only when none has it. With DOLBY_ATMOS only providers "
        "whose extension offers Atmos (e.g. Tidal, Amazon) are tried, and a "
        "stereo file is rejected.",
    )
    parser.add_argument(
        "--use-track-numbers",
        action="store_true",
        dest="use_track_numbers",
        default=pd.get("use_track_numbers", False),
    )
    parser.add_argument(
        "--use-album-track-numbers",
        action="store_true",
        dest="use_album_track_numbers",
        default=pd.get("use_album_track_numbers", False),
    )
    parser.add_argument(
        "--use-artist-subfolders",
        action="store_true",
        dest="use_artist_subfolders",
        default=pd.get("use_artist_subfolders", False),
    )
    parser.add_argument(
        "--use-album-subfolders",
        action="store_true",
        dest="use_album_subfolders",
        default=pd.get("use_album_subfolders", False),
    )
    parser.add_argument(
        "--album-folder-year",
        action="store_true",
        dest="album_folder_year",
        default=pd.get("album_folder_year", False),
        help='Name album subfolders "Album [2017]" when the year is known.',
    )
    parser.add_argument(
        "--playlist-subfolders",
        action="store_true",
        dest="create_playlist_subfolders",
        default=pd.get("create_playlist_subfolders", True),
        help="Create a subfolder for playlist downloads (default: enabled).",
    )
    parser.add_argument(
        "--no-playlist-subfolders",
        action="store_false",
        dest="create_playlist_subfolders",
        help="Keep playlist downloads in the output directory.",
    )
    parser.add_argument(
        "--library-scan-dir",
        action="append",
        dest="library_scan_dirs",
        default=None,
        metavar="DIR",
        help="A folder that already holds music (an older library, another "
        "downloader's output); repeat for several. Playlist tracks and single "
        "tracks found there are not downloaded again, and the playlist's M3U "
        "links to them where they are. Also MORNYE_LIBRARY_SCAN_DIRS.",
    )
    parser.add_argument(
        "--first-artist-only",
        action="store_true",
        dest="first_artist_only",
        default=pd.get("first_artist_only", False),
    )
    parser.add_argument(
        "--artist-separator",
        dest="artist_separator",
        default=pd.get("artist_separator", None),
        metavar="SEP",
        help="Join multiple artists into one ARTIST/ALBUMARTIST tag with this "
        "separator (e.g. ', ' or ' / ') instead of writing them as a "
        "multi-value field. Useful for players like Rekordbox that join "
        "multi-value fields with a bare space, mashing artist names "
        "together with no separator at all.",
    )
    parser.add_argument(
        "--include-featuring",
        action="store_true",
        dest="include_featuring",
        default=pd.get("include_featuring", False),
        help="Include featured artist tracks when downloading artist discographies.",
    )
    parser.add_argument(
        "--qobuz-local-api",
        default=pd.get("qobuz_local_api_url", None),
        dest="qobuz_local_api_url",
        metavar="URL",
        help="Custom Qobuz download endpoint (qobuz-rest-api compatible) for "
        "this run: sets qobuz-web's customEndpoint without saving it. Use "
        "--ext-set qobuz-web.customEndpoint=URL to save it.",
    )
    parser.add_argument(
        "--tidal-api",
        default=pd.get("tidal_custom_api", None),
        dest="tidal_custom_api",
        metavar="URL",
        help="Custom Tidal download endpoint (hifi-api compatible) for this "
        "run: sets tidal-web's customEndpoint without saving it. Use "
        "--ext-set tidal-web.customEndpoint=URL to save it.",
    )
    parser.add_argument(
        "--qobuz-api-key",
        default=None,
        dest="qobuz_api_key",
        metavar="KEY",
        help="X-API-Key for the custom Qobuz endpoint (--qobuz-local-api) for "
        "this run. Use --ext-set qobuz-web.customEndpointApiKey=KEY to save it.",
    )
    parser.add_argument(
        "--ext-quality",
        action="append",
        default=None,
        dest="ext_quality",
        metavar="SERVICE=ID",
        help="Use one of an extension's own quality options for a service, "
        "e.g. --ext-quality amazon=ac4. Repeatable. The ids are listed by "
        "--ext-settings <extension>. Overrides --quality for that service.",
    )
    parser.add_argument(
        "--registries",
        action="append",
        default=None,
        dest="registries",
        metavar="URL",
        help="An extension-registry JSON URL to add before running; repeat "
        "the flag for each one (mornye --registries URL1 --registries "
        "URL2 URL DEST). Equivalent to MORNYE_REGISTRIES or adding them "
        "from the Interactive/GUI registry manager. Persisted to "
        "~/.mornye/registry_settings.json, so you only need to pass this "
        "once — subsequent runs pick it up automatically. Must be https://. "
        "See Extensions in the README.",
    )
    parser.add_argument(
        "--registry-directories",
        action="append",
        default=None,
        dest="registry_directories",
        metavar="URL",
        help="A directory JSON URL to add before running — a directory "
        "lists *registries* (for you to review and add yourself), rather "
        "than extensions directly; repeat the flag for each one. Equivalent "
        "to MORNYE_REGISTRY_DIRECTORIES or adding one from the GUI's "
        "Discover screen. Persisted to ~/.mornye/directory_settings.json. "
        "Must be https://. See Extensions in the README.",
    )
    parser.add_argument("--loop", "-l", type=int, default=pd.get("loop", None))
    parser.add_argument(
        "--watch",
        type=int,
        default=pd.get("watch", None),
        metavar="MINUTES",
        help="Re-run this exact command every MINUTES, forever (until "
        "interrupted), instead of exiting after one pass. Since already-"
        "downloaded tracks are always skipped (by ISRC/tags for --playlist, "
        "by filename otherwise), each cycle after the first only fetches "
        "what's new — a simple way to keep a playlist/album/artist folder "
        "in sync without a separate scheduler. Unlike --loop (which retries "
        "*failed* tracks for a bounded time after one session), --watch "
        "re-runs the whole sync indefinitely. Combine both if you want "
        "each cycle to also retry transient failures. Not available in "
        "the terminal UI. Does NOT cover Spotify 'Liked Songs' — that "
        "needs an authenticated Spotify session, which this project "
        "deliberately doesn't implement (see the 'no-account' design goal "
        "in the README); point --watch at a public playlist/album/artist "
        "URL instead.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=pd.get("verbose", False),
    )
    parser.add_argument(
        "--log-level",
        dest="log_level",
        type=_coerce_log_level,
        default=None,
        metavar="LEVEL",
        help="Console log level: "
        + ", ".join(_LOG_LEVEL_NAMES)
        + ". Overrides --verbose, which is a shorthand for DEBUG. "
        "Default: INFO (the milestones of the run). Third-party libraries "
        "are held at WARNING unless the level is DEBUG.",
    )
    # Kept apart from --log-level's own default so the resolver can tell a
    # saved preference from a flag typed for this run.
    parser.set_defaults(profile_log_level=pd.get("log_level"))
    parser.add_argument(
        "--tui",
        action="store_true",
        default=pd.get("tui", False),
        help="Launch the terminal UI (the guided mode)",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        default=pd.get("interactive", False),
        help="Deprecated alias for --tui",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        default=False,
        help="Launch graphical user interface (GUI)",
    )
    parser.add_argument(
        "--self-update",
        action="store_true",
        default=False,
        help="Update Mornye to the latest release, the way it was installed "
        "(pip, pipx, uv, the .dmg app, the Windows installer, the AppImage "
        "or a single-file build)",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        default=False,
        help="Launch the GUI as a local web server instead of a native window "
        "(same interface, open it at http://<host>:<port> in a browser)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind --web to. Defaults to 127.0.0.1 (this machine only). "
        "Binding to 0.0.0.0 or a LAN address exposes the GUI — including "
        "download-triggering endpoints — to anyone who can reach it, with "
        "no authentication. Only do this deliberately.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind --web to (default: 8000)",
    )
    parser.add_argument(
        "--health-check",
        action="store_true",
        dest="health_check",
        default=False,
        help="Probe direct lyrics-provider servers for reachability and exit "
        "(no download). Optionally narrow the check with --lyrics-providers.",
    )
    parser.add_argument(
        "--signed-sessions",
        action="store_true",
        default=False,
        help="List the stored signed sessions (gateway, Community, Monochrome): "
        "which extension each belongs to, its state and when it expires, then exit.",
    )
    parser.add_argument(
        "--signed-sessions-clear",
        metavar="KEY",
        default=None,
        help="Drop the credentials of one signed session (KEY as shown by "
        "--signed-sessions), so the next request verifies again, then exit.",
    )
    parser.add_argument(
        "--signed-sessions-prune",
        action="store_true",
        default=False,
        help="Delete signed-session files no installed extension uses any more "
        "(left behind by extension updates), then exit.",
    )

    # ── Profile ─────────────────────────────────────────────────────────────
    trust_grp = parser.add_argument_group("Extension trust")
    trust_grp.add_argument(
        "--min-trust-tier",
        choices=list(TRUST_TIERS),
        default=None,
        metavar="TIER",
        help="Refuse registry extensions below this assurance level: "
        "'unverified' (default — install anything, as before), "
        "'checksum-only' (registry must publish a sha256), or 'signed' "
        "(entry must carry an Ed25519 signature that verifies against a key "
        "you added with --trust-key-add). Falls back to $MORNYE_MIN_TRUST. "
        "Does not apply to extensions you install from a local file.",
    )

    profile_grp = parser.add_argument_group("Profile")
    profile_grp.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="Load a saved profile (overrides config.json defaults, CLI flags take precedence)",
    )
    profile_grp.add_argument(
        "--save-profile",
        default=None,
        dest="save_profile",
        metavar="NAME",
        help="Save the current configuration as a named profile after the run",
    )

    # ── Lyrics ──────────────────────────────────────────────────────────────
    lyrics_grp = parser.add_argument_group("Lyrics")
    lyrics_grp.add_argument(
        "--no-lyrics",
        action="store_false",
        dest="embed_lyrics",
        help="Disable lyrics embedding (enabled by default)",
    )
    parser.set_defaults(embed_lyrics=pd.get("embed_lyrics", True))
    lyrics_grp.add_argument(
        "--lyrics-providers",
        nargs="+",
        default=pd.get("lyrics_providers", list(_DEFAULT_LYRICS_PROVIDERS)),
        dest="lyrics_providers",
        type=_lyrics_provider_arg,
        metavar="PROVIDER",
        help=(
            f"in order of preference: {', '.join(_BUILTIN_LYRICS_PROVIDERS)}, "
            "ext:<name> for an installed extension that supplies lyrics, or "
            "flacora:<id> for a Flacora lyrics extension"
        ),
    )
    lyrics_grp.add_argument(
        "--apple-lyrics-line-synced",
        action="store_false",
        dest="apple_lyrics_word_by_word",
        help=(
            "get plain line-synced LRC from the Apple lyrics provider instead "
            "of word-by-word (per-syllable) enhanced LRC"
        ),
    )
    lyrics_grp.set_defaults(
        apple_lyrics_word_by_word=pd.get("apple_lyrics_word_by_word", True),
    )
    lyrics_grp.add_argument(
        "--save-lrc",
        action="store_true",
        default=pd.get("save_lrc", False),
        dest="save_lrc",
        help=(
            "also write the lyrics as an .lrc file next to the track, under "
            "the audio file's own name"
        ),
    )
    lyrics_grp.add_argument(
        "--lrc-dir",
        default=pd.get("lrc_library_dir") or None,
        dest="lrc_library_dir",
        metavar="DIR",
        help=(
            "also collect every lyric into DIR as 'Artist - Title.lrc', the "
            "layout overlay players (LyricsX and the like) look lyrics up by"
        ),
    )

    # ── Canvas ──────────────────────────────────────────────────────────────
    canvas_grp = parser.add_argument_group("Canvas")
    canvas_grp.add_argument(
        "--save-canvas",
        action="store_true",
        default=pd.get("save_canvas", False),
        dest="save_canvas",
        help=(
            "also save the track's Spotify Canvas (the short looping visual) "
            "as a video file next to it, under the audio file's own name"
        ),
    )
    canvas_grp.add_argument(
        "--canvas-dir",
        default=pd.get("canvas_library_dir") or None,
        dest="canvas_library_dir",
        metavar="DIR",
        help="also collect every canvas into DIR as 'Artist - Title.mp4'",
    )
    canvas_grp.add_argument(
        "--canvas-providers",
        nargs="+",
        default=pd.get("canvas_providers") or ["spotify", "paxsenix"],
        dest="canvas_providers",
        choices=["spotify", "paxsenix"],
        help=(
            "where to look one up, in order: 'spotify' asks spclient "
            "directly, 'paxsenix' goes through the public JSON wrapper"
        ),
    )

    # ── Metadata enrichment ─────────────────────────────────────────────────
    enrich_grp = parser.add_argument_group("Metadata Enrichment")
    enrich_grp.add_argument(
        "--no-enrich",
        action="store_false",
        dest="enrich",
        help="Disable metadata enrichment (enabled by default)",
    )
    parser.set_defaults(enrich=pd.get("enrich_metadata", True))
    enrich_grp.add_argument(
        "--enrich-providers",
        nargs="+",
        default=pd.get("enrich_providers", ["deezer", "apple"]),
        dest="enrich_providers",
        type=_enrich_provider_arg,
        metavar="PROVIDER",
        help=(
            "deezer, apple, and flacora:<id> for a Flacora metadata extension "
            "(run on the FLAC after tagging, in this order)"
        ),
    )
    enrich_grp.add_argument(
        "--animated-artwork",
        action=argparse.BooleanOptionalAction,
        default=pd.get(
            "save_animated_artwork",
            animated_artworks_enabled_by_default(),
        ),
        dest="save_animated_artwork",
        help=(
            "download Apple Music animated album artwork as cover.webp "
            "beside the tracks (requires ffmpeg)"
        ),
    )
    enrich_grp.add_argument(
        "--animated-artwork-api-url",
        default=pd.get("animated_artwork_api_url", artwork_api_url()),
        help="base URL for the animated artwork API",
    )

    # ── Transcoding ──────────────────────────────────────────────────────────
    transcode_grp = parser.add_argument_group("Transcoding")
    transcode_grp.add_argument(
        "--transcode",
        choices=["none", *SUPPORTED_FORMATS],
        default=pd.get("transcode_to") or "none",
        dest="transcode_to",
        help="Convert every downloaded track to this format (default: none — "
        "keep the provider's original format). Lossless targets ("
        + ", ".join(LOSSLESS_FORMATS)
        + ") re-encode the samples untouched — same rate, same bit depth; "
        "'mp3' encodes at --transcode-bitrate. ALAC lands in a .m4a and "
        "wavpack in a .wv. Requires ffmpeg. Tracks already present in the "
        "target format are skipped without contacting a provider.",
    )
    transcode_grp.add_argument(
        "--mp3",
        action="store_const",
        const="mp3",
        dest="transcode_to",
        help="Shorthand for --transcode mp3 (320 kbps unless --transcode-bitrate is given)",
    )
    transcode_grp.add_argument(
        "--alac",
        action="store_const",
        const="alac",
        dest="transcode_to",
        help="Shorthand for --transcode alac — lossless .m4a, the format "
        "macOS reads natively (Finder artwork, Music.app, QuickLook)",
    )
    transcode_grp.add_argument(
        "--transcode-bitrate",
        default=pd.get("transcode_bitrate", "320k"),
        dest="transcode_bitrate",
        metavar="RATE",
        help="Bitrate for the lossy --transcode targets (default: 320k). "
        "Ignored by the lossless ones.",
    )
    transcode_grp.add_argument(
        "--keep-original",
        action="store_true",
        dest="transcode_keep_original",
        default=pd.get("transcode_keep_original", False),
        help="Keep the original downloaded file next to the transcoded one "
        "(default: the source is deleted after a successful conversion)",
    )
    transcode_grp.add_argument(
        "--dolby-ac3",
        action="store_true",
        dest="dolby_to_ac3",
        default=pd.get("dolby_to_ac3", True),
        help="Also save Dolby Digital Plus (E-AC-3) downloads as Dolby Digital "
        "5.1 (AC-3, 640k), for a receiver on a coaxial or optical S/PDIF "
        "link. Only E-AC-3 files are touched; Atmos heights and objects are "
        "not kept. Saved beside the original as '… (AC-3).m4a'. "
        "On by default; see --no-dolby-ac3.",
    )
    transcode_grp.add_argument(
        "--no-dolby-ac3",
        action="store_false",
        dest="dolby_to_ac3",
        help="Do not make the Dolby Digital (AC-3) copy of Dolby Digital Plus "
        "downloads.",
    )
    transcode_grp.add_argument(
        "--dolby-ac3-replace",
        action="store_false",
        dest="dolby_ac3_keep_original",
        default=pd.get("dolby_ac3_keep_original", True),
        help="With --dolby-ac3, replace the E-AC-3 original with the AC-3 "
        "copy instead of keeping both.",
    )
    transcode_grp.add_argument(
        "--transcode-max-rate",
        type=int,
        default=pd.get("transcode_max_sample_rate", 0),
        dest="transcode_max_sample_rate",
        metavar="HZ",
        help="Cap the converted file's sample rate (e.g. 48000 or 44100). "
        "Higher sources are resampled within their family (192k → 48k, "
        "176.4k → 44.1k), with SoXR when ffmpeg has it. Applies even when "
        "the download is already in the --transcode format. Default: no cap.",
    )
    transcode_grp.add_argument(
        "--transcode-max-depth",
        type=int,
        choices=[16, 24],
        default=pd.get("transcode_max_bit_depth", 0) or None,
        dest="transcode_max_bit_depth",
        metavar="BITS",
        help="Cap a lossless conversion's bit depth to 16 or 24, with "
        "TPDF dither (see --transcode-dither). Default: no cap.",
    )
    transcode_grp.add_argument(
        "--transcode-dither",
        choices=["tpdf", "tpdf_hp"],
        default=pd.get("transcode_dither", "tpdf") or "tpdf",
        dest="transcode_dither",
        help="The dither added when --transcode-max-depth drops bits: tpdf "
        "spreads the noise evenly across all frequencies; tpdf_hp (high-pass "
        "TPDF) moves it to high frequencies where it is harder to hear. "
        "Default: tpdf.",
    )

    # ── Quality Verification ────────────────────────────────────────────────
    verify_grp = parser.add_argument_group("Quality Verification")
    verify_grp.add_argument(
        "--verify-hires",
        action="store_true",
        dest="verify_hires",
        default=pd.get("verify_hires", False),
        help="After each successful lossless download, run a spectral "
        "analysis to flag files that declare a high sample rate but whose "
        "actual content stops at standard-definition frequencies (a common "
        "sign of upsampling), and files whose declared bit depth is padding "
        "(24-bit containing a 16-bit master). A finding is only logged as a "
        "warning — it never fails or removes the download. Off by default: "
        "it adds a few seconds of analysis per track. Skipped automatically "
        "for lossy formats (e.g. --mp3).",
    )
    verify_grp.add_argument(
        "--redownload-fake-hires",
        action="store_true",
        dest="redownload_fake_hires",
        default=pd.get("redownload_fake_hires", False),
        help="Act on a certain or likely --verify-hires finding instead of "
        "only logging it (a suspect, which may be a genuine filtered master, "
        "is only reported): the flagged file is set aside and the track is downloaded again at "
        "LOSSLESS (the resolution it really had), and the flagged file is "
        "deleted only once the replacement is on disk — if every provider "
        "fails, the original is put back. Implies --verify-hires, and only "
        "applies when a Hi-Res quality was requested.",
    )
    verify_grp.add_argument(
        "--check-clean-edits",
        action="store_true",
        dest="check_clean_edits",
        default=pd.get("check_clean_edits", False),
        help="For explicit tracks, compare the download with short iTunes/Deezer "
        "previews and refuse a censored version (the next extension is tried). "
        "Needs ffmpeg and adds some seconds per explicit track.",
    )

    # ── Retry ────────────────────────────────────────────────────────────────
    library_grp = parser.add_argument_group("Music library")
    library_grp.add_argument(
        "--library-rescan",
        dest="library_type",
        choices=list(LIBRARY_SUPPORTED),
        default=None,
        metavar="TYPE",
        help="Ask a music server to rescan once the run finishes, so new "
        "files show up without waiting for its own scheduled scan. "
        "Requires --library-url.",
    )
    library_grp.add_argument(
        "--library-url",
        dest="library_url",
        default=None,
        metavar="URL",
        help="Base URL of the music server, e.g. http://nas.local:8096",
    )
    library_grp.add_argument(
        "--library-token",
        dest="library_token",
        default=None,
        metavar="TOKEN",
        help=f"API token (Plex/Jellyfin/Emby) or password "
        f"(Navidrome/Subsonic). Falls back to ${LIBRARY_TOKEN_ENV}.",
    )
    library_grp.add_argument(
        "--library-user",
        dest="library_user",
        default=None,
        metavar="USERNAME",
        help=f"Username, for Navidrome/Subsonic only. Falls back to "
        f"${LIBRARY_USER_ENV}.",
    )
    library_grp.add_argument(
        "--write-m3u",
        dest="write_m3u",
        default=None,
        metavar="PATH",
        help="Write an extended M3U of everything downloaded in this run. "
        "Paths are relative to the playlist file, so the folder stays "
        "portable.",
    )

    notify_grp = parser.add_argument_group("Notifications")
    notify_grp.add_argument(
        "--notify",
        dest="notify",
        choices=list(NOTIFY_KINDS),
        default=None,
        help="Send run results to a webhook, Discord, Telegram or ntfy. "
        "Falls back to $MORNYE_NOTIFY (which also covers GUI and --web "
        "downloads). Off unless one is given; nothing is built in.",
    )
    notify_grp.add_argument(
        "--notify-url",
        dest="notify_url",
        default=None,
        help=f"Destination. Falls back to ${NOTIFY_URL_ENV}. Not readable from "
        "the GUI/web config on purpose — this sends data off the machine.",
    )
    notify_grp.add_argument(
        "--notify-token",
        dest="notify_token",
        default=None,
        help=f"Bearer token (ntfy, webhook) or bot token (Telegram). Falls "
        f"back to ${NOTIFY_TOKEN_ENV}.",
    )
    notify_grp.add_argument(
        "--notify-chat-id",
        dest="notify_chat_id",
        default="",
        metavar="ID",
        help="Telegram chat id. Falls back to $MORNYE_NOTIFY_CHAT_ID.",
    )
    notify_grp.add_argument(
        "--notify-on",
        dest="notify_on",
        choices=list(NOTIFY_EVENTS),
        default=None,
        help="'summary' (default) sends one message for the whole run; "
        "'success'/'failure'/'both' send one per track. Falls back to "
        "$MORNYE_NOTIFY_ON.",
    )

    output_grp = parser.add_argument_group("Output")
    output_grp.add_argument(
        "--json",
        dest="json_report",
        action="store_true",
        help="Print a machine-readable report of the run to stdout when it "
        "finishes: one record per track with status, provider, format, path "
        "and error. Human-readable output already goes to stderr, so "
        "`mornye ... --json | jq` works unchanged.",
    )

    hooks_grp = parser.add_argument_group("Post-download hooks")
    hooks_grp.add_argument(
        "--post-hook",
        dest="post_hooks",
        action="append",
        default=pd.get("post_download_hooks", None),
        metavar="MODULE:FUNCTION",
        help="Call your own Python after every finished track, with the "
        "DownloadResult and TrackMetadata as objects — e.g. "
        "'mylib.hooks:on_track'. Repeatable. The typed alternative to "
        "--post-action=command; see mornye/core/hooks.py.",
    )

    resume_grp = parser.add_argument_group("Resume")
    resume_grp.add_argument(
        "--no-resume",
        dest="resume",
        action="store_false",
        default=pd.get("resume", True),
        help="Restart every interrupted download from zero instead of "
        "continuing it, and delete leftover .part files at the end of the "
        "run. Resuming is on by default.",
    )

    retry_grp = parser.add_argument_group("Retry")
    retry_grp.add_argument(
        "--retries",
        type=int,
        default=pd.get("track_max_retries", 0),
        dest="retries",
        metavar="N",
        help="Extra download attempts per track on failure (default: 0). "
        "Retries cycle through all providers with exponential backoff (2s, 4s, 8s…).",
    )

    # ── Concurrency ──────────────────────────────────────────────────────────
    concurrency_grp = parser.add_argument_group("Concurrency")
    concurrency_grp.add_argument(
        "--max-concurrent",
        type=int,
        default=pd.get("max_concurrent_downloads", 2),
        dest="max_concurrent",
        metavar="N",
        help="How many tracks to download at once (default: 2). Each one still "
        "tries its providers in order/fallback on its own — this only "
        "controls how many tracks run at the same time. Use 1 for fully "
        "sequential downloads with no interleaved console output.",
    )

    rate_limit_grp = parser.add_argument_group("Rate limiting")
    rate_limit_grp.add_argument(
        "--metadata-delay-min",
        type=float,
        default=pd.get("metadata_delay_min_s", 0.0),
        metavar="SECONDS",
        help="Minimum random spacing between metadata requests (default: 0).",
    )
    rate_limit_grp.add_argument(
        "--metadata-delay-max",
        type=float,
        default=pd.get("metadata_delay_max_s", 0.0),
        metavar="SECONDS",
        help="Maximum random spacing between metadata requests (default: 0).",
    )
    rate_limit_grp.add_argument(
        "--provider-delay-min",
        type=float,
        default=pd.get("provider_delay_min_s", 0.0),
        metavar="SECONDS",
        help="Minimum random spacing between provider attempts (default: 0).",
    )
    rate_limit_grp.add_argument(
        "--provider-delay-max",
        type=float,
        default=pd.get("provider_delay_max_s", 0.0),
        metavar="SECONDS",
        help="Maximum random spacing between provider attempts (default: 0).",
    )
    rate_limit_grp.add_argument(
        "--auto-rate-limit-cooldown",
        action=argparse.BooleanOptionalAction,
        default=pd.get("auto_rate_limit_cooldown", True),
        help="Pause all download requests after a 429; disable with "
        "--no-auto-rate-limit-cooldown (default: enabled).",
    )

    # ── Timeout ──────────────────────────────────────────────────────────────
    timeout_grp = parser.add_argument_group("Timeout")
    timeout_grp.add_argument(
        "--timeout",
        type=int,
        default=pd.get("timeout_s", 180),
        dest="timeout_s",
        metavar="SECONDS",
        help="Maximum seconds allowed for each provider attempt (default: 180). "
        "Setting 0 disables the timeout. "
        "The next provider is tried when the timeout expires.",
    )

    # ── Post-download ─────────────────────────────────────────────────────────
    post_grp = parser.add_argument_group("Post-Download")
    post_grp.add_argument(
        "--post-action",
        choices=["none", "open_folder", "notify", "command"],
        default=pd.get("post_download_action", "none"),
        dest="post_action",
        help="Action to perform after all downloads finish (default: none)",
    )
    post_grp.add_argument(
        "--post-command",
        default=pd.get("post_download_command", ""),
        dest="post_command",
        metavar="CMD",
        help="Shell command for --post-action=command. "
        "Placeholders: {folder} {succeeded} {failed}",
    )

    args = parser.parse_args()
    args.lyrics_providers = _drop_retired_lyrics_providers(args.lyrics_providers)
    return args


# ─────────────────────────────────────────────────────────────
#  Subscriptions (--subscribe / --check-subscriptions)
# ─────────────────────────────────────────────────────────────

SUBSCRIPTION_FLAGS = (
    "--subscribe",
    "--unsubscribe",
    "--subscriptions",
    "--check-subscriptions",
)


def _subscription_parser() -> argparse.ArgumentParser:
    # allow_abbrev=False for the same reason the --web parser sets it:
    # `--subscribe` is a prefix of `--subscribe-groups`/`--subscribe-backfill`,
    # and with abbreviation on argparse calls a bare `--subscribe` ambiguous
    # and exits(2).
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--subscribe", dest="subscribe", default=None, metavar="URL")
    parser.add_argument(
        "--unsubscribe", dest="unsubscribe", default=None, metavar="URL"
    )
    parser.add_argument("--subscriptions", action="store_true")
    parser.add_argument("--check-subscriptions", dest="check", action="store_true")
    parser.add_argument(
        "--subscribe-groups",
        dest="groups",
        default=None,
        metavar="album,single",
        help="Release types to follow: any of "
        f"{', '.join(subscription_groups())} — or 'all'.",
    )
    parser.add_argument(
        "--subscribe-backfill",
        dest="backfill",
        action="store_true",
        help="Treat the existing back catalogue as new. Off by default: a "
        "new subscription records what exists today as already-seen, so the "
        "first thing it fetches is the first thing released after you "
        "subscribed.",
    )
    parser.add_argument(
        "--subscribe-reset",
        dest="reset",
        default=None,
        metavar="URL",
        help="Forget what this subscription has seen, so the whole catalogue "
        "counts as new again.",
    )
    parser.add_argument("--subscribe-name", dest="sub_name", default="", metavar="NAME")
    parser.add_argument("--download", dest="download", action="store_true")
    parser.add_argument("--json", dest="as_json", action="store_true")
    parser.add_argument("--profile", dest="profile", default=None)
    parser.add_argument("--output-dir", dest="output_dir", default=None)
    return parser


def subscription_groups() -> tuple[str, ...]:
    from .core.subscriptions import RELEASE_GROUPS

    return RELEASE_GROUPS


def _sub_unit(kind: str) -> str:
    """What a subscription's seen-set counts: a playlist's tracks, an artist's releases."""
    return "track" if kind == "playlist" else "release"


def _print_subscriptions(rows: list[dict]) -> None:
    if not rows:
        print(
            "No subscriptions. Add one with: "
            "mornye --subscribe <artist or playlist URL>"
        )
        return
    for row in rows:
        state = "" if row["enabled"] else "  (disabled)"
        checked = (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(row["last_checked_at"]))
            if row["last_checked_at"]
            else "never"
        )
        groups = (
            "playlist"
            if row["kind"] == "playlist"
            else f"groups: {row['include_groups']}"
        )
        print(f"{row['name'] or '(unnamed)'}{state}")
        print(f"    {row['url']}")
        print(
            f"    {groups}  ·  seen: {row['seen_count']} "
            f"{_sub_unit(row['kind'])}(s)  ·  last checked: {checked}"
        )
        if row["last_error"]:
            print(f"    last error: {row['last_error']}")
        if row["output_dir"]:
            print(f"    into: {row['output_dir']}")


async def _handle_subscriptions() -> None:
    """Everything behind the --subscribe* / --check-subscriptions flags.

    Kept in one function, and dispatched from amain() the same way --cache-*
    and --trust-key-* are, so a subscription command never falls through into
    the ordinary download path (which would then complain about a missing
    URL).
    """
    from .core import subscriptions

    parser = _subscription_parser()
    args, _ = parser.parse_known_args(sys.argv[1:])

    if args.subscribe:
        try:
            sub = subscriptions.add(
                args.subscribe,
                name=args.sub_name,
                include_groups=args.groups,
                output_dir=args.output_dir or "",
            )
        except subscriptions.SubscriptionError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        is_playlist = sub.kind == "playlist"
        print(
            f"Following {sub.name or sub.url} "
            f"({'playlist' if is_playlist else sub.include_groups})."
        )
        if not args.backfill:
            print(
                (
                    "The tracks already in it will be recorded as already-seen on "
                    "the first check; only tracks added later are fetched. "
                    if is_playlist
                    else "The current catalogue will be recorded as already-seen "
                    "on the first check; only later releases are fetched. "
                )
                + "Use --subscribe-backfill on the next --check-subscriptions to "
                "fetch what is already there."
            )
        return

    if args.unsubscribe:
        removed = subscriptions.remove_by_url(args.unsubscribe)
        print(
            f"Unfollowed {args.unsubscribe}."
            if removed
            else f"Not following {args.unsubscribe}."
        )
        return

    if args.reset:
        reset_sub = subscriptions.get_by_url(args.reset)
        if reset_sub is None:
            print(f"Not following {args.reset}.", file=sys.stderr)
            sys.exit(1)
        subscriptions.forget_seen(reset_sub.id)
        print(
            f"Reset {sub.name or sub.url}. The next check with "
            "--subscribe-backfill will treat the whole catalogue as new."
        )
        return

    if args.subscriptions:
        rows = [s.to_dict() for s in subscriptions.list_all()]
        (
            print(json.dumps(rows, indent=2))
            if args.as_json
            else _print_subscriptions(rows)
        )
        return

    # --check-subscriptions
    results = await subscriptions.check_all_async(backfill=args.backfill)

    if args.download:
        profile_defaults = (
            await _load_profile_into_defaults(args.profile) if args.profile else {}
        ) or load_config()
        await subscriptions.sync_async(
            results, _subscription_downloader(profile_defaults, args.output_dir)
        )

    if args.as_json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
        return

    total_new = sum(len(r.new) for r in results)
    for result in results:
        label = (
            result.artist_name or result.subscription.name or result.subscription.url
        )
        unit = _sub_unit(result.subscription.kind)
        if result.error:
            print(f"{label}: error — {result.error}")
        elif result.watermarked:
            print(f"{label}: first check, {result.total} {unit}(s) recorded as seen.")
        elif result.new:
            print(f"{label}: {len(result.new)} new {unit}(s)")
            for release in result.new:
                year = f" ({release.year})" if release.year else ""
                print(f"    · {release.title}{year} [{release.type}]")
        else:
            print(f"{label}: nothing new.")
    if total_new and not args.download:
        print(f"\n{total_new} new item(s). Re-run with --download to fetch them.")


def _subscription_downloader(profile_defaults: dict, output_dir_override: str | None):
    """A `download(url, output_dir)` closure over the ordinary download path.

    Subscriptions deliberately own no download settings of their own: a
    fetched release should land with exactly the naming, quality, lyrics and
    tagging the same instance would have used for a manual download, which
    means reading them from the profile/config like every other run does.
    """
    pd = profile_defaults or {}
    lyrics_providers = _drop_retired_lyrics_providers(
        pd.get("lyrics_providers") or list(_DEFAULT_LYRICS_PROVIDERS)
    )

    async def _download(url: str, sub_output_dir: str) -> None:
        destination = output_dir_override or sub_output_dir or pd.get("output_dir")
        if not destination:
            raise ValueError(
                "No destination for this subscription: pass --output-dir, give "
                "the subscription one when adding it, or save a profile with "
                "an output_dir."
            )
        await _run_download_async(
            url,
            output_dir=destination,
            services=pd.get("services") or ["ext:tidal-web"],
            filename_format=pd.get("filename_format", "{title} - {artist}"),
            use_track_numbers=pd.get("use_track_numbers", False),
            use_album_track_numbers=pd.get("use_album_track_numbers", False),
            use_artist_subfolders=pd.get("use_artist_subfolders", False),
            use_album_subfolders=pd.get("use_album_subfolders", False),
            album_folder_year=pd.get("album_folder_year", False),
            create_playlist_subfolders=pd.get("create_playlist_subfolders", True),
            library_scan_dirs=library_scan_dirs_from(pd.get("library_scan_dirs")),
            loop=None,
            quality=pd.get("quality", "LOSSLESS"),
            first_artist_only=pd.get("first_artist_only", False),
            artist_separator=pd.get("artist_separator"),
            include_featuring=pd.get("include_featuring", False),
            log_level=logging.ERROR,
            output_path=None,
            allow_fallback=pd.get("allow_fallback", True),
            embed_lyrics=pd.get("embed_lyrics", True),
            lyrics_providers=lyrics_providers,
            apple_lyrics_word_by_word=pd.get("apple_lyrics_word_by_word", True),
            save_lrc=pd.get("save_lrc", False),
            lrc_library_dir=pd.get("lrc_library_dir") or None,
            save_canvas=pd.get("save_canvas", False),
            save_animated_artwork=pd.get(
                "save_animated_artwork",
                animated_artworks_enabled_by_default(),
            ),
            canvas_library_dir=pd.get("canvas_library_dir") or None,
            canvas_providers=pd.get("canvas_providers") or ["spotify", "paxsenix"],
            enrich_metadata=pd.get("enrich_metadata", True),
            enrich_providers=pd.get("enrich_providers") or ["deezer", "apple"],
            qobuz_local_api_url=pd.get("qobuz_local_api_url"),
            tidal_custom_api=pd.get("tidal_custom_api"),
            track_max_retries=pd.get("track_max_retries", 0),
            post_download_action=pd.get("post_download_action", "none"),
            post_download_command=pd.get("post_download_command", ""),
            resume=pd.get("resume", True),
            post_download_hooks=pd.get("post_download_hooks") or [],
            timeout_s=pd.get("timeout_s"),
            transcode_to=pd.get("transcode_to"),
            transcode_bitrate=pd.get("transcode_bitrate", "320k"),
            transcode_keep_original=pd.get("transcode_keep_original", False),
            dolby_to_ac3=pd.get("dolby_to_ac3", True),
            dolby_ac3_keep_original=pd.get("dolby_ac3_keep_original", True),
            transcode_max_sample_rate=pd.get("transcode_max_sample_rate", 0),
            transcode_max_bit_depth=pd.get("transcode_max_bit_depth", 0),
            transcode_dither=pd.get("transcode_dither", "tpdf"),
            max_concurrent_downloads=pd.get("max_concurrent_downloads", 2),
            metadata_delay_min_s=pd.get("metadata_delay_min_s", 0.0),
            metadata_delay_max_s=pd.get("metadata_delay_max_s", 0.0),
            provider_delay_min_s=pd.get("provider_delay_min_s", 0.0),
            provider_delay_max_s=pd.get("provider_delay_max_s", 0.0),
            auto_rate_limit_cooldown=pd.get("auto_rate_limit_cooldown", True),
            verify_hires=pd.get("verify_hires", False),
            redownload_fake_hires=pd.get("redownload_fake_hires", False),
            check_clean_edits=pd.get("check_clean_edits", False),
        )

    return _download


async def watch_forever(
    run_once: Callable[[], Awaitable[None]],
    minutes: int,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Calls `run_once()` again every `minutes`, forever, until interrupted.

    Backs `--watch`: every download path it's used with (a single URL, or
    --playlist multi-sync) already indexes what's on disk and skips
    existing tracks — see BaseProvider._file_exists() and
    playlist_sync.find_existing_track() — so each cycle after the first is
    cheap, only fetching what's actually new. `run_once` has already run
    once (the plain, --watch-less pass) by the time this is called; this
    only owns the *repeat* — never returns on its own.

    `sleep` is overridable so tests can drive this without a real delay.
    """
    unit = "minute" if minutes == 1 else "minutes"
    while True:
        print(
            f"[watch] Sync complete. Sleeping {minutes} {unit} "
            f"before the next pass — Ctrl+C to stop.",
        )
        await sleep(minutes * 60)
        print("[watch] Re-syncing now…")
        await run_once()


async def _write_run_m3u_async(report, destination: str) -> None:
    """Writes an M3U of everything the run downloaded. Never raises."""
    from pathlib import Path

    from .core.playlist_sync import write_if_changed_async

    logger = logging.getLogger("mornye")
    paths = report.downloaded_paths()
    if not paths:
        logger.info("[m3u] Nothing was downloaded; no playlist written")
        return
    try:
        target = Path(destination).expanduser()
        await write_if_changed_async(target, report.to_m3u(target))
        logger.info("[m3u] Wrote %d track(s) to %s", len(paths), target)
    except Exception as exc:
        # The files are on disk regardless; a playlist that could not be
        # written is not a reason to report the run as failed.
        logger.warning("[m3u] Could not write %s: %s", destination, exc)


async def _notify_library_async(
    kind: str,
    url: str,
    token: str | None,
    username: str | None,
) -> None:
    """Asks a music server to rescan. Never raises."""
    from .core.library_notify import LibraryNotifyError, build_target, request_rescan

    logger = logging.getLogger("mornye")
    try:
        target = build_target(kind, url, token, username)
    except LibraryNotifyError as exc:
        # A configuration mistake, so say so plainly rather than logging a
        # connection error the user would then go and debug on the server.
        logger.error("[library] %s", exc)
        return
    await request_rescan(target)


async def _resolve_csv_async(
    csv_path: str,
    *,
    delimiter: str | None,
    min_score: float,
    concurrency: int,
    unresolved_path: str | None,
):
    """Reads and resolves a CSV, reporting on it. Shared by the run and
    `--csv-dry-run`, which are the same work minus the downloading.

    A file that cannot be read, or that holds nothing recognisable, exits
    rather than starting a run that would download zero tracks and call it a
    success — the mistake is almost always a wrong path or a wrong column,
    and both are worth being told about immediately.
    """
    from .core import csv_source
    from .core.errors import MornyeError

    logger = logging.getLogger("mornye")
    try:
        document = await asyncio.to_thread(
            csv_source.read_rows, csv_path, delimiter=delimiter
        )
    except MornyeError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        raise SystemExit(2) from exc

    total_rows = len(document.rows)
    logger.info("[csv] %s: %d row(s) to find", document.path, total_rows)

    # A CSV of titles is one catalogue lookup per row, four at a time — a
    # 1875-row file is minutes of a silent terminal. The counter says how
    # far along it is and, separately, how many rows have actually matched,
    # because a run that is finding nothing is worth interrupting early.
    last_line = [0.0]

    def _report(done: int, total: int, found: int) -> None:
        now = time.monotonic()
        if done < total and (now - last_line[0]) < 1.0:
            return
        last_line[0] = now
        logger.info("[csv] matching %d/%d — %d found", done, total, found)

    resolution = await csv_source.resolve_rows(
        document.rows,
        document=document,
        min_score=min_score,
        concurrency=concurrency,
        on_progress=_report,
    )

    logger.info(
        "[csv] %d/%d row(s) matched, %d not found",
        len(resolution.resolved),
        total_rows,
        len(resolution.unresolved),
    )

    if unresolved_path and resolution.unresolved:
        try:
            csv_source.write_unresolved(unresolved_path, resolution.unresolved)
            logger.warning(
                "[csv] %d unmatched row(s) written to %s",
                len(resolution.unresolved),
                unresolved_path,
            )
        except MornyeError as exc:
            logger.error("[csv] %s", exc.message)

    return resolution


def _parse_ext_quality(values: list[str] | None) -> dict[str, str]:
    """``["amazon=ac4", "tidal=LOSSLESS"]`` → ``{"amazon": "ac4", ...}``."""
    choices: dict[str, str] = {}
    for item in values or []:
        service, sep, quality_id = str(item).partition("=")
        if not sep or not service.strip() or not quality_id.strip():
            print(
                f"Ignoring --ext-quality {item!r}: expected SERVICE=ID",
                file=sys.stderr,
            )
            continue
        choices[service.strip().removeprefix("ext:")] = quality_id.strip()
    return choices


def _ext_settings_command(show: str | None, assignments: list[str]) -> int:
    """``--ext-settings NAME`` lists an extension's settings and qualities;
    ``--ext-set NAME.KEY=VALUE`` (repeatable) validates and saves them.

    Returns the process exit code.
    """
    from .extensions.catalog import extension_id
    from .extensions.manager import ExtensionManager

    manager = ExtensionManager(auto_install_downloads=False)

    updates: dict[str, dict[str, str]] = {}
    for item in assignments:
        target, sep, value = str(item).partition("=")
        name, dot, key = target.partition(".")
        if not sep or not dot or not name or not key:
            print(
                f"Error: --ext-set expects NAME.KEY=VALUE, got {item!r}",
                file=sys.stderr,
            )
            return 2
        updates.setdefault(extension_id(name, manager), {})[key] = value

    for name, values in updates.items():
        try:
            manager.update_settings(name, values)
        except ValueError as e:
            print(f"Error ({name}): {e}", file=sys.stderr)
            return 1
        with contextlib.suppress(Exception):
            from .core.extension_enrichment import close_extension_provider

            close_extension_provider(name)
        print(f"Saved settings for {name}: {', '.join(sorted(values))}")

    if show is None:
        return 0

    ext = manager.get_installed(extension_id(show, manager))
    if ext is None:
        print(f"Error: extension '{show}' is not installed.", file=sys.stderr)
        return 1
    values = manager.load_settings(ext.name)
    print(f"{ext.display_name or ext.name} ({ext.name} v{ext.version}, {ext.runtime})")
    if not ext.settings_schema:
        print("  No settings.")
    for entry in ext.settings_schema:
        if entry["type"] == "button":
            print(f"  {entry['key']}  [action: {entry.get('action') or '-'}]")
            continue
        setting_value: Any = values.get(entry["key"], entry.get("default"))
        if entry.get("secret") and setting_value:
            setting_value = "(set)"
        choices = ""
        if entry["options"]:
            choices = "  {" + ", ".join(o["value"] for o in entry["options"]) + "}"
        print(f"  {entry['key']} = {setting_value!r}  ({entry['type']}){choices}")
        if entry.get("description"):
            print(f"      {entry['description']}")
    if ext.quality_options:
        print("Quality options (for --ext-quality):")
        for option in ext.quality_options:
            kind = f" [{option['kind']}]" if option.get("kind") else ""
            print(f"  {option['id']}{kind} — {option.get('label') or ''}")
    return 0


async def _run_download_async(
    url: str | list[str],
    *,
    output_dir: str,
    services: list[str],
    filename_format: str,
    use_track_numbers: bool,
    use_album_track_numbers: bool,
    use_artist_subfolders: bool,
    use_album_subfolders: bool,
    create_playlist_subfolders: bool,
    loop: int | None,
    quality: str,
    first_artist_only: bool,
    artist_separator: str | None = None,
    album_folder_year: bool = False,
    include_featuring: bool,
    log_level: int,
    output_path: str | None,
    allow_fallback: bool,
    embed_lyrics: bool,
    lyrics_providers: list[str],
    apple_lyrics_word_by_word: bool = True,
    enrich_metadata: bool,
    enrich_providers: list[str],
    qobuz_local_api_url: str | None,
    tidal_custom_api: str | None,
    track_max_retries: int,
    post_download_action: str,
    post_download_command: str,
    timeout_s: int | None,
    transcode_to: str | None = None,
    transcode_bitrate: str = "320k",
    transcode_keep_original: bool = False,
    dolby_to_ac3: bool = True,
    dolby_ac3_keep_original: bool = True,
    transcode_max_sample_rate: int = 0,
    transcode_max_bit_depth: int = 0,
    transcode_dither: str = "tpdf",
    playlist_urls: list[str] | None = None,
    csv_path: str | None = None,
    csv_min_score: float = 0.62,
    csv_concurrency: int = 4,
    csv_delimiter: str | None = None,
    csv_unresolved: str | None = None,
    m3u_format: str = "m3u8",
    library_scan_dirs: list[str] | None = None,
    max_concurrent_downloads: int = 2,
    metadata_delay_min_s: float = 0.0,
    metadata_delay_max_s: float = 0.0,
    provider_delay_min_s: float = 0.0,
    provider_delay_max_s: float = 0.0,
    auto_rate_limit_cooldown: bool = True,
    extension_quality: dict[str, str] | None = None,
    verify_hires: bool = False,
    redownload_fake_hires: bool = False,
    check_clean_edits: bool = False,
    save_lrc: bool = False,
    lrc_library_dir: str | None = None,
    save_canvas: bool = False,
    save_animated_artwork: bool | None = None,
    canvas_library_dir: str | None = None,
    canvas_providers: list[str] | None = None,
    resume: bool = True,
    post_download_hooks: list[str] | None = None,
    json_report: bool = False,
    library_type: str | None = None,
    library_url: str | None = None,
    library_token: str | None = None,
    library_user: str | None = None,
    write_m3u: str | None = None,
    notify: str | None = None,
    notify_url: str | None = None,
    notify_token: str | None = None,
    notify_chat_id: str = "",
    notify_on: str = "summary",
    smb_destination_id: str | None = None,
    animated_artwork_api_url: str | None = None,
) -> None:
    """Async bridge to MornyeDownloader, bypassing the synchronous
    `Mornye()` wrapper (which would do a nested `asyncio.run()` and
    fallirebbe).
    """
    logger = logging.getLogger("mornye")
    # With an output sink installed, something else owns the screen and has
    # already arranged to receive log records (see core/output_sink). Adding
    # a StreamHandler here would do two things wrong at once: write straight
    # to the terminal underneath that UI, and — via `propagate = False` —
    # cut off the handler the UI attached further up the chain.
    if not logger.handlers and not sink_active():
        # stderr under --json: stdout carries the report document and
        # nothing else, so the output stays pipeable into jq.
        handler = logging.StreamHandler(sys.stderr if json_report else sys.stdout)
        handler.setFormatter(
            _CleanConsoleFormatter("[%(levelname)s] %(name)s: %(message)s")
        )
        logger.addHandler(handler)
        logger.propagate = False
    logger.setLevel(log_level)

    # The report is just another post-download hook, so it observes exactly
    # the same per-track events a user-supplied --post-hook does.
    # The report backs three separate features now (--json, --write-m3u, and
    # the count in the library-rescan log line), so it is built whenever any
    # of them is on rather than for --json alone.
    notify_target = None
    if notify:
        from .core.notifiers import NotifierError, build_target, notify_hook

        try:
            notify_target = build_target(
                notify, notify_url, notify_token, notify_chat_id, notify_on
            )
        except NotifierError as exc:
            # Up front, before anything is downloaded: a notifier configured
            # wrongly is a typo to fix now, not something to discover after a
            # two-hour discography finishes and says nothing.
            logger.error("[notify] %s", exc)
            raise SystemExit(2) from exc

    # The report backs --json, --write-m3u, the count in the library-rescan
    # log line, and now the run-summary notification.
    report = (
        RunReport()
        if (json_report or write_m3u or (notify_on == "summary" and notify_target))
        else None
    )
    hooks: list = list(post_download_hooks or [])
    if report is not None:
        hooks.append(report)
    if notify_target is not None and notify_on != "summary":
        hooks.append(notify_hook(notify_target))

    # Every finished track is recorded durably, so quotas have something to
    # count and "have I already got this?" can be answered by ISRC rather
    # than by looking at the filesystem. See core/download_log.py.
    from .core.download_log import record_hook

    hooks.append(record_hook())

    smb_backend = None
    smb_staging_dir = None
    if smb_destination_id:
        if loop:
            raise SystemExit("--smb-destination cannot be combined with --loop.")
        if output_path:
            raise SystemExit(
                "--output-path cannot be combined with --smb-destination; "
                "use the destination subfolder and filename format."
            )
        from .core.network_destinations import (
            DESTINATIONS,
            create_backend,
            create_staging_directory,
        )

        profile = DESTINATIONS.get(smb_destination_id)
        if profile is None:
            raise SystemExit("The selected network destination was not found.")
        password = DESTINATIONS.credentials(profile)
        smb_backend = create_backend(profile, profile.username, password)
        smb_backend.test_connection()
        smb_staging_dir = create_staging_directory()
        output_dir = str(smb_staging_dir)

    deferred_hook_calls: list[tuple[Any, Any]] = []
    post_delivery_hooks = hooks
    if smb_backend is not None:

        async def defer_post_download_hook(result: Any, metadata: Any) -> None:
            deferred_hook_calls.append((result, metadata))

        hooks = [defer_post_download_hook]

    opts = DownloadOptions(
        output_dir=output_dir,
        services=services,
        filename_format=filename_format,
        use_track_numbers=use_track_numbers,
        use_album_track_numbers=use_album_track_numbers,
        use_artist_subfolders=use_artist_subfolders,
        allow_fallback=allow_fallback,
        use_album_subfolders=use_album_subfolders,
        album_folder_year=album_folder_year,
        create_playlist_subfolders=create_playlist_subfolders,
        library_scan_dirs=library_scan_dirs_from(library_scan_dirs),
        quality=quality,
        extension_quality=dict(extension_quality or {}),
        first_artist_only=first_artist_only,
        artist_separator=artist_separator,
        output_path=output_path,
        embed_lyrics=embed_lyrics,
        lyrics_providers=lyrics_providers,
        apple_lyrics_word_by_word=apple_lyrics_word_by_word,
        enrich_metadata=enrich_metadata,
        enrich_providers=enrich_providers,
        qobuz_local_api_url=qobuz_local_api_url,
        track_max_retries=track_max_retries,
        post_download_action=(
            "none" if smb_backend is not None else post_download_action
        ),
        post_download_command=post_download_command,
        tidal_custom_api=tidal_custom_api,
        timeout_s=timeout_s,
        transcode_to=transcode_to,
        transcode_bitrate=transcode_bitrate,
        transcode_keep_original=transcode_keep_original,
        dolby_to_ac3=dolby_to_ac3,
        dolby_ac3_keep_original=dolby_ac3_keep_original,
        transcode_max_sample_rate=transcode_max_sample_rate,
        transcode_max_bit_depth=transcode_max_bit_depth,
        transcode_dither=transcode_dither,
        max_concurrent_downloads=max(1, max_concurrent_downloads),
        metadata_delay_min_s=metadata_delay_min_s,
        metadata_delay_max_s=metadata_delay_max_s,
        provider_delay_min_s=provider_delay_min_s,
        provider_delay_max_s=provider_delay_max_s,
        auto_rate_limit_cooldown=auto_rate_limit_cooldown,
        verify_hires=verify_hires,
        redownload_fake_hires=redownload_fake_hires,
        check_clean_edits=check_clean_edits,
        save_lrc=save_lrc,
        lrc_library_dir=lrc_library_dir,
        save_canvas=save_canvas,
        save_animated_artwork=(
            animated_artworks_enabled_by_default()
            if save_animated_artwork is None
            else save_animated_artwork
        ),
        animated_artwork_api_url=animated_artwork_api_url or artwork_api_url(),
        canvas_library_dir=canvas_library_dir,
        canvas_providers=canvas_providers or ["spotify", "paxsenix"],
        resume=resume,
        post_download_hooks=hooks,
    )

    try:
        if csv_path:
            adapter = _legacy_adapter(opts)
            # Resolved here rather than inside run_csv_async so the report
            # file (--csv-unresolved) is written even when the download that
            # follows is interrupted: the rows that need fixing are the part
            # of the run the user can act on.
            resolution = await _resolve_csv_async(
                csv_path,
                delimiter=csv_delimiter,
                min_score=csv_min_score,
                concurrency=csv_concurrency,
                unresolved_path=csv_unresolved,
            )
            if loop:
                logger.warning(
                    "--loop is ignored with --csv: run the command again to "
                    "retry what failed.",
                )
            if playlist_urls:
                logger.warning(
                    "--playlist is ignored with --csv: run it separately to "
                    "sync those playlists.",
                )
            await adapter.run_csv_async(
                csv_path,
                resolution=resolution,
                m3u_format=m3u_format,
                min_score=csv_min_score,
                resolve_concurrency=csv_concurrency,
            )
        elif playlist_urls:
            adapter = _legacy_adapter(opts)
            if loop:
                logger.warning(
                    "--loop is ignored with --playlist: run the command again "
                    "to sync the playlists.",
                )
            await adapter.run_playlists_async(playlist_urls, m3u_format=m3u_format)
        else:
            if loop:
                adapter = _legacy_adapter(opts)
                await adapter.run_async(url, loop_minutes=loop)
            else:
                from .application.metadata_service import MetadataService

                service = DownloadService(
                    provider_executor=LegacyDownloadAdapter.from_options(opts),
                    # Real metadata, not the compatibility stub (see app.py).
                    metadata_service=MetadataService(compatibility_fallback=False),
                )
                await service.download(
                    DownloadRequest(
                        sources=[url] if isinstance(url, str) else list(url),
                        config=MornyeConfig.from_legacy_options(opts),
                    )
                )
        if smb_backend is not None and smb_staging_dir is not None:
            logger.info(
                "Delivering completed files to the selected network destination."
            )
            staged_files = sorted(
                path for path in smb_staging_dir.rglob("*") if path.is_file()
            )
            remote_paths = smb_backend.upload_tree(
                smb_staging_dir,
                progress=lambda name, sent, total: logger.info(
                    "Network transfer %s: %d/%d bytes", name, sent, total
                ),
            )
            remote_by_local = dict(zip(staged_files, remote_paths, strict=True))
            for result, _metadata in deferred_hook_calls:
                if result.success and not result.skipped:
                    if not result.file_path:
                        from .core.network_destinations import DestinationError

                        raise DestinationError(
                            "A completed file has no staged path; "
                            "the staged files were retained."
                        )
                    remote_path = remote_by_local.get(Path(result.file_path))
                    if remote_path is None:
                        from .core.network_destinations import DestinationError

                        raise DestinationError(
                            "A completed file was not found in network staging; "
                            "the staged files were retained."
                        )
                    result.file_path = remote_path

            from .core.hooks import run_hooks

            for result, metadata in deferred_hook_calls:
                await run_hooks(post_delivery_hooks, result, metadata)

            if post_download_action != "none":
                from .application.batch_finalizer import BatchFinalizer

                opts.post_download_action = post_download_action
                failed_count = sum(
                    not result.success for result, _metadata in deferred_hook_calls
                )
                skipped_count = sum(
                    result.skipped for result, _metadata in deferred_hook_calls
                )
                await BatchFinalizer(
                    opts,
                    {},
                    [("", "", "", "")] * failed_count,
                    [("", "")] * skipped_count,
                    len(deferred_hook_calls),
                ).execute_post_action(smb_backend.root)

            import shutil

            shutil.rmtree(smb_staging_dir)
            logger.info("Network delivery completed and verified.")
    except KeyboardInterrupt:
        if smb_staging_dir is not None and smb_staging_dir.exists():
            logger.warning(
                "Network transfer was interrupted; staged files remain at %s",
                smb_staging_dir,
            )
    except Exception as e:
        logging.getLogger("mornye").exception(
            "Critical error during execution: %s",
            e,
        )
        if smb_staging_dir is not None and smb_staging_dir.exists():
            logger.error(
                "Staged files were retained for retry at %s (id: %s)",
                smb_staging_dir.parent,
                smb_staging_dir.name.removeprefix("delivery-"),
            )
    finally:
        # All three run in `finally` so an interrupted run still writes the
        # playlist for what it did fetch, still tells the library server, and
        # still emits a valid document. A script parsing this should never
        # have to distinguish "no JSON" from "no tracks".
        if write_m3u and report is not None:
            await _write_run_m3u_async(report, write_m3u)

        if library_type and library_url:
            await _notify_library_async(
                library_type, library_url, library_token, library_user
            )

        if notify_target is not None and notify_on == "summary" and report is not None:
            from .core.notifiers import notify_run_summary

            await notify_run_summary(notify_target, report)

        if json_report and report is not None:
            print(report.to_json(), flush=True)


def _split_positionals(args: argparse.Namespace) -> tuple[list[str], str | None]:
    """Splits the positional arguments between playlist URLs and destination.

    Without ``--playlist`` nothing changes: ``URL DEST``. With it the
    destination is the only positional the user has to give
    (``mornye -p URL1 -p URL2 DEST``), while a first playlist passed
    positionally (``mornye URL DEST -p URL2``) still works.
    """
    playlists = list(args.playlists or [])
    if not playlists:
        return [], args.output_dir
    if args.url and args.output_dir:
        playlists.insert(0, args.url)
        return playlists, args.output_dir
    return playlists, args.output_dir or args.url


async def run_download_from_cfg(
    cfg: dict,
    log_level: int,
    *,
    finish_event: threading.Event | None = None,
) -> None:
    """Runs one guided-mode configuration, `--loop`/`--watch` included.

    The single place a `cfg` dict becomes a download. Both guided frontends
    call it — the wizard and the TUI — because the alternative is two copies
    of a forty-argument call, and the second copy is the one that stops
    getting new flags. `tests/test_tui_config_state.py` reads the keys out of
    this function to check the TUI still produces all of them.

    Guided mode continues to flow through the application-layer service and the
    legacy adapter boundary so the actual provider execution remains behind the
    same compatibility seam used by the CLI and client entry points.
    """

    def _as_source_list(value: str | list[str]) -> list[str]:
        return [value] if isinstance(value, str) else list(value)

    async def _run_once() -> None:
        opts = DownloadOptions(
            output_dir=cfg["output_dir"],
            services=cfg.get("services") or ["ext:tidal-web"],
            filename_format=cfg.get("filename_format", "{title} - {artist}"),
            use_track_numbers=cfg.get("use_track_numbers", False),
            use_album_track_numbers=cfg.get("use_album_track_numbers", False),
            use_artist_subfolders=cfg.get("use_artist_subfolders", False),
            use_album_subfolders=cfg.get("use_album_subfolders", False),
            album_folder_year=cfg.get("album_folder_year", False),
            create_playlist_subfolders=cfg.get("create_playlist_subfolders", True),
            library_scan_dirs=library_scan_dirs_from(cfg.get("library_scan_dirs")),
            quality=cfg.get("quality", "LOSSLESS"),
            first_artist_only=cfg.get("first_artist_only", False),
            artist_separator=cfg.get("artist_separator"),
            include_featuring=cfg.get("include_featuring", True),
            output_path=cfg.get("output_path"),
            allow_fallback=cfg.get("allow_fallback", True),
            embed_lyrics=cfg.get("embed_lyrics", True),
            lyrics_providers=cfg.get("lyrics_providers") or ["spotify", "apple"],
            apple_lyrics_word_by_word=cfg.get("apple_lyrics_word_by_word", True),
            save_lrc=cfg.get("save_lrc", False),
            lrc_library_dir=cfg.get("lrc_library_dir") or None,
            save_canvas=cfg.get("save_canvas", False),
            save_animated_artwork=cfg.get(
                "save_animated_artwork",
                animated_artworks_enabled_by_default(),
            ),
            canvas_library_dir=cfg.get("canvas_library_dir") or None,
            canvas_providers=cfg.get("canvas_providers") or ["spotify", "paxsenix"],
            enrich_metadata=cfg.get("enrich_metadata", True),
            enrich_providers=cfg.get("enrich_providers") or ["deezer", "apple"],
            qobuz_local_api_url=cfg.get("qobuz_local_api_url"),
            tidal_custom_api=cfg.get("tidal_custom_api") or None,
            track_max_retries=cfg.get("track_max_retries", 0),
            post_download_action=cfg.get("post_download_action", "none"),
            post_download_command=cfg.get("post_download_command", ""),
            resume=cfg.get("resume", True),
            post_download_hooks=cfg.get("post_download_hooks", []),
            timeout_s=cfg.get("timeout_s"),
            finish_event=finish_event,
            transcode_to=cfg.get("transcode_to"),
            transcode_bitrate=cfg.get("transcode_bitrate", "320k"),
            transcode_keep_original=cfg.get("transcode_keep_original", False),
            dolby_to_ac3=cfg.get("dolby_to_ac3", True),
            dolby_ac3_keep_original=cfg.get("dolby_ac3_keep_original", True),
            transcode_max_sample_rate=cfg.get("transcode_max_sample_rate", 0),
            transcode_max_bit_depth=cfg.get("transcode_max_bit_depth", 0),
            transcode_dither=cfg.get("transcode_dither", "tpdf"),
            max_concurrent_downloads=cfg.get("max_concurrent_downloads", 2),
            metadata_delay_min_s=cfg.get("metadata_delay_min_s", 0.0),
            metadata_delay_max_s=cfg.get("metadata_delay_max_s", 0.0),
            provider_delay_min_s=cfg.get("provider_delay_min_s", 0.0),
            provider_delay_max_s=cfg.get("provider_delay_max_s", 0.0),
            auto_rate_limit_cooldown=cfg.get("auto_rate_limit_cooldown", True),
            extension_quality=dict(cfg.get("extension_quality") or {}),
            verify_hires=cfg.get("verify_hires", False),
            redownload_fake_hires=cfg.get("redownload_fake_hires", False),
            check_clean_edits=cfg.get("check_clean_edits", False),
        )
        request = DownloadRequest(
            sources=_as_source_list(cfg["url"]),
            config=MornyeConfig.from_legacy_options(opts),
        )
        service = DownloadService.from_legacy_options(opts)
        await service.download(request)

    await _run_once()

    if cfg.get("watch"):
        await watch_forever(_run_once, cfg["watch"])


def _cli_gui() -> None:
    """The --gui command, as amain runs it (split out of amain, M2)."""
    from .app import run_gui

    run_gui()


async def _cli_tui() -> None:
    """The --tui, --interactive command, as amain runs it (split out of amain, M2)."""
    from .core.ffmpeg_check import print_ffmpeg_warning
    from .core.node_check import print_node_warning

    if "--interactive" in sys.argv and "--tui" not in sys.argv:
        # A warning rather than a silent redirect: the two are not the
        # same shape, and somebody driving the wizard from a script
        # deserves to be told before the screen changes under them.
        warnings.warn(
            "--interactive is deprecated and now opens --tui, the "
            "terminal UI. It will be removed in a future release; use "
            "--tui, or the command line for a scripted run.",
            DeprecationWarning,
            stacklevel=2,
        )
        print(
            "--interactive now opens the terminal UI (--tui). "
            "For a scripted or piped run, use the command line instead: "
            "mornye --help",
            file=sys.stderr,
        )

    print_ffmpeg_warning()
    print_node_warning()

    from .tui.app import run_tui_async

    await run_tui_async(min_trust_tier=_early_min_trust_from_argv())
    return


#: Download flags `mornye --web` also honours, as (flag, setting, kind).
#: The web server takes its settings from the page, so these used to be
#: parsed by nobody under --web and silently dropped (issue #301). They are
#: handed on as MORNYE_<SETTING>, which the server already reads for every
#: setting the page does not send (core/env_settings.py).
_WEB_DOWNLOAD_FLAGS: tuple[tuple[str, str, str], ...] = (
    ("--save-lrc", "save_lrc", "flag"),
    ("--lrc-dir", "lrc_library_dir", "value"),
    ("--save-canvas", "save_canvas", "flag"),
    ("--canvas-dir", "canvas_library_dir", "value"),
    ("--canvas-providers", "canvas_providers", "list"),
)


def _apply_web_download_flags(
    argv: list[str], environ: dict[str, str] | None = None
) -> dict[str, str]:
    """Copy the download flags given alongside --web into the environment.

    A variable the container already sets wins over the flag only when the
    flag is absent: an explicit flag on the command line is the newer word.
    Returns what was set, for logging and tests.
    """
    from .core.env_settings import env_name

    target = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag, setting, kind in _WEB_DOWNLOAD_FLAGS:
        if kind == "flag":
            parser.add_argument(flag, dest=setting, action="store_true", default=None)
        elif kind == "list":
            parser.add_argument(flag, dest=setting, nargs="+", default=None)
        else:
            parser.add_argument(flag, dest=setting, default=None)
    parsed, _ = parser.parse_known_args(argv)
    applied: dict[str, str] = {}
    for _flag, setting, kind in _WEB_DOWNLOAD_FLAGS:
        value = getattr(parsed, setting)
        if value is None:
            continue
        if kind == "flag":
            text = "true"
        elif kind == "list":
            text = ",".join(str(v) for v in value)
        else:
            text = str(value)
        target[env_name(setting)] = text
        applied[env_name(setting)] = text
    return applied


async def _cli_web() -> None:
    """The --web command, as amain runs it (split out of amain, M2)."""
    # --host/--port need the parsed args (argparse), not a raw sys.argv
    # scan like the flags above, since they take a value.
    # allow_abbrev=False is load-bearing, not tidiness: argparse expands
    # unambiguous prefixes by default, and `--web` — the flag that got us
    # into this branch and is therefore always present — is a prefix of
    # both --web-token and --web-multiuser. With abbreviation on, argparse
    # calls that ambiguous and exits(2), so plain `mornye --web` could
    # never start the server at all.
    web_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    web_parser.add_argument("--host", default="127.0.0.1")
    web_parser.add_argument("--port", type=int, default=8000)
    web_parser.add_argument("--web-token", dest="token", default=None)
    web_parser.add_argument("--web-multiuser", dest="multiuser", action="store_true")
    web_args, _ = web_parser.parse_known_args(sys.argv[1:])
    _apply_web_download_flags(sys.argv[1:])

    try:
        from .webapp import resolve_web_token
        from .webapp import run_async as run_web
    except ImportError as exc:
        # webapp.py imports FastAPI at module level. FastAPI and uvicorn
        # are base dependencies now — they used to sit in a `web` extra,
        # which meant `pip install Mornye && mornye --web` died on
        # an ImportError — so reaching here means a broken environment
        # rather than a missing extra. Say so instead of handing over a
        # bare traceback.
        print(
            f"--web could not import its server dependencies ({exc}).\n"
            "FastAPI and uvicorn ship with Mornye, so this environment "
            "looks incomplete. Try:\n"
            "    pip install --force-reinstall fastapi 'uvicorn[standard]'",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    await run_web(
        host=web_args.host,
        port=web_args.port,
        token=resolve_web_token(web_args.token),
        multiuser=web_args.multiuser,
    )


def _cli_web_user_add() -> None:
    """The --web-user-add command, as amain runs it (split out of amain, M2)."""
    user_parser = argparse.ArgumentParser(add_help=False)
    user_parser.add_argument(
        "--web-user-add", dest="creds", nargs=2, metavar=("USERNAME", "PASSWORD")
    )
    user_parser.add_argument(
        "--role",
        choices=list(WEB_USER_ROLES),
        default="user",
        help="'admin' may see instance-wide metrics and manage other "
        "accounts' quotas; 'user' (default) may not.",
    )
    user_parser.add_argument(
        "--daily-tracks",
        type=int,
        default=0,
        help="Tracks this account may download per rolling 24h. "
        "0 (default) is unlimited.",
    )
    user_parser.add_argument(
        "--daily-mb",
        type=int,
        default=0,
        help="Megabytes per rolling 24h. 0 (default) is unlimited.",
    )
    user_args, _ = user_parser.parse_known_args(sys.argv[1:])

    from .core.web_users import WebUserError, create_user

    try:
        create_user(
            *user_args.creds,
            role=user_args.role,
            daily_track_quota=user_args.daily_tracks,
            daily_byte_quota=user_args.daily_mb * 1024 * 1024,
        )
    except WebUserError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Web user '{user_args.creds[0]}' created ({user_args.role}).")
    return


def _cli_web_user_quota() -> None:
    """The --web-user-quota command, as amain runs it (split out of amain, M2)."""
    quota_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    quota_parser.add_argument("--web-user-quota", dest="username", metavar="USERNAME")
    quota_parser.add_argument("--daily-tracks", type=int, default=None)
    quota_parser.add_argument("--daily-mb", type=int, default=None)
    quota_args, _ = quota_parser.parse_known_args(sys.argv[1:])

    from .core.web_users import quota_usage, set_quota

    updated = set_quota(
        quota_args.username,
        daily_track_quota=quota_args.daily_tracks,
        daily_byte_quota=(
            None if quota_args.daily_mb is None else quota_args.daily_mb * 1024 * 1024
        ),
    )
    if not updated:
        print(f"No web user named '{quota_args.username}'.", file=sys.stderr)
        sys.exit(1)
    usage = quota_usage(quota_args.username)
    print(
        f"{quota_args.username}: "
        f"{usage['tracks_used']}/{usage['tracks_limit'] or '∞'} tracks, "
        f"{usage['bytes_used'] // (1024 * 1024)}/"
        f"{(usage['bytes_limit'] // (1024 * 1024)) if usage['bytes_limit'] else '∞'}"
        f" MB in the last {int(usage['window_hours'])}h."
    )


def _cli_web_user_role() -> None:
    """The --web-user-role command, as amain runs it (split out of amain, M2)."""
    role_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    role_parser.add_argument(
        "--web-user-role",
        dest="pair",
        nargs=2,
        metavar=("USERNAME", "ROLE"),
    )
    role_args, _ = role_parser.parse_known_args(sys.argv[1:])

    from .core.web_users import WebUserError, set_role

    try:
        updated = set_role(*role_args.pair)
    except WebUserError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(
        f"'{role_args.pair[0]}' is now {role_args.pair[1]}."
        if updated
        else f"No web user named '{role_args.pair[0]}'."
    )
    return


def _cli_web_user_remove() -> None:
    """The --web-user-remove command, as amain runs it (split out of amain, M2)."""
    user_rm_parser = argparse.ArgumentParser(add_help=False)
    user_rm_parser.add_argument(
        "--web-user-remove", dest="username", metavar="USERNAME"
    )
    user_rm_args, _ = user_rm_parser.parse_known_args(sys.argv[1:])

    from .core.web_users import delete_user

    found = delete_user(user_rm_args.username)
    print(
        f"Web user '{user_rm_args.username}' removed."
        if found
        else f"No web user named '{user_rm_args.username}'."
    )


async def _cli_stats() -> None:
    """The --stats command, as amain runs it (split out of amain, M2)."""
    from .core import stats

    # allow_abbrev=False: "--stats" is a prefix of every other flag in
    # this group, and argparse would rather exit(2) than guess.
    stats_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    stats_parser.add_argument("--stats", action="store_true")
    stats_parser.add_argument(
        "--stats-year", dest="year", type=int, default=None, metavar="YYYY"
    )
    stats_parser.add_argument(
        "--stats-days", dest="days", type=int, default=None, metavar="N"
    )
    stats_parser.add_argument(
        "--stats-user", dest="owner", default=None, metavar="USERNAME"
    )
    stats_parser.add_argument(
        "--stats-top", dest="top", type=int, default=stats.DEFAULT_TOP
    )
    stats_parser.add_argument("--json", dest="as_json", action="store_true")
    stats_args, _ = stats_parser.parse_known_args(sys.argv[1:])

    window = stats.parse_window(year=stats_args.year, days=stats_args.days)
    document = await asyncio.to_thread(
        stats.wrapped,
        owner=stats_args.owner,
        window=window,
        top=max(1, stats_args.top),
    )
    print(
        json.dumps(document, indent=2)
        if stats_args.as_json
        else stats.format_wrapped(document)
    )
    return


def _cli_cache_stats() -> None:
    """The --cache-stats command, as amain runs it (split out of amain, M2)."""
    from .core import cache_admin

    cache_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    cache_parser.add_argument("--cache-stats", action="store_true")
    cache_parser.add_argument("--cache-prune", action="store_true")
    cache_parser.add_argument("--cache-clear", action="store_true")
    cache_parser.add_argument(
        "--cache-max-age-days",
        type=float,
        default=cache_admin.DEFAULT_MAX_AGE_S / 86400,
    )
    cache_parser.add_argument("--dry-run", action="store_true")
    cache_parser.add_argument("--json", dest="as_json", action="store_true")
    cache_args, _ = cache_parser.parse_known_args(sys.argv[1:])

    if cache_args.cache_clear:
        result = cache_admin.clear(dry_run=cache_args.dry_run)
        if cache_args.as_json:
            print(cache_admin.to_json(result))
        else:
            verb = "Would remove" if result["dry_run"] else "Removed"
            items = ", ".join(result["removed"]) or "nothing"
            print(f"{verb}: {items}")
            print(f"Freed: {cache_admin.human_bytes(result['freed_bytes'])}")
            if result["preserved"]:
                print(f"Kept (configuration): {', '.join(result['preserved'])}")
    elif cache_args.cache_prune:
        # --cache-max-age-days is a float, so argparse happily accepts
        # -1, nan and inf; prune() rejects them rather than silently
        # deleting everything or nothing. A bad flag value is a usage
        # error, so report it the way argparse reports every other one
        # (message on stderr, exit 2) instead of a traceback.
        try:
            result = cache_admin.prune(
                max_age_s=cache_args.cache_max_age_days * 86400,
                dry_run=cache_args.dry_run,
            )
        except ValueError as exc:
            cache_parser.error(str(exc))
        if cache_args.as_json:
            print(cache_admin.to_json(result))
        else:
            verb = "Would remove" if result["dry_run"] else "Removed"
            print(
                f"{verb} {result['removed_files']} cached response(s), "
                f"{cache_admin.human_bytes(result['freed_bytes'])}"
            )
    else:
        data = cache_admin.stats()
        print(
            cache_admin.to_json(data)
            if cache_args.as_json
            else cache_admin.format_stats(data)
        )


def _cli_web_user_list() -> None:
    """The --web-user-list command, as amain runs it (split out of amain, M2)."""
    from .core.web_users import list_users

    users = list_users()
    if not users:
        print("No web users configured.")
        return
    for user in users:
        tracks = user["daily_track_quota"] or "∞"
        size = (
            f"{user['daily_byte_quota'] // (1024 * 1024)} MB"
            if user["daily_byte_quota"]
            else "∞"
        )
        print(f"{user['username']}  [{user['role']}]  {tracks} tracks/day, {size}/day")
    return


def _cli_signed_sessions() -> None:
    """The  command, as amain runs it (split out of amain, M2)."""
    # allow_abbrev=False: otherwise a bare --signed-sessions is an
    # "ambiguous option" between the other two.
    # --signed-sessions is declared too, so a malformed "--signed-sessions=x"
    # errors out instead of silently listing.
    ss_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ss_parser.add_argument("--signed-sessions", action="store_true")
    ss_parser.add_argument("--signed-sessions-clear", default=None)
    ss_parser.add_argument("--signed-sessions-prune", action="store_true")
    ss_args, _ = ss_parser.parse_known_args(sys.argv[1:])

    from .core import signed_session_status as sss

    if ss_args.signed_sessions_clear is not None:
        if not sss.clear_signed_session(ss_args.signed_sessions_clear):
            print(f"No signed session with key '{ss_args.signed_sessions_clear}'.")
            sys.exit(1)
        print(f"Cleared {ss_args.signed_sessions_clear}.")
    if ss_args.signed_sessions_prune:
        removed = sss.prune_orphaned_sessions()
        print(
            f"Removed {len(removed)} orphaned session file(s)"
            + (": " + ", ".join(removed) if removed else ".")
        )
    if ss_args.signed_sessions_clear is not None or ss_args.signed_sessions_prune:
        print()
    sss.print_signed_sessions_report(sss.list_signed_sessions())


async def _cli_health_check() -> None:
    """The --health-check command, as amain runs it (split out of amain, M2)."""
    # --lyrics-providers narrows which servers get probed, same as for
    # --host/--port above: needs the parsed value, not a raw sys.argv scan.
    hc_parser = argparse.ArgumentParser(add_help=False)
    hc_parser.add_argument("--lyrics-providers", nargs="+", default=None)
    hc_args, _ = hc_parser.parse_known_args(sys.argv[1:])

    from .core.health_check import (
        print_extension_health_report,
        print_health_report,
        run_extension_health_check,
        run_health_check,
    )

    # The extensions' own checks first: they are what downloads need.
    extension_rows = await run_extension_health_check()
    if extension_rows:
        print("Extensions:")
        print_extension_health_report(extension_rows)
        print("Lyrics:")
    results = await run_health_check(
        _drop_retired_lyrics_providers(hc_args.lyrics_providers or []) or None
    )
    print_health_report(results)
    if not all(r.ok for r in results) or not all(row["ok"] for row in extension_rows):
        sys.exit(1)
    return


def _cli_ext_settings() -> None:
    """The --ext-settings, --ext-set command, as amain runs it (split out of amain, M2)."""
    settings_parser = argparse.ArgumentParser(add_help=False)
    settings_parser.add_argument("--ext-settings", dest="show", default=None)
    settings_parser.add_argument(
        "--ext-set", dest="assignments", action="append", default=[]
    )
    settings_args, _ = settings_parser.parse_known_args(sys.argv[1:])
    sys.exit(_ext_settings_command(settings_args.show, settings_args.assignments))


def _cli_ext_scaffold() -> None:
    """The --ext-scaffold command, as amain runs it (split out of amain, M2)."""
    scaffold_parser = argparse.ArgumentParser(add_help=False)
    scaffold_parser.add_argument("--ext-scaffold", dest="name", required=True)
    scaffold_parser.add_argument(
        "--runtime", choices=["python", "javascript"], default="python"
    )
    scaffold_parser.add_argument("--output-dir", default=None)
    scaffold_args, _ = scaffold_parser.parse_known_args(sys.argv[1:])

    from .tools.ext_scaffold import scaffold_extension

    try:
        target = scaffold_extension(
            scaffold_args.name,
            runtime=scaffold_args.runtime,
            output_dir=scaffold_args.output_dir,
        )
    except (ValueError, FileExistsError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Created {scaffold_args.runtime} extension skeleton at: {target}")
    print(f"Next: see {target / 'README.md'}")


def _cli_ext_dry_run() -> None:
    """The --ext-dry-run command, as amain runs it (split out of amain, M2)."""
    dryrun_parser = argparse.ArgumentParser(add_help=False)
    dryrun_parser.add_argument("--ext-dry-run", dest="path", required=True)
    dryrun_args, _ = dryrun_parser.parse_known_args(sys.argv[1:])

    from .tools.ext_dryrun import dry_run

    report = dry_run(dryrun_args.path)
    print(report.summary())
    if not report.passed:
        sys.exit(1)
    return


def _cli_wait_for_cloakbrowser() -> None:
    """Installing a Flacora extension starts CloakBrowser's download in the
    background; a command that exits right after would cut it off, so the
    CLI waits for it here (Ctrl+C skips: the next install or run resumes)."""
    from .extensions import cloakbrowser

    current = cloakbrowser.status()
    if current["state"] == "installing":
        print("Downloading CloakBrowser for Flacora extensions (Ctrl+C to skip)...")
        shown = -1
        try:
            while cloakbrowser.wait(5.0):
                percent = cloakbrowser.status()["progress"]
                if percent // 10 != shown // 10:
                    print(f"  {percent}%", flush=True)
                    shown = percent
        except KeyboardInterrupt:
            print(
                "\nSkipped: CloakBrowser installs with the next Flacora install or run."
            )
            return
        current = cloakbrowser.status()
    if current["state"] == "installed":
        print(f"CloakBrowser: {current['path']}")
    elif current["state"] in ("failed", "unsupported"):
        print(f"CloakBrowser could not be installed: {current['error']}")


def _cli_flacora() -> None:
    """--flacora-install/-list/-remove/-set/-enable/-disable: manage Flacora extensions."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--flacora-install", dest="install", action="extend", nargs="+", default=[]
    )
    parser.add_argument("--flacora-list", dest="list", action="store_true")
    parser.add_argument("--flacora-remove", dest="remove", default=None)
    parser.add_argument(
        "--flacora-set",
        dest="assign",
        nargs=2,
        metavar=("ID", "KEY=VALUE"),
        default=None,
    )
    args, _ = parser.parse_known_args(sys.argv[1:])

    from .extensions import flacora

    status = 0
    try:
        for package in args.install:
            # One bad package does not stop the others.
            try:
                installed = flacora.install_package(package)
            except (flacora.FlacoraError, OSError) as e:
                print(f"Not installed: {package}: {e}", file=sys.stderr)
                status = 1
                continue
            m = installed.manifest
            problem = flacora.status_problem(installed)
            print(f"Installed {m.name} {m.version}: {flacora.usage(installed)}")
            if m.is_lookup:
                flag = (
                    "--lyrics-providers" if m.kind == "lyrics" else "--enrich-providers"
                )
                print(f"  Use it with {flag} ... {flacora.LOOKUP_PREFIX}{m.id}")
            if problem:
                print(f"  Not usable here: {problem}")
        if args.install:
            _cli_wait_for_cloakbrowser()
        if args.remove:
            if flacora.remove(args.remove):
                print(f"Removed {args.remove}")
            else:
                print(
                    f"Error: Flacora extension {args.remove!r} is not installed",
                    file=sys.stderr,
                )
                status = 1
        if args.assign:
            ext_id, assignment = args.assign
            key, sep, value = assignment.partition("=")
            if not sep:
                raise flacora.FlacoraError("use --flacora-set ID KEY=VALUE")
            flacora.save_option_pick(ext_id, key.strip(), value.strip())
            print(f"{ext_id}: {key.strip()} = {value.strip()}")
    except (OSError, flacora.FlacoraError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    acted = args.install or args.remove or args.assign
    if args.list or not acted:
        installed_all = flacora.load_installed()
        if not installed_all:
            print("No Flacora extensions installed (--flacora-install FILE.fext).")
        for installed in installed_all:
            m = installed.manifest
            problem = flacora.status_problem(installed)
            state = flacora.usage(installed) if problem is None else problem
            print(f"{m.id:24} {m.name} {m.version} [{m.kind}] — {state}")
            if m.services:
                print(f"    services: {', '.join(m.services)}")
            picks = flacora.load_option_picks(m.id)
            for option in m.options:
                if option.is_quality:
                    print(f"    {option.key}: follows the download quality setting")
                    continue
                current = picks.get(option.key) or option.default_value()
                values = "/".join(c.value for c in option.choices)
                print(f"    {option.key} = {current}  ({values})")
    sys.exit(status)


def _cli_trust_key_add() -> None:
    """The --trust-key-add command, as amain runs it (split out of amain, M2)."""
    trust_parser = argparse.ArgumentParser(add_help=False)
    trust_parser.add_argument(
        "--trust-key-add", dest="key", nargs=2, metavar=("NAME", "PUBLIC_KEY_B64")
    )
    trust_args, _ = trust_parser.parse_known_args(sys.argv[1:])

    from .extensions.trust import TrustKeyError, add_trusted_key

    try:
        add_trusted_key(*trust_args.key)
    except TrustKeyError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Trusted key '{trust_args.key[0]}' added.")


def _cli_trust_key_remove() -> None:
    """The --trust-key-remove command, as amain runs it (split out of amain, M2)."""
    trust_rm_parser = argparse.ArgumentParser(add_help=False)
    trust_rm_parser.add_argument("--trust-key-remove", dest="name", metavar="NAME")
    trust_rm_args, _ = trust_rm_parser.parse_known_args(sys.argv[1:])

    from .extensions.trust import remove_trusted_key

    found = remove_trusted_key(trust_rm_args.name)
    print(
        f"Trusted key '{trust_rm_args.name}' removed."
        if found
        else f"No trusted key named '{trust_rm_args.name}'."
    )
    return


def _cli_trust_key_list() -> None:
    """The --trust-key-list command, as amain runs it (split out of amain, M2)."""
    # Names only, by construction: signer_names() never returns key
    # material, so this listing cannot print any. Read trusted_keys.json
    # directly if you need the public key bytes.
    #
    # Labelled `signer-N` rather than `key-N` because what is on the line
    # is the label you chose when adding the key, not the key.
    from .extensions.trust import signer_names

    names = signer_names()
    if not names:
        print("No trusted keys configured.")
    for idx, name in enumerate(names, start=1):
        print(f"signer-{idx}: {name or '(unnamed)'}")


async def _cli_split_cue() -> None:
    """The --split-cue command, as amain runs it (split out of amain, M2)."""
    # Single-file album + .cue → one file per track (core/cue_split.py).
    # The source is never modified; existing outputs are kept unless
    # --cue-overwrite is given.
    cue_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    cue_parser.add_argument("--split-cue", dest="path", required=True)
    cue_parser.add_argument("--cue-output", dest="output_dir", default=None)
    cue_parser.add_argument(
        "--cue-format", dest="fmt", default="flac", choices=["flac", "alac", "wav"]
    )
    cue_parser.add_argument("--cue-encoding", dest="encoding", default=None)
    cue_parser.add_argument("--cue-overwrite", dest="overwrite", action="store_true")
    cue_parser.add_argument("--cue-dry-run", dest="dry_run", action="store_true")
    cue_parser.add_argument("--no-recursive", dest="recursive", action="store_false")
    cue_parser.add_argument("--json", dest="as_json", action="store_true")
    cue_args, _ = cue_parser.parse_known_args(sys.argv[1:])

    from .tools.cue_split_cli import run_async as run_cue_split_async

    sys.exit(
        await run_cue_split_async(
            cue_args.path,
            output_dir=cue_args.output_dir,
            fmt=cue_args.fmt,
            encoding=cue_args.encoding,
            overwrite=cue_args.overwrite,
            dry_run=cue_args.dry_run,
            recursive=cue_args.recursive,
            as_json=cue_args.as_json,
        )
    )


def _cli_dedup_restore() -> None:
    """The --dedup-restore command, as amain runs it (split out of amain, M2)."""
    restore_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    restore_parser.add_argument("--dedup-restore", dest="manifest", required=True)
    restore_parser.add_argument("--json", dest="as_json", action="store_true")
    restore_parser.add_argument("--verbose", "-v", action="store_true")
    restore_args, _ = restore_parser.parse_known_args(sys.argv[1:])

    from .tools.library_dedup_cli import run_restore

    run_restore(
        restore_args.manifest,
        as_json=restore_args.as_json,
        verbose=restore_args.verbose,
    )


def _cli_dedup_library() -> None:
    """The --dedup-library, --dedup-from-db command, as amain runs it (split out of amain, M2)."""
    # allow_abbrev=False for the same reason the upgrade block below
    # needs it: `--dedup-library` is a prefix of `--dedup-library-…`
    # were one ever added, and an ambiguous flag exits(2) instead of
    # running.
    dd_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    # Not required: --dedup-from-db carries the library's identity in
    # the database itself, so a resolution run needs no folder.
    dd_parser.add_argument("--dedup-library", dest="path", default="")
    dd_parser.add_argument(
        "--dedup-match",
        dest="match",
        choices=("isrc", "tags", "both"),
        default="both",
        help="Which signal decides that two files are one recording "
        "(default: both — ISRC first, artist/title+duration for the rest).",
    )
    dd_parser.add_argument(
        "--dedup-tolerance", dest="tolerance", type=float, default=4.0
    )
    dd_parser.add_argument(
        "--dedup-keep-version-noise",
        dest="keep_version_noise",
        action="store_true",
        help="Treat '(2011 Remaster)' as part of the title, so a "
        "remaster is not a duplicate of the original.",
    )
    dd_parser.add_argument(
        "--dedup-verify",
        dest="verify",
        action="store_true",
        help="Confirm each group against the audio with Chromaprint "
        "before offering it. Needs the fpcalc binary (Chromaprint).",
    )
    dd_parser.add_argument(
        "--dedup-threshold", dest="threshold", type=float, default=0.95
    )
    dd_parser.add_argument("--dedup-no-cache", dest="use_cache", action="store_false")
    dd_parser.add_argument(
        "--dedup-apply",
        dest="apply",
        action="store_true",
        help="Actually resolve them. Without it the command only reports "
        "(a scan is safe; removing files is not).",
    )
    dd_parser.add_argument(
        "--dedup-delete",
        dest="delete",
        action="store_true",
        help="With --dedup-apply, unlink instead of quarantining. Not undoable.",
    )
    dd_parser.add_argument("--dedup-trash", dest="trash_dir", default=None)
    dd_parser.add_argument("--dedup-limit", dest="limit", type=int, default=None)
    dd_parser.add_argument(
        "--dedup-db",
        dest="db_path",
        default=None,
        metavar="FILE.db",
        help="Also write the scan to a SQLite database: one row per "
        "file, duplicate groups on top of it.",
    )
    dd_parser.add_argument(
        "--dedup-from-db",
        dest="from_db",
        default=None,
        metavar="FILE.db",
        help="Skip the scan and read the report back from a database a "
        "previous run wrote.",
    )
    dd_parser.add_argument("--no-recursive", dest="recursive", action="store_false")
    dd_parser.add_argument("--json", dest="as_json", action="store_true")
    dd_parser.add_argument("--verbose", "-v", action="store_true")
    dd_args, _ = dd_parser.parse_known_args(sys.argv[1:])

    from .tools.library_dedup_cli import run as run_dedup

    if not dd_args.path and not dd_args.from_db:
        print(
            "Error: --dedup-library needs a folder, or --dedup-from-db a "
            "database a previous run wrote.",
            file=sys.stderr,
        )
        sys.exit(1)

    run_dedup(
        dd_args.path,
        recursive=dd_args.recursive,
        match=dd_args.match,
        duration_tolerance_s=dd_args.tolerance,
        keep_version_noise=dd_args.keep_version_noise,
        verify=dd_args.verify,
        threshold=dd_args.threshold,
        use_cache=dd_args.use_cache,
        apply=dd_args.apply,
        delete=dd_args.delete,
        trash_dir=dd_args.trash_dir,
        limit=dd_args.limit,
        db_path=dd_args.db_path,
        from_db=dd_args.from_db,
        as_json=dd_args.as_json,
        verbose=dd_args.verbose,
    )
    return


async def _cli_upgrade_library() -> None:
    """The --upgrade-library command, as amain runs it (split out of amain, M2)."""
    # allow_abbrev=False: `--upgrade-library` is a prefix of
    # `--upgrade-library-target`, and argparse would call a bare
    # `--upgrade-library` ambiguous and exit(2).
    up_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    up_parser.add_argument("--upgrade-library", dest="path", required=True)
    up_parser.add_argument(
        "--upgrade-target",
        dest="target",
        default="LOSSLESS",
        help="Quality to bring the library up to (default: LOSSLESS). "
        "Anything normalize_quality() understands: LOSSLESS, HI_RES, …",
    )
    up_parser.add_argument(
        "--upgrade-verify-hires",
        dest="verify",
        action="store_true",
        help="Also reclassify files that declare Hi-Res but whose audio "
        "stops at CD range. Needs the 'hires' extra, and decodes ~30s per "
        "file — slow on a large library.",
    )
    up_parser.add_argument(
        "--upgrade-download",
        dest="download",
        action="store_true",
        help="Actually re-download what was found. Without this the "
        "command only reports (a scan is safe; a re-download is not).",
    )
    up_parser.add_argument("--upgrade-limit", dest="limit", type=int, default=None)
    up_parser.add_argument("--no-recursive", dest="recursive", action="store_false")
    up_parser.add_argument("--verbose", "-v", action="store_true")
    up_parser.add_argument("--json", dest="as_json", action="store_true")
    up_parser.add_argument("--profile", dest="profile", default=None)
    up_parser.add_argument("--output-dir", dest="output_dir", default=None)
    up_args, _ = up_parser.parse_known_args(sys.argv[1:])

    from .tools.library_upgrade_cli import run as run_upgrade_scan
    from .tools.library_upgrade_cli import run_and_upgrade_async

    if not up_args.download:
        run_upgrade_scan(
            up_args.path,
            up_args.target,
            recursive=up_args.recursive,
            verify_hires=up_args.verify,
            as_json=up_args.as_json,
            verbose=up_args.verbose,
        )
        return

    upgrade_profile_defaults = (
        await _load_profile_into_defaults(up_args.profile) if up_args.profile else {}
    ) or load_config()
    # The upgraded file goes back where the library already is unless
    # told otherwise, which is what makes this an *upgrade* rather than a
    # second copy somewhere else.
    destination = (
        up_args.output_dir or upgrade_profile_defaults.get("output_dir") or up_args.path
    )
    downloader = _subscription_downloader(
        {**upgrade_profile_defaults, "quality": up_args.target}, destination
    )

    async def _download(url: str) -> None:
        await downloader(url, destination)

    await run_and_upgrade_async(
        up_args.path,
        up_args.target,
        _download,
        recursive=up_args.recursive,
        verify_hires=up_args.verify,
        limit=up_args.limit,
        as_json=up_args.as_json,
        verbose=up_args.verbose,
    )


async def _cli_subscribe_reset() -> None:
    """The --subscribe-reset command, as amain runs it (split out of amain, M2)."""
    await _handle_subscriptions()
    return


async def amain() -> None:
    """Coordinate GUI, terminal-UI, and command-line execution for mornye.

    Handles startup checks, extension installation, configuration loading, profile management, argument parsing, and download execution across the supported application modes.
    """
    from .core.ffmpeg_check import print_ffmpeg_warning
    from .core.node_check import print_node_warning

    _print_welcome_banner()

    # Nothing below this point is needed to print usage, and all of it
    # touches the network. Skipping it for --help is what turns the first
    # command anyone runs from a multi-second wait — or an apparent hang,
    # when a configured registry is unreachable — back into instant output.
    help_only = _is_help_invocation()

    if not help_only:
        with contextlib.suppress(Exception):
            await check_for_updates_async()

    _register_cli_registries(_early_registries_from_argv())
    _register_cli_registry_directories(_early_registry_directories_from_argv())

    if not help_only:
        try:
            from .extensions.manager import ExtensionManager

            await asyncio.to_thread(
                ExtensionManager,
                auto_install_downloads=True,
                min_trust_tier=_early_min_trust_from_argv(),
            )
        except Exception:
            pass

    if "--self-update" in sys.argv:
        sys.exit(_cli_self_update())

    if "--gui" in sys.argv:
        _cli_gui()
        return

    if _argv_has("--tui", "--interactive"):
        await _cli_tui()
        return

    if "--web" in sys.argv:
        await _cli_web()
        return

    if "--web-user-add" in sys.argv:
        _cli_web_user_add()
        return

    if _argv_has("--web-user-quota"):
        _cli_web_user_quota()
        return

    if "--web-user-role" in sys.argv:
        _cli_web_user_role()
        return

    if "--web-user-remove" in sys.argv:
        _cli_web_user_remove()
        return

    if _argv_has("--stats"):
        await _cli_stats()
        return

    if any(
        flag in sys.argv for flag in ("--cache-stats", "--cache-prune", "--cache-clear")
    ):
        _cli_cache_stats()
        return

    if "--web-user-list" in sys.argv:
        _cli_web_user_list()
        return

    if any(
        arg == flag or arg.startswith(flag + "=")
        for arg in sys.argv[1:]
        for flag in (
            "--signed-sessions",
            "--signed-sessions-clear",
            "--signed-sessions-prune",
        )
    ):
        _cli_signed_sessions()
        return

    if "--health-check" in sys.argv:
        await _cli_health_check()
        return

    if "--ext-settings" in sys.argv or "--ext-set" in sys.argv:
        _cli_ext_settings()
        return

    if "--ext-scaffold" in sys.argv:
        _cli_ext_scaffold()
        return

    if "--ext-dry-run" in sys.argv:
        _cli_ext_dry_run()
        return

    if any(
        a in sys.argv
        for a in (
            "--flacora-install",
            "--flacora-list",
            "--flacora-remove",
            "--flacora-set",
        )
    ):
        _cli_flacora()
        return

    if "--trust-key-add" in sys.argv:
        _cli_trust_key_add()
        return

    if "--trust-key-remove" in sys.argv:
        _cli_trust_key_remove()
        return

    if "--trust-key-list" in sys.argv:
        _cli_trust_key_list()
        return

    if _argv_has("--split-cue"):
        await _cli_split_cue()
        return

    if _argv_has("--dedup-restore"):
        _cli_dedup_restore()
        return

    if _argv_has("--dedup-library", "--dedup-from-db"):
        _cli_dedup_library()
        return

    if _argv_has("--upgrade-library"):
        await _cli_upgrade_library()
        return

    if _argv_has(*SUBSCRIPTION_FLAGS, "--subscribe-reset"):
        await _cli_subscribe_reset()
        return

    if len(sys.argv) == 1:
        parser = argparse.ArgumentParser(
            prog="mornye",
            description="Download tracks in true FLAC/MP3 via Deezer, Tidal, Qobuz, SoundCloud, YouTube, Pandora and more.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.add_argument(
            "--gui",
            action="store_true",
            help="Launch graphical user interface (GUI)",
        )
        parser.add_argument(
            "--tui",
            action="store_true",
            help="Launch the terminal UI (the guided mode)",
        )
        parser.add_argument(
            "--interactive",
            action="store_true",
            help="Deprecated alias for --tui",
        )
        parser.print_help()
        return

    print_ffmpeg_warning()
    print_node_warning()
    cli_profile_defaults: dict = {}
    if "--profile" in sys.argv:
        idx = sys.argv.index("--profile")
        if idx + 1 < len(sys.argv):
            cli_profile_defaults = await _load_profile_into_defaults(sys.argv[idx + 1])

    file_cfg = load_config()
    # MORNYE_<SETTING> environment variables (core/env_settings.py): above
    # the config file, below --profile and the flags themselves.
    from .core.env_settings import env_defaults

    merged_defaults = {**file_cfg, **env_defaults(), **cli_profile_defaults}

    args = parse_args(profile_defaults=merged_defaults)
    if args.smb_destination:
        from .core.network_destinations import DESTINATIONS, DestinationError

        smb_profile = DESTINATIONS.get(args.smb_destination)
        if smb_profile is None:
            raise SystemExit("The selected network destination was not found.")
        if smb_profile.username:
            from getpass import getpass

            try:
                DESTINATIONS.credentials(smb_profile)
            except DestinationError:
                DESTINATIONS.set_password(
                    smb_profile.id,
                    getpass("Destination password (session-only): "),
                )
    output_dir: str | None
    if args.smb_destination and args.url and not args.output_dir:
        from .core.paths import default_download_dir

        playlist_urls = args.playlists or []
        output_dir = default_download_dir()
    else:
        playlist_urls, output_dir = _split_positionals(args)

    if args.csv_path:
        # `mornye --csv tracks.csv DEST` gives argparse a single
        # positional, which it binds to `url`. The file is the input here, so
        # that positional is the destination.
        if not output_dir and args.url:
            output_dir, args.url = args.url, ""
        elif args.url:
            logger_ = logging.getLogger("mornye")
            logger_.warning(
                "[csv] the URL argument is ignored with --csv; run it "
                "separately to download it.",
            )
            args.url = ""

    if args.csv_path and args.csv_dry_run:
        # No destination needed and nothing downloaded: this is the "what
        # would this file do?" pass, and it must run before the check below
        # that a destination was given at all.
        from .core import csv_source

        resolution = await _resolve_csv_async(
            args.csv_path,
            delimiter=args.csv_delimiter,
            min_score=(
                args.csv_min_score
                if args.csv_min_score is not None
                else csv_source.DEFAULT_MIN_SCORE
            ),
            concurrency=args.csv_concurrency,
            unresolved_path=args.csv_unresolved,
        )
        if args.json_report:
            print(json.dumps(resolution.to_dict(), indent=2))
        else:
            print(csv_source.format_resolution(resolution, verbose=True))
        return

    if not (args.url or playlist_urls or args.csv_path) or (
        not output_dir and not args.smb_destination
    ):
        parser = argparse.ArgumentParser(
            prog="mornye",
            description="Download tracks in true FLAC/MP3 via Deezer, Tidal, Qobuz, SoundCloud, YouTube, Pandora and more.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.add_argument(
            "--gui",
            action="store_true",
            help="Launch graphical user interface (GUI)",
        )
        parser.add_argument(
            "--tui",
            action="store_true",
            help="Launch the terminal UI (the guided mode)",
        )
        parser.add_argument(
            "--interactive",
            action="store_true",
            help="Deprecated alias for --tui",
        )
        parser.print_help()
        return

    quality = args.quality or merged_defaults.get("quality", "LOSSLESS")
    qobuz_local_api_url = args.qobuz_local_api_url or merged_defaults.get(
        "qobuz_local_api_url",
    )
    tidal_custom_api = args.tidal_custom_api or merged_defaults.get("tidal_custom_api")
    if args.qobuz_api_key:
        from .extensions.provider import set_setting_override

        set_setting_override("qobuz-web", "customEndpointApiKey", args.qobuz_api_key)
    extension_quality = _parse_ext_quality(args.ext_quality) or dict(
        merged_defaults.get("extension_quality") or {}
    )
    timeout_s = (
        args.timeout_s
        if args.timeout_s is not None
        else merged_defaults.get("timeout_s")
    )
    track_max_retries = (
        args.retries
        if args.retries is not None
        else merged_defaults.get("track_max_retries", 0)
    )

    output_dir = output_dir or default_download_dir()
    log_level = _resolve_log_level(args.verbose, args.log_level, args.profile_log_level)
    log_format = (
        "%(levelname)s:%(name)s: %(message)s"
        if args.verbose
        else "%(levelname)s: %(message)s"
    )
    _cli_handler = logging.StreamHandler(sys.stdout)
    _cli_handler.setFormatter(_CleanConsoleFormatter(log_format))
    # The tracebacks the console leaves out go to errors.log (ERROR only).
    from .core.error_log import error_log_handler

    _cli_handlers: list[logging.Handler] = [_cli_handler]
    _error_file = error_log_handler()
    if _error_file is not None:
        _cli_handlers.append(_error_file)
    logging.basicConfig(level=log_level, handlers=_cli_handlers)
    _quiet_noisy_libraries(log_level)

    async def _run_once() -> None:
        await _run_download_async(
            args.url or "",
            output_dir=output_dir,
            services=args.service,
            filename_format=args.filename_format,
            use_track_numbers=args.use_track_numbers,
            use_album_track_numbers=args.use_album_track_numbers,
            use_artist_subfolders=args.use_artist_subfolders,
            use_album_subfolders=args.use_album_subfolders,
            album_folder_year=args.album_folder_year,
            create_playlist_subfolders=args.create_playlist_subfolders,
            library_scan_dirs=library_scan_dirs_from(
                args.library_scan_dirs
                if args.library_scan_dirs is not None
                else merged_defaults.get("library_scan_dirs")
            ),
            loop=args.loop,
            quality=quality,
            first_artist_only=args.first_artist_only,
            artist_separator=args.artist_separator,
            include_featuring=args.include_featuring,
            log_level=log_level,
            output_path=args.output_path,
            allow_fallback=args.allow_fallback,
            embed_lyrics=args.embed_lyrics,
            lyrics_providers=args.lyrics_providers,
            apple_lyrics_word_by_word=args.apple_lyrics_word_by_word,
            save_lrc=args.save_lrc,
            lrc_library_dir=args.lrc_library_dir,
            save_canvas=args.save_canvas,
            save_animated_artwork=args.save_animated_artwork,
            animated_artwork_api_url=args.animated_artwork_api_url,
            canvas_library_dir=args.canvas_library_dir,
            canvas_providers=args.canvas_providers,
            enrich_metadata=args.enrich,
            enrich_providers=args.enrich_providers,
            qobuz_local_api_url=qobuz_local_api_url,
            tidal_custom_api=tidal_custom_api,
            track_max_retries=track_max_retries,
            post_download_action=args.post_action,
            post_download_command=args.post_command,
            resume=args.resume,
            post_download_hooks=args.post_hooks or [],
            json_report=args.json_report,
            library_type=args.library_type,
            library_url=args.library_url,
            library_token=args.library_token,
            library_user=args.library_user,
            write_m3u=args.write_m3u,
            timeout_s=timeout_s,
            transcode_to=args.transcode_to,
            transcode_bitrate=args.transcode_bitrate,
            transcode_keep_original=args.transcode_keep_original,
            dolby_to_ac3=args.dolby_to_ac3,
            dolby_ac3_keep_original=args.dolby_ac3_keep_original,
            transcode_max_sample_rate=args.transcode_max_sample_rate or 0,
            transcode_max_bit_depth=args.transcode_max_bit_depth or 0,
            transcode_dither=args.transcode_dither or "tpdf",
            playlist_urls=playlist_urls,
            csv_path=args.csv_path,
            csv_min_score=(
                args.csv_min_score if args.csv_min_score is not None else 0.62
            ),
            csv_concurrency=args.csv_concurrency,
            csv_delimiter=args.csv_delimiter,
            csv_unresolved=args.csv_unresolved,
            m3u_format=args.m3u_format,
            max_concurrent_downloads=args.max_concurrent,
            metadata_delay_min_s=args.metadata_delay_min,
            metadata_delay_max_s=args.metadata_delay_max,
            provider_delay_min_s=args.provider_delay_min,
            provider_delay_max_s=args.provider_delay_max,
            auto_rate_limit_cooldown=args.auto_rate_limit_cooldown,
            extension_quality=extension_quality,
            verify_hires=args.verify_hires,
            redownload_fake_hires=args.redownload_fake_hires,
            check_clean_edits=args.check_clean_edits,
            # Each --notify* flag falls back to its MORNYE_NOTIFY* variable,
            # so a container is configured the same way as a command line.
            notify=resolve_notify_kind(args.notify) or None,
            notify_url=args.notify_url,
            notify_token=args.notify_token,
            notify_chat_id=resolve_notify_chat_id(args.notify_chat_id),
            notify_on=resolve_notify_on(args.notify_on),
            smb_destination_id=args.smb_destination,
        )

    await _run_once()

    if args.save_profile:
        try:
            from .core.profiles import save_profile_async

            profile_cfg = {
                "output_dir": args.output_dir or "./Downloads",
                "network_destination": args.smb_destination,
                "smb_destination": args.smb_destination,
                "services": args.service,
                "quality": quality,
                "filename_format": args.filename_format,
                "use_track_numbers": args.use_track_numbers,
                "use_album_track_numbers": args.use_album_track_numbers,
                "use_artist_subfolders": args.use_artist_subfolders,
                "use_album_subfolders": args.use_album_subfolders,
                "album_folder_year": args.album_folder_year,
                "create_playlist_subfolders": args.create_playlist_subfolders,
                "first_artist_only": args.first_artist_only,
                "artist_separator": args.artist_separator,
                "include_featuring": args.include_featuring,
                "allow_fallback": args.allow_fallback,
                "embed_lyrics": args.embed_lyrics,
                "lyrics_providers": args.lyrics_providers,
                "apple_lyrics_word_by_word": args.apple_lyrics_word_by_word,
                "enrich_metadata": args.enrich,
                "enrich_providers": args.enrich_providers,
                "log_level": log_level,
                "transcode_to": args.transcode_to,
                "transcode_bitrate": args.transcode_bitrate,
                "transcode_keep_original": args.transcode_keep_original,
                "dolby_to_ac3": args.dolby_to_ac3,
                "dolby_ac3_keep_original": args.dolby_ac3_keep_original,
                "transcode_max_sample_rate": args.transcode_max_sample_rate or 0,
                "transcode_max_bit_depth": args.transcode_max_bit_depth or 0,
                "transcode_dither": args.transcode_dither or "tpdf",
                "m3u_format": args.m3u_format,
                "track_max_retries": track_max_retries,
                "post_download_action": args.post_action,
                "post_download_command": args.post_command,
                "resume": args.resume,
                "post_download_hooks": args.post_hooks or [],
                "extension_quality": extension_quality,
                "timeout_s": timeout_s,
                "loop": args.loop,
                "watch": args.watch,
                "max_concurrent_downloads": args.max_concurrent,
                "metadata_delay_min_s": args.metadata_delay_min,
                "metadata_delay_max_s": args.metadata_delay_max,
                "provider_delay_min_s": args.provider_delay_min,
                "provider_delay_max_s": args.provider_delay_max,
                "auto_rate_limit_cooldown": args.auto_rate_limit_cooldown,
                "verify_hires": args.verify_hires,
                "redownload_fake_hires": args.redownload_fake_hires,
                "check_clean_edits": args.check_clean_edits,
                "save_lrc": args.save_lrc,
                "lrc_library_dir": args.lrc_library_dir,
                "save_canvas": args.save_canvas,
                "save_animated_artwork": args.save_animated_artwork,
                "animated_artwork_api_url": args.animated_artwork_api_url,
                "canvas_library_dir": args.canvas_library_dir,
                "canvas_providers": args.canvas_providers,
            }
            await save_profile_async(args.save_profile, profile_cfg)
        except Exception:
            pass

    if args.watch:
        await watch_forever(_run_once, args.watch)


def _cli_self_update() -> int:
    """`mornye --self-update`: updates this copy, the way it was installed."""
    from . import __version__
    from .core import self_update

    info = self_update.current_install()
    print(f"Mornye {__version__} — installed as: {info.label}")
    if not info.auto:
        print(info.hint)
        return 1
    try:
        release = self_update.latest_release()
    except Exception as exc:
        print(f"Could not reach GitHub: {exc}")
        return 1
    if not self_update.is_newer(release.version, __version__):
        print(f"Already up to date (latest release: {release.version}).")
        return 0
    print(f"Updating to {release.version}…")

    def progress(stage: str, percent: int, message: str) -> None:
        line = f"{message} {percent}%" if percent >= 0 else message
        print(f"\r{line:<60}", end="" if stage == "download" else "\n", flush=True)

    result = self_update.apply_update(info, release, progress, relaunch=False)
    print()
    print(result.message)
    return 0 if result.ok else 1


def main() -> None:
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors="replace")

    # `mornye link ...` talks to the running server (tools/link_cli.py): no
    # banner, update check or extension bootstrap, so scripts can read it.
    if sys.argv[1:2] == ["link"]:
        from .tools.link_cli import run as link_cli

        sys.exit(link_cli(sys.argv[2:]))

    # Flacora extensions (and the browsers they open) run in process groups
    # of their own: stop the ones a previous run left, and this run's on exit.
    with contextlib.suppress(Exception):
        from .extensions import flacora

        flacora.install_exit_handlers()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(amain())


if __name__ == "__main__":
    main()
