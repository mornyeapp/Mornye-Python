"""Validation for `patch_settings`: the settings the page may change one at a
time, and what each one accepts. `save_settings` is not affected."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from .quality import _CANONICAL
from .transcode import normalize_bitrate, normalize_transcode_format

MAX_DELAY_S = 3600.0

Validator = Callable[[Any], Any]


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("Must be true or false.")
    return value


def _number(value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Must be a number.")
    # Also turns NaN and infinity down, and integers too big for a float.
    if not low <= value <= high:
        raise ValueError(f"Must be between {low:g} and {high:g}.")
    return value


def _int(low: int, high: int) -> Validator:
    def check(value: Any) -> int:
        number = _number(value, low, high)
        if number != int(number):
            raise ValueError("Must be a whole number.")
        return int(number)

    return check


def _delay(value: Any) -> float:
    return float(_number(value, 0, MAX_DELAY_S))


def _text(limit: int = 500, *, empty: bool = True) -> Validator:
    def check(value: Any) -> str:
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError(f"Must be text of at most {limit} characters.")
        if not empty and not value.strip():
            raise ValueError("Cannot be empty.")
        return value

    return check


def _optional(check: Validator) -> Validator:
    return lambda value: None if value is None else check(value)


def _one_of(choices: Sequence[str]) -> Validator:
    def check(value: Any) -> str:
        if value not in choices:
            raise ValueError(f"Must be one of: {', '.join(choices)}.")
        return value

    return check


def _names(*, empty: bool = True) -> Validator:
    def check(value: Any) -> list[str]:
        if (
            not isinstance(value, list)
            or len(value) > 100
            or not all(isinstance(v, str) and 0 < len(v) <= 100 for v in value)
        ):
            raise ValueError("Must be a list of names.")
        if not value and not empty:
            raise ValueError("Choose at least one.")
        return value

    return check


def _folders(value: Any) -> Any:
    if isinstance(value, list):
        return [_text(4096)(v) for v in value]
    return _text(20_000)(value)


def _quality_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and len(k) <= 100 and len(v) <= 100
        for k, v in value.items()
    ):
        raise ValueError("Must map a service to a quality.")
    return value


def _transcode(value: Any) -> str:
    text = _text(30, empty=False)(value)
    if text != "none":
        normalize_transcode_format(text)
    return text


def _bitrate(value: Any) -> str:
    text = normalize_bitrate(_text(30, empty=False)(value))
    match = re.fullmatch(r"(\d+)k", text)
    if not match or not 32 <= int(match[1]) <= 512:
        raise ValueError("Must be a bitrate from 32k to 512k.")
    return text


def _url(value: Any) -> str:
    text = _text(2048)(value).strip()
    if text and not text.startswith(("http://", "https://")):
        raise ValueError("Must be an http or https address.")
    return text


#: A conversion and the switch that keeps its originals: (setting, its default,
#: its "off" value, keep switch, its default). The defaults are the page's, for
#: a file that does not say.
_CONVERSIONS = (
    ("transcode_to", "none", "none", "transcode_keep_original", False),
    ("dolby_to_ac3", True, False, "dolby_ac3_keep_original", True),
)


def newly_deleting(before: dict, after: dict) -> dict[str, dict]:
    """The changes from `before` to `after` that start deleting originals:
    {the setting that does it: the values of the pair `before`}."""
    found = {}
    for key, default, off, keep, keep_default in _CONVERSIONS:
        was, now = (
            (s.get(key, default) != off, not s.get(keep, keep_default))
            for s in (before, after)
        )
        if all(now) and not all(was):
            found[keep if was[0] else key] = {
                key: before.get(key, default),
                keep: before.get(keep, keep_default),
            }
    return found


def schema(accents: Sequence[str], densities: Sequence[str]) -> dict[str, Validator]:
    """key -> validator. A validator returns the value to store or raises
    ValueError. `accents` and `densities` are MornyeAPI's own lists."""
    booleans = (
        "fallback_services",
        "ask_provider_before_download",
        "allow_fallback",
        "sound_enabled",
        "notification_sound",
        "lyrics",
        "apple_lyrics_word_by_word",
        "enrich_metadata",
        "save_animated_artwork",
        "use_track_numbers",
        "use_album_track_numbers",
        "use_artist_subfolders",
        "use_album_subfolders",
        "album_folder_year",
        "create_playlist_subfolders",
        "first_artist_only",
        "transcode_keep_original",
        "dolby_to_ac3",
        "dolby_ac3_keep_original",
        "verify_hires",
        "redownload_fake_hires",
        "check_clean_edits",
        "auto_rate_limit_cooldown",
        "player_off",
    )
    return {
        **{key: _bool for key in booleans},
        "services": _names(empty=False),
        "preferred_service": _optional(_text(100)),
        "quality": _one_of(tuple(_CANONICAL)),
        "lyrics_providers": _names(),
        "enrich_providers": _names(),
        "animated_artwork_api_url": _url,
        "filename_format": _text(300, empty=False),
        "library_scan_dirs": _folders,
        "artist_separator": _optional(_text(20)),
        "transcode_to": _transcode,
        "transcode_bitrate": _bitrate,
        # The limits of the fields in index.html.
        "track_max_retries": _int(0, 10),
        "max_concurrent_downloads": _int(1, 8),
        "loop": _optional(_int(0, 999)),
        "post_download_action": _one_of(("none", "open_folder", "notify", "command")),
        "post_download_command": _text(2000),
        "extension_quality": _quality_map,
        "acoustid_api_key": _text(200),
        "log_level": _one_of(("INFO", "DEBUG")),
        "metadata_delay_min_s": _delay,
        "metadata_delay_max_s": _delay,
        "provider_delay_min_s": _delay,
        "provider_delay_max_s": _delay,
        "network_destination_id": _text(200),
        "theme": _one_of(("auto", "light", "dark")),
        "accent": _one_of(tuple(accents)),
        "density": _one_of(tuple(densities)),
        "font": _text(300, empty=False),
        "start_page": _one_of(("home", "downloads", "last")),
        "preview_volume": _int(0, 100),
    }
