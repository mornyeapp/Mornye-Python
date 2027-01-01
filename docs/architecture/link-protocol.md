# Mornye Link: what the computer answers beyond protocol 1

For the Mornye app (the phone). Protocol 1 is the one the app already speaks
(`link_desktop_ops.dart`, `link_desktop_host.dart`): pairing, `/rest/*`
(OpenSubsonic), the push socket, and the player ops `state`, `command`,
`handoff/*`, `queue/add`, `player/details`, `resolve`, `PUT files/…`.
Everything below is additive. An app that ignores it keeps working; an app
that uses it checks `features` first.

`features` is in `GET /mornye/v1/info` and in the socket's `welcome`:

| Feature | What it adds |
| --- | --- |
| `connect.devices` | The account's devices; "Play on" from the phone |
| `playlists` | The Player's playlists, read and edited from the phone |
| `pair.pake` | Pairing with the PIN through a key exchange |
| `pair.compare` | Pairing without a PIN: a code compared on both screens, or trusted network |
| `downloads`, `open` | Queue downloads on the host and open an HTTP(S) link in its browser |
| `downloads.jobs` | The download queue as whole jobs with their progress; pause, resume, cancel, retry |
| `transfers.wait` | A phone's song transfer waits through a drop and goes on |
| `permissions` | What this device may do here, sent on connection and at each change |

`collections` is part of Link protocol 1 and is available without a feature
flag.

## Public TLS endpoint

The Python host has an opt-in advertisement for a public HTTPS endpoint. It is an additive top-level object in both `info` and `welcome`:

```json
{"public": {"url": "https://music.example.net", "tls": "public"}}
```

The host emits it only with `MORNYE_LINK_PUBLIC_TLS=1` and an explicit
`https://` `MORNYE_LINK_PUBLIC_URL`. It is not a `FEATURES` entry. The app
reads it since 5.5.1 (`LinkPublicEndpoint` in `link_protocol.dart`) and
offers it as `suggestedPublicAddress`; older clients ignore the unknown
top-level field and keep using their saved address.

Pairing still happens over the LAN (or through TCP passthrough), where the
phone sees and checks the Link certificate fingerprint before it sends the
PIN. The Link fingerprint and server ID recorded during pairing remain the
host identity. A future client may use the advertised URL only for later
connections, after validating the public TLS certificate chain and hostname
and confirming the endpoint reports the already-paired Link identity. Public
TLS authenticates the public endpoint; it does not replace the Link identity
check or retroactively make an unverified first contact safe.

