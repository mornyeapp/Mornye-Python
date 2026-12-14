"""catalog_quality.py — Whether a service's own track metadata promises Hi-Res.

Qobuz and TIDAL say what quality a track has in the metadata their
extensions already fetch while matching (``prepared_context.raw_track``).
With quality fallback off and Hi-Res requested, a track the catalogue
explicitly lists at 16-bit can be turned down before its file is
downloaded only for the engine to delete it.

When the raw track carries no listing, the ``quality`` object the
extension returns from checkAvailability() (the one the track list's
quality check shows) is read instead.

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


#: Raw-catalogue fields that carry a quality listing, per service. A raw
#: track with any of them is the listing; one without leaves the decision to
#: what the extension reports.
_LISTING_FIELDS = {
    "qobuz": ("maximum_bit_depth", "hires", "hires_streamable"),
    "tidal": ("audioQuality", "mediaMetadata"),
}

#: TIDAL's ``audio_quality`` labels (tidal-web's tidalAudioQualityLabel)
#: that are explicitly below Hi-Res. "MQA" and "24bit" are not refusals.
_TIDAL_LOW_LABELS = {"16BIT/44.1KHZ", "320KBPS", "96KBPS"}


def _label_hires(service: str, label: Any) -> bool | None:
    """The extension's ``audio_quality`` label: "16bit/44.1kHz", "24bit", …"""
    text = re.sub(r"\s+", "", str(label or "")).upper()
    if not text:
        return None
    if service == "qobuz":
        match = re.match(r"(\d+)BIT", text)
        return int(match.group(1)) > 16 if match else None
    if service == "tidal":
        if text in _TIDAL_LOW_LABELS:
            return False
        return True if text == "24BIT" else None
    return None


def _reported_hires(service: str, quality: dict) -> bool | None:
    """The ``quality`` object checkAvailability() returns: the same one the
    track list's quality check reads (core/track_quality.py)."""
    depth = int(_number(quality.get("max_bit_depth")))
    if depth:
        return depth > 16
    if service == "tidal" and str(quality.get("max_quality") or "").upper() == "MQA":
        return None
    label = _label_hires(service, quality.get("quality_label"))
    hires = quality.get("hires")
    flag = hires if isinstance(hires, bool) else None
    # A label and a flag that disagree are no listing to skip on.
    if None not in (label, flag) and label != flag:
        return None
    return flag if flag is not None else label


def availability_hires(service: str, avail: Any) -> tuple[bool | None, str]:
    """Hi-Res verdict, and a few words for the log, from a whole
    checkAvailability() answer.

    The raw catalogue track decides when it carries a listing: the
    extensions derive their ``quality`` object from it, and the host reads
    it more cautiously (TIDAL's MQA). Only a raw track without one, or none
    at all, leaves the verdict to the extension's ``quality`` object.
    """
    if service not in _LISTING_FIELDS or not isinstance(avail, dict):
        return None, ""
    context = avail.get("prepared_context")
    raw_track = context.get("raw_track") if isinstance(context, dict) else None
    if isinstance(raw_track, dict) and any(
        raw_track.get(field) is not None for field in _LISTING_FIELDS[service]
    ):
        return metadata_hires(service, raw_track), describe_listing(service, raw_track)

    quality = avail.get("quality")
    if not isinstance(quality, dict):
        return None, ""
    verdict = _reported_hires(service, quality)
    if verdict is not False:
        return verdict, ""
    depth = int(_number(quality.get("max_bit_depth")))
    listing = f"{depth}-bit" if depth else str(quality.get("quality_label") or "")
    if not listing and service == "tidal":
        listing = str(quality.get("max_quality") or "")
    return False, listing or "no Hi-Res"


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
