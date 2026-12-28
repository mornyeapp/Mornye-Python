"""Smart playlists: playlists whose songs are chosen by rules and kept up
to date from the library and what the Player has played.

A smart playlist is an ordinary Player playlist (core/player_playlists.py)
with a rule set in its ``smart`` column. Its songs are worked out from the
library (core/player_library.py) and the listening record
(core/listening.py) and written as its track list, so playing, exporting,
backing up and Mornye Link treat it like any other playlist. The list is
worked out again when the playlists are read and it is older than
:data:`STALE_SECONDS`, and at once when its rules change.

A rule set::

    {"match": "all" | "any",
     "rules": [{"field": "plays", "op": "at_least", "value": 5}, ...],
     "sort": "plays", "limit": 50}
"""

from __future__ import annotations

import json
import math
import random
import threading
import time
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import db, listening, player_favorites, player_library, player_playlists

STALE_SECONDS = 600
MAX_RULES = 12
MAX_LIMIT = 5000
DEFAULT_LIMIT = 50

#: field → (kind, label). The kind decides the operators and the value.
FIELDS: dict[str, tuple[str, str]] = {
    "plays": ("number", "Plays"),
    "plays_month": ("number", "Plays in the last 30 days"),
    "skips": ("number", "Skips"),
    "last_played": ("days", "Last played"),
    "added": ("days", "Added"),
    "title": ("text", "Title"),
    "artist": ("text", "Artist"),
    "album": ("text", "Album"),
    "genre": ("text", "Genre"),
    "year": ("number", "Year"),
    "duration": ("number", "Length (minutes)"),
    "favorite": ("bool", "Favorite"),
    "lossless": ("bool", "Lossless"),
    "hires": ("bool", "Hi-Res"),
}
OPERATORS: dict[str, dict[str, str]] = {
    "number": {"at_least": "at least", "at_most": "at most", "is": "is"},
    "days": {"within": "in the last … days", "not_within": "not in the last … days"},
    "text": {
        "contains": "contains",
        "not_contains": "does not contain",
        "is": "is",
        "is_not": "is not",
    },
    "bool": {"is": "is"},
}
SORTS: dict[str, str] = {
    "plays": "Most played",
    "plays_month": "Most played this month",
    "last_played": "Played most recently",
    "least_recent": "Played longest ago",
    "added": "Added most recently",
    "year": "Newest year first",
    "title": "Title",
    "artist": "Artist",
    "random": "Random (changes daily)",
}
TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "on_repeat",
        "name": "On Repeat",
        "description": "What you have played most in the last 30 days.",
        "spec": {
            "match": "all",
            "rules": [{"field": "plays_month", "op": "at_least", "value": 3}],
            "sort": "plays_month",
            "limit": 50,
        },
    },
    {
        "id": "forgotten",
        "name": "Forgotten Favorites",
        "description": "Songs you played a lot and have not heard for three months.",
        "spec": {
            "match": "all",
            "rules": [
                {"field": "plays", "op": "at_least", "value": 5},
                {"field": "last_played", "op": "not_within", "value": 90},
            ],
            "sort": "plays",
            "limit": 50,
        },
    },
    {
        "id": "never_played",
        "name": "Never Played",
        "description": "Songs in your library you have not played yet, newest first.",
        "spec": {
            "match": "all",
            "rules": [{"field": "plays", "op": "is", "value": 0}],
            "sort": "added",
            "limit": 100,
        },
    },
    {
        "id": "recently_added",
        "name": "Recently Added",
        "description": "Everything added in the last 30 days.",
        "spec": {
            "match": "all",
            "rules": [{"field": "added", "op": "within", "value": 30}],
            "sort": "added",
            "limit": 200,
        },
    },
    {
        "id": "skipped",
        "name": "Often Skipped",
        "description": "The songs you skip most: candidates for a clean-up.",
        "spec": {
            "match": "all",
            "rules": [{"field": "skips", "op": "at_least", "value": 3}],
            "sort": "plays",
            "limit": 100,
        },
    },
]

_lock = threading.Lock()
_refreshed: dict[tuple[str, str], float] = {}


