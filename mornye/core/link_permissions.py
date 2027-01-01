"""core/link_permissions.py — what each paired device may do on this computer.

The names, what each one covers and the one check, as the Rust desktop has
them (`rust_backend/crates/link/src/permissions.rs`). A device may do
everything until its owner narrows it (Settings › Mornye Link ›
Permissions); core/link.py keeps the choices in ``permissions.json``.

A new op, Subsonic method, socket frame or push goes in one of the tables
below: what is not listed is refused to every narrowed device.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

#: The wire names, in wire order. ``relay`` is a phone's own setting: it is
#: sent, but nothing here needs it and it has no switch.
PERMISSIONS = (
    "player",
    "catalog",
    "stream",
    "transfers",
    "collections",
    "settings",
    "files",
    "relay",
)
#: A permission counts only while the ones it needs are on too.
REQUIRES = {
    "stream": ("catalog",),
    "transfers": ("catalog", "stream"),
    "collections": ("catalog",),
    "files": ("catalog",),
    "relay": ("player",),
}
#: The ops and Subsonic methods of a device's own play queue: "Turn off the
#: player" here (core/player_off.py) does not withhold ``player`` from them.
OWN_QUEUE = frozenset(
    {
        "subsonic/getPlayQueue",
        "subsonic/savePlayQueue",
        "getPlayQueue",
        "savePlayQueue",
    }
)
#: ``permission`` in a refusal for something not listed here, that any of
#: several permissions allow, or from a device no longer paired.
ALL = "all"
#: The feature: a ``hello`` that names it hears ``permissions`` and
#: ``refused`` frames.
FEATURE = "permissions"

#: Any one of these permissions is enough; none is needed when empty. None:
#: not listed, so only a device that was never narrowed may.
Need = tuple[str, ...] | None

NOTHING: Need = ()
PLAYER: Need = ("player",)
CATALOG: Need = ("catalog",)
STREAM: Need = ("stream",)
TRANSFERS: Need = ("transfers",)
COLLECTIONS: Need = ("collections",)
SETTINGS: Need = ("settings",)
FILES: Need = ("files",)
#: An upload that does not say what it is for (an older phone's).
PLAYER_OR_COPY: Need = ("player", "transfers")


def _table(*groups: tuple[Need, str]) -> dict[str, Need]:
    return {name: need for need, names in groups for name in names.split()}


#: ``/mornye/v1/<op>``; ``downloads/<job>/<action>`` and ``files/<name>``
#: are in for_op.
OPS = _table(
    (
        NOTHING,
        "info ws pair pair/start pair/finish pair/request pair/reveal pair/wait",
    ),
    (
        PLAYER,
        "state player/details command handoff/play handoff/append handoff/current "
        "queue/add devices transfer together/time together/start together/align "
        "together/stop subsonic/getPlayQueue subsonic/savePlayQueue",
    ),
    (CATALOG, "resolve"),
    (TRANSFERS, "downloads open transfers/offer phone/catalog phone/covers"),
    (
        COLLECTIONS,
        "collections history history/artwork playlists playlists/get "
        "playlists/cover playlists/create playlists/update playlists/delete "
        "subsonic/getPlaylists subsonic/getPlaylist subsonic/createPlaylist "
        "subsonic/updatePlaylist subsonic/deletePlaylist subsonic/star "
        "subsonic/unstar subsonic/getStarred subsonic/getStarred2 "
        "subsonic/scrobble",
    ),
    (SETTINGS, "preferences preferences/profile preferences/app"),
    (FILES, "library/jobs"),
)

#: ``/rest/<method>``.
SUBSONIC = _table(
    (NOTHING, "ping getLicense getOpenSubsonicExtensions getMusicFolders getUser"),
    (
        CATALOG,
        "getIndexes getArtists getArtist getAlbum getSong getMusicDirectory "
        "getArtistInfo getArtistInfo2 getAlbumInfo getAlbumInfo2 getSimilarSongs "
        "getSimilarSongs2 getTopSongs getAlbumList getAlbumList2 getRandomSongs "
        "getGenres getSongsByGenre search2 search3 getCoverArt getLyrics "
        "getLyricsBySongId getScanStatus startScan getNowPlaying getPodcasts "
        "getInternetRadioStations getBookmarks getShares",
    ),
    (STREAM, "stream download"),
    (
        COLLECTIONS,
        "getPlaylists getPlaylist createPlaylist updatePlaylist deletePlaylist "
        "star unstar getStarred getStarred2 scrobble setRating",
    ),
    (PLAYER, "getPlayQueue savePlayQueue"),
)

#: Socket frames from the device. Its own player and its answers to this
#: computer's requests need nothing.
FRAMES = _table(
    (
        NOTHING,
        "hello player.state client.features command.result files.sending "
        "files.preparing files.failed files.lyrics files.deleted "
        "transfers.status transfers.cancel refused",
    ),
    (PLAYER, "together.state together.action"),
    (CATALOG, "lyrics.translation lyrics.translation.request"),
    (TRANSFERS, "downloads.subscribe"),
    (COLLECTIONS, "collections.changed"),
    (SETTINGS, "preferences.changed"),
    (FILES, "library.jobs"),
)

#: Socket frames to the device. What this computer asks of it needs nothing:
#: the device decides. ``library.job`` tells it how its own job ended.
PUSHES = _table(
    (
        NOTHING,
        "welcome permissions refused command files.request files.lyrics.request "
        "files.delete.request transfers.offer transfers.status transfers.cancel "
        "library.job",
    ),
    (PLAYER, "player.state together.state together.action devices"),
    (CATALOG, "catalog.changed lyrics.translation"),
    (
        TRANSFERS,
        "downloads.changed downloads.delta downloads.jobs.changed "
        "downloads.jobs.delta",
    ),
    (COLLECTIONS, "collections.changed playlists.changed"),
    (SETTINGS, "preferences.changed"),
)


def for_op(
    op: str, method: str, purpose: str = "", body: dict[str, Any] | None = None
) -> Need:
    """What ``/mornye/v1/<op>`` needs. ``purpose`` is an upload's ``?for=``.
    Asked before the body is read, and again with it: only then is a file
    job told from cancelling one, which a device may always do to its own."""
    if method == "PUT" and op.startswith("files/"):
        return (purpose,) if purpose in ("player", "transfers") else PLAYER_OR_COPY
    if op == "library/jobs" and (
        method == "GET"
        or (method == "POST" and (body is None or body.get("cancel") is True))
    ):
        return NOTHING
    if op.startswith("downloads/"):
        return TRANSFERS
    return OPS.get(op)


def for_subsonic(method: str, params: dict[str, str]) -> Need:
    """What ``/rest/<method>`` needs; the loved albums are a collection."""
    if method in ("getAlbumList", "getAlbumList2") and params.get("type") == "starred":
        return COLLECTIONS
    return SUBSONIC.get(method)


def effective(chosen: Collection[str]) -> list[str]:
    """The chosen permissions in force, in wire order."""
    return [
        name
        for name in PERMISSIONS
        if name in chosen and all(r in chosen for r in REQUIRES.get(name, ()))
    ]


def refusal(chosen: Collection[str] | None, need: Need) -> str | None:
    """None when a device with these choices (None: never narrowed) may do
    what ``need`` names; else the permission its refusal names."""
    if chosen is None or need == NOTHING:
        return None
    if need is None:
        return ALL
    granted = effective(chosen)
    if any(name in granted for name in need):
        return None
    return need[0] if len(need) == 1 else ALL


def forbidden(permission: str) -> dict[str, str]:
    """The body of a 403 from ``/mornye/v1``."""
    return {
        "error": "forbidden",
        "permission": permission,
        "message": f"This device is not allowed {permission} here",
    }
