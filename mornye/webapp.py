"""mornye/webapp.py — browser-based alternative to the pywebview desktop GUI.

Wraps the same MornyeAPI used by app.py behind a small FastAPI server:
  - Every whitelisted Api method becomes a POST /api/<method> endpoint.
  - Push events that desktop mode sends via pywebview's evaluate_js are
    instead broadcast to connected browsers over a WebSocket at /ws.
  - A new /api/browse-folder endpoint replaces the native OS folder dialog
    (choose_folder), since a browser cannot open one that returns a real
    server-side path.

No business logic lives here — this module only adapts transport. All the
actual work (metadata, downloads, extensions, profiles, ...) is the same
MornyeAPI code the desktop app already uses and that has already been
exercised in that form.

Covered by tests/test_webapp_*.py: auth (token and per-account), the
WebSocket gate, the ops endpoints, and the method allowlist. What no test
here covers is a real download through a real provider — that needs an
installed extension and a network.
"""

from __future__ import annotations

from .core.env import env_value

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    Body,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .api_mixins import bulk_lyrics
from .app import MornyeAPI

logger = logging.getLogger(__name__)


FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

# ── Optional shared-secret auth (off by default — see --web-token) ─────────
WEB_TOKEN_ENV = "MORNYE_WEB_TOKEN"
WEB_TOKEN_COOKIE = "mornye_web_token"
WEB_TOKEN_QUERY_PARAM = "token"

# ── Optional multi-user accounts (off by default — see --web-multiuser) ────
#
# A session cookie identifies who is asking, gates /api/* and /ws behind
# being logged in, and selects that account's own MornyeAPI instance
# (see ApiRegistry). Each account therefore gets its own search results, its
# own download folder under the shared root, and its own event stream: one
# person's progress and file paths no longer scroll past in everybody's
# browser.
#
# What remains shared is what is genuinely machine-wide — installed
# extensions, the registry configuration, the Ed25519 trust store, the HTTP
# connection pool, and the ffmpeg/Node availability checks. This is
# household or small-team separation, not hostile-tenant isolation: accounts
# still run in one process, as one OS user, and anyone who can install an
# extension can affect everyone.
SESSION_COOKIE = "mornye_session"

#: Unauthenticated liveness probe — see the endpoint for why.
HEALTH_PATH = "/healthz"
SUBSONIC_PREFIX = "/rest/"


def resolve_web_token(explicit: str | None) -> str | None:
    """CLI/API value wins; falls back to MORNYE_WEB_TOKEN; None means
    "no auth", preserving today's default (unauthenticated) behavior.
    """
    token = explicit if explicit is not None else env_value(WEB_TOKEN_ENV)
    token = (token or "").strip()
    return token or None


def _token_matches(candidate: str | None, expected: str) -> bool:
    """Constant-time comparison so response timing can't leak the token."""
    if not candidate:
        return False
    return secrets.compare_digest(candidate, expected)


def link_connect_owner(account: str | None, warned: set[str]) -> str | None:
    """Choose Link's account in multi-user mode and warn once on fallback."""
    from .core.web_users import list_users

    users = list_users()
    if account:
        if any(user["username"] == account for user in users):
            return account
        if account not in warned:
            warned.add(account)
            logger.warning(
                "MORNYE_LINK_ACCOUNT=%s is not an account here; "
                "Mornye Link uses the first admin's.",
                account,
            )
    admins = [user["username"] for user in users if user.get("role") == "admin"]
    return admins[0] if admins else None


#: Seconds a Connect device outlives its tab's last /ws socket.
CONNECT_GRACE_S = 10.0


# Methods safe to expose directly over HTTP. This is an explicit allowlist —
# window-chrome methods (minimize/maximize/resize/move/destroy, which only
# make sense for a native pywebview window) are intentionally excluded; the
# web frontend shim no-ops them instead. choose_folder is excluded too (see
# set_download_dir / browse-folder below).
ALLOWED_METHODS: set[str] = {
    "get_version",
    # Resume, setup, list vs library, upkeep and one-key settings saves.
    # Scoped to the caller; patch_settings has save_settings's access.
    "save_resume_state",
    "get_resume_state",
    "get_setup_state",
    "get_library_presence",
    "finish_setup",
    "match_list_library",
    "apply_csv_choices",
    "get_upkeep_summary",
    "start_upkeep_check",
    "cancel_upkeep_check",
    "get_upkeep_files",
    "search_library_lyrics",
    "patch_settings",
    "get_locked_settings",
    "get_latest_version",
    "get_pypi_version",
    "get_network_shares",
    "get_staged_queue",
    "add_to_staged_queue",
    "remove_staged_items",
    "clear_staged_queue",
    "retry_staged_items",
    "start_staged_items",
    "get_download_history",
    "remove_download_history",
    "clear_download_history",
    "clear_fetch_history",
    "get_artist_images",
    "get_artist_overview",
    "load_track_for_queue",
    "get_ffmpeg_status",
    "get_node_status",
    "save_settings",
    "save_theme",
    "load_settings",
    "get_registries",
    "add_registry",
    "remove_registry",
    "get_registry_directories",
    "add_registry_directory",
    "remove_registry_directory",
    "discover_registries",
    "get_history",
    "get_profiles",
    "load_profile_data",
    "cache_image",
    "get_spotify_home_feed",
    # Explore's other sources: extensions with a home feed
    # (core/extension_home_feed.py). Read-only.
    "get_home_feed_sources",
    "get_extension_home_feed",
    # Qobuz/TIDAL quality of one listed track (core/track_quality.py).
    "check_track_quality",
    "search_provider",
    "search_provider_async",
    "get_metadata_sources",
    "remove_history_item",
    "save_profile_data",
    "delete_profile_data",
    "check_animated_artwork_api",
    "get_download_dir",
    "set_download_dir",
    "list_network_destinations",
    "save_network_destination",
    "remove_network_destination",
    "test_network_destination",
    "retry_network_delivery",
    "open_config_folder",
    "open_url",
    "download_track_lyrics",
    "download_track_cover",
    "download_cover",
    "download_album_cover",
    "download_all_covers",
    "download_all_lyrics",
    "save_playlist_m3u",
    "get_track_preview",
    "fetch_metadata",
    "download_tracks",
    "stop_all_downloads",
    "get_download_queue",
    # The caller's own queued downloads only (api_mixins/queue_history.py).
    # Accounts of --web-multiuser have no queue for their page's downloads, so
    # only staged items move there.
    "pause_downloads",
    "resume_downloads",
    "move_downloads_first",
    "drop_download_tracks",
    "get_update_info",
    "start_update",
    "finish_current_downloads",
    "run_health_check",
    "scan_local",
    "apply_local_tags",
    "restore_censored_lyrics",
    "get_convert_formats",
    "convert_local_files",
    "read_file_tags",
    "fetch_file_lyrics",
    "delete_phone_song",
    "save_file_tags",
    # save_file_tags for many songs, lyrics only (api_mixins/bulk_lyrics.py).
    "start_find_lyrics",
    "cancel_find_lyrics",
    # The same fields written into many songs (api_mixins/bulk_tags.py).
    "start_bulk_tag_edit",
    "start_bulk_tag_undo",
    "cancel_bulk_tag_edit",
    "get_library_edits",
    "undo_library_edit",
    "analyze_audio_file",
    "probe_audio_quality",
    "get_cli_command",
    "save_density",
    "get_reorganize_defaults",
    "plan_library_reorganize",
    "apply_library_reorganize",
    "prepare_playback",
    "get_library_default_folder",
    "scan_music_library",
    "cancel_music_library_scan",
    "cancel_local_scan",
    "get_track_thumb",
    "get_track_thumbs",
    "get_artist_photos",
    "get_player_playlists",
    "get_file_playlists",
    "create_player_playlist",
    "update_player_playlist",
    "delete_player_playlist",
    "add_player_playlist_tracks",
    "remove_player_playlist_track",
    "reorder_player_playlist_tracks",
    "export_player_playlist",
    "get_smart_playlist_options",
    "preview_smart_playlist",
    "set_player_playlist_smart",
    "refresh_smart_playlist",
    "export_backup",
    "preview_backup",
    "restore_backup",
    "get_auto_backups",
    "set_auto_backup",
    "read_auto_backup",
    "fetch_player_playlist_import",
    "fetch_player_playlist_search_import",
    "preview_player_playlist_import",
    "import_player_playlist",
    "import_player_playlist_collection",
    "sync_player_playlist",
    "set_player_playlist_source",
    "link_player_playlist_tracks",
    "download_player_playlist_tracks",
    "get_player_favorites",
    "set_player_favorite",
    "get_weekly_releases",
    "get_lyrics_ai_config",
    "save_lyrics_ai_config",
    "translate_lyrics",
    "track_share_links",
    "album_share_links",
    # Listening record, personal Home and profile (api_mixins/personal.py),
    # all scoped to the caller.
    "record_listening",
    "clear_listening_record",
    "get_personal_home",
    "get_home_recommendations",
    "find_missing_album_songs",
    "save_home_layout",
    "reset_home_layout",
    "pin_to_home",
    "unpin_from_home",
    "move_home_pin",
    "get_home_pin_songs",
    "get_listener_profile",
    "get_listening_rewind",
    "get_similar_songs",
    "save_translated_lyrics",
    "get_dedup_status",
    "scan_for_duplicates",
    "scan_library_duplicates",
    # Removes files — but only ones the last scan reported as redundant
    # copies of a file it is keeping, and by default into a quarantine
    # folder it can undo from. See api_mixins/dedup.py.
    "resolve_library_duplicates",
    "restore_library_duplicates",
    "get_download_services",
    "get_trusted_keys",
    # Subscriptions (see core/subscriptions.py). Read and write, but every
    # write here only edits a list of URLs to follow, and unlike
    # add_trusted_key it grants no new ability to whoever can reach the port.
    "get_subscriptions",
    "add_subscription",
    "remove_subscription",
    "set_subscription_enabled",
    "set_subscription_interval",
    "reset_subscription",
    "refresh_subscription_details",
    "check_subscriptions",
    "redownload_subscriptions",
    "get_local_autofix",
    "set_local_autofix",
    # Extension health (read-only, plus a counter reset), and each
    # extension's own manifest `serviceHealth` checks (read-only GETs to the
    # URLs the installed manifests declare).
    "get_extension_health",
    # Flacora extensions (api_mixins/flacora.py); every change is
    # admin-only in multi-user mode (FLACORA_ADMIN_METHODS).
    "get_flacora_extensions",
    "check_flacora_extension_updates",
    "install_flacora_extension",
    "remove_flacora_extension",
    "set_flacora_option",
    "check_extension_health",
    "reset_extension_health",
    # Signed sessions (core/signed_session_status.py). The listing never
    # carries a secret; clearing and pruning only drop credentials the next
    # request re-verifies, and in multi-user mode are refused to non-admins
    # (see api_mixins/signed_sessions.py).
    "get_signed_sessions",
    "clear_signed_session",
    "prune_signed_sessions",
    # The dashboard (core/stats.py). Read-only, and in multi-user mode it is
    # the calling account's own history: each account gets its own Api
    # instance, and `owner` is set on it above.
    "get_stats",
    "scan_smb_library",
    # The tracks still missing after a download (see core/failed_tracks.py).
    # Retrying is a download like any other; clearing only edits the list.
    "get_failed_tracks",
    "retry_failed_tracks",
    "clear_failed_tracks",
    # CSV input (core/csv_source.py). Both take the file's *contents*, never
    # a path — the browser reads the file locally, so nothing here can be
    # pointed at a path on the host.
    "preview_csv",
    "fetch_csv",
    # Each JS extension's own settings (api_mixins/extension_settings.py).
    # Secrets are never returned; the writes are admin-only in multi-user
    # mode, since one install's extensions serve every account.
    "list_extension_settings",
    # Mornye Link (api_mixins/link.py): pairing the phone app. Admin-only in
    # multi-user mode (LINK_ADMIN_METHODS): a paired phone sees the library.
    "link_status",
    "link_set_enabled",
    "link_begin_pairing",
    "link_end_pairing",
    "link_revoke_device",
    "link_set_permissions",
    "link_answer_pair_request",
    "link_set_trust_network",
    "link_set_accept_downloads",
    "link_set_send_format",
    "link_set_direct_source",
    "link_check_direct_source",
    "link_set_direct_serve",
    "link_direct_serve_secret",
    "link_connect_computer",
    "link_agree_computer",
    "link_computers",
    "link_find_computers",
    "link_pair_computer",
    "link_remove_computer",
    "link_sync_status",
    "link_set_sync",
    "link_set_profile",
    "link_set_synced_setting",
    "link_send_tracks",
    "link_save_phone_songs",
    "link_transfer_cancel",
    "link_transfer_retry",
    "link_transfers_clear",
    "link_transfer_status",
    "link_library_jobs",
    # The Radio tab (api_mixins/spoken.py): live radio, podcasts and
    # audiobooks, kept per account. Feed addresses reach only the internet
    # in multi-user mode; audiobook folders follow _is_approved_path.
    "spoken_status",
    "spoken_set_enabled",
    "radio_top",
    "radio_search",
    "radio_countries",
    "radio_set_country",
    "radio_click",
    "radio_save",
    "radio_remove",
    "podcast_search",
    "podcast_follow",
    "podcast_unfollow",
    "podcast_show",
    "podcast_refresh",
    "podcast_chapters",
    "podcast_transcript",
    "podcast_downloads_status",
    "podcast_set_auto_download",
    "podcast_set_download_limits",
    "podcast_download_now",
    "spoken_save_progress",
    "spoken_mark_played",
    "audiobook_set_folders",
    "audiobook_scan",
    "audiobook_book",
    "audiobook_bookmark_add",
    "audiobook_bookmark_remove",
    "audiobook_default_folder",
    # Mornye Connect (api_mixins/connect.py): this account's playing devices.
    # Each account has its own hub, so a page sees and steers only the
    # devices of whoever is signed in.
    "connect_register",
    "connect_heartbeat",
    "connect_unregister",
    "connect_rename",
    "connect_devices",
    "connect_report_state",
    "connect_command",
    "connect_transfer",
    "connect_resolve",
    "connect_song_info",
    "connect_speaker_status",
    "connect_speaker_set",
    "connect_web_players_set",
    # Settings › Storage (api_mixins/storage.py). Clearing and compacting are
    # admin-only in multi-user mode (STORAGE_ADMIN_METHODS).
    "storage_usage",
    "storage_clear",
    "storage_compact",
    "get_extension_settings",
    # Extensions that supply lyrics (core/extension_lyrics.py): read-only.
    "get_lyrics_extensions",
    "get_metadata_extensions",
    "save_extension_settings",
    "reset_extension_settings",
    "run_extension_setting_action",
    # Lets one extension reach the server typed into its own settings on the
    # LAN (extensions/local_network.py). Widens the sandbox: admin-only.
    "set_extension_local_network",
    # Probes the self-hosted endpoint typed in (or saved) for tidal-web /
    # qobuz-web: an outbound request to a user-chosen URL, so admin-only.
    "test_custom_endpoint",
}

