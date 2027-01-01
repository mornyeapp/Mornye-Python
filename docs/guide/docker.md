<!-- Extracted verbatim from README.md. The README had grown to 76 KB
     and 87 headings, which is past the point where either GitHub or
     PyPI renders it usefully. Nothing here was reworded in the split. -->

[← Back to the README](../../README.md)

# Docker & Headless Automation

## Docker Usage & Headless Automation

A Docker image is available for running Mornye on servers, NAS devices, or any headless environment. This page covers, in order: running it with Docker Compose, who the container runs as, where it keeps things, every environment variable it understands, and the `docker run` equivalents.

### Quick Start (Docker Compose)

The usual way to run Mornye on a server is `--web` mode: the GUI served over HTTP, with no virtual desktop involved.

```yaml
services:
  mornye:
    image: ghcr.io/mornyeapp/mornye-python:latest
    command: ["--web", "--host", "0.0.0.0", "--port", "8000"]
    ports:
      - "8000:8000"
    shm_size: "1gb"
    environment:
      PUID: "1000"
      PGID: "1000"
      MORNYE_REGISTRIES: "https://example.com/my-registry.json"
      MORNYE_WEB_TOKEN: "a-long-random-string"
      MORNYE_DOWNLOAD_DIR: /app/downloads
      MORNYE_DATA_DIR: /home/mornye/.mornye
      MORNYE_ANIMATED_ARTWORKS_ENABLED: "0"
      MORNYE_ANIMATED_ARTWORKS_API_URL: https://artwork.m8tec.top
      MORNYE_PROGRESS_BARS: "0"
    volumes:
      - ./downloads:/app/downloads
      - ./mornye-data:/home/mornye/.mornye
    restart: unless-stopped
```

```bash
mkdir -p downloads mornye-data
docker compose up -d
```

Then open `http://localhost:8000`.

