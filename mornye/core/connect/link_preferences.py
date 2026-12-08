"""core/connect/link_preferences.py — preference sync over Link.

The phone app's preference sync (link_sound_sync_protocol.dart, groups
``profile`` and ``app``), answered by this computer as the Flutter desktop
answers it, while the matching switch on the Link page is on (both off until
turned on):

- ``POST /mornye/v1/preferences/profile``: the profile's ``name`` and
  ``photo``. The picture's PNG travels beside the items, only when the
  receiver lacks it (``"photo": {"sha256", "png": base64}``); when a phone's
  newer picture comes without its bytes this computer leaves that item out of
  the merge and answers ``"resend": true``.
- ``POST /mornye/v1/preferences/app``: the app settings in ``APP_KEYS``
  (language, lyrics translation, skip intervals, autoplay...). This computer
  keeps every one of them so they reach the account's other phones, and its
  own pages use the ones they have (the lyrics translation language).
- ``POST /mornye/v1/preferences``: EQ presets, sound settings and per-song
  lyric offsets. ``link_sound_preferences`` keeps and forwards these items,
  including settings this computer's player cannot apply.

Body ``{"device": sync id, "items": [Item]}``; reply ``{"device": this
computer's sync id, "items": [every Item held after the merge]}``. Item:
``{"kind", "key", "updatedMs", "origin", "deleted", "data"}``. Last writer
wins per (kind, key) by ``updatedMs``, ties by the greater ``origin``. A
change here, or a phone's change applied here, reaches the connected phones
as ``{"type": "preferences.changed", "scope": "profile" | "app"}``.

A local edit (the profile on the Link page) gets a stamp at least one
millisecond after the version it replaces, so clock skew cannot hide it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import re
import secrets
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeGuard

from .model import CommandError
from .link_sound_preferences import LinkSoundPreferences

logger = logging.getLogger(__name__)

STATE_FILE = "preferences_sync.json"
PHOTO_FILE = "profile.png"
MESSAGE = "preferences.changed"
PAGE_EVENT = "app_link_preferences_changed"

#: Link op → group, and each group's only item kind.
OPS = {"preferences/profile": "profile", "preferences/app": "app"}
KINDS = {"profile": "profile", "app": "appSetting"}

MAX_ITEMS = 1000
MAX_TOMBSTONES = 300
MAX_NAME = 50
MAX_PHOTO_BYTES = 2 << 20
MAX_PHOTO_SIDE = 1024
_PNG = b"\x89PNG\r\n\x1a\n"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_LOCALE = re.compile(r"^(system|[a-z]{2,3}(_[A-Za-z]{2,4})?)$")
_NAME_ID = "profile\x00name"
_PHOTO_ID = "profile\x00photo"

#: Skip intervals the phone offers (skipIntervalChoices).
SKIP_CHOICES = (5, 10, 15, 30, 45, 60)
APP_TEXT = ("locale", "lyricsTranslationLanguage", "lyricsTranslationSecondLanguage")
APP_SWITCHES = (
    "lyricsAutoTranslate",
    "lyricsRomanize",
    "lyricsRomanizedMainLine",
    "lyricsPreferBestTiming",
    "playerShowTranslation",
    "playerShowPronunciation",
    "resumeRewind",
    "queueNoDuplicates",
    "autoplay",
    "autoplayPersonalization",
)
APP_KEYS = (
    *APP_TEXT,
    *APP_SWITCHES,
    "skipBackSeconds",
    "skipForwardSeconds",
    "autoplayRandomness",
)


def now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any) -> TypeGuard[int | float]:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def app_setting_value(key: str, value: Any) -> Any:
    """`value` for app setting `key` as the phone stores it, or None."""
    if key == "locale":
        return value if isinstance(value, str) and _LOCALE.match(value) else None
    if key in ("lyricsTranslationLanguage", "lyricsTranslationSecondLanguage"):
        if isinstance(value, str) and len(value.strip()) <= 16:
            return value.strip()
        return None
    if key in ("skipBackSeconds", "skipForwardSeconds"):
        return int(value) if _number(value) and value in SKIP_CHOICES else None
    if key == "autoplayRandomness":
        return min(1.0, max(0.0, float(value))) if _number(value) else None
    if key in APP_SWITCHES:
        return value if isinstance(value, bool) else None
    return None


def is_profile_png(data: bytes) -> bool:
    """A PNG no larger than a profile picture (2 MB, 1024 px a side)."""
    if not (24 <= len(data) <= MAX_PHOTO_BYTES) or not data.startswith(_PNG):
        return False
    _length, chunk, width, height = struct.unpack(">I4sII", data[8:24])
    return (
        chunk == b"IHDR"
        and 0 < width <= MAX_PHOTO_SIDE
        and 0 < height <= MAX_PHOTO_SIDE
    )


def _canonical(value: Any) -> str:
    """A stable text form for comparing two copies (numbers as floats)."""

    def norm(v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k): norm(v[k]) for k in v}
        if isinstance(v, list):
            return [norm(x) for x in v]
        if _number(v):
            return float(v)
        return v

    return json.dumps(norm(value), sort_keys=True)


def parse_item(raw: Any, fallback_origin: str | None = None) -> dict[str, Any] | None:
    """A normalized item, or None for anything this computer cannot use."""
    if not isinstance(raw, dict):
        return None
    origin = raw.get("origin")
    if not (isinstance(origin, str) and origin.strip()):
        origin = fallback_origin
    updated = raw.get("updatedMs")
    if not origin or not _number(updated) or updated < 0:
        return None
    deleted = raw.get("deleted") is True
    data = raw.get("data")
    if not isinstance(data, dict):
        data = {}
    kind, key = raw.get("kind"), raw.get("key")
    out: dict[str, Any] | None = None
    if kind == "profile" and key == "name":
        value = data.get("value")
        if deleted or not isinstance(value, str) or len(value.strip()) > MAX_NAME:
            return None
        out = {"value": value.strip()}
    elif kind == "profile" and key == "photo":
        if not deleted:
            digest, size = data.get("sha256"), data.get("size")
            if (
                not isinstance(digest, str)
                or not _SHA256.match(digest)
                or isinstance(size, bool)
                or not isinstance(size, int)
                or not 0 < size <= MAX_PHOTO_BYTES
            ):
                return None
            out = {"sha256": digest, "size": size}
    elif kind == "appSetting" and key in APP_KEYS:
        value = None if deleted else app_setting_value(key, data.get("value"))
        if value is None:
            return None
        out = {"value": value}
    else:
        return None
    item: dict[str, Any] = {
        "kind": kind,
        "key": key,
        "updatedMs": int(updated),
        "origin": origin,
        "deleted": deleted,
    }
    if not deleted:
        item["data"] = out
    return item


def wins_over(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether version `a` replaces `b`: later stamp, ties by greater origin."""
    return a["updatedMs"] > b["updatedMs"] or (
        a["updatedMs"] == b["updatedMs"] and a["origin"] > b["origin"]
    )