#: A registry decides which extensions get installed on the server, for every
#: account: the admin's call in multi-user mode. Listing them stays open.
REGISTRY_ADMIN_METHODS = {
    "add_registry",
    "remove_registry",
    "add_registry_directory",
    "remove_registry_directory",
}

NETWORK_DESTINATION_ADMIN_METHODS = {
    "save_network_destination",
    "remove_network_destination",
}

LINK_ADMIN_METHODS = {
    "link_status",
    "link_set_enabled",
    "link_begin_pairing",
    "link_end_pairing",
    "link_revoke_device",
    "link_set_permissions",
    "link_answer_pair_request",
    "link_set_trust_network",
    "link_set_accept_downloads",
    "link_set_send_format",
    "link_set_direct_source",
    "link_check_direct_source",
    "link_set_direct_serve",
    "link_direct_serve_secret",
    "link_connect_computer",
    "link_agree_computer",
    "link_computers",
    "link_find_computers",
    "link_pair_computer",
    "link_remove_computer",
    "link_sync_status",
    "link_set_sync",
    "link_set_profile",
    "link_set_synced_setting",
    "link_send_tracks",
    "link_save_phone_songs",
    "link_transfer_cancel",
    "link_transfer_retry",
    "link_transfers_clear",
    "link_transfer_status",
    "link_library_jobs",
}

#: The server speaker plays out loud where the server stands, from any file
#: it can read (core/connect/speaker.py): turning it on is the admin's call.
CONNECT_ADMIN_METHODS = {
    "connect_speaker_set",
    "connect_web_players_set",
}

#: A backup carries the server's settings along with the caller's own, and
#: restoring one rewrites them: the admin's call in multi-user mode.
BACKUP_ADMIN_METHODS = {
    "export_backup",
    "preview_backup",
    "restore_backup",
    "get_auto_backups",
    "set_auto_backup",
    "read_auto_backup",
}

STORAGE_ADMIN_METHODS = {
    "storage_clear",
    "storage_compact",
}

#: Installing a Flacora extension puts a program on the server that Mornye
#: then runs: only an admin may add, remove or configure one.
FLACORA_ADMIN_METHODS = {
    "install_flacora_extension",
    "remove_flacora_extension",
    "set_flacora_option",
}

EXTENSION_SETTINGS_ADMIN_METHODS = {
    "save_extension_settings",
    "reset_extension_settings",
    "run_extension_setting_action",
    "set_extension_local_network",
    "test_custom_endpoint",
}

# Deliberately absent from ALLOWED_METHODS, even though they exist on the Api
# object (keep this list next to the allowlist so a future "why isn't X
# exposed?" has an answer here rather than in a commit message):
#
#   cast_devices / cast_connect / cast_load / cast_command / cast_status /
#   cast_disconnect
#       Casting drives DLNA and FCast receivers on the LAN of the machine
#       running Mornye (api_mixins/cast.py). Over --web that would let a
#       remote browser steer the server's network; the web player keeps
#       playing in the browser. (Receivers reach --web through Mornye
#       Connect's server speaker switch instead: admin-only, opt-in.)
#
#   add_trusted_key / remove_trusted_key
#       These write ~/.mornye/trusted_keys.json — the Ed25519 root of trust
#       that decides which registry entries count as "signed" (see
#       extensions/trust.py). Reachable over HTTP, they let whoever can reach
#       the port install their own key and then sign their own extensions,
#       which is the one thing the signing scheme exists to prevent. Reading
#       the list (get_trusted_keys) is fine; writing it is CLI-only, via
#       tools/registry_signing_cli.py.
#
#   search_code
#       A development helper: greps a caller-supplied path and returns the
#       matching *lines*, which over HTTP is an arbitrary file-content read of
#       anything the process can open. The frontend never called it.
#
#   choose_folder and the window-chrome methods
#       See the note above the allowlist — those are native-window only.
#
#   native_player_* (api_mixins/native_player.py)
#       The native audio engine plays on the machine running Mornye. In
#       --web the music must come out of the listener's device, and over
#       HTTP these would let anyone who reaches the port play files on the
#       server's speakers and list its audio devices. The web UI always
#       uses the browser engine. The one way to play on the server is
#       Mornye Connect's server speaker (core/connect/speaker.py): off until
#       an admin turns it on, and offered to admin accounts only.
#
#   save_text_file
#       Opens the native Save dialog and writes the file on the machine
#       running Mornye. Over --web that would write wherever a remote caller
#       says; the browser downloads the file itself (saveTextFile in app.js).
#
#   get_device_copy / choose_device_folder / start_device_copy /
#   cancel_device_copy (api_mixins/device_copy.py)
#       Copy songs to a disk of the machine running Mornye. Over --web the
#       player is plugged into the listener's computer, and these would let a
#       remote caller write files wherever the server can.
#
#   read_clipboard
#       Backs the desktop window's right-click Paste (js/menus.js). Over
#       --web it would read the clipboard of the machine running Mornye; a
#       browser has its own right-click menu, so the shim never needs it.
#
#   set_now_playing / get_discord_presence / save_discord_presence /
#   get_lastfm / save_lastfm / connect_lastfm / disconnect_lastfm /
#   retry_lastfm, and the same for librefm; get_listenbrainz /
#   save_listenbrainz / disconnect_listenbrainz / retry_listenbrainz
#       (api_mixins/integrations.py) Discord Rich Presence talks to the
#       Discord client of the machine running Mornye, and Last.fm signs in
#       one account per install. Over --web both would be the server's,
#       not the listener's (record_listening skips the scrobble there too).


