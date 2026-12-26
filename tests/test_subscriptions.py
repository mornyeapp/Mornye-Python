"""Tests for core/subscriptions.py — following an artist, offline."""

from __future__ import annotations

import asyncio

import pytest

from mornye.core import subscriptions as subs
from mornye.core.subscriptions import Release, SubscriptionError

ARTIST_URL = "https://open.spotify.com/artist/0000000000000000000000"


class FakeWebClient:
    """Stands in for SpotifyWebClient.get_artist_discography."""

    def __init__(self, items: list[dict]) -> None:
        self._items = items
        self.calls = 0

    def get_artist_discography(self, artist_id: str) -> list[dict]:
        self.calls += 1
        return self._items


class FakeMetadataClient:
    def __init__(self, items: list[dict], name: str = "Test Artist") -> None:
        self.web_client = FakeWebClient(items)
        self._name = name

    async def get_artist_profile_async(self, artist_id: str) -> dict:
        return {"profile": {"name": self._name}}


def _release_item(release_id: str, name: str, rtype: str = "ALBUM", year: int = 2026):
    """Shaped like one item of Spotify's discography GraphQL response."""
    return {
        "releases": {
            "items": [
                {
                    "id": release_id,
                    "name": name,
                    "type": rtype,
                    "date": {"year": year},
                }
            ]
        }
    }


# ── Store ─────────────────────────────────────────────────────────────────


def test_add_is_idempotent_on_url():
    first = subs.add(ARTIST_URL, name="A", output_dir="/music")
    second = subs.add(ARTIST_URL, name="A renamed")

    assert first.id == second.id
    assert len(subs.list_all()) == 1
    # An update must not blank fields the second call didn't mention.
    assert second.output_dir == "/music"
    assert second.name == "A renamed"


def test_add_rejects_unknown_release_groups():
    with pytest.raises(SubscriptionError):
        subs.add(ARTIST_URL, include_groups="album,bootlegs")


def test_include_groups_all_expands():
    sub = subs.add(ARTIST_URL, include_groups="all")
    assert set(sub.groups) == set(subs.RELEASE_GROUPS)


def test_remove_takes_the_seen_set_with_it():
    sub = subs.add(ARTIST_URL)
    subs.mark_seen(sub.id, [Release(id="r1"), Release(id="r2")])
    assert subs.count_seen(sub.id) == 2

    assert subs.remove(sub.id) is True
    assert subs.count_seen(sub.id) == 0
    assert subs.get(sub.id) is None


def test_seen_set_is_a_set():
    sub = subs.add(ARTIST_URL)
    subs.mark_seen(sub.id, [Release(id="r1")])
    subs.mark_seen(sub.id, [Release(id="r1"), Release(id="r2")])
    assert subs.seen_ids(sub.id) == {"r1", "r2"}


def test_enabled_only_filters_the_listing():
    sub = subs.add(ARTIST_URL)
    subs.set_enabled(sub.id, False)
    assert subs.list_all() != []
    assert subs.list_all(enabled_only=True) == []


# ── Checking ──────────────────────────────────────────────────────────────


def test_first_check_watermarks_instead_of_backfilling():
    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient(
        [_release_item("a1", "First"), _release_item("a2", "Second")]
    )

    result = asyncio.run(subs.check_async(sub, client=client))

    assert result.watermarked is True
    assert result.new == []
    assert result.total == 2
    assert subs.seen_ids(sub.id) == {"a1", "a2"}
    assert result.artist_name == "Test Artist"


def test_first_check_with_backfill_returns_everything():
    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient([_release_item("a1", "First")])

    result = asyncio.run(subs.check_async(sub, backfill=True, client=client))

    assert result.watermarked is False
    assert [r.id for r in result.new] == ["a1"]


def test_second_check_returns_only_what_appeared_since():
    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient([_release_item("a1", "First")])
    asyncio.run(subs.check_async(sub, client=client))

    client.web_client._items.append(_release_item("a2", "Brand New", "SINGLE", 2027))
    result = asyncio.run(subs.check_async(sub, client=client))

    assert [r.id for r in result.new] == ["a2"]
    assert result.new[0].title == "Brand New"
    assert result.new[0].type == "single"
    assert result.new[0].year == "2027"
    assert result.new[0].url.endswith("/album/a2")

    # And once seen, it is not offered again.
    assert asyncio.run(subs.check_async(sub, client=client)).new == []


