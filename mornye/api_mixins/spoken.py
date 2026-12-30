"""api_mixins/spoken.py — the Radio tab: live radio, podcasts, audiobooks.

The page's handle on core/spoken.py. Everything answers ``{"status": "ok",
...}`` or ``{"status": "error", "error": words}``. Off until turned on in
Settings > Podcasts and audiobooks (``spoken_set_enabled``); the rest still
answers while off, so turning it on shows what was saved before.

In ``--web`` multi-user mode each account keeps its own stations, shows and
books, and feed addresses may only reach hosts on the internet.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from ..core import podcast_downloads, spoken, transcripts
from ..core.paths import inside_roots

logger = logging.getLogger(__name__)

#: How often the shows with auto-download on are checked for new episodes.
AUTO_DOWNLOAD_EVERY_S = 3600


def _ok(**kw: Any) -> dict:
    return {"status": "ok", **kw}


def _err(exc: Exception | str) -> dict:
    return {"status": "error", "error": str(exc)}


def _show_summary(show: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in show.items() if k != "episodes"}
    out["episode_count"] = len(show.get("episodes") or [])
    return out


class SpokenMixin:
    def _spoken_owner(self) -> str:
        return getattr(self, "owner", "") or ""

    def _spoken_allow_private(self) -> bool:
        # The desktop app, or --web for one person: their own network too.
        return not self._spoken_owner()

    # -- the switch and the overview -------------------------------------------

    def spoken_status(self) -> dict:
        """The switch, saved stations, followed shows, the audiobook folders
        and books, and the new episodes Home shows."""
        state = spoken.load(self._spoken_owner())
        books = []
        for b in self._books(state):
            summary = {k: v for k, v in b.items() if k not in ("parts", "chapters")}
            summary["progress"] = state["progress"].get(f"book:{b['id']}") or {}
            books.append(summary)
        auto = set(podcast_downloads.settings(state)["shows"])
        if auto:
            self._podcast_schedule()
        return _ok(
            enabled=state["enabled"],
            stations=state["stations"],
            radio_country=state["radio_country"],
            podcasts=[
                {**_show_summary(s), "auto_download": s["id"] in auto}
                for s in state["podcasts"].values()
            ],
            audiobook_folders=state["audiobook_folders"],
            books=books,
            new_episodes=[
                {
                    **e,
                    "progress": state["progress"].get(e["key"]) or {},
                    "local_path": podcast_downloads.local_path(state, e["key"]),
                }
                for e in spoken.new_episodes(state)
            ],
        )

    def spoken_set_enabled(self, on: bool) -> dict:
        state = spoken.load(self._spoken_owner())
        state["enabled"] = bool(on)
        spoken.save(self._spoken_owner(), state)
        return self.spoken_status()

    # -- live radio ------------------------------------------------------------

    def radio_top(self, limit: int = 60, country: str = "") -> dict:
        try:
            return _ok(
                stations=spoken.directory().top(int(limit or 60), str(country or ""))
            )
        except (spoken.SpokenError, ValueError) as exc:
            return _err(exc)

    def radio_countries(self) -> dict:
        try:
            return _ok(countries=spoken.directory().countries())
        except spoken.SpokenError as exc:
            return _err(exc)

    def radio_set_country(self, code: str) -> dict:
        """Keeps the country of the popular stations: "auto" (the page's
        language), "" (the whole world) or a two-letter code."""
        raw = str(code or "").strip()
        value = "auto" if raw.lower() == "auto" else spoken.clean_country(raw)
        if raw and raw.lower() != "auto" and not value:
            return _err("That is not a country.")
        state = spoken.load(self._spoken_owner())
        state["radio_country"] = value
        spoken.save(self._spoken_owner(), state)
        return _ok(radio_country=value)

    def radio_search(self, name: str = "", tag: str = "", country: str = "") -> dict:
        try:
            stations = spoken.directory().search(
                str(name or ""), str(tag or ""), str(country or "")
            )
        except spoken.SpokenError as exc:
            return _err(exc)
        return _ok(stations=stations)

    def radio_click(self, uuid: str) -> dict:
        spoken.directory().click(str(uuid or ""))
        return _ok()

    def radio_save(self, station: dict) -> dict:
        clean = spoken.clean_station(station)
        if clean is None:
            return _err("That station cannot be saved.")
        state = spoken.load(self._spoken_owner())
        state["stations"] = [clean] + [
            s for s in state["stations"] if s.get("url") != clean["url"]
        ]
        spoken.save(self._spoken_owner(), state)
        return _ok(stations=state["stations"])

    def radio_remove(self, url: str) -> dict:
        state = spoken.load(self._spoken_owner())
        state["stations"] = [s for s in state["stations"] if s.get("url") != url]
        spoken.save(self._spoken_owner(), state)
        return _ok(stations=state["stations"])

    # -- podcasts --------------------------------------------------------------

    def podcast_search(self, term: str) -> dict:
        try:
            return _ok(results=spoken.search_podcasts(str(term or "")))
        except spoken.SpokenError as exc:
            return _err(exc)

    def _read_show(self, feed_url: str) -> dict[str, Any]:
        data = spoken.fetch(feed_url, allow_private=self._spoken_allow_private())
        return spoken.parse_feed(data, feed_url)

    def podcast_follow(self, feed_url: str) -> dict:
        """Follows the show at `feed_url` (its RSS or Atom address)."""
        url = str(feed_url or "").strip()
        try:
            show = self._read_show(url)
        except spoken.SpokenError as exc:
            return _err(exc)
        state = spoken.load(self._spoken_owner())
        known = state["podcasts"].get(show["id"]) or {}
        show["followed_ms"] = known.get("followed_ms") or spoken.now_ms()
        show["refreshed_ms"] = spoken.now_ms()
        state["podcasts"][show["id"]] = show
        spoken.save(self._spoken_owner(), state)
        return _ok(show=_show_summary(show))

    def podcast_unfollow(self, show_id: str) -> dict:
        sid = str(show_id or "")
        with spoken._lock:
            state = spoken.load(self._spoken_owner())
            show = state["podcasts"].pop(sid, None)
            if show:
                keys = {e["key"] for e in show.get("episodes") or []}
                state["progress"] = {
                    k: v for k, v in state["progress"].items() if k not in keys
                }
            podcast_downloads.forget(state, sid, self._podcast_base())
            spoken.save(self._spoken_owner(), state)
            if show:
                transcripts.forget(self._spoken_owner(), sid)
        self._podcast_download_soon()
        return _ok()

    def podcast_show(self, show_id: str) -> dict:
        """A followed show with its episodes and how far each was heard."""
        state = spoken.load(self._spoken_owner())
        show = state["podcasts"].get(str(show_id or ""))
        if not show:
            return _err("That show is not followed any more.")
        progress = state["progress"]
        episodes = [
            {
                **e,
                "progress": progress.get(e["key"]) or {},
                "local_path": podcast_downloads.local_path(state, e["key"]),
            }
            for e in show.get("episodes") or []
        ]
        auto = show["id"] in podcast_downloads.settings(state)["shows"]
        return _ok(show={**show, "episodes": episodes, "auto_download": auto})

    def podcast_refresh(self, show_id: str = "") -> dict:
        """Reads the followed shows' feeds again (one, or all)."""
        state = spoken.load(self._spoken_owner())
        ids = [str(show_id)] if show_id else list(state["podcasts"])
        errors = []
        for sid in ids:
            show = state["podcasts"].get(sid)
            if not show:
                continue
            try:
                fresh = self._read_show(show["feed_url"])
            except spoken.SpokenError as exc:
                errors.append(f"{show.get('title') or sid}: {exc}")
                continue
            fresh["followed_ms"] = show.get("followed_ms") or spoken.now_ms()
            fresh["refreshed_ms"] = spoken.now_ms()
            state["podcasts"][sid] = fresh
        self._save_feeds(state)
        self._podcast_download_soon()
        return _ok(errors=errors, new_episodes=spoken.new_episodes(state))

    def _save_feeds(self, fresh: dict[str, Any]) -> None:
        """Saves the shows just read, over the state as it is now: the
        downloads made meanwhile in the background stay recorded."""
        with spoken._lock:
            state = spoken.load(self._spoken_owner())
            for sid, show in fresh["podcasts"].items():
                # Not over a reading made meanwhile by someone else.
                known = state["podcasts"].get(sid)
                if not known:
                    continue
                read = known.get("refreshed_ms", 0)
                # A time still to come is a clock since corrected.
                if read > spoken.now_ms() or show.get("refreshed_ms", 0) >= read:
                    state["podcasts"][sid] = show
            spoken.save(self._spoken_owner(), state)

    def podcast_chapters(self, url: str) -> dict:
        """An episode's chapters, from its Podcasting 2.0 chapters file."""
        try:
            raw = spoken.fetch(
                str(url or ""), allow_private=self._spoken_allow_private()
            )
            return _ok(chapters=spoken.parse_podcast_chapters(json.loads(raw)))
        except (spoken.SpokenError, ValueError) as exc:
            return _err(exc)

    def _podcast_episode(self, key: str) -> tuple[dict, dict] | None:
        """(show, episode) of this account's followed shows."""
        for show in spoken.load(self._spoken_owner())["podcasts"].values():
            for episode in show.get("episodes") or []:
                if episode.get("key") == key:
                    return show, episode
        return None

    def podcast_transcript(self, key: str) -> dict:
        """An episode's transcript as [{start, end, text, speaker}], [] when
        it has none. Takes the episode's key, never an address."""
        key = str(key or "")
        found = self._podcast_episode(key)
        if not found:
            return _err("Unknown episode.")
        # Saved before feeds were read for transcripts: read this one again,
        # once while the app runs.
        if "transcripts" not in found[1]:
            sid = found[0]["id"]
            tried = self.__dict__.setdefault("_transcript_refreshed", set())
            locks = self.__dict__.setdefault("_transcript_locks", {})
            # Another episode of the show waits for the reading under way.
            with locks.setdefault(sid, threading.Lock()):
                if sid not in tried:
                    self.podcast_refresh(sid)
                    tried.add(sid)
            found = self._podcast_episode(key) or found
        show, episode = found
        try:
            lines = transcripts.load(
                self._spoken_owner(),
                show["id"],
                episode,
                show.get("language", ""),
                allow_private=self._spoken_allow_private(),
            )
        except spoken.SpokenError as exc:
            return _err(exc)
        return _ok(lines=lines)

    # -- where a show or book was left ------------------------------------------

    def spoken_save_progress(
        self, key: str, position: float, duration: float = 0, extra: Any = None
    ) -> dict:
        """The place reached in an episode (`podcast:…`) or a book
        (`book:<id>`, with `extra` = {"part": index}). Within the last 30 s
        an episode counts as played."""
        key = str(key or "")
        if not key.startswith(("podcast:", "book:")) or len(key) > 120:
            return _err("Unknown item.")
        try:
            pos = max(0.0, float(position or 0))
            dur = max(0.0, float(duration or 0))
        except (TypeError, ValueError):
            return _err("Bad position.")
        state = spoken.load(self._spoken_owner())
        entry: dict[str, Any] = {
            "position": round(pos, 1),
            "duration": round(dur, 1),
            "updated_ms": spoken.now_ms(),
            "played": bool(dur and pos >= dur - 30 and key.startswith("podcast:")),
        }
        if isinstance(extra, dict) and isinstance(extra.get("part"), int):
            entry["part"] = max(0, extra["part"])
        state["progress"][key] = entry
        spoken.save(self._spoken_owner(), state)
        if entry["played"]:
            self._podcast_download_soon()  # a played download may go
        return _ok(progress=entry)

    def spoken_mark_played(self, key: str, played: bool = True) -> dict:
        key = str(key or "")
        if not key.startswith(("podcast:", "book:")) or len(key) > 120:
            return _err("Unknown item.")
        state = spoken.load(self._spoken_owner())
        entry = state["progress"].get(key) or {"position": 0, "duration": 0}
        entry["played"] = bool(played)
        if not played:
            entry["position"] = 0
        entry["updated_ms"] = spoken.now_ms()
        state["progress"][key] = entry
        spoken.save(self._spoken_owner(), state)
        self._podcast_download_soon()
        return _ok(progress=entry)

    # -- podcast episodes downloaded on their own (core/podcast_downloads.py) --

    def _podcast_base(self) -> str:
        return str(getattr(self, "download_dir", "") or Path.home() / "Music")

    def podcast_downloads_status(self) -> dict:
        """The auto-download choices, the space used, and whether a run is on."""
        state = spoken.load(self._spoken_owner())
        cfg = podcast_downloads.settings(state)
        return _ok(
            **cfg,
            usage=podcast_downloads.usage(state),
            folder=str(podcast_downloads.folder(self._podcast_base())),
            running=self._podcast_running(),
            last=getattr(self, "_podcast_last", None) or {},
        )

    def podcast_set_auto_download(self, show_id: str, on: bool = True) -> dict:
        """Turns auto-download on or off for one followed show."""
        sid = str(show_id or "")
        with spoken._lock:
            state = spoken.load(self._spoken_owner())
            if on and sid not in state["podcasts"]:
                return _err("That show is not followed any more.")
            cfg = podcast_downloads.settings(state)
            shows = [s for s in cfg["shows"] if s != sid]
            if on:
                shows.append(sid)
            state["auto_download"] = {**cfg, "shows": shows}
            if not on:
                podcast_downloads.forget(state, sid, self._podcast_base())
            spoken.save(self._spoken_owner(), state)
        self._podcast_download_soon()
        return self.podcast_downloads_status()

    def podcast_set_download_limits(
        self, keep: Any = None, max_mb: Any = None, delete_played: Any = None
    ) -> dict:
        """How many unplayed episodes per show, the space for all of them,
        and whether played ones are removed."""
        with spoken._lock:
            state = spoken.load(self._spoken_owner())
            cfg = podcast_downloads.settings(state)
            if keep is not None:
                cfg["keep"] = keep
            if max_mb is not None:
                cfg["max_mb"] = max_mb
            if isinstance(delete_played, bool):
                cfg["delete_played"] = delete_played
            state["auto_download"] = cfg
            # Read back through settings(): out-of-range values are bounded.
            state["auto_download"] = podcast_downloads.settings(state)
            spoken.save(self._spoken_owner(), state)
        self._podcast_download_soon()
        return self.podcast_downloads_status()

    def podcast_download_now(self) -> dict:
        """Checks the auto-download shows for new episodes and downloads them
        now, in the background."""
        self._podcast_download_soon(refresh=True)
        return self.podcast_downloads_status()

    def _podcast_running(self) -> bool:
        worker = getattr(self, "_podcast_worker", None)
        return bool(worker and worker.is_alive())

    def _podcast_download_soon(self, refresh: bool = False) -> None:
        """Runs the downloads in a background thread (one at a time)."""
        if self._podcast_running():
            return
        state = spoken.load(self._spoken_owner())
        if not podcast_downloads.settings(state)[
            "shows"
        ] and not podcast_downloads.downloads(state):
            return
        worker = threading.Thread(
            target=self._podcast_download_run,
            args=(refresh,),
            name="podcast-downloads",
            daemon=True,
        )
        self._podcast_worker = worker
        worker.start()

    def _podcast_download_run(self, refresh: bool) -> None:
        owner = self._spoken_owner()
        try:
            if refresh:
                state = spoken.load(owner)
                for sid in podcast_downloads.settings(state)["shows"]:
                    show = state["podcasts"].get(sid)
                    if not show:
                        continue
                    try:
                        fresh = self._read_show(show["feed_url"])
                    except spoken.SpokenError:
                        continue
                    fresh["followed_ms"] = show.get("followed_ms") or spoken.now_ms()
                    fresh["refreshed_ms"] = spoken.now_ms()
                    state["podcasts"][sid] = fresh
                self._save_feeds(state)
            result = podcast_downloads.run(
                owner,
                self._podcast_base(),
                allow_private=self._spoken_allow_private(),
            )
            self._podcast_last = {**result, "at_ms": spoken.now_ms()}
            if result.get("downloaded"):
                logger.info(
                    "Podcasts: %d new episode(s) downloaded", result["downloaded"]
                )
            for error in result.get("errors") or []:
                logger.warning("Podcast download failed: %s", error)
        except Exception:
            logger.warning("Podcast downloads failed", exc_info=True)

    def _podcast_schedule(self) -> None:
        """Starts the hourly check for the shows with auto-download on (once)."""
        if getattr(self, "_podcast_timer_started", False):
            return
        self._podcast_timer_started = True

        def loop() -> None:
            while True:
                state = spoken.load(self._spoken_owner())
                if podcast_downloads.settings(state)["shows"]:
                    self._podcast_download_soon(refresh=True)
                time.sleep(AUTO_DOWNLOAD_EVERY_S)

        threading.Thread(target=loop, name="podcast-schedule", daemon=True).start()

    # -- audiobooks ------------------------------------------------------------

    def audiobook_set_folders(self, folders: list) -> dict:
        """The folders the books are in; scanned again at once."""
        clean: list[str] = []
        approved = getattr(self, "_is_approved_path", None)
        for f in folders or []:
            path = str(f or "").strip()
            if not path or path in clean:
                continue
            if approved is not None and not approved(os.path.expanduser(path)):
                return _err(f"{path} is outside the folders Mornye may read.")
            clean.append(path)
        state = spoken.load(self._spoken_owner())
        state["audiobook_folders"] = clean
        spoken.save(self._spoken_owner(), state)
        return self.audiobook_scan()

    def _books(self, state: dict) -> list[dict]:
        """The saved books, without those a limited account may not open."""
        roots = getattr(self, "account_roots", None)
        return [
            b
            for b in state["books"]
            if roots is None or all(inside_roots(p["path"], roots) for p in b["parts"])
        ]

    def audiobook_scan(self) -> dict:
        state = spoken.load(self._spoken_owner())
        folders = state["audiobook_folders"]
        # A folder saved before the account was limited may not be its own.
        roots = getattr(self, "account_roots", None)
        if roots is not None:
            folders = [f for f in folders if inside_roots(Path(f).expanduser(), roots)]
        try:
            books = spoken.scan_audiobooks(folders)
        except OSError as exc:
            return _err(exc)
        state["books"] = books
        spoken.save(self._spoken_owner(), state)
        return self.spoken_status()

    def audiobook_book(self, book_id: str) -> dict:
        """A book with its parts, chapters, bookmarks and where it was left."""
        state = spoken.load(self._spoken_owner())
        book = next((b for b in self._books(state) if b["id"] == book_id), None)
        if not book:
            return _err("That book is not in your folders any more.")
        return _ok(
            book={
                **book,
                "progress": state["progress"].get(f"book:{book_id}") or {},
                "bookmarks": state["bookmarks"].get(book_id) or [],
            }
        )

    def audiobook_bookmark_add(
        self, book_id: str, part: int, position: float, label: str = ""
    ) -> dict:
        state = spoken.load(self._spoken_owner())
        book = next((b for b in state["books"] if b["id"] == book_id), None)
        if not book:
            return _err("That book is not in your folders any more.")
        try:
            part_i = max(0, min(len(book["parts"]) - 1, int(part)))
            pos = max(0.0, float(position))
        except (TypeError, ValueError):
            return _err("Bad position.")
        mark = {
            "id": secrets.token_hex(6),
            "part": part_i,
            "position": round(pos, 1),
            "label": str(label or "").strip()[:120],
            "created_ms": spoken.now_ms(),
        }
        marks = state["bookmarks"].setdefault(book_id, [])
        marks.append(mark)
        marks.sort(key=lambda m: (m["part"], m["position"]))
        spoken.save(self._spoken_owner(), state)
        return _ok(bookmarks=marks)

    def audiobook_bookmark_remove(self, book_id: str, mark_id: str) -> dict:
        state = spoken.load(self._spoken_owner())
        marks = [
            m for m in state["bookmarks"].get(book_id) or [] if m.get("id") != mark_id
        ]
        state["bookmarks"][book_id] = marks
        spoken.save(self._spoken_owner(), state)
        return _ok(bookmarks=marks)

    def audiobook_default_folder(self) -> dict:
        """A first guess for the audiobook folder: ~/Audiobooks if there."""
        guess = Path.home() / "Audiobooks"
        return _ok(path=str(guess) if guess.is_dir() else "")