Once the person saves the public address, the app checks it on every
connection: `GET info` through it must answer the paired `serverId` and the
Link certificate `fingerprint` (not the public certificate's), and the
`welcome` the paired `serverId`. Otherwise the app reports
`identity_mismatch`, stops using that address and goes back to the LAN one.
A reverse proxy must therefore reach this host's own `info` and socket.

Ops are `/mornye/v1/<op>` with `Authorization: Bearer <apiKey>`, JSON in and
out, and the usual errors (`{"error": "<code>", "message": "…"}`: 400
`invalid`, 404 `not_found`, 503 `unavailable`). A `GET` takes its arguments
as query parameters.

## Permissions: what each device may do

A paired device may do everything until its owner narrows it in Settings ›
Mornye Link › **Permissions**. Pairing again keeps the choices and closes the
socket opened with the old key (4409); unpairing deletes them.
`core/link_permissions.py` has the tables: every op, Subsonic method and
socket frame, both ways, is listed there.

| Name | What it covers | Needs |
| --- | --- | --- |
| `player` | The player, its queue, `devices`, `together/*`, `PUT files/…?for=player` | |
| `catalog` | Browsing and search, covers, lyrics, `resolve` | |
| `stream` | `/rest/stream` and `/rest/download` | `catalog` |
| `transfers` | `transfers/offer`, `PUT files/…?for=transfers`, `phone/*`, `downloads*`, `open` | `catalog`, `stream` |
| `collections` | Playlists, favorites, history, `scrobble`, `setRating`, starred album lists | `catalog` |
| `settings` | `preferences*` | |
| `files` | `library/jobs` | `catalog` |
| `relay` | A phone's own setting: sent, but nothing here needs it | `player` |

A permission whose requirement is off is kept but not in force. Only those in
force are sent, in the order above.

A `hello` with `permissions` in its `features` gets `"permissions": [...]` in
the `welcome` and `{"type": "permissions", "permissions": [...]}` at each
change, which applies at once: an upload under way is cut off with the 403
and nothing of it stays. A regained permission is followed by whole
snapshots, not deltas. What is refused:

- `/mornye/v1`: 403 `{"error": "forbidden", "permission": "<name>",
  "message": "…"}`, before the body is read. `permission` is `all` when no
  single one would do, or for an op the tables do not list.
- `/rest`: Subsonic error 50 with a `permission` field, HTTP 200; HTTP 403
  for `stream`, `download` and `getCoverArt`.
- A socket frame is dropped; an app with the feature is told
  `{"type": "refused", "about": "<type>", "permission": "<name>"}`.
- A push the device may not have is not sent, and nothing says so.

`permissions.json`, next to `devices.json`, holds only the narrowed devices:
`{"version": 1, "devices": {"<deviceId>": ["player", …]}}`. If it cannot be
read, every paired device is left with nothing until the owner chooses again.

Losing `player` ends Play together, losing `transfers` stops that device's
transfers, and losing `files` or unpairing stops its library jobs after the
current song. A song offered to a device without `stream` has no direct
download link. A link already given works until it expires.

While the computer's player is turned off (Settings › App), `player` is not in
force for any device and is left out of the list sent, but nothing is written
to `permissions.json`. `relay`, the phone's own setting, is still sent, and
`subsonic/getPlayQueue` and `savePlayQueue` (also in `/rest`) keep working. A
`PUT files/…` naming no `for` needs `transfers`.

## Host dispatch and sync journal

The host registers each operation with `LinkHostRouter` in
`core/connect/router.py`; registrations may be exact paths or feature
namespaces. A path with the wrong method returns `invalid`, an unknown path
returns `not_found`, and an unexpected handler error is logged and returned
as `unavailable`.

The shared SQLite journal in `core/connect/link_sync.py` gives the database a
random sync id and a sequence. It keeps the newest change per
`(kind, scope, key)`, including deletion tombstones. Pages skip changes from
the requesting sync id; peer changes keep their original `origin` and
`updatedMs` when forwarded. The store can attach SQLite triggers to feature
tables so writes from the web UI, Subsonic, or restore paths enter the same
journal.

## `pair.pake`: pairing with the PIN

As the app's own server does since 5.6.0 (`crates/link/src/pake.rs`;
`mornye/core/link_exchange.py` here). Both endpoints are unauthenticated.
Pin the certificate fingerprint from `info` (or mDNS `fp`) before sending
anything.

1. `POST pair/start` `{"deviceId", "method": "pin", "message"}` →
   `{"session", "message"}`. The messages are SPAKE2 over Ed25519, unpadded
   base64url. The identities are `mornye-link-pair-v2:phone:<deviceId>` and
   `mornye-link-pair-v2:computer:<serverId>:<fingerprint>`, the password
   `pin:<PIN>`; each side uses the fingerprint it sees itself.
2. `POST pair/finish` `{"session", "name", "platform", "confirm"}` →
   `{"confirm", "apiKey", "serverId", "name", "fingerprint"}`. Each
   `confirm` is an HMAC-SHA256 under a key derived (HKDF-SHA256) from the
   exchange. The device keeps nothing until the computer's one is right.

Refusals: 400 `invalid`, 403 `pairing_closed`, `session_expired` (30 s
between the two) or `bad_proof` (five close the window), 429
`rate_limited`. The method `qr`, for a scanned code, is refused: no code to
scan is shown here.

`POST pair`, the way before `pair.pake`, let someone in between find the PIN
offline. It pairs nothing any more and answers `update_required`. Devices
paired that way keep their keys.

## `pair.compare`: pairing without a PIN

For the person who does not want to type a PIN: the phone asks, both screens
show the same six digits, and the person allows it here. With "Trust this
network" on, a new device on the local network is let in at once.

### `POST pair/request`

`{"deviceId", "commitment"}` → `{"requestId", "value"}`. The device commits
to 32 random bytes before it sees the computer's. Nobody is asked yet. 429
`rate_limited` past 10 starts from one address, or 20 in all, in 10 minutes.

### `POST pair/reveal`

`{"requestId", "deviceId", "name", "platform", "value"}`, within 30 s:

- **200**, paired at once (trusted network):
  `{"status": "approved", "compared": false, "apiKey", "serverId", "name",
  "fingerprint"}`. Only for a device that is not paired yet, once a minute
  per address and five times in 10 minutes; otherwise a person is asked.