class LoginRateLimiter:
    """Exponential backoff per client address after failed logins.

    Two things make an unthrottled /api/auth/login worse than it looks. It's
    in _EXEMPT_PATHS, so it is the one endpoint reachable without a session —
    and every attempt costs 600k PBKDF2 iterations (see core/web_users.py),
    run in Starlette's bounded threadpool. So the same endpoint that lets a
    password be guessed at full speed also lets a few dozen concurrent
    requests saturate the pool and stall every other request in the process.

    Deliberately in-memory and per-process, like SessionStore: this is a
    small self-hosted server, not a fleet behind a shared cache.
    """

    _BASE_DELAY_S = 1.0
    _MAX_DELAY_S = 60.0
    _FREE_ATTEMPTS = 3  # fat-finger allowance before any delay kicks in
    _FORGET_AFTER_S = 900.0

    def __init__(self) -> None:
        self._failures: dict[str, tuple[int, float]] = {}  # key -> (count, last_try)
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int | None:
        """Seconds the caller must wait, or None if it may try now."""
        now = time.monotonic()
        with self._lock:
            entry = self._failures.get(key)
            if entry is None:
                return None
            count, last = entry
            if now - last > self._FORGET_AFTER_S:
                del self._failures[key]
                return None
            if count <= self._FREE_ATTEMPTS:
                return None
            delay = min(
                self._BASE_DELAY_S * (2 ** (count - self._FREE_ATTEMPTS - 1)),
                self._MAX_DELAY_S,
            )
            remaining = (last + delay) - now
            return max(1, int(remaining + 0.999)) if remaining > 0 else None

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            count, last = self._failures.get(key, (0, now))
            if now - last > self._FORGET_AFTER_S:
                count = 0
            self._failures[key] = (count + 1, now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class ConnectionManager:
    """Tracks connected WebSocket clients and lets worker threads (where
    MornyeAPI methods actually run) push events to them safely.

    Each connection remembers who opened it. In single-user mode that is
    None and every event goes to everyone, exactly as before; in multi-user
    mode it is the logged-in account, and an event addressed to one owner
    reaches only their sockets. Without that, "isolated" accounts would
    still watch each other's logs, progress and file paths scroll past.
    """

    def __init__(self) -> None:
        self._connections: dict[WebSocket, str | None] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket, owner: str | None = None) -> None:
        await ws.accept()
        self._connections[ws] = owner

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.pop(ws, None)

    def count(self, owner: str | None = None) -> int:
        if owner is None:
            return len(self._connections)
        return sum(1 for value in self._connections.values() if value == owner)

    async def _send_all(self, message: dict, owner: str | None) -> None:
        dead = []
        for ws, ws_owner in list(self._connections.items()):
            if owner is not None and ws_owner != owner:
                continue
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.pop(ws, None)

    def broadcast(self, fn_name: str, args: list, owner: str | None = None) -> None:
        """Thread-safe: callable from any thread, including the worker
        threads download_tracks()/fetch_metadata()/etc. run in. Schedules
        the actual send onto the server's asyncio event loop.

        `owner=None` means everyone — the single-user default. A per-user Api
        instance passes its own username (see ApiRegistry).
        """
        if self._loop is None:
            return
        message = {"fn": fn_name, "args": args}
        try:
            asyncio.run_coroutine_threadsafe(self._send_all(message, owner), self._loop)
        except Exception:
            logger.debug("WebSocket broadcast failed", exc_info=True)


