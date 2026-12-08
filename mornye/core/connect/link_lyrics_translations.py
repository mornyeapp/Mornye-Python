"""Relay completed lyric translations between paired Link phones."""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

HASH_RE = re.compile(r"^[0-9a-f]{64}$")
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
MAX_FRAME_BYTES = 128 * 1024
MAX_CACHE_ENTRIES = 50


def _valid_translation(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    source_hash = value.get("sourceHash")
    language = value.get("language")
    updated_ms = value.get("updatedMs")
    translations = value.get("translations")
    romanizations = value.get("romanizations", [])
    if (
        not isinstance(source_hash, str)
        or not HASH_RE.fullmatch(source_hash)
        or not isinstance(language, str)
        or not LANGUAGE_RE.fullmatch(language)
        or isinstance(updated_ms, bool)
        or not isinstance(updated_ms, int)
        or updated_ms < 0
    ):
        return None

    def valid_lines(lines: Any) -> bool:
        return (
            isinstance(lines, list)
            and len(lines) <= 2000
            and all(
                line is None or (isinstance(line, str) and len(line) <= 4000)
                for line in lines
            )
        )

    if not valid_lines(translations) or not valid_lines(romanizations):
        return None
    if not translations or all(line is None or not line for line in translations):
        return None
    if romanizations and len(romanizations) != len(translations):
        return None

    result: dict[str, Any] = {
        "sourceHash": source_hash,
        "language": language,
        "translations": translations,
        "romanizations": romanizations,
        "updatedMs": updated_ms,
    }
    for key, aligned_lines, texts in (
        ("alignments", value.get("alignments"), translations),
        ("romanizationAlignments", value.get("romanizationAlignments"), romanizations),
    ):
        if aligned_lines is None:
            continue
        if not isinstance(aligned_lines, list) or len(aligned_lines) != len(texts):
            return None
        if len(aligned_lines) > 2000:
            return None
        clean_lines: list[list[list[Any]]] = []
        for line_text, chunks in zip(texts, aligned_lines, strict=True):
            if not isinstance(chunks, list) or len(chunks) > 256:
                return None
            clean_chunks: list[list[Any]] = []
            previous = 0
            joined = ""
            for chunk in chunks:
                if (
                    not isinstance(chunk, list)
                    or len(chunk) != 2
                    or not isinstance(chunk[0], int)
                    or isinstance(chunk[0], bool)
                    or chunk[0] < previous
                    or chunk[0] >= 512
                    or not isinstance(chunk[1], str)
                    or not chunk[1]
                ):
                    return None
                previous = chunk[0]
                joined += chunk[1]
                if len(joined) > 4000:
                    return None
                clean_chunks.append([chunk[0], chunk[1]])
            if clean_chunks and joined != (line_text or ""):
                return None
            clean_lines.append(clean_chunks)
        result[key] = clean_lines
    try:
        if (
            len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
            > MAX_FRAME_BYTES
        ):
            return None
    except (TypeError, ValueError):
        return None
    return result


class LinkLyricsTranslations:
    """Keep a small recent cache and relay updates without echoing to sender."""

    def __init__(
        self,
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
    ) -> None:
        self._send = send
        self._connected = connected
        self._lock = threading.Lock()
        self._available: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._available.clear()

    def on_message(self, device_id: str, message: Any) -> bool:
        if not isinstance(message, dict):
            return False
        kind = message.get("type")
        if kind == "lyrics.translation.request":
            source_hash = message.get("sourceHash")
            if isinstance(source_hash, str) and HASH_RE.fullmatch(source_hash):
                with self._lock:
                    update = self._available.get(source_hash)
                    closed = self._closed
                if update is not None and not closed:
                    self._send(
                        device_id,
                        {"type": "lyrics.translation", "translation": update},
                    )
            return True
        if kind != "lyrics.translation":
            return False
        update = _valid_translation(message.get("translation"))
        if update is None:
            return True
        source_hash = update["sourceHash"]
        with self._lock:
            if self._closed:
                return True
            old = self._available.get(source_hash)
            if old is not None and (
                old["updatedMs"] > update["updatedMs"] or old == update
            ):
                return True
            self._available[source_hash] = update
            self._available.move_to_end(source_hash)
            while len(self._available) > MAX_CACHE_ENTRIES:
                self._available.popitem(last=False)
        frame = {"type": "lyrics.translation", "translation": update}
        for peer in self._connected():
            if peer != device_id:
                self._send(peer, frame)
        return True
