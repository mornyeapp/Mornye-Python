"""`core/extension_metadata.py` — Melon, Bugs and Genie links and searches.

These catalogues are only reachable through extensions written for the
mobile app. What is worth pinning is the routing around them: a link finds
the extension by the site its manifest may reach, the extension's answer
becomes TrackMetadata with links that resolve back to the same site, and the
ISRC is borrowed from Spotify without letting a script mismatch between
"아이유" and "IU" throw a correct match away — or a wrong one in.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mornye.core.errors import MornyeError
from mornye.core.extension_metadata import (
    SITES,
    ExtensionMetadataClient,
    attach_isrcs,
    metadata_sources,
    parse_catalogue_url,
    site_for_extension,
    to_track,
)
from mornye.core.models import TrackMetadata

MELON = next(s for s in SITES if s.key == "melon")


def _ext(name, hosts, types=("metadata_provider",), display="Melon Music"):
    return SimpleNamespace(
        name=name,
        display_name=display,
        types=list(types),
        manifest={"type": list(types), "permissions": {"network": list(hosts)}},
    )


class _Manager:
    def __init__(self, *exts):
        self._exts = list(exts)

    def list_installed(self):
        return self._exts


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, site, kind, item_id",
    [
        (
            "https://www.melon.com/song/detail.htm?songId=34431086",
            "melon",
            "track",
            "34431086",
        ),
        (
            "https://www.melon.com/album/detail.htm?albumId=10123637",
            "melon",
            "album",
            "10123637",
        ),
        ("https://m2.melon.com/album/detail.htm?albumId=11", "melon", "album", "11"),
        (
            "https://www.melon.com/mymusic/dj/mymusicdjplaylistview_inform.htm?plylstSeq=4455",
            "melon",
            "playlist",
            "4455",
        ),
        ("https://music.bugs.co.kr/track/6143370", "bugs", "track", "6143370"),
        (
            "https://music.bugs.co.kr/album/20398563?wl_ref=list",
            "bugs",
            "album",
            "20398563",
        ),
        (
            "https://www.genie.co.kr/detail/songInfo?xgnm=97498843",
            "genie",
            "track",
            "97498843",
        ),
        (
            "https://www.genie.co.kr/detail/albumInfo?axnm=81234567",
            "genie",
            "album",
            "81234567",
        ),
        (
            "https://www.deezer.com/ru/album/1102603792",
            "deezer",
            "album",
            "1102603792",
        ),
        (
            "https://www.deezer.com/track/4301324572",
            "deezer",
            "track",
            "4301324572",
        ),
        (
            "https://www.deezer.com/ru/track/4301324572",
            "deezer",
            "track",
            "4301324572",
        ),
        (
            "https://open.qobuz.com/track/123456789",
            "qobuz",
            "track",
            "123456789",
        ),
        (
            "https://play.qobuz.com/album/987654321",
            "qobuz",
            "album",
            "987654321",
        ),
        (
            "https://open.qobuz.com/track/8731021",
            "qobuz",
            "track",
            "8731021",
        ),
        (
            "https://www.qobuz.com/us-en/album/heaven-nor-hell-volbeat/0060252746837",
            "qobuz",
            "album",
            "0060252746837",
        ),
        (
            "https://open.qobuz.com/playlist/1182929",
            "qobuz",
            "playlist",
            "1182929",
        ),
        (
            "https://open.qobuz.com/playlist/1234567890",
            "qobuz",
            "playlist",
            "1234567890",
        ),
        (
            "https://tidal.com/browse/track/1000000001",
            "tidal",
            "track",
            "1000000001",
        ),
        (
            "https://listen.tidal.com/album/2000000002",
            "tidal",
            "album",
            "2000000002",
        ),
        (
            "https://www.tidal.com/browse/playlist/3000000003",
            "tidal",
            "playlist",
            "3000000003",
        ),
    ],
)
def test_links_are_read_per_site(url, site, kind, item_id) -> None:
    link = parse_catalogue_url(url)
    assert link is not None
    assert (link.site.key, link.kind, link.item_id) == (site, kind, item_id)


@pytest.mark.parametrize(
    "url",
    [
        "https://open.spotify.com/album/abc",
        "https://www.melon.com/chart/index.htm",  # a known site, but no item
        "https://example.com/?songId=123",  # the parameter, on another host
        "https://melon.com.evil.example/song/detail.htm?songId=1",
    ],
)
def test_anything_else_is_left_alone(url) -> None:
    assert parse_catalogue_url(url) is None


def test_the_extension_is_found_by_the_hosts_it_may_reach() -> None:
    """Not by id: a fork of the Melon extension under another name is still
    the Melon extension."""
    site = site_for_extension(_ext("my-melon-fork", ["www.melon.com"]))
    assert site is not None
    assert site.key == "melon"
    assert site_for_extension(_ext("x", ["api.example.com"])) is None
    # A download provider that happens to reach the same host is not asked.
    assert (
        site_for_extension(_ext("x", ["melon.com"], types=["download_provider"]))
        is None
    )


def _ext_with_handler(name, hosts, handler, types=("metadata_provider",)):
    ext = _ext(name, hosts, types)
    ext.manifest["urlHandler"] = handler
    return ext


def test_the_extension_claiming_the_link_wins_over_one_that_only_reaches_it() -> None:
    """Four installed extensions list api.deezer.com in `permissions.network`
    and only the Deezer one declares a urlHandler for deezer.com links. Picking
    by reach alone would hand a Deezer album to the Amazon extension."""
    url = "https://www.deezer.com/ru/album/1102603792"
    manager = _Manager(
        _ext("amazon", ["api.deezer.com"]),
        _ext("deezer", ["api.deezer.com", "www.deezer.com"]),
        _ext("spotify-web", ["api.deezer.com"]),
        _ext_with_handler(
            "deezer-real",
            ["api.deezer.com", "www.deezer.com"],
            {"enabled": True, "patterns": ["deezer.com", "www.deezer.com"]},
        ),
    )
    assert ExtensionMetadataClient.for_url(url, manager=manager).ext_name == (
        "deezer-real"
    )


def test_a_handler_is_not_asked_about_links_it_does_not_declare() -> None:
    url = "https://www.deezer.com/ru/album/1102603792"
    manager = _Manager(
        _ext_with_handler(
            "deezer",
            ["api.deezer.com", "www.deezer.com"],
            {"enabled": True, "patterns": ["deezer.page.link"]},
        ),
    )
    # Falls back to the only candidate rather than sending it elsewhere.
    assert ExtensionMetadataClient.for_url(url, manager=manager).ext_name == "deezer"


def test_a_handler_pattern_is_matched_as_the_regex_it_is() -> None:
    r"""`urlHandler.patterns` are regexes (`soundcloud\.com`), not hostnames.

    Compared as hostnames no real pattern could ever match, so every link
    would fall through to the first candidate — which for a Deezer link is
    whichever unrelated extension happens to reach api.deezer.com first.
    """
    url = "https://www.deezer.com/ru/album/1102603792"
    manager = _Manager(
        _ext("aaa-deezer-legacy", ["api.deezer.com"]),
        _ext_with_handler(
            "deezer",
            ["api.deezer.com", "www.deezer.com"],
            {"enabled": True, "patterns": [r"deezer\.com"]},
        ),
    )
    assert ExtensionMetadataClient.for_url(url, manager=manager).ext_name == "deezer"


def test_a_link_without_its_extension_says_what_is_missing() -> None:
    with pytest.raises(MornyeError) as err:
        ExtensionMetadataClient.for_url(
            "https://music.bugs.co.kr/track/1",
            manager=_Manager(_ext("melon-music", ["melon.com"])),
        )
    assert "Bugs" in str(err.value)


def test_sources_list_spotify_first_then_each_catalogue() -> None:
    sources = metadata_sources(
        _Manager(
            _ext("melon-music", ["melon.com"]),
            _ext("deezer", ["deezer.com"], ["download_provider"]),
        )
    )
    assert [s["id"] for s in sources] == ["spotify", "melon-music"]


# ---------------------------------------------------------------------------
# The extension's answer
# ---------------------------------------------------------------------------

ALBUM: dict[str, Any] = {
    "id": "10123637",
    "type": "album",
    "name": "Palette",
    "artists": "아이유",
    "cover_url": "https://cdn.melon.co.kr/album.jpg",
    "tracks": [
        {
            "id": "30512671",
            "name": "이 지금",
            "artists": "아이유",
            "album_name": "",
            "duration_ms": 0,
        },
        {
            "id": "30512672",
            "name": "Palette (Feat. G-DRAGON)",
            "artists": "아이유",
            "duration_ms": 217000,
        },
    ],
}


def test_album_tracks_carry_numbering_and_links_back_to_the_site() -> None:
    tracks = [
        to_track(
            item, MELON, position=i, total=2, collection={**ALBUM, "type": "album"}
        )
        for i, item in enumerate(ALBUM["tracks"], start=1)
    ]
    assert tracks[0] is not None
    first = tracks[0]
    assert first.title == "이 지금"
    assert first.album == "Palette"  # filled from the album it came in
    assert first.album_artist == "아이유"
    assert (first.track_number, first.total_tracks) == (1, 2)
    assert first.external_url == "https://www.melon.com/song/detail.htm?songId=30512671"
    assert first.album_url == "https://www.melon.com/album/detail.htm?albumId=10123637"
    assert first.cover_url == "https://cdn.melon.co.kr/album.jpg"
    # Links it hands out resolve back to the same item.
    link = parse_catalogue_url(first.external_url)
    assert link is not None
    assert link.item_id == "30512671"


def test_a_playlist_position_is_not_a_track_number() -> None:
    track = to_track(
        {"id": "1", "name": "Song", "artists": "A"},
        MELON,
        position=7,
        total=20,
        collection={"type": "playlist", "name": "DJ mix"},
    )
    assert track is not None
    assert track.track_number == 0
    # Nor is the playlist's name an album name.
    assert track.album != "DJ mix"


def test_an_item_without_id_or_title_is_skipped() -> None:
    assert to_track({"name": "no id"}, MELON) is None
    assert to_track({"id": "1"}, MELON) is None


def _client(responses: dict) -> ExtensionMetadataClient:
    class _Provider:
        def _call(self, method, *args):
            return responses[method]

    return ExtensionMetadataClient(
        "melon-music",
        MELON,
        provider_factory=lambda name: _Provider(),
        match_isrcs=False,
    )


def test_an_album_link_resolves_to_its_tracks() -> None:
    name, tracks, cover = asyncio.run(
        _client({"getAlbum": ALBUM}).get_url_async(
            "https://www.melon.com/album/detail.htm?albumId=10123637"
        )
    )
    assert name == "Palette"
    assert [t.title for t in tracks] == ["이 지금", "Palette (Feat. G-DRAGON)"]
    assert cover == "https://cdn.melon.co.kr/album.jpg"


def test_a_track_link_unwraps_the_track() -> None:
    _name, tracks, _cover = asyncio.run(
        _client(
            {"getTrack": {"success": True, "track": ALBUM["tracks"][1]}}
        ).get_url_async("https://www.melon.com/song/detail.htm?songId=30512672")
    )
    assert tracks[0].duration_ms == 217000


def test_an_extension_failure_is_an_error_not_an_empty_album() -> None:
    with pytest.raises(MornyeError):
        asyncio.run(
            _client({"getAlbum": None}).get_url_async(
                "https://www.melon.com/album/detail.htm?albumId=1"
            )
        )


def test_search_returns_tracks_and_the_albums_they_come_from() -> None:
    found = [
        {
            "id": "1",
            "name": "밤편지",
            "artists": "아이유",
            "album_id": "A",
            "album_name": "Night",
        },
        {
            "id": "2",
            "name": "사랑이 잘",
            "artists": "아이유",
            "album_id": "A",
            "album_name": "Night",
        },
    ]
    results = asyncio.run(_client({"searchTracks": found}).search_async("아이유"))
    assert [t.title for t in results["tracks"]] == ["밤편지", "사랑이 잘"]
    assert results["albums"] == [
        {
            "id": "A",
            "name": "Night",
            "artists": "아이유",
            "cover_url": "",
            "external_url": "https://www.melon.com/album/detail.htm?albumId=A",
        }
    ]


# ---------------------------------------------------------------------------
# Borrowing the ISRC
# ---------------------------------------------------------------------------


def _track(title, artists="아이유", duration_ms=0) -> TrackMetadata:
    return TrackMetadata(
        id=f"melon:{title}",
        title=title,
        artists=artists,
        album="",
        album_artist=artists,
        duration_ms=duration_ms,
    )


def _candidate(title, artists="IU", duration_ms=0, spotify_id="sp1"):
    return SimpleNamespace(
        id=spotify_id,
        title=title,
        artists=artists,
        first_artist=artists,
        album="",
        duration_ms=duration_ms,
        isrc="",
        release_date="2017-05-15",
    )


class _Spotify:
    def __init__(self, candidates):
        self.candidates = candidates
        self.queries = []

    async def search_tracks_async(self, query, limit=10):
        self.queries.append(query)
        return self.candidates


class _Isrc:
    async def get_isrc_async(self, track_id):
        return {"sp1": "KRA381700512"}.get(track_id, "")


def test_the_same_song_under_a_romanised_artist_still_matches() -> None:
    spotify = _Spotify([_candidate("밤편지", duration_ms=253000)])
    [track] = asyncio.run(
        attach_isrcs(
            [_track("밤편지", duration_ms=253500)], spotify=spotify, isrc_helper=_Isrc()
        )
    )
    assert track.isrc == "KRA381700512"
    assert track.title == "밤편지"  # the catalogue's own names are kept
    assert spotify.queries == ["밤편지 아이유"]


def test_a_same_titled_song_of_another_length_is_not_taken() -> None:
    spotify = _Spotify([_candidate("밤편지", duration_ms=180000)])
    [track] = asyncio.run(
        attach_isrcs(
            [_track("밤편지", duration_ms=253000)], spotify=spotify, isrc_helper=_Isrc()
        )
    )
    assert track.isrc == ""


def test_a_different_title_is_not_taken() -> None:
    spotify = _Spotify([_candidate("Blueming")])
    [track] = asyncio.run(
        attach_isrcs([_track("밤편지")], spotify=spotify, isrc_helper=_Isrc())
    )
    assert track.isrc == ""


def test_tracks_that_already_have_an_isrc_cost_no_lookup() -> None:
    spotify = _Spotify([])
    known = _track("밤편지").model_copy(update={"isrc": "KRA000"})
    assert (
        asyncio.run(attach_isrcs([known], spotify=spotify, isrc_helper=_Isrc()))[0].isrc
        == "KRA000"
    )
    assert spotify.queries == []


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def test_the_tracklist_sends_a_catalogue_link_to_its_extension(monkeypatch) -> None:
    import mornye.core.extension_metadata as module
    from mornye.core.tracklist import metadata_client_for

    monkeypatch.setattr(
        module,
        "catalogue_extensions",
        lambda manager=None: [(_ext("melon-music", ["melon.com"]), MELON)],
    )
    client = metadata_client_for("https://www.melon.com/album/detail.htm?albumId=1")
    assert isinstance(client, ExtensionMetadataClient)
    assert client.ext_name == "melon-music"


def test_search_goes_to_the_chosen_source(monkeypatch) -> None:
    from mornye.api_mixins.search import search_metadata_async

    class _Client:
        async def search_async(self, query, limit=50):
            return {
                "tracks": [_track("밤편지")],
                "albums": [],
                "artists": [],
                "playlists": [],
            }

    monkeypatch.setattr(
        ExtensionMetadataClient,
        "for_source",
        classmethod(lambda cls, name, manager=None: _Client()),
    )
    shaped = asyncio.run(search_metadata_async("아이유", source="melon-music"))
    assert shaped["tracks"][0]["title"] == "밤편지"
    assert shaped["tracks"][0]["provider"] == "melon-music"


# ---------------------------------------------------------------------------
# The bridge, as extensions written for the mobile app use it
# ---------------------------------------------------------------------------


class _EchoHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server's naming
        if self.path == "/missing":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(
            {"ua": self.headers.get("User-Agent"), "odd": self.headers.get("headers")}
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


PROBE = """
registerExtension({
  initialize: function () {},
  get: function (url, second) {
    var r = http.get(url, second);
    return { ok: r.ok, status: r.status, statusCode: r.statusCode, body: r.body };
  }
});
"""


@pytest.fixture
def bridge(tmp_path: Path, monkeypatch):
    if shutil.which("node") is None:
        pytest.skip("needs Node to exercise the real bridge")
    from mornye.extensions.runtime import JSRuntime

    # The local server lives on loopback, which the network guard refuses.
    monkeypatch.setenv("MORNYE_EXT_ALLOW_PRIVATE_NETWORK", "1")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ext = tmp_path / "index.js"
    ext.write_text(PROBE)
    rt = JSRuntime(ext_path=ext)
    rt.start()
    try:
        yield rt, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        rt.stop()
        server.shutdown()


def test_a_response_says_ok_like_the_mobile_runtime(bridge) -> None:
    rt, base = bridge
    good = rt.call("get", base + "/", {})
    assert (good["ok"], good["status"], good["statusCode"]) == (True, 200, 200)
    missing = rt.call("get", base + "/missing", {})
    assert (missing["ok"], missing["status"]) == (False, 404)


def test_headers_wrapped_in_an_options_object_are_sent_as_headers(bridge) -> None:
    rt, base = bridge
    echoed = json.loads(
        rt.call("get", base + "/", {"headers": {"User-Agent": "K-Music"}})["body"]
    )
    assert echoed == {"ua": "K-Music", "odd": None}


def test_a_request_without_a_user_agent_gets_one(bridge) -> None:
    rt, base = bridge
    assert json.loads(rt.call("get", base + "/", {})["body"])["ua"]
    flat = json.loads(rt.call("get", base + "/", {"User-Agent": "flat"})["body"])
    assert flat["ua"] == "flat"


# ---------------------------------------------------------------------------
# What the extensions scrape along with the data (seen on the live sites)
# ---------------------------------------------------------------------------

from mornye.core.extension_metadata import clean_album, clean_title  # noqa: E402


@pytest.mark.parametrize(
    "raw, clean",
    [
        ("TITLE 사랑은 늘 도망가", "사랑은 늘 도망가"),  # Genie's title-track badge
        ("Lucky you 곡 선택", "Lucky you"),  # Melon's checkbox label
        ("LOVE ATTACK 좋아요", "LOVE ATTACK"),  # Melon's like button
        ("Title Track Of My Life", "Title Track Of My Life"),  # a real word stays
        (  # Bugs' notice, word for word
            "안내 음악을 재생할 플레이어를 선택해 주세요. 벅스 웹상단 > 플레이어 "
            "선택에서 플레이어를 변경할 수 있습니다.",
            "",
        ),
        ("Title", ""),  # Melon's badge with the name missing
        ("x" * 200, ""),
    ],
)
def test_page_furniture_is_stripped_from_titles(raw, clean) -> None:
    assert clean_title(raw) == clean


@pytest.mark.parametrize(
    "raw, artists, clean",
    [
        (
            "신사와 아가씨 OST Part.2 / 임영웅 - genie",
            "임영웅",
            "신사와 아가씨 OST Part.2",
        ),
        ("SCENEDROME - RESCENE (리센느)", "RESCENE (리센느)", "SCENEDROME"),
        ("[타이틀곡]", "aespa", ""),
        ("Melon", "RESCENE", ""),
        ("Dreams Come True - Remixes", "aespa", "Dreams Come True - Remixes"),
    ],
)
def test_page_titles_are_reduced_to_the_album_name(raw, artists, clean) -> None:
    assert clean_album(raw, artists) == clean


def test_an_instrumental_does_not_take_the_original_s_isrc() -> None:
    spotify = _Spotify([_candidate("사랑은 늘 도망가", "Lim Young Woong", 235909)])
    [inst] = asyncio.run(
        attach_isrcs(
            [_track("사랑은 늘 도망가 (Inst.)", "임영웅", 235909)],
            spotify=spotify,
            isrc_helper=_Isrc(),
        )
    )
    assert inst.isrc == ""


def test_with_no_artist_an_unknown_length_is_not_enough() -> None:
    spotify = _Spotify([_candidate("LOVE ATTACK", "Someone Else")])
    [track] = asyncio.run(
        attach_isrcs(
            [_track("LOVE ATTACK", artists="")], spotify=spotify, isrc_helper=_Isrc()
        )
    )
    assert track.isrc == ""


def test_a_track_link_is_read_from_its_album_page() -> None:
    """Bugs' track page is unreadable; its album page lists the same track."""
    page = {
        "success": True,
        "track": {
            "id": "6507286",
            "name": "안내 음악을 재생할 플레이어를 선택해 주세요. " * 5,
            "artists": "",
            "album_id": "4154942",
            "album_name": "SYNK : COMPLaeXITY - 2026 Special Digital Single",
        },
    }
    album = {
        "id": "4154942",
        "name": "안내",
        "artists": "aespa",
        "tracks": [
            {"id": "6507285", "name": "16 Bit (KARINA Solo)", "artists": "aespa"},
            {
                "id": "6507286",
                "name": "Saddle Up (WINTER Solo)",
                "artists": "aespa",
                "album_name": "[타이틀곡]",
            },
        ],
    }
    bugs = next(s for s in SITES if s.key == "bugs")

    class _Provider:
        def _call(self, method, *args):
            return {"getTrack": page, "getAlbum": album}[method]

    client = ExtensionMetadataClient(
        "bugs-music", bugs, provider_factory=lambda name: _Provider(), match_isrcs=False
    )
    _name, [track], _cover = asyncio.run(
        client.get_url_async("https://music.bugs.co.kr/track/6507286")
    )
    assert (track.title, track.artists, track.track_number) == (
        "Saddle Up (WINTER Solo)",
        "aespa",
        2,
    )
    assert track.album == "SYNK : COMPLaeXITY - 2026 Special Digital Single"


