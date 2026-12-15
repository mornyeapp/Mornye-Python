"""Fetch Apple Music animated album artwork and write Navidrome-compatible WebP."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_ARTWORK_API_URL = "https://artwork.m8tec.top"
ARTWORK_API_URL_ENV = "MORNYE_ANIMATED_ARTWORKS_API_URL"
ARTWORK_ENABLED_ENV = "MORNYE_ANIMATED_ARTWORKS_ENABLED"
MAX_ARTWORK_BYTES = 32 * 1024 * 1024
_MAX_ARTWORK_SECONDS = 20
_ARTWORK_FPS = 15
_ARTWORK_FILTER = (
    f"fps={_ARTWORK_FPS},scale=1000:-2:force_original_aspect_ratio=decrease"
)


def _read_head(path: Path, size: int) -> bytes:
    """The first ``size`` bytes of a file (run in a thread from async code)."""
    with path.open("rb") as handle:
        return handle.read(size)


class AnimatedArtworkError(Exception):
    """The artwork service or its media response could not be used."""


def animated_artworks_enabled_by_default() -> bool:
    """Whether animated artwork should be enabled in new configurations."""
    return os.getenv(ARTWORK_ENABLED_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def artwork_api_url() -> str:
    """Return the configured API root, defaulting to the public instance."""
    configured = os.getenv(ARTWORK_API_URL_ENV, "").strip()
    return (configured or DEFAULT_ARTWORK_API_URL).rstrip("/")


def _valid_api_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            # Self-hosted instances often listen on a custom port, e.g. a
            # Docker service such as http://artwork-api:8080 (issue #259).
            # Accessing .port also rejects malformed or out-of-range ports.
            and (parsed.port is None or parsed.port > 0)
        )
    except ValueError:
        return False


def _valid_stream_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https"
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and (host == "apple.com" or host.endswith(".apple.com"))
        )
    except ValueError:
        return False


async def fetch_animated_artwork_url(
    artist: str,
    album: str,
    *,
    api_url: str | None = None,
) -> str | None:
    """Look up an album's HLS stream in the animated-artwork API."""
    base_url = (api_url or artwork_api_url()).strip().rstrip("/")
    if not _valid_api_url(base_url):
        raise AnimatedArtworkError("animated artwork API URL must be HTTP(S)")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0)
        ) as client:
            response = await client.get(
                f"{base_url}/api/v1/artwork/search",
                params={"artist": artist, "album": album},
            )
    except httpx.HTTPError as exc:
        raise AnimatedArtworkError(f"artwork API request failed: {exc}") from exc

    if response.status_code in (204, 404):
        return None
    try:
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AnimatedArtworkError(f"invalid artwork API response: {exc}") from exc

    if not isinstance(payload, dict):
        raise AnimatedArtworkError("artwork API response must be a JSON object")
    stream_url = payload.get("url")
    if stream_url is None:
        return None
    if not isinstance(stream_url, str) or not _valid_stream_url(stream_url):
        raise AnimatedArtworkError("artwork API returned an unsupported stream URL")
    return stream_url


async def convert_stream_to_webp_async(
    stream_url: str,
    destination: Path,
) -> bool:
    """Convert a bounded HLS stream to animated WebP, without replacing files."""
    if not _valid_stream_url(stream_url):
        raise AnimatedArtworkError("refusing an unsupported artwork stream URL")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AnimatedArtworkError("ffmpeg is required to convert animated artwork")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".mornye-artwork-",
        suffix=".webp",
        dir=destination.parent,
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)

    try:
        source = [
            "-protocol_whitelist",
            "http,https,tcp,tls,crypto",
            "-rw_timeout",
            "15000000",
            "-i",
            stream_url,
            "-t",
            str(_MAX_ARTWORK_SECONDS),
            "-an",
            "-vf",
            _ARTWORK_FILTER,
        ]
        if _has_encoder(ffmpeg, "libwebp_anim"):
            await _run_ffmpeg(
                ffmpeg,
                [
                    "-loglevel",
                    "error",
                    *source,
                    "-c:v",
                    "libwebp_anim",
                    "-loop",
                    "0",
                    "-quality",
                    "50",
                    "-compression_level",
                    "4",
                    "-fs",
                    str(MAX_ARTWORK_BYTES),
                    "-f",
                    "webp",
                    str(temporary_path),
                ],
            )
        else:
            # Homebrew's ffmpeg (and others) is built without libwebp: ffmpeg
            # decodes, Pillow (a dependency already) writes the WebP.
            await _convert_with_pillow(ffmpeg, source, temporary_path)
        if (
            not temporary_path.is_file()
            or temporary_path.stat().st_size == 0
            or temporary_path.stat().st_size > MAX_ARTWORK_BYTES
        ):
            raise AnimatedArtworkError("ffmpeg produced an invalid or oversized WebP")
        header = await asyncio.to_thread(_read_head, temporary_path, 12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            raise AnimatedArtworkError("ffmpeg output was not a WebP image")

        if destination.exists():
            return False
        os.replace(temporary_path, destination)
        return True
    finally:
        with contextlib.suppress(OSError):
            temporary_path.unlink()


@functools.lru_cache(maxsize=8)
def _has_encoder(ffmpeg: str, name: str) -> bool:
    """Whether this ffmpeg build has the encoder `name`."""
    try:
        listed = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.split()[1:2] == [name] for line in listed.splitlines())