# ── Rules ────────────────────────────────────────────────────────────────────


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def clean_spec(raw: Any) -> dict[str, Any]:
    """A rule set fit to store and evaluate. Raises ValueError for one with
    no usable rule or one that names what does not exist."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ValueError("The smart playlist rules could not be read.") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("Add at least one rule.")
    rules = raw.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("Add at least one rule.")
    if len(rules) > MAX_RULES:
        raise ValueError(f"A smart playlist can have at most {MAX_RULES} rules.")
    out: list[dict[str, Any]] = []
    for rule in rules:
        if not isinstance(rule, Mapping):
            raise ValueError("A rule could not be read.")
        field, op = rule.get("field"), rule.get("op")
        if not isinstance(field, str) or field not in FIELDS:
            raise ValueError(f"Unknown rule: {field}")
        kind, label = FIELDS[field]
        if not isinstance(op, str) or op not in OPERATORS[kind]:
            raise ValueError(f"“{label}” cannot use “{op}”.")
        value: Any = rule.get("value")
        if kind == "text":
            value = str(value or "").strip()[:200]
            if not value:
                raise ValueError(f"Fill in the value for “{label}”.")
        elif kind == "bool":
            value = value is True or str(value).lower() in ("true", "1", "yes")
        else:
            number = _number(value)
            if number is None or number < 0:
                raise ValueError(f"“{label}” needs a number of 0 or more.")
            value = int(number) if kind == "days" or number.is_integer() else number
        out.append({"field": field, "op": op, "value": value})
    sort = raw.get("sort")
    limit = _number(raw.get("limit"))
    return {
        "match": "any" if raw.get("match") == "any" else "all",
        "rules": out,
        "sort": sort if isinstance(sort, str) and sort in SORTS else "plays",
        "limit": max(1, min(MAX_LIMIT, int(limit))) if limit else DEFAULT_LIMIT,
    }


def parse_stored(text: Any) -> dict[str, Any] | None:
    """The rule set kept in a playlist's ``smart`` column, or None."""
    if not text:
        return None
    try:
        return clean_spec(text)
    except ValueError:
        return None


def describe(spec: Mapping[str, Any]) -> str:
    """The rules in a line: "Plays at least 5 and Last played not in the
    last 90 days · Most played · up to 50"."""
    parts = []
    for rule in spec["rules"]:
        kind, label = FIELDS[rule["field"]]
        value = rule["value"]
        words = OPERATORS[kind][rule["op"]]
        if kind == "days":
            parts.append(f"{label} {words.replace('…', str(value))}")
        elif kind == "bool":
            parts.append(f"{label}: {'yes' if value else 'no'}")
        elif kind == "text":
            parts.append(f"{label} {words} “{value}”")
        else:
            parts.append(f"{label} {words} {value:g}")
    joiner = " and " if spec["match"] == "all" else " or "
    return f"{joiner.join(parts)} · {SORTS[spec['sort']]} · up to {spec['limit']:,}"


# ── Evaluation ───────────────────────────────────────────────────────────────


def _blank() -> dict[str, Any]:
    return {"plays": 0, "plays_month": 0, "last": "", "skips": 0}


def _stats(owner: str, today: date) -> dict[str, dict[str, Any]]:
    """Per track key: plays, plays in the last 30 days, the last day played
    and skips."""
    month = (today - timedelta(days=30)).isoformat()
    out: dict[str, dict[str, Any]] = {}
    conn = db.connection()
    for row in conn.execute(
        "SELECT track_key, SUM(plays) AS plays, MAX(day) AS last, "
        "SUM(CASE WHEN day >= ? THEN plays ELSE 0 END) AS month "
        "FROM listening WHERE owner = ? AND plays > 0 GROUP BY track_key",
        (month, owner or ""),
    ):
        out[row["track_key"]] = {
            "plays": int(row["plays"] or 0),
            "plays_month": int(row["month"] or 0),
            "last": row["last"] or "",
            "skips": 0,
        }
    for row in conn.execute(
        "SELECT track_key, COUNT(*) AS n FROM listening_sessions "
        "WHERE owner = ? AND outcome = 'skipped' GROUP BY track_key",
        (owner or "",),
    ):
        out.setdefault(row["track_key"], _blank())["skips"] = int(row["n"] or 0)
    return out