def test_an_album_that_does_not_contain_the_track_is_not_believed() -> None:
    """Melon's extension reports the song's own id as its album id."""
    page = {
        "success": True,
        "track": {"id": "1", "name": "Real Song", "artists": "A", "album_id": "99"},
    }
    other_album = {
        "id": "99",
        "name": "Other",
        "tracks": [{"id": "2", "name": "Wrong"}],
    }

    class _Provider:
        def _call(self, method, *args):
            return {"getTrack": page, "getAlbum": other_album}[method]

    client = ExtensionMetadataClient(
        "melon-music",
        MELON,
        provider_factory=lambda name: _Provider(),
        match_isrcs=False,
    )
    _name, [track], _cover = asyncio.run(
        client.get_url_async("https://www.melon.com/song/detail.htm?songId=1")
    )
    assert track.title == "Real Song"


def test_melon_s_page_title_gives_the_artist_it_left_out() -> None:
    track = to_track(
        {
            "id": "37928381",
            "name": "LOVE ATTACK 좋아요",
            "artists": "",
            "album_name": "LOVE ATTACK - RESCENE (리센느)",
        },
        MELON,
    )
    assert track is not None
    assert (track.title, track.artists) == ("LOVE ATTACK", "RESCENE (리센느)")
    assert track.album != "LOVE ATTACK - RESCENE (리센느)"


