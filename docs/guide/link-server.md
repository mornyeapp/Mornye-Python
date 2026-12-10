[← Back to the guide](README.md)

# Mornye Link on a server

Mornye Link lets the phone app browse and play a server's library, sync its
collections and listening history, and send files to the server. It runs in
`--web` mode without a desktop session.

## Docker

The example and Portainer compose files publish Link on `47710/tcp`. Set
`MORNYE_LINK=1`, keep `MORNYE_DATA_DIR` on a persistent volume, and add the
server by its LAN address in the phone app if discovery does not find it.
Docker bridge networking does not forward mDNS. On Linux, `network_mode: host`
allows discovery; remove the `ports` mappings when using host networking.

```yaml
environment:
  MORNYE_LINK: "1"
  MORNYE_LINK_PORT: "47710"
  MORNYE_DOWNLOAD_DIR: /app/downloads
  MORNYE_LIBRARY_SCAN_DIRS: /music
ports:
  - "47710:47710/tcp"
volumes:
  - /srv/mornye/downloads:/app/downloads
  - /srv/music:/music:ro
  - /srv/mornye/data:/home/mornye/.mornye
```

Set `MORNYE_LINK_PORT` to the same port inside and outside the container.
For multiple library folders, comma-separate their container paths in
`MORNYE_LIBRARY_SCAN_DIRS` and mount each folder into the container. The
download folder is included automatically.

## Pair a phone

From the host, or inside Docker as the Mornye user:

```bash
mornye link pair
# Docker: docker exec <container> mornye link pair
```

The command prints the PIN, certificate code and server addresses. In the
phone app, choose **Add computer**, enter the address if needed, and confirm
the certificate code before entering the PIN. The PIN is also written to the
server log while the pairing window is open. `mornye link status`,
`mornye link devices`, `mornye link revoke <id>` and `mornye link pair --cancel`
manage the running server from a terminal.

In `--web-multiuser`, set `MORNYE_LINK_ACCOUNT` to the account whose library
the paired phones should see. If unset, Mornye uses the first admin account.
Link is one host per process; its paired phones share that account's library.

## Downloads started from phones

A paired phone can start downloads on the server and follow them. They run in
the server's download queue with the account's saved Settings, as a download
started from the web page would.

To refuse them, turn off **Accept downloads from phones** on the Mornye Link
page, or set `MORNYE_LINK_DOWNLOADS=0` (`1` forces it on; the variable wins over
the page). Phones already connected reconnect at once and hide their download
actions; asking anyway gets "Downloads are turned off on this computer".
Opening a link in the server's browser is not affected. `mornye link status`
shows the setting. It exists only with `--web`: the desktop app has no queue for
phones to download into.

## Library folders and scans

Mornye scans `MORNYE_DOWNLOAD_DIR` and each path in
`MORNYE_LIBRARY_SCAN_DIRS`. The paths must exist inside the server/container
and be readable by the user running Mornye. Mount additional Docker folders
before listing their container paths. While Link is running, file changes in
those roots trigger a scan and refresh the phone catalog. Scans are debounced
and limited to one every 30 seconds; if another scan is running, the change is
retried after 10 seconds. A Subsonic app's **Rescan** / `startScan` operation
is still available for an immediate manual scan.

## Downloads from the phone

In `--web` mode, Link takes downloads from paired phones into the same
download queue as the web page, under the Link account
(`MORNYE_LINK_ACCOUNT` in `--web-multiuser`). The phone can send an album,
playlist, artist or song link, or songs it picked (their title, artists,
album and ISRC, not the files). One request holds at most 500 songs; the
phone app splits a larger selection into several requests. The server
downloads them with its own extensions and quality settings into
`MORNYE_DOWNLOAD_DIR`, scans them, and the phone sees them in the server's
library as soon as the scan tells it the catalog changed.

From the version that announces `downloads.jobs`, the phone shows the queue
as whole jobs with their title, cover, real progress ("7 of 12", with the
songs not found or already on disk), the song downloading and the error. It
can pause, resume, cancel and retry each one:

- Pausing lets the songs in flight finish and starts no more.
- Cancelling stops the download.
- Retrying runs a failed or cancelled job again, skipping files already on
  disk.

Progress is kept across server restarts. Only the Link account's own jobs are
listed or controlled; in the web page they are the same jobs. The phone can
also alert when a job finishes, which needs `downloads.jobs`.

Older phone apps, and phones paired with an older server, see a flat list of
songs instead. A paused job shows there as waiting and a cancelled one as
failed. "Remove completed" only hides jobs on the phone; the server's history
is kept.