- **202**, someone must allow it:
  `{"status": "pending", "requestId", "expiresMs"}`. The request lives two
  minutes. Asking again from the same device replaces it, with a new code.
- **403** `bad_reveal`: not the value committed to, or another certificate.
- **404** `not_found`: unknown, used or expired.
- **429** `rate_limited`: another device waits from this address, or five
  already do.

### `POST pair/wait`

`{"requestId", "deviceId"}`. Holds the connection up to 25 s for the answer,
then answers `{"status": "approved", "compared": true, …}`,
`{"status": "denied"}`, `{"status": "expired"}`, or `{"status": "pending"}`
(call it again). **404** `not_found` for an unknown request.

The person on the asking device agrees too before it keeps the key: someone
in between could have answered "approved".

## `connect.devices`: choose where it plays

The computer keeps one list of devices per account: the desktop window,
browser tabs, the server's own speaker, cast receivers, every connected
phone. One of them is **active** (what plays). As in Spotify Connect,
picking another one moves playback there.

### `GET devices`

```json
{
  "activeId": "mac",
  "targetId": "mac",
  "devices": [
    {"id": "mac", "name": "MacBook", "kind": "window", "canPlay": true,
     "active": true, "self": false, "state": { "...": "a player.state" }},
    {"id": "phone:3f2a…", "name": "Pixel", "kind": "phone", "canPlay": true,
     "active": false, "self": true}
  ]
}
```

- `kind`: `window`, `browser`, `phone`, `cast`, `server`, `mornye` (another
  computer).
- `self`: the phone asking.
- `targetId`: the device this phone's ops reach when they name none. It is
  the active device, unless that is this phone; then the computer.
- `state` is present when the device reported one (same shape as
  `player.state`).

### Socket frame `devices`

The same body with `"type": "devices"`, sent after the first
`player.state` that follows `welcome`, and again whenever a device joins,
leaves, is renamed, or another one becomes active.

### `POST transfer`

```json
{"target": "phone:9c1e…", "playing": true}
```

"Play on": what plays now (its queue and position) moves to `target`, and
the device that played is paused. `playing` is optional (default: as it
was). The target may be any device in `devices`, this phone included: a
phone picked as target gets the `command` frame `play_queue`, exactly as for
"Continue on phone". Answers the new `devices` body. `404 not_found` for an
unknown id, `400 invalid` for a device that cannot play, `503 unavailable`
when nothing plays.

### `target` on the player ops

`GET state`, `POST command`, `POST handoff/play`, `GET handoff/current` and
`POST queue/add` take an optional `"target": "<device id>"`. Without it they
reach `targetId`, as before. With it:

- `command`: the command goes to that device (`{"action": "pause",
  "target": "tab-1"}`).
- `handoff/play`: the phone's queue plays on that device;
  `handoff/append` then follows to the same device.
- `state`, `handoff/current`: that device's state.

### A phone playing on its own

The phone's own `player.state` frames (protocol 1) pause nothing on the
computer, as before. What changed: when nothing else plays, the playing
phone becomes the active device, so a Mornye window opened then shows
"playing on Pixel" and can control it with `command` frames to the phone.
Keep sending `player.state` while playing, and once more when it pauses.

Also send one with `"playing": false` as soon as playback leaves the phone
("Play on" another device, the phone becoming a remote). A connected phone
that said it plays and then sends nothing for 45 s is shown paused where it
stopped: a phone paired with several computers reports only to the one it
uses. A phone still
reported as playing becomes the active device again the moment the one it
handed playback to pauses, and that device loses its own controls (pause,
skip, volume) to the phone. The computers do the same with each other.

### A phone that was handed playback

When playback moves to phone B, phone B is the active device. Every other
phone then sees phone B in `state` / `player.state` and controls it with
`command`: the computer forwards commands to phone B as `command` frames,
which it already handles. Phone B itself keeps seeing the computer.

## `playlists`: the same playlists on every device

These are the Player page's playlists (not Subsonic's `getPlaylists`, which
is a separate list kept for other Subsonic apps). A playlist may hold songs
that are not downloaded yet (imported from a provider): they have no
`songId`.

Errors as above, plus `409 conflict` (see `baseUpdatedMs`).

### A track

A TrackRef, as in the player ops, plus three fields:

