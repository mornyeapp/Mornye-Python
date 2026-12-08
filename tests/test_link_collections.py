from __future__ import annotations

from mornye.core.connect.link_collections import LinkCollections
from mornye.core.connect.link_sync import LinkSyncStore


def test_collections_exchange_pages_and_preserves_remote_items():
    events: list[tuple[str, dict]] = []
    api = LinkCollections(
        lambda: "alice", lambda event, data: events.append((event, data))
    )
    response = api.op(
        "POST",
        {
            "device": "phone-a",
            "changes": [
                {
                    "kind": "wishlist",
                    "key": "l:track-1",
                    "updatedMs": 100,
                    "origin": "phone-a",
                    "data": {"track": {"title": "Song"}, "addedMs": 90},
                }
            ],
        },
        "phone-a",
    )
    assert response["latest"] == 1
    assert events == [("collections.changed", {"latest": 1})]

    page = api.op("GET", {"since": "0", "device": "phone-b"}, "phone-b")
    assert page["changes"][0]["key"] == "l:track-1"
    assert page["changes"][0]["kind"] == "wishlist"
    assert page["changes"][0]["data"]["track"]["title"] == "Song"


def test_collection_state_is_scoped_to_account():
    store = LinkSyncStore()
    store.record("loved", "l:same", {"track": {"title": "Alice"}}, owner="alice")
    store.record("loved", "l:same", {"track": {"title": "Bob"}}, owner="bob")

    alice = store.page(owner="alice", device="phone")
    bob = store.page(owner="bob", device="phone")
    assert alice["changes"][0]["data"]["track"]["title"] == "Alice"
    assert bob["changes"][0]["data"]["track"]["title"] == "Bob"


def test_collections_ignore_losing_conflict_and_keep_tombstone():
    api = LinkCollections(lambda: "", lambda *_: None)
    api.op(
        "POST",
        {
            "device": "phone",
            "changes": [
                {
                    "kind": "loved",
                    "key": "l:1",
                    "updatedMs": 20,
                    "origin": "z",
                    "data": {"track": {"title": "new"}},
                },
                {
                    "kind": "loved",
                    "key": "l:1",
                    "updatedMs": 10,
                    "origin": "a",
                    "data": {"track": {"title": "old"}},
                },
                {
                    "kind": "loved",
                    "key": "l:1",
                    "updatedMs": 30,
                    "origin": "z",
                    "deleted": True,
                },
            ],
        },
        "phone",
    )
    page = api.op("GET", {"device": "peer"}, "peer")
    assert len(page["changes"]) == 1
    assert page["changes"][0]["deleted"] is True
    assert page["changes"][0]["updatedMs"] == 30


def test_playlist_cover_urls_are_limited_to_external_web_urls():
    api = LinkCollections(lambda: "", lambda *_: None)
    api.op(
        "POST",
        {
            "device": "phone",
            "changes": [
                {
                    "kind": "playlist",
                    "key": "playlist-1",
                    "updatedMs": 5,
                    "origin": "phone",
                    "data": {"name": "Mix", "coverUrl": "file:///private/cover.jpg"},
                }
            ],
        },
        "phone",
    )
    page = api.op("GET", {"device": "peer"}, "peer")
    assert "coverUrl" not in page["changes"][0]["data"]


def _track_change(key: str, title: str, updated: int, *, deleted: bool = False):
    change = {
        "kind": "playlistTrack",
        "key": key,
        "playlistId": "pl-1",
        "updatedMs": updated,
        "origin": "mac",
    }
    if deleted:
        change["deleted"] = True
    else:
        # The key a playlist entry without a local file is known by.
        isrc = key.rsplit(":", 1)[-1]
        change["data"] = {"track": {"title": title, "artist": "A", "isrc": isrc}}
    return change


def _post(api: LinkCollections, changes: list[dict]) -> dict:
    return api.op("POST", {"device": "mac", "changes": changes}, "mac")


def test_a_long_playlist_batch_writes_the_list_once_and_journals_each_change(
    monkeypatch,
):
    from mornye.core import player_playlists

    api = LinkCollections(lambda: "", lambda *_: None)
    _post(
        api,
        [
            {
                "kind": "playlist",
                "key": "pl-1",
                "updatedMs": 1,
                "origin": "mac",
                "data": {"name": "Mix"},
            }
        ],
    )
    before = api.store.latest()
    writes: list[int] = []
    real = player_playlists.set_tracks
    monkeypatch.setattr(
        player_playlists,
        "set_tracks",
        lambda pid, owner, tracks, **kw: (
            writes.append(len(list(tracks := list(tracks)))),
            real(pid, owner, tracks, **kw),
        )[1],
    )

    _post(
        api,
        [
            _track_change(f"remote:isrc:USAA1{i:06d}", f"Song {i}", 10 + i)
            for i in range(50)
        ],
    )

    titles = [t["title"] for t in player_playlists.get_playlist("pl-1", "")["tracks"]]
    assert titles == [f"Song {i}" for i in range(50)]
    assert writes == [50]
    # One journal entry per peer change: the playlist is not journalled again.
    assert api.store.latest() - before == 50


def test_peer_track_deletes_and_empty_tracks_in_a_batch():
    from mornye.core import player_playlists

    api = LinkCollections(lambda: "", lambda *_: None)
    _post(
        api,
        [
            {
                "kind": "playlist",
                "key": "pl-1",
                "updatedMs": 1,
                "origin": "mac",
                "data": {"name": "Mix"},
            },
            _track_change("remote:isrc:USAA10000001", "One", 2),
            _track_change("remote:isrc:USAA10000002", "Two", 3),
        ],
    )
    unusable = _track_change("remote:isrc:USAA10000002", "", 6)
    unusable["data"] = {"track": {}}
    _post(
        api, [_track_change("remote:isrc:USAA10000001", "", 5, deleted=True), unusable]
    )

    titles = [t["title"] for t in player_playlists.get_playlist("pl-1", "")["tracks"]]
    assert titles == ["Two"]


def test_a_local_playlist_edit_is_still_journalled_after_a_peer_batch():
    from mornye.core import player_playlists

    api = LinkCollections(lambda: "", lambda *_: None)
    _post(
        api,
        [
            {
                "kind": "playlist",
                "key": "pl-1",
                "updatedMs": 1,
                "origin": "mac",
                "data": {"name": "Mix"},
            },
            _track_change("remote:isrc:USAA10000001", "One", 2),
        ],
    )
    before = api.store.latest()
    player_playlists.update_playlist(
        "pl-1", "", name="Renamed", description="", cover=""
    )
    page = api.op("GET", {"since": before, "device": "phone"}, "phone")
    kinds = {c["kind"] for c in page["changes"]}
    assert "playlist" in kinds