def _year(value: Any) -> float | None:
    text = str(value or "").strip()[:4]
    return float(text) if len(text) == 4 and text.isdigit() else None


def _facts(
    path: str,
    row: Mapping[str, Any],
    stats: Mapping[str, Any] | None,
    favorite: bool,
    today: date,
) -> dict[str, Any]:
    stats = stats or _blank()
    last_days: int | None = None
    if stats["last"]:
        try:
            last_days = (today - date.fromisoformat(stats["last"])).days
        except ValueError:
            last_days = None
    added = _number(row.get("added"))
    added_days = (
        (today - date.fromtimestamp(added)).days
        if added is not None and added > 0
        else None
    )
    duration = _number(row.get("duration_s")) or 0.0
    bit_depth = int(_number(row.get("bit_depth")) or 0)
    rate = int(_number(row.get("sample_rate")) or 0)
    return {
        "path": path,
        "plays": stats["plays"],
        "plays_month": stats["plays_month"],
        "skips": stats["skips"],
        "last_played": last_days,
        "added": added_days,
        "title": str(row.get("title") or ""),
        "artist": str(row.get("artist") or ""),
        "album": str(row.get("album") or ""),
        "genre": str(row.get("genre") or ""),
        "year": _year(row.get("year")),
        "duration": duration / 60,
        "duration_s": duration,
        "favorite": favorite,
        "lossless": bool(row.get("lossless")),
        "hires": bit_depth > 16 or rate > 48000,
        "isrc": str(row.get("isrc") or ""),
    }