def test_a_title_track_listed_as_its_badge_is_named_from_its_page() -> None:
    album = {
        "id": "11575849",
        "name": "SCENEDROME - RESCENE (리센느)",
        "artists": "RESCENE (리센느)",
        "tracks": [
            {
                "id": "37928380",
                "name": "Lucky you 곡 선택",
                "artists": "RESCENE (리센느)",
            },
            {"id": "37928381", "name": "Title", "artists": "RESCENE (리센느)"},
        ],
    }
    calls = []

    class _Provider:
        def _call(self, method, *args):
            calls.append((method, args))
            if method == "getAlbum":
                return album
            return {
                "success": True,
                "track": {"id": args[0], "name": "LOVE ATTACK 좋아요"},
            }

    client = ExtensionMetadataClient(
        "melon-music",
        MELON,
        provider_factory=lambda name: _Provider(),
        match_isrcs=False,
    )
    name, tracks, _cover = asyncio.run(
        client.get_url_async("https://www.melon.com/album/detail.htm?albumId=11575849")
    )
    assert name == "SCENEDROME"
    assert [(t.track_number, t.title) for t in tracks] == [
        (1, "Lucky you"),
        (2, "LOVE ATTACK"),
    ]
    # Only the track that needed it cost a page.
    assert calls.count(("getTrack", ("37928381",))) == 1
    assert len(calls) == 2


