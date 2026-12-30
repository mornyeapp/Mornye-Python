"""core/subsonic.py — the library as a Subsonic / OpenSubsonic server sees it.

Apps such as Symfonium, Feishin, DSub or Substreamer speak the Subsonic API.
With it, the music Mornye keeps can be played from them, on a phone or
another computer, instead of only from the Player page. The HTTP side is
webapi/subsonic.py; this module is everything underneath it:

- **The index.** Built from the Player's stored library
  (core/player_library.py): songs, albums and artists with stable ids.
  A song's id is derived from its path, an album's from its first album
  artist and title, an artist's from the name, so the ids a client has
  saved still mean the same thing after a rescan. Artists are split the way
  the Player splits them ("Doja Cat;SZA" is two artists), and an album shared
  by two artists belongs to both.
- **Credentials.** Off unless MORNYE_SUBSONIC_PASSWORD is set. Subsonic's
  token scheme needs the password itself (md5(password + salt)), so it is a
  password of its own, never a web account's (those are stored hashed).
  MORNYE_SUBSONIC_API_KEY enables OpenSubsonic's apiKey instead or as well.
- **What a client keeps on the server.** Stars, play counts, playlists and
  the saved play queue (schema v12).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import db, player_library
from .env import env_value

logger = logging.getLogger(__name__)

API_VERSION = "1.16.1"
SERVER_TYPE = "mornye"

UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_ALBUM = "Unknown Album"
USER_ENV = "MORNYE_SUBSONIC_USER"
PASSWORD_ENV = "MORNYE_SUBSONIC_PASSWORD"
API_KEY_ENV = "MORNYE_SUBSONIC_API_KEY"
DEFAULT_USER = "mornye"
MUSIC_FOLDER_ID = 1


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


def username() -> str:
    return (env_value(USER_ENV, "") or "").strip() or DEFAULT_USER


def _password() -> str:
    return env_value(PASSWORD_ENV, "") or ""


def _api_key() -> str:
    return env_value(API_KEY_ENV, "") or ""


def enabled() -> bool:
    """Whether the Subsonic API answers at all."""
    return bool(_password() or _api_key())


class AuthError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def authenticate(params: dict[str, str]) -> str:
    """The user a request authenticates as, or AuthError.

    Accepts the three forms clients use: `apiKey` (OpenSubsonic), `t` + `s`
    (token: md5(password + salt)), and `p` (the password in clear, or as
    `enc:` + hex). Comparisons are constant-time.
    """
    key = params.get("apiKey", "")
    if key:
        expected = _api_key()
        if expected and hmac.compare_digest(key, expected):
            return username()
        raise AuthError(44, "Invalid API key")
    user = params.get("u", "")
    if not user:
        raise AuthError(10, "Required parameter is missing: u")
    password = _password()
    if not password or not hmac.compare_digest(user, username()):
        raise AuthError(40, "Wrong username or password")
    token, salt = params.get("t", ""), params.get("s", "")
    if token and salt:
        digest = hashlib.md5((password + salt).encode("utf-8")).hexdigest()
        if hmac.compare_digest(token.lower(), digest):
            return user
        raise AuthError(40, "Wrong username or password")
    clear = params.get("p", "")
    if clear.startswith("enc:"):
        try:
            clear = bytes.fromhex(clear[4:]).decode("utf-8")
        except ValueError:
            raise AuthError(40, "Wrong username or password") from None
    if clear and hmac.compare_digest(clear, password):
        return user
    raise AuthError(10 if not clear else 40, "Wrong username or password")


# ---------------------------------------------------------------------------
# The index
# ---------------------------------------------------------------------------


#: Artist names with a comma in them, kept whole (the mobile app's
#: knownArtistNamesWithSeparators). "&" never splits, so no other name needs
#: listing. js/library.js artistNames has the same list.
_WHOLE_NAMES = (
    "Blood, Sweat & Tears",
    "Crosby, Stills & Nash",
    "Crosby, Stills, Nash & Young",
    "Dave Dee, Dozy, Beaky, Mick & Tich",
    "Earth, Wind & Fire",
    "Emerson, Lake & Palmer",
    "Now, Now",
    "Peter, Paul and Mary",
    "Peter, Paul & Mary",
    "Tyler, the Creator",
)
_WHOLE_RE = re.compile(
    r"(?<![^\s,;/\x00])(?:"
    + "|".join(map(re.escape, sorted(_WHOLE_NAMES, key=len, reverse=True)))
    + r")(?![^\s,;/\x00])",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(
    r"\s*[;,\x00]\s*|\s+/\s+|\s+(?:featuring|feat\.?|ft\.?)\s+", re.IGNORECASE
)


def _unique(names: Iterable[Any]) -> list[str]:
    out: dict[str, str] = {}
    for name in names:
        name = str(name).strip()
        if name:
            out.setdefault(name.lower(), name)
    return list(out.values())


def artist_names(value: str) -> list[str]:
    """The artists one tag's text credits, as the Player splits them.

    ";", NUL, "," and "feat." separate, "/" only with a space on both sides
    ("AC/DC" stays one name), "&" never.
    """
    kept = _WHOLE_RE.sub(lambda m: m[0].replace(",", "\x01"), value or "")
    kept = re.sub(r"(?<=\d),(?=\d)", "\x01", kept)  # "10,000 Maniacs"
    return _unique(p.replace("\x01", ",") for p in _SPLIT_RE.split(kept))


def _id_artists(value: str) -> list[str]:
    """The split album ids are made from. It stays as it was, so that an
    album keeps its id, and the stars a client gave it."""
    out: list[str] = []
    for part in re.split(r"\s*[;\x00]\s*", value or ""):
        pieces = re.split(r"\s*/\s*", part) if re.search(r"\s", part) else [part]
        out += pieces
    return _unique(out)


def _id(prefix: str, *parts: str) -> str:
    raw = "\x1f".join(p.lower() for p in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def song_id(path: str) -> str:
    """The id of the song stored at `path`."""
    return _id("so-", path)


_CONTENT_TYPES = {
    "flac": "audio/flac",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "wav": "audio/wav",
    "aiff": "audio/aiff",
    "aif": "audio/aiff",
    "wv": "audio/x-wavpack",
    "tta": "audio/x-tta",
    "wma": "audio/x-ms-wma",
    "ape": "audio/x-ape",
}


def content_type(suffix: str) -> str:
    return _CONTENT_TYPES.get(suffix.lower().lstrip("."), "application/octet-stream")


@dataclass
class Song:
    id: str
    path: str
    size: int
    title: str
    artists: list[str]
    album: str
    album_id: str
    album_artists: list[str]
    track: int
    disc: int
    year: int
    genre: str
    duration: int
    suffix: str
    #: The whole GENRE tag ("Rock; Alternative"), as Mornye's own Link host
    #: sends it: a phone comparing its saved copy (Link "Update metadata")
    #: reads this, and `genre` (the first name) groups getGenres.
    genre_tag: str = ""
    isrc: str = ""

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)


@dataclass
class Album:
    id: str
    name: str
    artists: list[str]
    songs: list[Song] = field(default_factory=list)

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)

    @property
    def year(self) -> int:
        return next((s.year for s in self.songs if s.year), 0)

    @property
    def genre(self) -> str:
        return next((s.genre for s in self.songs if s.genre), "")

    @property
    def duration(self) -> int:
        return sum(s.duration for s in self.songs)


@dataclass
class Artist:
    id: str
    name: str
    albums: list[Album] = field(default_factory=list)


@dataclass
class Index:
    songs: dict[str, Song]
    albums: dict[str, Album]
    artists: dict[str, Artist]
    created: float


def artist_id(name: str) -> str:
    return _id("ar-", name)


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def album_id_of(row: dict[str, Any]) -> str:
    """The id of the album the library row `row` is listed in."""
    owner = (
        _id_artists(str(row.get("album_artist", "")))
        or _id_artists(str(row.get("artist", "")))
        or [UNKNOWN_ARTIST]
    )
    name = str(row.get("album", "")).strip() or UNKNOWN_ALBUM
    return _id("al-", owner[0], name)


def build_index(rows: list[tuple[str, int, dict[str, Any]]]) -> Index:
    """The Subsonic view of the stored library rows."""
    songs: dict[str, Song] = {}
    albums: dict[str, Album] = {}
    artists: dict[str, Artist] = {}

    for path, size, row in rows:
        # The placeholders Mornye's own Link host puts in empty tags: a phone
        # updating its saved copies (Link "Update metadata") knows them and
        # never writes them into a file.
        artist, album_artist = (
            str(row.get("artist", "")),
            str(row.get("album_artist", "")),
        )
        # The file's own list when its tag holds one, else the text split.
        track_artists = (
            _unique(row.get("artists") or [])
            or artist_names(artist)
            or [UNKNOWN_ARTIST]
        )
        album_artists = (
            _unique(row.get("album_artists") or [])
            or artist_names(album_artist)
            or track_artists
        )
        album_name = str(row.get("album", "")).strip() or UNKNOWN_ALBUM
        album_id = album_id_of(row)
        song = Song(
            id=song_id(path),
            path=path,
            size=size,
            title=str(row.get("title", "")) or Path(path).stem,
            artists=track_artists,
            album=album_name,
            album_id=album_id,
            album_artists=album_artists,
            track=_int(row.get("track")),
            disc=_int(row.get("disc")),
            year=_int(str(row.get("year", ""))[:4]),
            genre=str(row.get("genre", "")).split(";")[0].strip(),
            duration=_int(row.get("duration_s")),
            suffix=Path(path).suffix.lstrip(".").lower(),
            genre_tag=str(row.get("genre", "")).strip(),
            isrc=str(row.get("isrc", "")).strip().upper(),
        )
        songs[song.id] = song
        album = albums.get(album_id)
        if album is None:
            album = albums[album_id] = Album(album_id, album_name, album_artists)
        album.songs.append(song)

    for album in albums.values():
        album.songs.sort(key=lambda s: (s.disc, s.track, s.title.lower()))
        credited: list[str] = list(album.artists)
        for song in album.songs:
            seen = {c.lower() for c in credited}
            credited += [n for n in song.artists if n.lower() not in seen]
        for name in credited:
            aid = artist_id(name)
            if aid not in artists:
                artists[aid] = Artist(aid, name)
            artists[aid].albums.append(album)
    for a in artists.values():
        a.albums.sort(key=lambda al: (al.year or 9999, al.name.lower()))
    return Index(songs, albums, artists, time.time())


_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"version": None, "index": None}


def index() -> Index:
    """The current index, rebuilt only when the stored library changed."""
    current = player_library.version()
    with _cache_lock:
        if _cache["index"] is None or _cache["version"] != current:
            # Every row on purpose: Subsonic has one operator credential and
            # serves the operator's whole library.
            _cache["index"] = build_index(player_library.all_rows())
            _cache["version"] = current
        return _cache["index"]


#: Where macOS mounts disks and network shares.
_VOLUMES = "/Volumes"


def missing_volumes(paths: Iterable[str]) -> list[str]:
    """The disks and shares under /Volumes that hold `paths` but are not
    mounted now (macOS; [] elsewhere). The stored library still lists their
    songs. Reads only the names in /Volumes: a share that stopped answering
    would block a look inside it."""
    if sys.platform != "darwin":
        return []
    prefix = _VOLUMES + "/"
    names = {p[len(prefix) :].split("/", 1)[0] for p in paths if p.startswith(prefix)}
    if not names:
        return []
    try:
        mounted = set(os.listdir(_VOLUMES))
    except OSError:
        return []
    return sorted(prefix + name for name in names - mounted)


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

_scan_lock = threading.Lock()
_scan_state: dict[str, Any] = {"scanning": False}


def scan_status() -> dict[str, Any]:
    return {"scanning": _scan_state["scanning"], "count": len(index().songs)}


def start_scan(roots: list[str], on_complete: Callable[[], None] | None = None) -> bool:
    """Syncs the stored library with `roots` in the background.

    Returns false when another scan is running. ``on_complete`` runs after a
    successful sync, on the scan thread.
    """

    def run() -> None:
        try:
            result = player_library.sync(roots)
            logger.info("[subsonic] library synced: %s", result)
            if on_complete is not None:
                on_complete()
        except Exception:
            logger.warning("[subsonic] library scan failed", exc_info=True)
        finally:
            _scan_state["scanning"] = False
            db.close_thread_connection()

    with _scan_lock:
        if _scan_state["scanning"]:
            return False
        _scan_state["scanning"] = True
    threading.Thread(target=run, name="subsonic-scan", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Lyrics
# ---------------------------------------------------------------------------

_LRC_LINE = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
#: The ``<mm:ss.xx>`` before each word of an enhanced-LRC line. Captured, so
#: re.split() hands back text, minutes, seconds, text, … starting with text.
_LRC_WORD = re.compile(r"<(\d+):(\d+(?:[.:]\d+)?)>")
#: What core/lyrics.py writes between words for Jellyfin (JELLYFIN_WORD_GAP):
#: a blank a trim leaves alone. A client is sent a plain space.
_WORD_GAP = "⠀"


@dataclass(frozen=True)
class LyricWord:
    """One timed word (or syllable) of a line, as an OpenSubsonic ``cue``.

    `byte_start` and `byte_end` are the UTF-8 bytes of the word in the
    line's text, both inclusive. `end` is the time of the tag after the
    word; None for every word of a line whose last word nothing closes."""

    start: int
    end: int | None
    value: str
    byte_start: int
    byte_end: int


@dataclass(frozen=True)
class LyricLine:
    start: int
    value: str
    words: tuple[LyricWord, ...] = ()


def _lrc_ms(minutes: str, seconds: str) -> int:
    return round((int(minutes) * 60 + float(seconds.replace(":", "."))) * 1000)


def _timed_words(body: str) -> tuple[str, tuple[LyricWord, ...]]:
    """The text of a line without its line stamps, and its words when it
    is enhanced LRC. A line whose times run backwards has no words: its
    timing cannot be trusted, and it still shows as a line."""
    pieces = _LRC_WORD.split(body.replace(_WORD_GAP, " "))
    texts = pieces[::3]
    times = [_lrc_ms(m, s) for m, s in zip(pieces[1::3], pieces[2::3], strict=True)]
    full = "".join(texts)
    value = full.strip()
    if not times or times != sorted(times):
        return value, ()
    lead = len(full) - len(full.lstrip())
    words: list[LyricWord] = []
    at = len(texts[0])
    for i, start in enumerate(times):
        text = texts[i + 1]
        word = text.strip()
        if word:
            first = at + (len(text) - len(text.lstrip())) - lead
            byte_start = len(value[:first].encode("utf-8"))
            words.append(
                LyricWord(
                    start=start,
                    end=times[i + 1] if i + 1 < len(times) else None,
                    value=word,
                    byte_start=byte_start,
                    byte_end=byte_start + len(word.encode("utf-8")) - 1,
                )
            )
        at += len(text)
    if any(w.end is None for w in words):
        # OpenSubsonic: every cue of a line has an end, or none has.
        words = [
            LyricWord(w.start, None, w.value, w.byte_start, w.byte_end) for w in words
        ]
    return value, tuple(words)


def parse_lyrics(text: str) -> tuple[bool, list[LyricLine]] | None:
    """(synced, lines) of LRC or .mlrc text; None when it holds none.

    Enhanced LRC keeps its word timing in each line's `words`, but only when
    some line really is split into two or more timed words: lyrics that time
    every line as one piece (``<start>whole line<end>``) are line-synced.
    Translation tags are left out: OpenSubsonic lyrics have one text per
    line. A line with several stamps (a repeated chorus) is listed at each
    of them without words, which are timed only once."""
    if not text.strip():
        return None
    timed: list[LyricLine] = []
    plain: list[str] = []
    for raw in text.splitlines():
        stamps = list(_LRC_LINE.finditer(raw))
        value, words = _timed_words(_LRC_LINE.sub("", raw))
        if stamps:
            if len(stamps) > 1:
                words = ()
            for m in stamps:
                timed.append(LyricLine(_lrc_ms(m.group(1), m.group(2)), value, words))
        elif raw.strip() and not re.match(r"^\[[a-z][a-z0-9_-]*:", raw.strip(), re.I):
            plain.append(raw.strip())
    if timed:
        timed.sort(key=lambda line: (line.start, line.value))
        if not any(len(line.words) > 1 for line in timed):
            timed = [LyricLine(line.start, line.value) for line in timed]
        return True, timed
    return False, [LyricLine(0, line) for line in plain]


def structured_lyrics_for(song: Song) -> tuple[bool, list[LyricLine]] | None:
    """The lyrics of `song` from a .mlrc or .lrc beside the file or the
    embedded lyrics; None when there are none."""
    from .lyric_tags import sidecar_lyrics

    text = sidecar_lyrics(song.path)
    if not text:
        try:
            from .tagger import read_embedded_tags

            text = read_embedded_tags(song.path, include_cover=False).lyrics or ""
        except Exception:
            text = ""
    return parse_lyrics(text)


def lyrics_for(song: Song) -> tuple[bool, list[tuple[int, str]]] | None:
    """(synced, [(start ms, text)]): `structured_lyrics_for` without the
    word timing."""
    found = structured_lyrics_for(song)
    if found is None:
        return None
    synced, lines = found
    return synced, [(line.start, line.value) for line in lines]


# ---------------------------------------------------------------------------
# What a client keeps on the server
# ---------------------------------------------------------------------------


def starred(user: str, favorite_owner: str | None = None) -> dict[str, float]:
    rows = (
        db.connection()
        .execute(
            "SELECT item_id, starred_at FROM subsonic_starred WHERE username = ?",
            (user,),
        )
        .fetchall()
    )
    out = {r["item_id"]: float(r["starred_at"]) for r in rows}
    if favorite_owner is not None:
        from . import player_favorites

        songs = {song.id: song for song in index().songs.values()}
        existing = player_favorites.list_favorites(favorite_owner)
        have = {favorite["path"] for favorite in existing}
        legacy = [
            songs[song_id].path
            for song_id in out
            if song_id in songs and songs[song_id].path not in have
        ]
        if legacy:
            player_favorites.set_favorite(favorite_owner, legacy, True)
            existing = player_favorites.list_favorites(favorite_owner)
        legacy_song_ids = [song_id for song_id in out if song_id in songs]
        if legacy_song_ids:
            with db.transaction() as conn:
                conn.executemany(
                    "DELETE FROM subsonic_starred WHERE username=? AND item_id=?",
                    [(user, song_id) for song_id in legacy_song_ids],
                )
        out = {song_id: stamp for song_id, stamp in out.items() if song_id not in songs}
        by_path = {song.path: song.id for song in songs.values()}
        for favorite in existing:
            song_id = by_path.get(favorite["path"])
            if song_id:
                out[song_id] = float(favorite["added_at"])
    return out


def set_starred(
    user: str, ids: list[str], on: bool, favorite_owner: str | None = None
) -> None:
    now = time.time()
    if favorite_owner is not None:
        from . import player_favorites

        idx = index()
        songs = {song.id: song.path for song in idx.songs.values()}
        paths = [songs[item] for item in ids if item in songs]
        if paths:
            player_favorites.set_favorite(favorite_owner, paths, on)
            with db.transaction() as conn:
                conn.executemany(
                    "DELETE FROM subsonic_starred WHERE username=? AND item_id=?",
                    [(user, item) for item in ids if item in songs],
                )
        ids = [item for item in ids if item not in songs]
        if not ids:
            return
    with db.transaction() as conn:
        for item in ids:
            if on:
                conn.execute(
                    "INSERT OR IGNORE INTO subsonic_starred VALUES (?, ?, ?)",
                    (user, item, now),
                )
            else:
                conn.execute(
                    "DELETE FROM subsonic_starred WHERE username = ? AND item_id = ?",
                    (user, item),
                )


def plays(user: str) -> dict[str, tuple[int, float]]:
    rows = (
        db.connection()
        .execute(
            "SELECT song_id, plays, last_played FROM subsonic_plays WHERE username = ?",
            (user,),
        )
        .fetchall()
    )
    return {r["song_id"]: (int(r["plays"]), float(r["last_played"])) for r in rows}


def scrobble(user: str, song_ids: list[str], when: float | None = None) -> None:
    now = when or time.time()
    with db.transaction() as conn:
        for sid in song_ids:
            conn.execute(
                "INSERT INTO subsonic_plays (username, song_id, plays, last_played)"
                " VALUES (?, ?, 1, ?) ON CONFLICT(username, song_id) DO UPDATE SET"
                " plays = plays + 1, last_played = excluded.last_played",
                (user, sid, now),
            )


def repoint_ids(conn, ids: dict[str, str]) -> None:
    """Gives what clients keep the new ids of songs that moved (an id follows
    from the path): stars, play counts, playlists and saved queues. `ids`
    maps old to new. Where two rows meet, the star already there stays and
    the plays add up. Runs in the caller's transaction
    (core/library_reorganize.py)."""
    ids = {old: new for old, new in ids.items() if old != new}
    if not ids:
        return
    stars = [
        r
        for r in conn.execute("SELECT * FROM subsonic_starred").fetchall()
        if r["item_id"] in ids
    ]
    counted = [
        r
        for r in conn.execute("SELECT * FROM subsonic_plays").fetchall()
        if r["song_id"] in ids
    ]
    # Every old row goes first: one file may move to where another just was.
    conn.executemany(
        "DELETE FROM subsonic_starred WHERE username = ? AND item_id = ?",
        [(r["username"], r["item_id"]) for r in stars],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO subsonic_starred (username, item_id, starred_at)"
        " VALUES (?, ?, ?)",
        [(r["username"], ids[r["item_id"]], r["starred_at"]) for r in stars],
    )
    conn.executemany(
        "DELETE FROM subsonic_plays WHERE username = ? AND song_id = ?",
        [(r["username"], r["song_id"]) for r in counted],
    )
    conn.executemany(
        "INSERT INTO subsonic_plays (username, song_id, plays, last_played)"
        " VALUES (?, ?, ?, ?) ON CONFLICT(username, song_id) DO UPDATE SET"
        " plays = plays + excluded.plays,"
        " last_played = MAX(last_played, excluded.last_played)",
        [
            (r["username"], ids[r["song_id"]], r["plays"], r["last_played"])
            for r in counted
        ],
    )

    def stored(text: str) -> list[str]:
        value = db.loads(text, [])
        if not isinstance(value, list):
            return []
        return [s for s in value if isinstance(s, str)]

    for row in conn.execute("SELECT id, songs FROM subsonic_playlists").fetchall():
        songs = stored(row["songs"])
        if any(s in ids for s in songs):
            conn.execute(
                "UPDATE subsonic_playlists SET songs = ?, changed = ? WHERE id = ?",
                (db.dumps([ids.get(s, s) for s in songs]), time.time(), row["id"]),
            )
    for row in conn.execute("SELECT * FROM subsonic_play_queue").fetchall():
        songs = stored(row["songs"])
        if row["current"] in ids or any(s in ids for s in songs):
            conn.execute(
                "UPDATE subsonic_play_queue SET current = ?, songs = ?"
                " WHERE username = ?",
                (
                    ids.get(row["current"], row["current"]),
                    db.dumps([ids.get(s, s) for s in songs]),
                    row["username"],
                ),
            )


def _playlist(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "owner": row["username"],
        "name": row["name"],
        "comment": row["comment"],
        "public": bool(row["public"]),
        "songs": [s for s in db.loads(row["songs"], []) if isinstance(s, str)],
        "created": float(row["created"]),
        "changed": float(row["changed"]),
    }


def playlists(user: str) -> list[dict[str, Any]]:
    rows = (
        db.connection()
        .execute(
            "SELECT * FROM subsonic_playlists WHERE username = ? OR public = 1"
            " ORDER BY name COLLATE NOCASE",
            (user,),
        )
        .fetchall()
    )
    return [_playlist(r) for r in rows]


def playlist(playlist_id: str) -> dict[str, Any] | None:
    row = (
        db.connection()
        .execute("SELECT * FROM subsonic_playlists WHERE id = ?", (playlist_id,))
        .fetchone()
    )
    return _playlist(row) if row else None


def save_playlist(
    user: str,
    *,
    playlist_id: str | None = None,
    name: str | None = None,
    comment: str | None = None,
    public: bool | None = None,
    songs: list[str] | None = None,
) -> str:
    now = time.time()
    current = playlist(playlist_id) if playlist_id else None
    if current is None:
        new_id = "pl-" + secrets.token_hex(8)
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO subsonic_playlists"
                " (id, username, name, comment, public, songs, created, changed)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    user,
                    name or "New playlist",
                    comment or "",
                    1 if public else 0,
                    db.dumps(songs or []),
                    now,
                    now,
                ),
            )
        return new_id
    with db.transaction() as conn:
        conn.execute(
            "UPDATE subsonic_playlists SET name = ?, comment = ?, public = ?,"
            " songs = ?, changed = ? WHERE id = ?",
            (
                current["name"] if name is None else name,
                current["comment"] if comment is None else comment,
                (1 if current["public"] else 0) if public is None else int(public),
                db.dumps(current["songs"] if songs is None else songs),
                now,
                current["id"],
            ),
        )
    return current["id"]


def delete_playlist(playlist_id: str) -> None:
    with db.transaction() as conn:
        conn.execute("DELETE FROM subsonic_playlists WHERE id = ?", (playlist_id,))


def play_queue(user: str) -> dict[str, Any] | None:
    row = (
        db.connection()
        .execute("SELECT * FROM subsonic_play_queue WHERE username = ?", (user,))
        .fetchone()
    )
    if not row:
        return None
    return {
        "current": row["current"],
        "position": int(row["position"]),
        "songs": [s for s in db.loads(row["songs"], []) if isinstance(s, str)],
        "changed": float(row["changed"]),
        "changed_by": row["changed_by"],
    }


def save_play_queue(
    user: str, songs: list[str], current: str, position: int, client: str
) -> None:
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO subsonic_play_queue"
            " (username, current, position, songs, changed, changed_by)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(username) DO UPDATE SET"
            " current = excluded.current, position = excluded.position,"
            " songs = excluded.songs, changed = excluded.changed,"
            " changed_by = excluded.changed_by",
            (user, current, int(position), db.dumps(songs), time.time(), client),
        )
