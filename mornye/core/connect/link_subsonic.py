"""Subsonic collection operations forwarded by Link, on the Player store."""

from __future__ import annotations

from typing import Any

from .. import player_favorites, player_playlists, subsonic
from .model import CommandError, TrackRef


class LinkSubsonic:
    """The Link wire adapter for Subsonic stars and playlists.

    `/rest` and Link both write player favorites and player playlists. The
    existing collection listeners publish those writes to the Link journal.
    """

    def __init__(self, owner, catalog, collections, playlist_view):
        self.owner = owner
        self.catalog = catalog
        self.collections = collections
        self.playlist_view = playlist_view

    def op(self, op: str, args: dict[str, Any], device: str) -> dict[str, Any]:
        method = op.removeprefix("subsonic/")
        if method in {"star", "unstar"}:
            return self._star(method, args)
        if method in {"getStarred", "getStarred2"}:
            return self._starred()
        if method == "getPlaylists":
            return {
                "playlists": [
                    self._playlist(p)
                    for p in player_playlists.list_playlists(str(self.owner() or ""))
                ]
            }
        if method == "getPlaylist":
            playlist = self._require_playlist(args.get("id"))
            return {"playlist": self._playlist(playlist, full=True)}
        if method == "createPlaylist":
            return self._create(args)
        if method == "updatePlaylist":
            return self._update(args)
        if method == "deletePlaylist":
            return self._delete(args)
        raise CommandError("not_found", f"No such op: {op}")

    def _catalog(self):
        catalog = self.catalog()
        if catalog is None:
            raise CommandError("unavailable", "The library is not ready")
        return catalog

    def _song(self, raw: Any):
        if not isinstance(raw, dict):
            return None
        catalog = self._catalog()
        song_id = raw.get("id")
        if isinstance(song_id, str):
            song = catalog.index.songs.get(
                song_id.removeprefix("l:").removeprefix("d:")
            )
            if song is not None:
                return song
        ref = TrackRef(
            title=str(raw.get("title") or ""),
            artist=str(raw.get("artist") or ""),
            album=str(raw.get("album") or "") or None,
            durationMs=(
                raw.get("durationMs")
                if isinstance(raw.get("durationMs"), int)
                else None
            ),
            isrc=str(raw.get("isrc") or "") or None,
            matchKey=str(raw.get("matchKey") or "") or None,
            songId=str(song_id or "").removeprefix("l:").removeprefix("d:") or None,
            serverId=catalog.server_id or None,
        )
        return catalog.song_for_ref(ref)

    def _star(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        catalog = self._catalog()
        ids: list[str] = []
        paths: list[str] = []
        songs = args.get("songs", [])
        albums = args.get("albums", [])
        artists = args.get("artists", [])
        if not all(isinstance(value, list) for value in (songs, albums, artists)):
            raise CommandError("invalid", "songs, albums and artists must be arrays")
        for raw in songs:
            song = self._song(raw)
            if song is not None:
                paths.append(song.path)
        for group, items in (
            (catalog.index.albums, albums),
            (catalog.index.artists, artists),
        ):
            for raw in items:
                if (
                    isinstance(raw, dict)
                    and isinstance(raw.get("id"), str)
                    and raw["id"] in group
                ):
                    ids.append(raw["id"])
        if (songs or albums or artists) and not (ids or paths):
            raise CommandError("not_found", "Item not found")
        if not ids and not paths:
            raise CommandError("invalid", "At least one item is required")
        owner = str(self.owner() or "")
        if paths:
            player_favorites.set_favorite(owner, paths, method == "star")
        if ids:
            subsonic.set_starred(owner, ids, method == "star", owner)
        # Artists have a Link collection kind in addition to the shared
        # Subsonic store; keep the journal and push in step with the write.
        for raw in artists:
            if isinstance(raw, dict) and isinstance(raw.get("id"), str):
                key = raw["id"]
                self.collections.store.record(
                    "favoriteArtist",
                    key,
                    (
                        {"artist": raw.get("name", ""), "artistId": key}
                        if method == "star"
                        else None
                    ),
                    deleted=method == "unstar",
                    owner=str(self.owner() or ""),
                )
        if artists:
            self.collections.notify(
                "collections.changed", {"latest": self.collections.store.latest()}
            )
        return {}

    def _starred(self) -> dict[str, Any]:
        catalog = self._catalog()
        owner = str(self.owner() or "")
        ids = set(subsonic.starred(owner, owner))
        ids.update(
            song.id
            for favorite in player_favorites.list_favorites(owner)
            if (song := catalog.song_for_path(favorite["path"])) is not None
        )
        song_ids = [key for key in ids if key in catalog.index.songs]
        album_ids = [key for key in ids if key in catalog.index.albums]
        artist_ids = [key for key in ids if key in catalog.index.artists]
        return {"songIds": song_ids, "albumIds": album_ids, "artistIds": artist_ids}

    def _playlist(self, playlist: dict[str, Any], full: bool = False) -> dict[str, Any]:
        catalog = self._catalog()
        refs = []
        for track in playlist["tracks"]:
            song = catalog.song_for_path(track["path"])
            if song is not None:
                refs.append(song.id)
        result = {
            "id": playlist["id"],
            "name": playlist["name"],
            "comment": playlist["description"],
            "songIds": refs,
            "createdMs": int(playlist["created_at"] * 1000),
            "changedMs": int(playlist["updated_at"] * 1000),
        }
        if full:
            result["songIds"] = refs
        return result

    def _require_playlist(self, playlist_id: Any) -> dict[str, Any]:
        if not isinstance(playlist_id, str) or not playlist_id:
            raise CommandError("invalid", "id is required")
        playlist = player_playlists.get_playlist(playlist_id, str(self.owner() or ""))
        if playlist is None:
            raise CommandError("not_found", "Playlist not found")
        return playlist

    def _tracks(self, values: Any) -> list[dict[str, Any]]:
        if not isinstance(values, list):
            raise CommandError("invalid", "songs must be an array")
        tracks = []
        for raw in values:
            song = self._song(raw)
            if song is not None:
                tracks.append(
                    {
                        "path": song.path,
                        "title": song.title,
                        "artist": song.artist,
                        "album": song.album,
                        "duration_s": song.duration or 0,
                        "isrc": song.isrc or "",
                    }
                )
        return tracks

    def _create(self, args: dict[str, Any]) -> dict[str, Any]:
        owner = str(self.owner() or "")
        playlist_id = args.get("playlistId")
        if playlist_id:
            playlist = self._require_playlist(playlist_id)
            player_playlists.set_tracks(
                playlist_id, owner, self._tracks(args.get("songs", []))
            )
            player_playlists.update_playlist(
                playlist_id,
                owner,
                name=str(args.get("name") or playlist["name"]),
                description=str(args.get("comment") or playlist["description"]),
                cover=playlist["cover"],
            )
        else:
            name = args.get("name")
            if not isinstance(name, str) or not name:
                raise CommandError("invalid", "name is required")
            playlist = player_playlists.create_playlist(
                name,
                description=str(args.get("comment") or ""),
                tracks=self._tracks(args.get("songs", [])),
                owner=owner,
            )
        return {
            "playlist": self._playlist(
                player_playlists.get_playlist(playlist["id"], owner) or playlist,
                full=True,
            )
        }

    def _update(self, args: dict[str, Any]) -> dict[str, Any]:
        playlist = self._require_playlist(args.get("playlistId"))
        owner = str(self.owner() or "")
        removes = args.get("songIndexesToRemove", [])
        if not isinstance(removes, list):
            raise CommandError("invalid", "songIndexesToRemove must be an array")
        removed = {
            x
            for x in removes
            if isinstance(x, int) and not isinstance(x, bool) and x >= 0
        }
        tracks = [t for n, t in enumerate(playlist["tracks"]) if n not in removed]
        tracks.extend(self._tracks(args.get("songsToAdd", [])))
        player_playlists.set_tracks(playlist["id"], owner, tracks)
        player_playlists.update_playlist(
            playlist["id"],
            owner,
            name=str(args.get("name") or playlist["name"]),
            description=str(
                args.get("comment")
                if args.get("comment") is not None
                else playlist["description"]
            ),
            cover=playlist["cover"],
        )
        return {}

    def _delete(self, args: dict[str, Any]) -> dict[str, Any]:
        playlist = self._require_playlist(args.get("id"))
        player_playlists.delete_playlist(playlist["id"], str(self.owner() or ""))
        return {}


__all__ = ["LinkSubsonic"]