def test_one_link_is_one_provider_however_many_calls_it_takes() -> None:
    """A track link takes a getTrack and a getAlbum; each used to start its
    own Node runtime."""
    bugs = next(s for s in SITES if s.key == "bugs")
    built, closed = [], []

    class _Provider:
        def _call(self, method, *args):
            if method == "getTrack":
                return {
                    "success": True,
                    "track": {"id": "2", "name": "", "album_id": "9"},
                }
            return {
                "id": "9",
                "name": "Album",
                "artists": "A",
                "tracks": [{"id": "2", "name": "Song", "artists": "A"}],
            }

        def close(self):
            closed.append(self)

    def factory(name):
        built.append(name)
        return _Provider()

    client = ExtensionMetadataClient(
        "bugs-music", bugs, provider_factory=factory, match_isrcs=False
    )
    _name, [track], _cover = asyncio.run(
        client.get_url_async("https://music.bugs.co.kr/track/2")
    )
    assert track.title == "Song"
    assert len(built) == 1
    assert len(closed) == 1


def test_no_spotify_client_leaves_the_tracks_as_they_are(monkeypatch) -> None:
    import mornye.core.spotify_metadata as spotify_module

    class _Unreachable:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("no session")

    monkeypatch.setattr(spotify_module, "SpotifyMetadataClient", _Unreachable)
    tracks = [_track("밤편지")]
    assert asyncio.run(attach_isrcs(tracks, isrc_helper=_Isrc())) is tracks


