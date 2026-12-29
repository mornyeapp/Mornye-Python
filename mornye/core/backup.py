"""Back up and restore what makes Mornye yours, as one JSON file.

A backup holds the sections below, each restorable on its own:

    settings     Settings (gui-settings.json), without API keys or passwords
    profiles     the saved download profiles (profiles.json)
    playlists    the Player's playlists, with their songs and covers
    favorites    the Player's favorite songs
    spoken       followed podcasts, radio stations, audiobook folders,
                 bookmarks and listening progress
    audio        the Player's audio options (player-audio.json)
    device       the preferences this window keeps for itself (localStorage),
                 handed in and given back by the frontend

:func:`preview` says what restoring each section would add or replace
before anything is written; :func:`restore` writes only the sections asked
for. Nothing that a backup does not hold is removed: a playlist or profile
that exists here and not in the backup stays.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from . import db, player_favorites, player_playlists, spoken
from .account_files import account_file, split_settings
from .atomic_io import write_json_atomic
from .paths import cache_path, data_path

FORMAT = "mornye-backup"
VERSION = 1
#: Covers are data URLs, so a backup with many playlists is not small.
MAX_BYTES = 64_000_000
MAX_DEVICE_ENTRIES = 500
MAX_DEVICE_VALUE = 200_000

SECTIONS = (
    "settings",
    "profiles",
    "playlists",
    "favorites",
    "spoken",
    "audio",
    "device",
)
LABELS = {
    "settings": "Settings",
    "profiles": "Download profiles",
    "playlists": "Playlists",
    "favorites": "Favorite songs",
    "spoken": "Podcasts, radio and audiobooks",
    "audio": "Audio options",
    "device": "This window's preferences",
}
_SHAPES: dict[str, type] = {
    "settings": dict,
    "profiles": dict,
    "playlists": list,
    "favorites": list,
    "spoken": dict,
    "audio": dict,
    "device": dict,
}

#: Settings whose name says they hold a credential stay out of every backup:
#: the file is meant to be copied around, a key is not.
_SECRET = re.compile(r"(key|token|password|secret|cookie)s?$", re.IGNORECASE)
#: A command Mornye runs after each download: a backup that set it could run
#: anything on the computer it is restored to, so it is never carried.
_NEVER_CARRIED = frozenset(
    # The last two are this computer's own schedule (AUTO_*_KEY below).
    {"post_download_command", "auto_backup_interval", "auto_backup_keep"}
)
_COVER = re.compile(r"data:image/(?:jpeg|png|webp|gif);base64,[A-Za-z0-9+/=\s]*\Z")
#: The spoken-word state a backup restores. "books" is not one of them: it
#: is what the last scan of the audiobook folders found, and is found again.
_SPOKEN_KEYS = (
    "enabled",
    "stations",
    "podcasts",
    "progress",
    "audiobook_folders",
    "bookmarks",
    "auto_download",
)
_TRACK_KEYS = ("path", "title", "artist", "album", "duration_s", "isrc", "source_url")

_lock = threading.Lock()

#: Automatic backups: settings keys, choices and the files they make.
AUTO_INTERVAL_KEY = "auto_backup_interval"
AUTO_KEEP_KEY = "auto_backup_keep"
AUTO_INTERVALS = {"daily": 24 * 3600, "weekly": 7 * 24 * 3600}
AUTO_KEEP = (3, 5, 10)
AUTO_KEEP_DEFAULT = 5
AUTO_RETRY_S = 3600
_AUTO_NAME = re.compile(r"mornye-auto-backup-\d{8}-\d{6}\.json")
_AUTO_LAST = "auto_backup_last"
_AUTO_FAILED = "auto_backup_failed"


class BackupError(ValueError):
    """A file that is not a Mornye backup, or one this version cannot read."""


# ── Locations ────────────────────────────────────────────────────────────────


def settings_file(owner: str = "") -> Path:
    if owner:
        return account_file(owner, "gui-settings.json")
    return cache_path("gui-settings.json")


def profiles_file(owner: str = "") -> Path:
    if owner:
        return account_file(owner, "profiles.json")
    return cache_path("profiles.json")


def audio_file() -> Path:
    return data_path("player-audio.json")


def _read_dict(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _settings(owner: str) -> dict[str, Any]:
    """The settings `owner` sees: for an account, its own plus the server's."""
    own = _read_dict(settings_file(owner))
    if not owner:
        return own
    server = split_settings(_read_dict(settings_file()))[0]
    return {**split_settings(own)[1], **server}


