"""core/clean_edit.py: songs made of numbers, fake catalogues.

A song is a bed of changing chords with a noise burst per "word"; an edition
is the same bed with each word kept, softened (a label's clean edit) or
removed (a mute). Ported from MusicHoarder's SyntheticSong.cs.
"""

from __future__ import annotations

import asyncio
import shutil
import wave

import httpx
import numpy as np
import pytest

from mornye.core import clean_edit as ce

RATE = ce.SAMPLE_RATE
SECONDS = 46
PREVIEW_FROM = 10
WORDS = [14, 20, 26, 32, 38]
EXPLICIT_LEVEL = 0.12
CLEAN_LEVEL = 0.06


def _bed(seconds: float = SECONDS, seed: int = 7) -> np.ndarray:
    random = np.random.default_rng(seed)
    pcm = np.zeros(int(seconds * RATE))
    segment = RATE // 4
    for start in range(0, len(pcm), segment):
        t = np.arange(start, min(start + segment, len(pcm))) / RATE
        for tone in 250 + random.random(3) * 3750:
            pcm[start : start + len(t)] += 0.05 * np.sin(2 * np.pi * tone * t)
    return pcm


def _song(level: float, words: list[float] | None = None) -> np.ndarray:
    pcm = _bed()
    for index, start in enumerate(WORDS if words is None else words):
        noise = np.random.default_rng(1000 + index).random(RATE // 4) * 2 - 1
        first = int(start * RATE)
        pcm[first : first + len(noise)] += level * noise
    return pcm.astype("<f4")


def _excerpt(pcm: np.ndarray, start: float = PREVIEW_FROM) -> np.ndarray:
    return pcm[int(start * RATE) : int((start + 30) * RATE)]


def _located(
    test, edition: str, pcm, start: float = PREVIEW_FROM, exact: bool = False
) -> ce.Located:
    bands = ce.spectrogram(_excerpt(pcm, start))
    place = ce.locate(test, bands)
    assert place is not None
    return ce.Located(edition, f"{edition}:{start}", bands, *place, exact)


def _decide(file, explicit: bool = True, clean: bool = True) -> str:
    test = ce.spectrogram(file)
    references = []
    if explicit:
        references.append(_located(test, ce.EXPLICIT, _song(EXPLICIT_LEVEL)))
    if clean:
        references.append(_located(test, ce.CLEAN, _song(CLEAN_LEVEL)))
    return ce.decide(test, references)


def test_a_preview_is_found_where_it_was_cut_from() -> None:
    song = _song(EXPLICIT_LEVEL)
    located = _located(ce.spectrogram(song), ce.EXPLICIT, song, 7.0)

    assert abs(located.offset * ce.FRAME_SECONDS - 7.0) < 0.05
    assert located.correlation > 0.9


def test_another_song_is_not_believed_to_be_in_the_file() -> None:
    test = ce.spectrogram(_song(EXPLICIT_LEVEL))
    place = ce.locate(test, ce.spectrogram(_excerpt(_bed(seed=99))))

    assert place is not None
    assert place[1] < ce.MINIMUM_CORRELATION


@pytest.mark.parametrize(
    ("level", "verdict"),
    [(EXPLICIT_LEVEL, "explicit"), (CLEAN_LEVEL, "clean_master"), (0, "muted_words")],
)
def test_the_edition_is_told_from_the_audio(level, verdict) -> None:
    assert _decide(_song(level)) == verdict


@pytest.mark.parametrize("level", [EXPLICIT_LEVEL, CLEAN_LEVEL])
def test_volume_and_master_are_not_an_edit(level) -> None:
    file = _song(level)
    # Quieter, with a gentle treble lift.
    other_master = 0.4 * (file + 0.3 * np.diff(file, prepend=0))

    assert _decide(other_master) == (
        "explicit" if level == EXPLICIT_LEVEL else "clean_master"
    )


def test_contested_pairs_and_missing_previews_settle_nothing() -> None:
    test = ce.spectrogram(_song(EXPLICIT_LEVEL))
    # An "explicit" preview that is really the clean one, and the reverse.
    references = [
        _located(test, ce.EXPLICIT, _song(EXPLICIT_LEVEL)),
        _located(test, ce.CLEAN, _song(CLEAN_LEVEL)),
        _located(test, ce.EXPLICIT, _song(CLEAN_LEVEL), 9),
        _located(test, ce.CLEAN, _song(EXPLICIT_LEVEL), 9),
    ]

    pair = ce.pairwise(test, references)
    assert pair is not None and pair.contested
    assert ce.decide(test, references) == "inconclusive"
    assert _decide(_song(CLEAN_LEVEL), explicit=False) == "no_reference"
    assert _decide(_song(CLEAN_LEVEL), clean=False) == "no_clean_edition"


def test_titles_and_artists_are_compared_strictly() -> None:
    assert ce.normalize_title("Stronger (Explicit Version)") == "stronger"
    assert ce.normalize_title("Stronger (feat. X) [Clean]") == "stronger"
    assert ce.normalize_title("Stronger (Live Version)") != "stronger"
    assert ce.normalize_title("Café") == "cafe"
    assert ce.same_artist("Kanye West", "Kanye West & Daft Punk")
    assert not ce.same_artist("Michael Jackson", "Jackson")


@pytest.mark.parametrize(
    "label",
    [
        "Radio Edit",
        "Extended Version",
        "Acapella Version",
        "Taylor's Version",
        "Live",
        "Remix",
        "with Strings",
        "Instrumental Version",
        "feat. X Remix",
    ],
)
def test_another_recordings_label_stays_in_the_title(label) -> None:
    assert ce.normalize_title(f"Song ({label})") != "song"


@pytest.mark.parametrize(
    "label",
    ["Clean", "Explicit", "Edited Version", "Censored", "Uncensored Edit", "ft. X"],
)
def test_censorship_labels_and_credits_are_dropped(label) -> None:
    assert ce.normalize_title(f"Song [{label}]") == "song"


# ── Evidence enough to delete a file ───────────────────────────────────────

AD_LIBS = [12, 16, 18, 22.5, 24, 28, 30, 34, 36]


def _other_mix(ad_libs: list[float] = AD_LIBS) -> np.ndarray:
    pcm = _song(EXPLICIT_LEVEL).copy()
    for index, start in enumerate(ad_libs):
        noise = np.random.default_rng(50 + index).random(RATE // 4) * 2 - 1
        first = int(start * RATE)
        pcm[first : first + len(noise)] += EXPLICIT_LEVEL * noise
    return pcm


@pytest.mark.parametrize("clean", [True, False])
def test_one_preview_of_another_mix_never_rejects_an_uncensored_file(clean) -> None:
    """The file's own explicit preview is missing from the catalogues."""
    test = ce.spectrogram(_song(EXPLICIT_LEVEL))
    other = _located(test, ce.EXPLICIT, _other_mix())
    references = [other]
    if clean:
        references.append(_located(test, ce.CLEAN, _song(CLEAN_LEVEL)))
    # The same audio listed a second time is not a second witness.
    references.append(other._replace(id="again"))

    verdict = ce.decide(test, references)

    assert verdict in ("muted_words", "clean_master")  # what deleted the file
    assert not ce.has_evidence(test, references, verdict)


def test_two_cuts_of_another_mix_are_one_witness_and_the_exact_preview_decides():
    test = ce.spectrogram(_song(EXPLICIT_LEVEL))
    whole = _located(test, ce.EXPLICIT, _other_mix())
    half = len(whole.bands) // 2
    cuts = [
        whole._replace(id="first", bands=whole.bands[:half]),
        whole._replace(
            id="second", bands=whole.bands[half:], offset=whole.offset + half
        ),
    ]
    assert not ce.has_evidence(test, cuts, "muted_words")

    # Two witnesses against the file, but its own preview says it is right.
    other = _located(
        test,
        ce.EXPLICIT,
        _other_mix(AD_LIBS[:-1]),
        PREVIEW_FROM - 100 * ce.FRAME_SECONDS,
    )
    assert ce.has_evidence(test, [whole, other], "muted_words")
    exact = _located(test, ce.EXPLICIT, _song(EXPLICIT_LEVEL), exact=True)
    assert not ce.has_evidence(test, [whole, other, exact], "muted_words")


@pytest.mark.parametrize(
    ("level", "verdict"), [(CLEAN_LEVEL, "clean_master"), (0, "muted_words")]
)
def test_adequate_evidence_still_rejects(level, verdict) -> None:
    test = ce.spectrogram(_song(level))
    clean = _located(test, ce.CLEAN, _song(CLEAN_LEVEL))
    own = _located(test, ce.EXPLICIT, _song(EXPLICIT_LEVEL))
    # Another release of the explicit edition: one ad lib more.
    # (Cut a whole number of hops earlier, so chord changes stay on one grid.)
    release = _located(
        test, ce.EXPLICIT, _other_mix([23]), PREVIEW_FROM - 100 * ce.FRAME_SECONDS
    )
    for references in ([own._replace(exact=True), clean], [own, release, clean]):
        assert ce.decide(test, references) == verdict
        assert ce.has_evidence(test, references, verdict)
    assert not ce.has_evidence(test, [own, clean], verdict)
    assert not ce.has_evidence(test, [own, own, clean], verdict)
    # The same audio from another cut is still one witness.
    again = _located(
        test, ce.EXPLICIT, _song(EXPLICIT_LEVEL), PREVIEW_FROM - 100 * ce.FRAME_SECONDS
    )
    assert not ce.has_evidence(test, [own, again, clean], verdict)


# ── Catalogues ─────────────────────────────────────────────────────────────


def _itunes(ident, edition, title="Stronger", artist="Kanye West", ms=46000, url=""):
    return {
        "trackId": ident,
        "trackExplicitness": edition,
        "trackName": title,
        "artistName": artist,
        "trackTimeMillis": ms,
        "previewUrl": url or f"https://cdn.test/{ident}",
    }


def _deezer(ident, lyrics, title="Stronger", seconds=46, url=""):
    return {
        "id": ident,
        "explicit_content_lyrics": lyrics,
        "title": title,
        "artist": {"name": "Kanye West"},
        "duration": seconds,
        "preview": url or f"https://cdn.test/{ident}",
    }


@pytest.fixture
def web(monkeypatch):
    """Fake iTunes, Deezer and preview CDN. Returns what they serve."""
    served: dict = {"itunes": [], "deezer": [], "audio": {}, "asked": []}
    served["isrc"] = {"error": {"code": 800}}

    def handler(request: httpx.Request) -> httpx.Response:
        served["asked"].append(str(request.url))
        host, path = request.url.host, request.url.path
        if host == "itunes.apple.com":
            return httpx.Response(200, json={"results": served["itunes"]})
        if host == "api.deezer.com":
            if path.startswith("/track/isrc:"):
                return httpx.Response(200, json=served["isrc"])
            return httpx.Response(200, json={"data": served["deezer"]})
        body = served["audio"].get(path.lstrip("/"))
        return httpx.Response(200, content=body) if body else httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def get_client():
        return client

    monkeypatch.setattr(ce.NetworkManager, "get_async_client_safe", get_client)
    monkeypatch.setattr(ce, "get_cached_response", lambda *a: None)
    monkeypatch.setattr(ce, "put_cached_response", lambda *a: None)
    monkeypatch.setattr(ce, "_itunes_limiter", ce.AsyncRateLimiter(1000, 1))
    monkeypatch.setattr(ce, "_deezer_limiter", ce.AsyncRateLimiter(1000, 1))
    return served


def _find(isrc: str = ""):
    return asyncio.run(ce.find_previews("Stronger", "Kanye West", isrc, 46000))


def test_only_the_same_song_in_a_named_edition_is_a_reference(web) -> None:
    web["itunes"] = [
        _itunes(1, "explicit"),
        _itunes(2, "cleaned", title="Stronger (Clean)"),
        _itunes(3, "notExplicit"),
        _itunes(4, "cleaned", title="Stronger (Live)"),
        _itunes(5, "cleaned", artist="Someone Else"),
        _itunes(6, "cleaned", ms=60000),
        _itunes(7, "explicit", url="http://cdn.test/7"),
    ]
    web["deezer"] = [_deezer(8, 1), _deezer(9, 3), _deezer(10, 0)]
    web["isrc"] = _deezer(11, 1)

    previews, listed, complete = _find("USUM70741299")
    assert complete
    assert [p.id for p in previews if p.exact] == ["deezer:11"]

    assert [p.id for p in previews] == [
        "itunes:1",
        "itunes:2",
        "deezer:11",
        "deezer:8",
        "deezer:9",
    ]
    assert listed == {ce.EXPLICIT, ce.CLEAN}


def test_previews_are_capped_and_a_dead_catalogue_is_not_fatal(web) -> None:
    web["itunes"] = [_itunes(n, "explicit") for n in range(6)]
    web["deezer"] = None  # {"data": null}: iterating it fails

    previews, _, complete = _find()

    assert len(previews) == 3
    assert not complete


def test_a_deezer_quota_error_on_the_isrc_is_not_an_answer(web) -> None:
    web["isrc"] = {"error": {"code": 4}}

    assert _find("USUM70741299")[2] is False


# ── The whole check ────────────────────────────────────────────────────────


@pytest.fixture
def audio(web, monkeypatch):
    """Previews and files are raw f32 samples, so no ffmpeg is needed."""
    decoded: list[str] = []

    async def decode(path):
        decoded.append(path)
        return np.fromfile(path, dtype="<f4")

    monkeypatch.setattr(ce, "decode_mono_async", decode)
    monkeypatch.setattr(ce.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    web["itunes"] = [_itunes(2, "cleaned")]
    web["isrc"] = _deezer(1, 1)
    web["audio"] = {
        "1": _excerpt(_song(EXPLICIT_LEVEL)).tobytes(),
        "2": _excerpt(_song(CLEAN_LEVEL)).tobytes(),
    }
    return decoded


def _reason(path) -> str:
    return asyncio.run(
        ce.clean_edit_reason_async(
            file_path=str(path),
            title="Stronger",
            artist="Kanye West",
            isrc="USUM70741299",
            duration_ms=46000,
        )
    )


@pytest.mark.parametrize(
    ("level", "reason"),
    [
        (EXPLICIT_LEVEL, ""),
        (CLEAN_LEVEL, "censored version of an explicit track"),
        (0, "censored version of an explicit track (words muted)"),
    ],
)
def test_the_downloaded_file_is_judged(audio, tmp_path, level, reason) -> None:
    path = tmp_path / "song.f32"
    path.write_bytes(_song(level).tobytes())

    assert _reason(path) == reason


def test_without_an_explicit_preview_the_audio_is_left_alone(audio, web) -> None:
    web["isrc"] = {"error": {"code": 800}}

    assert _reason("/nowhere.flac") == ""
    assert audio == []


@pytest.mark.parametrize("broken", ["catalogue", "preview"])
def test_a_failed_lookup_or_preview_keeps_a_censored_file(
    audio, web, tmp_path, broken
) -> None:
    if broken == "catalogue":
        web["itunes"] = 5  # not a list: the lookup fails
    else:
        del web["audio"]["2"]
    path = tmp_path / "song.f32"
    path.write_bytes(_song(0).tobytes())

    assert _reason(path) == ""


def test_an_interrupted_decode_waits_for_ffmpeg_and_leaves_no_file(
    monkeypatch, tmp_path
) -> None:
    calls: list[str] = []

    class Hanging:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(5)

        def kill(self):
            calls.append("kill")

        async def wait(self):
            calls.append("wait")

    async def spawn(*args, **kwargs):
        return Hanging()

    monkeypatch.setattr(ce.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(ce.tempfile, "tempdir", str(tmp_path))

    async def run():
        await asyncio.wait_for(ce._preview_bands(b"x"), 0.05)

    with pytest.raises(TimeoutError):
        asyncio.run(run())
    assert calls == ["kill", "wait"]
    assert list(tmp_path.iterdir()) == []


def test_a_slow_or_broken_check_gives_no_reason(audio, monkeypatch) -> None:
    assert _reason("/nowhere.flac") == ""  # decoding it raises

    async def hang(*args):
        await asyncio.sleep(5)

    monkeypatch.setattr(ce, "find_previews", hang)
    monkeypatch.setattr(ce, "_DEADLINE_S", 0.01)
    assert _reason("/nowhere.flac") == ""


def test_without_ffmpeg_nothing_is_asked(web, monkeypatch) -> None:
    monkeypatch.setattr(ce.shutil, "which", lambda _name: None)

    assert _reason("/nowhere.flac") == ""
    assert web["asked"] == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_ffmpeg_decodes_to_mono_floats(tmp_path) -> None:
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(44100)
        out.writeframes(b"\x00\x10" * 2 * 44100)

    pcm = asyncio.run(ce.decode_mono_async(str(path)))
    broken = tmp_path / "broken.flac"
    broken.write_bytes(b"not audio")

    assert pcm is not None
    assert abs(len(pcm) - RATE) < 100
    assert asyncio.run(ce.decode_mono_async(str(broken))) is None