def _matches(rule: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    kind = FIELDS[rule["field"]][0]
    op, want, have = rule["op"], rule["value"], facts[rule["field"]]
    if kind == "text":
        have_text, want_text = listening.normalize(have), listening.normalize(want)
        if op == "contains":
            return want_text in have_text
        if op == "not_contains":
            return want_text not in have_text
        if op == "is":
            return have_text == want_text
        return have_text != want_text
    if kind == "bool":
        return bool(have) is bool(want)
    if kind == "days":
        inside = have is not None and have <= want
        return inside if op == "within" else not inside
    if have is None:
        return False
    if op == "at_least":
        return bool(have >= want)
    if op == "at_most":
        return bool(have <= want)
    return abs(have - want) < 1e-9


def _ordered(facts: list[dict[str, Any]], sort: str, seed: str) -> list[dict[str, Any]]:
    by_artist = sorted(
        facts, key=lambda f: (f["artist"].casefold(), f["title"].casefold(), f["path"])
    )
    if sort == "random":
        random.Random(seed).shuffle(by_artist)
        return by_artist
    if sort == "artist":
        return by_artist
    if sort == "title":
        return sorted(by_artist, key=lambda f: f["title"].casefold())
    never = 10**9
    keys = {
        "plays": lambda f: -f["plays"],
        "plays_month": lambda f: -f["plays_month"],
        "last_played": lambda f: (
            f["last_played"] if f["last_played"] is not None else never
        ),
        "least_recent": lambda f: -(
            f["last_played"] if f["last_played"] is not None else never
        ),
        "added": lambda f: f["added"] if f["added"] is not None else never,
        "year": lambda f: -(f["year"] or 0),
    }
    return sorted(by_artist, key=keys[sort])


def evaluate(
    spec: Mapping[str, Any],
    owner: str = "",
    *,
    seed: str = "",
    today: date | None = None,
    roots: list[Path] | None = None,
) -> list[dict[str, Any]]:
    """The library songs `spec` chooses, in its order and up to its limit,
    as playlist tracks."""
    today = today or date.today()
    stats = _stats(owner, today)
    favorites = {f["path"] for f in player_favorites.list_favorites(owner)}
    test = all if spec["match"] == "all" else any
    chosen = []
    for path, _size, row in player_library.all_rows(roots):
        facts = _facts(
            path,
            row,
            stats.get(listening.track_key(row.get("title"), row.get("artist"))),
            path in favorites,
            today,
        )
        if test(_matches(rule, facts) for rule in spec["rules"]):
            chosen.append(facts)
    ordered = _ordered(chosen, spec["sort"], f"{seed}|{today.isoformat()}")
    return [
        {
            "path": f["path"],
            "title": f["title"],
            "artist": f["artist"],
            "album": f["album"],
            "duration_s": f["duration_s"],
            "isrc": f["isrc"],
            "source_url": "",
        }
        for f in ordered[: spec["limit"]]
    ]


# ── Playlists ────────────────────────────────────────────────────────────────


def smart_specs(owner: str = "") -> dict[str, dict[str, Any]]:
    """Playlist id → rule set, for every smart playlist of `owner`."""
    out = {}
    for row in db.connection().execute(
        "SELECT id, smart FROM player_playlists WHERE owner = ? AND smart != ''",
        (owner,),
    ):
        spec = parse_stored(row["smart"])
        if spec is not None:
            out[row["id"]] = spec
    return out


def is_smart(playlist_id: str, owner: str = "") -> bool:
    return playlist_id in smart_specs(owner)


def set_rules(
    playlist_id: str, owner: str, spec: Any, *, roots: list[Path] | None = None
) -> dict[str, Any] | None:
    """Makes the playlist smart with `spec` (cleaned), or an ordinary one
    again when `spec` is None, and fills it at once. None when there is no
    such playlist."""
    cleaned = None if spec is None else clean_spec(spec)
    with db.transaction() as conn:
        cursor = conn.execute(
            "UPDATE player_playlists SET smart = ? WHERE id = ? AND owner = ?",
            (json.dumps(cleaned) if cleaned else "", playlist_id, owner),
        )
        if not cursor.rowcount:
            return None
    if cleaned is None:
        forget([playlist_id], owner)
        return player_playlists.get_playlist(playlist_id, owner)
    return refresh_one(playlist_id, owner, cleaned, roots=roots)


def refresh_one(
    playlist_id: str,
    owner: str,
    spec: Mapping[str, Any],
    *,
    roots: list[Path] | None = None,
) -> dict[str, Any] | None:
    """Works out the playlist's songs again. They are written only when
    they changed, so its version (and Mornye Link) moves only then."""
    tracks = evaluate(spec, owner, seed=playlist_id, roots=roots)
    with _lock:
        _refreshed[(owner, playlist_id)] = time.monotonic()
    current = player_playlists.get_playlist(playlist_id, owner)
    if current is None:
        return None
    if [t["path"] for t in current["tracks"]] == [t["path"] for t in tracks]:
        return current
    return player_playlists.set_tracks(playlist_id, owner, tracks)


def refresh(
    owner: str = "", *, force: bool = False, roots: list[Path] | None = None
) -> int:
    """Refreshes the smart playlists of `owner` last worked out more than
    :data:`STALE_SECONDS` ago (all of them with `force`). Returns how many."""
    now = time.monotonic()
    done = 0
    for playlist_id, spec in smart_specs(owner).items():
        with _lock:
            last = _refreshed.get((owner, playlist_id))
        if not force and last is not None and now - last < STALE_SECONDS:
            continue
        refresh_one(playlist_id, owner, spec, roots=roots)
        done += 1
    return done


def forget(playlist_ids: Iterable[str], owner: str = "") -> None:
    """Forgets when these playlists were refreshed, so the next read does it."""
    with _lock:
        for playlist_id in playlist_ids:
            _refreshed.pop((owner, playlist_id), None)


def options() -> dict[str, Any]:
    """What the editor offers: fields, operators, sorts and templates."""
    return {
        "fields": [
            {"id": k, "kind": kind, "label": label}
            for k, (kind, label) in FIELDS.items()
        ],
        "operators": {
            kind: [{"id": k, "label": v} for k, v in ops.items()]
            for kind, ops in OPERATORS.items()
        },
        "sorts": [{"id": k, "label": v} for k, v in SORTS.items()],
        "templates": TEMPLATES,
        "max_rules": MAX_RULES,
        "max_limit": MAX_LIMIT,
    }