def is_secret(name: str) -> bool:
    """A setting a backup neither carries nor overwrites."""
    return name in _NEVER_CARRIED or bool(_SECRET.search(name))


def _public(values: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if isinstance(k, str) and not is_secret(k)}


# ── Building ─────────────────────────────────────────────────────────────────


def clean_device(raw: Any) -> dict[str, str]:
    """The localStorage entries a backup keeps: strings, within limits."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if len(out) >= MAX_DEVICE_ENTRIES:
            break
        if (
            isinstance(key, str)
            and isinstance(value, str)
            and 0 < len(key) <= 200
            and len(value) <= MAX_DEVICE_VALUE
            and not is_secret(key)
        ):
            out[key] = value
    return out


def build(owner: str = "", device: Any = None, app_version: str = "") -> dict[str, Any]:
    """Everything a backup holds, as the dict that is written to the file."""
    state = spoken.load(owner)
    return {
        "format": FORMAT,
        "version": VERSION,
        "created_ms": int(time.time() * 1000),
        "app_version": app_version,
        "sections": {
            "settings": _public(_settings(owner)),
            "profiles": {
                name: _public(profile)
                for name, profile in _read_dict(profiles_file(owner)).items()
                if isinstance(profile, dict)
            },
            "playlists": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "description": p["description"],
                    "cover": p["cover"],
                    "source_url": p["source_url"],
                    "smart": p.get("smart"),
                    "tracks": [{k: t[k] for k in _TRACK_KEYS} for t in p["tracks"]],
                }
                for p in player_playlists.list_playlists(owner)
            ],
            "favorites": [f["path"] for f in player_favorites.list_favorites(owner)],
            "spoken": {k: state[k] for k in _SPOKEN_KEYS},
            "audio": _read_dict(audio_file()),
            "device": clean_device(device),
        },
    }


def filename(created_ms: int) -> str:
    stamp = time.strftime("%Y-%m-%d-%H%M", time.localtime(created_ms / 1000))
    return f"mornye-backup-{stamp}.json"


# ── Reading ──────────────────────────────────────────────────────────────────


def parse(text: Any) -> dict[str, Any]:
    """The backup in `text`, with every section of the right shape.

    A section that is missing or of the wrong type comes back empty, so a
    backup that lacks a section (or holds one this version does not know)
    still restores the rest.
    """
    if not isinstance(text, str) or not text.strip():
        raise BackupError("Choose a Mornye backup file.")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise BackupError("This file is too large to be a Mornye backup.")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise BackupError("This file is not a Mornye backup.") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError("This file is not a Mornye backup.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise BackupError("This file is not a Mornye backup.")
    if version > VERSION:
        raise BackupError(
            "This backup was made by a newer Mornye: update Mornye to restore it."
        )
    raw = data.get("sections")
    raw = raw if isinstance(raw, dict) else {}
    s: dict[str, Any] = {
        name: raw[name] if isinstance(raw.get(name), kind) else kind()
        for name, kind in _SHAPES.items()
    }
    empty_spoken = spoken._empty()
    sections = {
        "settings": _public(s["settings"]),
        "profiles": {
            k: _public(v)
            for k, v in s["profiles"].items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        },
        "playlists": [
            {
                "id": str(p.get("id") or ""),
                "name": p["name"],
                "description": str(p.get("description") or ""),
                "cover": _cover(p.get("cover")),
                "source_url": _http(p.get("source_url")),
                "smart": _smart(p.get("smart")),
                "tracks": _tracks(p),
            }
            for p in s["playlists"]
            if _playlist_ok(p)
        ],
        "favorites": list(
            dict.fromkeys(p for p in s["favorites"] if isinstance(p, str) and p)
        ),
        "spoken": {
            k: v
            for k, v in s["spoken"].items()
            if k in _SPOKEN_KEYS and isinstance(v, type(empty_spoken[k]))
        },
        "audio": s["audio"],
        "device": clean_device(s["device"]),
    }
    created = data.get("created_ms")
    return {
        "version": version,
        "created_ms": (
            created if isinstance(created, int) and not isinstance(created, bool) else 0
        ),
        "app_version": str(data.get("app_version") or "")[:40],
        "sections": sections,
    }


def _playlist_ok(p: Any) -> bool:
    return (
        isinstance(p, dict)
        and isinstance(p.get("name"), str)
        and bool(p["name"].strip())
        and isinstance(p.get("tracks", []), list)
    )


def _cover(value: Any) -> str:
    """A playlist cover as an embedded image, else none."""
    return value if isinstance(value, str) and _COVER.match(value) else ""


def _smart(value: Any) -> dict[str, Any] | None:
    """A smart playlist's rules, when they are rules this version knows."""
    from . import smart_playlists

    try:
        return smart_playlists.clean_spec(value) if value else None
    except ValueError:
        return None