# ---------------------------------------------------------------------------
# Which site an extension is, and the ones that only search
# ---------------------------------------------------------------------------


def _amazon():
    ext = _ext_with_handler(
        "amazon",
        # Reaches Deezer for ISRCs; that does not make it a Deezer extension.
        ["music.amazon.com", "api.deezer.com"],
        {"enabled": True, "patterns": ["music.amazon.com", "music.amazon.it"]},
    )
    ext.display_name = "Amazon Music"
    ext.manifest["searchBehavior"] = {"enabled": True}
    return ext


def test_reaching_a_site_is_not_reading_it() -> None:
    from mornye.core.extension_metadata import site_for_extension

    assert site_for_extension(_amazon()) is None


def test_a_regex_handler_still_names_its_site() -> None:
    from mornye.core.extension_metadata import site_for_extension

    ext = _ext_with_handler(
        "dz", ["api.deezer.com"], {"enabled": True, "patterns": [r"deezer\.com"]}
    )
    assert site_for_extension(ext).key == "deezer"


def test_a_searchable_extension_outside_the_catalogues_is_a_source() -> None:
    spotify_web = _ext_with_handler(
        "spotify-web", ["api.deezer.com"], {"patterns": ["open.spotify.com"]}
    )
    spotify_web.manifest["searchBehavior"] = {"enabled": True}
    sources = metadata_sources(_Manager(_amazon(), spotify_web))
    assert sources == [
        {"id": "spotify", "label": "Spotify"},
        {"id": "amazon", "label": "Amazon Music", "site": "amazon"},
    ]


