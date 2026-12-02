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