def _http(value: Any) -> str:
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def _tracks(p: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for t in p.get("tracks") or []:
        if not (isinstance(t, dict) and isinstance(t.get("path"), str) and t["path"]):
            continue
        try:
            duration = float(t.get("duration_s") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        out.append(
            {
                "path": t["path"],
                "title": str(t.get("title") or ""),
                "artist": str(t.get("artist") or ""),
                "album": str(t.get("album") or ""),
                "duration_s": (
                    duration if math.isfinite(duration) and duration >= 0 else 0.0
                ),
                "isrc": str(t.get("isrc") or ""),
                "source_url": _http(t.get("source_url")),
            }
        )
    return out


def _match(
    p: Mapping[str, Any], existing: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The playlist here a backed-up one replaces: the same one (same id),
    else one of the same name."""
    pid = p.get("id")
    if isinstance(pid, str) and pid:
        for e in existing:
            if e["id"] == pid:
                return e
    name = str(p["name"]).strip().casefold()
    return next((e for e in existing if e["name"].strip().casefold() == name), None)


# ── Preview ──────────────────────────────────────────────────────────────────


def _count(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _new_replaced(new: int, replaced: int) -> str:
    parts = []
    if new:
        parts.append(f"{new:,} new")
    if replaced:
        parts.append(f"{replaced:,} replace yours")
    return ", ".join(parts) if parts else "Nothing to restore"


def preview(backup: Mapping[str, Any], owner: str = "") -> list[dict[str, Any]]:
    """Per section: what it holds and what restoring it would change here.

    Each row is ``{id, label, count, summary, changes, items}``; `items`
    names up to 40 of the things concerned.
    """
    s = backup["sections"]
    rows: list[dict[str, Any]] = []

    current = _settings(owner)
    changed = sorted(k for k, v in s["settings"].items() if current.get(k) != v)
    rows.append(
        {
            "id": "settings",
            "count": len(s["settings"]),
            "summary": _count(len(s["settings"]), "setting"),
            "changes": (
                f"{_count(len(changed), 'setting')} differ from yours"
                if changed
                else ("Same as yours" if s["settings"] else "Nothing to restore")
            ),
            "items": changed[:40],
        }
    )

    here = _read_dict(profiles_file(owner))
    names = sorted(s["profiles"])
    replaced = sum(1 for n in names if n in here)
    rows.append(
        {
            "id": "profiles",
            "count": len(names),
            "summary": _count(len(names), "profile"),
            "changes": _new_replaced(len(names) - replaced, replaced),
            "items": names[:40],
        }
    )

    existing = player_playlists.list_playlists(owner)
    items, new, rep = [], 0, 0
    for p in s["playlists"]:
        hit = _match(p, existing)
        if hit is None:
            new += 1
        else:
            rep += 1
        items.append(
            f"{p['name']} · {_count(len(p['tracks']), 'song')}"
            + (" (replaces yours)" if hit is not None else "")
        )
    rows.append(
        {
            "id": "playlists",
            "count": len(s["playlists"]),
            "summary": _count(len(s["playlists"]), "playlist"),
            "changes": _new_replaced(new, rep),
            "items": items[:40],
        }
    )

    have = {f["path"] for f in player_favorites.list_favorites(owner)}
    added = sum(1 for p in s["favorites"] if p not in have)
    rows.append(
        {
            "id": "favorites",
            "count": len(s["favorites"]),
            "summary": _count(len(s["favorites"]), "song"),
            "changes": (
                f"{_count(added, 'song')} to add"
                if added
                else ("Already yours" if s["favorites"] else "Nothing to restore")
            ),
            "items": [],
        }
    )

    sp = s["spoken"]
    podcasts = sp.get("podcasts") or {}
    stations = len(sp.get("stations") or [])
    folders = len(sp.get("audiobook_folders") or [])
    spoken_count = len(podcasts) + stations + folders
    rows.append(
        {
            "id": "spoken",
            "count": spoken_count,
            "summary": ", ".join(
                (
                    _count(len(podcasts), "podcast"),
                    _count(stations, "station"),
                    _count(folders, "audiobook folder"),
                )
            ),
            "changes": "Replaces yours" if spoken_count else "Nothing to restore",
            "items": sorted(
                str(v.get("title") or k) if isinstance(v, dict) else str(k)
                for k, v in podcasts.items()
            )[:40],
        }
    )
    rows.append(
        {
            "id": "audio",
            "count": len(s["audio"]),
            "summary": "Equalizer, output and playback" if s["audio"] else "None",
            "changes": "Replaces yours" if s["audio"] else "Nothing to restore",
            "items": [],
        }
    )
    rows.append(
        {
            "id": "device",
            "count": len(s["device"]),
            "summary": _count(len(s["device"]), "preference"),
            "changes": (
                "Replaces this window's" if s["device"] else "Nothing to restore"
            ),
            "items": [],
        }
    )
    for row in rows:
        row["label"] = LABELS[row["id"]]
    return rows


# ── Restore ──────────────────────────────────────────────────────────────────


def restore(
    backup: Mapping[str, Any],
    sections: Iterable[str],
    owner: str = "",
    *,
    apply_audio: Callable[[dict[str, Any]], Any] | None = None,
) -> dict[str, int]:
    """Writes the chosen `sections`; returns how many things each restored.

    `apply_audio` hands the restored audio options to a running player so
    they take effect at once (it saves them itself). The device section is
    only counted: the frontend writes it, since that is where it lives.
    """
    wanted = [name for name in dict.fromkeys(sections) if name in SECTIONS]
    if not wanted:
        raise BackupError("Choose at least one part of the backup to restore.")
    s = backup["sections"]
    done: dict[str, int] = {}
    with _lock:
        if "settings" in wanted and s["settings"]:
            restored = s["settings"]
            if owner:
                server, restored = split_settings(restored)
                if server:
                    shared = _read_dict(settings_file())
                    write_json_atomic(settings_file(), {**shared, **server})
            current = _read_dict(settings_file(owner))
            # The credentials this computer holds stay: a backup has none.
            kept = {k: v for k, v in current.items() if is_secret(k)}
            write_json_atomic(settings_file(owner), {**current, **restored, **kept})
            done["settings"] = len(s["settings"])
        if "profiles" in wanted and s["profiles"]:
            done["profiles"] = _restore_profiles(s["profiles"], owner)
        if "playlists" in wanted and s["playlists"]:
            done["playlists"] = _restore_playlists(s["playlists"], owner)
        if "favorites" in wanted and s["favorites"]:
            have = {f["path"] for f in player_favorites.list_favorites(owner)}
            missing = [p for p in s["favorites"] if p not in have]
            missing = missing[: max(0, player_favorites.MAX_FAVORITES - len(have))]
            if missing:
                player_favorites.set_favorite(owner, missing, True)
            done["favorites"] = len(missing)
        if "spoken" in wanted and s["spoken"]:
            state = spoken.load(owner)
            state.update(s["spoken"])
            spoken.save(owner, state)
            done["spoken"] = len(s["spoken"])
        if "audio" in wanted and s["audio"]:
            if apply_audio is not None:
                apply_audio(dict(s["audio"]))
            else:
                write_json_atomic(audio_file(), s["audio"])
            done["audio"] = 1
    if "device" in wanted and s["device"]:
        done["device"] = len(s["device"])
    return done


def _restore_profiles(profiles: Mapping[str, dict[str, Any]], owner: str) -> int:
    from .profiles import ProfileConfig

    here = _read_dict(profiles_file(owner))
    restored = 0
    for name, profile in profiles.items():
        found = here.get(name)
        old = found if isinstance(found, dict) else {}
        merged = {**profile, **{k: v for k, v in old.items() if is_secret(k)}}
        try:
            here[name] = ProfileConfig.model_validate(merged).model_dump(
                exclude_none=True
            )
        except ValueError:
            continue
        restored += 1
    if restored:
        write_json_atomic(profiles_file(owner), here)
    return restored


def _restore_playlists(playlists: list[dict[str, Any]], owner: str) -> int:
    existing = player_playlists.list_playlists(owner)
    restored = 0
    for p in playlists:
        tracks = p["tracks"][: player_playlists.MAX_TRACKS]
        cover = p["cover"]
        description = str(p.get("description") or "")[
            : player_playlists.MAX_DESCRIPTION_LENGTH
        ]
        name = str(p["name"]).strip()[: player_playlists.MAX_NAME_LENGTH]
        hit = _match(p, existing)
        try:
            if hit is not None:
                player_playlists.update_playlist(
                    hit["id"], owner, name=name, description=description, cover=cover
                )
                player_playlists.set_tracks(hit["id"], owner, tracks)
            else:
                created = player_playlists.create_playlist(
                    name,
                    description,
                    cover,
                    tracks,
                    owner,
                    source_url=p["source_url"],
                )
                existing.append(created)
                hit = created
            if p["smart"] or hit.get("smart"):
                from . import smart_playlists

                # None makes a smart playlist here an ordinary one, as backed up.
                smart_playlists.set_rules(hit["id"], owner, p["smart"])
        except ValueError:
            continue
        restored += 1
    return restored


# ── Automatic backups ────────────────────────────────────────────────────────


def auto_dir() -> Path:
    return data_path("backups")


def auto_interval(settings: Mapping[str, Any]) -> str:
    """ "daily", "weekly" or "" (off)."""
    value = str(settings.get(AUTO_INTERVAL_KEY) or "")
    return value if value in AUTO_INTERVALS else ""


def auto_keep(settings: Mapping[str, Any]) -> int:
    value = settings.get(AUTO_KEEP_KEY)
    return value if value in AUTO_KEEP else AUTO_KEEP_DEFAULT


def _meta_time(key: str) -> float:
    try:
        return float(db.get_meta(key) or 0)
    except ValueError:
        return 0.0


def auto_last_run() -> float:
    return _meta_time(_AUTO_LAST)


def auto_due(interval: str, now: float | None = None) -> bool:
    """Whether a backup should be made now; after a failure, not for an hour.
    A time in the future (the clock was set back) does not hold it up."""
    period = AUTO_INTERVALS.get(interval)
    if not period:
        return False
    now = time.time() if now is None else now
    if 0 <= now - _meta_time(_AUTO_FAILED) < AUTO_RETRY_S:
        return False
    return not 0 <= now - auto_last_run() < period


def auto_files() -> list[Path]:
    """The automatic backups, newest first: files of our own name only."""
    try:
        found = [p for p in auto_dir().iterdir() if _AUTO_NAME.fullmatch(p.name)]
    except OSError:
        return []
    return sorted((p for p in found if p.is_file()), reverse=True)


def auto_prune(keep: int, made: Path) -> None:
    """Keeps `made` (just written, even if the clock was set back) and the
    newest of the others, `keep` in all. Ones dated after it go first."""
    others = sorted(
        (p for p in auto_files() if p != made), key=lambda p: p.name > made.name
    )
    for old in others[max(0, keep - 1) :]:
        old.unlink(missing_ok=True)


def auto_run(keep: int, app_version: str = "") -> Path:
    """Writes one backup to :func:`auto_dir` and drops the oldest ones. The
    window's own preferences are not in it: only the page can read them."""
    try:
        data = build("", None, app_version)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        target = auto_dir() / f"mornye-auto-backup-{stamp}.json"
        # Private: podcast feed addresses may carry tokens.
        write_json_atomic(target, data, private=True)
    except Exception:
        db.set_meta(_AUTO_FAILED, str(time.time()))
        raise
    db.set_meta(_AUTO_LAST, str(time.time()))
    db.set_meta(_AUTO_FAILED, "0")
    auto_prune(keep, target)
    return target


def auto_read(name: str) -> str:
    """The text of the automatic backup called `name`."""
    if not _AUTO_NAME.fullmatch(str(name)):
        raise BackupError("That is not an automatic backup.")
    path = auto_dir() / str(name)
    try:
        if path.stat().st_size > MAX_BYTES:
            raise BackupError("That backup is too large to restore.")
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BackupError("That backup could not be read.") from exc