def test_search_falls_back_to_custom_search_and_keeps_the_extensions_links() -> None:
    from mornye.core.errors import ErrorKind

    calls = []

    class _Provider:
        def _call(self, method, *args):
            calls.append((method, args))
            if method == "searchTracks":
                raise MornyeError(
                    ErrorKind.UNAVAILABLE,
                    "the extension does not implement searchTracks()",
                )
            return [
                {
                    "item_type": "track",
                    "id": "B09FDRY4ZP",
                    "name": "No Diggity",
                    "artists": "Blackstreet",
                    "album_id": "B09FDD5QBC",
                    "album_url": "https://music.amazon.com/albums/B09FDD5QBC",
                    "external_urls": "https://music.amazon.com/tracks/B09FDRY4ZP",
                },
                {"item_type": "album", "id": "B09FDD5QBC", "name": "Another Level"},
            ]

    client = ExtensionMetadataClient.for_source("amazon", _Manager(_amazon()))
    client._provider_factory = lambda name: _Provider()
    found = asyncio.run(client.search_async("no diggity", limit=5))

    assert [c[0] for c in calls] == ["searchTracks", "customSearch"]
    assert calls[1][1] == ("no diggity", {"filter": "songs"})
    (track,) = found["tracks"]
    assert track.id == "amazon:B09FDRY4ZP"
    assert track.external_url == "https://music.amazon.com/tracks/B09FDRY4ZP"
    assert found["albums"][0]["external_url"] == (
        "https://music.amazon.com/albums/B09FDD5QBC"
    )


