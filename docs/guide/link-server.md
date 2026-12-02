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

## Library folders and scans

Mornye scans `MORNYE_DOWNLOAD_DIR` and each path in
`MORNYE_LIBRARY_SCAN_DIRS`. The paths must exist inside the server/container
and be readable by the user running Mornye. Mount additional Docker folders
before listing their container paths. While Link is running, file changes in
those roots trigger a scan and refresh the phone catalog. Scans are debounced
and limited to one every 30 seconds; if another scan is running, the change is
retried after 10 seconds. A Subsonic app's **Rescan** / `startScan` operation
is still available for an immediate manual scan.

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

Keep Link on a trusted LAN or private VPN. The phone pins Link's self-signed
certificate; a generic reverse proxy certificate is not accepted by current
phone versions. Do not expose the Link port directly to the public internet.

[Docker & headless automation](docker.md) · [The Player](player.md#mornye-link-on-a-server-with-no-screen)
