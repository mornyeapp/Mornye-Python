from __future__ import annotations

import base64
import io

from PIL import Image

from mornye.core import listening
from mornye.core.connect.link_history import LinkHistory, LinkHistoryArtwork


def event(**overrides):
    return {
        "origin": "phone-a",
        "day": "2026-11-30",
        "trackKey": "phone-track-1",
        "title": "Song",
        "artist": "Artist",
        "album": "Record",
        "ms": 30_000,
        "plays": 1,
        **overrides,
    }


def test_history_seeds_existing_local_totals_and_tracks_growth():
    listening.record(
        "alice",
        {"title": "Song", "artist": "Artist", "ms": 12_000, "play": True},
        at=1796000000,
    )
    store = LinkHistory()
    identity = store.ensure("alice")
    seeded = store.page(device="phone", owner="alice")
    assert seeded["device"] == identity
    assert seeded["events"][0]["ms"] == 12_000
    assert seeded["events"][0]["plays"] == 1

    listening.record(
        "alice",
        {"title": "Song", "artist": "Artist", "ms": 5_000},
        at=1796000000,
    )
    changed = store.page(since=seeded["latest"], device="phone", owner="alice")
    assert len(changed["events"]) == 1
    assert changed["events"][0]["ms"] == 17_000


def test_history_applies_only_author_growth_and_maps_to_local_track():
    listening.record(
        "alice",
        {"title": "Song", "artist": "Artist", "ms": 10_000},
        at=1796000000,
    )
    store = LinkHistory()
    store.ensure("alice")

    assert store.apply([event()], owner="alice")["applied"] == 1
    assert store.apply([event()], owner="alice")["applied"] == 0
    assert store.apply([event(ms=45_000, plays=2)], owner="alice")["applied"] == 1

    rows = listening.rows("alice")
    assert len(rows) == 1
    assert rows[0]["milliseconds"] == 55_000
    assert rows[0]["plays"] == 2
    mapped = [
        row
        for row in store.page(device="other", owner="alice")["events"]
        if row["origin"] == "phone-a"
    ]
    assert mapped[0]["trackKey"] == "phone-track-1"
    assert mapped[0]["ms"] == 45_000


def test_history_is_account_scoped_and_ignores_loopback_artwork():
    store = LinkHistory()
    store.ensure("alice")
    store.ensure("bob")
    store.apply(
        [event(artwork="http://127.0.0.2/cover.jpg")],
        owner="alice",
    )
    assert store.page(device="peer", owner="alice")["events"][0].get("artwork") is None
    assert store.page(device="peer", owner="bob")["events"] == []


def test_history_cursor_resets_and_device_exclusion_is_stable():
    store = LinkHistory()
    store.apply([event()], owner="")
    assert store.page(device="phone")["events"]
    own = store.page(device="phone-a")
    assert own["events"] == []
    reset = store.page(since=99999, device="peer")
    assert reset["cursor"] == reset["latest"]
    assert reset["events"] == []


def test_history_artwork_sends_bounded_thumbnails_and_stores_them_locally(tmp_path):
    source = io.BytesIO()
    Image.new("RGB", (900, 600), "navy").save(source, format="PNG")
    image_path = tmp_path / "private-cover.png"
    image_path.write_bytes(source.getvalue())

    listening.record(
        "alice",
        {
            "title": "Song",
            "artist": "Artist",
            "album": "Record",
            "ms": 30_000,
            "artwork": str(image_path),
        },
        at=1796000000,
    )
    store = LinkHistory()
    store.ensure("alice")
    artwork = LinkHistoryArtwork(lambda: tmp_path / "received-covers")
    wanted = {
        "key": "song|artist",
        "title": "Song",
        "artist": "Artist",
        "album": "Record",
    }
    exported = artwork.op("POST", {"want": [wanted]}, owner="alice")["covers"][0]
    assert exported["track"] == wanted
    assert "data" in exported
    assert len(base64.b64decode(exported["data"])) <= artwork.MAX_COVER_BYTES

    store.apply([event()], owner="bob")
    result = artwork.op("POST", {"covers": [exported]}, owner="bob")
    assert result["applied"] == 1
    row = listening.rows("bob")[0]
    assert row["artwork"].startswith(str(tmp_path / "received-covers"))
    assert "private-cover.png" not in row["artwork"]


def test_history_artwork_inventory_never_returns_local_paths(tmp_path):
    local = tmp_path / "cover.jpg"
    Image.new("RGB", (20, 20), "red").save(local, format="JPEG")
    listening.record(
        "alice",
        {"title": "Song", "artist": "Artist", "ms": 1000, "artwork": str(local)},
        at=1796000000,
    )
    result = LinkHistoryArtwork(lambda: tmp_path).op("GET", {}, owner="alice")
    assert result["tracks"] == []
    assert result["available"]
    assert str(local) not in repr(result)
