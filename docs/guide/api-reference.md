<!-- Extracted verbatim from README.md. The README had grown to 76 KB
     and 87 headings, which is past the point where either GitHub or
     PyPI renders it usefully. Nothing here was reworded in the split. -->

[← Back to the README](../../README.md)

# API Reference

## API Reference

### `Mornye()` Parameters

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `url` | `str` / `list[str]` | Required | A single URL or a list of URLs (batch mode). |
| `output_dir` | `str` | Required | The destination directory path where the audio files will be saved. |
| `output_path` | `str` | `None` | Exact destination file path for single track downloads. Overrides `output_dir` + `filename_format`. Automatically ignored for albums, playlists and artist discographies. |
| `services` | `list` | `["ext:tidal-web"]` | Extensions to use and their priority order, as `ext:<id>` (or a legacy alias — see [Extensions](extensions.md#extensions)). Each `id` must correspond to an extension you have already installed; nothing is bundled or installed automatically. |
| `registries` | `list` | `None` | One or more extension-registry JSON URLs to add before the run, as an alternative to `MORNYE_REGISTRIES` or a `.env` file. Must be `https://`. Persisted to `~/.mornye/registry_settings.json` on first use, so subsequent runs (CLI, GUI, or Python) pick it up automatically without passing it again — see [Extensions](extensions.md#extensions). |
| `filename_format` | `str` | `"{title} - {artist}"` | Format for naming downloaded files. See placeholders below. |
| `use_track_numbers` | `bool` | `False` | Prefixes the filename with the track number. |
| `use_album_track_numbers` | `bool` | `False` | Uses the track's original album number instead of the download queue position. |
| `use_artist_subfolders` | `bool` | `False` | Automatically organizes downloaded files into subfolders by artist. |
| `use_album_subfolders` | `bool` | `False` | Automatically organizes downloaded files into subfolders by album. |
| `album_folder_year` | `bool` | `False` | Names album subfolders `Album [2017]` when the release year is known, so two editions do not share a folder. |
| `create_playlist_subfolders` | `bool` | `False` | Creates a subfolder per playlist when downloading one, in addition to any artist/album subfolders. Album downloads get an album folder only from `use_album_subfolders`. |
| `first_artist_only` | `bool` | `False` | Uses only the first artist in tags and filename. |
| `artist_separator` | `str` | `None` | Custom separator (e.g. `", "` or `" / "`) to join multiple artists into a single string in tags, instead of using standard multi-value fields. Useful for players like Rekordbox. |
| `include_featuring` | `bool` | `True` | When downloading an artist discography, also includes tracks where the artist appears as a featured artist. (The CLI's `--include-featuring` is off by default.) |
| `library_scan_dirs` | `list` | `None` | Folders that already hold music (an older library, another downloader's output). Tracks found there are not downloaded again, and a playlist's M3U links to them where they are. Also `MORNYE_LIBRARY_SCAN_DIRS`. |
| `max_concurrent_downloads` | `int` | `2` | How many tracks to download in parallel. |
| `tidal_custom_api` | `str` | `None` | Sets `tidal-web`'s `customEndpoint` (a hifi-api compatible server) for this run — see [Passing Settings to an Extension](configuration.md#passing-settings-to-an-extension-eg-a-self-hosted-api-instance). |
| `timeout_s` | `int` | `None` | Per-track download timeout in seconds. It bounds the time until the first byte arrives and, after that, only a stall with no progress: a large file still arriving on a slow connection is not cancelled. A track that times out is marked as failed and Mornye moves on to the next extension or retry. Set to `None` (default) to disable the timeout. |
| `loop` | `int` | `None` | Duration in minutes to keep retrying permanently failed tracks after a full session completes. |
| `track_max_retries` | `int` | `0` | Extra download attempts per track when all extensions fail on the first try. Each retry cycles through all configured extensions again with exponential backoff (2 s → 4 s → 8 s …, capped at 30 s). |
| `quality` | `str` | `"LOSSLESS"` | Requested profile: `LOSSLESS` or `HI_RES_LOSSLESS`. `DOLBY_ATMOS` is also accepted: services whose extension offers an Atmos quality use it, the others fall back to `HI_RES_LOSSLESS`. Legacy provider-specific values are accepted and normalized. |
| `allow_fallback` | `bool` | `True` | For `HI_RES_LOSSLESS`, allows fallback to `LOSSLESS` when the higher-resolution tier is unavailable. The tiers are tried one after the other, every service at each: every service is asked for Hi-Res first, and only then the first service again for Lossless. A 16-bit file turned down in the Hi-Res pass is kept aside and used by the Lossless pass instead of being downloaded again. For a `DOLBY_ATMOS` request that returns HTTP 502, Mornye tries `HI_RES_LOSSLESS` and then `LOSSLESS`; with fallback disabled, that provider fails with a Dolby Atmos availability error and the next provider is tried. With fallback disabled, a file below the requested tier (for example 16-bit/44.1 kHz for a Hi-Res request, or lossy audio for `LOSSLESS`) is deleted and the next provider is tried at the same quality; the track fails only when no provider delivers it. In a strict Hi-Res pass, a Qobuz or TIDAL track that the service's own catalogue explicitly lists at 16-bit is turned down before anything is downloaded; when the catalogue track carries no listing, the `quality` object the extension returns from `checkAvailability()` decides instead (an MQA, ambiguous or unknown answer never skips a track). A `DOLBY_ATMOS` request is sent only to providers whose extension declares an Atmos quality option (Tidal, Amazon), and a file that arrives without Dolby audio is rejected. |
| `log_level` | `int` | `logging.WARNING` | Python logging level. |
| `embed_lyrics` | `bool` | `True` | Whether to fetch and embed synchronized lyrics (LRC) into the audio file. |
| `lyrics_providers` | `list` | `["apple", "binilyrics", "lrclib"]` | Priority order of lyrics providers. All are queried at once; the answers are read back in this order, so the first entry that has lyrics wins. Put `apple` first for word-by-word timing. |
| `apple_lyrics_word_by_word` | `bool` | `True` | Keep Apple's lyrics in their native word-by-word (per-syllable) form. Set `False` to get plain line-synced LRC from Apple instead. Only affects the `apple` provider. |
| `save_lrc` | `bool` | `False` | Also write the lyrics as `<audio file's name>.lrc`, next to the track. |
| `lrc_library_dir` | `str` | `None` | Also collect every lyric into this folder as `Artist - Title.lrc`, the layout overlay players (LyricsX and similar) look lyrics up by. |
| `save_canvas` | `bool` | `False` | Also save the track's Canvas (the short looping visual) next to the track, under the audio file's own name. The extension follows the media actually serves — usually `.mp4`, `.jpg` for the canvases that are a still image. Never embedded — see [Canvas](configuration.md#canvas). |
| `canvas_library_dir` | `str` | `None` | Also collect every canvas into this folder as `Artist - Title`, with the same extension `save_canvas` would give it. |
| `canvas_providers` | `list` | `["spotify", "paxsenix"]` | Where a canvas is looked up, in order: `spotify` asks Spotify's own `canvaz-cache` endpoint, `paxsenix` goes through the public JSON wrapper. |
| `enrich_metadata` | `bool` | `True` | Enables multi-provider metadata enrichment (HD covers, BPM, labels, etc.). |
| `enrich_providers` | `list` | `["deezer", "apple"]` | Priority order of metadata providers to attempt: `deezer` and `apple`. |
| `qobuz_token` | `str` | `None` | Optional setting forwarded to the installed Qobuz extension, if it supports it. Has no built-in behavior of its own. |
| `qobuz_local_api_url` | `str` | `None` | Sets `qobuz-web`'s `customEndpoint` (a qobuz-rest-api compatible server) for this run — see [Passing Settings to an Extension](configuration.md#passing-settings-to-an-extension-eg-a-self-hosted-api-instance). |
| `transcode_to` | `str` | `None` | Converts every finished track to this format: `"flac"`, `"alac"` (`.m4a`), `"wav"`, `"aiff"`, `"wavpack"` (`.wv`), `"tta"`, `"mp3"`, `"aac"` (`.m4a`) or `"opus"` (see [Transcoding](configuration.md#transcoding)). The lossless targets keep the sample rate and bit depth of the source. `None` keeps the extension's original format. Requires `ffmpeg`. |
| `transcode_bitrate` | `str` | `"320k"` | Bitrate used by the lossy `transcode_to` targets, e.g. `"320k"`, `"256k"`, `"192k"`. Ignored by the lossless ones. |
| `transcode_keep_original` | `bool` | `False` | Keeps the original downloaded file next to the converted one. By default the source is deleted once the conversion succeeds. |
| `transcode_max_sample_rate` / `transcode_max_bit_depth` | `int` | `0` / `0` | Caps for converted files: a source above them is brought down (the sample rate within its 44.1k/48k family, the bit depth to 16 or 24 with dither). `0` means no cap — see [Transcoding](configuration.md#transcoding). |
| `transcode_dither` | `str` | `"tpdf"` | Dither used when a bit-depth cap applies: `"tpdf"` or `"tpdf_hp"` (high-pass TPDF). |
| `dolby_to_ac3` | `bool` | `True` | Also saves Dolby Digital Plus (E-AC-3) downloads as a Dolby Digital 5.1 (AC-3, 640k) copy, `… (AC-3).m4a`, for a receiver on an S/PDIF link. Only E-AC-3 files are touched. |
| `dolby_ac3_keep_original` | `bool` | `True` | With `dolby_to_ac3`, keeps the E-AC-3 original beside the AC-3 copy. `False` replaces it. |
| `save_animated_artwork` | `bool` | `None` | Saves the album's animated artwork as `cover.webp` — see [Animated album artwork](configuration.md#animated-album-artwork). `None` follows `MORNYE_ANIMATED_ARTWORKS_ENABLED` (off unless set). |
| `animated_artwork_api_url` | `str` | `None` | API root for animated artwork; `None` uses `MORNYE_ANIMATED_ARTWORKS_API_URL`, or `https://artwork.m8tec.top`. |
| `verify_hires` | `bool` | `False` | Runs a spectral-analysis QA check after each successful lossless download, flagging files that declare a high sample rate but lack real content above standard-definition frequencies (possible upsampling), and files whose declared bit depth is padding (24-bit carrying a 16-bit master). Nothing extra to install. Never fails or delays a download — see [Hi-Res Verification](configuration.md#hi-res-verification). |
| `redownload_fake_hires` | `bool` | `False` | Acts on a `verify_hires` finding instead of only logging it: the flagged file is set aside, the track is downloaded again at `LOSSLESS`, and the flagged file is deleted only once the replacement is on disk (if every extension fails, the original is restored). Implies `verify_hires=True`, and only applies when a Hi-Res quality was requested — see [Hi-Res Verification](configuration.md#hi-res-verification). |
| `check_clean_edits` | `bool` | `False` | For explicit tracks, compares the download with short iTunes/Deezer previews and rejects a censored version, then tries the next extension; if every service only has the censored version, the track fails and no file is kept. Needs `ffmpeg` — see [Rejecting censored versions](configuration.md#rejecting-censored-versions-of-explicit-songs). |
| `post_download_action` | `str` | `"none"` | Action after all downloads finish: `"none"`, `"open_folder"`, `"notify"`, `"command"`. |
| `post_download_command` | `str` | `""` | Shell command to run when `post_download_action="command"`. Supports `{folder}`, `{succeeded}`, `{skipped}`, `{failed}` placeholders; quote `{folder}` in your template (e.g. `'{folder}'`) since the substituted path may contain spaces. |
| `resume` | `bool` | `True` | Continues an interrupted transfer from its `.part` file. `False` is the CLI's `--no-resume` — see [Resuming interrupted downloads](automation.md#resuming-interrupted-downloads). |
| `post_download_hooks` | `list` | `None` | Your own Python, called after every finished track, as `"module:function"` strings (the CLI's `--post-hook`) — see [Post-download hooks](automation.md#post-download-hooks---post-hook). |
| `sync_extensions` | `bool` | `True` | Starts the extension manager on entry, installing the extensions configured for download. `False` skips that step. |
| `batch_tracks` | `bool` | `False` | `Mornye()` only. Treats a list `url` as individual tracks downloaded in one run, instead of one collection per URL, so `max_concurrent_downloads` applies across them. |
| `prefetched_tracks` | `dict` | `None` | `Mornye()` only, with `batch_tracks`: link → `TrackMetadata` already in hand, so those tracks are not looked up again. |

### Why a download failed

`await client.download_request(request)` returns a `DownloadReport`. Each entry of `report.failed` says why without parsing `reason`:

| Field | Type | Description |
| --- | --- | --- |
| `DownloadFailure.error_kind` | `str \| None` | The kind **every** provider failure shares. `None` when they differ or one is unknown, so a provider that was down is never read as a missing track. |
| `DownloadFailure.provider_failures` | `list[ProviderFailure]` | What each provider answered, in the order tried: `provider`, `reason`, `error_kind`, `retryable`. A provider can appear once per quality tier. One that was skipped because it is failing or paused is listed as `UNAVAILABLE`. |
| `DownloadResult.error_kind`, `DownloadResult.provider_failures` | as above | The same, on the result of a single track. |

`error_kind` is the name of a `mornye.core.ErrorKind`, or `None` when the cause is not known. An extension's refusal has a kind only when its answer states one in `error_type` (`not_found`, `track_not_found`, `rate_limited`, `network_error`, `unavailable`, `auth_failed`) or the call itself failed. The names to expect:

- `TRACK_NOT_FOUND`: the provider answered that it does not have the track.
- `HTTP_NOT_FOUND`: a plain HTTP 404, which can also mean a dead URL or relay.
- `NETWORK_ERROR`, `UNAVAILABLE`, `RATE_LIMITED`: the service could not be asked or did not answer.
- `AUTH_FAILED`, `PARSE_ERROR`, `FILE_IO`: the other causes. `FILE_IO` includes too little disk space.

A collection link is one source: its failure describes the first track of the list.

A track is not downloaded when its folder has less than 200 MB free; it fails with `FILE_IO`. Tracks already downloaded are still reported as skipped.

### Filename Format Placeholders & Custom Formatting

#### String Template with Placeholders

When customizing the `filename_format` string, you can use the following dynamic tags:

- `{title}` — Track title
- `{artist}` — Track artist(s)
- `{album}` — Album name
- `{album_artist}` — The artist(s) of the entire album
- `{disc}` — The disc number
- `{track}` — The track's original number in the album
- `{position}` — Download queue / playlist position (zero-padded, e.g. `01`)
- `{date}` — Full release date (e.g., `YYYY-MM-DD`)
- `{year}` — Release year (e.g., `YYYY`)
- `{isrc}` — Track ISRC code
- `{explicit}` — ` (Explicit)` when the track is explicit, nothing otherwise (e.g. `{title}{explicit}`)
- `{platform}` — Source platform (e.g., `"tidal"`, `"soundcloud"`, `"youtube"`) — *the extension/service that provided the download*
- `{id}` — Platform-specific track ID (e.g., Tidal track ID, SoundCloud user ID, YouTube video ID) — useful for tracing a file back to its origin

**Examples:**

```python
Mornye(
    url="https://open.spotify.com/track/...",
    output_dir="./downloads",
    services=["ext:tidal-web"],
    # Standard string template
    filename_format="{year} - {album}/{track}. {title}",
)

# Using platform and ID in the filename (flat):
Mornye(
    url="https://open.spotify.com/playlist/...",
    output_dir="./downloads",
    filename_format="{platform}_{album}_{title}",
)
```

#### Custom Function (Lambda) for Advanced Logic

For complex naming rules, pass a **callable** (function or lambda) instead of a string. The function receives:

- `metadata` — the `TrackMetadata` object
- `platform` — the source platform string (e.g., `"tidal"`)
- `native_id` — the platform-specific ID, or `None` if not available
- `**kwargs` — additional context

The function must return a **filename** (without directory or extension — those are added automatically).

**Example — use ISRC if available, fall back to platform_id:**

```python
from mornye import Mornye

def my_filename_logic(metadata, platform, native_id, **kwargs):
    """
    Prioritize ISRC, then fall back to platform_id for traceability,
    then just use the title.
    """
    if metadata.isrc:
        return metadata.isrc
    
    if native_id:
        return f"{platform}_{native_id}"
    
    return metadata.title

Mornye(
    url="https://open.spotify.com/album/...",
    output_dir="./downloads",
    services=["ext:tidal-web", "ext:soundcloud-web"],
    filename_format=my_filename_logic,  # Pass the function directly
)
```

**Example — include platform and year in filename (flat):**

```python
Mornye(
    url="https://open.spotify.com/playlist/...",
    output_dir="./downloads",
    filename_format=lambda metadata, platform, native_id, **kw: (
        f"{platform}_{metadata.year or 'unknown'}_{metadata.title}"
    ),
)
```

### CLI Flag Reference

| Flag | Short | Default | Description |
| --- | --- | --- | --- |
| `--service` | `-s` | `ext:tidal-web` | One or more extensions in priority order, as `ext:<id>` (or a legacy alias resolved to an installed extension — see [Extensions](extensions.md#extensions)). |
| `--registries` | | `None` | An extension-registry JSON URL to add before running; repeat the flag for each one. Alternative to `MORNYE_REGISTRIES` or a `.env` file. Must be `https://`. Persisted to `~/.mornye/registry_settings.json`, so you only need to pass it once — see [Extensions](extensions.md#extensions). |
| `--filename-format` | `-f` | `{title} - {artist}` | Filename template with placeholders. |
| `--output-path` | `-o` | `None` | Exact output file path for single track downloads. Ignored for albums, playlists and discographies. |
| `--quality` | `-q` | `LOSSLESS` | Requested profile: `LOSSLESS` or `HI_RES_LOSSLESS`. `DOLBY_ATMOS` is also accepted: services whose extension offers an Atmos quality use it, the others fall back to `HI_RES_LOSSLESS`. Legacy provider-specific values are accepted and normalized. |
| `--ext-quality` | | `None` | `SERVICE=ID`: use one of an extension's own quality options for a service, e.g. `--ext-quality amazon=ac4`. Repeatable; overrides `--quality` for that service. `--ext-settings <extension>` lists the ids. Also `MORNYE_EXTENSION_QUALITY=amazon=ac4,tidal=LOSSLESS`. |
| `--fallback` | | `True` | Let a lower tier be served when the requested `--quality` is unavailable for a track. The tiers are tried one after the other, every service at each — Hi-Res from every service first, then Lossless — and a 16-bit file turned down in the Hi-Res pass is reused by the Lossless pass rather than downloaded again. A Dolby Atmos HTTP 502 also tries `HI_RES_LOSSLESS`, then `LOSSLESS`. Enabled by default; the flag exists to override a profile that disabled it. |
| `--no-fallback` | | | Never accept a lower tier than `--quality`: a lower-tier file is discarded and the next provider is tried at the same quality; the track fails only when none has it. A Dolby Atmos HTTP 502 fails that provider with an availability error and the next provider is tried. |
| `--use-track-numbers` | | `False` | Prefix filenames with track numbers. |
| `--use-album-track-numbers` | | `False` | Use the track's original album number instead of queue position. |
| `--use-artist-subfolders` | | `False` | Organize files into per-artist subfolders. |
| `--use-album-subfolders` | | `False` | Organize files into per-album subfolders. |
| `--album-folder-year` | | `False` | Name album subfolders `Album [2017]` when the year is known (also `MORNYE_ALBUM_FOLDER_YEAR`). |
| `--playlist-subfolders` | | `True` | Create a subfolder for playlist downloads (enabled by default). |
| `--no-playlist-subfolders` | | | Keep playlist downloads directly in the output directory instead of a subfolder. |
| `--library-scan-dir DIR` | | `None` | A folder that already holds music (repeatable; also `MORNYE_LIBRARY_SCAN_DIRS`, comma-separated). Playlist and single tracks found there are not downloaded again and the playlist's M3U links to them. Albums always download in full. |
| `--first-artist-only` | | `False` | Use only the first artist in tags and filename. |
| `--artist-separator` | | `None` | Custom separator for joining multiple artists in tags (e.g. `", "` or `" / "`). Useful for Rekordbox. |
| `--include-featuring` | | `False` | Include tracks where the artist appears as a featured artist. Only applies to artist/discography URLs. |
| `--qobuz-local-api` | | `None` | Sets `qobuz-web`'s `customEndpoint` for this run. |
| `--tidal-api` | | `None` | Sets `tidal-web`'s `customEndpoint` for this run. |
| `--qobuz-api-key` | | `None` | Sets `qobuz-web`'s `customEndpointApiKey` (sent as `X-API-Key` to the custom endpoint) for this run. |
| `--timeout` | | `180` | Seconds a provider attempt may take to deliver its first byte and, after that, to go without any progress. A transfer that is still progressing is not cancelled; one that stalls is terminated and marked as failed, then Mornye moves to the next extension or retry. |
| `--loop` | `-l` | `None` | Keep retrying permanently failed tracks every N minutes. |
| `--watch` | | `None` | Re-run this exact command every N minutes, forever, instead of exiting after one pass. See [Watch Mode](configuration.md#watch-mode-keep-syncing-on-an-interval). |
| `--retries` | | `0` | Extra per-track download attempts on failure. Cycles through all configured extensions with exponential backoff. |
| `--metadata-delay-min` / `--metadata-delay-max` | | `0` / `0` | Random minimum/maximum seconds between metadata requests. |
| `--provider-delay-min` / `--provider-delay-max` | | `0` / `0` | Random minimum/maximum seconds between provider attempts. |
| `--auto-rate-limit-cooldown` / `--no-auto-rate-limit-cooldown` | | on | Pause all new requests after HTTP 429, honoring `Retry-After`. |
| `--max-concurrent` | | `2` | How many tracks to download at once. Each track still tries its providers in order/fallback on its own — this only controls how many tracks run simultaneously. Use `1` for fully sequential downloads with no interleaved console output. |
| `--playlist` | `-p` | `None` | Playlist URL to sync; repeat once per playlist. All tracks go to a single destination folder, shared tracks are downloaded once, and each playlist gets its own M3U file (see [Multiple Playlists in One Folder](configuration.md#multiple-playlists-in-one-folder)). |
| `--m3u` | | `m3u8` | Playlist file written for each `--playlist`: `m3u8`, `m3u` or `none`. Rewritten only when its content changed. |
| `--transcode` | | `none` | Convert every downloaded track to this format: `none`, `flac`, `alac`, `wav`, `aiff`, `wavpack`, `tta`, `mp3`, `aac` or `opus`. Requires `ffmpeg`. |
| `--mp3` | | | Shorthand for `--transcode mp3`. |
| `--alac` | | | Shorthand for `--transcode alac` — lossless `.m4a`, read natively by macOS. |
| `--transcode-bitrate` | | `320k` | Bitrate used by the lossy `--transcode` targets, e.g. `320k`, `256k`, `192k`. Ignored by the lossless ones. |
| `--keep-original` | | `False` | Keep the original downloaded file alongside the transcoded one. |
| `--transcode-max-rate` | | `0` | Cap the sample rate of converted files (Hz), within the 44.1k/48k family; `0` = no cap. |
| `--transcode-max-depth` | | none | Cap the bit depth of converted files: `16` or `24`. |
| `--transcode-dither` | | `tpdf` | Dither for a bit-depth cap: `tpdf` or `tpdf_hp` (high-pass TPDF). |
| `--dolby-ac3` / `--no-dolby-ac3` | | on | Also save Dolby Digital Plus (E-AC-3) downloads as Dolby Digital 5.1 (AC-3, 640k), beside the original as `… (AC-3).m4a`. Only E-AC-3 files are touched. |
| `--dolby-ac3-replace` | | off | With `--dolby-ac3`, replace the E-AC-3 original with the AC-3 copy instead of keeping both. |
| `--verify-hires` | | `False` | Runs a spectral-analysis QA check after each successful lossless download, flagging files that declare a high sample rate but lack real content above standard-definition frequencies (possible upsampling), and files whose declared bit depth is padding (24-bit carrying a 16-bit master). Nothing extra to install. Never fails or delays a download — see [Hi-Res Verification](configuration.md#hi-res-verification). |
| `--redownload-fake-hires` | | `False` | Acts on a `certain` or `likely` `--verify-hires` finding instead of only logging it (a `suspect`, which may be a genuine filtered master, is only reported): the flagged file is set aside, the track is downloaded again at `LOSSLESS`, and the flagged file is deleted only once the replacement is on disk (if every extension fails, the original is restored). Implies `--verify-hires`, and only applies when a Hi-Res quality was requested — see [Hi-Res Verification](configuration.md#hi-res-verification). |
| `--check-clean-edits` | | `False` | For explicit tracks, compares the download with short iTunes/Deezer previews and rejects a censored version, then tries the next extension; if every service only has the censored version, the track fails and no file is kept. Needs `ffmpeg` — see [Rejecting censored versions](configuration.md#rejecting-censored-versions-of-explicit-songs). |
| `--verbose` | `-v` | `False` | Enable debug logging. |
| `--log-level` | | `INFO` | Console log level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` (aliases like `WARN` and numeric values are accepted). The default reports the milestones of a run — provider tried, ticket, audio fetch, transcode. Third-party libraries (httpx, httpcore, hpack, urllib3) are held at `WARNING` unless the level is `DEBUG`, so `INFO` stays readable. Overrides `--verbose`, which is a shorthand for `DEBUG`. A level stored in a profile ranks below `--verbose`. |
| `--no-lyrics` | | `False` | Disable lyrics embedding (lyrics are embedded by default). |
| `--lyrics-providers` | | `apple binilyrics lrclib` | Lyrics provider priority order. The same default applies everywhere: CLI, Python API, TUI and GUI. |
| `--apple-lyrics-line-synced` | | off | Get plain line-synced LRC from the Apple lyrics provider instead of word-by-word (per-syllable) enhanced LRC. |
| `--save-lrc` | | off | Also write the lyrics as an `.lrc` file next to the track, under the audio file's own name. |
| `--lrc-dir` | `DIR` | — | Also collect every lyric into `DIR` as `Artist - Title.lrc`. |
| `--save-canvas` | | off | Also save the track's Spotify Canvas next to it, under the audio file's own name, with the extension of the media Spotify serves (usually `.mp4`, `.jpg` for a still). |
| `--canvas-dir` | `DIR` | — | Also collect every canvas into `DIR` as `Artist - Title`, with the extension of the media Spotify serves (usually `.mp4`, `.jpg` for a still). |
| `--canvas-providers` | | `spotify paxsenix` | Where a canvas is looked up, in order. |
| `--no-enrich` | | `False` | Disable multi-provider metadata enrichment (enrichment is enabled by default). |
| `--enrich-providers` | | `deezer apple` | Metadata enrichment provider priority order; accepts `deezer` and `apple`. |
| `--animated-artwork` / `--no-animated-artwork` | | off | Save the album's animated artwork as `cover.webp` — see [Animated album artwork](configuration.md#animated-album-artwork). Defaults to `MORNYE_ANIMATED_ARTWORKS_ENABLED`. |
| `--animated-artwork-api-url` | | `https://artwork.m8tec.top` | API root for animated artwork. |
| `--post-action` | | `none` | Action after all downloads finish: `none`, `open_folder`, `notify`, `command`. |
| `--post-command` | | `""` | Shell command for `--post-action=command`. Placeholders: `{folder}`, `{succeeded}`, `{skipped}`, `{failed}`; quote `{folder}` in your template (e.g. `'{folder}'`) since the substituted path may contain spaces. |
| `--profile` | | `None` | Load a saved profile. CLI flags override profile values. |
| `--save-profile` | | `None` | Save current CLI configuration as a named profile after the run. |
| `--gui` | | `False` | Launch the GUI as a native window (pywebview). See [GUI Mode](quick-start.md#gui-mode-recommended-for-most-users). |
| `--web` | | `False` | Launch the same GUI as a local web server instead of a native window. See [Web Mode](quick-start.md#web-mode-same-gui-in-your-browser). |
| `--host` | | `127.0.0.1` | Host to bind `--web` to. Only change this deliberately — see the security note under [Web Mode](quick-start.md#web-mode-same-gui-in-your-browser). |
| `--port` | | `8000` | Port to bind `--web` to. |
| `--web-token` | | `None` | Shared secret required on every `--web` request. Falls back to `MORNYE_WEB_TOKEN`. See [Authentication](quick-start.md#authentication---web-token). |
| `--web-multiuser` | | `False` | Require per-account login for `--web` instead of/alongside `--web-token`. See [Multi-user mode](quick-start.md#multi-user-mode---web-multiuser). |
| `--web-user-add` | | | Create a `--web-multiuser` account: `--web-user-add USERNAME PASSWORD`. |
| `--web-user-remove` | | | Delete a `--web-multiuser` account by username. |
| `--web-user-list` | | | List configured `--web-multiuser` usernames. |
| `--tui` | | `False` | Launch the terminal UI, the guided mode. See [Terminal UI](tui.md). |
| `--interactive` | | `False` | **Deprecated** — an alias for `--tui`, with a warning. The step-by-step wizard it used to open has been removed. |
| `--registry-directories` | | `None` | A directory JSON URL to add before running (lists registries, not extensions — repeat once per URL). Alternative to `MORNYE_REGISTRY_DIRECTORIES`. See [Extension Discovery](extensions.md#extension-discovery-directories). |
| `--trust-key-add` | | | Trust a registry-signing public key: `--trust-key-add NAME PUBLIC_KEY_B64`. See [Registry Trust](extensions.md#registry-trust-signed-extensions). |
| `--trust-key-remove` | | | Remove a trusted key by name. |
| `--trust-key-list` | | | List trusted key names/public keys. |
| `--ext-scaffold` | | | Generate a new extension skeleton: `--ext-scaffold NAME [--runtime python\|javascript] [--output-dir DIR]`. See [Developing Extensions](extensions.md#developing-extensions). |
| `--ext-dry-run` | | | Validate an extension (directory or packaged ZIP) without installing it or contacting any registry: `--ext-dry-run PATH`. |
| `--ext-settings` / `--ext-set` | | | Show an extension's settings and quality options (`--ext-settings ID`), or save one (`--ext-set ID.KEY=VALUE`, repeatable) — see [Passing Settings to an Extension](configuration.md#passing-settings-to-an-extension-eg-a-self-hosted-api-instance). |
| `--min-trust-tier` | | `unverified` | Refuse registry extensions below `unverified`, `checksum-only` or `signed`. Falls back to `MORNYE_MIN_TRUST` — see [Registry Trust](extensions.md#registry-trust-signed-extensions). |
| `--network-destination` | | `None` | Send completed files to a saved SMB, WebDAV or HTTP(S) destination by its ID (`--smb-destination` is an alias) — see [Network Destinations](network-destinations.md). |
| `--health-check` | | | Probe the lyrics providers' servers and the installed extensions, print the report and exit. Narrow it with `--lyrics-providers`. |
| `--signed-sessions` | | | List the stored signed sessions and exit (`--signed-sessions-clear`, `--signed-sessions-prune` to remove them). |
| `--self-update` | | | Update Mornye to the latest release the way it was installed (pip, pipx, uv, the `.dmg` app, the Windows installer, the AppImage or a single-file build); in Docker, through Watchtower when `MORNYE_WATCHTOWER_TOKEN` is set. |

Other flags are covered with their feature: `--csv*` in [Downloading from a CSV](csv.md); `--json`, `--post-hook`, `--no-resume`, `--notify*`, `--library-rescan`, `--write-m3u` and `--stats` in [Automation & Operations](automation.md); the `--subscribe*`/`--upgrade*` family in [Following Artists](subscriptions.md); `--split-cue` in [Following Artists](subscriptions.md); `--dedup*` and the tagging tools in [Local Tagging](local-tagging.md).

---