class ApiRegistry:
    """One MornyeAPI per account, created on first use.

    Before this, `--web-multiuser` shared a single Api instance across every
    session: accounts had separate logins but one `current_tracks`, one
    `download_dir`, and one event stream. Logging in as someone else changed
    who a job was attributed to and nothing else, which is a thin enough
    notion of "multi-user" that webapp.py's own docstring warned people off
    using it for anyone they wouldn't hand a shell to.

    Each account now gets its own instance, its own search results, its own
    download folder underneath the shared root and its own settings, profiles
    and recent links (core/account_files.py). What is still shared is
    everything that is genuinely machine-wide: installed extensions, the
    registry configuration, the trust store, the HTTP connection pool and
    the server's settings.
    """

    def __init__(self, manager: ConnectionManager, base_download_dir: str) -> None:
        self._manager = manager
        self._base = base_download_dir
        self._apis: dict[str, MornyeAPI] = {}
        self._lock = threading.Lock()
        #: Set once the multi-user queue exists (create_app builds it after
        #: this registry). Scheduled subscription downloads go through it so
        #: they are quota-checked and persisted like any other download.
        self.download_queue: Any = None
        #: The operator's shared folders, worked out for the first account.
        self._shared: list[str] | None = None

    def _shared_folders(self) -> list[str]:
        """The folders every account may use besides its own: the ones in the
        MORNYE_LIBRARY_SCAN_DIRS environment variable. Not the setting of the
        same name, which any account can edit."""
        if self._shared is None:
            base = Path(self._base).resolve()
            self._shared = []
            extra = env_value("MORNYE_LIBRARY_SCAN_DIRS", "") or ""
            for folder in filter(None, (p.strip() for p in extra.split(","))):
                shared = Path(folder).expanduser().resolve()
                # samefile too: another letter case, on a disk that ignores it.
                if base.is_relative_to(shared) or any(
                    _same_file(shared, p) for p in (base, *base.parents)
                ):
                    logger.warning(
                        "%s is not shared between accounts: it contains the "
                        "download folder, so every account's own folder",
                        folder,
                    )
                else:
                    self._shared.append(folder)
        return self._shared

    def get(self, username: str | None) -> MornyeAPI:
        key = username or ""
        with self._lock:
            existing = self._apis.get(key)
            if existing is not None:
                return existing
            api = self._build(username)
            self._apis[key] = api
            return api

    def _build(self, username: str | None) -> MornyeAPI:
        api = MornyeAPI()
        setattr(
            api,
            "_ws_broadcast",
            lambda fn, args: self._manager.broadcast(fn, args, owner=username),
        )
        # Everything this instance downloads is written to the log under this
        # name, and the dashboard it serves reads back the same name — one
        # account's numbers, not the machine's.
        api.owner = username or ""
        if username:
            # A per-account subfolder of the same root, not an unrelated
            # path: an operator who bind-mounted one downloads volume still
            # gets one downloads volume, just with a folder each.
            api.download_dir = os.path.join(self._base, _safe_username(username))
            with contextlib.suppress(OSError):
                os.makedirs(api.download_dir, exist_ok=True)
            # Both as written and resolved: library rows keep the path as it
            # was scanned, possibly through a symlink.
            forms = (
                form(os.path.expanduser(folder))
                for folder in (api.download_dir, *self._shared_folders())
                for form in (os.path.abspath, os.path.realpath)
            )
            api.account_roots = [Path(p) for p in dict.fromkeys(forms)]
        setattr(api, "_subscription_download_queue", self.download_queue)
        return api

    def known(self) -> list[str]:
        with self._lock:
            return [k for k in self._apis if k]


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _safe_username(username: str) -> str:
    """A username reduced to something safe to use as a directory name.

    Accounts are created locally by the operator, so this is not the last
    line of defence — but a username is still user-supplied text on its way
    into a filesystem path, and `..` should not be spellable there.

    The suffix is not decoration. Sanitising alone is lossy: "a b", "a_b"
    and "a/b" all reduce to "a_b", so three separate accounts would have
    silently shared one download folder — the exact thing per-account
    directories exist to prevent. A short digest of the *original* name
    keeps distinct accounts distinct while the readable part stays readable.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", username).strip("._") or "user"
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned[:55]}-{digest}"


def _page_security_headers(request) -> dict[str, str]:
    """Headers of the page itself (F1, docs/redesign-plan.md).

    Scripts only from this origin: index.html has no inline script and no
    onclick="" attributes any more (frontend/inline-handlers.js binds the
    data-on* ones without eval). Styles keep 'unsafe-inline': the markup and
    app.js set style="" and el.style, which a style hash cannot cover.
    Covers, artist pictures and track previews come from the providers'
    hosts, over https and sometimes plain http. The WebSocket is this host.
    frame-ancestors 'none' (and X-Frame-Options for old engines): nothing
    may frame the app and click through it.
    """
    host = request.headers.get("host", "")
    ws = f" ws://{host} wss://{host}" if host else ""
    csp = "; ".join(
        (
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob: https: http:",
            "media-src 'self' data: blob: https: http:",
            "font-src 'self' data:",
            f"connect-src 'self'{ws}",
            "worker-src 'self'",
            "manifest-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        )
    )
    return {"Content-Security-Policy": csp, "X-Frame-Options": "DENY"}


def _install_token_gate(app: FastAPI, token: str | None) -> None:
    """The opt-in shared-secret gate (--web-token). Split out of create_app (M2)."""
    if token:
        # Opt-in shared-secret gate (see --web-token / MORNYE_WEB_TOKEN):
        # every request — page, static asset, or /api/* call — must present
        # the token, either as a `?token=` query param (the only option a
        # first plain browser navigation or a WebSocket upgrade can supply)
        # or the cookie this middleware sets once that query param checks
        # out. Everything is denied outright when no token is configured
        # (the default), so this changes nothing unless explicitly enabled.
        @app.middleware("http")
        async def _require_web_token(request: Request, call_next):
            # /healthz is exempt on purpose: an orchestrator's health probe
            # has no token, and a check that 401s reports "unhealthy" for a
            # reason that has nothing to do with health. It discloses only
            # that the process is answering.
            if request.url.path == HEALTH_PATH:
                return await call_next(request)
            # The Subsonic API (/rest) authenticates every call itself, with
            # the credentials its clients send; they have no way to carry a
            # ?token= or the cookie (webapi/subsonic.py).
            if request.url.path.startswith(SUBSONIC_PREFIX):
                return await call_next(request)
            supplied = request.query_params.get(
                WEB_TOKEN_QUERY_PARAM
            ) or request.cookies.get(WEB_TOKEN_COOKIE)
            if not _token_matches(supplied, token):
                return PlainTextResponse(
                    "Missing or invalid ?token= — this Mornye web instance "
                    "requires the token configured via --web-token / "
                    f"{WEB_TOKEN_ENV}.",
                    status_code=401,
                )
            response = await call_next(request)
            if request.query_params.get(WEB_TOKEN_QUERY_PARAM):
                # Valid token supplied via URL: persist it as a cookie so the
                # browser stops needing ?token=... on every single request
                # (static assets, the WebSocket upgrade, /api/* fetches).
                response.set_cookie(
                    WEB_TOKEN_COOKIE,
                    token,
                    httponly=True,
                    samesite="lax",
                )
            return response


def _register_multiuser_routes(
    app: FastAPI,
    multiuser: bool,
    sessions: Any,
    job_queue: Any,
    login_limiter: LoginRateLimiter,
) -> None:
    """Login, logout, accounts and the per-user job queue (--web-multiuser).

    Split out of create_app (M2).
    """
    if multiuser:
        from .core.job_queue import QueueFullError

        # Gates /api/* behind a logged-in session — see the "Multi-user mode"
        # note on SESSION_COOKIE above for what this does and doesn't isolate
        # between accounts. /ws is gated separately, inside ws_endpoint: HTTP
        # middleware never runs for WebSocket upgrades. The frontend doesn't
        # have a login form yet: call POST /api/auth/login directly (curl, a
        # future UI, ...) to obtain the session cookie.
        _EXEMPT_PATHS = {"/api/auth/login", "/api/auth/status"}

        @app.middleware("http")
        async def _require_session(request: Request, call_next):
            path = request.url.path
            if not path.startswith("/api/") or path in _EXEMPT_PATHS:
                return await call_next(request)
            username = sessions.username_for(request.cookies.get(SESSION_COOKIE))
            if username is None:
                return JSONResponse({"error": "Not logged in"}, status_code=401)
            request.state.username = username
            return await call_next(request)

        @app.post("/api/auth/login")
        async def auth_login(
            request: Request, payload: dict = Body(...)
        ) -> JSONResponse:
            from .core.web_users import verify_password

            client_ip = request.client.host if request.client else "unknown"
            retry_after = login_limiter.retry_after(client_ip)
            if retry_after is not None:
                return JSONResponse(
                    {"error": "Too many failed logins. Try again shortly."},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )

            username = str(payload.get("username", ""))
            password = str(payload.get("password", ""))
            valid = await run_in_threadpool(verify_password, username, password)
            if not valid:
                login_limiter.record_failure(client_ip)
                return JSONResponse(
                    {"error": "Invalid username or password"}, status_code=401
                )
            login_limiter.reset(client_ip)
            session_token = sessions.create(username)
            response = JSONResponse({"status": "ok", "username": username})
            response.set_cookie(
                SESSION_COOKIE, session_token, httponly=True, samesite="lax"
            )
            return response

        @app.post("/api/auth/logout")
        async def auth_logout(request: Request) -> JSONResponse:
            sessions.revoke(request.cookies.get(SESSION_COOKIE))
            response = JSONResponse({"status": "ok"})
            response.delete_cookie(SESSION_COOKIE)
            return response

        @app.post("/api/queue/submit-download")
        async def queue_submit_download(
            request: Request, payload: dict = Body(...)
        ) -> JSONResponse:
            assert job_queue is not None  # always set together with multiuser=True
            try:
                job = job_queue.submit(
                    request.state.username,
                    {
                        "owner": request.state.username,
                        "selected_indices": payload.get("selected_indices", []),
                        "config": payload.get("config", {}),
                        "list_id": payload.get("list_id"),
                    },
                )
            except QueueFullError as exc:
                # Built from the exception's own fields, not str(exc): an
                # exception message is written for a log reader, and putting
                # one in a response body is how internals end up in front of
                # whoever is calling. The caller still learns everything
                # actionable — how many they have queued, and the limit.
                logger.info(
                    "Queue submission refused for %s (%d/%d)",
                    request.state.username,
                    exc.pending,
                    exc.limit,
                )
                return JSONResponse(
                    {
                        "error": "Too many downloads already queued.",
                        "pending": exc.pending,
                        "limit": exc.limit,
                    },
                    status_code=429,
                )
            return JSONResponse({"job_id": job.id, "status": job.status.value})

        @app.get("/api/queue/mine")
        async def queue_mine(request: Request) -> JSONResponse:
            assert job_queue is not None  # always set together with multiuser=True
            jobs = job_queue.list_for(request.state.username)
            return JSONResponse({"jobs": [j.to_dict() for j in jobs]})

        @app.get("/api/quota/mine")
        async def quota_mine(request: Request) -> JSONResponse:
            """This account's own usage against its own limits.

            Not admin-gated: it is about the caller, and being refused a
            download without being able to see why is the kind of opacity
            that generates support requests.
            """
            from .core.web_users import quota_usage

            usage = await run_in_threadpool(quota_usage, request.state.username)
            return JSONResponse(usage)

        # ── Administration ────────────────────────────────────────────────
        #
        # Everything below needs the `admin` role. Accounts were flat until
        # now, which is why /api/metrics hides instance-wide counters in
        # multi-user mode — there was nobody to show them to. There is now,
        # so an admin sees them and an ordinary account still does not.
        async def _require_admin(request: Request) -> str:
            from .core.web_users import is_admin

            username = request.state.username
            if not await run_in_threadpool(is_admin, username):
                # 404, not 403: whether an admin API exists on this instance
                # is not something an ordinary account needs to learn.
                raise HTTPException(status_code=404, detail="Not found")
            return username

        @app.get("/api/admin/users")
        async def admin_list_users(request: Request) -> JSONResponse:
            from .core.web_users import list_users, quota_usage

            await _require_admin(request)
            users = await run_in_threadpool(list_users)
            for user in users:
                user["usage"] = await run_in_threadpool(quota_usage, user["username"])
            return JSONResponse({"users": users})

        @app.post("/api/admin/quota")
        async def admin_set_quota(
            request: Request, payload: dict = Body(...)
        ) -> JSONResponse:
            from .core.web_users import set_quota

            await _require_admin(request)
            username = str(payload.get("username", ""))
            tracks = payload.get("daily_track_quota")
            size = payload.get("daily_byte_quota")
            updated = await run_in_threadpool(
                lambda: set_quota(
                    username,
                    daily_track_quota=None if tracks is None else int(tracks),
                    daily_byte_quota=None if size is None else int(size),
                )
            )
            if not updated:
                return JSONResponse({"error": "No such user"}, status_code=404)
            return JSONResponse({"ok": True})

        @app.post("/api/admin/role")
        async def admin_set_role(
            request: Request, payload: dict = Body(...)
        ) -> JSONResponse:
            from .core.web_users import WebUserError, set_role

            await _require_admin(request)
            try:
                updated = await run_in_threadpool(
                    set_role,
                    str(payload.get("username", "")),
                    str(payload.get("role", "")),
                )
            except WebUserError:
                return JSONResponse({"error": "Unable to update role"}, status_code=400)
            if not updated:
                return JSONResponse({"error": "No such user"}, status_code=404)
            return JSONResponse({"ok": True})

        @app.get("/api/admin/queue")
        async def admin_queue(request: Request) -> JSONResponse:
            await _require_admin(request)
            assert job_queue is not None
            return JSONResponse({"jobs": [j.to_dict() for j in job_queue.list_all()]})


def _register_ops_routes(
    app: FastAPI,
    api: MornyeAPI,
    manager: ConnectionManager,
    token: str | None,
    multiuser: bool,
    sessions: Any,
    job_queue: Any,
) -> None:
    """Liveness (/healthz), metrics and the auth status probe. Split out of create_app (M2)."""

    # ── Operations: liveness and metrics ──────────────────────────────────
    #
    # /healthz is deliberately outside /api/, and therefore outside the
    # session gate: a container orchestrator has no cookie, and a health
    # check that needs credentials is one that reports "unhealthy" for the
    # wrong reason. It returns no data about the instance beyond "the process
    # is answering", so there is nothing there to protect.
    #
    # /metrics does expose real information (which providers are failing, how
    # much has been downloaded), so it sits under /api/ and inherits whatever
    # auth is configured.
    @app.get(HEALTH_PATH)
    async def healthz() -> JSONResponse:
        """Liveness. docker-compose.example.yml used to poll `/` for this,
        which downloads and renders the whole frontend to answer a yes/no
        question — and would go on succeeding if every backend component
        behind it were broken.
        """
        # Status and nothing else. Everything this used to add — version,
        # whether auth is on, how many clients are connected — is a free
        # fingerprint of the instance for anyone who can reach the port, and
        # this is the one endpoint deliberately outside the auth gate. The
        # same fields are in /api/metrics, behind whatever auth is set.
        return JSONResponse({"status": "ok"})

    @app.get("/api/metrics")
    async def metrics(request: Request) -> JSONResponse:
        """Counters worth watching on a long-running instance.

        provider_stats has been recording per-API successes and failures all
        along, purely to order providers by reliability; nothing ever showed
        it to anyone.
        """
        from .core import provider_stats
        from .core.progress import DownloadManager

        payload: dict[str, Any] = {
            "version": api.app_version,
            "multiuser": multiuser,
            "auth": bool(token) or multiuser,
        }

        # Everything below is instance-wide: provider stats, download totals
        # and queue depth aggregate every account's activity, and the client
        # count says how many other people are connected. In single-user mode
        # that is the operator looking at their own instance. In multi-user
        # mode it is one account being told how much the others are doing, so
        # it is shown only to an admin (see core/web_users.py, which grew
        # roles for exactly this). The counters keep being recorded either
        # way; only this projection is narrowed.
        visible = not multiuser
        if multiuser:
            from .core.web_users import is_admin

            visible = await run_in_threadpool(
                is_admin, getattr(request.state, "username", None)
            )

        if visible:
            payload["providers"] = await run_in_threadpool(provider_stats.snapshot)
            payload["websocket_clients"] = manager.count()

            with contextlib.suppress(Exception):
                payload["downloads"] = await DownloadManager().get_stats()

            if job_queue is not None:
                jobs = job_queue.list_all()
                counts: dict[str, int] = {}
                for job in jobs:
                    counts[job.status.value] = counts.get(job.status.value, 0) + 1
                payload["queue"] = {"total": len(jobs), "by_status": counts}

        return JSONResponse(payload)

    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> JSONResponse:
        """Always registered, regardless of `multiuser` — lets the frontend
        decide whether to show a login screen at all without needing to
        know the server's configuration ahead of time. `logged_in` is
        always True when multiuser is off (nothing to log into).
        """
        if not multiuser:
            return JSONResponse({"multiuser": False, "logged_in": True})
        username = sessions.username_for(request.cookies.get(SESSION_COOKIE))
        return JSONResponse({"multiuser": True, "logged_in": username is not None})


def _register_method_dispatch(
    app: FastAPI, api_for: Callable[[Request], MornyeAPI], multiuser: bool
) -> None:
    """POST /api/<method>: every method in ALLOWED_METHODS, as the shim calls it.

    Split out of create_app (M2).
    """

    # ── Dynamic dispatcher for every whitelisted Api method ────────────────
    @app.post("/api/{method_name}")
    async def call_method(
        request: Request, method_name: str, payload: Any = Body(default=None)
    ) -> JSONResponse:
        if method_name not in ALLOWED_METHODS:
            return JSONResponse(
                {"error": f"Unknown or disallowed method: {method_name}"},
                status_code=404,
            )
        password = None
        if isinstance(payload, dict):
            password = payload.get("password")
        elif isinstance(payload, list) and len(payload) > 1:
            password = payload[1]
        if (
            method_name in {"save_network_destination", "test_network_destination"}
            and password
            and request.url.scheme != "https"
        ):
            return JSONResponse(
                {
                    "error": "Network destination passwords may only be sent to this web interface "
                    "over HTTPS. Use the desktop app or configure TLS."
                },
                status_code=400,
            )
        if multiuser and method_name in (
            NETWORK_DESTINATION_ADMIN_METHODS
            | EXTENSION_SETTINGS_ADMIN_METHODS
            | FLACORA_ADMIN_METHODS
            | LINK_ADMIN_METHODS
            | STORAGE_ADMIN_METHODS
            | CONNECT_ADMIN_METHODS
            | BACKUP_ADMIN_METHODS
            | REGISTRY_ADMIN_METHODS
        ):
            from .core.web_users import is_admin

            if not await run_in_threadpool(
                is_admin, getattr(request.state, "username", None)
            ):
                return JSONResponse({"error": "Not found"}, status_code=404)
        # Per-account in multi-user mode, so two people searching at once no
        # longer overwrite each other's current_tracks.
        target = api_for(request)
        fn = getattr(target, method_name, None)
        if fn is None:
            return JSONResponse(
                {"error": f"No such method: {method_name}"}, status_code=404
            )

        args: list = []
        kwargs: dict = {}
        if isinstance(payload, list):
            args = payload
        elif isinstance(payload, dict):
            kwargs = payload
        # else: no body / None -> call with no arguments

        try:
            # Every Api method is synchronous (some spawn their own internal
            # threads for long-running work and return immediately; a few,
            # like get_latest_version(), call asyncio.run() internally,
            # which would raise if called directly inside this async route —
            # running them in a worker thread avoids that).
            result = await run_in_threadpool(fn, *args, **kwargs)
        except TypeError:
            # Log the real exception (may include argument values/internal
            # details) server-side only; the client gets a generic message
            # so internals (paths, types, library versions, ...) aren't
            # exposed to whatever is calling this HTTP API.
            logger.exception("Bad arguments calling %s", method_name)
            return JSONResponse(
                {"error": f"Bad arguments for {method_name}"}, status_code=400
            )
        except Exception:
            logger.exception("Error calling %s", method_name)
            return JSONResponse(
                {"error": f"Internal error while calling {method_name}"},
                status_code=500,
            )

        return JSONResponse({"result": result})


def _register_file_routes(
    app: FastAPI, api_for: Callable[[Request], MornyeAPI], multiuser: bool
) -> None:
    """The server-side folder browser, media streaming and the home folder.

    Split out of create_app (M2).
    """
    # ── Server-side folder browser (replaces the native folder dialog) ─────
    #
    # Both handlers below answer with one account's private view of the
    # filesystem: the folder it downloads into, and what is inside it.
    # Neither response carries a validator, which leaves a browser or an
    # intermediary free to reuse it heuristically — and on a shared machine
    # in multi-user mode, the next reuse can be for a different account. In
    # single-user mode there is nobody to reuse it for, so nothing is added.
    _private_headers = {"Cache-Control": "no-store"} if multiuser else None

    # `def`, not `async def`: listing a directory is blocking I/O (slow on a
    # NAS share), and FastAPI runs a plain function in its threadpool instead
    # of on the event loop that also carries the progress WebSocket.
    @app.get("/api/browse-folder")
    def browse_folder(request: Request, path: str | None = None) -> JSONResponse:
        target_api = api_for(request)
        # In multi-user mode the approved roots are the caller's account_roots,
        # and browsing starts in its own download folder — landing
        # someone in $HOME would show them the other accounts by name.
        root = str(Path.home()) if not multiuser else target_api.download_dir
        try:
            # Resolve the requested path to a canonical, absolute form and
            # confirm it is an approved root or inside one *before* it is
            # listed. Only `base`, set by this check, is used from here on.
            requested = os.path.realpath(os.path.expanduser(path or root))
            approved_roots = [
                os.path.realpath(r)
                for r in target_api.account_roots or [Path(target_api.download_dir)]
            ]
            if not multiuser:
                approved_roots.append(os.path.realpath(Path.home()))
            for approved_root in approved_roots:
                if requested == approved_root:
                    base = Path(approved_root)
                    break
                if requested.startswith(approved_root.rstrip(os.sep) + os.sep):
                    base = Path(requested)
                    break
            else:
                return JSONResponse(
                    {"error": "Access denied: path is outside approved directories"},
                    status_code=403,
                    headers=_private_headers,
                )
            if not base.is_dir():
                base = Path(root).resolve()
            directories = sorted(
                (
                    p.name
                    for p in base.iterdir()
                    if p.is_dir() and not p.name.startswith(".")
                ),
                key=str.lower,
            )
            files = sorted(
                (
                    p.name
                    for p in base.iterdir()
                    if p.is_file() and not p.name.startswith(".")
                ),
                key=str.lower,
            )
        except Exception:
            logger.exception("Error browsing folder %r", path)
            return JSONResponse(
                {"error": "Unable to browse this folder"},
                status_code=400,
                headers=_private_headers,
            )
        parent = str(base.parent) if base.parent != base else None
        return JSONResponse(
            {
                "path": str(base),
                "parent": parent,
                "directories": directories,
                "files": files,
            },
            headers=_private_headers,
        )

    # Also a plain `def`, for the same reason as the folder browser above.
    @app.get("/api/media")
    def media(request: Request, path: str):
        """Streams an audio file (or a player copy of it) with Range support,
        so the in-page player can seek. Same approved roots as the folder
        browser: in multi-user mode only the caller's account_roots."""
        from .core.media_server import content_type_for
        from .core.paths import cache_path

        target_api = api_for(request)
        if not path or "\x00" in path:
            return PlainTextResponse("Bad path", status_code=400)
        roots = [
            *(
                os.path.realpath(r)
                for r in target_api.account_roots or [Path(target_api.download_dir)]
            ),
            os.path.realpath(cache_path("playback")),
        ]
        if not multiuser:
            roots.append(os.path.realpath(Path.home()))
            # A mounted network share the Player was pointed at, as the
            # desktop window's media server allows (api_mixins/library_tools).
            from .core.network_paths import network_roots

            roots.extend(os.path.realpath(root) for root in network_roots())
        try:
            full = os.path.realpath(os.path.expanduser(path))
        except (OSError, ValueError):
            return PlainTextResponse("Bad path", status_code=400)
        # Containment first, existence second: a path outside the approved
        # roots is never probed on disk, so it cannot be told apart from a
        # missing one. Only `full`, after this check, is ever used.
        # (A file is never a root itself, so "inside" is a plain prefix test.)
        for root in roots:
            if full.startswith(root.rstrip(os.sep) + os.sep):
                if not os.path.isfile(full):
                    break
                return FileResponse(
                    full,
                    media_type=content_type_for(Path(full)),
                    headers={"Cache-Control": "no-store"},
                )
        return PlainTextResponse("Not found", status_code=404)

    @app.get("/api/get-home-dir")
    async def get_home_dir(request: Request) -> JSONResponse:
        """Where the folder browser should start.

        Named for what the frontend calls it. In multi-user mode it is the
        account's own download folder, not the OS home — the browser is only
        allowed inside that root there, so handing back $HOME would just
        start people somewhere they cannot open.
        """
        if multiuser:
            return JSONResponse(
                {"home_dir": api_for(request).download_dir},
                headers=_private_headers,
            )
        return JSONResponse({"home_dir": str(Path.home())})


