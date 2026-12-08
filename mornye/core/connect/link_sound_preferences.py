"""Hub storage for Link's portable sound settings.

This server keeps the phone's settings, including settings its own player
cannot apply, and forwards every winning item to its other paired devices.
"""

from __future__ import annotations

import json
import logging
import math
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .model import CommandError

logger = logging.getLogger(__name__)
STATE_FILE = "sound_preferences_sync.json"
MAX_ITEMS = 1000
MAX_TOMBSTONES = 300
MAX_ITEM_BYTES = 64_000
_SETTING_KEYS = {
    "playbackNormalizationPreamp",
    "playbackNormalizationMode",
    "autoMixDuration",
    "autoMixEffect",
    "autoMixSpeed",
    "autoMixPitch",
    "autoMixEcho",
    "autoMixLowPass",
    "autoMixMatching",
}


def _number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _round(value: int | float) -> int:
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def _setting(key: str, value: Any) -> Any:
    if key == "playbackNormalizationPreamp" and _number(value):
        return float(max(-15, min(6, _round(value))))
    if key == "playbackNormalizationMode" and isinstance(value, str):
        return "album" if value == "album" else "track"
    if key == "autoMixDuration" and _number(value):
        return max(3, min(60, _round(value))) if value > 0 else 0
    if (
        key == "autoMixEffect"
        and isinstance(value, str)
        and value
        in {
            "auto",
            "crossfade",
            "muffled",
            "echo",
            "pitch",
            "custom",
        }
    ):
        return value
    if key == "autoMixSpeed" and _number(value):
        return max(0.8, min(1.2, float(value)))
    if key == "autoMixPitch" and _number(value):
        return max(-6.0, min(6.0, float(value)))
    if key in {"autoMixEcho", "autoMixLowPass"} and isinstance(value, bool):
        return value
    if (
        key == "autoMixMatching"
        and isinstance(value, str)
        and value in {"standard", "more", "most"}
    ):
        return value
    return None


def parse_item(raw: Any, fallback_origin: str = "") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind, key = raw.get("kind"), raw.get("key")
    origin = raw.get("origin")
    updated = raw.get("updatedMs")
    if not isinstance(origin, str) or not origin.strip():
        origin = fallback_origin
    if (
        not isinstance(origin, str)
        or not origin.strip()
        or isinstance(updated, bool)
        or not isinstance(updated, (int, float))
        or not _number(updated)
        or updated < 0
        or updated > 9_000_000_000_000_000
        or not isinstance(key, str)
        or not key.strip()
    ):
        return None
    deleted = raw.get("deleted") is True
    data = raw.get("data")
    if kind == "eqPreset":
        key = key.strip()
        if len(key) > 80:
            return None
        if not deleted:
            settings = data.get("settings") if isinstance(data, dict) else None
            if not isinstance(settings, dict):
                return None
            data = {"settings": settings}
    elif kind == "setting":
        key = key.strip()
        if key not in _SETTING_KEYS or deleted:
            return None
        value = _setting(key, data.get("value") if isinstance(data, dict) else None)
        if value is None:
            return None
        data = {"value": value}
    elif kind == "songLyricOffset":
        key = key.strip().lower()
        if len(key) > 512 or "|" not in key or not key.split("|", 1)[0]:
            return None
        if not deleted:
            value = data.get("offsetMs") if isinstance(data, dict) else None
            if not isinstance(value, (int, float)) or not _number(value):
                return None
            offset = max(-2000, min(2000, _round(value)))
            if offset == 0:
                return None
            data = {"offsetMs": offset}
    else:
        return None
    item = {
        "kind": kind,
        "key": key,
        "updatedMs": int(updated),
        "origin": origin.strip(),
        "deleted": deleted,
    }
    if not deleted:
        try:
            encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            return None
        if len(encoded.encode("utf-8")) > MAX_ITEM_BYTES:
            return None
        item["data"] = data
    return item


def _item_id(item: dict[str, Any]) -> str:
    return f"{item['kind']}\0{item['key']}"


def _wins(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return a["updatedMs"] > b["updatedMs"] or (
        a["updatedMs"] == b["updatedMs"] and a["origin"] > b["origin"]
    )


class LinkSoundPreferences:
    def __init__(
        self,
        directory: Path,
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
    ) -> None:
        self.directory = directory
        self.send = send
        self.connected = connected
        self.lock = threading.RLock()
        self.device, self.items = self._load()

    def _load(self) -> tuple[str, dict[str, dict[str, Any]]]:
        try:
            raw = json.loads((self.directory / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        device = raw.get("device") if isinstance(raw, dict) else None
        device = device if isinstance(device, str) and device else secrets.token_hex(16)
        items: dict[str, dict[str, Any]] = {}
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            for entry in raw["items"]:
                item = parse_item(entry)
                if item is not None:
                    items[_item_id(item)] = item
        return device, items

    def _save(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / STATE_FILE
            temp = target.with_suffix(".tmp")
            temp.write_text(
                json.dumps({"device": self.device, "items": list(self.items.values())}),
                encoding="utf-8",
            )
            temp.replace(target)
        except OSError:
            logger.warning("[link] could not save sound sync state", exc_info=True)

    def op(self, method: str, args: dict[str, Any], device: str) -> dict[str, Any]:
        if method != "POST":
            raise CommandError("invalid", "preferences takes POST")
        raw = args.get("items")
        if not isinstance(raw, list):
            raise CommandError("invalid", "items must be a list")
        if len(raw) > MAX_ITEMS:
            raise CommandError("invalid", "Too many sound settings in one request")
        named = args.get("device")
        sender = named if isinstance(named, str) else device
        incoming = [item for value in raw if (item := parse_item(value, sender))]
        winners = []
        with self.lock:
            for item in incoming:
                identity = _item_id(item)
                current = self.items.get(identity)
                if current is not None and not _wins(item, current):
                    continue
                self.items[identity] = item
                winners.append(item)
            dead = sorted(
                (item for item in self.items.values() if item["deleted"]),
                key=lambda item: item["updatedMs"],
            )
            for item in dead[: max(0, len(dead) - MAX_TOMBSTONES)]:
                self.items.pop(_item_id(item), None)
            if winners:
                self._save()
            reply = {"device": self.device, "items": list(self.items.values())}
        if winners:
            for peer in self.connected():
                try:
                    self.send(peer, {"type": "preferences.changed"})
                except Exception:
                    logger.debug("[link] could not notify %s", peer, exc_info=True)
        return reply


__all__ = ["LinkSoundPreferences", "parse_item"]
