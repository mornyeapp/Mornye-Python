"""Pydantic models for mornye.
Replace raw dicts to guarantee validation, coercion, and zero KeyError.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from .errors import RETRYABLE_KINDS, ErrorKind

_COPYRIGHT_MARK = re.compile(r"^\s*(?:[©℗]|\([cp]\))\s*", re.IGNORECASE)


def collapse_copyright(value: str) -> str:
    """Merge a © line and a ℗ line that say the same thing into one.

    Providers that expose the composition and the recording rights separately
    (Spotify's C / P entries) often join them with " · ", and for most
    releases both read "2026 Label, distributed by X", so the same sentence
    showed up twice in the UI and in the written COPYRIGHT tag.
    """
    parts = [p.strip() for p in str(value or "").split(" · ") if p.strip()]
    if len(parts) < 2:
        return str(value or "").strip()
    seen: dict[str, str] = {}
    marks: set[str] = set()
    for part in parts:
        mark = _COPYRIGHT_MARK.match(part)
        if mark:
            marks.add(mark.group(0).strip().upper())
        key = " ".join(_COPYRIGHT_MARK.sub("", part).casefold().split())
        seen.setdefault(key, part)
    if len(seen) == 1 and {"©", "℗"} <= marks:
        text = _COPYRIGHT_MARK.sub("", next(iter(seen.values())))
        return f"©℗ {text}"
    return " · ".join(seen.values())


# ---------------------------------------------------------------------------
# Track / Metadata
# ---------------------------------------------------------------------------


class TrackMetadata(BaseModel):
    # Campi Base
    id: str
    title: str
    artists: str
    album: str
    album_artist: str
    isrc: str = ""
    track_number: int = 0
    disc_number: int = 1
    total_tracks: int = 0
    total_discs: int = 1  # Definito una sola volta
    duration_ms: int = 0
    release_date: str = ""
    cover_url: str = ""
    external_url: str = ""
    copyright: str = ""
    publisher: str = ""  # Definito una sola volta
    composer: str = ""
    genre: str = ""
    bpm: int = 0
    extra_info: dict = Field(default_factory=dict)  # Usa Field
    upc: str = ""
    album_type: str = ""
    preview_url: str = ""
    album_id: str = ""
    album_url: str = ""
    artist_id: str = ""
    artist_url: str = ""
    artists_data: list = Field(default_factory=list)
    #: The credited artists as a *list*, when the source knew them as one.
    #: `artists` is that list joined with ", ", and the join is lossy: an
    #: artist whose own name contains a comma ("Tyler, The Creator") cannot
    #: be recovered from the joined string, which is how the artist
    #: subfolder for CHROMAKOPIA came out as "Tyler". Sources that have the
    #: real list (Spotify's GraphQL payloads) fill this in; everything else
    #: leaves it empty and first_artist falls back to splitting.
    artist_names: list[str] = Field(default_factory=list)
    album_artist_names: list[str] = Field(default_factory=list)
    plays: str = "0"
    is_explicit: bool = False
    status: str = ""
    rank: str = ""

    @field_validator("copyright", mode="after")
    @classmethod
    def _collapse_copyright(cls, v: str) -> str:
        return collapse_copyright(v)

    description: str = ""
    avatar_url: str = ""
    header_url: str = ""

    @field_validator("title", "artists", "album", "album_artist", mode="before")
    @classmethod
    def strip_str(cls, v: object, info: ValidationInfo) -> str:
        if not v:
            return "Unknown"
        s = str(v).strip()

        if info.field_name in ("artists", "album_artist"):
            s = s.replace(" & ", ", ")
            s = s.replace(" / ", ", ")
            s = s.replace(" feat. ", ", ")
            s = s.replace(" ft. ", ", ")
            parts = [p.strip() for p in s.split(",") if p.strip()]
            s = ", ".join(parts)
        return s or "Unknown"

    @field_validator("artist_names", "album_artist_names", mode="before")
    @classmethod
    def strip_name_list(cls, v: object) -> list[str]:
        if not v:
            return []
        items: Iterable[object] = (
            [v] if isinstance(v, str) else cast("Iterable[object]", v)
        )
        return [s for s in (str(x).strip() for x in items) if s]

    @model_validator(mode="after")
    def _fill_open_urls(self) -> TrackMetadata:
        """Derives artist_url/album_url from their ids when a source sets the
        id but not the URL (most of spotify_metadata.py's call sites do — see
        _first_artist_id there). The ids are always raw Spotify ids whichever
        provider ends up serving the audio: metadata always comes from
        Spotify in this app, only the download does not.
        """
        if self.artist_id and not self.artist_url:
            self.artist_url = f"https://open.spotify.com/artist/{self.artist_id}"
        if self.album_id and not self.album_url:
            self.album_url = f"https://open.spotify.com/album/{self.album_id}"
        return self

    @property
    def year(self) -> str:
        """Estrae l'anno dalla release_date (YYYY-MM-DD)."""
        return self.release_date[:4] if len(self.release_date) >= 4 else ""

    @property
    def duration_seconds(self) -> float:
        """Converte la durata da millisecondi a secondi."""
        return self.duration_ms / 1000

    @staticmethod
    def _lead(names: list[str], joined: str) -> str:
        """The first credited name out of `names`, or out of `joined`.

        Splitting `joined` on the comma is only ever a guess — it is exactly
        the guess that turned "Tyler, The Creator" into "Tyler" — so it is
        used only when the source never told us the individual names.
        """
        for name in names:
            cleaned = str(name).strip()
            if cleaned:
                return cleaned
        return joined.split(",")[0].strip()

    @property
    def first_artist(self) -> str:
        """Returns only the first artist from the list."""
        return self._lead(self.artist_names, self.artists)

    @property
    def first_album_artist(self) -> str:
        """The first credited album artist.

        Separate from first_artist because the two credit lists differ: a
        featured track is "Tyler, The Creator, Lola Young" by artist and
        "Tyler, The Creator" by album artist, and taking the lead of the
        wrong one drops the feature or keeps it where it does not belong.
        """
        return self._lead(self.album_artist_names, self.album_artist)

    def as_flac_tags(self, *, first_artist_only: bool = False) -> dict[str, str]:
        artist = self.first_artist if first_artist_only else self.artists
        album_artist = (
            self.first_album_artist if first_artist_only else self.album_artist
        )

        tags: dict[str, str] = {
            "TITLE": self.title,
            "ARTIST": artist,
            "ALBUM": self.album,
            "ALBUMARTIST": album_artist,
            "DATE": self.year,
            "TRACKNUMBER": str(self.track_number or 1),
            "TRACKTOTAL": str(self.total_tracks or 1),
            "DISCNUMBER": str(self.disc_number or 1),
            "DISCTOTAL": str(self.total_discs or 1),
        }

        for key, val in [
            ("ISRC", self.isrc),
            ("COPYRIGHT", self.copyright),
            ("COMPOSER", self.composer),
            ("ORGANIZATION", self.publisher),
            ("URL", self.external_url),
        ]:
            if val:
                tags[key] = val

        if self.is_explicit:
            tags["ITUNESADVISORY"] = "1"

        return tags

    def with_enrichment(self, extra: Any) -> TrackMetadata:
        """Returns a new instance updated with the enrichment data.

        FIX: previously used direct assignment (self.field = value),
        which is an anti-pattern for Pydantic v2. Now uses model_copy(update={})
        which is the idiomatic approach and produces a new immutable object.
        """
        updates: dict[str, Any] = {}

        if extra.genre:
            updates["genre"] = extra.genre

        if extra.label:
            if self.album in ("SoundCloud", "") or not self.album:
                updates["album"] = extra.label
            updates["publisher"] = extra.label

        if extra.bpm:
            updates["bpm"] = extra.bpm

        if extra.cover_url_hd:
            updates["cover_url"] = extra.cover_url_hd

        if extra.isrc and not self.isrc:
            updates["isrc"] = extra.isrc

        if not updates:
            return self
        return self.model_copy(update=updates)

    # update_from_enriched removed — was using object.__setattr__ bypassing Pydantic v2.
    # Use with_enrichment() instead.


# ---------------------------------------------------------------------------
# Download Result
# ---------------------------------------------------------------------------


#: Container a finished file can be in — the extension without its dot, which
#: is what extensions/provider._ext_to_fmt() produces. Every value of
#: core.transcode.extension_for() must appear here or a transcoded download
#: fails validation; tests/test_transcode_lossless.py enforces that.
AudioFormat = Literal["flac", "mp3", "m4a", "mp4", "wav", "aiff", "wv", "tta", "opus"]


@dataclass
class ProviderFailure:
    """Why one provider did not deliver a track."""

    provider: str
    reason: str
    #: An ErrorKind name ("NETWORK_ERROR"), or None when it is not known.
    error_kind: str | None = None
    retryable: bool = False


def common_error_kind(failures: Iterable[ProviderFailure]) -> str | None:
    """The kind every failure shares, or None: one provider being down must
    not be read as the track being missing."""
    kinds = {failure.error_kind for failure in failures}
    return kinds.pop() if len(kinds) == 1 else None


def provider_failure(
    provider: str, reason: str, kind: str | None, retryable: bool = False
) -> ProviderFailure:
    """A ProviderFailure whose `retryable` follows `kind` when it is known."""
    if kind is not None:
        retryable = ErrorKind[kind] in RETRYABLE_KINDS
    return ProviderFailure(provider, reason, kind, retryable)


class DownloadResult(BaseModel):
    """Represents the outcome of a download operation."""

    success: bool
    provider: str
    source: str | None = None
    file_path: str | None = None
    format: AudioFormat | None = None
    error: str | None = None
    skipped: bool = False
    #: An ErrorKind name, or None when the cause is not known.
    error_kind: str | None = None
    #: What each provider asked for this track answered, in the order tried.
    provider_failures: list[ProviderFailure] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_consistency(self) -> DownloadResult:
        """Validates that if the download succeeded, the path is present."""
        if self.success and not self.file_path:
            msg = "success=True requires a file_path"
            raise ValueError(msg)
        return self

    @classmethod
    def ok(
        cls,
        provider: str,
        file_path: str,
        fmt: AudioFormat = "flac",
        source: str | None = None,
    ) -> DownloadResult:
        return cls(
            success=True,
            provider=provider,
            source=source,
            file_path=file_path,
            format=fmt,
        )

    @classmethod
    def skipped_result(
        cls,
        provider: str,
        file_path: str,
        fmt: AudioFormat | None = None,
        source: str | None = None,
    ) -> DownloadResult:
        return cls(
            success=True,
            provider=provider,
            source=source,
            file_path=file_path,
            format=fmt,
            skipped=True,
        )

    @classmethod
    def fail(
        cls,
        provider: str,
        error: str,
        kind: ErrorKind | str | None = None,
        provider_failures: Iterable[ProviderFailure] = (),
    ) -> DownloadResult:
        return cls(
            success=False,
            provider=provider,
            error=error,
            error_kind=kind.name if isinstance(kind, ErrorKind) else kind,
            provider_failures=list(provider_failures),
        )


# ---------------------------------------------------------------------------
# Filename / Path Helpers
# ---------------------------------------------------------------------------

_UNSAFE_RE = re.compile(r'[\\/*?:"<>|]')
_WHITESPACE = re.compile(r"\s+")

#: Linux filesystems (ext4, btrfs, xfs — Docker volumes, most NAS shares)
#: cap a single path component at 255 *bytes*, and a CJK character is three
#: of them: a long classical or J-pop title failed with "File name too long"
#: there while working on macOS, which counts characters. Track files stop
#: well short of 255 because temporary names are longer than the final one
#: (".part", "."+stem+".mornye-transcode"+ext); folders get nothing appended.
MAX_FILENAME_BYTES = 200
MAX_DIRNAME_BYTES = 240


def fit_name_bytes(
    name: str, max_bytes: int = MAX_FILENAME_BYTES, suffix: str = ""
) -> str:
    """`name` shortened so `name + suffix` fits in `max_bytes` of UTF-8.

    Cut on a character boundary (never mid-sequence), then trailing spaces,
    dots and dangling separators are dropped so the result is still a valid,
    tidy name on every platform. `suffix` (an extension) is kept whole.
    """
    budget = max_bytes - len(suffix.encode("utf-8"))
    encoded = name.encode("utf-8")
    if len(encoded) <= budget:
        return name + suffix
    cut = encoded[: max(budget, 1)].decode("utf-8", errors="ignore")
    cut = cut.rstrip(" .-_,;([{")
    return (cut or "Unknown") + suffix


def safe_dir_name(value: str, fallback: str = "Unknown") -> str:
    """One folder name: unsafe characters replaced, length bounded in bytes."""
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", (value or "").strip())
    cleaned = cleaned.strip(" .")
    if not cleaned:
        return fallback
    return fit_name_bytes(cleaned, MAX_DIRNAME_BYTES).strip(" .") or fallback


def album_dir_name(track: TrackMetadata, with_year: bool = False) -> str:
    """The album subfolder of `track`: "Flower Boy", or "Flower Boy [2017]".

    The year tells two editions of one album apart, which otherwise share a
    folder (issue #291). Without a known year it is the plain album name.
    """
    album = (track.album or "").strip()
    if with_year and track.year and album:
        album = f"{album} [{track.year}]"
    return safe_dir_name(album)


def split_credit(value: str, known: list[str] | None = None) -> list[str]:
    """A joined credit string broken back into the artists it names.

    The comma is both the separator and an ordinary character inside a name,
    so splitting on it alone turns "Tyler, The Creator, Lola Young" into
    three artists — which is how a FLAC ended up with ARTIST written twice,
    as "Tyler" and "The Creator". `known` is the list the source actually
    had (TrackMetadata.artist_names); the names in it are matched first and
    kept whole, and only what is left over is split.
    """
    text = (value or "").strip()
    if not text:
        return []

    remaining = text
    names: list[str] = []
    # Longest first: a name that is a prefix of another ("Tyler" of "Tyler,
    # The Creator") must not claim the match.
    candidates = sorted(
        {n.strip() for n in (known or []) if n and n.strip()},
        key=len,
        reverse=True,
    )
    while remaining:
        for candidate in candidates:
            if remaining[: len(candidate)].casefold() == candidate.casefold():
                names.append(remaining[: len(candidate)])
                remaining = remaining[len(candidate) :].lstrip().lstrip(",").lstrip()
                break
        else:
            head, sep, remaining = remaining.partition(",")
            head = head.strip()
            if head:
                names.append(head)
            remaining = remaining.strip()
            if not sep:
                break
    return names


def sanitize(value: str, fallback: str = "Unknown") -> str:
    """Removes caratteri non validi per i filesystem e normalizza gli spazi."""
    if not value:
        return fallback
    cleaned = _UNSAFE_RE.sub("", value)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    return cleaned or fallback


def leaves_folder(fmt: str) -> bool:
    """Whether a filename template itself is absolute or climbs with ".."."""
    parts = [part.strip() for part in re.split(r"[/\\]", fmt.strip())]
    absolute = len(parts) > 1 and not parts[0]
    return absolute or ".." in parts or bool(re.match(r"~|[A-Za-z]:", parts[0]))


def build_filename(
    metadata: TrackMetadata,
    fmt: str | Callable[..., str],
    position: int = 1,
    include_track_number: bool = False,
    use_album_track_number: bool = False,
    first_artist_only: bool = False,
    extension: str = ".flac",
    platform: str = "",
    native_id: str = "",
) -> str:
    """Builds the final filename applying placeholders, legacy formats,
    or a user-supplied function.

    Supported placeholders: {title}, {artist}, {album}, {album_artist}, {year},
    {date}, {disc}, {isrc}, {track}, {position}, {platform}, {id}, {explicit}.

    {explicit} is " (Explicit)" for a track marked explicit and nothing
    otherwise, so "{title}{explicit}" reads right either way (issue #290).

    {platform} is the name of the provider/extension that will serve this file
    (e.g. "ext:tidal-web"); {id} is that provider's own native ID for the
    matched track (e.g. a Tidal or SoundCloud track ID) — NOT the Spotify ID,
    which is available separately as `metadata.id` if needed via a callable.
    Both are only known once a provider has matched the track, so they may be
    empty ("") in contexts where no provider has been selected yet (see the
    `platform`/`native_id` docstring note on BaseProvider._build_output_path).

    `fmt` can also be a callable instead of a template string, for logic that
    a placeholder string can't express — e.g. "use the ISRC if present,
    otherwise fall back to platform_id":

        def my_filename(metadata, *, platform, native_id, **_ctx) -> str:
            if metadata.isrc:
                return metadata.isrc
            return f"{platform}_{native_id}" if native_id else metadata.title

        Mornye(..., filename_format=my_filename)

    The callable receives `metadata` positionally, plus every value used to
    resolve the built-in placeholders as keyword arguments: `position`,
    `include_track_number`, `use_album_track_number`, `first_artist_only`,
    `platform`, `native_id`, `extension` (with the leading dot, e.g. ".flac").
    Its return value is used as the filename (extension appended
    automatically, same as the string-template path) after the same unsafe-
    character stripping applied everywhere else — you don't need to sanitize
    it yourself, but do keep in mind the result must be a non-empty string.

    Note: a filename_format that uses {platform}/{id} (or a callable that
    depends on them) may not be resolvable yet in contexts that run before any
    provider has been chosen — currently, only the pre-download "does the
    transcoded file already exist" check in downloader.transcode_target_path().
    There, platform/native_id are always "", so such a format won't match the
    path a provider later actually writes to, and that specific dedup check is
    skipped rather than producing a wrong match — it never causes data loss or
    a crash, just a missed early-exit in that one case.
    """
    if callable(fmt):
        result = fmt(
            metadata,
            position=position,
            include_track_number=include_track_number,
            use_album_track_number=use_album_track_number,
            first_artist_only=first_artist_only,
            platform=platform,
            native_id=native_id,
            extension=extension,
        )
        if not isinstance(result, str) or not result.strip():
            msg = (
                "filename_format callable must return a non-empty string, "
                f"got {result!r}"
            )
            raise ValueError(msg)
        result = sanitize(result)
        result = _WHITESPACE.sub(" ", result).strip() or "Unknown"
        return _with_extension(result, extension)

    artist = sanitize(metadata.first_artist if first_artist_only else metadata.artists)
    album_artist = sanitize(
        metadata.first_album_artist if first_artist_only else metadata.album_artist,
    )
    title = sanitize(metadata.title)
    album = sanitize(metadata.album)
    year = sanitize(metadata.year, fallback="")
    date = sanitize(metadata.release_date)
    disc = metadata.disc_number

    track_number = (
        metadata.track_number
        if (use_album_track_number and metadata.track_number > 0)
        else position
    )

    if "{" in fmt:
        # The format already numbers the file: the option adds no second one.
        has_track_placeholder = "{track}" in fmt or "{position}" in fmt
        result = (
            fmt.replace("{title}", title)
            .replace("{artist}", artist)
            .replace("{album}", album)
            .replace("{album_artist}", album_artist)
            .replace("{year}", year)
            .replace("{date}", date)
            .replace("{disc}", str(disc) if disc > 0 else "")
            .replace("{isrc}", sanitize(metadata.isrc))
            .replace("{position}", f"{position:02d}")
            .replace("{platform}", sanitize(platform, fallback=""))
            .replace("{id}", sanitize(native_id, fallback=""))
            .replace("{explicit}", " (Explicit)" if metadata.is_explicit else "")
        )

        if metadata.track_number > 0:
            result = result.replace("{track}", f"{metadata.track_number:02d}")
        else:
            result = re.sub(r"\{track\}[\.\s-]*", "", result)
        if include_track_number and not has_track_placeholder and track_number > 0:
            result = f"{track_number:02d}. {result}"
        if not leaves_folder(fmt):
            # An album called ".." or a missing {year} must not do what the
            # format itself does not: climb out of the folder.
            result = re.sub(r"^[\s/\\]+", "", result)
            result = re.sub(r"(^|[/\\])\s*\.\.\s*(?=[/\\])", r"\1_", result)
            if os.name == "nt":
                result = re.sub(r"^([A-Za-z]):", r"\1_", result)
    else:
        if fmt == "artist-title":
            result = f"{artist} - {title}"
        elif fmt == "title":
            result = title
        else:
            result = f"{title} - {artist}"

        track_number = metadata.track_number if use_album_track_number else position
        if include_track_number and track_number > 0:
            result = f"{track_number:02d}. {result}"

    result = _WHITESPACE.sub(" ", result).strip() or "Unknown"
    return _with_extension(result, extension)


def _with_extension(stem: str, extension: str) -> str:
    """`stem` + `extension`, bounded to MAX_FILENAME_BYTES."""
    if extension and stem.lower().endswith(extension.lower()):
        stem = stem[: -len(extension)]
    return fit_name_bytes(stem, MAX_FILENAME_BYTES, extension)