```json
{"title": "Alpha", "artist": "Ann", "album": "A", "durationMs": 200000,
 "isrc": "USAAA0000001", "matchKey": "…", "songId": "so-…", "serverId": "…",
 "key": "so-…", "downloaded": true, "sourceUrl": "https://…"}
```

- `songId` / `serverId`: only for a song in this library; play it with
  `/rest/stream?id=<songId>` or hand it over like any queue entry.
- `key`: opaque. Sending `{"key": "…"}` back keeps that entry exactly.
- `downloaded`: false for a song the library does not have yet.
- `sourceUrl`: the song's provider link, when the import knew it.

### `GET playlists`

```json
{"playlists": [{"id": "…", "name": "Mix", "description": "",
  "trackCount": 42, "downloadedCount": 40, "durationMs": 9876000,
  "createdMs": 1764240000000, "updatedMs": 1764243600000,
  "hasCover": true, "followsUrl": "", "syncedMs": 0}]}
```

Newest change first. `updatedMs` is the playlist's version: keep it to know
when to reload, and to send as `baseUpdatedMs`. `followsUrl` is the provider
playlist it follows (the computer adds the songs added there); "" if none.

### `GET playlists/get?id=…`

`{"playlist": {…the summary…, "tracks": [track, …]}}`

### `GET playlists/cover?id=…`

`{"cover": "data:image/jpeg;base64,…"}` ("" when there is none). Kept out
of the list because covers are large; reload it when `updatedMs` changes.

### `POST playlists/create`

```json
{"name": "Road trip", "description": "", "cover": "data:image/…",
 "tracks": [{"title": "Beta", "artist": "Bob", "isrc": "…"}]}
```

Only `name` is required. Each track is a TrackRef: a song this library has
(by `songId`, ISRC, then title/artist/duration) is stored as that file,
anything else as not downloaded. The cover is re-encoded to a 512 px JPEG.
Answers `{"playlist": {…with tracks…}}`.

### `POST playlists/update`

```json
{"id": "…", "baseUpdatedMs": 1764243600000, "name": "New name",
 "tracks": [{"key": "so-…"}, {"key": "remote:isrc:…"}, {"title": "New song"}]}
```

Every field but `id` is optional and only what is sent changes:

- `name`, `description`.
- `cover`: a data URL replaces it, "" removes it.
- `tracks`: the whole new list, in order (add, remove and reorder are all
  this). Entries the phone got send their `key`; new ones are TrackRefs.
- `baseUpdatedMs`: the `updatedMs` the edit was made on. When the playlist
  changed since (on the computer, or on another phone), nothing is written
  and the answer is `409 conflict`: reload it, apply the edit again, resend.
  Without it the edit wins.

Answers `{"playlist": {…with tracks…}}`.

### `POST playlists/delete`

`{"id": "…"}` → `{"ok": true}`.

### Socket frame `playlists.changed`

```json
{"type": "playlists.changed", "ids": ["…"], "deleted": false}
```

After every change to the account's playlists, wherever it was made (the
Player page, this phone, another phone, the computer following a provider
playlist). `deleted: true` when they are gone. Reload what is shown.

## `history`: listening totals by author and day

`GET /mornye/v1/history?since=<cursor>&device=<id>&limit=<n>` uses the
collection cursor envelope and returns `events` instead of `changes`:

```json
{"device":"<server sync id>","cursor":12,"latest":12,"more":false,
 "events":[{"origin":"<author id>","day":"2026-11-30",
   "trackKey":"song|artist","title":"Song","artist":"Artist",
   "album":"Record","ms":180000,"plays":1}]}
```

Each event is one author's cumulative listening time and play count for one
track on one day. `POST history` accepts `{"device":"<id>","events":[…]}`;
replaying an event adds only the growth since the last value received. The
server maps a peer's track key to an existing local key by matching title and
artist, and retains per-author totals so different devices can contribute
without counting a resend twice. Player playback, forwarded Subsonic
`scrobble`, and received phone events all update the same listening record.

### `history/artwork`

`GET history/artwork?after=<trackKey>` pages missing track descriptors and
the identities of covers already available on this host. `POST` takes
`{"want":[…]}` to return up to four covers, or
`{"covers":[…]}` to save covers another device supplied. Local paths are
never sent. Image transfers use bounded JPEG thumbnails; each host stores
received artwork locally and keeps an existing usable cover.

## `collections`: offline-first collection sync