- `--host 0.0.0.0` is required: the default (`127.0.0.1`) only accepts connections from inside the container. It also means the GUI is reachable by anything that can reach the published port, so set `MORNYE_WEB_TOKEN` (or use `--web-multiuser`, see [Authentication](quick-start.md#authentication---web-token)) unless the port never leaves a network you fully trust.
- `MORNYE_REGISTRIES` is the one variable you cannot skip: no extension registry is bundled, and without one there are no providers to download with.
- `shm_size: "1gb"`: a download can hit a Turnstile challenge, which launches a real Chromium. It crashes on Docker's default 64 MB `/dev/shm`.

**Mornye Link in Docker.** The example compose files publish the fixed phone
port `47710/tcp`. Set `MORNYE_LINK=1` to start Link; the phone app may need
the server's LAN address because mDNS discovery does not cross Docker's bridge
network. Pair with `docker exec <container> mornye link pair`. To use another
port, set `MORNYE_LINK_PORT` to the same value inside and outside the
container. `network_mode: host` also allows mDNS discovery on Linux, but then
remove the `ports` mappings. Keep `MORNYE_DATA_DIR` mounted: it contains the
Link server identity, certificate and paired-device keys.
For remote access, `MORNYE_LINK_PUBLIC_URL` advertises a public TCP
passthrough address; the current phone app requires the Link certificate to
pass through unchanged. `MORNYE_LINK_TRUSTED_PROXY` and
`MORNYE_LINK_PLAIN_HTTP=1` configure an IP-restricted HTTP upstream for a
TLS-terminating proxy. `MORNYE_LINK_PUBLIC_TLS=1` is provisional and does
not enable that path in the current phone app. See
[Mornye Link on a server](link-server.md) for working examples and limits.

Two ready-made files live in the repository root:

| File | Use it for |
| --- | --- |
| [`docker-compose.example.yml`](../../docker-compose.example.yml) | A minimal stack that builds from source, with an HTTP healthcheck |
| [`docker-compose.portainer.yml`](../../docker-compose.portainer.yml) | The published image, every variable below wired up, plus Watchtower auto-updates |

Not using Docker? [`templates/`](../../templates/) has a headless Python sync script and a systemd service for the same job.

### User and Permissions (PUID / PGID)

Mornye runs as an unprivileged user, UID/GID `1000` by default. To change it, set `PUID` and `PGID` to the owner of your mounted directories (`id -u` / `id -g` on the host):

```yaml
    environment:
      PUID: "1026"
      PGID: "100"
```

The container starts as root only long enough to hand the data directory to `PUID:PGID`, then drops to them permanently before starting anything else — Mornye, its extensions and the browser never run as root. This works for named volumes and for directories Docker created for you. The download directory is chowned at the top level only, never recursively: it may be a whole music library, on storage (NFS, mergerfs) where root is not allowed to chown at all, and a failure there is not treated as an error. `GUID` is accepted as an alias of `PGID`.

In this mode `docker exec` runs as root unless told otherwise, and anything it creates in the data directory will be root-owned. Pass the user explicitly:

```bash
docker exec -u 1026:100 mornye mornye --web-user-add NAME PASS --role admin   # the first account
```

**Fully rootless — `user:`.** To have nothing run as root, not even the entrypoint, use `user: "1026:100"` (or `--user 1026:100`) instead of `PUID`/`PGID`. Any UID/GID works, including one with no entry in the container's `/etc/passwd`, but the mounted directories must already be writable by that user, and `PUID`/`PGID` are then ignored: a process that is not root cannot become another user. Don't combine the two.

`PUID=0` runs everything as root. It works, and it is not recommended: the container installs and executes third-party extensions.

> **Upgrading from 2.2.7 or earlier:** the image used to start as UID 1000, so `PUID`/`PGID` only applied together with `user: "0:0"`. That combination still works. `user: "0:0"` *without* `PUID`/`PGID` now drops to `1000:1000` instead of running as root; set `PUID=0` if you really want root.

### Volumes and Locations

Nothing Mornye writes depends on `$HOME`; each location is a variable, and each should be (inside) a mounted volume.

| What | Variable | Default in the image |
| --- | --- | --- |
| Downloaded music (`--web`) | `MORNYE_DOWNLOAD_DIR` | `/home/mornye/Music/Mornye` |
| Database, extensions, signed sessions, web users, trusted keys, settings | `MORNYE_DATA_DIR` | `/home/mornye/.mornye` |
| Cache (regenerable) | `MORNYE_CACHE_DIR` | `$MORNYE_DATA_DIR/.cache` |
| Database file only | `MORNYE_DB_PATH` | `$MORNYE_DATA_DIR/mornye.db` |

> **Set `MORNYE_DOWNLOAD_DIR`.** Without it `--web` saves to `~/Music/Mornye`, which is inside the container's writable layer unless you mount exactly that path — every download disappears the next time the container is recreated. The web folder picker cannot fix this afterwards: it is confined to `$HOME` and the current download directory.

To put everything on paths of your own choosing, change both sides together — the variable and the right-hand side of the volume:

```yaml
    environment:
      MORNYE_DOWNLOAD_DIR: /music
      MORNYE_DATA_DIR: /config
    volumes:
      - /mnt/media/music:/music
      - /srv/mornye/config:/config
```

In `--web-multiuser` mode each account gets its own subfolder of `MORNYE_DOWNLOAD_DIR` and can use, besides it, only the folders in `MORNYE_LIBRARY_SCAN_DIRS` (read and write, for every account). A listed folder that contains `MORNYE_DOWNLOAD_DIR` is not shared.

For SMB shares, choose either a host-mounted volume or the built-in native
backend. WebDAV destinations connect directly over HTTP(S). The exact volume
mapping, ownership requirements, and container network configuration are in
[Network Destinations](network-destinations.md#docker-network-destinations).

For CLI downloads the output folder is the second argument (`mornye URL /app/downloads`), and the variable is not involved.

**Lyrics, Canvas, and animated artwork.** Lyrics are embedded in the audio file; `--save-lrc` additionally writes an `.lrc` next to each track, so it lands in the download volume with no extra setup. Canvas files and animated album artwork are also written alongside downloaded tracks (`cover.webp` for animated artwork), so they use the same download volume. A separate lyrics or Canvas folder (`--lrc-dir`, `--canvas-dir`, which `--web` also accepts, or `MORNYE_LRC_LIBRARY_DIR` / `MORNYE_CANVAS_LIBRARY_DIR` — see [Lyrics Files](configuration.md#lyrics-files-lrc)) takes a container path: mount a volume there.

**Read-only root filesystem.** `read_only: true` works as long as the data and download directories are volumes and `/tmp` is writable:

```yaml
    read_only: true
    tmpfs:
      - /tmp
```

When `$HOME` is not writable (a read-only root, or a UID other than 1000) the entrypoint points it at `/tmp/mornye-home` for the browser's benefit; Mornye's own data stays where `MORNYE_DATA_DIR` says.

**Temporary files.** The Turnstile browser gets a throwaway profile in `/tmp` (`ts_profile_*`, a few tens of MB), deleted as soon as the browser exits — including when it has to be force-killed. Profiles left behind by a crash, a `docker stop` mid-download, or an older release are removed the next time a browser is launched. `/tmp` on `tmpfs`, as above, additionally guarantees nothing survives a restart, at the cost of that space coming out of RAM.

### Turnstile Fails Without a GPU

In a container without a GPU, Chromium has no WebGL and a Turnstile challenge can keep failing with `Turnstile token not obtained after 3 attempts`. If you see that error, turn on software WebGL (needs version 1.1.9 or later of the `utilities` extension).

Software WebGL requires Chromium's own sandbox, which Docker blocks by default. The [seccomp profile published by Playwright](https://github.com/microsoft/playwright/blob/ae935a43d9e376e4759548f6b3c6905c7b282333/utils/docker/seccomp_profile.json) allows it. Download it next to your compose file:

```bash
curl -fsSL -o chromium-seccomp.json https://raw.githubusercontent.com/microsoft/playwright/ae935a43d9e376e4759548f6b3c6905c7b282333/utils/docker/seccomp_profile.json
```

Then add to the service, and recreate the container with `docker compose up -d`:

```yaml
    security_opt:
      - seccomp=./chromium-seccomp.json
    environment:
      MORNYE_ALLOW_UNSAFE_SWIFTSHADER: "1"
```

- Set both. With the variable alone, Chromium does not start.
- The profile replaces Docker's default one for the whole container and lets its processes create user namespaces. In exchange, Chromium runs in its sandbox, which is off in the image otherwise.
- With `cap_drop: [ALL]`, also add `cap_add: [SYS_CHROOT]`, or Chromium does not start.
- Some hosts do not allow unprivileged user namespaces. If Chromium still does not start, remove both settings.

This does not help with an HTTP 403 or 429 from the gateway, which comes before the browser opens.

### Environment Variables

Everything is optional except `MORNYE_REGISTRIES`. An empty value is the same as unset, so a compose file can pass `"${NAME:-}"` for all of them.

Every download setting can also be set as `MORNYE_<SETTING>`
(`MORNYE_SERVICES`, `MORNYE_QUALITY`, `MORNYE_TRANSCODE_TO`…); the full list is
in [Configuration › Settings from the Environment](configuration.md#settings-from-the-environment-mornye_setting).
For those, the environment value takes
precedence over saved GUI settings in `--web` mode. Recreate the container
after changing Compose values; the persistent settings volume will not revert
them.

**Container**

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUID`, `PGID` | `1000` | User and group to run as — see [User and Permissions](#user-and-permissions-puid--pgid) |
| `TZ` | UTC | Time zone, e.g. `Europe/Rome` |
| `X11VNC_PASSWORD` | unset | Enables the VNC / noVNC view of the virtual display (CLI and `--gui` modes only) and protects it with this password |

**Storage**

| Variable | Default | Purpose |
| --- | --- | --- |
| `MORNYE_DOWNLOAD_DIR` | `~/Music/Mornye` | Where `--web` (and the other interfaces, when no folder is given) saves music |
| `MORNYE_DATA_DIR` | `~/.mornye` | Database, extensions, signed sessions, web users, trusted keys, settings |
| `MORNYE_EXT_DIR` | `$MORNYE_DATA_DIR/extensions` | Installed extensions |
| `MORNYE_CACHE_DIR` | `$MORNYE_DATA_DIR/.cache` | Regenerable cache |
| `MORNYE_DB_PATH` | `$MORNYE_DATA_DIR/mornye.db` | The database file |

**Extensions**

| Variable | Default | Purpose |
| --- | --- | --- |
| `MORNYE_REGISTRIES` | none — **required** | Comma-separated registry JSON URLs |
| `MORNYE_REGISTRY_DIRECTORIES` | none | Directory JSONs that list registries for you to review (GUI › Discover) |
| `MORNYE_EXT_LINKS` | none | Path to a file of extension download URLs, one per line |
| `MORNYE_MIN_TRUST` | `unverified` | Minimum trust tier accepted on install: `unverified`, `checksum-only` or `signed` |
| `MORNYE_EXT_UPDATE_INTERVAL` | `3600` | Seconds between checks for newer extension versions; `0` = only at start |
| `MORNYE_ENRICH_EXTENSIONS` | on | `0` stops extensions from contributing metadata |
| `MORNYE_CLOUD_ENDPOINTS` | off | `1` fetches the published endpoint list instead of reading the local copy |
| `MORNYE_EXT_STORAGE_NO_KEYRING` | off | `1` never uses the OS credential store for the key of extensions' saved storage |

**Downloads**

| Variable | Default | Purpose |
| --- | --- | --- |
| `MORNYE_PROVIDER_CIRCUIT_THRESHOLD` | `3` | Failures in a row (timeouts, 5xx, dropped connections) after which a provider is skipped for a while; `0` turns this off — see [Extensions](extensions.md#extensions) |
| `MORNYE_PROVIDER_CIRCUIT_COOLDOWN_S` | `300` | Seconds a failing provider is skipped before one track tries it again |
| `MORNYE_PROVIDER_CIRCUIT_GIVE_UP` | `3` | Skips in a row after which a provider is given up on and its tracks fail at once; `0` = wait as long as it takes |

**Web GUI and automation**

| Variable | Default | Purpose |
| --- | --- | --- |
| `MORNYE_WEB_TOKEN` | none | Shared secret for the web GUI (same as `--web-token`) |
| `MORNYE_CONNECT_SERVER_SPEAKER` | off | `1` lets Mornye Connect play through the server's own audio output (needs libmpv) — see [The Player](player.md#mornye-link-and-mornye-connect) |
| `MORNYE_CONNECT_WEB_PLAYERS` | on | `0` keeps the server's web pages out of **Play on** on phones and other devices (Settings › Devices › Show more › **Web pages can play**) — see [The Player](player.md#mornye-link-and-mornye-connect) |
| `MORNYE_LINK` | the page's switch | `1` starts Mornye Link for the phone app with the container. Set `MORNYE_LINK_PORT` (e.g. `47710`) and publish it as `47710:47710/tcp`; the phone will not find the container by itself unless it uses `network_mode: host`, so add it by the server's address. Pair with `docker exec <container> mornye link pair` — see [Mornye Link on a server](player.md#mornye-link-on-a-server-with-no-screen) |
| `MORNYE_LINK_NAME`, `MORNYE_LINK_PORT`, `MORNYE_LINK_BIND`, `MORNYE_LINK_ACCOUNT` | none | Name, fixed port, bind address and (multi-user) account of Mornye Link |
| `MORNYE_LINK_DOWNLOADS` | the page's switch (on) | `0` refuses downloads started from paired phones, `1` accepts them (Mornye Link › **Accept downloads from phones**) — see [Mornye Link on a server](link-server.md#downloads-from-the-phone) |
| `MORNYE_LINK_PUBLIC_URL` | none | Public `host[:port]` / `https://host[:port]` shown by Link for TCP passthrough; does not configure DNS or port forwarding |
| `MORNYE_LINK_TRUSTED_PROXY` | none | Comma-separated proxy IPs/CIDRs allowed to supply forwarding headers |
| `MORNYE_LINK_PLAIN_HTTP` | off | `1` enables HTTP only when a trusted proxy list is configured; all other peers are rejected |
| `MORNYE_LINK_PUBLIC_TLS` | off | Provisional `info` / `welcome` public TLS advertisement; requires an explicit HTTPS public URL and client support |
| `MORNYE_LIBRARY_SCAN_DIRS` | none | Extra comma-separated library roots; add a volume for every container path you list |
| `MORNYE_NOTIFY`, `MORNYE_NOTIFY_URL`, `MORNYE_NOTIFY_TOKEN`, `MORNYE_NOTIFY_CHAT_ID`, `MORNYE_NOTIFY_ON` | none | Fallbacks for `--notify`, `--notify-url`, `--notify-token`, `--notify-chat-id`, `--notify-on`; `MORNYE_NOTIFY` also turns notifications on for `--web` — see [Automation](automation.md#notifications---notify) |
| `MORNYE_LIBRARY_USER`, `MORNYE_LIBRARY_TOKEN` | none | Music-server credentials for `--library-rescan` — see [Automation](automation.md) |
| `MORNYE_SUBSONIC_USER`, `MORNYE_SUBSONIC_PASSWORD`, `MORNYE_SUBSONIC_API_KEY` | off | The Subsonic / OpenSubsonic API under `/rest`, on while a password or API key is set — see [Subsonic](subsonic.md) |
| `MORNYE_SUBSONIC_ON_DEMAND` | off | `1` lets Subsonic apps find and play tracks the library does not have yet — see [Subsonic](subsonic.md#playing-what-the-library-does-not-have) |
| `MORNYE_WATCHTOWER_TOKEN`, `MORNYE_WATCHTOWER_URL` | none, `http://watchtower:8080` | "Update now" through Watchtower — see [Updating](#updating) |
| `MORNYE_LASTFM_API_KEY`, `MORNYE_LASTFM_SECRET` | none | The Last.fm application's key and secret, for a build that does not carry them (a source checkout, a custom image) |
| `MORNYE_PROGRESS_BARS` | auto | `0` = plain log lines, `1` = animated bars — see [Logs](#logs-in-headless-environments) |

**Metadata and lyrics**

| Variable | Default | Purpose |
| --- | --- | --- |
| `MORNYE_APPLE_MEDIA_USER_TOKEN` | none | Apple Music user token, for Apple metadata and lyrics |
| `MORNYE_APPLE_STOREFRONT` | `us` | Apple Music storefront (country code) |
| `MORNYE_GENIUS_TOKEN` | none | Genius client access token, for the `genius` lyrics provider |
| `MORNYE_SONGLINK_API_KEY` | none | Song.link (Odesli) API key; without it Song.link is never asked when looking a track up on other services |
| `MORNYE_METADATA_MERGE` | on | `0` uses an installed metadata extension only when the built-in lookup fails, instead of merging its fields in |
| `MORNYE_APPLE_LYRICS_TRANSLATION`, `MORNYE_APPLE_LYRICS_PRONUNCIATION` | off | Also fetch translated / romanised Apple lyrics |
| `MORNYE_SAVE_LRC` | off | `1` also writes each track's lyrics as an `.lrc` next to it (same as `--save-lrc`) |
| `MORNYE_LRC_LIBRARY_DIR` | none | Also collects every lyric into this container path as `Artist - Title.lrc` (same as `--lrc-dir`) |
| `MORNYE_SAVE_CANVAS` | off | `1` also saves each track's Spotify Canvas next to it (same as `--save-canvas`) |
| `MORNYE_CANVAS_LIBRARY_DIR` | none | Also collects every Canvas into this container path (same as `--canvas-dir`) |
| `MORNYE_LYRICS_JELLYFIN_COMPAT` | off | `1` keeps word-by-word lyrics readable in Jellyfin clients. It reaches only tracks downloaded afterwards; `python -m mornye.tools.jellyfin_lyrics_gap DIR` reports the files already on disk, and `--apply` rewrites their lyrics in place (offline, timings unchanged) |
| `MORNYE_ANIMATED_ARTWORKS_ENABLED` | off | `1` enables animated album artwork by default; the Metadata Enrichment setting can override it |
| `MORNYE_ANIMATED_ARTWORKS_API_URL` | `https://artwork.m8tec.top` | API root for the [Apple Music Animated Artworks](https://github.com/m8tec/apple-music-animated-artworks) service; use your own instance URL to self-host |

**Browser (Turnstile solver)**

| Variable | Default | Purpose |
| --- | --- | --- |
| `TS_MAX_CONCURRENT_BROWSERS` | `3` | Chromium instances allowed at once; each costs a few hundred MB of RAM while it runs |
| `TS_BROWSER_START_TIMEOUT` | `45` | Seconds to wait for Chromium to start |
| `TS_BROWSER_SLOT_TIMEOUT` | `120` | Seconds to wait for a free slot when all are busy |
| `TS_PROFILE_DIR` | unset | A persistent browser profile instead of a throwaway one. It is never cleaned up for you |
| `CHROME_PATH` | `/opt/cloakbrowser/chrome` | Chromium-based browser to use. The image ships CloakBrowser, the Chromium build the Flacora extensions use (`CLOAKBROWSER_EXECUTABLE`), so one browser serves both |
| `MORNYE_ALLOW_UNSAFE_SWIFTSHADER` | unset | `1` turns on software WebGL. Needs a seccomp profile, see [Turnstile Fails Without a GPU](#turnstile-fails-without-a-gpu) |
| `TURNSTILE_SOLVER_URL` | unset | An external Turnstile solver service to use instead of the built-in browser |

**Security escape hatches.** Each of these weakens a protection; all are off unless set to `1`/`true`/`yes`.

| Variable | Effect |
| --- | --- |
| `MORNYE_EXT_ENV_PASSTHROUGH` | Comma-separated environment variable names an extension may read (the sandbox strips the rest) |
| `MORNYE_EXT_ALLOW_PRIVATE_NETWORK` | Lets extensions reach private and localhost addresses |
| `MORNYE_EXT_ALLOW_ANY_WRITE`, `MORNYE_EXT_WRITABLE_DIRS` | Lets extensions write outside their own directories |
| `MORNYE_EXT_NO_SANDBOX` | Disables the extension sandbox entirely — debugging only |
| `MORNYE_ALLOW_CHECKSUM_MISMATCH` | Installs an extension whose checksum does not match the registry |
| `MORNYE_ALLOW_POST_COMMAND` | Lets the web GUI run a post-download shell command |
| `MORNYE_NO_LOG_REDACTION` | Stops redacting provider tokens out of HTTP logs |

### Published Image (GHCR)

The repository workflow is configured to publish images to GitHub Container Registry. Use the image after it has been published and is accessible to your account:

```bash
docker pull ghcr.io/mornyeapp/mornye-python:latest
```

To build from source instead:

```bash
docker build -t mornye .
```

### Updating

Inside a container Mornye cannot update itself: the image is the program, and anything changed inside the container is lost the next time it is recreated. From the host, in the folder of your `docker-compose.yml`:

```bash
docker compose pull && docker compose up -d
```

(with `build: .` instead of `image:`, `git pull && docker compose up -d --build`).

**"Update now" from Mornye.** With the `watchtower` service of [`docker-compose.portainer.yml`](../../docker-compose.portainer.yml), set in the stack's `.env`:

```bash
WATCHTOWER_HTTP_API_UPDATE=true
WATCHTOWER_TOKEN=<a long random string>   # e.g. openssl rand -hex 32
```

Mornye's update badge (or **Check for updates** on the version number) then asks Watchtower, through its HTTP API inside the compose network, to pull the new image and recreate the Mornye container; the page reloads by itself when Mornye is back. Mornye never gets the Docker socket: only Watchtower has it, and the request can only update Mornye's own image. Watchtower keeps its hourly checks too. `MORNYE_WATCHTOWER_URL` overrides the address (default `http://watchtower:8080`).

### Using `docker run`

Everything above applies unchanged — `--user` for `user:`, `-e` for `environment:`, `-v` for `volumes:`.

**Web mode:**

```bash
docker run -d --name mornye \
  --user "$(id -u):$(id -g)" \
  -p 8000:8000 \
  --shm-size=1g \
  -e MORNYE_REGISTRIES="https://example.com/my-registry.json" \
  -e MORNYE_WEB_TOKEN="a-long-random-string" \
  -e MORNYE_DOWNLOAD_DIR=/app/downloads \
  -v "$(pwd)/downloads:/app/downloads" \
  -v "$(pwd)/mornye-data:/home/mornye/.mornye" \
  ghcr.io/mornyeapp/mornye-python:latest --web --host 0.0.0.0 --port 8000
```

**One-shot CLI download.** Without `--web` the container starts a virtual display (Xvfb) for the browser and runs a single command, then exits:

```bash
docker run --rm -it \
  --user "$(id -u):$(id -g)" \
  --shm-size=1g \
  -e MORNYE_REGISTRIES="https://example.com/my-registry.json" \
  -v "$(pwd)/downloads:/app/downloads" \
  -v "$(pwd)/mornye-data:/home/mornye/.mornye" \
  ghcr.io/mornyeapp/mornye-python:latest \
  "https://open.spotify.com/track/TRACK_ID" \
  /app/downloads -s ext:deezer-web -q LOSSLESS
```

**Watching the browser.** To see that virtual display live, set `X11VNC_PASSWORD`, publish port `6080` (`-p 6080:6080`) and open `http://localhost:6080/vnc.html`. Without the variable the VNC services are not started.

### Logs in Headless Environments

A progress bar is a stream of carriage returns: readable on a terminal, unreadable in a log file. `docker logs` collapses each refresh into a `[285B blob data]` line, which buries everything worth reading.

Mornye therefore draws animated bars only when stderr is an interactive terminal. Everywhere else — Docker, cron, a redirected file — it prints the same information as plain lines instead:

```text
[RUN] 24 track(s) · ext:tidal-web, ext:qobuz-web · LOSSLESS · 2 in parallel → /app/downloads
Track [3/24] Track Title — Artist Name (Album Name)
  ⬇  Track Title  ·  47%  ·  13.4 MB / 28.4 MB
  ✓  Track Title  ·  TIDAL-WEB  ·  FLAC  ·  28.4 MB  ·  12s
```

Progress lines are throttled to at most one per 25% and per 10 seconds, so a track costs a handful of lines rather than one per received chunk.

At `--log-level INFO`, each JavaScript extension download ends with a line that keeps the time the extension spent getting the stream (tickets, stream URLs, keys, rate-limit waits) apart from the transfer itself, so the speed is the transfer's own:

```text
[ext:qobuz-web] Download finished: 'Track Title' — 30.6 MB in 13.4s (preparing 10.8s, transfer 2.6s at 11.8 MB/s)
```

When no first byte was seen, the bracket is only the average speed, `(2.3 MB/s)`.

The console shows an expected provider failure as one line, without its traceback. Every error is also written, with its full traceback, to `errors.log` in the cache folder (`$MORNYE_CACHE_DIR`, by default `$MORNYE_DATA_DIR/.cache`), which rotates at 1 MB and keeps two older files.

Set `MORNYE_PROGRESS_BARS` to override the detection in either direction:

```bash
export MORNYE_PROGRESS_BARS=0   # never draw bars, even on a terminal
export MORNYE_PROGRESS_BARS=1   # always draw bars
```

---
