"""Shared storage and paging for Link's offline-first sync protocols.

Each database has a random ``device`` id and a monotonically increasing
sequence. Changes coalesce by ``(kind, scope, key)`` and retain tombstones.
Applying a peer's change keeps its origin and timestamp, so it remains the
same authored change when this database forwards it to another peer.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from .. import db

PAGE_SIZE = 500
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _wire(row: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": row["kind"],
        "key": row["key"],
        "deleted": bool(row["deleted"]),
        "updatedMs": int(row["updated_ms"]),
        "origin": row["origin"],
    }
    if row["scope"]:
        out["playlistId"] = row["scope"]
    if not out["deleted"] and row["data"]:
        try:
            data = json.loads(row["data"])
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            out["data"] = data
    return out


def _valid(change: Mapping[str, Any]) -> dict[str, Any] | None:
    kind, key = change.get("kind"), change.get("key")
    origin = change.get("origin")
    updated = change.get("updatedMs")
    deleted = change.get("deleted") is True
    if not (
        isinstance(kind, str)
        and isinstance(key, str)
        and isinstance(origin, str)
        and kind.strip()
        and key.strip()
        and origin.strip()
    ):
        return None
    if kind not in {"loved", "wishlist", "playlist", "playlistTrack", "favoriteArtist"}:
        return None
    if isinstance(updated, bool) or not isinstance(updated, (int, float)):
        return None
    scope = change.get("playlistId", "") if kind == "playlistTrack" else ""
    if not isinstance(scope, str) or (kind == "playlistTrack" and not scope.strip()):
        return None
    data = change.get("data")
    if not deleted and not isinstance(data, dict):
        return None
    return {
        "kind": kind,
        "scope": scope,
        "key": key.strip(),
        "updated_ms": int(updated),
        "deleted": deleted,
        "origin": origin.strip(),
        "data": (
            None
            if deleted
            else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        ),
    }


class LinkSyncStore:
    """The process database's sync identity, journal, and conflict rules."""

    def identity(self) -> str:
        return str(
            db.connection()
            .execute("SELECT device_id FROM link_sync_state WHERE id = 1")
            .fetchone()[0]
        )

    def latest(self) -> int:
        return int(
            db.connection()
            .execute("SELECT seq FROM link_sync_state WHERE id = 1")
            .fetchone()[0]
        )

    def record(
        self,
        kind: str,
        key: str,
        data: Mapping[str, Any] | None,
        *,
        scope: str = "",
        deleted: bool = False,
        origin: str | None = None,
        updated_ms: int | None = None,
        owner: str = "",
    ) -> int:
        """Record one local or peer change, coalescing any earlier version."""
        if not kind or not key or (not deleted and data is None):
            raise ValueError("A live sync change needs kind, key, and data")
        conn = db.connection()
        now = int(time.time() * 1000)
        with conn:
            state = conn.execute(
                "SELECT device_id, seq, apply_origin, apply_updated_ms "
                "FROM link_sync_state WHERE id = 1"
            ).fetchone()
            seq = int(state["seq"]) + 1
            applied_origin = origin or state["apply_origin"] or state["device_id"]
            prior = conn.execute(
                "SELECT updated_ms FROM link_sync_changes "
                "WHERE owner=? AND kind=? AND scope=? AND key=?",
                (owner, kind, scope, key),
            ).fetchone()
            applied_updated = (
                updated_ms
                if updated_ms is not None
                else (
                    state["apply_updated_ms"]
                    if state["apply_updated_ms"] is not None
                    else max(now, int(prior[0]) + 1 if prior is not None else now)
                )
            )
            conn.execute("UPDATE link_sync_state SET seq = ? WHERE id = 1", (seq,))
            conn.execute(
                "INSERT INTO link_sync_changes "
                "(kind, scope, key, seq, updated_ms, deleted, origin, data, owner) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(owner, kind, scope, key) DO UPDATE SET "
                "seq=excluded.seq, updated_ms=excluded.updated_ms, "
                "deleted=excluded.deleted, origin=excluded.origin, data=excluded.data",
                (
                    kind,
                    scope,
                    key,
                    seq,
                    int(applied_updated),
                    int(deleted),
                    str(applied_origin),
                    (
                        None
                        if deleted
                        else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                    ),
                    owner,
                ),
            )
        return seq

    def page(
        self,
        since: int = 0,
        device: str = "",
        limit: int = PAGE_SIZE,
        *,
        owner: str = "",
    ) -> dict[str, Any]:
        """Return a cursor page, excluding changes authored by ``device``."""
        since = max(0, int(since))
        limit = min(PAGE_SIZE, max(1, int(limit)))
        conn = db.connection()
        identity = self.identity()
        latest = self.latest()
        rows = conn.execute(
            "SELECT kind, scope, key, seq, updated_ms, deleted, origin, data "
            "FROM link_sync_changes WHERE owner=? AND seq > ? AND origin != ? "
            "ORDER BY seq LIMIT ?",
            (owner, since, device, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        cursor = int(rows[-1]["seq"]) if more and rows else latest
        if since > latest:
            cursor = latest
            rows = []
            more = False
        return {
            "device": identity,
            "cursor": cursor,
            "latest": latest,
            "more": more,
            "changes": [_wire(row) for row in rows],
        }

    def apply(
        self,
        changes: Iterable[Mapping[str, Any]],
        mutate: Callable[[dict[str, Any]], None],
        *,
        owner: str = "",
        finish: Callable[[], None] | None = None,
    ) -> int:
        """Apply winning changes atomically and retain their author metadata.

        ``mutate`` writes the feature's underlying rows on the current thread
        connection. Feature triggers can observe ``apply_origin`` and
        ``apply_updated_ms`` while they do so. ``finish`` runs once after the
        last change, in the same transaction, for writes ``mutate`` gathered.
        """
        conn = db.connection()
        parsed = [item for raw in changes if (item := _valid(raw)) is not None]
        applied = 0
        with conn:
            for change in parsed:
                current = conn.execute(
                    "SELECT updated_ms, origin FROM link_sync_changes "
                    "WHERE owner=? AND kind = ? AND scope = ? AND key = ?",
                    (owner, change["kind"], change["scope"], change["key"]),
                ).fetchone()
                if current is not None and (
                    int(current["updated_ms"]) > change["updated_ms"]
                    or (
                        int(current["updated_ms"]) == change["updated_ms"]
                        and str(current["origin"]) >= change["origin"]
                    )
                ):
                    continue
                conn.execute(
                    "UPDATE link_sync_state SET apply_origin=?, apply_updated_ms=? "
                    "WHERE id=1",
                    (change["origin"], change["updated_ms"]),
                )
                try:
                    mutate(change)
                    # Record the canonical wire payload even when feature
                    # triggers recorded their local row representation.
                    self._record_in_transaction(conn, change, owner)
                finally:
                    conn.execute(
                        "UPDATE link_sync_state SET apply_origin=NULL, "
                        "apply_updated_ms=NULL WHERE id=1"
                    )
                applied += 1
            if finish is not None:
                finish()
        return applied

    @staticmethod
    def _record_in_transaction(
        conn: Any, change: dict[str, Any], owner: str = ""
    ) -> None:
        current = conn.execute(
            "SELECT seq FROM link_sync_changes WHERE owner=? AND kind=? AND scope=? AND key=? "
            "AND origin=? AND updated_ms=? AND deleted=?",
            (
                owner,
                change["kind"],
                change["scope"],
                change["key"],
                change["origin"],
                change["updated_ms"],
                int(change["deleted"]),
            ),
        ).fetchone()
        if current is not None:
            conn.execute(
                "UPDATE link_sync_changes SET data=? WHERE owner=? AND kind=? AND scope=? AND key=?",
                (change["data"], owner, change["kind"], change["scope"], change["key"]),
            )
            return
        row = conn.execute("SELECT seq FROM link_sync_state WHERE id=1").fetchone()
        seq = int(row[0]) + 1
        conn.execute("UPDATE link_sync_state SET seq=? WHERE id=1", (seq,))
        conn.execute(
            "INSERT INTO link_sync_changes "
            "(kind, scope, key, seq, updated_ms, deleted, origin, data, owner) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(owner, kind, scope, key) DO UPDATE SET "
            "seq=excluded.seq, updated_ms=excluded.updated_ms, "
            "deleted=excluded.deleted, origin=excluded.origin, data=excluded.data",
            (
                change["kind"],
                change["scope"],
                change["key"],
                seq,
                change["updated_ms"],
                int(change["deleted"]),
                change["origin"],
                change["data"],
                owner,
            ),
        )

    def install_triggers(
        self,
        *,
        table: str,
        kind: str,
        key_column: str,
        data_columns: tuple[str, ...],
        scope_column: str | None = None,
        owner_column: str | None = None,
    ) -> None:
        """Track writes to a feature table through SQLite triggers.

        Identifiers are checked before being interpolated. ``owner_column``
        scopes each account's collection independently.
        """
        names = [table, key_column, *data_columns]
        if scope_column:
            names.append(scope_column)
        if owner_column:
            names.append(owner_column)
        if any(not _IDENTIFIER.fullmatch(name) for name in names):
            raise ValueError("Invalid sync trigger identifier")
        if not _IDENTIFIER.fullmatch(kind):
            raise ValueError("Invalid sync kind")

        def expressions(alias: str) -> tuple[str, str, str, str]:
            scope = f"COALESCE({alias}.{scope_column}, '')" if scope_column else "''"
            owner = f"COALESCE({alias}.{owner_column}, '')" if owner_column else "''"
            key = f"CAST({alias}.{key_column} AS TEXT)"
            cols = ", ".join(
                "'" + name + "', " + f"{alias}.{name}" for name in data_columns
            )
            data = f"json_object({cols})" if cols else "'{}'"
            return scope, owner, key, data

        conn = db.connection()
        table_tag = f"link_sync_{kind}_{table}"
        if any(not _IDENTIFIER.fullmatch(n) for n in (table_tag,)):
            raise ValueError("Invalid sync trigger name")

        def body(alias: str, deleted: bool) -> str:
            scope, owner, key, data = expressions(alias)
            updated = (
                "COALESCE(apply_updated_ms, MAX("
                "CAST(strftime('%s','now') AS INTEGER)*1000, COALESCE(("
                f"SELECT updated_ms+1 FROM link_sync_changes WHERE kind='{kind}' "
                f"AND owner={owner} AND scope={scope} AND key={key}"
                "), 0)))"
            )
            return f"""
                    UPDATE link_sync_state SET seq=seq+1 WHERE id=1;
                    INSERT INTO link_sync_changes
                        (kind, scope, key, seq, updated_ms, deleted, origin, data, owner)
                    SELECT '{kind}', {scope}, {key}, seq,
                           {updated},
                           {1 if deleted else 0}, COALESCE(apply_origin, device_id),
                           {"NULL" if deleted else data}, {owner}
                    FROM link_sync_state WHERE id=1
                    ON CONFLICT(owner, kind, scope, key) DO UPDATE SET
                        seq=excluded.seq, updated_ms=excluded.updated_ms,
                        deleted=excluded.deleted, origin=excluded.origin, data=excluded.data;
            """

        def statement(trigger: str, event: str, sql: str, condition: str = "") -> str:
            return f"""
                CREATE TRIGGER IF NOT EXISTS {table_tag}_{trigger}
                AFTER {event} ON {table}
                {condition}
                BEGIN
                    {sql}
                END
            """

        with conn:
            conn.execute(statement("insert", "INSERT", body("NEW", False)))
            conn.execute(statement("delete", "DELETE", body("OLD", True)))
            changed_key = f"OLD.{key_column} IS NOT NEW.{key_column}"
            if scope_column:
                changed_key += f" OR OLD.{scope_column} IS NOT NEW.{scope_column}"
            if owner_column:
                changed_key += f" OR OLD.{owner_column} IS NOT NEW.{owner_column}"
            conn.execute(
                statement(
                    "rekey",
                    "UPDATE",
                    body("OLD", True) + body("NEW", False),
                    f"WHEN {changed_key}",
                )
            )
            conn.execute(
                statement(
                    "update",
                    "UPDATE",
                    body("NEW", False),
                    f"WHEN NOT ({changed_key})",
                )
            )


@contextmanager
def applying(origin: str, updated_ms: int) -> Iterator[None]:
    """Stamp trigger-generated rows as authored by a peer for this transaction."""
    conn = db.connection()
    with conn:
        conn.execute(
            "UPDATE link_sync_state SET apply_origin=?, apply_updated_ms=? WHERE id=1",
            (origin, int(updated_ms)),
        )
        try:
            yield
        finally:
            conn.execute(
                "UPDATE link_sync_state SET apply_origin=NULL, apply_updated_ms=NULL "
                "WHERE id=1"
            )


__all__ = ["LinkSyncStore", "PAGE_SIZE", "applying"]
