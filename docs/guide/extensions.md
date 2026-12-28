<!-- Extracted verbatim from README.md. The README had grown to 76 KB
     and 87 headings, which is past the point where either GitHub or
     PyPI renders it usefully. Nothing here was reworded in the split. -->

[← Back to the README](../../README.md)

# Extensions

## Extensions

Mornye has **no built-in download provider and no default extension source**. Every provider — Tidal, Qobuz, Amazon Music, Deezer, or anything else — is supplied entirely by extensions that you find, review, and choose to install yourself. Two extension runtimes are supported:

- **JavaScript** — executed through a Node.js bridge using the runtime contract documented by this project.
- **Python** — packaged as `.mornye-ext` / `.sflx` files (a ZIP containing a manifest and a Python entry point), loaded directly in-process.

Extensions are never fetched or installed automatically. You must explicitly configure a registry before Mornye will contact anything. There are several equivalent ways to do it — pick whichever fits your workflow:

**Environment variable:**

```bash
# Comma-separated list of registry JSON URLs — none is set by default
export MORNYE_REGISTRIES="https://example.com/my-registry.json"
```

**`.env` file** (see `.env.example`):

```env
MORNYE_REGISTRIES=https://example.com/my-registry.json
```

**CLI flag** (`--registries`, repeat once per URL) — persisted to `~/.mornye/registry_settings.json`, so you only need to pass it once and it's picked up on every future run, exactly like a registry added from the GUI or the terminal UI:

```bash
mornye --registries https://example.com/my-registry.json URL ./out
```

**Python API** (`registries` parameter on `Mornye()` / `AsyncMornye()`) — persisted the same way as the CLI flag:

```python
from mornye import Mornye

Mornye(
    url="https://open.spotify.com/track/...",
    output_dir="./downloads",
    registries=["https://example.com/my-registry.json"],
)
```

```python
from mornye import AsyncMornye

async with AsyncMornye(
    output_dir="./downloads",
    registries=["https://example.com/my-registry.json"],
) as client:
    await client.download_track("https://open.spotify.com/track/...")
```

**Terminal UI / GUI** — the TUI's **Extensions** panel and the GUI both expose a registry manager (add, remove, list, and see where each URL came from) without touching environment variables or files by hand.

All of these feed into the same merged, deduplicated list (`extensions.registry_config.effective_urls()`), regardless of which entry point you use — the CLI, the GUI, and the Python API all end up contacting the same registries.

Once configured, you can also install and manage extensions directly:

```python
from mornye.extensions import ExtensionManager

em = ExtensionManager()
em.install("some-extension-id", registry_url="https://example.com/my-registry.json")
```

