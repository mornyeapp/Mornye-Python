"""core/db.py — the one durable store, for the state that must survive a restart.

Why this exists
---------------
Everything Mornye remembers has so far been a JSON file rewritten whole:
`recent-fetches.json` (capped at 50 entries), `isrc-cache.json`,
`provider_priority.json`, `profiles.json`. That is the right shape for
configuration — small, hand-editable, read once — and the wrong shape for
three things this module now backs:

  - **The job queue.** `JobQueue` kept every job in a dict in RAM. A restart
    of the container lost every queued download, which on the NAS/Docker
    deployment the queue exists to serve is precisely when it happens.
  - **The download log.** Nothing recorded what had actually been fetched, so
    "have I already got this?" could only be answered by looking at the
    filesystem, and per-account quotas had nothing to count.
  - **Subscriptions.** Following an artist means remembering which releases
    were already seen, forever, per artist — an append-mostly set that a
    rewrite-the-whole-file format handles badly.

None of the existing JSON files are migrated away. They keep working exactly
as they did; this sits alongside them for the state that is genuinely
relational and genuinely must not be lost.

Design notes
------------
`sqlite3` from the standard library, so nothing is added to `dependencies`.
WAL mode, because a `--web` instance has a request thread writing a job row
while a worker thread updates another — the default rollback journal makes
those block each other for the length of a write transaction.

Connections are per-thread (`threading.local`): a `sqlite3.Connection` is not
safe to share across threads, and the alternative — one connection behind a
lock — would serialise readers against the download workers for no benefit.

Every schema change is a new entry in `_MIGRATIONS`, applied in order inside
one transaction and recorded in `schema_version`. Never edit an existing
entry: an installed instance has already run it.
"""

from __future__ import annotations

from .env import env_value

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from .paths import data_path

logger = logging.getLogger(__name__)

#: Overridable so tests (and anyone running two instances on one machine)
#: don't share a database. ":memory:" works too, but note that each thread
#: then gets its *own* empty database — useful only for single-threaded tests.
DB_PATH_ENV = "MORNYE_DB_PATH"

DEFAULT_DB_PATH = data_path("mornye.db")

_local = threading.local()

#: Bytes the WAL is cut back to after a checkpoint (PRAGMA journal_size_limit).
WAL_SIZE_LIMIT = 8 * 1024 * 1024
_init_lock = threading.Lock()
#: Paths whose schema has already been brought up to date in this process.
#: Migration is idempotent, but doing it on every connection in every thread
#: would mean a write transaction per thread per run for nothing.
_migrated: set[str] = set()


def db_path() -> Path:
    override = env_value(DB_PATH_ENV)
    if override:
        return Path(override)
    return DEFAULT_DB_PATH


class DatabaseError(RuntimeError):
    """The store could not be opened or written."""


# ─────────────────────────────────────────────────────────────
#  Schema
# ─────────────────────────────────────────────────────────────