`GET /mornye/v1/collections?since=<cursor>&device=<id>&limit=<n>` returns
the next page:

```json
{"device":"<server sync id>","cursor":12,"latest":12,"more":false,
 "changes":[{"kind":"loved","key":"l:<song id>","updatedMs":1764243600000,
             "origin":"<device id>","deleted":false,
             "data":{"track":{"title":"Song","artist":"Artist"},"addedMs":1764243500000}}]}
```

Send the next request with the returned `cursor` while `more` is true. If
`since` is ahead of the server's latest sequence, the reply resets to the
current cursor. The server omits changes authored by the requesting
`device`.

`POST /mornye/v1/collections` accepts
`{"device":"<device id>","changes":[…]}`. Changes are retained by
(`kind`, playlist id, key), including deletion tombstones. Concurrent edits
use `updatedMs`, then lexicographically greater `origin` as the tie-break.
Kinds are `loved`, `wishlist`, `playlist`, `playlistTrack`, and
`favoriteArtist`; playlist tracks carry `playlistId`. The server sends a
`{"type":"collections.changed"}` socket frame when the journal changes.

Player favorites and playlists seed and update this journal. Paired
Subsonic `star`/`unstar` and playlist operations use the same Player tables.
Tracks and artists absent from the local library remain in the journal and
portable collection tables. Playlist `coverUrl` is kept only for external
HTTP(S) hosts; local files and loopback URLs are dropped.

## Sound preferences: `POST preferences`

`POST /mornye/v1/preferences` accepts `{"device":"<device id>","items":[…]}`
and returns the host's complete item set after merging. It synchronizes
`eqPreset` items (named presets and their settings), supported `setting` items
(normalization and AutoMix), and `songLyricOffset` items keyed by normalized
`title|artist`. Lyric offsets are clamped to -2000…2000 ms; zero is omitted.

Each item keeps its author and timestamp. The last writer wins per kind and
key, ordered by `updatedMs` and then lexicographically by `origin`; deletion
tombstones are retained up to the bounded tombstone limit. The server persists
this store separately from profile and app preferences, then sends
`{"type":"preferences.changed"}` to connected peers after a winning change.
The host retains and forwards EQ presets and sound settings without applying
them to its own player.

## `downloads` and `open`

These features are announced when the web app has connected Link to its
persistent download queue. `downloads` (and `downloads.jobs`) are left out
while **Accept downloads from phones** is off (the Link page, or
`MORNYE_LINK_DOWNLOADS=0`, which wins over the page); `open` stays. Then every
`downloads` op, `downloads/<job>/…` included, answers `404 not_found`
"Downloads are turned off on this computer", and `downloads.subscribe` is
ignored. When the setting changes, the host closes connected sockets with code
`1012` ("features changed"): the app reconnects and reads the new `features`
from `welcome`, the only place it reads them. `GET /mornye/v1/downloads` returns the newest 200
queue tracks as `{"items":[{"id","title","artist","status","progress"}]}`.
`POST downloads` accepts either `{"tracks":[…],"quality":"…",
"playlistName":"…"}` or a supported Spotify/catalogue `{"url":"…"}`. Jobs use the
same account queue and download worker as the web app. Status changes reach
connected phones as full `downloads.changed` snapshots; phones that send
`downloads.subscribe` receive an initial snapshot and subsequent
`downloads.delta` frames. The host bounds each request to 500 tracks and each
snapshot to 200 entries. `POST downloads` answers `{"queued": n}` and, from a
host with `downloads.jobs`, also `"job": "<id>"`: the job the request became.

The flat list does not change for `downloads.jobs`. A job that is paused is
listed as `queued` there, and a cancelled one as `failed`, the states an app
that predates `downloads.jobs` knows.

## `downloads.jobs`: whole jobs, their progress and controls

Announced with `downloads` when the host's queue has per-job controls (the
web app's persistent queue does). An app without it falls back to the flat
list above.

### `GET downloads?jobs=1`

The account's jobs, newest first, at most 100:

```json
{"jobs": [{
  "id": "3f2a…", "title": "Road trip", "kind": "playlist",
  "cover": "https://…/cover.jpg", "status": "downloading",
  "total": 12, "completed": 6, "failed": 0, "skipped": 1,
  "current": "Song seven", "created_at": 1765300000.5,
  "finished_at": null, "error": null
}]}
```