def _register_websocket(
    app: FastAPI,
    manager: ConnectionManager,
    registry: ApiRegistry,
    token: str | None,
    multiuser: bool,
    sessions: Any,
) -> None:
    """The /ws push channel (log, progress, metadata). Split out of create_app (M2)."""

    # Mornye Connect: a tab names its device in ``/ws?device=<id>``. When its
    # last socket closes the device leaves the account's hub, after a grace
    # period so a reload (or a dropped Wi-Fi second) does not make it vanish.
    connect_sockets: dict[tuple[str | None, str], int] = {}

    def connect_device_closed(owner: str | None, device: str) -> None:
        key = (owner, device)
        connect_sockets[key] = connect_sockets.get(key, 1) - 1
        if connect_sockets[key] > 0:
            return

        def gone() -> None:
            if connect_sockets.get(key, 0) <= 0:
                connect_sockets.pop(key, None)
                from .core.connect.hub import get_connect_hub

                get_connect_hub(owner).unregister(device)

        asyncio.get_running_loop().call_later(CONNECT_GRACE_S, gone)

    # ── WebSocket: push channel for log/progress/metadata/etc. ─────────────
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        # Neither middleware above runs for WebSocket upgrades — @app.middleware
        # ("http") only sees scope["type"] == "http" — so *both* gates have to be
        # repeated here. This channel carries every push event the app emits
        # (logs, progress, metadata, on-disk paths), so leaving either one out
        # means an unauthenticated client can watch everything the instance does.
        if token:
            supplied = ws.query_params.get(WEB_TOKEN_QUERY_PARAM) or ws.cookies.get(
                WEB_TOKEN_COOKIE
            )
            if not _token_matches(supplied, token):
                await ws.close(code=1008)  # 1008 = Policy Violation
                return
        ws_owner: str | None = None
        if multiuser:
            assert sessions is not None  # always set together with multiuser=True
            ws_owner = sessions.username_for(ws.cookies.get(SESSION_COOKIE))
            if ws_owner is None:
                await ws.close(code=1008)
                return
            # Make sure the account's Api exists now, so events it emits have
            # somewhere to be addressed even before its first API call.
            registry.get(ws_owner)
        await manager.connect(ws, owner=ws_owner)
        device = (ws.query_params.get("device") or "").strip()[:128]
        if device:
            key = (ws_owner, device)
            connect_sockets[key] = connect_sockets.get(key, 0) + 1
        try:
            while True:
                # The frontend doesn't need to send anything; this just
                # keeps the connection open and detects disconnects.
                await ws.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(ws)
        except Exception:
            manager.disconnect(ws)
        finally:
            if device:
                connect_device_closed(ws_owner, device)