**Updates.** Extensions from a configured registry are installed at startup and
then re-checked while Mornye keeps running: the next download after
`MORNYE_EXT_UPDATE_INTERVAL` seconds (default `3600`) fetches the registry
again and installs any newer version before it starts. An always-on `--web`
instance — a Docker container, typically — therefore keeps its extensions
current without a restart. Set it to `0` to check only once per process, as
older versions did. A re-check never runs under a weaker trust floor than the
startup check did (see [`--min-trust-tier`](#enforcing-trust---min-trust-tier)).

Extensions use the `ext:` prefix and are referenced like any other provider:

```bash
mornye URL ./out \
  --service ext:tidal-web ext:qobuz-web
```

Each track tries them in that order. An extension that **fails three tracks
in a row** in a way that says it is broken — a timeout, a 5xx, a dropped
connection; "track not found" does not count — is skipped for five minutes,
so the rest of the queue goes straight to the others; then one track tries
it again. `MORNYE_PROVIDER_CIRCUIT_THRESHOLD` (3) and
`MORNYE_PROVIDER_CIRCUIT_COOLDOWN_S` (300) change the numbers, and a
threshold of `0` turns this off.

When every extension a track can use is being skipped, the track is handed to
the next service in the list if that one is working (it counts as not
downloaded here, and the next service's pass picks it up). Only when there is
no working service after it does the track wait for the first skipped one to
come back, rather than asking a service that is timing out anyway. A provider
that has been taken out `MORNYE_PROVIDER_CIRCUIT_GIVE_UP` times in a row (3)
is given up on: its tracks fail at once, saying the service is not answering,
while one track per cooldown still tries it. `0` means never give up. The
state is in memory, so a restart starts every provider afresh.

> **Note:** If Node.js is not installed, Mornye automatically attempts to install it the first time a JavaScript extension is used, printing progress as it goes (`core/node_check.py`) — it never escalates privileges itself (no `sudo`/`runas` is ever added on your behalf), so on Linux it works out of the box only when already running as root, and otherwise tells you the exact command to run yourself. (The Docker image needs neither: Node.js is installed at build time, and the container runs as a non-root user.) A startup check (same idea as the ffmpeg one) also warns upfront if Node.js is missing, independent of whether the auto-install ends up working.
>
> Supported package managers:
>
> - **Linux:** apt-get, dnf, yum, pacman
> - **macOS:** brew
> - **Windows:** winget, choco

**A note on legacy names:** for backwards compatibility, short names like `tidal`, `qobuz`, `amazon`, `deezer`, `apple`, `soundcloud`, `youtube`, `pandora` are still accepted in `services`/`--service`, and are resolved to an installed extension with a matching ID (e.g. `tidal` → `ext:tidal-web`) if — and only if — you have that extension installed. They are aliases, not built-in providers; nothing downloads without an extension behind it.

The maintainer does not review, endorse, or take responsibility for the content or behavior of any third-party registry or extension. Choose your sources with the same care you would apply to installing any other third-party code.

### Flacora extensions

[Flacora](https://github.com/spotbye/Flacora) extensions run too. A Flacora
extension is a command-line program, not a script: its package (`.fext`, or
a plain `.zip`) holds an `extension.json` and one executable per platform.
Mornye installs it under `~/.mornye/flacora/`, with the same manifest checks
Flacora makes, and offers each **downloader** as the service
`ext:flacora-<id>`:

```bash
mornye --flacora-install ~/Downloads/apollo.fext   # install or update
mornye --flacora-install ~/Downloads/*.fext        # several at once
mornye --flacora-list                              # what is installed, and whether it can run here
mornye --flacora-set apollo cover-size=1400        # pick one of the extension's other options
mornye URL ./out --lyrics-providers apple flacora:lrclib   # a Flacora lyrics provider
mornye URL ./out --enrich-providers deezer flacora:musicbrainz
mornye URL ./out --service tidal                  # Tidal: its extensions, then Flacora's
mornye URL ./out --service ext:flacora-apollo      # one Flacora downloader only
mornye --flacora-remove apollo
```

The GUI has the same controls under **Extensions → Advanced → Flacora
extensions** (a tab next to Settings): install packages (several can be picked at once), pick options,
remove. In
multi-user `--web` mode only an admin can change them, since installing one
puts a program on the server.

What each kind does here:

- **Downloader**: it joins the services its manifest lists (`"services":
  ["Qobuz", "Tidal"]`): choosing Tidal tries Mornye's own Tidal extensions
  first, then each Flacora downloader for Tidal, in that order, with no row
  of its own in the service list. For each track, Mornye finds the track's link on a service
  whose host the extension lists in `hosts`, with its own link resolver
  first. It runs the program with `FLACORA_EVENTS=1`, reads its `@flacora`
  progress, `saved` and `error` lines, and moves the saved file to the usual
  filename before tagging it. A track with no such link fails over to the
  next service. The quality comes from Mornye's own **Download quality**
  setting, not from the extension: an option whose choices declare an
  `audio_quality` gets `hires` for Hi-Res (and Atmos, which Flacora does not
  have), `cd` for Lossless, `best` when there is no exact match. With quality
  fallback off, the choice without `allow_lower_quality` is preferred. Such
  options are not shown or saved anywhere else.
- **Resolver**: asked for the links when Mornye's own resolver has none for a
  downloader's hosts. Its answers are kept until Mornye exits.
- **Lyrics**: a lyrics provider, `flacora:<id>`, in **Settings →
  Files → Show more** (or `--lyrics-providers`), off until picked and ranked with the
  others. When its turn comes it runs on a copy of the downloaded FLAC that
  already carries the title, artist, album and ISRC, and the `.lrc` it writes
  is its answer.
- **Metadata**: a metadata provider, `flacora:<id>`, in the same settings
  next to Deezer and Apple Music (or `--enrich-providers`). Picked ones run on
  each FLAC after Mornye has tagged it (`{file}`), in the list's order, with
  the track's source link as `{url}`. One that lists hosts, a service's tag
  writer, only runs on tracks from those hosts. A failure is logged and does
  not fail the download.

**Checks.** The extension check under Settings → App → Show more also checks the
Flacora extensions, as the Flacora app does: with the extension's status
command, one result per service it reports working, or by asking its status
endpoint. Each one shows as a line, "<name> (Flacora)", under every provider
it serves (Tidal, Qobuz, MusicBrainz…), next to that provider's own APIs; a
provider is online when any of them works. Lyrics extensions show under
their service in the Lyrics section. The reliability list counts each Flacora
downloader's attempts under `ext:flacora-<id>`.

Catalog-only extensions are not used.

**CloakBrowser.** Extensions with `"browser": true` drive CloakBrowser, a
Chromium build with fingerprint patches. Once any Flacora extension is
installed, Mornye installs it in the background: the build those extensions
pin, from CloakBrowser's GitHub releases, checked against its SHA-256, no
licence key (about 150 MB to download, 350 MB on disk), into
`<data>/flacora/cloakbrowser`. A copy the Flacora app already downloaded is
used instead, `CLOAKBROWSER_EXECUTABLE` picks one of your own, and
`MORNYE_CLOAKBROWSER_AUTO_INSTALL=0` turns the download off. The same
browser serves the utilities extension's verification (its solver): Mornye
sets `CHROME_PATH` to CloakBrowser unless you set `CHROME_PATH` yourself, so
Google Chrome is not needed alongside it. The CLI waits for the download
after `--flacora-install`; the GUI shows its progress.

An extension closes its browser when it is done. One still running when
Mornye exits (quit, Ctrl+C, SIGTERM) is stopped with the browser it opened;
after a Mornye that could not clean up (killed, crashed), the next start
does it. Each extension keeps its browser profile (cookies, cache) in
`<data>/flacora/data/<id>/cloakbrowser`, as in the Flacora app; deleting
that folder is safe.

Like any other extension, these are third-party programs that run with your
user's rights: install only packages you trust.

### Extension Discovery (Directories)

Finding a registry in the first place is still on you — a **directory** is just a JSON file that lists *registries* (name, URL, description), for you to review and add yourself the normal way. Nothing is bundled here either: no default directory ships with mornye.

```bash
export MORNYE_REGISTRY_DIRECTORIES="https://example.com/my-directory.json"
# or: mornye --registry-directories https://example.com/my-directory.json URL ./out
```

A directory JSON looks like:

```json
{
  "registries": [
    {
      "name": "Example Community Registry",
      "url": "https://example.com/registry.json",
      "description": "A few extra extensions",
      "maintainer": "someone"
    }
  ]
}
```

Once you've added one, Extensions → Advanced in the GUI (or `get_registry_directories()` / `add_registry_directory()` / `remove_registry_directory()` / `discover_registries()` in the Python/web API) fetches it and probes each listed registry for reachability, so you see a "reachable, N extensions" badge *before* deciding to add it as a registry of your own via the normal `--registries` flow. Probing is read-only and never installs anything on its own.

### Registry Trust (Signed Extensions)

The sha256 checksum a registry provides (see above) proves a package wasn't corrupted or swapped *in transit* — it says nothing about who put it in the registry in the first place. Ed25519 signatures close that gap: a registry maintainer signs each entry with their own private key, and you decide whose public key you're willing to trust, once, up front. Nothing is trusted by default — an unsigned entry is exactly as trusted as it is today (checksum-only, if the registry provides one at all).

```bash
# Add a maintainer's public key you've decided to trust
mornye --trust-key-add "some-maintainer" "<base64 Ed25519 public key>"
mornye --trust-key-list
mornye --trust-key-remove "some-maintainer"
```

Or from Extensions → Advanced in the GUI ("Trusted signing keys"), backed by `get_trusted_keys()` / `add_trusted_key()` / `remove_trusted_key()` in the Python/web API.

Once added, any installed extension's `RegistryEntry` gets a `.trust_tier` of `"signed"` (verified against a trusted key), `"checksum-only"`, or `"unverified"`.

**For registry maintainers** — generate a keypair and sign your own entries with the bundled tool:

```bash
python -m mornye.tools.registry_signing_cli keygen
# publish the printed public key however you publish your registry;
# keep the private key secret

python -m mornye.tools.registry_signing_cli sign \
  --private-key <base64> --id tidal-web --version 1.2.0 \
  --sha256 <hex> --download-url https://example.com/tidal-web.mornye-ext
# paste the printed "signature" into that entry in your registry.json
```

### Developing Extensions

- **JavaScript extensions** must follow the manifest and runtime contract implemented by this repository's loader (`mornye/extensions/runtime.py`).
- **Python extensions** are ZIP packages (`.mornye-ext` / `.sflx`) containing a manifest and a Python module, loaded directly by `mornye/extensions/python_provider.py`. See **[Writing a Python Extension](python-extensions.md)** for a full walkthrough — the `BaseProvider` contract, the `core` toolbox (`http`, `errors`, `models`, `tagger`, validation, ISRC/link helpers), a complete example provider, and packaging/registry steps.

**Scaffolding a new extension** generates a starting point that already satisfies this repo's own loader, instead of reverse-engineering the shape from an existing extension:

```bash
mornye --ext-scaffold my-provider --runtime python      # or --runtime javascript
# writes ./my-provider/{manifest.json, my_provider.py, README.md}
```

**Validating it** — without installing into your real `~/.mornye/extensions` or contacting any registry — checks the manifest, confirms the entry point exists and imports/parses cleanly, and (Python) that it exposes exactly one `BaseProvider` subclass, or (JavaScript, if `node` is on `PATH`) that it's syntactically valid and calls `registerExtension(...)`:

```bash
mornye --ext-dry-run ./my-provider
# or against an already-packaged ZIP:
mornye --ext-dry-run ./my-provider.mornye-ext
```

If you build something reusable, consider publishing it to your own registry rather than asking the maintainer to bundle or endorse it — see [Extensions](#extensions) above for why nothing is bundled by design.

---

---

## Enforcing trust (`--min-trust-tier`)

Signatures used to be advisory: `trust_tier` was computed, shown as a badge,
and then ignored — an entry whose signature failed to verify installed
exactly like one that verified. A floor makes the verification mean
something.

```bash
# Refuse anything the registry didn't publish a checksum for
mornye --min-trust-tier checksum-only ...

# Refuse anything not signed by a key you added yourself
mornye --min-trust-tier signed ...
```

Also settable as `MORNYE_MIN_TRUST`. The three tiers, in increasing order:

| Tier | Means |
| --- | --- |
| `unverified` | The registry gave no sha256. The default, and today's behaviour — nothing is bundled, so a stricter default would leave a fresh install unable to install anything at all. |
| `checksum-only` | The registry published a sha256 and the package matches it. Proves the package wasn't altered in transit; says nothing about who put it there. |
| `signed` | The entry carries an Ed25519 signature that verifies against a key you added with `--trust-key-add`. |

A rejected entry is skipped with a warning and the rest of the registry is
still processed — the bootstrap doesn't abort. If an entry *claims* a
signature that doesn't verify, the message says so specifically: that is
either the wrong key in your trust store, or something you want to know
about.

The floor does not apply to `install_from_file()`. A local file has no
registry entry to be signed against and could only ever score `unverified`,
so gating it would turn "distrust the registry" into "you may no longer
install your own extension from disk".

---

## What runs where

JavaScript extensions run in their own `node` process. That process is
started with an allowlisted environment rather than a copy of the host's:
previously every third-party extension could read `MORNYE_WEB_TOKEN`,
`AWS_SECRET_ACCESS_KEY` and everything else out of `process.env`. What it
still gets is what a program making HTTPS requests needs — `PATH`, proxy
settings, CA bundles. On POSIX it also runs under address-space, CPU and
file-size limits.

If an extension genuinely needs a variable:

```bash
export MORNYE_EXT_ENV_PASSTHROUGH="MY_PROVIDER_KEY,OTHER_VAR"
```

`MORNYE_EXT_NO_SANDBOX=1` restores the old behaviour wholesale.

Two preloads injected into that process narrow it further. `_netguard.js`
refuses connections to private and local addresses (checked again after DNS
resolves), except a host you typed into one of the extension's
`"grantsNetwork"` settings; `MORNYE_EXT_ALLOW_PRIVATE_NETWORK=1` switches it
off. `_fsguard.js` lets the extension write only to the file it was asked to
produce, its own directory and a temporary directory (plus
`MORNYE_EXT_WRITABLE_DIRS`); `MORNYE_EXT_ALLOW_ANY_WRITE=1` switches it off.

**This is not a security boundary.** The extension still runs as the same OS
user, and both guards run inside its own process, where code set on
defeating them could. It removes an accidental
handover of credentials and caps obvious resource exhaustion; it does not
contain a hostile extension. Real isolation needs a container or a separate
user account.

Python extensions get none of this: they are imported into the Mornye
process, so they share its memory and environment by construction.
