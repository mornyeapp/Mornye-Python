"""Offline-first Link collection sync (loved, wishlist, playlists, artists)."""

from __future__ import annotations

import json
import ipaddress
import threading
import time
from collections.abc import Mapping
from typing import Any

from .. import db, player_favorites, player_playlists, subsonic
from .model import TrackRef
from .link_sync import LinkSyncStore
from .model import CommandError

PAGE_EVENT = "collections.changed"
_KINDS = {"loved", "wishlist", "playlist", "playlistTrack", "favoriteArtist"}

# Set while a peer's change is written to the playlists: the change is
# journalled as it came, so no listener (every account's LinkCollections
# hears every playlist) may journal the whole playlist again in its name.
_projecting = threading.local()


def _web_cover(value: Any) -> bool:
    if not isinstance(value, str) or not value.startswith(("http://", "https://")):
        return False
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(value).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def _track_key(ref: TrackRef, fallback: str = "") -> str:
    song_id = ref.songId or ""
    if song_id:
        return song_id if song_id.startswith(("l:", "d:")) else f"l:{song_id}"
    return fallback


class LinkCollections:
    """The collection protocol backed by the shared per-database journal."""

    def __init__(self, owner, notify, catalog=lambda: None) -> None:
        self.owner = owner
        self.notify = notify
        self.catalog = catalog
        self.store = LinkSyncStore()
        # Peers' batches are applied one at a time: a phone that retries a
        # slow post must not start a second copy of the same work.
        self._apply_lock = threading.Lock()
        self._unlisten_favorites = player_favorites.add_change_listener(
            self._favorites_changed
        )
        self._unlisten_playlists = player_playlists.add_change_listener(
            self._playlists_changed
        )

    def close(self) -> None:
        self._unlisten_favorites()
        self._unlisten_playlists()

    def _ref_for_item(self, item: dict[str, Any]) -> TrackRef | None:
        catalog = self.catalog()
        return catalog.ref_for_item(item) if catalog is not None else None

    def _favorites_changed(
        self, changed_owner: str, paths: list[str], on: bool
    ) -> None:
        owner = str(self.owner() or "")
        if changed_owner != owner:
            return
        catalog = self.catalog()
        if catalog is None:
            return
        added = {
            row["path"]: row["added_at"]
            for row in player_favorites.list_favorites(owner)
        }
        touched = False
        for path in paths:
            song = catalog.song_for_path(path)
            if song is None:
                # A file moved away is no longer in the library, but the key
                # it was loved under follows from its path.
                key = "" if on else self._loved_key(owner, path)
            else:
                ref = catalog.ref_for_song(song)
                key = _track_key(ref)
            if not key:
                continue
            if on:
                self.store.record(
                    "loved",
                    key,
                    {
                        "track": ref.to_json(),
                        "addedMs": int(added.get(path, time.time()) * 1000),
                    },
                    owner=owner,
                )
            else:
                self.store.record("loved", key, None, deleted=True, owner=owner)
            touched = True
        if touched:
            self.notify(PAGE_EVENT, {"latest": self.store.latest()})

    def _loved_key(self, owner: str, path: str) -> str:
        """The journal's live ``loved`` key for `path`, "" if it has none."""
        key = f"l:{subsonic.song_id(path)}"
        row = (
            db.connection()
            .execute(
                "SELECT 1 FROM link_sync_changes WHERE owner=? AND kind='loved' "
                "AND key=? AND deleted=0",
                (owner, key),
            )
            .fetchone()
        )
        return key if row is not None else ""

    def _playlists_changed(
        self, changed_owner: str, ids: list[str], deleted: bool
    ) -> None:
        owner = str(self.owner() or "")
        if changed_owner != owner or getattr(_projecting, "on", False):
            return
        catalog = self.catalog()
        touched = False
        for playlist_id in ids:
            playlist = player_playlists.get_playlist(playlist_id, owner)
            if deleted or playlist is None:
                self.store.record(
                    "playlist", playlist_id, None, deleted=True, owner=owner
                )
                rows = (
                    db.connection()
                    .execute(
                        "SELECT key FROM link_sync_changes WHERE owner=? AND kind='playlistTrack' "
                        "AND scope=? AND deleted=0",
                        (owner, playlist_id),
                    )
                    .fetchall()
                )
                for row in rows:
                    self.store.record(
                        "playlistTrack",
                        row["key"],
                        None,
                        scope=playlist_id,
                        deleted=True,
                        owner=owner,
                    )
                touched = True
                continue
            updated_ms = player_playlists.updated_ms(playlist)
            payload: dict[str, Any] = {
                "name": playlist["name"],
                "createdMs": int(playlist["created_at"] * 1000),
                "updatedMs": updated_ms,
            }
            if _web_cover(playlist.get("cover")):
                payload["coverUrl"] = playlist["cover"]
            self.store.record(
                "playlist",
                playlist_id,
                payload,
                updated_ms=updated_ms,
                owner=owner,
            )
            live: set[str] = set()
            for item in playlist["tracks"]:
                ref = catalog.ref_for_item(item) if catalog is not None else None
                if ref is None:
                    continue
                key = _track_key(ref, player_playlists.remote_key(item))
                live.add(key)
                self.store.record(
                    "playlistTrack",
                    key,
                    {"track": ref.to_json(), "addedMs": updated_ms},
                    scope=playlist_id,
                    updated_ms=updated_ms,
                    owner=owner,
                )
            old = (
                db.connection()
                .execute(
                    "SELECT key FROM link_sync_changes WHERE owner=? AND kind='playlistTrack' "
                    "AND scope=? AND deleted=0",
                    (owner, playlist_id),
                )
                .fetchall()
            )
            for row in old:
                if row["key"] not in live:
                    self.store.record(
                        "playlistTrack",
                        row["key"],
                        None,
                        scope=playlist_id,
                        deleted=True,
                        owner=owner,
                    )
            touched = True
        if touched:
            self.notify(PAGE_EVENT, {"latest": self.store.latest()})

    def op(self, method: str, args: dict[str, Any], device: str) -> dict[str, Any]:
        owner = str(self.owner() or "")
        if method == "GET":
            return self._get(args, device, owner)
        if method == "POST":
            return self._post(args, device, owner)
        raise CommandError("invalid", f"{method} is not allowed for collections")

    def _get(self, args: dict[str, Any], device: str, owner: str) -> dict[str, Any]:
        since = _int_arg(args.get("since"), 0)
        limit = _int_arg(args.get("limit"), 500)
        if since < 0 or limit < 1:
            raise CommandError("invalid", "since and limit must be positive integers")
        request_device = args.get("device", device)
        if not isinstance(request_device, str):
            raise CommandError("invalid", "device must be text")
        self._seed_local(owner)
        return self.store.page(since, request_device, limit, owner=owner)

    def _seed_local(self, owner: str) -> None:
        catalog = self.catalog()
        if catalog is None:
            return
        favorites = player_favorites.list_favorites(owner)
        missing_favorites = []
        for favorite in favorites:
            song = catalog.song_for_path(favorite["path"])
            if song is None:
                continue
            ref = catalog.ref_for_song(song)
            key = _track_key(ref)
            if not key:
                continue
            present = (
                db.connection()
                .execute(
                    "SELECT 1 FROM link_sync_changes WHERE owner=? AND kind='loved' AND key=?",
                    (owner, key),
                )
                .fetchone()
            )
            if present is None:
                missing_favorites.append(favorite["path"])
        if missing_favorites:
            self._favorites_changed(owner, missing_favorites, True)

        missing_playlists = []
        for playlist in player_playlists.list_playlists(owner):
            present = (
                db.connection()
                .execute(
                    "SELECT 1 FROM link_sync_changes WHERE owner=? AND kind='playlist' AND key=?",
                    (owner, playlist["id"]),
                )
                .fetchone()
            )
            if present is None:
                missing_playlists.append(playlist["id"])
        if missing_playlists:
            self._playlists_changed(owner, missing_playlists, False)

    def _post(self, args: dict[str, Any], device: str, owner: str) -> dict[str, Any]:
        request_device = args.get("device", device)
        changes = args.get("changes")
        if not isinstance(request_device, str) or not request_device.strip():
            raise CommandError("invalid", "device must be text")
        if not isinstance(changes, list) or len(changes) > 2000:
            raise CommandError(
                "invalid", "changes must be an array of at most 2000 items"
            )

        normalized: list[dict[str, Any]] = []
        for raw in changes:
            if not isinstance(raw, Mapping):
                continue
            change = dict(raw)
            if change.get("kind") not in _KINDS:
                continue
            # Older clients omit origin; the authenticated device is the author.
            if (
                not isinstance(change.get("origin"), str)
                or not change["origin"].strip()
            ):
                change["origin"] = request_device
            if change.get("kind") == "playlist" and isinstance(
                change.get("data"), dict
            ):
                change["data"] = dict(change["data"])
                if not _web_cover(change["data"].get("coverUrl")):
                    change["data"].pop("coverUrl", None)
            normalized.append(change)

        with self._apply_lock:
            before = self.store.latest()
            pending: dict[str, list[dict[str, Any]]] = {}
            try:
                self.store.apply(
                    normalized,
                    lambda change: self._project(change, owner, pending),
                    owner=owner,
                    finish=lambda: self._flush_playlist_tracks(pending, owner),
                )
            except (ValueError, TypeError) as exc:
                raise CommandError("invalid", "Invalid collection change") from exc
            latest = self.store.latest()
        if latest != before:
            self.notify(PAGE_EVENT, {"latest": latest})
        return {"device": self.store.identity(), "latest": latest}

    def _project(
        self,
        change: dict[str, Any],
        owner: str,
        pending: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        """Keep portable track/artist values for items absent from this library.

        Playlist tracks are gathered in ``pending`` and written once per
        playlist by _flush_playlist_tracks: a phone sends a long playlist
        one track per change, and rewriting the list for each would make
        the batch quadratic. Without ``pending`` they are written at once.
        """
        kind, key, data = change["kind"], change["key"], change.get("data") or "{}"
        if isinstance(data, str):
            data = json.loads(data)
        if kind == "playlist":
            if pending is not None and key in pending:
                # Tracks sent before their playlist's own change land first.
                self._flush_playlist_tracks({key: pending.pop(key)}, owner)
            self._project_playlist(key, data, owner, change["deleted"])
            return
        if kind == "playlistTrack":
            item = {"key": key, "data": data, "deleted": change["deleted"]}
            if pending is None:
                self._flush_playlist_tracks({change["scope"]: [item]}, owner)
            else:
                pending.setdefault(change["scope"], []).append(item)
            return
        if kind == "loved":
            data = change.get("data")
            if isinstance(data, str):
                data = json.loads(data)
            raw_ref = data.get("track") if isinstance(data, dict) else None
            if raw_ref is None and change["deleted"]:
                row = (
                    db.connection()
                    .execute(
                        "SELECT track_json FROM link_remote_loved_tracks WHERE owner=? AND track_key=?",
                        (owner, key),
                    )
                    .fetchone()
                )
                if row is not None:
                    prior = json.loads(row[0])
                    raw_ref = prior.get("track", prior)
            ref = TrackRef.from_json(raw_ref)
            catalog = self.catalog()
            song = catalog.song_for_ref(ref) if catalog is not None and ref else None
            if song is not None:
                player_favorites.set_favorite(owner, [song.path], not change["deleted"])
        if kind not in {"loved", "wishlist", "favoriteArtist"}:
            return
        table, key_column, value_column = {
            "loved": ("link_remote_loved_tracks", "track_key", "track_json"),
            "wishlist": ("link_wishlist_tracks", "track_key", "track_json"),
            "favoriteArtist": ("link_favorite_artists", "artist_key", "artist_json"),
        }[kind]
        conn = db.connection()
        if change["deleted"]:
            conn.execute(
                f"DELETE FROM {table} WHERE owner=? AND {key_column}=?", (owner, key)
            )
            return
        if not isinstance(data, dict):
            return
        item = data.get("track" if kind != "favoriteArtist" else "artist", data)
        if not isinstance(item, dict):
            return
        conn.execute(
            f"INSERT INTO {table}(owner, {key_column}, {value_column}, added_at) "
            "VALUES(?, ?, ?, ?) ON CONFLICT(owner, "
            f"{key_column}) DO UPDATE SET {value_column}=excluded.{value_column}, "
            "added_at=excluded.added_at",
            (
                owner,
                key,
                json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                float(data.get("addedMs", time.time() * 1000)) / 1000,
            ),
        )

    def _project_playlist(
        self, playlist_id: str, data: dict[str, Any], owner: str, deleted: bool
    ) -> None:
        current = player_playlists.get_playlist(playlist_id, owner)
        if deleted:
            if current is not None:
                player_playlists.delete_playlist(playlist_id, owner)
            return
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            return
        cover = data.get("coverUrl", "")
        if not _web_cover(cover):
            cover = ""
        if current is None:
            player_playlists.create_playlist(
                name,
                owner=owner,
                cover=cover,
                playlist_id=playlist_id,
            )
        else:
            player_playlists.update_playlist(
                playlist_id,
                owner,
                name=name,
                description=current["description"],
                cover=cover,
            )

    def _flush_playlist_tracks(
        self, pending: dict[str, list[dict[str, Any]]], owner: str
    ) -> None:
        """Write gathered peer track changes, one list rewrite per playlist."""
        catalog = self.catalog()
        for playlist_id, changes in pending.items():
            playlist = player_playlists.get_playlist(playlist_id, owner)
            if playlist is None or not changes:
                continue
            tracks = [
                (self._item_key(catalog, item), item) for item in playlist["tracks"]
            ]
            for change in changes:
                key = change["key"]
                item = None
                if not change["deleted"]:
                    item = self._item_for_ref(catalog, key, change["data"])
                    if item is None:
                        continue  # no usable track: leave the list as it is
                tracks = [entry for entry in tracks if entry[0] != key]
                if item is not None:
                    tracks.append((key, item))
            _projecting.on = True
            try:
                player_playlists.set_tracks(
                    playlist_id, owner, [item for _, item in tracks]
                )
            finally:
                _projecting.on = False
        pending.clear()

    @staticmethod
    def _item_key(catalog: Any, item: dict[str, Any]) -> str:
        ref = catalog.ref_for_item(item) if catalog is not None else None
        return (
            _track_key(ref, player_playlists.remote_key(item))
            if ref
            else player_playlists.remote_key(item)
        )

    @staticmethod
    def _item_for_ref(catalog: Any, key: str, data: Any) -> dict[str, Any] | None:
        """The playlist entry for a peer's track: the local file when the
        library has it, a remote entry otherwise."""
        raw_ref = data.get("track") if isinstance(data, dict) else None
        ref = TrackRef.from_json(raw_ref)
        if ref is None:
            return None
        song = catalog.song_for_ref(ref) if catalog is not None else None
        if song is not None:
            return {
                "path": song.path,
                "title": song.title,
                "artist": song.artist,
                "album": song.album,
                "isrc": song.isrc or "",
            }
        return {
            "path": f"{player_playlists.REMOTE_PREFIX}{key}",
            "title": ref.title,
            "artist": ref.artist,
            "album": ref.album or "",
            "isrc": ref.isrc or "",
        }


def _int_arg(value: Any, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise CommandError("invalid", "Expected an integer")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise CommandError("invalid", "Expected an integer") from None
    if isinstance(value, float) and value != result:
        raise CommandError("invalid", "Expected an integer")
    return result


__all__ = ["LinkCollections", "PAGE_EVENT"]