def _register_v1_api(
    app: FastAPI,
    api_for: Callable[[Request], MornyeAPI],
    manager: ConnectionManager,
    token: str | None,
    multiuser: bool,
    job_queue: Any,
) -> Any:
    """The versioned REST API under /api/v1. Split out of create_app (M2).

    Returns its DownloadService: the --web-multiuser queue handler set up at
    the top of create_app runs downloads through it, and looks the name up
    when a job runs, so create_app binds it before any job can start.
    """
    # ── The versioned REST API (/api/v1) ──────────────────────────────────
    #
    # Additive: the RPC bridge above is untouched and the frontend still uses
    # it. This is the surface for everything that is *not* our frontend —
    # bots, scripts, other services — which needs a declared schema rather
    # than a list of GUI method names. See webapi/__init__.py.
    #
    # Mounted after the middleware that gates /api/*, so it inherits the same
    # token and session auth rather than reimplementing either.
    from .application import ApiAdapter, DownloadService, EventBus, JobService
    from .webapi import ApiDeps, build_v1_router

    application_events = EventBus()
    application_events.subscribe(
        "job.created",
        lambda payload: manager.broadcast("applicationEvent", ["job.created", payload]),
    )
    application_events.subscribe(
        "job.started",
        lambda payload: manager.broadcast("applicationEvent", ["job.started", payload]),
    )
    application_events.subscribe(
        "job.completed",
        lambda payload: manager.broadcast(
            "applicationEvent", ["job.completed", payload]
        ),
    )
    application_events.subscribe(
        "job.failed",
        lambda payload: manager.broadcast("applicationEvent", ["job.failed", payload]),
    )
    application_events.subscribe(
        "job.cancelled",
        lambda payload: manager.broadcast(
            "applicationEvent", ["job.cancelled", payload]
        ),
    )
    for event_name in (
        "job.retrying",
        "job.paused",
        "job.resumed",
        "job.item.updated",
    ):

        def broadcast_application_event(payload: Any, name: str = event_name) -> None:
            manager.broadcast("applicationEvent", [name, payload])

        application_events.subscribe(
            event_name,
            broadcast_application_event,
        )
    from .application.metadata_service import MetadataService

    application_download_service = DownloadService(
        event_bus=application_events,
        # Real metadata, not the compatibility stub (see app.py).
        metadata_service=MetadataService(compatibility_fallback=False),
    )
    application_job_service = JobService(
        download_service=application_download_service,
        event_bus=application_events,
    )
    application_adapter = ApiAdapter(
        job_service=application_job_service,
        start_background=True,
        event_bus=application_events,
    )
    app.state.application_download_service = application_download_service
    app.state.application_job_service = application_job_service
    app.state.application_adapter = application_adapter

    app.include_router(
        build_v1_router(
            ApiDeps(
                api_for=api_for,
                multiuser=multiuser,
                token_required=bool(token),
                # The v1 single-user API has its own application job service.
                # ``download_queue`` is the legacy GUI queue and accepts a
                # different payload shape (indices/tracks), so handing it a
                # v1 URL job silently completed zero tracks.
                job_queue=job_queue if multiuser else None,
                adapter=application_adapter if not multiuser else None,
                download_service=application_download_service,
                username_for=lambda request: getattr(request.state, "username", None),
            )
        )
    )
    return application_download_service


def _register_frontend(app: FastAPI) -> None:
    """The page itself (with the shim and security headers), and the static files.

    Split out of create_app (M2).
    """

    # ── Frontend: same static files the desktop build uses, with a small
    #    script injected so window.pywebview.api exists in a plain browser.
    @app.get("/")
    async def index(request: Request) -> HTMLResponse:
        html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        # A file, not inline script: the page's Content-Security-Policy runs
        # scripts only from this origin (F1). web-shim.js sets
        # window.__MORNYE_WEB_MODE__ itself.
        inject = '<script src="/web-shim.js"></script>\n'
        # Before the first app script. index.html marks the spot with a
        # comment, because matching the script tag itself silently dropped the
        # shim (and with it every API call) whenever that tag changed shape —
        # a bumped `?v=` once, the timestamped loader another time.
        marker = "<!--MORNYE-APP-SCRIPTS"
        if marker in html:
            html = html.replace(marker, inject + marker, 1)
        else:
            html = re.sub(
                r'(<script src="toast-system\.js[^"]*"></script>)',
                lambda m: inject + m.group(1),
                html,
                count=1,
            )
        # Marks the document as browser-served before the first paint, so CSS
        # can drop the chrome that only makes sense in the pywebview window
        # (the frameless titlebar and its traffic-light buttons, which call
        # window methods that don't exist here). The desktop build loads
        # index.html straight from disk and never hits this route, so its
        # <body> stays unclassed.
        #
        # Anchored after </head> rather than replacing the first "<body>" in
        # the file: index.html's pre-paint script carries a comment that says
        # "not at the top of <body>", and a plain first-occurrence replace
        # rewrote *that* — leaving the real tag unclassed, so every
        # body.web-mode rule silently did nothing in the browser (the desktop
        # titlebar stayed visible there, complete with buttons that call
        # pywebview methods a browser doesn't have).
        head_end = html.find("</head>")
        body_at = html.find("<body>", head_end if head_end != -1 else 0)
        if body_at != -1:
            html = (
                html[:body_at]
                + '<body class="web-mode">'
                + html[body_at + len("<body>") :]
            )
        return HTMLResponse(html, headers=_page_security_headers(request))

    @app.get("/web-shim.js")
    async def web_shim() -> FileResponse:
        return FileResponse(
            FRONTEND_DIR / "web-shim.js", media_type="application/javascript"
        )

    # Everything else (app.js, css/, assets/...) served as-is.
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR)), name="frontend")


