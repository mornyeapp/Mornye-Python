# Proposal: support a public TLS endpoint for Mornye Link

> Status: implemented by the app in 5.5.1 (`LinkPublicEndpoint`,
> `suggestedPublicAddress`, `identity_mismatch`). Kept for the rationale;
> docs/architecture/link-protocol.md describes the behaviour.

## Problem

Mornye Link currently pins the Link host's self-signed certificate. This is
appropriate for first contact, but it prevents a phone from connecting
through a normal HTTPS reverse proxy: the proxy terminates TLS and presents a
public CA certificate instead. TCP passthrough works today, but it does not
provide the standard public HTTPS endpoint many home servers already use.

The desktop server can advertise an optional public URL. The current phone
client neither parses nor follows it, so this is a server-side proposal only.

## Proposed wire format

Add an optional, top-level `public` object to both `GET /mornye/v1/info` and
the socket `welcome` frame:

```json
{"public": {"url": "https://music.example.net", "tls": "public"}}
```

`url` is an HTTPS origin with an optional port and no path, query, or
fragment. `tls: "public"` tells a supporting client to use normal platform
CA and hostname validation for this endpoint. The object is omitted when no
public endpoint is configured. It is deliberately not a `features` item:
it changes address and TLS selection, rather than adding a Link operation.
Unknown JSON fields are already ignored by the current info parser, so old
clients continue using their existing address and certificate pin.

## Trust model

Pairing remains an explicit first-contact operation over the LAN or through
TCP passthrough. During that pairing, the phone checks that the presented
Link certificate fingerprint matches the fingerprint in `info`, then stores
the server ID, fingerprint, and device API key as it does today. A public
endpoint must never be selected for an unpaired host and must never weaken
the first-contact fingerprint check.

After pairing, the phone may connect to the advertised URL only after
standard TLS chain and hostname validation. It must also confirm that the
Link endpoint reports the same server ID and Link fingerprint already stored
for this pairing before sending the device API key. The public certificate
authenticates the HTTPS endpoint; the saved Link fingerprint remains the
identity used to decide whether this is the paired Link host. A changed
server ID or fingerprint is a hard identity error and must not silently
replace the pairing. The phone should retain the last known good public URL
and fall back to the paired address when the advertisement is absent or
invalid.

This keeps first contact independent of public DNS and prevents a public CA
certificate from standing in for the Link fingerprint. Users still need to
trust the operator of the public hostname and its TLS termination point,
because that endpoint carries the paired device's authenticated traffic.

## Compatibility

- Old clients ignore the optional object and keep their current saved
  `https://host:port` address and Link certificate pin.
- New clients keep working with servers that omit `public`.
- Existing `info` and `welcome` fields and `features` values do not change.
- TCP passthrough remains supported and continues presenting the Link
  certificate, with no public-CA mode required.
- The advertisement must be opt-in until clients implement and test the
  trust transition.

## Minimal client changes

1. In `lib/services/link/client/link_client_pairing.dart`, parse the optional
   `public` object as an unknown-safe value. Continue probing and pairing at
   the manually entered or discovered LAN address. Keep the existing
   `linkFingerprintsMatch` check for first contact, and save the public URL
   only after the normal PIN pairing succeeds.
2. In `lib/services/link/client/link_client_session.dart`, where `_origin`,
   `_createHttpClient`, and the WebSocket URI are selected, use a separate
   client for the public origin. That client must use platform roots and
   hostname validation; it must not use `linkPinnedHttpClient` as its TLS
   policy. Before sending the API key, fetch/validate the Link identity at
   the public origin and require the stored `serverId` and fingerprint to
   match. Apply the same origin and TLS policy to HTTP requests and the
   WebSocket.
3. Keep the saved Link fingerprint as a distinct field from the public
   certificate trust decision. A standard CA certificate must never be
   written as the Link fingerprint or silently replace it.
4. Add tests for old servers, an additive unknown field, hostname/CA
   failures, a changed Link fingerprint or server ID, and successful
   reconnect after LAN pairing through public TLS.

## Server-side status

Mornye-Python implements the provisional advertisement behind
`MORNYE_LINK_PUBLIC_TLS=1` and `MORNYE_LINK_PUBLIC_URL=https://…`. The flag is
off by default. This draft is not published as an issue; client support and
agreement on the final wire contract remain upstream work.