- `title`: the playlist or collection name the job was queued with; else the
  album, for an album; else the first track's title (`"Title + 3"` for more);
  else the link.
- `kind`: `album`, `playlist`, `artist` or `track` from the link it was
  queued from; else `playlist` with a playlist name, `track` for one track,
  `album` when every track has the same album, and `tracks` otherwise.
- `cover`: the job's cover, else its first track's `cover_url`; `""` when
  there is none.
- `status`: `queued`, `downloading`, `paused`, `completed`, `failed` or
  `cancelled`. `completed` says the job ran to the end, not that every track
  was found: see `failed`.
- `total`: tracks in the job. `completed`, `failed`, `skipped`: tracks done
  so far in this run, downloaded, not found, and already on disk. They count
  from zero each time the job runs again (resumed, retried, or restarted
  with the server), so a file downloaded before comes back as `skipped`.
- `current`: while `downloading`, the first track not yet counted, which is
  the one downloading (or one of them, with parallel downloads); else `""`.
- `created_at`, `finished_at`: seconds since the epoch; `finished_at` is
  `null` until the job is `completed`, `failed` or `cancelled`.
- `error`: why the job failed (`"Cancelled."` for a cancelled one), else
  `null`.

### `POST downloads/<job>/pause|resume|cancel|retry`

Each answers the job as above, after the change:

- `pause`: a `queued` job becomes `paused` and is not run. A `downloading`
  one finishes the tracks in flight, starts no more and then becomes
  `paused`; the answer still says `downloading`. Pausing a paused job is a
  no-op.
- `resume`: a `paused` job is `queued` again, behind what is already
  waiting. Resuming a queued or downloading job is a no-op.
- `cancel`: a `queued` or `paused` job becomes `cancelled` at once; a
  `downloading` one is stopped and becomes `cancelled` when the download has
  stopped.
- `retry`: a `failed` or `cancelled` job, or a `completed` one with failed
  tracks, is `queued` again; tracks already on disk are skipped.

A running download the host has no way to stop or wind down (rare: an old
REST job naming its own folder) runs to its end and ends as it would have,
not `paused` or `cancelled`.

Errors: a job of another account is `not_found`, the same as one that does
not exist, so a multi-user server tells no account about another's jobs. An
action the job's state does not allow (resuming a completed job) is
`409 conflict`. "Remove completed" has no op: the app hides jobs on its side.

### Socket: `downloads.subscribe` with `"jobs": 1`

```json
{"type": "downloads.subscribe", "jobs": 1}
```

The host answers with `downloads.jobs.changed` (`{"jobs": […]}`, as the
`GET`) and then sends `downloads.jobs.delta` whenever a job changes, a track
finishes or a job is added or drops out of the 100:

```json
{"type": "downloads.jobs.delta", "jobs": [<changed jobs>],
 "removed": ["<id>"], "order": ["<id>", …]}
```

`order` is there only when the order changed. Each phone has its own
baseline: a delta is relative to the last frame that phone was sent, and
subscribing again (after a reconnect) starts with a full snapshot. A phone
subscribed to jobs gets no `downloads.changed`/`downloads.delta` frames; a
later `downloads.subscribe` without `jobs` switches it back to the flat list.

`POST /mornye/v1/open` accepts `{"url":"https://…"}` and opens an HTTP(S)
link with the host's browser handler. Other schemes are rejected.

## Transfers: songs copied both ways

The desktop window and `--web` both run them. State is in memory and ends
with the Link process.

### Asking a phone for a file

A phone uploads only when asked. Playback and transfers share one request per
phone and file: `files.request` `{"name": "<fileId>.<suffix>"}`, with
`"keep": true` when the song is to be kept. The phone answers
`files.preparing` (still getting it ready), `files.sending`
`{"name", "file", "size"}` followed by `PUT files/<file>`, or `files.failed`
`{"name", "reason"}`. `file` has the same id and may have another audio
extension. Before `files.sending` a request waits up to 10 minutes: the phone
converts a song whole before its first byte, and sends `files.preparing` only
to hosts with `upload.resume`, which Mornye does not have. Any upload byte from
that phone starts the 10 minutes again (the request may be queued behind other
uploads); `files.preparing` does not. After `files.sending` it ends when no
byte of that file arrives for 60 seconds; a repeated message does not count. A
whole song has no time limit while bytes arrive. An unanswered request is sent
again every 3 seconds (a phone ignores one for a file it is still on) and when
the phone's socket returns.

