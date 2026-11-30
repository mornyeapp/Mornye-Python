"""catalog_quality.py — Whether a service's own track metadata promises Hi-Res.

Qobuz and TIDAL say what quality a track has in the metadata their
extensions already fetch while matching (``prepared_context.raw_track``).
With quality fallback off and Hi-Res requested, a track the catalogue
explicitly lists at 16-bit can be turned down before its file is
downloaded only for the engine to delete it.

The answer is three-valued and deliberately cautious: only an explicit
16-bit listing is False. Anything missing or ambiguous is None, and the
download goes ahead with the file itself checked afterwards, as before.
"""

from __future__ import annotations

import re
from typing import Any


def _number(value: Any) -> float:
    try:
        return max(float(value or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


def service_of(provider_name: str) -> str:
    """``"qobuz"`` for ``ext:qobuz-web``, ``"tidal"`` for ``tidal``, …"""
    name = str(provider_name or "").lower().removeprefix("ext:")
    return re.sub(r"[-_](?:web|py|native)$", "", name)


def _qobuz_hires(track: dict) -> bool | None:
    depth = int(_number(track.get("maximum_bit_depth")))
    if depth:
        return depth > 16
    # A missing depth with a positive flag is still a promise; a False flag
    # alone is not a 16-bit listing (Qobuz leaves it unset on many tracks).
    if track.get("hires") is True or track.get("hires_streamable") is True:
        return True
    return None


def _tidal_hires(track: dict) -> bool | None:
    meta = track.get("mediaMetadata")
    raw_tags = meta.get("tags") if isinstance(meta, dict) else None
    tags = (
        {str(t or "").upper() for t in raw_tags}
        if isinstance(raw_tags, list)
        else set()
    )
    quality = str(track.get("audioQuality") or "").upper()

    if quality == "HI_RES_LOSSLESS" or tags & {"HIRES_LOSSLESS", "HI_RES_LOSSLESS"}:
        return True
    # "HI_RES" is TIDAL's name for MQA. Since TIDAL dropped MQA those tracks
    # stream as 16-bit FLAC, but the listing can lag: neither a promise nor
    # a refusal, so the file decides.
    if quality == "HI_RES" or "MQA" in tags:
        return None
    if quality in ("LOSSLESS", "HIGH", "LOW") or "LOSSLESS" in tags:
        return False
    return None


def metadata_hires(service: str, track: Any) -> bool | None:
    """True / False when `service`'s metadata for `track` says Hi-Res or
    explicitly not; None when it does not say, or for any other service."""
    if not isinstance(track, dict):
        return None
    if service == "qobuz":
        return _qobuz_hires(track)
    if service == "tidal":
        return _tidal_hires(track)
    return None


def describe_listing(service: str, track: dict) -> str:
    """What the catalogue lists, in a few words, for a log line."""
    if service == "qobuz":
        depth = int(_number(track.get("maximum_bit_depth")))
        rate = _number(track.get("maximum_sampling_rate"))
        if depth:
            return f"{depth}-bit/{rate:g} kHz" if rate else f"{depth}-bit"
    if service == "tidal":
        quality = str(track.get("audioQuality") or "").upper()
        if quality:
            return quality
    return "no Hi-Res"
