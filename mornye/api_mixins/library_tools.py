"""api_mixins/library_tools.py — tools for files already on disk.

Three surfaces, all reached from the "Fix Local Files" page:

* a manual tag editor (`read_file_tags` / `save_file_tags`),
* an audio analysis card with a spectrogram (`analyze_audio_file`),
* a library reorganiser (`plan_library_reorganize` / `apply_library_reorganize`).

Every path the frontend sends is checked against the same approved roots the
local tagger uses (the download folder, the home folder and the mounted
network shares).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.loop_runner import run_sync
from ..core.paths import inside_roots

logger = logging.getLogger(__name__)

#: The mounted shares, read at most this often. Reading them runs `mount`
#: on macOS, and the Player checks a path for every cover it draws.
_NETWORK_ROOTS_TTL_S = 15.0
_network_roots_state: dict[str, Any] = {"at": 0.0, "roots": []}
_network_roots_lock = threading.Lock()


def _network_roots_cached() -> list[Path]:
    with _network_roots_lock:
        if time.monotonic() - _network_roots_state["at"] > _NETWORK_ROOTS_TTL_S:
            try:
                from ..core.network_paths import network_roots

                roots = [root.resolve() for root in network_roots()]
            except Exception:
                roots = []
            _network_roots_state.update(at=time.monotonic(), roots=roots)
        return list(_network_roots_state["roots"])


#: Covers already shrunk for the Player, kept between launches: reading one
#: from a network share costs a round trip or more, so a library on a NAS
#: would otherwise be read again on every start.
_THUMB_DIR_NAME = "thumbs"


def _file_version(path: str) -> tuple[int, int] | None:
    """(mtime_ns, size) of a local file or of one on a direct network
    library (core/network_library.py); None when it cannot be read."""
    from ..core import network_library

    if network_library.is_remote(path):
        try:
            entry = network_library.stat(path)
        except Exception:
            return None
        return entry.mtime_ns, entry.size
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _thumb_cache_file(path: str, px: int) -> Path | None:
    version = _file_version(path)
    if version is None:
        return None
    from ..core import network_library
    from ..core.paths import data_path

    # The folder's mtime too, for a local song: one without its own cover
    # takes its album's from the folder (core/library_scan.py), which can
    # change (a cover.jpg added) without the song changing.
    folder = 0
    if not network_library.is_remote(path):
        with contextlib.suppress(OSError):
            folder = os.stat(os.path.dirname(path)).st_mtime_ns
    digest = hashlib.sha1(
        f"{path}\0{version[0]}\0{version[1]}\0{px}\0{folder}".encode(
            "utf-8", "surrogatepass"
        )
    ).hexdigest()
    return data_path(_THUMB_DIR_NAME, digest[:2], digest + ".jpg")


def _cached_thumbnail(path: str, px: int) -> bytes | None:
    """The shrunk cover of `path`, from disk when it was made before.

    An empty file records "no cover", so a file without one is not read
    again either. Editing the file changes its mtime/size and so the key.
    """
    from ..core import network_library
    from ..core.library_scan import thumbnail_jpeg

    target = _thumb_cache_file(path, px)
    if target is not None:
        try:
            return target.read_bytes() or None
        except OSError:
            pass
    try:
        if network_library.is_remote(path):
            # Read over the network: only the tag block, not the whole track.
            raw = network_library.thumbnail_jpeg(path, px)
        else:
            raw = thumbnail_jpeg(path, px)
    except Exception:
        raw = None
    if target is not None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_bytes(raw or b"")
            os.replace(tmp, target)
        except OSError:
            pass
    return raw


_NEEDS_MOUNT = (
    "This works on files the computer can open: mount the share (Mornye does "
    "it for a saved SMB destination) instead of reading it directly."
)


def _is_direct(path: str) -> bool:
    from ..core import network_library

    return network_library.is_remote(path)


def _reread_marks(path: str) -> None:
    """The library's row and Upkeep's check of a file just changed, so that
    the lyrics search has its words and a reorganize keeps them."""
    from ..core import player_library, upkeep

    try:
        player_library.refresh(path)
        upkeep.recheck(path)
    except Exception as e:  # the file is changed all the same
        logger.debug("[tag-editor] could not reread %s: %s", path, e)


class LibraryToolsMixin:
    if TYPE_CHECKING:
        _podcast_base: Any  # api_mixins/spoken.py
        download_dir: str
        log: Any
        _push: Any

    def _is_approved_path(self, candidate: str) -> bool:
        """Inside the download folder, the home folder, or a mounted network
        share: mounting a share is the user granting access to it, the same
        rule Fix Local Files and the duplicate scan apply.

        A direct network library (``smb://…`` or a WebDAV URL, read without
        any mount: core/network_library.py) is allowed under a saved network
        destination — saving one is the same grant. Not in multi-user mode,
        where the destinations and their accounts are not the caller's."""
        from ..core import network_library

        if network_library.is_remote(candidate):
            return not getattr(self, "owner", "") and network_library.is_known(
                str(candidate)
            )
        roots = getattr(self, "account_roots", None)
        if roots is not None:
            return inside_roots(candidate, roots)
        try:
            resolved = Path(candidate).resolve()
        except Exception:
            return False
        local = (Path(self.download_dir).resolve(), Path.home().resolve())
        if any(resolved.is_relative_to(root) for root in local):
            return True
        # Windows opens \\server\share without mounting it, so a UNC path has
        # no mount point to compare with: allowed as Fix Local Files and the
        # duplicate scan already allow it (api_mixins/dedup.py).
        from ..core.network_paths import is_unc_path

        if is_unc_path(str(candidate)):
            return True
        if any(resolved.is_relative_to(root) for root in _network_roots_cached()):
            return True
        # Not under a share the cache knows: it may have been mounted since
        # (Mornye itself mounts one a library folder names, core/share_mount),
        # so the mount table is read again once before refusing.
        with _network_roots_lock:
            _network_roots_state["at"] = 0.0
        return any(resolved.is_relative_to(root) for root in _network_roots_cached())

    def _local_copy(self, path: str) -> tuple[str, str]:
        """(a path the OS can open, error). A file of a direct network
        library is copied into the playback cache first."""
        from ..core import network_library

        if not network_library.is_remote(path):
            return path, ""
        try:
            return str(network_library.materialize(path)), ""
        except Exception as e:
            return "", str(e)

    # ── Tag editor ──────────────────────────────────────────────────────────

    def read_file_tags(self, path: str) -> dict:
        """The editable tags, lyrics and cover (as a data URL) of one file."""
        from ..core.tag_editor import EDITABLE_FIELDS, read_file_tags

        if not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        path, copy_error = self._local_copy(path)
        if copy_error:
            return {"status": "error", "error": copy_error}
        try:
            data = read_file_tags(path)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        cover = ""
        if data.cover:
            b64 = base64.b64encode(data.cover).decode("ascii")
            cover = f"data:{data.cover_mime};base64,{b64}"
        return {
            "status": "ok",
            "fields": list(EDITABLE_FIELDS),
            "tags": data.tags,
            "lyrics": data.lyrics,
            "cover": cover,
        }

    def fetch_file_lyrics(
        self, path: str, tags: dict | None = None, provider: str = ""
    ) -> dict:
        """Lyrics for the file at `path`, looked up again: on `provider` alone
        when one is named, else with the lyrics services set in Settings, in
        their order. `tags` are the editor's current fields
        (TITLE, ARTIST, ALBUM, ISRC) so a corrected title is searched as
        typed; anything missing comes from the file. Nothing is written:
        the editor shows the text and Save puts it in the file."""
        from ..core.lyrics import (
            LYRICS_PROVIDER_LABELS,
            fetch_lyrics_async,
            lyrics_provider_label,
        )
        from ..core.tag_editor import read_file_tags

        phone = self._phone_link_connect()
        if phone is not None and phone.phone_library.source(path):
            lyrics = phone.phone_song_lyrics(path)
            return (
                {"status": "ok", "lyrics": lyrics, "provider": "Phone"}
                if lyrics
                else {
                    "status": "error",
                    "error": "No embedded lyrics are available on the phone.",
                }
            )

        if not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        path, copy_error = self._local_copy(path)
        if copy_error:
            return {"status": "error", "error": copy_error}
        try:
            stored = read_file_tags(path).tags
        except Exception as e:
            return {"status": "error", "error": str(e)}
        fields = {**stored, **{k: v for k, v in (tags or {}).items() if v}}
        title = (fields.get("TITLE") or "").strip()
        artist = (fields.get("ARTIST") or fields.get("ALBUMARTIST") or "").strip()
        if not title or not artist:
            return {
                "status": "error",
                "error": "The file needs a title and an artist to search lyrics.",
            }
        try:
            import mutagen

            audio = mutagen.File(path)
            duration_s = int(audio.info.length) if audio and audio.info else 0
        except Exception:
            duration_s = 0
        load_settings = getattr(self, "load_settings", None)
        settings = (load_settings() if callable(load_settings) else None) or {}
        provider = (provider or "").strip()
        if provider and not (
            provider.startswith("ext:") or provider in LYRICS_PROVIDER_LABELS
        ):
            return {"status": "error", "error": f"Unknown lyrics service: {provider}"}
        providers = [provider] if provider else settings.get("lyrics_providers") or None
        try:
            text, found_on = run_sync(
                fetch_lyrics_async(
                    track_name=title,
                    artist_name=artist,
                    album_name=(fields.get("ALBUM") or "").strip(),
                    duration_s=duration_s,
                    isrc=(fields.get("ISRC") or "").strip(),
                    providers=providers,
                    apple_word_by_word=settings.get("apple_lyrics_word_by_word", True),
                ),
                timeout=120,
            )
        except Exception as e:
            return {"status": "error", "error": str(e)}
        if not text:
            where = f" on {lyrics_provider_label(provider)}" if provider else ""
            return {
                "status": "error",
                "error": f"No lyrics found{where} for this track.",
            }
        return {
            "status": "ok",
            "lyrics": text,
            "provider": lyrics_provider_label(found_on),
        }

    def delete_phone_song(self, path: str) -> dict:
        """Ask the owning phone to delete one catalog song, with confirmation."""
        connect = self._phone_link_connect()
        if connect is None or not connect.phone_library.source(path):
            return {"status": "error", "error": "That is not a phone library song."}
        if not connect.delete_phone_song(path):
            return {"status": "error", "error": "The phone did not confirm deletion."}
        self._push("app_library_phone_removed", {"path": path})
        return {"status": "ok"}

    def save_file_tags(
        self,
        path: str,
        edits: dict,
        lyrics: str | None = None,
        cover_data_url: str = "",
        remove_cover: bool = False,
    ) -> dict:
        """Writes the edited fields (empty value = remove the tag). `lyrics`
        None keeps the lyrics; `cover_data_url` replaces the artwork."""

        if not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        cover = None
        if cover_data_url:
            try:
                cover = base64.b64decode(
                    cover_data_url.split(",", 1)[-1], validate=True
                )
            except (binascii.Error, ValueError):
                return {"status": "error", "error": "The cover image is not valid"}
        from ..core import network_library

        from ..core.tag_lock import file_lock

        remote = path if network_library.is_remote(path) else ""
        with file_lock(path):
            return self._save_tags_locked(
                path, remote, edits, lyrics, cover, remove_cover
            )

    def _save_tags_locked(
        self,
        path: str,
        remote: str,
        edits: dict,
        lyrics: str | None,
        cover: bytes | None,
        remove_cover: bool,
    ) -> dict:
        from ..core import edit_history, network_library
        from ..core.tag_editor import save_file_tags_async

        try:
            target = str(network_library.materialize(remote)) if remote else path
            # Kept for Undo; a file read over the network is not (its copy
            # here is not the file the change would be undone in).
            before = None if remote else edit_history.capture(target)
            run_sync(
                save_file_tags_async(
                    target,
                    edits or {},
                    lyrics=lyrics,
                    cover=cover,
                    remove_cover=bool(remove_cover),
                ),
            )
            if remote:
                # Edited in a local copy; the server gets it back whole.
                network_library.write_back(remote, Path(target))
                self._library_thumb_cache.clear()
        except Exception as e:
            self.log(f"[tag-editor] {e}", "error")
            return {"status": "error", "error": str(e)}
        edit_id = edit_history.record(
            getattr(self, "owner", "") or "", target, "Tag editor", before
        )
        answer: dict[str, Any] = {"status": "ok", "edit_id": edit_id}
        # The song as the Player's library now reads it, so the page can
        # show the change without scanning again. Not for a file on a direct
        # network library: its local copy is not kept.
        if not remote:
            from ..core.library_scan import read_track_row

            _reread_marks(target)
            try:
                # Under the path the page named, which is how it finds the song.
                answer["row"] = {**read_track_row(Path(target)), "path": path}
            except Exception as e:  # the tags are saved; the row is a courtesy
                logger.debug("[tag-editor] no library row for %s: %s", path, e)
        return answer

    # ── Edit history: undo what the tag editor and Fix Local Files changed ──

    def get_library_edits(self, path: str = "", limit: int = 200) -> dict:
        """The tag and cover changes made in the library, newest first (of
        one file with `path`), each saying whether it can be undone now."""
        from ..core import edit_history

        try:
            edits = edit_history.entries(
                getattr(self, "owner", "") or "",
                str(path or ""),
                int(limit or 200),
                roots=getattr(self, "account_roots", None),
            )
        except (TypeError, ValueError) as e:
            return {"status": "error", "error": str(e)}
        return {"status": "ok", "edits": edits}

    def undo_library_edit(self, edit_id: int) -> dict:
        """Puts back the tags, lyrics and cover a file had before a change."""
        from ..core import edit_history

        try:
            done = edit_history.undo(
                getattr(self, "owner", "") or "",
                int(edit_id),
                lambda coro: run_sync(coro),
                roots=getattr(self, "account_roots", None),
            )
        except edit_history.UndoError as e:
            return {"status": "error", "error": str(e)}
        except (TypeError, ValueError, OSError) as e:
            return {"status": "error", "error": str(e)}
        except Exception as e:
            self.log(f"[edit-history] undo failed: {e}", "error")
            return {"status": "error", "error": str(e)}
        self._library_thumb_cache.clear()
        _reread_marks(done["path"])
        return {"status": "ok", **done}

    # ── Audio analysis ──────────────────────────────────────────────────────

    def analyze_audio_file(self, path: str) -> dict:
        """Technical facts about one file plus its spectrogram (PNG data URL)."""
        from ..core.audio_analysis import probe_audio, spectrogram_png_async

        if not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        path, copy_error = self._local_copy(path)
        if copy_error:
            return {"status": "error", "error": copy_error}
        try:
            info = probe_audio(path)
            png = run_sync(spectrogram_png_async(path), timeout=180)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        b64 = base64.b64encode(png).decode("ascii")
        return {
            "status": "ok",
            "info": info,
            "spectrogram": f"data:image/png;base64,{b64}",
        }

    def probe_audio_quality(self, path: str) -> dict:
        """Codec, bit depth and sample rate of one downloaded file, without
        the spectrogram: the album card's quality readout reads the first
        finished track of the album it shows."""
        from ..core.audio_analysis import probe_audio

        if not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        path, copy_error = self._local_copy(path)
        if copy_error:
            return {"status": "error", "error": copy_error}
        try:
            return {"status": "ok", "info": probe_audio(path)}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    # ── Library reorganiser ─────────────────────────────────────────────────

    def get_reorganize_defaults(self) -> dict:
        from ..core.library_reorganize import DEFAULT_TEMPLATE, PLACEHOLDERS

        return {"template": DEFAULT_TEMPLATE, "placeholders": list(PLACEHOLDERS)}

    def plan_library_reorganize(self, root: str, template: str) -> dict:
        """Dry run: the moves that would bring `root` in line with `template`."""
        from ..core import podcast_downloads
        from ..core.library_reorganize import plan_reorganize

        if _is_direct(root):
            return {"status": "error", "error": _NEEDS_MOUNT}
        if not self._is_approved_path(root):
            return {"status": "error", "error": "Path is outside approved directories"}
        try:
            # Episodes are stored by their path (core/podcast_downloads.py).
            podcasts = podcast_downloads.episode_folders()
            podcasts.add(podcast_downloads.folder(self._podcast_base()))
            moves = plan_reorganize(root, template, exclude=podcasts)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        return {"status": "ok", "moves": moves}

    def apply_library_reorganize(self, root: str, moves: list) -> dict:
        """Performs the moves of a plan (only the entries marked "move"),
        then points everything stored by path at the new ones. ``paths`` maps
        old to new, for what the page holds."""
        from ..core.library_reorganize import (
            apply_reorganize,
            page_paths,
            repoint_references,
        )
        from ..core.owner_scope import owner_filter

        if _is_direct(root):
            return {"status": "error", "error": _NEEDS_MOUNT}
        if not self._is_approved_path(root):
            return {"status": "error", "error": "Path is outside approved directories"}
        todo = [m for m in (moves or []) if m.get("status") == "move"]
        try:
            results = apply_reorganize(root, todo)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        answer: dict = {"status": "ok", "results": results}
        try:
            allowed = owner_filter(
                getattr(self, "owner", ""),
                getattr(self, "download_dir", ""),
                getattr(self, "account_roots", None),
            )
            # Whether or not they get stored, the files have moved.
            answer["paths"] = page_paths(root, todo, results, allowed)
            repoint_references(root, todo, results)
        except Exception as e:
            # The files have moved all the same: say so, not that it failed.
            self.log(f"[reorganize] stored paths not updated: {e}", "error")
            answer["warning"] = (
                "The files were moved, but playlists, favorites and history could "
                f"not be updated: {e}"
            )
        return answer

    # ── Player ──────────────────────────────────────────────────────────────

    def _is_media_path(self, candidate: str | Path) -> bool:
        """An approved music file, or one of the player's own lossless copies."""
        from ..core.paths import cache_path

        try:
            resolved = Path(candidate).resolve()
            if resolved.is_relative_to(cache_path("playback").resolve()):
                return True
        except Exception:
            return False
        return self._is_approved_path(str(candidate))

    def prepare_playback(
        self,
        path: str,
        local_url: bool = True,
        native: bool = False,
        system_dolby: bool = False,
    ) -> dict:
        """Gets `path` ready to play without lowering its quality.

        Files the engine can decode are streamed untouched; the rest are
        decoded once to a lossless FLAC copy (see core/playback.py). Returns
        the file to stream, a label saying what is being heard, and — for the
        desktop window, which has no route to the file — a URL on the local
        media server. The web UI streams `path` through /api/media instead.

        `native`: the desktop's native engine (libmpv) plays the file, which
        decodes everything ffmpeg does, so no copy is made and no URL is
        needed; only the label and the Now Playing data are prepared.

        `system_dolby`: with `native`, a Dolby Atmos song (E-AC-3, AC-4) may
        play on the window's engine instead, which keeps the Atmos (see
        core/playback.plays_on_system_engine); ``engine`` in the answer then
        says ``"browser"`` and a URL is prepared as for that engine.
        """
        from ..core.player_off import MESSAGE, player_off

        if player_off(getattr(self, "owner", "") or ""):
            return {"status": "error", "error": MESSAGE}
        from ..core.audio_analysis import probe_audio
        from ..core.media_server import get_media_server
        from ..core.native_player import load_options
        from ..core.playback import (
            playable_file_async,
            plays_on_system_engine,
            quality_label,
            quality_tier,
            streams_while_arriving,
            system_engine_has_dolby,
        )

        from ..core import cue_play

        phone = self._phone_link_connect()
        if phone is not None:
            # A song a phone is still sending with a hand-off plays while it
            # arrives, on the window's engine through the media server (the
            # desktop window only: casting, a remote and the web UI read the
            # file itself), when its format can start from the bytes already
            # here. Anything else plays once whole.
            growing = phone.growing_file(path)
            if (
                growing is not None
                and local_url
                and (not native or system_dolby)
                and self._is_approved_path(path)
                and streams_while_arriving(growing.path)
            ):
                return self._prepare_arriving(path, growing)
            phone.wait_for_arrival(path)
        if phone is not None and phone.phone_library.source(path):
            try:
                received = phone.resolve_phone_song(path)
                from ..core.paths import cache_path

                # Its own extension: a phone may send a smaller copy.
                cache = cache_path("playback") / "phone" / received.name
                cache.parent.mkdir(parents=True, exist_ok=True)
                if (
                    not cache.is_file()
                    or cache.stat().st_size != received.stat().st_size
                ):
                    import shutil

                    shutil.copy2(received, cache)
                path = str(cache)
            except Exception as e:
                return {"status": "error", "error": str(e)}
        elif not self._is_approved_path(path):
            return {"status": "error", "error": "Path is outside approved directories"}
        # A track of a .cue sheet plays from its own stretch of the album's
        # file, decoded once to a FLAC (core/cue_play.py).
        source = cue_play.source_of(path)
        if cue_play.is_cue_track(path):
            if source is None or not self._is_approved_path(str(source)):
                return {"status": "error", "error": "The .cue sheet no longer plays."}
            try:
                path = str(run_sync(cue_play.segment_file_async(path), timeout=900))
            except Exception as e:
                return {"status": "error", "error": str(e)}
        # A direct network library plays from a local copy (made once,
        # kept in the playback cache): the engines need a real file.
        path, copy_error = self._local_copy(path)
        if copy_error:
            return {"status": "error", "error": copy_error}
        engine = "native" if native else "browser"
        try:
            if native and system_dolby and local_url:
                if plays_on_system_engine(path, load_options()):
                    native, engine = False, "browser"
            if native:
                served, mode = Path(path), "original"
            else:
                # Only the desktop window's engine is known; a listener's
                # browser in --web gets the copy every engine plays.
                dolby = local_url and system_engine_has_dolby()
                served, mode = run_sync(
                    playable_file_async(path, dolby=dolby), timeout=900
                )
            info = probe_audio(path)
            label = quality_label(info, mode, Path(path).suffix)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        url = ""
        if local_url and not native:
            url = get_media_server(self._is_media_path).url_for(served)
        # The album's folder, not the cache, for a .cue track's extras.
        beside = str(source) if source is not None else path
        motion = self._animated_cover(beside)
        canvas = None if source is not None else self._track_canvas(path)
        motion_url = canvas_url = ""
        if local_url:
            # Through the media server even with the native engine playing
            # the audio: the window still has no other route to the files.
            server = get_media_server(self._is_media_path)
            motion_url = server.url_for(motion) if motion else ""
            canvas_url = server.url_for(canvas) if canvas else ""
        return {
            "status": "ok",
            "path": str(served),
            "url": url,
            "mode": mode,
            "engine": engine,
            "quality": label,
            "tier": quality_tier(info, Path(path).suffix),
            "motion_path": str(motion) if motion else "",
            "motion_url": motion_url,
            "canvas_path": str(canvas) if canvas else "",
            "canvas_url": canvas_url,
            **self._now_playing(path, info, cover_from=beside),
        }

    def _prepare_arriving(self, path: str, growing: Any) -> dict:
        """prepare_playback for a song still arriving (see GrowingFile): the
        window's engine streams it, untouched, from the media server, which
        waits for each byte; label and tags come from what is already here."""
        from ..core.audio_analysis import probe_audio
        from ..core.media_server import get_media_server
        from ..core.playback import quality_label, quality_tier

        suffix = Path(path).suffix
        try:
            info = probe_audio(growing.path)
        except Exception:
            info = {}
        info.update(file=Path(path).name, size_bytes=growing.size)
        try:
            label = quality_label(info, "original", suffix)
        except Exception:
            label = ""
        url = get_media_server(self._is_media_path).url_for(path, growing=growing)
        return {
            "status": "ok",
            "path": path,
            "url": url,
            "mode": "original",
            "engine": "browser",
            "quality": label,
            "tier": quality_tier(info, suffix),
            "motion_path": "",
            "motion_url": "",
            "canvas_path": "",
            "canvas_url": "",
            **self._now_playing(str(growing.path), info),
        }

    def _track_canvas(self, path: str) -> Path | None:
        """The track's Spotify Canvas, saved beside it under the same name
        (``Song.mp4`` for ``Song.flac``, see download_engine
        _write_canvas_sidecars_async), for the full-screen player to loop
        behind the lyrics. Videos only: a still canvas adds nothing to the
        cover. None when the track has none."""
        from ..core.canvas import _VIDEO_SUFFIXES

        audio = Path(path)
        for suffix in _VIDEO_SUFFIXES:
            candidate = audio.with_suffix(suffix)
            if candidate == audio:
                continue
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate
            except OSError:
                continue
        return None

    def _animated_cover(self, path: str) -> Path | None:
        """The album's animated artwork, saved as ``cover.webp`` in the
        track's folder by the download (post_processing.
        _write_animated_artwork_sidecar), for the full-screen player to show
        in place of the still cover. None when the folder has none."""
        candidate = Path(path).parent / "cover.webp"
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            pass
        return None

    def _now_playing(self, path: str, info: dict, cover_from: str = "") -> dict:
        """What the full-screen player shows: tags, cover and lyrics.

        Lyrics come from a ``.mlrc`` or ``.lrc`` next to the file when there is
        one (that is where synced lyrics and translations are saved), else
        from the file's own lyrics tag.
        Never fails: a file with unreadable tags simply plays without them.
        """
        from ..core.tag_editor import read_file_tags

        out: dict = {
            "info": info,
            "title": "",
            "artist": "",
            "album": "",
            "cover": "",
            "lyrics": "",
            "explicit": False,
            # The track's page on its service (the URL tag), for the
            # "Open in …" button of the Discord presence. Not "url", which
            # is the file on the media server.
            "track_url": "",
        }
        try:
            data = read_file_tags(path)
        except Exception:
            data = None
        if data is not None:
            tags = data.tags
            out.update(
                title=tags.get("TITLE", ""),
                artist=tags.get("ARTIST", ""),
                album=tags.get("ALBUM", ""),
                lyrics=data.lyrics,
                explicit=str(tags.get("ITUNESADVISORY", "")).strip() in ("1", "2"),
                track_url=str(tags.get("URL", "") or "").strip(),
            )
            if data.cover:
                b64 = base64.b64encode(data.cover).decode("ascii")
                out["cover"] = f"data:{data.cover_mime};base64,{b64}"
        # A .cue track's segment carries no picture: the album file's.
        if not out["cover"] and cover_from and cover_from != path:
            try:
                album = read_file_tags(cover_from)
            except Exception:
                album = None
            if album is not None and album.cover:
                b64 = base64.b64encode(album.cover).decode("ascii")
                out["cover"] = f"data:{album.cover_mime};base64,{b64}"
        # A song without its own cover shows its album's, as its thumbnail
        # does (core/library_scan.py): a picture in its folder, else another
        # song of the album there.
        if not out["cover"]:
            from ..core import network_library
            from ..core.library_scan import album_cover

            if not network_library.is_remote(path):
                try:
                    found = album_cover(path, out["album"])
                except Exception:
                    found = None
                if found is not None:
                    picture, mime = found
                    b64 = base64.b64encode(picture).decode("ascii")
                    out["cover"] = f"data:{mime};base64,{b64}"
        # A .mlrc (Mornye's lyrics file, with translations) before a .lrc.
        from ..core.lyric_tags import sidecar_lyrics

        sidecar = sidecar_lyrics(path)
        if sidecar.strip():
            out["lyrics"] = sidecar
        return out

    # ── Player library ──────────────────────────────────────────────────────

    _library_scan_id = 0
    _library_thumb_cache: dict = {}
    #: Seconds between two "app_library_scan_progress" events: often enough
    #: for the bar to move, rarely enough not to flood the window or socket.
    _library_progress_interval = 0.25

    def get_library_default_folder(self) -> dict:
        """Where the Player starts: the download folder."""
        return {"path": self.download_dir}

    def _scan_music_library_thread(self, scan_id: int, roots: list[str]) -> None:
        """Fills the Player, then keeps it in step with the disk.

        A library seen before (core/player_library.py) is sent whole at once,
        from the database, and the Player is usable straight away; the walk
        that follows reads the tags only of files that are new or changed
        since, and sends just the difference ("app_library_scan_delta",
        then "app_library_scan_synced"). A library never seen before is read
        and sent file by file, as it always was, and stored on the way.
        """
        from ..core import cue_play, db, m3u_library, network_library, player_library
        from ..core.library_scan import iter_audio_files, read_track_row

        phone_source = "phone://catalog" in roots
        file_roots = [root for root in roots if root != "phone://catalog"]

        def current() -> bool:
            return scan_id == self._library_scan_id  # a newer scan replaces this

        class Cancelled(Exception):
            """Stops the folder listing, which has no loop of its own here."""

        last_progress = [0.0]

        def progress(phase: str, done: int, total: int, force: bool = False) -> None:
            """Where the walk is, for the bar under the library summary:
            "listing" counts the audio files found so far (the total is not
            known yet: an indeterminate bar), "reading" is `done` of
            `total` files checked. Sent at most every
            _library_progress_interval seconds unless `force`."""
            if not current():
                raise Cancelled
            now = time.monotonic()
            if not force and now - last_progress[0] < self._library_progress_interval:
                return
            last_progress[0] = now
            self._push(
                "app_library_scan_progress",
                {"scan": scan_id, "phase": phase, "done": done, "total": total},
            )

        to_store: list = []
        try:
            stored = player_library.stored_rows(file_roots)
            if stored:
                rows = sorted(
                    (player_library.with_added(s) for s in stored.values()),
                    key=lambda r: str(r.get("path", "")).lower(),
                )
                # A file a .cue sheet splits shows as its tracks (core/cue_play.py).
                rows = cue_play.expand_rows(rows)
                for start in range(0, len(rows), 500):
                    if not current():
                        return
                    self._push(
                        "app_library_scan_chunk",
                        {
                            "scan": scan_id,
                            "items": rows[start : start + 500],
                            "done": min(start + 500, len(rows)),
                            "total": len(rows),
                        },
                    )
                phone_rows = self._phone_library_rows() if phone_source else []
                for start in range(0, len(phone_rows), 500):
                    if not current():
                        return
                    self._push(
                        "app_library_scan_chunk",
                        {
                            "scan": scan_id,
                            "items": phone_rows[start : start + 500],
                            "done": len(rows) + min(start + 500, len(phone_rows)),
                            "total": len(rows) + len(phone_rows),
                        },
                    )
                self._push(
                    "app_library_scan_finished",
                    {
                        "scan": scan_id,
                        "total": len(rows) + len(phone_rows),
                        "folder": roots[0],
                        "folders": roots,
                        "stored": True,
                    },
                )

            # Every folder of the library, a file listed once even when one
            # folder sits inside another.
            progress("listing", 0, 0, force=True)
            listed: list = []
            # (folder, its M3U files, whether it has music), for core/m3u_library.
            walked: list[tuple[str, list[Path], bool]] = []
            offset = 0  # files listed in the folders before this one

            def found(n: int) -> None:
                progress("listing", offset + n, 0)

            for root in file_roots:
                if not current():
                    return
                offset = len(listed)
                if network_library.is_remote(root):
                    # Read over SMB/WebDAV, no mount (core/network_library.py).
                    listed.extend(network_library.list_audio(root, on_found=found))
                else:
                    m3us: list[Path] = []
                    listed.extend(
                        iter_audio_files(root, on_found=found, on_playlist=m3us.append)
                    )
                    walked.append((root, m3us, len(listed) > offset))
            files = list(dict.fromkeys(listed))
            total = len(files)
            progress("reading", 0, total, force=True)
            batch: list = []
            to_store = []
            done = 0
            # Track paths of CUE sheets that changed shape since stored, and
            # files that became their tracks: the Player drops their old rows.
            cue_removed: list[str] = []
            cue_sigs: dict[str, str] = {}
            for path in files:
                done += 1
                progress("reading", done, total)
                if not current():
                    raise Cancelled
                if isinstance(path, network_library.RemoteFile):
                    key, mtime_ns, size = path.key, path.mtime_ns, path.size
                    added = mtime_ns // 1_000_000_000
                else:
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    key, mtime_ns, size = str(path), st.st_mtime_ns, st.st_size
                    added = player_library.added_at(st)
                known = stored.get(key)
                remote = isinstance(path, network_library.RemoteFile)
                # A row stored before it carried every field the Player
                # reads (genre, quality, …) is read once more, and so is a
                # file whose folder's .cue sheets changed.
                if (
                    known is not None
                    and known.is_current(mtime_ns, size)
                    and (
                        remote
                        or known.row.get("cue_sig", "")
                        == cue_play.cue_signature(path, cue_sigs)
                    )
                ):
                    continue
                if remote:
                    row = {**network_library.read_row(path), "added": added}
                else:
                    row = cue_play.with_cue_tracks(
                        {**read_track_row(path), "added": added}, path
                    )
                    new_children = set(cue_play.child_paths(row))
                    if known is not None:
                        cue_removed.extend(
                            p
                            for p in cue_play.child_paths(known.row)
                            if p not in new_children
                        )
                    if new_children:
                        cue_removed.append(key)
                batch.extend(cue_play.expand_rows([row]))
                to_store.append((key, mtime_ns, size, row))
                if len(to_store) >= 200:
                    player_library.store(to_store)
                    to_store = []
                if len(batch) >= 60:
                    self._push(
                        (
                            "app_library_scan_delta"
                            if stored
                            else "app_library_scan_chunk"
                        ),
                        {"scan": scan_id, "items": batch, "done": done, "total": total},
                    )
                    batch = []
            player_library.store(to_store)
            if not current():
                return
            progress("reading", done, total, force=True)
            # A walk that found nothing at all is a share that stopped
            # answering, not a library emptied: the stored rows stay.
            gone = (
                sorted(
                    set(stored)
                    - {
                        p.key if isinstance(p, network_library.RemoteFile) else str(p)
                        for p in files
                    }
                )
                if files
                else []
            )
            player_library.forget(gone)
            for root, m3us, has_music in walked:
                m3u_library.update(root, m3us, has_music, self._is_approved_path)
            if stored:
                removed = [
                    *gone,
                    *(p for g in gone for p in cue_play.child_paths(stored[g].row)),
                    *cue_removed,
                ]
                self._push(
                    "app_library_scan_delta",
                    {"scan": scan_id, "items": batch, "removed": removed},
                )
                phone_rows = self._phone_library_rows() if phone_source else []
                self._push(
                    "app_library_scan_synced",
                    {"scan": scan_id, "total": total + len(phone_rows)},
                )
            else:
                phone_rows = self._phone_library_rows() if phone_source else []
                batch.extend(phone_rows)
                self._push(
                    "app_library_scan_chunk",
                    {
                        "scan": scan_id,
                        "items": batch,
                        "done": done + len(phone_rows),
                        "total": total + len(phone_rows),
                    },
                )
                self._push(
                    "app_library_scan_finished",
                    {
                        "scan": scan_id,
                        "total": total + len(phone_rows),
                        "folder": roots[0],
                        "folders": roots,
                    },
                )
        except Cancelled:
            # cancel_music_library_scan has already told the Player; what was
            # read so far stays stored, so the next scan starts from there.
            if to_store:
                player_library.store(to_store)
        except Exception as e:
            self.log(f"[player] scan failed: {e}", "error")
            self._push("app_library_scan_error", {"scan": scan_id, "error": str(e)})
        finally:
            db.close_thread_connection()

    def scan_music_library(self, path: str | list[str]) -> dict:
        """Lists the audio files under `path` for the Player, in the
        background: rows arrive via 'app_library_scan_chunk', the end via
        'app_library_scan_finished'. Starting a scan cancels the previous one.

        `path` is one folder or a list of them (the library's folders). A
        network share may be named by its address — ``smb://nas/Music``,
        ``\\\\nas\\Music`` — once the OS has mounted it; it is mapped to the
        mounted folder (core/network_paths.py), and mounted first when it is
        not (core/share_mount.py). A share that cannot be mounted, and a
        WebDAV folder, are read directly over the network with the account
        of the saved network destination they belong to
        (core/network_library.py)."""
        raw = [path] if isinstance(path, str) else list(path or [])
        roots: list[str] = []
        # A folder that cannot be read (a drive not plugged in, a share
        # offline, a path that is gone) is skipped with a warning rather
        # than stopping the whole scan. Its stored rows stay: the scan only
        # reads and forgets rows under the folders it does walk.
        skipped: list[dict[str, str]] = []
        for item in raw:
            if str(item).strip() == "phone://catalog":
                if "phone://catalog" not in roots:
                    roots.append("phone://catalog")
                continue
            local, error = self._library_root(str(item))
            if not error and not _is_direct(local):
                if not self._is_approved_path(local):
                    error = f"{item} is outside approved directories"
                elif not Path(local).is_dir():
                    error = f"{item} is not a folder"
            if error:
                skipped.append({"folder": str(item), "error": error})
                self.log(f"[player] skipping {item}: {error}", "debug")
                continue
            if local not in roots:
                roots.append(local)
        if not roots:
            error = skipped[0]["error"] if skipped else "Add a music folder first"
            return {"status": "error", "error": error, "skipped": skipped}
        self._library_scan_id += 1
        scan_id = self._library_scan_id
        threading.Thread(
            target=self._scan_music_library_thread,
            args=(scan_id, roots),
            daemon=True,
        ).start()
        return {
            "status": "started",
            "scan": scan_id,
            "folders": roots,
            "skipped": skipped,
        }

    def _library_root(self, item: str) -> tuple[str, str]:
        """(folder to scan, error) for one library folder as typed.

        A local path or a mounted share as the OS opens it; else, for an
        SMB share that is not mounted (and would not mount) or a WebDAV URL,
        the direct network key, when a saved destination covers it."""
        from ..core import network_library
        from ..core.network_paths import resolve_library_path

        text = item.strip().strip("'\"")
        is_url = text.lower().startswith(("http://", "https://"))
        if not is_url:
            local, error = resolve_library_path(text)
            if not error:
                return local, ""
            if not text.lower().startswith(("smb://", "cifs://")):
                return "", error
        else:
            error = ""
        if getattr(self, "owner", ""):
            return "", error or "Network libraries are not available here."
        try:
            key = network_library.canonical_root(text)
        except ValueError as e:
            return "", str(e)
        if not network_library.is_known(key):
            message = network_library.no_destination_message(key)
            return "", f"{error} {message}".strip() if error else message
        return key, ""

    def cancel_music_library_scan(self) -> dict:
        """Stops the Player's scan in progress, even mid-listing of a slow
        network share (it stops at the next file found). Rows read so far
        stay stored and shown; the Player hears 'app_library_scan_cancelled'.
        """
        scan_id = self._library_scan_id
        self._library_scan_id += 1  # the running scan is no longer current
        self._push("app_library_scan_cancelled", {"scan": scan_id})
        return {"status": "ok", "scan": scan_id}

    def get_track_thumb(self, path: str, size: int = 0) -> str:
        """A cover for the Player as a data URL, "" if none.

        `size` is the longest side in pixels: 0 keeps the small list
        thumbnail; the album grid asks for a larger one, clamped to 32–512.
        """
        from ..core.library_scan import THUMB_PX

        phone = self._phone_link_connect()
        phone_source = phone is not None and phone.phone_library.source(path)
        thumbnail_source = path
        if phone_source:
            cover_path = phone.phone_song_cover_path(path)
            if cover_path is None:
                return ""
            thumbnail_source = str(cover_path)
        elif not self._is_approved_path(path):
            return ""
        if not phone_source:
            from ..core.cue_play import source_of

            source = source_of(path)
            if source is not None:
                return self.get_track_thumb(str(source), size)
        try:
            px = int(size or 0)
        except (TypeError, ValueError):
            px = 0
        px = THUMB_PX if px <= 0 else max(32, min(512, px))
        key = path if px == THUMB_PX else f"{path}\0{px}"
        cache = self._library_thumb_cache
        if key in cache:
            return cache[key]
        raw = _cached_thumbnail(thumbnail_source, px)
        url = (
            "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
            if raw
            else ""
        )
        if len(cache) > 4000:
            cache.clear()
        cache[key] = url
        return url

    def get_track_thumbs(self, paths: list, size: int = 0) -> dict:
        """Several Player covers in one call, read side by side.

        A cover on a network share takes a round trip or more to read, so
        the rows on screen are fetched together rather than one bridge call
        each. Returns {path: data URL or ""}.
        """
        wanted = [p for p in dict.fromkeys(paths or []) if isinstance(p, str) and p][
            :64
        ]
        if not wanted:
            return {}
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
            urls = list(pool.map(lambda p: self.get_track_thumb(p, size), wanted))
        return dict(zip(wanted, urls, strict=True))

    @staticmethod
    def _phone_link_connect():
        try:
            from ..link_server import get_link_server

            return get_link_server().connect
        except Exception:
            return None

    def _phone_library_rows(self) -> list[dict]:
        """Rows from the paired phones explicitly added as a Player source."""
        connect = self._phone_link_connect()
        if connect is None:
            return []
        try:
            from ..core import player_library

            local = [
                row
                for _path, _size, row in player_library.all_rows(
                    getattr(self, "account_roots", None)
                )
            ]

            def key(value: str) -> str:
                return "".join(c for c in value.casefold() if c.isalnum())

            local_isrc = {str(row.get("isrc") or "").strip().upper() for row in local}
            local_recordings: dict[tuple[str, str], list[int]] = {}
            for row in local:
                recording = (
                    key(str(row.get("title") or "")),
                    key(str(row.get("artist") or "")),
                )
                if all(recording):
                    local_recordings.setdefault(recording, []).append(
                        int(row.get("duration_s") or 0)
                    )
            out = []
            for row in connect.phone_library_rows():
                isrc = str(row.get("isrc") or "").strip().upper()
                if isrc and isrc in local_isrc:
                    continue
                recording = (
                    key(str(row.get("title") or "")),
                    key(str(row.get("artist") or "")),
                )
                durations = local_recordings.get(recording, [])
                duration = int(row.get("duration_s") or 0)
                if durations and (
                    not duration
                    or any(
                        not local_duration or abs(local_duration - duration) <= 2
                        for local_duration in durations
                    )
                ):
                    continue
                out.append(row)
            return out
        except Exception:
            self.log("[player] could not read phone music catalogs", "debug")
            return []

    def get_artist_photos(self, names: list) -> dict:
        """The artists' own photos for the Player's artist cards and header:
        {name: image URL or ""}, from the same Spotify artist search the
        text search uses, cached on disk (core/artist_photos.py). "" means
        the card keeps the album cover it already shows.
        """
        from ..core.artist_photos import artist_photos

        try:
            return artist_photos(names if isinstance(names, list) else [])
        except Exception as exc:
            self.log(f"get_artist_photos error: {exc}", "error")
            return {}