def queued_url_config(
    queue_config: dict, download_dir: str, saved_settings: dict | None = None
):
    """The config a queued POST /api/v1/downloads job runs with.

    The job starts from the account's own download folder. MornyeConfig()
    alone defaults it to ./Downloads, relative to the working directory, so
    in the Docker image (WORKDIR /app) every REST download of a multi-user
    account landed in a shared /app/Downloads instead of the account's folder
    the Web UI uses (issue #288). The route already drops a request's
    output_dir in multi-user mode; one that does reach here wins.

    Its folder layout and filename format are the saved Settings, so a REST
    client (an Apple Shortcut) gets the same Artist/Album folders as the Web
    UI rather than every file loose in the folder.
    """
    from .core.config import MornyeConfig, apply_output_layout

    config = MornyeConfig()
    config.output.directory = Path(download_dir).expanduser()
    apply_output_layout(config.output, saved_settings)
    if "quality" in queue_config:
        config.download.quality = queue_config["quality"]
    if "output_dir" in queue_config:
        config.output.directory = Path(queue_config["output_dir"]).expanduser()
    return config


def create_app(token: str | None = None, multiuser: bool = False) -> FastAPI:
    """`multiuser=True` gives every account its own MornyeAPI instance,
    download folder and event stream — see the note on SESSION_COOKIE above
    for what is isolated and what is still shared machine-wide.
    """
    manager = ConnectionManager()
    # The shared instance. In single-user mode it is the only one, and its
    # events go to every connected browser (owner=None), exactly as before.
    api = MornyeAPI()
    setattr(api, "_ws_broadcast", manager.broadcast)
    if not multiuser:
        api._restore_download_dir()

    registry = ApiRegistry(manager, api.download_dir)

    if multiuser:
        from .core.web_users import has_admin

        if not has_admin():
            logger.warning(
                "No account is an admin: nobody can change the server-wide "
                "settings, and the settings, profiles and links saved before "
                "accounts had their own are waiting for one. Make an account "
                "admin with: mornye --web-user-role USERNAME admin"
            )

        # Mornye Link is one per process, and a paired phone sees the whole
        # library: its Connect devices are MORNYE_LINK_ACCOUNT's, else the
        # first admin's.
        from .core.link_env import link_env
        from .link_server import get_link_server

        link_account = link_env().account
        warned: set[str] = set()

        def link_owner() -> str | None:
            return link_connect_owner(link_account, warned)

        get_link_server().connect_owner = link_owner

    def api_for(request: Request) -> MornyeAPI:
        """The Api instance a request should act on.

        Single-user mode has exactly one; multi-user mode has one per
        account, so two people searching at the same time no longer
        overwrite each other's `current_tracks`.
        """
        if not multiuser:
            return api
        return registry.get(getattr(request.state, "username", None))

    # Exposed on app.state so tests (and anything embedding this app) can
    # observe which instance a request actually reached, rather than having
    # to infer it from a response that would look identical either way.
    app_state_api = api
    sessions: Any = None
    job_queue: Any = None
    login_limiter = LoginRateLimiter()
    if multiuser:
        from .core.job_queue import JobQueue
        from .core.web_users import SessionStore, check_quota

        sessions = SessionStore()

        def _quota_check(owner: str) -> None:
            """Refuses a submission that would exceed the account's quota.

            Injected into JobQueue rather than implemented there: the queue
            deliberately knows nothing about accounts (see its docstring), and
            "how much may this person download" is a question about accounts.
            """
            check_quota(owner)

        def _run_queued_download(payload: dict) -> dict:
            # The owner rides in the payload so the worker downloads into
            # *their* folder and their browser gets the progress events —
            # the queue thread has no request to read it from.
            owner_api = registry.get(payload.get("owner"))

            # Two shapes reach this handler. The frontend submits tracks it
            # has already fetched, by index into the account's current_tracks
            # (`selected_indices`); /api/v1/downloads submits a bare URL,
            # because a REST client has no notion of a fetch that happened
            # earlier in someone's browser session. Resolving a URL is the
            # same fetch_metadata() the GUI runs, so both end up on one path.
            # A third shape comes from the scheduler: a subscription's new
            # tracks, carried whole (see api_mixins/subscriptions.py), which
            # run_download_job() can execute without a tracklist in memory.
            if "tracks" in payload:
                return owner_api.run_download_job(payload)
            if "selected_indices" in payload:
                owner_api.download_tracks(
                    payload["selected_indices"],
                    payload.get("config", {}),
                    payload.get("list_id"),
                )
            elif not (payload.get("config") or {}).get("output_dir"):
                # The account's saved Settings, as a download from its page
                # would run: queued_url_config() carried only the folder
                # layout and quality, so services, conversion, lyrics and
                # Hi-Res verification were silently the defaults.
                owner_api.download_link_with_settings(
                    payload["url"], payload.get("config") or {}
                )
            else:
                # A job naming its own folder (one queued before the route
                # began dropping output_dir in multi-user mode): only this
                # path can write anywhere but the account's download folder.
                from .core.config import DownloadRequest

                config = queued_url_config(
                    payload.get("config") or {},
                    owner_api.download_dir,
                    owner_api.account_config(owner_api.load_settings()),
                )
                request = DownloadRequest(
                    sources=[payload["url"]],
                    config=config,
                )
                from .core.progress import batch_tag

                # So the link lands in this account's own history.
                with batch_tag(payload.get("owner") or "", None, None):
                    asyncio.run(application_download_service.download(request))
            return {"status": "dispatched"}

        job_queue = JobQueue(
            handler=_run_queued_download,
            workers=1,
            # Survives a restart — see core/job_queue.py's docstring. This is
            # the deployment the queue exists for (headless, on a NAS), and
            # the one where a lost backlog is least likely to be noticed.
            persist=True,
            quota_check=_quota_check,
            # Its own rows only: single-user --web persists into the same
            # table (see below), with payloads this handler cannot read.
            kind="multiuser",
        )
        # Every account Api built from here on gets it (see _build); none has
        # been built yet — the first is created by the first request.
        registry.download_queue = job_queue

    # Single-user --web runs its downloads through a persisted queue as well,
    # and for the reason multi-user's exists: this is the headless deployment,
    # restarted by container updates and reboots nobody is watching. Each
    # batch is written down before it starts — the tracks themselves, not
    # positions in a tracklist that lives only in memory — and whatever a
    # restart cut short is put back and runs again, skipping what is already
    # on disk (see MornyeAPI.download_tracks). Kept apart from
    # `job_queue`: that is multi-user's account-aware queue, and /api/metrics
    # and the v1 API read its presence as "multi-user".
    download_queue: Any = None
    if not multiuser:
        from .core.job_queue import JobQueue

        download_queue = JobQueue(
            handler=api.run_download_job,
            workers=1,
            persist=True,
            kind="single-user",
            # One user, so no one to crowd out: the per-owner cap only
            # refused (and, for a subscription check, lost) the 51st of a
            # large batch of new releases (issue #271).
            max_pending_per_owner=None,
        )
        api._download_queue = download_queue

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        manager.bind_loop(asyncio.get_running_loop())
        # Mirrors what _on_loaded() does for the desktop window, minus the
        # window-specific bits (there is no self._window in web mode, so
        # every push below goes out over the WebSocket only).
        await run_in_threadpool(
            api.log, "Python backend connected (web mode).", "debug"
        )
        await run_in_threadpool(
            api.log,
            f"Default download folder: {api.download_dir}",
            "debug",
        )
        await run_in_threadpool(api._check_ffmpeg_startup)
        await run_in_threadpool(api._check_node_startup)
        try:
            from .extensions.manager import ExtensionManager

            # Explicit, because the comment that used to sit here said "no
            # auto-install by default" while the constructor's default is
            # True — so it did bootstrap, and had done all along. Behaviour
            # unchanged; only the claim about it was wrong. In practice this
            # is a no-op under `mornye --web`: launcher.amain() has already
            # run the bootstrap, and ExtensionManager skips a repeat within
            # $MORNYE_EXT_UPDATE_INTERVAL (_startup_registry_checks). It
            # matters when webapp is started directly, e.g.
            # `python -m mornye.webapp`. Later updates need no hook here:
            # every download re-runs the same check once the interval is up.
            await run_in_threadpool(ExtensionManager, auto_install_downloads=True)
        except Exception as e:
            await run_in_threadpool(api.log, f"Extension init error: {e}", "warn")
        api._push("loadHistoryAndProfiles")
        api._push("__set_version_label", api.app_version)
        if download_queue is not None:
            # Nothing has been submitted yet at this point, so anything queued
            # or running is what the queue restored from the last process.
            waiting = [
                job
                for job in download_queue.list_all()
                if job.status.value in ("queued", "running")
            ]
            if waiting:
                tracks = sum(len(job.payload.get("tracks") or []) for job in waiting)
                await run_in_threadpool(
                    api.log,
                    f"Resuming {len(waiting)} download(s) ({tracks} track(s)) cut "
                    "short by the last restart; tracks already on disk are skipped.",
                    "info",
                )
        # Scheduled subscriptions (Following view). In multi-user mode each
        # subscription is checked, and downloaded, by its own account's Api
        # instance — into that account's folder.
        # Mornye Link (link_server.py): back on if it was left on.
        from .link_server import get_link_server

        link_server = get_link_server()
        link_server.connect.configure_download_queue(
            job_queue if multiuser else download_queue,
            lambda owner: registry.get(owner) if multiuser else api,
        )
        api._link_autostart()
        scheduler = api._start_subscription_scheduler(
            (lambda owner: registry.get(owner or None)) if multiuser else None
        )
        # Fix Local Files' scheduled check of the download folder. One folder
        # per instance: multi-user accounts each have their own, so there it
        # runs only from a scan the account starts itself.
        autofix_stop = None if multiuser else api._start_local_autofix_scheduler()
        # Automatic backups hold one operator's data: not with accounts.
        backup_stop = None if multiuser else api._start_auto_backup_scheduler()
        yield
        # Everything else here is process-lifetime state (threads, in-memory
        # sessions/queue) that dies with the process anyway; the scheduler is
        # stopped so an app torn down in-process stops checking.
        await run_in_threadpool(scheduler.stop)
        # A transfer waiting on a phone would hold the process open.
        await run_in_threadpool(link_server.connect.close)
        if autofix_stop is not None:
            autofix_stop.set()
        if backup_stop is not None:
            backup_stop.set()
        # uvicorn raises a SIGTERM again once it has shut down, which would end
        # the process in the middle of a lyrics write.
        await run_in_threadpool(bulk_lyrics.stop_all)

    app = FastAPI(title="Mornye Web", lifespan=_lifespan)
    app.state.shared_api = app_state_api
    app.state.api_registry = registry
    app.state.job_queue = job_queue
    app.state.download_queue = download_queue

    @app.middleware("http")
    async def _no_cache_frontend(request, call_next):
        response = await call_next(request)
        # F1: on every response. nosniff stops a browser running an uploaded
        # or proxied file as a script or stylesheet of another type; the
        # referrer stays on this origin (cover and preview hosts are told
        # nothing about the page that asked).
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.endswith((".js", ".css", ".html")):
            response.headers["Cache-Control"] = (
                "no-store, no-cache, must-revalidate, max-age=0"
            )
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    _install_token_gate(app, token=token)
    _register_multiuser_routes(
        app,
        multiuser=multiuser,
        sessions=sessions,
        job_queue=job_queue,
        login_limiter=login_limiter,
    )
    _register_ops_routes(
        app,
        api=api,
        manager=manager,
        token=token,
        multiuser=multiuser,
        sessions=sessions,
        job_queue=job_queue,
    )
    _register_method_dispatch(app, api_for=api_for, multiuser=multiuser)
    _register_file_routes(app, api_for=api_for, multiuser=multiuser)
    _register_websocket(
        app,
        manager=manager,
        registry=registry,
        token=token,
        multiuser=multiuser,
        sessions=sessions,
    )
    application_download_service = _register_v1_api(
        app,
        api_for=api_for,
        manager=manager,
        token=token,
        multiuser=multiuser,
        job_queue=job_queue,
    )
    _register_subsonic(app, api, multiuser=multiuser)
    _register_frontend(app)

    return app