def test_include_groups_filters_release_types():
    sub = subs.add(ARTIST_URL, include_groups="album")
    client = FakeMetadataClient(
        [
            _release_item("a1", "An album", "ALBUM"),
            _release_item("s1", "A single", "SINGLE"),
        ]
    )

    asyncio.run(subs.check_async(sub, backfill=True, client=client))
    assert subs.seen_ids(sub.id) == {"a1"}


def test_reset_makes_the_back_catalogue_new_again():
    """Issue #253: a reset must make the next ordinary check — the GUI's
    "Check & download", or the scheduler, neither of which passes backfill —
    report the whole catalogue, not quietly mark it seen again."""
    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient([_release_item("a1", "First")])
    asyncio.run(subs.check_async(sub, client=client))

    subs.forget_seen(sub.id)
    result = asyncio.run(subs.check_async(subs.get(sub.id), client=client))
    assert result.watermarked is False
    assert [r.id for r in result.new] == ["a1"]

    # Reported once: the check after that is back to "only what is new".
    again = asyncio.run(subs.check_async(subs.get(sub.id), client=client))
    assert again.new == []


def test_reset_right_after_following_downloads_the_back_catalogue():
    """The GUI's "Follow all" with "Reset seen history": follow, reset, and
    the very first check hands over everything (issue #253)."""
    sub = subs.add(ARTIST_URL, include_groups="all")
    subs.forget_seen(sub.id)
    client = FakeMetadataClient(
        [_release_item("a1", "Album"), _release_item("s1", "Single", "SINGLE")]
    )

    result = asyncio.run(subs.check_async(subs.get(sub.id), client=client))
    assert result.watermarked is False
    assert sorted(r.id for r in result.new) == ["a1", "s1"]


def test_a_reset_subscription_is_downloaded_by_the_gui_check(monkeypatch):
    """End to end through the mixin: Reset, then "Check & download" queues
    every release instead of marking it seen (issue #253)."""
    from mornye.api_mixins.subscriptions import SubscriptionsMixin

    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient([_release_item("a1", "First")])
    asyncio.run(subs.check_async(sub, client=client))  # the baseline

    real_check_all = subs.check_all_async

    async def check_all(**kwargs):
        return await real_check_all(client=client, **kwargs)

    monkeypatch.setattr(subs, "check_all_async", check_all)

    class _Api(SubscriptionsMixin):
        download_dir = "/tmp"
        owner = ""

        def __init__(self):
            self.pushed, self.queued = [], []

        def log(self, *_args, **_kwargs):
            pass

        def _push(self, event, payload):
            self.pushed.append((event, payload))

        def _release_tracks(self, url):
            return [url]

        def _queue_subscription_tracks(self, tracks, source_url, config, *, whole):
            self.queued.append(source_url)

    api = _Api()
    assert api.reset_subscription(sub.id) == {"ok": True}
    api._check_subscriptions_thread(True, None)

    assert api.queued == ["https://open.spotify.com/album/a1"]
    assert api.pushed[-1][1]["new"] == 1


def test_check_records_the_error_and_does_not_raise():
    # An artist subscription pointing at an album: there is no discography.
    sub = subs.add("https://open.spotify.com/album/123", kind="artist")
    result = asyncio.run(subs.check_async(sub, client=FakeMetadataClient([])))

    assert result.error
    assert "album" in result.error
    assert subs.get(sub.id).last_error


def test_a_failing_release_does_not_stop_the_rest() -> None:
    sub = subs.add(ARTIST_URL, output_dir="/music")
    result = subs.CheckResult(
        subscription=sub,
        new=[Release(id="ok1"), Release(id="bad"), Release(id="ok2")],
    )
    fetched: list[str] = []

    async def download(url: str, output_dir: str) -> None:
        if "bad" in url:
            raise RuntimeError("provider exploded")
        fetched.append(url)

    dispatched = asyncio.run(subs.sync_async([result], download))

    assert dispatched == 2
    assert len(fetched) == 2


def test_discography_listing_is_not_fetched_per_album():
    """The check must stay cheap — one discography call, no album fan-out."""
    sub = subs.add(ARTIST_URL)
    client = FakeMetadataClient([_release_item(f"a{i}", f"R{i}") for i in range(50)])

    asyncio.run(subs.check_async(sub, client=client))

    assert client.web_client.calls == 1


# ── Playlists ─────────────────────────────────────────────────────────────

PLAYLIST_URL = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"


