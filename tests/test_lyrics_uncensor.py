"""core/lyrics_uncensor.py, and the step of the fetch that uses it.

Every line of text here is invented.
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from mornye.core import lyrics as L
from mornye.core.lyrics_uncensor import count_masks, restore

CLEAR = (
    "[00:01.00]The lantern keeper said fuck the foggy harbour\n[00:05.00]Paint it blue"
)


@pytest.mark.parametrize(
    "mask, word",
    [
        ("f**k", "fuck"),
        ("f*ck", "fuck"),
        ("f***", "fuck"),
        ("f--k", "fuck"),
        ("f__k", "fuck"),
        ("**ck", "duck"),
        ("motherf***er", "motherfucker"),
        ("ni**as", "niggas"),
        ("s***'s", "shit's"),
        ("f**kin'", "fuckin'"),
        ("F**k", "Fuck"),
        ("F**K", "FUCK"),
    ],
)
def test_mask_shapes_are_restored(mask: str, word: str) -> None:
    text = f"the keeper said {mask} the harbour"
    source = f"The keeper said, {word.lower()} the harbour!"
    assert count_masks(text) == 1
    assert restore(text, [source]) == (f"the keeper said {word} the harbour", 0)


@pytest.mark.parametrize(
    "text",
    [
        "*laughs* we paint the harbour",
        "*soft chorus* we paint the harbour",
        "**chorus** we paint the harbour",
        "we paint the harbour*",
        "a well-known blue-green harbour",
        "we waited -- nobody came",
        "we waited--nobody came",
        "* * *",
        "***",
        "[00:01.00]<00:01.00>plain <00:01.50>words",
    ],
)
def test_what_is_not_a_mask(text: str) -> None:
    assert count_masks(text) == 0
    assert restore(text, ["we paint the harbour"]) == (text, 0)


def test_only_the_masked_word_changes() -> None:
    text = "[00:01.00]The lantern keeper said  f**k, the FOGGY harbour!\r\n[00:05.00]ok"
    assert restore(text, [CLEAR]) == (text.replace("f**k", "fuck"), 0)


@pytest.mark.parametrize(
    "text",
    [
        "[00:01.00]<00:01.00>keeper <00:01.40>said <00:01.80>f**k<00:02.00> "
        "<00:02.10>the <00:02.50>foggy",
        "[00:01.00]v1: <00:01.00>keeper <00:01.40>said <00:01.80>f**k "
        "<00:02.10>the <00:02.50>foggy",
    ],
)
def test_word_tags_stay(text: str) -> None:
    assert restore(text, [CLEAR]) == (text.replace("f**k", "fuck"), 0)


def test_a_source_with_word_tags_and_other_line_breaks() -> None:
    source = "[00:01.00]<00:01.00>keeper <00:01.40>said\n[00:02.00]<00:02.00>fuck <00:02.40>the"
    assert restore("keeper said f**k the", [source]) == ("keeper said fuck the", 0)


@pytest.mark.parametrize(
    "text, source",
    [
        # The visible letters do not fit.
        ("keeper said f**k the harbour", "keeper said duck the harbour"),
        # A different line of the song.
        ("keeper said f**k the harbour", "my sister found fish in buckets"),
        ("keeper said f**k the harbour", "nobody said fun was free"),
        # The source is censored too.
        ("keeper said f**k the harbour", "keeper said f*** the harbour"),
        # Fully masked without enough around it.
        ("the **** sang", "the gull sang"),
        ("**** sang loud", "gull sang loud"),
        ("saw a ****", "we saw a gull"),
    ],
)
def test_in_doubt_the_mask_stays(text: str, source: str) -> None:
    assert restore(text, [source]) == (text, 1)


def test_a_fully_masked_word_with_context_on_both_sides() -> None:
    text = "then the old **** sang loud"
    source = "then the old gull sang loud"
    assert restore(text, [source]) == (text, 1)  # one copy is not enough
    assert restore(text, [source, source]) == (source, 0)


def test_a_fully_masked_word_at_a_line_edge() -> None:
    sources = ["gull sang across the bay"] * 2
    assert restore("**** sang across the bay", sources) == (
        "Gull sang across the bay",
        0,
    )


def test_conflicting_sources_leave_the_mask() -> None:
    text = "keeper said f**k the harbour"
    sources = ["keeper said fork the harbour", "keeper said fink the harbour"]
    assert restore(text, sources) == (text, 1)


def test_the_closer_context_beats_a_weaker_one() -> None:
    used: set[int] = set()
    out = restore(
        "old keeper said f**k the foggy harbour",
        [
            "they said fork the thing",
            "old keeper said fuck the foggy harbour",
        ],
        used,
    )
    assert out == ("old keeper said fuck the foggy harbour", 0)
    assert used == {1}


def test_two_masks_side_by_side() -> None:
    assert restore("we never f**k s*** up here", ["we never fuck shit up here"]) == (
        "we never fuck shit up here",
        0,
    )


@pytest.mark.parametrize("lines, left", [(300, 0), (3000, 3000)])
def test_long_lyrics_stay_quick(lines: int, left: int) -> None:
    masked = "\n".join(f"line {i} the keeper said f**k the tide" for i in range(lines))
    start = time.monotonic()
    assert restore(masked, [masked.replace("f**k", "fuck")])[1] == left
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "mask, word",
    [("s**t", "shoot"), ("a**", "act"), ("f***", "flying"), ("b****", "beautiful")],
)
def test_one_source_is_not_enough_for_a_loose_fit(mask: str, word: str) -> None:
    text = f"the keeper said {mask} the harbour"
    source = f"the keeper said {word} the harbour"
    assert restore(text, [source]) == (text, 1)
    assert restore(text, [source, source]) == (source, 0)


@pytest.mark.parametrize("accented", ["cabro\u0301n", "cabr\u00f3n"])
def test_decomposed_accents(accented: str) -> None:
    source = f"yo soy un {accented} amigo"
    nfc = "cabr\u00f3n"
    assert restore("yo soy un c**** amigo", [source, source + " x"]) == (
        f"yo soy un {nfc} amigo",
        0,
    )
    # A decomposed user text matches and keeps its own bytes elsewhere.
    text = "nin\u0303o c**** amigo"
    assert restore(text, ["ni\u00f1o cabr\u00f3n amigo"] * 2) == (
        f"nin\u0303o {nfc} amigo",
        0,
    )


# --- the fetch ---------------------------------------------------------------

CENSORED = "[00:01.00]The keeper said f**k the harbour"
OPEN = "[00:02.00]The keeper said fuck the harbour"


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    monkeypatch.setattr(L, "get_cached_response", lambda *a, **k: None)
    monkeypatch.setattr(L, "put_cached_response", lambda *a, **k: None)


def _providers(monkeypatch, answers: dict[str, str | Exception]) -> list[str]:
    calls: list[str] = []

    def make(name: str, answer: str | Exception):
        async def fetch(_ctx):
            calls.append(name)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return fetch

    monkeypatch.setattr(
        L, "_PROVIDER_MAP", {name: make(name, a) for name, a in answers.items()}
    )
    return calls


def _fetch(providers, title="Harbour", album=""):
    return asyncio.run(
        L.fetch_lyrics_async(title, "Nobody", album, providers=providers)
    )


def test_a_listed_source_is_used_and_nothing_else_asked(monkeypatch, caplog) -> None:
    calls = _providers(
        monkeypatch,
        {"apple": "", "lrclib": CENSORED, "genius": OPEN, "binilyrics": OPEN},
    )
    with caplog.at_level(logging.DEBUG, logger=L.__name__):
        text, provider = _fetch(["lrclib", "genius"])

    assert provider == "lrclib"
    assert text.endswith("[00:01.00]The keeper said fuck the harbour")
    assert sorted(calls) == ["genius", "lrclib"]
    assert "Restored 1 of 1 censored words from genius" in caplog.text
    assert "fuck" not in caplog.text


def test_unlisted_built_ins_are_the_fallback(monkeypatch) -> None:
    calls = _providers(
        monkeypatch,
        {"apple": "", "lrclib": CENSORED, "binilyrics": OPEN, "genius": OPEN},
    )
    text, provider = _fetch(["lrclib"])

    assert provider == "lrclib"
    assert "said fuck the" in text
    assert sorted(calls) == ["apple", "binilyrics", "lrclib"]


def test_no_masks_means_no_extra_calls(monkeypatch) -> None:
    calls = _providers(monkeypatch, {"apple": OPEN, "lrclib": OPEN, "binilyrics": ""})
    _fetch(["lrclib"])
    assert calls == ["lrclib"]


def test_a_provider_error_leaves_the_lyrics(monkeypatch) -> None:
    _providers(
        monkeypatch,
        {"lrclib": CENSORED, "apple": RuntimeError("down"), "binilyrics": ""},
    )
    text, provider = _fetch(["lrclib"])
    assert provider == "lrclib"
    assert text.endswith(CENSORED)


def test_a_failing_restore_leaves_the_lyrics(monkeypatch) -> None:
    def explode(*_a):
        raise ValueError("boom")

    monkeypatch.setattr(L, "restore", explode)
    _providers(monkeypatch, {"lrclib": CENSORED, "apple": OPEN, "binilyrics": ""})
    assert _fetch(["lrclib"])[0].endswith(CENSORED)


def test_a_slow_source_is_not_waited_for(monkeypatch) -> None:
    async def slow(_ctx):
        await asyncio.sleep(30)
        return OPEN

    _providers(monkeypatch, {"lrclib": CENSORED})
    L._PROVIDER_MAP["genius"] = slow
    monkeypatch.setattr(L, "_UNCENSOR_WAIT_S", 0.05)
    assert _fetch(["lrclib", "genius"])[0].endswith(CENSORED)


@pytest.mark.parametrize(
    "title, album",
    [
        ("Harbour (Clean)", ""),
        ("Harbour - Radio Clean", ""),
        ("Harbour", "Tides (Clean Version)"),
        ("Harbour [Censored]", ""),
    ],
)
def test_clean_editions_stay_censored(monkeypatch, title, album) -> None:
    calls = _providers(monkeypatch, {"lrclib": CENSORED, "apple": OPEN})
    assert _fetch(["lrclib"], title, album)[0].endswith(CENSORED)
    assert calls == ["lrclib"]


def test_no_providers_asks_nothing(monkeypatch) -> None:
    calls = _providers(monkeypatch, {"apple": OPEN, "lrclib": OPEN})
    assert _fetch([]) == ("", "")
    assert calls == []


def test_an_answer_with_broken_timing_is_skipped_but_still_a_source(
    monkeypatch,
) -> None:
    piled = "\n".join(
        ["[00:09.00]The keeper said fuck the harbour"] + ["[00:09.00]more"] * 4
    )
    _providers(
        monkeypatch,
        {"apple": piled, "lrclib": CENSORED, "binilyrics": ""},
    )
    text, provider = _fetch(["apple", "lrclib"])
    assert provider == "lrclib"
    assert "said fuck the" in text


def test_a_late_first_line_is_not_skipped_by_the_fetch(monkeypatch) -> None:
    _providers(monkeypatch, {"lrclib": "[03:00.00]after a long intro"})
    text, _ = asyncio.run(
        L.fetch_lyrics_async("S", "A", duration_s=200, providers=["lrclib"])
    )
    assert text.endswith("after a long intro")


def test_a_double_hyphen_between_words_is_not_a_mask():
    for text in ("no--no", "uh--huh yeah", "I--I know", "rock--n--roll", "wait--what"):
        assert count_masks(text) == 0, text
    assert count_masks("f--k this s--t") == 2


def test_the_same_text_from_one_provider_counts_once(monkeypatch) -> None:
    loose = "[00:02.00]The keeper said shoot the harbour"
    masked = "[00:01.00]The keeper said s**t the harbour"
    _providers(monkeypatch, {"lrclib": masked, "genius": loose})
    assert "s**t" in _fetch(["lrclib", "genius", "genius"])[0]


def test_two_providers_with_one_text_agree(monkeypatch) -> None:
    loose = "[00:02.00]The keeper said shoot the harbour"
    masked = "[00:01.00]The keeper said s**t the harbour"
    _providers(monkeypatch, {"lrclib": masked, "genius": loose, "apple": loose})
    assert "said shoot the" in _fetch(["lrclib", "genius"])[0]
