# Mornye guide

The pages here were split out of the project README, which had reached 76 KB
and 87 headings — past the point where either GitHub or PyPI renders it
usefully. The text is unchanged by the split.

| Page | What's in it |
| --- | --- |
| [Quick Start](quick-start.md) | Every way to run it — GUI, web, CLI, terminal UI, Python — and the URL types it accepts |
| [Terminal UI](tui.md) | `--tui`: search, tracks, staged and live queues, history, network-library tools, extension management, and settings |
| [Extensions](extensions.md) | Registries, installing providers, signature verification and trust tiers |
| [Writing a Python Extension](python-extensions.md) | Building a download-provider extension: `BaseProvider`, the `core` toolbox, a full example, packaging and publishing |
| [Downloading from a CSV](csv.md) | Feeding it a file of tracks instead of a link: supported exports, how rows without a link are matched, and the unmatched-row report |
| [Your library in numbers](dashboard.md) | The dashboard built from what you have actually downloaded — top artists, genres, decades, activity |
| [Configuration](configuration.md) | Every option: naming, quality, lyrics, enrichment, transcoding, watch mode, profiles |
| [Network Destinations](network-destinations.md) | Mounted folders, SMB and WebDAV profiles, safe transfers, libraries on a share without a manual mount, CLI selection and Docker modes |
| [API Reference](api-reference.md) | `Mornye` and `AsyncMornye`, and the objects they return |
| [Migration Guide](migration.md) | Moving from the former distribution, CLI, environment, and local state |
| [Local Tagging](local-tagging.md) | Retagging an existing library, what needs fixing and auto-fix, finding and resolving duplicates, MusicBrainz enrichment, download validation |
| [Automation & Operations](automation.md) | JSON output, post-download hooks, notifications, M3U, existing library folders, library rescan, cache maintenance, running the web server, tracks still missing |
| [Following Artists](subscriptions.md) | Subscriptions, new-release checks, downloading a whole catalogue, and the library-upgrade pass |
| [REST API](rest-api.md) | The versioned `/api/v1` surface, quotas and the admin endpoints |
| [The Player](player.md) | The built-in player and its native engine: bitstream to S/PDIF and HDMI, output device, exclusive mode, gapless, ReplayGain, equalizers, keyboard; Home and the listening record, Discord and Last.fm, Mornye Link and Connect, casting |
| [Mornye Link on a server](link-server.md) | Docker, pairing without a screen, multiple library folders, backups and network access |
| [Subsonic](subsonic.md) | Playing the library from Symfonium, Feishin, DSub and other Subsonic apps |
| [Docker](docker.md) | Headless and NAS setups |
| [CLI](cli.md) | The standalone executables |

Elsewhere in the repo:

- [templates/](../../templates/) — ready-to-edit templates: a download script,
  a headless NAS sync, a systemd service
- [SECURITY.md](../../SECURITY.md) — reporting a vulnerability, and what is
  deliberately out of scope
- [CONTRIBUTING.md](../../CONTRIBUTING.md)