def _register_subsonic(app: FastAPI, api: MornyeAPI, multiuser: bool) -> None:
    """The Subsonic API under /rest (webapi/subsonic.py). Answers only once
    MORNYE_SUBSONIC_PASSWORD or MORNYE_SUBSONIC_API_KEY is set; a scan syncs
    the download folder and the existing library folders."""
    from .core.env import env_value
    from .webapi.subsonic import build_subsonic_router

    def roots() -> list[str]:
        extra = env_value("MORNYE_LIBRARY_SCAN_DIRS", "") or ""
        folders = [api.download_dir, *(p.strip() for p in extra.split(","))]
        return list(dict.fromkeys(f for f in folders if f))

    # Registered before the frontend: its StaticFiles mount at "/" would
    # otherwise answer /rest/... with a 404.
    on_demand = _subsonic_on_demand(app, api, roots, multiuser)
    app.include_router(build_subsonic_router(roots, on_demand=on_demand))


def _subsonic_on_demand(app: FastAPI, api: MornyeAPI, roots, multiuser: bool):
    """Spotify tracks in Subsonic searches, downloaded when played
    (webapi/subsonic_on_demand.py). None unless MORNYE_SUBSONIC_ON_DEMAND
    is on."""
    from .webapi import subsonic_on_demand

    if not subsonic_on_demand.enabled():
        return None

    from .api_mixins.search import search_metadata_async
    from .core import subsonic as sub
    from .core.config import DownloadRequest

    async def download(spotify_id: str) -> str | None:
        # The download a POST /api/v1/downloads of the track's link runs:
        # into the download folder, with the saved folder layout and
        # filename format, through the installed extensions.
        # Subsonic has no accounts of its own: the first admin's settings.
        def saved_config():
            owner = link_connect_owner(None, set()) if multiuser else None
            account = app.state.api_registry.get(owner) if owner else api
            return queued_url_config(
                {},
                api.download_dir,
                account.account_config(account.load_settings()),
            )

        config = await asyncio.to_thread(saved_config)
        request = DownloadRequest(
            sources=[f"https://open.spotify.com/track/{spotify_id}"],
            config=config,
        )
        service = app.state.application_download_service
        # Its own loop on a worker thread, like the queued REST downloads:
        # the engine blocks in places, and /rest keeps answering meanwhile.
        report = await asyncio.to_thread(asyncio.run, service.download(request))
        found = [r.file_path for r in report.succeeded if r.file_path] + [
            s.file_path for s in report.skipped if s.file_path
        ]
        if not found:
            reasons = "; ".join(f.reason for f in report.failed if f.reason)
            logger.warning(
                "[subsonic] on-demand download of %s failed: %s",
                spotify_id,
                reasons or "no provider matched",
            )
            return None
        # The next library listing has it as an ordinary song.
        sub.start_scan(roots())
        return found[0]

    logger.info("[subsonic] on-demand Spotify tracks are on")
    return subsonic_on_demand.OnDemand(search_metadata_async, download)


def _warn_if_exposed(host: str, token: str | None) -> None:
    if host in ("127.0.0.1", "localhost"):
        return
    if token:
        logger.warning(
            "Binding Mornye's web GUI to %s exposes it beyond this machine. "
            "A --web-token is set, so requests need the token — but it travels "
            "as a plain-text query param/cookie with no HTTPS here, so treat "
            "this as basic access control, not a substitute for a trusted "
            "network or a real TLS-terminating reverse proxy.",
            host,
        )
    else:
        logger.warning(
            "Binding Mornye's web GUI to %s exposes it beyond this machine, "
            "with no authentication — anyone who can reach it can trigger "
            "downloads through your instance. Use 127.0.0.1 unless you have "
            "a specific, deliberate reason not to, and set --web-token (or put "
            "it behind your own authentication) if you do.",
            host,
        )


def _web_server(config: Any) -> Any:
    """uvicorn's server, ending what waits on a phone as soon as it is told to
    stop: it lets open requests finish before the app's shutdown, and playing
    a phone's song holds one for minutes."""
    import uvicorn

    from .link_server import close_link_transfers

    class Server(uvicorn.Server):
        def handle_exit(self, sig: int, frame: Any) -> None:
            # Not in the signal handler: closing takes locks.
            threading.Thread(target=close_link_transfers, daemon=True).start()
            super().handle_exit(sig, frame)

    return Server(config)


async def run_async(
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str | None = None,
    multiuser: bool = False,
) -> None:
    """Use this from code that is already running inside an asyncio event
    loop (e.g. launcher.py's amain(), itself started via asyncio.run()).
    Calling uvicorn.run() there would try to start a second event loop with
    its own asyncio.run() and raise 'asyncio.run() cannot be called from a
    running event loop' — this awaits the server directly instead.

    `token`: see resolve_web_token() / --web-token. None (default) keeps the
    instance unauthenticated, exactly like before this option existed.
    `multiuser`: see --web-multiuser / create_app()'s docstring.
    """
    import uvicorn

    from .app import configure_console_logging, saved_log_level

    # Same console the desktop window configures for itself: web mode shares
    # every download path with it, so it has to share the level and the
    # traceback-free formatter too. See app.configure_console_logging().
    configure_console_logging(saved_log_level())
    _warn_if_exposed(host, token)
    config = uvicorn.Config(
        create_app(token=token, multiuser=multiuser),
        host=host,
        port=port,
        log_level="info",
    )
    await _web_server(config).serve()


def run(
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str | None = None,
    multiuser: bool = False,
) -> None:
    """Use this only from plain (non-async) code, with no event loop already
    running — e.g. a standalone `python -m mornye.webapp` invocation.
    From inside launcher.py's amain() (async), use run_async() and await it
    instead, or this will raise the same nested-loop error it exists to avoid.
    """
    import uvicorn

    from .app import configure_console_logging, saved_log_level

    configure_console_logging(saved_log_level())
    _warn_if_exposed(host, token)
    config = uvicorn.Config(
        create_app(token=token, multiuser=multiuser),
        host=host,
        port=port,
        log_level="info",
    )
    server = _web_server(config)
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(3)  # as uvicorn.run: a failed start is no clean exit


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--web-token",
        dest="token",
        default=None,
        help=f"Shared secret required on every request; falls back to "
        f"${WEB_TOKEN_ENV}. Unset (default) means no authentication.",
    )
    parser.add_argument(
        "--web-multiuser",
        action="store_true",
        help="Require per-account login (see core/web_users.py to create "
        "accounts first) instead of (or alongside) --web-token.",
    )
    args = parser.parse_args()
    args.token = resolve_web_token(args.token)
    run(host=args.host, port=args.port, token=args.token, multiuser=args.web_multiuser)