# ---------------------------------------------------------------------------
# Qobuz search (#307)
# ---------------------------------------------------------------------------

QOBUZ = next(s for s in SITES if s.key == "qobuz")


def _qobuz_web(filters=("track", "album", "artist")):
    ext = _ext("qobuz-web", ["play.qobuz.com", "open.qobuz.com"], display="Qobuz")
    ext.manifest["searchBehavior"] = {
        "enabled": True,
        "filters": [{"id": f, "label": f} for f in filters],
    }
    return ext


def test_a_qobuz_track_links_its_album_by_the_bare_id() -> None:
    track = to_track(
        {
            "id": "qobuz:123456",
            "name": "Song",
            "artists": "Artist",
            "album_id": "qobuz:fg34wxbgi8fx0",
            "album_name": "Record",
        },
        QOBUZ,
    )
    assert track.album_id == "fg34wxbgi8fx0"
    assert track.album_url == "https://play.qobuz.com/album/fg34wxbgi8fx0"
    link = parse_catalogue_url(track.album_url)
    assert (link.kind, link.item_id) == ("album", "fg34wxbgi8fx0")


def test_qobuz_album_links_with_letters_in_the_id_parse() -> None:
    link = parse_catalogue_url(
        "https://www.qobuz.com/it-it/album/the-record-artist/fg34wxbgi8fx0"
    )
    assert (link.kind, link.item_id) == ("album", "fg34wxbgi8fx0")
    assert (
        parse_catalogue_url("https://play.qobuz.com/album/qobuz:fg34wxbgi8fx0") is None
    )


def _qobuz_client(responses: dict, ext=None):
    calls = []

    class _Provider:
        def _call(self, method, *args):
            calls.append((method, args))
            answer = responses[method]
            if isinstance(answer, Exception):
                raise answer
            return answer

    client = ExtensionMetadataClient.for_source(
        "qobuz-web", _Manager(ext or _qobuz_web())
    )
    client._provider_factory = lambda name: _Provider()
    client.match_isrcs = False
    return client, calls


_QOBUZ_TRACK = {
    "id": "qobuz:123456",
    "name": "Song",
    "artists": "Artist",
    "album_id": "qobuz:fromtrack1",
    "album_name": "From Track",
}


def test_qobuz_search_asks_the_extension_for_albums() -> None:
    client, calls = _qobuz_client(
        {
            "searchTracks": [_QOBUZ_TRACK],
            "customSearch": [
                {
                    "id": "qobuz:fg34wxbgi8fx0",
                    "name": "Record",
                    "artists": "Artist",
                    "cover_url": "https://static.qobuz.com/cover.jpg",
                    "item_type": "album",
                },
                {"id": "qobuz:99", "name": "Someone", "item_type": "artist"},
            ],
        }
    )
    found = asyncio.run(client.search_async("record", limit=5))

    assert ("customSearch", ("record", {"filter": "album", "limit": 5})) in calls
    assert found["albums"] == [
        {
            "id": "fg34wxbgi8fx0",
            "name": "Record",
            "artists": "Artist",
            "cover_url": "https://static.qobuz.com/cover.jpg",
            "external_url": "https://play.qobuz.com/album/fg34wxbgi8fx0",
        }
    ]
    link = parse_catalogue_url(found["albums"][0]["external_url"])
    assert link.item_id == "fg34wxbgi8fx0"