def _id(item: dict[str, Any]) -> str:
    return f"{item['kind']}\x00{item['key']}"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LinkPreferences:
    """Both groups' state on this computer; one per Link server.

    ``send(device_id, message)`` writes a frame to a phone; ``connected()``
    lists the phones with a socket; ``notify_pages(group)`` tells the pages.
    """

    def __init__(
        self,
        directory: Path,
        send: Callable[[str, dict[str, Any]], None] = lambda d, m: None,
        connected: Callable[[], list[str]] = list,
        notify_pages: Callable[[str], None] = lambda group: None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.dir = directory
        self._send = send
        self._connected = connected
        self._notify_pages = notify_pages
        self._clock = clock
        self._lock = threading.RLock()
        self._state = self._load()
        self.sound = LinkSoundPreferences(directory, send, connected)

    # -- state ----------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "device": "",
            **{g: {"enabled": False, "items": {}, "local": {}} for g in KINDS},
        }
        try:
            raw = json.loads((self.dir / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            if isinstance(raw.get("device"), str):
                state["device"] = raw["device"]
            for group, kind in KINDS.items():
                saved = raw.get(group)
                if not isinstance(saved, dict):
                    continue
                state[group]["enabled"] = saved.get("enabled") is True
                for entry in saved.get("items") or []:
                    item = parse_item(entry)
                    if item and item["kind"] == kind:
                        state[group]["items"][_id(item)] = item
                if isinstance(saved.get("local"), dict):
                    state[group]["local"] = saved["local"]
        if not state["device"]:
            state["device"] = secrets.token_hex(16)
        return state

    def _save(self) -> None:
        out: dict[str, Any] = {"device": self._state["device"]}
        for group in KINDS:
            g = self._state[group]
            out[group] = {
                "enabled": g["enabled"],
                "items": list(g["items"].values()),
                "local": g["local"],
            }
        path = self.dir / STATE_FILE
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            logger.warning("[link] could not save the sync state", exc_info=True)

    @property
    def device(self) -> str:
        return self._state["device"]

    def photo_bytes(self) -> bytes | None:
        try:
            data = (self.dir / PHOTO_FILE).read_bytes()
        except OSError:
            return None
        return data if is_profile_png(data) else None

    def _held(self, group: str) -> dict[str, dict[str, Any]]:
        """What this computer holds now, by item id → data."""
        local = self._state[group]["local"]
        if group == "profile":
            held: dict[str, dict[str, Any]] = {
                _NAME_ID: {"value": str(local.get("name") or "")}
            }
            photo = self.photo_bytes()
            if photo is not None:
                held[_PHOTO_ID] = {"sha256": _sha(photo), "size": len(photo)}
            return held
        return {
            f"appSetting\x00{k}": {"value": v}
            for k, v in local.items()
            if k in APP_KEYS and app_setting_value(k, v) is not None
        }

    def _stamp(self, previous: dict[str, Any] | None) -> int:
        return max(self._clock(), (previous["updatedMs"] if previous else -1) + 1)

    def _capture(self, group: str) -> int:
        """Stamps this computer's own edits; returns how many it found."""
        items = self._state[group]["items"]
        held = self._held(group)
        captured = 0
        for item_id, data in held.items():
            current = items.get(item_id)
            if (
                current
                and not current["deleted"]
                and _canonical(current.get("data")) == _canonical(data)
            ):
                continue
            # The empty name nobody ever set is not an edit.
            if current is None and item_id == _NAME_ID and not data["value"]:
                continue
            kind, key = item_id.split("\x00", 1)
            items[item_id] = {
                "kind": kind,
                "key": key,
                "updatedMs": self._stamp(current),
                "origin": self.device,
                "deleted": False,
                "data": data,
            }
            captured += 1
        local = self._state[group]["local"]
        photo = items.get(_PHOTO_ID)
        if group == "profile" and local.pop("photoRemoved", False):
            if photo and not photo["deleted"] and _PHOTO_ID not in held:
                items[_PHOTO_ID] = {
                    "kind": "profile",
                    "key": "photo",
                    "updatedMs": self._stamp(photo),
                    "origin": self.device,
                    "deleted": True,
                }
                captured += 1
        return captured

    def _apply(
        self, group: str, winners: list[dict[str, Any]], staged: bytes | None
    ) -> None:
        local = self._state[group]["local"]
        for item in winners:
            if group == "app":
                local[item["key"]] = item["data"]["value"]
            elif item["key"] == "name":
                local["name"] = item["data"]["value"]
            elif item["deleted"]:
                (self.dir / PHOTO_FILE).unlink(missing_ok=True)
            elif staged is not None and _sha(staged) == item["data"]["sha256"]:
                self.dir.mkdir(parents=True, exist_ok=True)
                (self.dir / PHOTO_FILE).write_bytes(staged)

    def _prune(self, group: str) -> None:
        items = self._state[group]["items"]
        dead = sorted(
            (i for i in items.values() if i["deleted"]), key=lambda i: i["updatedMs"]
        )
        for item in dead[: max(0, len(dead) - MAX_TOMBSTONES)]:
            items.pop(_id(item), None)

    # -- the Link op -----------------------------------------------------------

    @staticmethod
    def handles(op: str) -> bool:
        return op in OPS

    def op(
        self, op: str, method: str, args: dict[str, Any], device_id: str = ""
    ) -> dict[str, Any]:
        if op == "preferences":
            return self.sound.op(method, args, device_id)
        group = OPS.get(op)
        if group is None:
            raise CommandError("not_found", f"No such op: {op}")
        if method != "POST":
            raise CommandError("invalid", f"{op} takes POST")
        if not self._state[group]["enabled"]:
            what = "Profile" if group == "profile" else "Settings"
            raise CommandError("not_found", f"{what} sync is off on this computer")
        return self.exchange(group, args)

    def exchange(self, group: str, args: dict[str, Any]) -> dict[str, Any]:
        """Merges a phone's items; returns every item held after the merge."""
        raw = args.get("items")
        if not isinstance(raw, list):
            raise CommandError("invalid", "items must be a list")
        if len(raw) > MAX_ITEMS:
            raise CommandError("invalid", "Too many items in one request")
        sender = args.get("device") if isinstance(args.get("device"), str) else None
        kind = KINDS[group]
        theirs = [
            i for i in (parse_item(r, sender) for r in raw) if i and i["kind"] == kind
        ]
        with self._lock:
            items = self._state[group]["items"]
            captured = self._capture(group)
            staged: bytes | None = None
            resend = False
            if group == "profile":
                theirs, staged, resend = self._receive_photo(args, theirs)
            winners = []
            for item in theirs:
                current = items.get(_id(item))
                if current is not None and not wins_over(item, current):
                    continue
                items[_id(item)] = item
                # A tombstone for something never held here changes nothing.
                if item["deleted"] and current is None:
                    continue
                winners.append(item)
            if winners:
                self._apply(group, winners, staged)
            self._prune(group)
            if captured or winners:
                self._save()
            reply: dict[str, Any] = {
                "device": self.device,
                "items": list(items.values()),
            }
            if resend:
                reply["resend"] = True
            elif group == "profile":
                reply.update(self._attach_photo(theirs))
        if winners:
            self._notify_pages(group)
        if captured or winners:
            self.changed(group)
        return reply

    def _receive_photo(
        self, args: dict[str, Any], theirs: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], bytes | None, bool]:
        incoming = next((i for i in theirs if i["key"] == "photo"), None)
        if incoming is None or incoming["deleted"]:
            return theirs, None, False
        current = self._state["profile"]["items"].get(_PHOTO_ID)
        # A version that loses here needs no bytes.
        if current is not None and not wins_over(incoming, current):
            return theirs, None, False
        digest = incoming["data"]["sha256"]
        mine = self.photo_bytes()
        if mine is not None and _sha(mine) == digest:
            return theirs, None, False
        sent = args.get("photo")
        png = sent.get("png") if isinstance(sent, dict) else None
        if isinstance(png, str) and len(png) <= MAX_PHOTO_BYTES * 4 // 3 + 4:
            try:
                data = base64.b64decode(png, validate=True)
            except (binascii.Error, ValueError):
                data = b""
            if is_profile_png(data) and _sha(data) == digest:
                return theirs, data, False
        # Merged without the picture; the phone sends again with its bytes.
        return [i for i in theirs if i["key"] != "photo"], None, True

    def _attach_photo(self, theirs: list[dict[str, Any]]) -> dict[str, Any]:
        held = self._state["profile"]["items"].get(_PHOTO_ID)
        if not held or held["deleted"]:
            return {}
        other = next((i for i in theirs if i["key"] == "photo"), None)
        digest = held["data"]["sha256"]
        if other and not other["deleted"] and other["data"]["sha256"] == digest:
            return {}
        photo = self.photo_bytes()
        if photo is None or _sha(photo) != digest:
            return {}
        return {
            "photo": {"sha256": digest, "png": base64.b64encode(photo).decode("ascii")}
        }

    def changed(self, group: str) -> None:
        """Tells the connected phones to sync `group` again."""
        if not self._state[group]["enabled"]:
            return
        message = {"type": MESSAGE, "scope": group}
        for device_id in self._connected():
            try:
                self._send(device_id, message)
            except Exception:
                logger.debug("[link] could not tell %s", device_id, exc_info=True)

    # -- the Link page -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._lock:
            photo = self.photo_bytes()
            return {
                "syncProfile": self._state["profile"]["enabled"],
                "syncSettings": self._state["app"]["enabled"],
                "profile": {
                    "name": str(self._state["profile"]["local"].get("name") or ""),
                    "photo": (
                        "data:image/png;base64," + base64.b64encode(photo).decode()
                        if photo
                        else ""
                    ),
                },
                "settings": {
                    k: v
                    for k, v in self._state["app"]["local"].items()
                    if k in APP_KEYS
                },
            }

    def set_enabled(self, group: str, on: bool) -> dict[str, Any]:
        if group not in KINDS:
            raise ValueError(f"Unknown group: {group}")
        with self._lock:
            self._state[group]["enabled"] = bool(on)
            if on:
                self._capture(group)
            self._save()
        if on:
            self.changed(group)
        return self.status()

    def set_profile(
        self,
        name: str | None = None,
        photo_png: bytes | None = None,
        remove_photo: bool = False,
    ) -> dict[str, Any]:
        """This computer's own profile edit, sent on to the phones."""
        with self._lock:
            local = self._state["profile"]["local"]
            if name is not None:
                name = str(name).strip()
                if len(name) > MAX_NAME:
                    raise ValueError(f"A name has at most {MAX_NAME} characters.")
                local["name"] = name
            if photo_png is not None:
                if not is_profile_png(photo_png):
                    raise ValueError(
                        "The picture must be a PNG of at most 1024 pixels a side."
                    )
                self.dir.mkdir(parents=True, exist_ok=True)
                (self.dir / PHOTO_FILE).write_bytes(photo_png)
                local.pop("photoRemoved", None)
            elif remove_photo:
                (self.dir / PHOTO_FILE).unlink(missing_ok=True)
                local["photoRemoved"] = True
            captured = self._capture("profile")
            self._save()
        if captured:
            self.changed("profile")
        return self.status()

    def set_app_setting(self, key: str, value: Any) -> dict[str, Any]:
        """One of the synced settings, edited on this computer."""
        normalized = app_setting_value(key, value)
        if normalized is None:
            raise ValueError(f"Not a synced setting: {key}")
        with self._lock:
            self._state["app"]["local"][key] = normalized
            captured = self._capture("app")
            self._save()
        if captured:
            self.changed("app")
        return self.status()