`PUT files/<name>` answers 507 `{"error": "no_space"}` on a full disk, and
401 when the phone is unpaired while sending; nothing of the upload stays. An
upload is at most 2 GiB. A file already in `received/` is replaced only by a
device that was asked for it; other uploads of that name are answered 200 and
dropped. `received/` keeps at most 4 GiB, oldest first to go; files in a play
queue, the last hand-off, where the Player stopped, still arriving, asked for
or waiting to be transferred stay. A song played from a phone's library uses
the smaller `.mp4` copy when `received/` already has one.

### `POST transfers/offer` (phone to computer)

`{"transferId", "songs", "wait"?}`: a 32-character lowercase hex id and up to
1000 song records (`fileId`, `suffix`, `title` and metadata). The host replies
`{"accepted": n}` and takes the songs one at a time. A song that cannot be
taken (malformed, or over 2 GiB) is `failed` and the others go on; only an
offer with none is refused. A song the library has is
`skipped` without being asked for. Each other one is requested with `keep`,
tagged from the offer and put under the Link account's download folder with a
name Windows accepts too. Nothing is overwritten: a song of the same name is
skipped only when it is surely the same (the same bytes, or the same tags,
track, disc and length), and otherwise numbered. The socket receives `transfers.status`
(`state`, `total`, `index`, `received`, `size`, `skipped`, `failed`,
`reason`, `waiting`), with byte progress at most four times a second, and
`catalog.changed` after saved files are scanned.

A transfer fails as a whole with `reason` `no_space` (full disk),
`forbidden` (the phone refused), `host_forbidden` (this computer's permissions
refuse it, checked before each song), `timeout` (three songs in a row unanswered)
or `disconnected`. `transfers.cancel` from the phone, or Stop in Settings,
ends it. Unpairing ends both directions. The last 200 finished transfers each
way are listed.

### `transfers.wait` (a feature flag)

A transfer offered with `"wait": true` survives a drop: its status says
`waiting`, the host keeps it three minutes, and it goes on with the song it
was copying when the phone is back. The phone posts the same offer again,
which the host answers with the transfer's status. One that gave up can be
taken up by that offer for a day. Finished songs are not asked for again.
Without `wait`, a drop fails the transfer as `disconnected`.

Resumable uploads and downloads (`upload.resume`, `download.resume`) are not
offered: an interrupted song is sent whole again.

### Computer to phone: `transfers.offer`

**Send to <phone>** (a song, album or playlist) and **Send queue** in the
**Play on** panel offer library songs in batches of at most 1000, with Link
library IDs (`l:<song id>`). The phone fetches audio and covers through its
paired Subsonic key and reports `transfers.status`. A phone that drops is
waited for three minutes. **Stop** sends `transfers.cancel`, sent again each
time the phone returns until it confirms; **Retry** offers the failed or unreached songs
as a new transfer and cancels the old id. **Save to this computer**, on songs
of a phone's library, is an incoming transfer the host starts itself, asking
with `files.request`. Mornye accepts the `l:` prefix on Subsonic `getSong`,
`stream`, `download` and `getCoverArt` requests.

While Link is running, a `watchdog` observer watches the configured library
roots (`MORNYE_DOWNLOAD_DIR` and `MORNYE_LIBRARY_SCAN_DIRS`) for audio and
supported sidecar changes. It coalesces events, allows at least 30 seconds
between scans, retries after 10 seconds if a scan is already active, and
broadcasts `catalog.changed` when the scan completes.

For later tag edits, the phone compares its saved copies against the computer's
Subsonic catalog. The catalog exposes title, artist, album, album artist, genre,
year, track, disc and ISRC, including the placeholder artist and album names
that the phone ignores when deciding whether a tag changed.

## Phone library source

`GET phone/catalog` returns the last committed version. A phone uploads
`POST phone/catalog` pages of up to 500 `LinkPhoneSong` records; the host
keeps a catalog only after the final page and stores cover files posted to
`phone/covers`. The Player can add **Phone library** as a source. Its rows
carry virtual `phone://<sourceId>/<fileId>.<suffix>` paths, and duplicates
already present in local library rows are omitted. If a cover is absent from
`phone/covers`, the host may download `coverUrl` from a public HTTP(S) address,
without redirects, with a timeout and a 5 MiB limit; the result is cached.