def _track(track_id: str, title: str = "Song"):
    from mornye.core.models import TrackMetadata

    return TrackMetadata(
        id=track_id,
        title=title,
        artists="Artist",
        album="Album",
        album_artist="Artist",
    )


class FakePlaylistClient:
    """Stands in for SpotifyMetadataClient.get_url on a playlist link."""

    def __init__(self, tracks: list, name: str = "My Playlist") -> None:
        self.tracks = tracks
        self.name = name

    def get_url(self, url: str):
        return self.name, list(self.tracks), "", {}


def test_the_kind_is_read_off_the_link():
    assert subs.add(PLAYLIST_URL).kind == "playlist"
    assert subs.add(ARTIST_URL).kind == "artist"


def test_a_link_that_is_neither_is_refused():
    with pytest.raises(SubscriptionError, match="album"):
        subs.add("https://open.spotify.com/album/1")


def test_playlist_first_check_watermarks():
    sub = subs.add(PLAYLIST_URL)
    client = FakePlaylistClient([_track("t1"), _track("t2")])

    result = asyncio.run(subs.check_async(sub, client=client))

    assert result.watermarked
    assert result.new == [] and result.new_tracks == []
    assert result.total == 2
    assert [track.id for track in result.playlist_tracks] == ["t1", "t2"]
    assert subs.get(sub.id).name == "My Playlist"


def test_playlist_check_returns_only_the_added_tracks_with_metadata():
    sub = subs.add(PLAYLIST_URL)
    client = FakePlaylistClient([_track("t1")])
    asyncio.run(subs.check_async(sub, client=client))

    # Added once, listed twice: still one new track.
    client.tracks = [_track("t1"), _track("t2", "New one"), _track("t2", "New one")]
    result = asyncio.run(subs.check_async(sub, client=client))

    assert [r.id for r in result.new] == ["t2"]
    assert [t.id for t in result.new_tracks] == ["t2"]
    # The full listing keeps the repeat: the playlist's M3U is written from it.
    assert [t.id for t in result.playlist_tracks] == ["t1", "t2", "t2"]
    assert result.new[0].url == "https://open.spotify.com/track/t2"
    assert result.new[0].title == "New one — Artist"
    assert result.to_dict()["kind"] == "playlist"


# ── Schedules ─────────────────────────────────────────────────────────────


def test_an_interval_under_the_minimum_is_refused():
    with pytest.raises(SubscriptionError, match=str(subs.MIN_INTERVAL_MINUTES)):
        subs.add(PLAYLIST_URL, interval_minutes=5)


def test_re_adding_keeps_the_schedule_and_settings_unless_given():
    subs.add(PLAYLIST_URL, interval_minutes=60, download_config={"quality": "LOSSLESS"})

    again = subs.add(PLAYLIST_URL)

    assert again.interval_minutes == 60
    assert again.download_config == {"quality": "LOSSLESS"}


def test_due_lists_scheduled_subscriptions_whose_interval_ran_out():
    import time

    scheduled = subs.add(PLAYLIST_URL, interval_minutes=30)
    subs.add(ARTIST_URL)  # manual: never due

    assert [s.id for s in subs.due()] == [scheduled.id]  # never checked

    subs.record_check(scheduled.id)
    now = time.time()
    assert subs.due(now) == []
    assert [s.id for s in subs.due(now + 30 * 60 + 1)] == [scheduled.id]

    subs.set_enabled(scheduled.id, False)
    assert subs.due(now + 3600) == []


def test_set_schedule_saves_the_settings_and_zero_keeps_them():
    sub = subs.add(PLAYLIST_URL)

    assert subs.set_schedule(sub.id, 60, {"quality": "HI_RES_LOSSLESS"})
    stored = subs.get(sub.id)
    assert stored.interval_minutes == 60
    assert stored.download_config == {"quality": "HI_RES_LOSSLESS"}
    assert stored.to_dict()["next_check_at"] is not None

    subs.set_schedule(sub.id, 0)
    stored = subs.get(sub.id)
    assert stored.interval_minutes == 0
    assert stored.next_check_at is None
    assert stored.download_config == {"quality": "HI_RES_LOSSLESS"}


def test_saved_settings_are_updated_per_owner():
    mine = subs.add(PLAYLIST_URL, owner="me")
    theirs = subs.add(PLAYLIST_URL, owner="them")

    subs.update_download_config("me", {"quality": "HI_RES"})

    assert subs.get(mine.id).download_config == {"quality": "HI_RES"}
    assert subs.get(theirs.id).download_config == {}