def test_qobuz_search_falls_back_to_the_tracks_albums() -> None:
    from mornye.core.errors import ErrorKind

    client, _calls = _qobuz_client(
        {
            "searchTracks": [_QOBUZ_TRACK],
            "customSearch": MornyeError(ErrorKind.UNAVAILABLE, "search failed"),
        }
    )
    found = asyncio.run(client.search_async("record"))
    assert [(a["id"], a["external_url"]) for a in found["albums"]] == [
        ("fromtrack1", "https://play.qobuz.com/album/fromtrack1")
    ]


def test_without_an_album_filter_no_album_search_is_made() -> None:
    client, calls = _qobuz_client(
        {"searchTracks": [_QOBUZ_TRACK]}, ext=_qobuz_web(filters=("track",))
    )
    found = asyncio.run(client.search_async("record"))
    assert [c[0] for c in calls] == ["searchTracks"]
    assert found["albums"][0]["id"] == "fromtrack1"


def _ytmusic():
    ext = _ext_with_handler(
        "ytmusic-spotiflac",
        ["music.youtube.com", "api.deezer.com"],
        {"enabled": True, "patterns": ["music.youtube.com", "youtube.com"]},
    )
    ext.display_name = "YouTube Music"
    ext.manifest["searchBehavior"] = {
        "enabled": True,
        "filters": [
            {"id": "tracks", "label": "Songs"},
            {"id": "albums", "label": "Albums"},
            {"id": "artists", "label": "Artists"},
        ],
    }
    return ext


def test_search_uses_the_filter_ids_the_extension_declares() -> None:
    """YouTube Music calls its filters `tracks` and `albums`. Asked for
    `songs`, it searched unfiltered and only eight songs were left out of a
    page of videos, albums and artists; asked for `album`, never searched
    albums at all. Its top results still come first, and its videos are
    searched too: a song released only as a music video is in no other
    answer."""
    from mornye.core.errors import ErrorKind

    calls = []

    def song(n):
        return {
            "item_type": "track",
            "id": f"vid{n:08d}",
            "name": f"Song {n}",
            "artists": "Enzo Dong",
            "external_urls": f"https://music.youtube.com/watch?v=vid{n:08d}",
        }

    video = {
        **song(99),
        "name": "Enzo Dong - Higuain (Official Video)",
        "provider_id": "ytmusic-spotiflac",
    }

    class _Provider:
        def _call(self, method, *args):
            calls.append((method, args))
            if method == "searchTracks":
                raise MornyeError(
                    ErrorKind.UNAVAILABLE,
                    "the extension does not implement searchTracks()",
                )
            wanted = args[1].get("filter")
            if wanted == "albums":
                return [
                    {
                        "item_type": "album",
                        "id": "MPREb_1",
                        "name": "Dalle vele",
                        "artists": "Enzo Dong",
                        "album_url": "https://music.youtube.com/browse/MPREb_1",
                    }
                ]
            if wanted == "tracks":
                return [song(n) for n in range(20)]
            if wanted == "videos":
                return [video]
            # Top results: two of the songs and an artist, not the video.
            return [
                song(0),
                song(1),
                {"item_type": "artist", "id": "UC1", "name": "Enzo Dong"},
            ]

    client = ExtensionMetadataClient.for_source(
        "ytmusic-spotiflac", _Manager(_ytmusic())
    )
    client._provider_factory = lambda name: _Provider()
    found = asyncio.run(client.search_async("enzo dong", limit=50))

    filters = sorted(
        str(c[1][1].get("filter")) for c in calls if c[0] == "customSearch"
    )
    assert filters == ["None", "albums", "tracks", "videos"]
    titles = [t.title for t in found["tracks"]]
    # Top results, then songs and videos in turn: the video-only single is
    # third, not after every song, and titled without its artist.
    assert titles[:4] == ["Song 0", "Song 1", "Higuain", "Song 2"]
    assert len(titles) == 21, "each track once, the video included"
    assert [a["name"] for a in found["albums"]] == ["Dalle vele"]


@pytest.mark.parametrize(
    ("declared", "kind", "expected"),
    [
        (("track", "album"), "album", "album"),
        (("tracks", "albums"), "album", "albums"),
        (("songs", "albums"), "track", "songs"),
        (("Tracks",), "track", "Tracks"),
        (("artist",), "album", None),
    ],
)
def test_search_filter_finds_the_extensions_own_id(declared, kind, expected) -> None:
    from mornye.core.extension_metadata import search_filter

    assert search_filter(_qobuz_web(filters=declared), kind) == expected