The first play asks for the file as above (without `keep`, so the phone may
send a smaller `.mp4` copy) and opens it once the upload is complete; this
host has no path for reading a growing upload.
Lyrics use
`files.lyrics.request`; `delete_phone_song` waits for `files.deleted` and keeps
a tombstone until the next catalog replaces it.

## Play together: `together/*`

`GET together/time` reports the account player's clock and state. `POST
together/start` records this host as leader or follower. `together.align`
accepts a timed cue and routes seek, pause and play through the active player
in Connect Hub; a missing track returns `found: false`. State changes and
local player actions reach the phone as `together.state` and `together.action`.
The host reports `canNudge: false` because its players do not expose
pitch-preserving temporary rate control. Disconnect ends the session without
pausing the player.

## Subsonic operations through Link

`subsonic/star` and `subsonic/unstar` accept `songs` (SongInfo records),
`albums` and `artists` references. `getStarred` and `getStarred2` return
`songIds`, `albumIds` and `artistIds`. Playlist operations are `getPlaylists`,
`getPlaylist`, `createPlaylist`, `updatePlaylist` and `deletePlaylist`;
playlist payloads use `songIds`, mutations carry SongInfo records in `songs`
or `songsToAdd`, and removals use `songIndexesToRemove`.

These routes write the Player favorite and playlist tables that `/rest` uses.
Their change listeners update the collection journal and broadcast
`collections.changed`, so Link and Subsonic clients share the same data.

## Library jobs: `library/jobs`

The Web handler implements `GET /mornye/v1/library/jobs`, which
returns supported actions and jobs belonging to the requesting phone. `POST`
accepts `id`, `action`, `songIds` and optional
`options`; it permits up to 100 catalog IDs (`l:` or `d:`), never file paths.
Retrying the same job ID and request returns the existing job. Reusing an ID
with different work is rejected. `{"id":"…","cancel":true}` cancels queued
work or stops the queue after its current file. Without the `files`
permission a device can still read and cancel its own jobs with these
requests, not start one; the socket frame `library.jobs` is refused whole.

Jobs run serially and push `library.job` snapshots with queued/running/completed
or cancelled status, per-file results and progress. Settings › Mornye Link also
shows recent jobs. The handler supports `readMetadata`, `editMetadata`,
`delete`, `replayGain`, `removeReplayGain`, `saveCover`, `saveLyrics`,
`convert`, `reEnrichPreview` and `reEnrich`. Re-enrichment previews tags,
cover art and lyrics, then checks the file has not changed before applying
approved edits. The host advertises `library.jobs` when its job handler is
configured.

## `/mornye/local/*`: the terminal on the same machine (not for phones)

`mornye link ...` (`tools/link_cli.py`) manages the running server through
these routes on the Link port. They are not part of the phone's protocol and
no `features` entry announces them. Every request carries
`X-Mornye-Control: <token>`, and comes from loopback (or from the
`MORNYE_LINK_BIND` address). The token, port and certificate fingerprint are
in `<data dir>/link/control.json` (mode 0600), written on every start with a
new token and removed on stop. The client pins the certificate before it
sends the token. A device's API key opens nothing here.

| Route | Answer |
| --- | --- |
| `GET status` | The Link page's status object |
| `POST pair` / `POST pair/end` | Opens / closes the PIN window; the status |
| `POST revoke {"deviceId"}` | Unpairs; 404 for an unknown id |
| `POST answer {"requestId","allow"}` | Answers a device waiting to connect; 404 when none waits with that id |

## Another computer as a Link client (no flag)

A computer running Mornye can pair with another one exactly as the phone
does (`pair.pake` or `pair.compare`, then the socket); see
`mornye/core/connect/link_peers.py`. Its `hello` carries
`"kind": "mornye"`, so the computer it connects to lists it in `devices`
with kind `mornye` (a computer), not `phone`. Nothing changes for the app,
except that `devices` may now hold `mornye` entries: show them as computers.
"Play on" works for them the same way (`transfer`).

## Word-by-word lyrics (no flag)

`getLyricsBySongId` follows OpenSubsonic `songLyrics` version 2: with
`enhanced=true` the answer adds `kind: "main"` and, for word-synced lyrics,
`cueLine` (word times in ms, `byteStart`/`byteEnd` inclusive UTF-8 offsets
into the line). `getOpenSubsonicExtensions` lists `songLyrics` `[1, 2]`.
Without `enhanced` the answer is the version 1 one.