_MIGRATIONS: tuple[tuple[str, ...], ...] = (
    # v1 — jobs, downloads, subscriptions, fetch history.
    (
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id          TEXT PRIMARY KEY,
            owner       TEXT NOT NULL DEFAULT '',
            payload     TEXT NOT NULL DEFAULT '{}',
            status      TEXT NOT NULL DEFAULT 'queued',
            created_at  REAL NOT NULL DEFAULT 0,
            started_at  REAL,
            finished_at REAL,
            error       TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(owner, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at)",
        """
        CREATE TABLE IF NOT EXISTS downloads (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            owner         TEXT NOT NULL DEFAULT '',
            spotify_id    TEXT NOT NULL DEFAULT '',
            isrc          TEXT NOT NULL DEFAULT '',
            title         TEXT NOT NULL DEFAULT '',
            artist        TEXT NOT NULL DEFAULT '',
            album         TEXT NOT NULL DEFAULT '',
            provider      TEXT NOT NULL DEFAULT '',
            file_path     TEXT NOT NULL DEFAULT '',
            format        TEXT NOT NULL DEFAULT '',
            bytes         INTEGER NOT NULL DEFAULT 0,
            success       INTEGER NOT NULL DEFAULT 1,
            downloaded_at REAL NOT NULL DEFAULT 0
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_downloads_owner ON downloads(owner, downloaded_at)",
        "CREATE INDEX IF NOT EXISTS idx_downloads_isrc ON downloads(isrc)",
        """
        CREATE TABLE IF NOT EXISTS subscriptions (
            id              TEXT PRIMARY KEY,
            kind            TEXT NOT NULL DEFAULT 'artist',
            url             TEXT NOT NULL,
            name            TEXT NOT NULL DEFAULT '',
            output_dir      TEXT NOT NULL DEFAULT '',
            owner           TEXT NOT NULL DEFAULT '',
            include_groups  TEXT NOT NULL DEFAULT 'album,single',
            enabled         INTEGER NOT NULL DEFAULT 1,
            created_at      REAL NOT NULL DEFAULT 0,
            last_checked_at REAL,
            last_error      TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS subscription_seen (
            subscription_id TEXT NOT NULL,
            release_id      TEXT NOT NULL,
            title           TEXT NOT NULL DEFAULT '',
            seen_at         REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (subscription_id, release_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fetch_history (
            track_id   TEXT PRIMARY KEY,
            payload    TEXT NOT NULL DEFAULT '{}',
            fetched_at REAL NOT NULL DEFAULT 0
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_fetch_history_time ON fetch_history(fetched_at)",
        # Small key/value side table for facts that are neither configuration
        # nor a row of anything: "the legacy history file has been imported"
        # is the first, and it has to be durable — an instance flag would let
        # a cleared history be repopulated from the old JSON on next start.
        """
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        )
        """,
    ),
    # v2 — what a download *was*, not only that it happened.
    #
    # The log answered "how many, and how big" because that is all quotas and
    # deduplication need. The dashboard (core/stats.py) asks a different kind
    # of question — which genres, which era, how many hours — and none of it
    # can be reconstructed afterwards: the metadata that knew is gone by the
    # time the file is on disk, and reading a hundred thousand files back is
    # not an answer.
    #
    # Rows written before this migration keep empty values, so the dashboard
    # reports what it knows and says how much of the history predates it,
    # rather than quietly presenting a partial picture as the whole one.
    (
        "ALTER TABLE downloads ADD COLUMN genre TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE downloads ADD COLUMN release_year TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE downloads ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0",
        # The dashboard's own access pattern: every row in a time window,
        # for everyone or for one account.
        "CREATE INDEX IF NOT EXISTS idx_downloads_time ON downloads(downloaded_at)",
    ),
    # v3 — one row per file, not one per run.
    #
    # The post-download hook used to record skipped tracks as well, so every
    # re-run of a playlist appended a fresh successful row for each file that
    # was already on disk, and the dashboard, quotas and totals counted the
    # same file once per run. The hook no longer does that (see
    # download_log.record_hook); this removes the duplicates it left behind.
    # Each file keeps its earliest row — the one that says when it actually
    # arrived. Failed attempts have no file and are left alone: they are
    # attempts, and the dashboard reports them as such.
    (
        """
        DELETE FROM downloads
        WHERE success = 1 AND file_path != ''
          AND id NOT IN (
              SELECT MIN(id) FROM downloads
              WHERE success = 1 AND file_path != ''
              GROUP BY owner, file_path
          )
        """,
    ),
    # v4 — the tracks that still have to be downloaded.
    #
    # A run's failures lived only in the downloader's memory and in the
    # frontend's queue, so a restart or a page reload lost the one list of
    # what was still missing. core/failed_tracks.py keeps it here: one row
    # per track per account, with the full metadata a retry needs after the
    # tracklist it came from is gone, removed as soon as the track downloads.
    (
        """
        CREATE TABLE IF NOT EXISTS failed_tracks (
            owner           TEXT NOT NULL DEFAULT '',
            track_key       TEXT NOT NULL,
            track           TEXT NOT NULL,
            source_url      TEXT NOT NULL DEFAULT '',
            error           TEXT NOT NULL DEFAULT '',
            attempts        INTEGER NOT NULL DEFAULT 1,
            first_failed_at REAL NOT NULL,
            last_failed_at  REAL NOT NULL,
            PRIMARY KEY (owner, track_key)
        )
        """,
    ),
    # v5 — which queue a persisted job belongs to.
    #
    # Two JobQueues now share the jobs table: multi-user's, whose payloads are
    # positions in an account's tracklist, and single-user --web's, whose
    # payloads carry the tracks themselves (see webapp.py). A process
    # restarted in the other mode restored the other queue's rows and handed
    # them to a handler that cannot read them. Each queue now sees only its
    # own kind. Every row written before this came from multi-user's queue,
    # the only one that persisted.
    (
        "ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT ''",
        "UPDATE jobs SET kind = 'multiuser'",
    ),
    # v6 — subscriptions that check themselves.
    #
    # `interval_minutes` > 0 puts a subscription on the scheduler (see
    # core/subscription_scheduler.py); 0 keeps it manual, which is what every
    # existing row was. `download_config` is the download settings the page
    # last sent for it: a scheduled check has no page open to ask.
    (
        "ALTER TABLE subscriptions ADD COLUMN interval_minutes INTEGER NOT NULL "
        "DEFAULT 0",
        "ALTER TABLE subscriptions ADD COLUMN download_config TEXT NOT NULL "
        "DEFAULT '{}'",
    ),
    # v7 — "this subscription has had a successful check" as its own fact.
    #
    # It used to be inferred from subscription_seen being non-empty, which is
    # wrong for a listing that legitimately comes back empty (a new playlist,
    # an artist with nothing in the chosen groups): nothing was recorded, so
    # the next check still looked like a first one and watermarked away the
    # first thing added. Existing rows with a seen-set have plainly been
    # checked, so they start out baselined.
    (
        "ALTER TABLE subscriptions ADD COLUMN baselined INTEGER NOT NULL DEFAULT 0",
        "UPDATE subscriptions SET baselined = 1 WHERE id IN "
        "(SELECT DISTINCT subscription_id FROM subscription_seen)",
    ),
    # v8 — the playlist a failed track belonged to.
    #
    # A retry re-submitted the failures as loose tracks, so one that came
    # from a playlist downloaded into the bare download folder and was left
    # out of the playlist's M3U (issue #277). The name lets the retry send it
    # back to that playlist's folder.
    ("ALTER TABLE failed_tracks ADD COLUMN playlist_name TEXT NOT NULL DEFAULT ''",),
    # v9 — one failure per track *per collection*.
    #
    # Keyed on (owner, track_key) alone, a song missing from two playlists
    # was one row: the second failure overwrote the first one's source and
    # playlist, and the retry put the track back in only one of the two
    # folders and M3Us (issue #277). SQLite cannot change a primary key in
    # place, so the table is rebuilt; every existing row keeps its values.
    (
        """
        CREATE TABLE failed_tracks_v9 (
            owner           TEXT NOT NULL DEFAULT '',
            track_key       TEXT NOT NULL,
            track           TEXT NOT NULL,
            source_url      TEXT NOT NULL DEFAULT '',
            error           TEXT NOT NULL DEFAULT '',
            attempts        INTEGER NOT NULL DEFAULT 1,
            first_failed_at REAL NOT NULL,
            last_failed_at  REAL NOT NULL,
            playlist_name   TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (owner, source_url, track_key)
        )
        """,
        """
        INSERT INTO failed_tracks_v9 (
            owner, track_key, track, source_url, error, attempts,
            first_failed_at, last_failed_at, playlist_name
        )
        SELECT owner, track_key, track, source_url, error, attempts,
               first_failed_at, last_failed_at, playlist_name
        FROM failed_tracks
        """,
        "DROP TABLE failed_tracks",
        "ALTER TABLE failed_tracks_v9 RENAME TO failed_tracks",
    ),
    # v10 — what a followed artist or playlist looks like.
    #
    # The Following list showed nothing but a link until the first check
    # had filled in a name. The picture (an artist's photo, a playlist's
    # cover) and a one-line description are read when it is followed, so the
    # row is recognisable at once.
    (
        "ALTER TABLE subscriptions ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE subscriptions ADD COLUMN subtitle TEXT NOT NULL DEFAULT ''",
    ),
    # v11 — the Player's library, kept between visits.
    #
    # Opening the Player read the tags of every file in every library folder,
    # every time: minutes for a large library on a NAS share. One row per
    # file (core/player_library.py): the row the Player shows, and the size
    # and modification time it was read at, so the next visit shows it at
    # once and re-reads only what changed on disk.
    (
        """
        CREATE TABLE IF NOT EXISTS player_library (
            path       TEXT PRIMARY KEY,
            mtime_ns   INTEGER NOT NULL,
            size       INTEGER NOT NULL,
            row        TEXT NOT NULL,
            scanned_at REAL NOT NULL
        )
        """,
    ),
    # v12 — what a Subsonic client keeps on the server (core/subsonic.py).
    #
    # Apps like Symfonium or Feishin star songs, count plays, build
    # playlists and save the play queue to carry it to another device; all
    # of it lives with the library they play from. Items are keyed by the
    # Subsonic ids, which are derived from the file path (songs) or the
    # names (albums, artists), so they survive a rescan.
    (
        """
        CREATE TABLE IF NOT EXISTS subsonic_starred (
            username   TEXT NOT NULL,
            item_id    TEXT NOT NULL,
            starred_at REAL NOT NULL,
            PRIMARY KEY (username, item_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS subsonic_plays (
            username    TEXT NOT NULL,
            song_id     TEXT NOT NULL,
            plays       INTEGER NOT NULL DEFAULT 0,
            last_played REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (username, song_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS subsonic_playlists (
            id       TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            name     TEXT NOT NULL,
            comment  TEXT NOT NULL DEFAULT '',
            public   INTEGER NOT NULL DEFAULT 0,
            songs    TEXT NOT NULL DEFAULT '[]',
            created  REAL NOT NULL,
            changed  REAL NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS subsonic_play_queue (
            username   TEXT PRIMARY KEY,
            current    TEXT NOT NULL DEFAULT '',
            position   INTEGER NOT NULL DEFAULT 0,
            songs      TEXT NOT NULL DEFAULT '[]',
            changed    REAL NOT NULL,
            changed_by TEXT NOT NULL DEFAULT ''
        )
        """,
    ),
    # v13 — playlists made from the Player's local library.
    #
    # Playlist metadata and ordered file references are separate so a
    # description or cover can change without rewriting every track.
    (
        """
        CREATE TABLE IF NOT EXISTS player_playlists (
            id          TEXT PRIMARY KEY,
            owner       TEXT NOT NULL DEFAULT '',
            name        TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            cover       TEXT NOT NULL DEFAULT '',
            created_at  REAL NOT NULL,
            updated_at  REAL NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_player_playlists_owner "
        "ON player_playlists(owner, updated_at)",
        """
        CREATE TABLE IF NOT EXISTS player_playlist_tracks (
            playlist_id TEXT NOT NULL,
            position    INTEGER NOT NULL,
            path        TEXT NOT NULL,
            title       TEXT NOT NULL DEFAULT '',
            artist      TEXT NOT NULL DEFAULT '',
            album       TEXT NOT NULL DEFAULT '',
            duration_s  REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (playlist_id, position),
            UNIQUE (playlist_id, path),
            FOREIGN KEY (playlist_id) REFERENCES player_playlists(id)
                ON DELETE CASCADE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_player_playlist_tracks_path "
        "ON player_playlist_tracks(path)",
    ),
    # v14 — playlist tracks that are not in the library yet.
    #
    # A playlist imported from a streaming service keeps every song, the
    # ones never downloaded included. Those have no file: their `path` is a
    # "remote:" key, and what identifies the song once it is downloaded is
    # kept beside it, so the entry can be pointed at the file later.
    (
        "ALTER TABLE player_playlist_tracks ADD COLUMN isrc TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE player_playlist_tracks "
        "ADD COLUMN source_url TEXT NOT NULL DEFAULT ''",
    ),
    # v15 — Fix Local Files results, kept between scans.
    #
    # Every scan of a folder read every file again and asked Spotify about
    # each one: on a NAS share, the same long wait each time. One row per
    # file (core/local_scan_cache.py): the result the list shows, and the
    # size and modification time it was worked out for, so the next scan
    # shows it at once and redoes only what changed (or what is too old).
    (
        """
        CREATE TABLE IF NOT EXISTS local_scan_cache (
            path       TEXT PRIMARY KEY,
            mtime_ns   INTEGER NOT NULL,
            size       INTEGER NOT NULL,
            entry      TEXT NOT NULL,
            scanned_at REAL NOT NULL
        )
        """,
    ),
    # v16 — imported playlists that follow their source.
    #
    # A playlist imported from a provider remembers where it came from, so
    # songs added there later are added here too. `source_keys` is the JSON
    # list of every song the source has listed so far: a song is new only
    # when it is not in it, so one the user removed here stays removed.
    (
        "ALTER TABLE player_playlists ADD COLUMN source_url TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE player_playlists "
        "ADD COLUMN source_keys TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE player_playlists ADD COLUMN synced_at REAL NOT NULL DEFAULT 0",
    ),
    # v17 — what the Player has played (core/listening.py).
    #
    # One row per song per day, as Mornye mobile keeps its listening record:
    # the time heard and the plays counted (a play counts once a song has
    # been heard for 30 seconds). Home's mixes and recommendations and the
    # listener profile read it. `listening_sessions` keeps the last songs
    # played through or skipped, with the hour, for the profile's time of
    # day and play-through rate.
    (
        """
        CREATE TABLE IF NOT EXISTS listening (
            owner        TEXT NOT NULL DEFAULT '',
            day          TEXT NOT NULL,
            track_key    TEXT NOT NULL,
            path         TEXT NOT NULL DEFAULT '',
            title        TEXT NOT NULL DEFAULT '',
            artist       TEXT NOT NULL DEFAULT '',
            album        TEXT NOT NULL DEFAULT '',
            genre        TEXT NOT NULL DEFAULT '',
            year         INTEGER NOT NULL DEFAULT 0,
            format       TEXT NOT NULL DEFAULT '',
            bit_depth    INTEGER NOT NULL DEFAULT 0,
            sample_rate  INTEGER NOT NULL DEFAULT 0,
            milliseconds INTEGER NOT NULL DEFAULT 0,
            plays        INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (owner, day, track_key)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_listening_key ON listening(owner, track_key)",
        """
        CREATE TABLE IF NOT EXISTS listening_sessions (
            owner     TEXT NOT NULL DEFAULT '',
            at        REAL NOT NULL,
            track_key TEXT NOT NULL,
            outcome   TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_listening_sessions ON listening_sessions(owner, at)",
    ),
    # v18 — the Player's favorite songs (core/player_favorites.py): the
    # star in Now Playing and the "Favorite Songs" page. Keyed by the file.
    (
        """
        CREATE TABLE IF NOT EXISTS player_favorites (
            owner    TEXT NOT NULL DEFAULT '',
            path     TEXT NOT NULL,
            added_at REAL NOT NULL,
            PRIMARY KEY (owner, path)
        )
        """,
    ),
    # v19 — smart playlists (core/smart_playlists.py): the JSON rule set
    # that chooses a playlist's songs; '' for an ordinary playlist.
    ("ALTER TABLE player_playlists ADD COLUMN smart TEXT NOT NULL DEFAULT ''",),
    # v20 — the tags and covers changed in the library, so a change can be
    # undone (core/edit_history.py). `before`/`after` are JSON snapshots
    # with the cover as a hash; `mtime_ns`/`size` are the file after it.
    (
        """
        CREATE TABLE IF NOT EXISTS library_edits (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            owner    TEXT NOT NULL DEFAULT '',
            path     TEXT NOT NULL,
            at       REAL NOT NULL,
            source   TEXT NOT NULL DEFAULT '',
            summary  TEXT NOT NULL DEFAULT '',
            before   TEXT NOT NULL,
            after    TEXT NOT NULL,
            undone   INTEGER NOT NULL DEFAULT 0,
            mtime_ns INTEGER NOT NULL DEFAULT 0,
            size     INTEGER NOT NULL DEFAULT 0
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_library_edits_path "
        "ON library_edits(owner, path, id)",
    ),
    # v21 — the generic Link sync journal, shared by collections/history and
    # kept in the same transaction as the rows that caused each change.
    (
        """
        CREATE TABLE IF NOT EXISTS link_sync_state (
            id               INTEGER PRIMARY KEY CHECK (id = 1),
            device_id        TEXT NOT NULL,
            seq              INTEGER NOT NULL DEFAULT 0,
            apply_origin     TEXT,
            apply_updated_ms INTEGER
        )
        """,
        "INSERT OR IGNORE INTO link_sync_state (id, device_id, seq) "
        "VALUES (1, lower(hex(randomblob(16))), 0)",
        """
        CREATE TABLE IF NOT EXISTS link_sync_changes (
            kind       TEXT NOT NULL,
            scope      TEXT NOT NULL DEFAULT '',
            key        TEXT NOT NULL,
            seq        INTEGER NOT NULL,
            updated_ms INTEGER NOT NULL,
            deleted    INTEGER NOT NULL DEFAULT 0,
            origin     TEXT NOT NULL,
            data       TEXT,
            PRIMARY KEY (kind, scope, key)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_link_sync_changes_seq "
        "ON link_sync_changes(seq)",
    ),
    # v22 — a web database may hold several accounts, though one Link host
    # serves one of them; keep each account's journal rows apart.
    (
        "ALTER TABLE link_sync_changes RENAME TO link_sync_changes_v21",
        """
        CREATE TABLE link_sync_changes (
            kind       TEXT NOT NULL,
            scope      TEXT NOT NULL DEFAULT '',
            key        TEXT NOT NULL,
            seq        INTEGER NOT NULL,
            updated_ms INTEGER NOT NULL,
            deleted    INTEGER NOT NULL DEFAULT 0,
            origin     TEXT NOT NULL,
            data       TEXT,
            owner      TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (owner, kind, scope, key)
        )
        """,
        "INSERT INTO link_sync_changes "
        "(kind, scope, key, seq, updated_ms, deleted, origin, data, owner) "
        "SELECT kind, scope, key, seq, updated_ms, deleted, origin, data, '' "
        "FROM link_sync_changes_v21",
        "DROP TABLE link_sync_changes_v21",
        "CREATE INDEX IF NOT EXISTS idx_link_sync_changes_seq "
        "ON link_sync_changes(seq)",
        "CREATE INDEX IF NOT EXISTS idx_link_sync_changes_owner_seq "
        "ON link_sync_changes(owner, seq)",
        """
        CREATE TABLE IF NOT EXISTS link_wishlist_tracks (
            owner      TEXT NOT NULL DEFAULT '',
            track_key  TEXT NOT NULL,
            track_json TEXT NOT NULL,
            added_at   REAL NOT NULL,
            PRIMARY KEY (owner, track_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS link_favorite_artists (
            owner       TEXT NOT NULL DEFAULT '',
            artist_key  TEXT NOT NULL,
            artist_json TEXT NOT NULL,
            added_at    REAL NOT NULL,
            PRIMARY KEY (owner, artist_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS link_remote_loved_tracks (
            owner      TEXT NOT NULL DEFAULT '',
            track_key  TEXT NOT NULL,
            track_json TEXT NOT NULL,
            added_at   REAL NOT NULL,
            PRIMARY KEY (owner, track_key)
        )
        """,
    ),
    # v23 — per-author daily listening totals exchanged by Link. The listening
    # table remains the view read by the Player; sync rows retain each author's
    # counters and map their keys onto this database's local song key.
    (
        "ALTER TABLE listening ADD COLUMN artwork TEXT",
        """
        CREATE TABLE link_history_sync_state (
            owner TEXT PRIMARY KEY NOT NULL DEFAULT '',
            device_id TEXT NOT NULL,
            seq INTEGER NOT NULL DEFAULT 0,
            applying INTEGER NOT NULL DEFAULT 0,
            seeded INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE link_history_sync (
            owner TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL,
            day TEXT NOT NULL,
            track_key TEXT NOT NULL,
            local_key TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            artist TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            artwork TEXT,
            milliseconds INTEGER NOT NULL DEFAULT 0,
            plays INTEGER NOT NULL DEFAULT 0,
            seq INTEGER NOT NULL,
            PRIMARY KEY (owner, origin, day, track_key)
        )
        """,
        "CREATE INDEX idx_link_history_sync_seq ON link_history_sync(owner, seq)",
        "CREATE INDEX idx_link_history_sync_origin_key "
        "ON link_history_sync(owner, origin, track_key)",
        """
        CREATE TRIGGER link_history_sync_insert
        AFTER INSERT ON listening
        WHEN (NEW.milliseconds > 0 OR NEW.plays > 0)
          AND EXISTS (
            SELECT 1 FROM link_history_sync_state
            WHERE owner=NEW.owner AND applying=0
          )
        BEGIN
            UPDATE link_history_sync_state SET seq=seq+1 WHERE owner=NEW.owner;
            INSERT OR IGNORE INTO link_history_sync
                (owner, origin, day, track_key, local_key, title, artist, album,
                 artwork, milliseconds, plays, seq)
            SELECT NEW.owner, device_id, NEW.day, NEW.track_key, NEW.track_key,
                   NEW.title, NEW.artist, NEW.album, NEW.artwork, 0, 0, seq
            FROM link_history_sync_state WHERE owner=NEW.owner;
            UPDATE link_history_sync SET
                milliseconds=milliseconds+MAX(NEW.milliseconds, 0),
                plays=plays+MAX(NEW.plays, 0),
                title=NEW.title, artist=NEW.artist, album=NEW.album,
                artwork=NEW.artwork,
                seq=(SELECT seq FROM link_history_sync_state WHERE owner=NEW.owner)
            WHERE owner=NEW.owner
              AND origin=(SELECT device_id FROM link_history_sync_state WHERE owner=NEW.owner)
              AND day=NEW.day AND track_key=NEW.track_key;
        END
        """,
        """
        CREATE TRIGGER link_history_sync_update
        AFTER UPDATE ON listening
        WHEN (NEW.milliseconds > OLD.milliseconds OR NEW.plays > OLD.plays)
          AND EXISTS (
            SELECT 1 FROM link_history_sync_state
            WHERE owner=NEW.owner AND applying=0
          )
        BEGIN
            UPDATE link_history_sync_state SET seq=seq+1 WHERE owner=NEW.owner;
            UPDATE link_history_sync SET
                milliseconds=milliseconds+MAX(NEW.milliseconds-OLD.milliseconds, 0),
                plays=plays+MAX(NEW.plays-OLD.plays, 0),
                title=NEW.title, artist=NEW.artist, album=NEW.album,
                artwork=COALESCE(NEW.artwork, artwork),
                seq=(SELECT seq FROM link_history_sync_state WHERE owner=NEW.owner)
            WHERE owner=NEW.owner
              AND origin=(SELECT device_id FROM link_history_sync_state WHERE owner=NEW.owner)
              AND day=NEW.day AND track_key=NEW.track_key;
        END
        """,
    ),
    # v24 — how far a queued download has got (core/job_queue.py): the
    # tracks finished, failed and skipped so far, as JSON. A finished job
    # restored after a restart still says "12 of 12" rather than "0 of 12".
    ("ALTER TABLE jobs ADD COLUMN progress TEXT NOT NULL DEFAULT '{}'",),
    # v25 — what the upkeep check read from each file (core/upkeep.py).
    (
        """
        CREATE TABLE IF NOT EXISTS upkeep_checks (
            path       TEXT PRIMARY KEY,
            mtime_ns   INTEGER NOT NULL,
            size       INTEGER NOT NULL,
            has_cover  INTEGER NOT NULL,
            has_lyrics INTEGER NOT NULL
        )
        """,
    ),
    # The lyrics' words, for searching (core/upkeep.py): NULL until read,
    # '' when there are none.
    (
        "ALTER TABLE upkeep_checks ADD COLUMN lyrics TEXT",
        # Without accents, only where that differs from `lyrics` casefolded.
        "ALTER TABLE upkeep_checks ADD COLUMN lyrics_folded TEXT",
        "UPDATE upkeep_checks SET lyrics = '' WHERE has_lyrics = 0",
    ),
    # M3U files found in the library folders (core/m3u_library.py).
    (
        """
        CREATE TABLE IF NOT EXISTS m3u_playlists (
            path     TEXT PRIMARY KEY,
            root     TEXT NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size     INTEGER NOT NULL,
            entries  TEXT NOT NULL
        )
        """,
    ),
)


def _apply_migrations(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    current = int(row[0]) if row and row[0] is not None else 0

    for index, statements in enumerate(_MIGRATIONS, start=1):
        if index <= current:
            continue
        # One transaction per migration: a half-applied schema change is the
        # one state no amount of retrying recovers from.
        with conn:
            for statement in statements:
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (index,))
        logger.debug("[db] applied migration v%d", index)


def _new_connection(path: Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(path),
        # Long enough to ride out another thread's write transaction, short
        # enough that a genuinely stuck lock surfaces instead of hanging the
        # request forever.
        timeout=15.0,
        # Explicit transactions via `with conn:`. "DEFERRED" is what the
        # legacy `""` value means anyway, and unlike `""` it is what the
        # stdlib actually documents (and what typeshed accepts).
        isolation_level="DEFERRED",
    )
    conn.row_factory = sqlite3.Row
    # WAL lets the request thread read while a worker thread writes. It is a
    # property of the database file, not the connection, so setting it on
    # every connect is a no-op after the first.
    with_wal = str(path) != ":memory:"
    if with_wal:
        conn.execute("PRAGMA journal_mode=WAL")
        # A checkpoint leaves the WAL at its largest size; past this it is
        # cut back, so one long write does not keep a file as big as the
        # database beside it.
        conn.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def connection() -> sqlite3.Connection:
    """This thread's connection, opening (and migrating) it on first use."""
    path = db_path()
    key = str(path)
    existing = getattr(_local, "conn", None)
    if existing is not None and getattr(_local, "path", None) == key:
        return existing

    if existing is not None:
        # The path changed under us — only really happens in tests, where a
        # fixture repoints DB_PATH_ENV between cases.
        try:
            existing.close()
        except sqlite3.Error:
            pass

    with _init_lock:
        # Opened under the lock too: switching a new file to WAL does not wait
        # for another thread doing the same, it fails with "database is locked".
        try:
            conn = _new_connection(path)
        except sqlite3.Error as exc:
            msg = f"Could not open the Mornye database at {path}: {exc}"
            raise DatabaseError(msg) from exc
        if key not in _migrated:
            try:
                _apply_migrations(conn)
            except sqlite3.Error as exc:
                conn.close()
                msg = f"Could not initialise the Mornye database at {path}: {exc}"
                raise DatabaseError(msg) from exc
            _migrated.add(key)

    _local.conn = conn
    _local.path = key
    return conn


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """A write transaction on this thread's connection.

    Commits on a clean exit, rolls back on an exception — `with conn:` does
    exactly that, and this only adds the connection lookup so callers don't
    each repeat it.
    """
    conn = connection()
    with conn:
        yield conn


def close_thread_connection() -> None:
    """Closes this thread's connection, if it has one. Mostly for tests."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass
        _local.conn = None
        _local.path = None


def reset_for_tests() -> None:
    """Forgets every cached connection and migration marker in this process.

    Only the calling thread's connection can actually be closed from here —
    another thread's `sqlite3.Connection` must not be touched from this one —
    so this clears the *migration* memo and leaves other threads to notice
    the path change themselves on their next `connection()` call.
    """
    close_thread_connection()
    with _init_lock:
        _migrated.clear()


# ─────────────────────────────────────────────────────────────
#  Small helpers shared by the modules that use the store
# ─────────────────────────────────────────────────────────────


def dumps(value: Any) -> str:
    """JSON for a TEXT column, never raising on something unserialisable.

    A payload that cannot be encoded is stored as an explicit marker rather
    than aborting the write: losing the detail of one job's arguments is a
    great deal better than losing the job.
    """
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps({"__unserializable__": True})


def loads(text: str | None, fallback: Any = None) -> Any:
    if not text:
        return fallback
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return fallback


def now() -> float:
    return time.time()


def get_meta(key: str, default: str | None = None) -> str | None:
    """Reads one `meta` row. Never raises."""
    try:
        row = (
            connection()
            .execute("SELECT value FROM meta WHERE key = ?", (key,))
            .fetchone()
        )
        return row["value"] if row is not None else default
    except Exception:
        logger.debug("[db] could not read meta %s", key, exc_info=True)
        return default


def set_meta(key: str, value: str = "1") -> None:
    """Writes one `meta` row. Never raises."""
    try:
        with transaction() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
    except Exception:
        logger.debug("[db] could not write meta %s", key, exc_info=True)