Nothing else has to be configured on the server: there is no separate token,
pairing is the permission. To make this server the one a phone downloads on
when it is paired with several computers, choose it in the phone app under
**Settings → Mornye on other devices → Server for downloads**. The phone
side is described in Mornye's
[Downloads on a server](https://github.com/mornyeapp/Mornye/blob/main/docs/server_downloads.md);
the wire format is in [the Link protocol](../architecture/link-protocol.md).

## Back up Link identity

Stop Mornye before making a consistent backup. Back up the full
`MORNYE_DATA_DIR` (default `~/.mornye`) and the library/download folders. In
particular, `<MORNYE_DATA_DIR>/link/` contains:

- `server.json`: the Link server ID, name, port and enabled state.
- `devices.json`: paired device credentials. Treat it as a secret.
- `cert.pem` and `key.pem`: the certificate the phone pins and its private
  key. Keep the key private.

Restoring this directory preserves the server identity and existing pairings.
If the certificate or device keys are lost, phones must pair with the server
again. Do not put these files in a public backup or share them with a phone.

## Network access

### Public TCP passthrough (works with the current phone app)

For remote access, forward one public TCP port unchanged to Mornye Link's
TLS port. The phone must see Link's own certificate, because the current app
pins its SHA-256 fingerprint. Set `MORNYE_LINK_PUBLIC_URL` to the public
hostname and optional port; Mornye shows it on the Link page, in
`mornye link status`, and in the startup log. This is informational: create
the DNS record and firewall/NAT forwarding yourself.

```dotenv
MORNYE_LINK_PUBLIC_URL=https://music.example.net:47710
```

Nginx can route the encrypted stream by SNI without decrypting it:

```nginx
stream {
    upstream mornye_link { server 192.168.1.20:47710; }
    server {
        listen 47710;
        ssl_preread on;
        proxy_pass mornye_link;
    }
}
```

HAProxy TCP mode also preserves Link's TLS session:

```haproxy
frontend mornye_link_in
    bind :47710
    mode tcp
    default_backend mornye_link_out

backend mornye_link_out
    mode tcp
    server mornye 192.168.1.20:47710 check
```

With [frp](https://gofrp.org/en/docs/features/common/configure/), run `frps`
on the public VPS and `frpc` on the home network. These minimal TOML files
forward the Link byte stream unchanged:

```toml
# frps.toml on the public VPS
bindPort = 7000
```

```toml
# frpc.toml at home
serverAddr = "relay.example.net"
serverPort = 7000

[[proxies]]
name = "mornye-link"
type = "tcp"
localIP = "192.168.1.20"
localPort = 47710
remotePort = 47710
```

With [rathole](https://github.com/rathole-org/rathole), configure the
matching service and a private token on the VPS and at home:

```toml
# server.toml on the public VPS
[server]
bind_addr = "0.0.0.0:2333"

[server.services.mornye_link]
token = "replace-with-a-long-random-token"
bind_addr = "0.0.0.0:47710"
```

```toml
# client.toml at home
[client]
remote_addr = "relay.example.net:2333"

[client.services.mornye_link]
token = "replace-with-a-long-random-token"
local_addr = "192.168.1.20:47710"
```

In both cases, permit the tunnel's control port and public TCP 47710 on the
VPS firewall. The public TCP port forwards raw bytes, so the phone still sees
the Link certificate. Do not configure an HTTP or HTTPS application tunnel.

To add the host manually in the phone app, choose **Add computer**, enter
the public DNS name (without `https://`) in **Host**, enter the public TCP
port in **Port**, then confirm the certificate fingerprint shown by Link
before entering the PIN. The app currently accepts a host and numeric port;
the TLS scheme is fixed to HTTPS.

Cloudflare Tunnel in HTTP mode and Caddy/nginx `http` reverse proxy mode
terminate TLS and present their own certificate to the phone. They do **not**
work with the current app. Use a raw TCP tunnel or wait for the experimental
public-TLS client support described in the protocol documentation.

### TLS-terminating reverse proxy (server-side plumbing)

Link can also accept HTTP from an explicitly trusted proxy while the proxy
serves public HTTPS. This mode is intended for clients that support the
experimental public-TLS advertisement; the current phone app still pins the
Link certificate and therefore cannot pair through a TLS-terminating proxy.
Restrict the upstream listener with a firewall as well as the source-IP
check. Set the proxy list to the actual addresses the Link process sees:

```dotenv
MORNYE_LINK_TRUSTED_PROXY=127.0.0.1,::1
MORNYE_LINK_PLAIN_HTTP=1
```

For example, nginx can terminate HTTPS and forward the request to a Link
listener bound to loopback:

```nginx
server {
    listen 443 ssl;
    server_name music.example.net;
    ssl_certificate /etc/letsencrypt/live/music.example.net/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/music.example.net/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:47710;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Set `MORNYE_LINK_BIND=127.0.0.1` and `MORNYE_LINK_PORT=47710` for this
example. Link trusts forwarding headers only when the socket peer matches
`MORNYE_LINK_TRUSTED_PROXY`; it resolves client IPs from those headers for
pairing limits and logs. Plain HTTP requests from any other socket peer are
rejected. `MORNYE_LINK_PLAIN_HTTP=1` without a valid trusted-proxy list is
ignored, so Link keeps TLS enabled.

When trusted-proxy mode is configured, Link disables `/mornye/local/*` on
that listener. A local proxy makes outside requests appear to originate from
loopback, so the CLI control token is not accepted through it. Manage Link
from the UI or restart/configure it through the host process instead.

Keep the Link port behind a firewall and expose only the intended TCP
forward. The certificate and paired-device keys stay private; do not share
them with a proxy provider.

[Docker & headless automation](docker.md) · [The Player](player.md#mornye-link-on-a-server-with-no-screen)
