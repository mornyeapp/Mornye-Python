"""api_mixins/personal.py — the listening record, the personal Home and the
listener profile (ported from Mornye mobile 5.4.5).

Everything here is scoped to the caller (`owner` in multi-user `--web`), so
it is safe to expose over HTTP: see ALLOWED_METHODS in webapp.py.
"""

from __future__ import annotations

import math
import os
from datetime import date
from typing import TYPE_CHECKING, Any

from ..core import db
from ..core.owner_scope import owner_filter
from ..core.player_off import player_off

#: Longest position or duration kept (a week: audiobooks are long).
_MAX_SECONDS = 7 * 24 * 3600


def _seconds(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return min(number, _MAX_SECONDS) if math.isfinite(number) and number > 0 else 0.0


class PersonalMixin:
    if TYPE_CHECKING:
        download_dir: str
        log: Any
        _is_approved_path: Any
        _remember_tracklist: Any

    def _personal_owner(self) -> str:
        return getattr(self, "owner", "") or ""

    # ── Listening record ────────────────────────────────────────────────────

    def record_listening(self, entry: dict) -> dict:
        """One piece of Player listening (core/listening.py `record`)."""
        from ..core import listening

        entry = entry if isinstance(entry, dict) else {}
        ok = listening.record(self._personal_owner(), entry)
        # The piece sent when a song stops being the current one may make a
        # scrobble (Last.fm, Libre.fm) or a ListenBrainz listen. Desktop only:
        # over --web (where _ws_broadcast is set) the accounts would be the
        # server's, not the listener's.
        if entry.get("outcome") and getattr(self, "_ws_broadcast", None) is None:
            from ..core import listenbrainz, scrobbler

            for target in (
                scrobbler.service,
                scrobbler.librefm_service,
                listenbrainz.service,
            ):
                try:
                    target().listened(entry)
                except Exception:
                    pass
        return {"status": "ok" if ok else "ignored"}

    def clear_listening_record(self) -> dict:
        from ..core import listening

        listening.clear(self._personal_owner())
        db.set_meta(f"resume:{self._personal_owner()}", "")
        return {"status": "ok"}

    # ── Resume ──────────────────────────────────────────────────────────────

    def save_resume_state(self, state: dict) -> dict:
        """Where the Player stopped. A record with no local file is ignored."""
        from ..core.player_playlists import is_remote

        if not isinstance(state, dict):
            return {"status": "error", "error": "The state must be an object."}
        path = state.get("path")
        if (
            not isinstance(path, str)
            or not 0 < len(path) <= 4096
            or "\0" in path
            or "://" in path
            or is_remote(path)
        ):
            return {"status": "ok", "saved": False}
        duration = _seconds(state.get("duration_s"))
        position = _seconds(state.get("position_s"))
        record = {
            "path": path,
            **{
                key: str(state.get(key) or "")[:500]
                for key in ("title", "artist", "album")
            },
            "position_s": min(position, duration) if duration else position,
            "duration_s": duration,
        }
        db.set_meta(f"resume:{self._personal_owner()}", db.dumps(record))
        return {"status": "ok", "saved": True}

    def get_resume_state(self) -> dict:
        """`state` is null when there is none, or its file is gone or not
        one the caller may open."""
        owner = self._personal_owner()
        record = db.loads(db.get_meta(f"resume:{owner}"), None)
        if isinstance(record, dict):
            real = os.path.realpath(str(record.get("path") or ""))
            allowed = (
                owner_filter(
                    owner, self.download_dir, getattr(self, "account_roots", None)
                )(real)
                if owner
                else self._is_approved_path(real)
            )
            if allowed and os.path.isfile(real):
                return {"status": "ok", "state": record}
        return {"status": "ok", "state": None}

    # ── Similar songs ───────────────────────────────────────────────────────

    def get_similar_songs(
        self, path: str, exclude: list | None = None, limit: int = 20
    ) -> dict:
        """Library songs to play after `path` (core/song_radio.py), without
        the ones in `exclude`. None for a file outside the Library."""
        from datetime import datetime

        from ..core import listening, personal_home, player_favorites, song_radio

        if not isinstance(path, str) or not path:
            return {"status": "error", "error": "No song given.", "songs": []}
        try:
            limit = max(1, min(100, int(limit)))
        except (TypeError, ValueError, OverflowError):
            limit = 20
        skip = {
            p
            for p in (exclude[:50_000] if isinstance(exclude, list) else [])
            if isinstance(p, str)
        }
        owner = self._personal_owner()
        try:
            library = personal_home.library_songs(getattr(self, "account_roots", None))
            seed = next((r for r in library if r["path"] == path), None)
            if seed is None:
                return {"status": "ok", "songs": []}
            plays: dict[str, tuple[float, float]] = {}
            for r in listening.rows(owner):
                count, last = plays.get(r["track_key"], (0, 0.0))
                day = datetime.fromisoformat(r["day"]).timestamp()
                plays[r["track_key"]] = (count + (r["plays"] or 0), max(last, day))
            # The day says nothing of the hour: the sessions do.
            for s in listening.sessions(owner):
                count, last = plays.get(s["track_key"], (0, 0.0))
                plays[s["track_key"]] = (count, max(last, float(s["at"])))
            songs = song_radio.rank(
                seed,
                library,
                skip,
                limit,
                datetime.now(),
                favorites={f["path"] for f in player_favorites.list_favorites(owner)},
                plays=plays,
            )
            return {"status": "ok", "songs": [personal_home.song(r) for r in songs]}
        except Exception as e:
            self.log(f"[player] could not find similar songs: {e}", "error")
            return {"status": "error", "error": str(e), "songs": []}

    # ── Home ────────────────────────────────────────────────────────────────

    def get_personal_home(self, session: str = "", recommend: bool = False) -> dict:
        """Home's sections in the person's order (core/personal_home.py).
        The network-bound "Recommended for you" comes from
        `get_home_recommendations` unless `recommend` is set, so the rest
        shows at once."""
        from ..core import personal_home

        try:
            return {
                "status": "ok",
                **personal_home.home(
                    self._personal_owner(),
                    session=str(session or ""),
                    recommend=bool(recommend),
                    roots=getattr(self, "account_roots", None),
                ),
            }
        except Exception as e:
            self.log(f"[home] could not build Home: {e}", "error")
            return {"status": "error", "error": str(e)}

    def get_home_recommendations(self, refresh: bool = False) -> dict:
        """The day's "Recommended for you", asked once a day and cached."""
        from datetime import datetime

        from ..core import personal_home

        try:
            tracks = personal_home.recommended(
                self._personal_owner(),
                personal_home.library_songs(getattr(self, "account_roots", None)),
                datetime.now(),
                refresh=bool(refresh),
            )
            return {"status": "ok", "tracks": tracks}
        except Exception as e:
            return {"status": "error", "error": str(e), "tracks": []}

    def find_missing_album_songs(self, path: str = "") -> dict:
        """The songs every incomplete album on Home is missing, looked up in
        the catalogue (core/album_completion.py) and kept as one tracklist:
        nothing is queued here. The page queues `tracks` under `list_id`,
        as an album page's Download All does. `path`, a song of the caller's
        library, limits it to that song's album."""
        from ..core import album_completion, personal_home
        from ..core.loop_runner import run_sync
        from ..core.metadata_fallback import get_url_with_fallback
        from ..core.tracklist import metadata_client_for
        from .search import search_metadata_async

        async def search(query: str) -> list[dict]:
            found = await search_metadata_async(query, limit=10)
            return list(found.get("albums") or [])

        async def fetch(url: str) -> list:
            result = await get_url_with_fallback(url, lambda: metadata_client_for(url))
            return list(result[1]) if result and len(result) > 1 else []

        try:
            library = personal_home.library_songs(getattr(self, "account_roots", None))
            if path:
                song = next((s for s in library if s["path"] == path), None)
                if song is None:
                    return {
                        "status": "error",
                        "error": "That song is not in your library.",
                    }
                key = personal_home.album_key(song)
                library = [s for s in library if personal_home.album_key(s) == key]
            plans = run_sync(
                album_completion.plan_missing_songs_async(
                    library,
                    search,
                    fetch,
                ),
                timeout=600,
            )
        except Exception as e:
            self.log(f"[home] could not look the incomplete albums up: {e}", "error")
            return {"status": "error", "error": str(e)}
        tracks = [t for p in plans if p.found for t in p.missing]
        list_id = self._remember_tracklist(tracks, "", "") if tracks else None
        return {
            "status": "ok",
            **album_completion.summary(plans),
            "list_id": list_id,
            "tracks": [
                {
                    "id": getattr(t, "id", "") or "",
                    "title": getattr(t, "title", "") or "",
                    "artist": getattr(t, "artists", "") or "",
                    "album": getattr(t, "album", "") or "",
                    "url": getattr(t, "external_url", "") or "",
                }
                for t in tracks
            ],
        }

    def save_home_layout(
        self, order: list | None = None, visible: dict | None = None
    ) -> dict:
        """Edit Home: a new section order and/or {section: shown}."""
        from ..core import personal_home

        owner = self._personal_owner()
        saved = personal_home.load_layout(owner)
        if order is not None and player_off(owner):
            order = personal_home.keep_places(
                saved, order, personal_home.PLAYER_SECTIONS
            )
        layout = personal_home.layout_with(
            saved,
            list(order) if isinstance(order, list) else None,
            visible if isinstance(visible, dict) else None,
        )
        personal_home.save_layout(owner, layout)
        return {"status": "ok", "layout": personal_home.layout_view(layout)}

    def reset_home_layout(self) -> dict:
        from ..core import personal_home

        owner = self._personal_owner()
        view = personal_home.layout_view(personal_home.save_layout(owner, {}))
        if player_off(owner):
            view = [s for s in view if s["id"] not in personal_home.PLAYER_SECTIONS]
        return {"status": "ok", "layout": view}

    def pin_to_home(self, pin: dict) -> dict:
        """Pins a Library album, playlist, artist, genre or folder (up to 12)."""
        from ..core import personal_home

        ok, pins = personal_home.add_pin(
            self._personal_owner(), pin if isinstance(pin, dict) else {}
        )
        if not ok:
            full = len(pins) >= personal_home.PIN_LIMIT
            return {
                "status": "error",
                "error": (
                    f"Home holds {personal_home.PIN_LIMIT} pins. Unpin one first."
                    if full
                    else "This can't be pinned."
                ),
                "pins": pins,
            }
        return {"status": "ok", "pins": pins}

    def unpin_from_home(self, key: str) -> dict:
        from ..core import personal_home

        return {
            "status": "ok",
            "pins": personal_home.remove_pin(self._personal_owner(), str(key or "")),
        }

    def move_home_pin(self, key: str, to: int = 0) -> dict:
        from ..core import personal_home

        return {
            "status": "ok",
            "pins": personal_home.move_pin(
                self._personal_owner(), str(key or ""), int(to or 0)
            ),
        }

    def get_home_pin_songs(self, key: str) -> dict:
        """The songs a pin plays (genres and folders have no page of their
        own in the Library: they play)."""
        from ..core import personal_home

        owner = self._personal_owner()
        pin = next(
            (
                p
                for p in personal_home.load_pins(owner)
                if personal_home.pin_key(p) == key
            ),
            None,
        )
        if pin is None:
            return {"status": "error", "error": "This pin is gone.", "songs": []}
        songs = personal_home.pin_songs(
            owner,
            pin,
            personal_home.library_songs(getattr(self, "account_roots", None)),
        )
        return {"status": "ok", "songs": songs}

    # ── Listener profile ────────────────────────────────────────────────────

    def get_listening_rewind(self, year: int) -> dict:
        """The caller's "year in music" (core/listener_profile.py
        `rewind`)."""
        from ..core import listener_profile

        # bool is an int, and not a year.
        if type(year) is not int or not 1970 <= year <= date.today().year:
            return {"status": "error", "error": "Invalid year."}
        try:
            return {
                "status": "ok",
                **listener_profile.rewind(
                    self._personal_owner(),
                    year,
                    roots=getattr(self, "account_roots", None),
                ),
            }
        except Exception as e:
            self.log(f"[rewind] could not read the listening record: {e}", "error")
            return {"status": "error", "error": str(e)}

    def get_listener_profile(self) -> dict:
        """Totals and streaks, the last 30 days and 12 months, taste,
        time of day, habits, tops, the collection and the listener types
        (core/listener_profile.py)."""
        from ..core import listener_profile

        try:
            return {
                "status": "ok",
                **listener_profile.profile(
                    self._personal_owner(),
                    roots=getattr(self, "account_roots", None),
                ),
            }
        except Exception as e:
            self.log(f"[profile] could not read the listening record: {e}", "error")
            return {"status": "error", "error": str(e)}