async def _run_ffmpeg(ffmpeg: str, args: list[str], *, timeout: float = 60) -> str:
    """Run ffmpeg; its stderr on success, AnimatedArtworkError otherwise."""
    try:
        process = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise AnimatedArtworkError(f"could not start ffmpeg: {exc}") from exc
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        process.kill()
        await process.communicate()
        raise
    except TimeoutError as exc:
        process.kill()
        await process.communicate()
        raise AnimatedArtworkError("ffmpeg timed out converting artwork") from exc
    detail = (stderr or b"").decode("utf-8", errors="replace").strip()
    if process.returncode != 0:
        errors = [line for line in detail.splitlines() if "rror" in line]
        detail = "\n".join(errors) or detail
        raise AnimatedArtworkError(
            "ffmpeg could not convert artwork"
            + (f": {detail[-500:]}" if detail else "")
        )
    return detail


#: "Stream #0:0: Video: rawvideo (RGB[24] / 0x18424752), rgb24, 1000x1000"
_RAW_SIZE = re.compile(r"Video: rawvideo\b.*?\b(\d{1,5})x(\d{1,5})\b")


async def _convert_with_pillow(ffmpeg: str, source: list[str], webp: Path) -> None:
    """ffmpeg decodes the stream to raw RGB frames, Pillow encodes the WebP.

    The frames go through a temporary file rather than memory: 300 frames of
    1000x1000 are 900 MB, and Pillow reads them back one at a time
    (_RawFrames). An APNG in between was tried: ffmpeg took minutes to
    compress the 1.3 GB it made.
    """
    with tempfile.TemporaryDirectory(prefix="mornye-artwork-") as folder:
        raw = Path(folder) / "frames.rgb"
        stderr = await _run_ffmpeg(
            ffmpeg,
            [
                "-loglevel",
                "info",
                *source,
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                str(raw),
            ],
        )
        output = stderr[stderr.find("Output #0") :]
        found = _RAW_SIZE.search(output)
        if not found:
            raise AnimatedArtworkError("ffmpeg did not say the artwork's frame size")
        size = (int(found.group(1)), int(found.group(2)))
        await asyncio.to_thread(_write_webp, raw, size, webp)


def _write_webp(raw: Path, size: tuple[int, int], webp: Path) -> None:
    from PIL import features

    if not features.check("webp"):
        raise AnimatedArtworkError(
            "neither ffmpeg nor Pillow can write WebP here; install an FFmpeg "
            "build with animated WebP support (--enable-libwebp)"
        )
    frames = _RawFrames(raw, size)
    try:
        if not frames.n_frames:
            raise AnimatedArtworkError("ffmpeg produced no artwork frames")
        frames.save(
            webp,
            format="WEBP",
            save_all=True,
            loop=0,
            duration=round(1000 / _ARTWORK_FPS),
            quality=50,
            method=4,
        )
    finally:
        frames.close_frames()


def _RawFrames(path: Path, size: tuple[int, int]) -> Any:  # noqa: N802
    """A RawFrames image (built on first use, so Pillow loads lazily)."""
    return _raw_frames_class()(path, size)


@functools.lru_cache(maxsize=1)
def _raw_frames_class() -> type:
    from PIL import Image

    class RawFrames(Image.Image):
        """The frames of a raw RGB file as one multi-frame image that reads
        a frame only when Pillow seeks to it."""

        def __init__(self, path: Path, size: tuple[int, int]) -> None:
            super().__init__()
            self._mode = "RGB"
            self._size = size
            self._frame_bytes = size[0] * size[1] * 3
            self._file = path.open("rb")
            self.n_frames = path.stat().st_size // self._frame_bytes
            self.is_animated = self.n_frames > 1
            self._index = -1
            if self.n_frames:
                self.seek(0)

        def seek(self, frame: int) -> None:
            if frame == self._index:
                return
            self._file.seek(frame * self._frame_bytes)
            data = self._file.read(self._frame_bytes)
            self.im = Image.frombytes("RGB", self._size, data).im
            self._index = frame

        def tell(self) -> int:
            return self._index

        def close_frames(self) -> None:
            self._file.close()

    return RawFrames


async def download_animated_artwork_async(
    artist: str,
    album: str,
    destination: Path,
    *,
    api_url: str | None = None,
) -> bool:
    """Fetch and convert an album artwork. Returns False when no art is found."""
    if not artist.strip() or not album.strip():
        return False
    stream_url = await fetch_animated_artwork_url(artist, album, api_url=api_url)
    if not stream_url:
        return False
    return await convert_stream_to_webp_async(stream_url, destination)