def test_an_empty_first_check_still_counts_as_the_baseline():
    """A playlist with nothing in it yet is checked, not "never checked".

    The baseline used to be inferred from the seen-set, which an empty
    listing leaves empty — so the next check looked like a first one and
    watermarked away the first track added.
    """
    sub = subs.add(PLAYLIST_URL)
    client = FakePlaylistClient([])

    first = asyncio.run(subs.check_async(sub, client=client))
    assert first.watermarked and first.total == 0
    assert subs.is_baselined(sub.id) is True

    client.tracks = [_track("t1", "The first one")]
    second = asyncio.run(subs.check_async(subs.get(sub.id), client=client))

    assert second.watermarked is False
    assert [r.id for r in second.new] == ["t1"]
    assert [t.id for t in second.new_tracks] == ["t1"]


def test_a_failed_check_is_not_a_baseline():
    sub = subs.add(PLAYLIST_URL)

    class Failing:
        def get_url(self, url):
            raise RuntimeError("Spotify unreachable")

    failed = asyncio.run(subs.check_async(sub, client=Failing()))
    assert failed.error
    assert subs.get(sub.id).last_checked_at  # stamped even so
    assert subs.is_baselined(sub.id) is False

    # The first listing that does come back is the baseline.
    result = asyncio.run(
        subs.check_async(subs.get(sub.id), client=FakePlaylistClient([_track("t1")]))
    )
    assert result.watermarked is True
    assert subs.is_baselined(sub.id) is True


# ── What a followed row looks like ───────────────────────────────────────


class _ProfileClient:
    async def get_artist_profile_async(self, artist_id):
        return {
            "profile": {"name": "Mariah Carey"},
            "stats": {"followers": 9_000_000, "listeners": 41_234_567},
            "avatar": "https://i.scdn.co/image/avatar",
        }

    async def get_url_async(self, url):
        info = {"owner": "Spotify", "track_count": 50, "cover_url": "https://c/cov"}
        return "Top 50 - Global", [object()] * 50, "https://c/cov", info


@pytest.mark.uses_subscription_lookup
def test_an_artist_is_described_by_its_photo_and_listeners():
    from mornye.core.subscriptions import describe_async

    out = asyncio.run(
        describe_async(
            "https://open.spotify.com/artist/4iHNK0tOyZPYnBU7nGAgpQ",
            client=_ProfileClient(),
        )
    )
    assert out == {
        "name": "Mariah Carey",
        "image_url": "https://i.scdn.co/image/avatar",
        "subtitle": "41.2M monthly listeners",
    }


@pytest.mark.uses_subscription_lookup
def test_a_playlist_is_described_by_its_cover_owner_and_size():
    from mornye.core.subscriptions import describe_async

    out = asyncio.run(
        describe_async(
            "https://open.spotify.com/playlist/37i9dQZEVXbMDoHDwVN2tF",
            client=_ProfileClient(),
        )
    )
    assert out == {
        "name": "Top 50 - Global",
        "image_url": "https://c/cov",
        "subtitle": "by Spotify · 50 tracks",
    }


def test_details_never_erase_what_is_known():
    from mornye.core import subscriptions as subs

    sub = subs.add(
        "https://open.spotify.com/artist/4iHNK0tOyZPYnBU7nGAgpQ", name="Known"
    )
    subs.set_details(sub.id, image_url="https://img", subtitle="1M monthly listeners")
    after = subs.set_details(sub.id, name="", image_url="", subtitle="")
    assert after is not None
    assert (after.name, after.image_url, after.subtitle) == (
        "Known",
        "https://img",
        "1M monthly listeners",
    )
    assert after.to_dict()["image_url"] == "https://img"


def test_following_stores_the_details_it_reads(monkeypatch):
    from mornye.app import MornyeAPI
    from mornye.core import subscriptions as subs

    async def fake(url, *, client=None):
        return {
            "name": "Hot Hits Hindi",
            "image_url": "https://c",
            "subtitle": "40 tracks",
        }

    monkeypatch.setattr(subs, "describe_async", fake)
    res = MornyeAPI().add_subscription(
        "https://open.spotify.com/playlist/37i9dQZF1DX0XUfTFmNBRM"
    )
    assert res["ok"] is True
    assert res["subscription"]["image_url"] == "https://c"
    assert res["subscription"]["subtitle"] == "40 tracks"
    assert res["subscription"]["name"] == "Hot Hits Hindi"
