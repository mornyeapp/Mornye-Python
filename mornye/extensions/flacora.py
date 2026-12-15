"""Flacora extensions, run as Mornye download providers.

Flacora (https://github.com/spotbye/Flacora) extensions are command-line
programs, not code Mornye imports. A package (``.fext``, an AES-GCM
encrypted ZIP, or a plain ``.zip``/``.flacora``) holds an ``extension.json``
and one executable per platform. Flacora runs the executable with the
manifest's ``args`` (``{url}``, ``{output}``, ``{data}`` filled in, then
every option's args) and reads ``@flacora {"event": ...}`` lines from its
stdout and stderr; exit code 0 means success.

Here an installed downloader becomes the service ``ext:flacora-<id>``. Its
input is a link on one of the hosts it declares, so the Spotify track is
resolved to that service first (``LinkResolver``), the program downloads
into a staging folder inside the output folder, and the saved file is moved
to the path Mornye would have chosen. Tagging is left to Mornye, as for
every other provider.

Only ``downloader`` extensions are used. Resolver, lyrics and metadata
extensions install and list, but nothing runs them yet.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import platform as _platform
import re
import shutil
import signal
import stat
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from mornye.core.base import BaseProvider
from mornye.core.models import DownloadResult, TrackMetadata
from mornye.core.paths import data_path

logger = logging.getLogger(__name__)

#: Service names use this prefix: ``ext:flacora-apollo``.
SERVICE_PREFIX = "flacora-"

MIN_PACKAGE_FORMAT = 3
EVENT_PREFIX = "@flacora "
PACKAGE_SUFFIXES = (".fext", ".flacora", ".zip")

# The package format, as Flacora's src/store.rs defines it. The key is public
# on purpose: it ships in Flacora's source "for offline installation".
_FEXT_HEADER = b"FEXT\x01"
_FEXT_KEY = b"Flacora extension package key v1"
_MAX_ENTRIES = 256
_MAX_BYTES = 256 * 1024 * 1024
_MAX_LINE = 4 * 1024 * 1024

_KINDS = ("downloader", "resolver", "lyrics", "metadata")
_DISALLOWED_ENV = {
    "PATH",
    "PATHEXT",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "LD_DYNAMIC_WEAK",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "DYLD_FRAMEWORK_PATH",
    "DYLD_FORCE_FLAT_NAMESPACE",
    "PYTHONSTARTUP",
    "PYTHONPATH",
    "NODE_OPTIONS",
    "JAVA_TOOL_OPTIONS",
    "BASH_ENV",
    "ENV",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
}
_ID_RE = re.compile(r"[a-z0-9_-]{1,48}")
_HOST_RE = re.compile(r"[A-Za-z0-9.-]+")
_AUDIO_SUFFIXES = {".flac", ".m4a", ".mp3", ".wav", ".aiff", ".opus", ".mp4"}

#: The resolver's platform keys (LinkResolver), most likely FLAC first.
_RESOLVER_ORDER = (
    "tidal",
    "qobuz",
    "amazonMusic",
    "deezer",
    "appleMusic",
    "spotify",
    "soundcloud",
    "youtubeMusic",
    "youtube",
)


class FlacoraError(Exception):
    """A package or manifest Mornye cannot use."""


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


@dataclass
class Choice:
    value: str
    label: str


@dataclass
class Option:
    key: str
    label: str
    choices: list[Choice]
    args: list[str]
    default: str | None = None

    def default_value(self) -> str:
        values = [c.value for c in self.choices]
        return self.default if self.default in values else values[0]


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    kind: str
    executable: dict[str, str]
    args: list[str]
    package_format: int = 0
    description: str = ""
    services: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    options: list[Option] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    requires: list[str] = field(default_factory=list)
    browser: bool = False
    catalog_only: bool = False

    @property
    def service_name(self) -> str:
        return f"ext:{SERVICE_PREFIX}{self.id}"

    @property
    def requires_update(self) -> bool:
        return self.package_format < MIN_PACKAGE_FORMAT


def _safe_relative(value: str) -> bool:
    if not value or value.startswith(("/", "\\")) or ":" in value or "\0" in value:
        return False
    parts = PurePosixPath(value.replace("\\", "/")).parts
    return bool(parts) and all(p not in ("", ".", "..") for p in parts)


def _valid_host(host: str) -> bool:
    return (
        bool(host)
        and host == host.strip()
        and "." in host
        and not host.startswith(".")
        and not host.endswith(".")
        and ".." not in host
        and bool(_HOST_RE.fullmatch(host))
    )


def parse_manifest(text: str) -> Manifest:
    """Read ``extension.json`` with the checks Flacora's parse_manifest makes."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise FlacoraError(f"Invalid extension.json: {exc}") from exc
    if not isinstance(raw, dict):
        raise FlacoraError("Invalid extension.json: not an object")

    def strings(key: str) -> list[str]:
        value = raw.get(key) or []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise FlacoraError(
                f"Invalid extension.json: {key} must be a list of strings"
            )
        return value

    for key in ("id", "name", "version"):
        if not isinstance(raw.get(key), str):
            raise FlacoraError(f"Invalid extension.json: missing {key}")
    ext_id = raw["id"]
    if not _ID_RE.fullmatch(ext_id):
        raise FlacoraError(f"Invalid extension id: {ext_id!r}")
    kind = raw.get("kind", "downloader")
    if kind not in _KINDS:
        raise FlacoraError(f"Invalid extension.json: unknown kind {kind!r}")
    executable = raw.get("executable")
    if not isinstance(executable, dict) or not all(
        isinstance(v, str) for v in executable.values()
    ):
        raise FlacoraError("Invalid extension.json: missing executable")
    if not all(_safe_relative(p) for p in executable.values()):
        raise FlacoraError("extension.json executable must stay inside the extension")

    hosts = strings("hosts")
    lookup = kind in ("lyrics", "metadata")
    if not lookup and not hosts:
        raise FlacoraError("extension.json lists no hosts")
    for host in hosts:
        if not _valid_host(host):
            raise FlacoraError(f"extension.json contains an invalid host: {host!r}")

    args = strings("args")
    catalog_only = bool(raw.get("catalog_only", False))
    needed = "{file}" if lookup else "{url}"
    if not catalog_only and not any(needed in a for a in args):
        raise FlacoraError(f"extension.json args never pass {needed}")

    env = raw.get("env") or {}
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise FlacoraError("Invalid extension.json: env must map strings")
    for key in env:
        upper = key.upper()
        if upper.startswith("FLACORA_") or upper in _DISALLOWED_ENV:
            raise FlacoraError(f"extension.json env cannot override {key}")

    options: list[Option] = []
    seen: set[str] = set()
    for item in raw.get("options") or []:
        if not isinstance(item, dict):
            raise FlacoraError("Invalid extension.json: options must be objects")
        key = str(item.get("key", "")).strip()
        if not key or key in seen:
            raise FlacoraError("extension.json options must have unique non-empty keys")
        seen.add(key)
        choices = [
            Choice(str(c["value"]), str(c.get("label", c["value"])))
            for c in item.get("choices") or []
            if isinstance(c, dict) and "value" in c
        ]
        if not choices:
            raise FlacoraError(f"extension.json option {key!r} has no choices")
        options.append(
            Option(
                key=key,
                label=str(item.get("label", key)),
                choices=choices,
                args=[str(a) for a in item.get("args") or []],
                default=item.get("default"),
            )
        )

    return Manifest(
        id=ext_id,
        name=raw["name"],
        version=raw["version"],
        kind=kind,
        executable=dict(executable),
        args=args,
        package_format=int(raw.get("package_format") or 0),
        description=str(raw.get("description") or ""),
        services=strings("services"),
        hosts=hosts,
        options=options,
        env=dict(env),
        requires=strings("requires"),
        browser=bool(raw.get("browser", False)),
        catalog_only=catalog_only,
    )


def platform_key() -> str:
    """The manifest's platform key for this machine, e.g. ``macos-arm64``."""
    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)
    if system.startswith("linux"):
        system = "linux"
    machine = _platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine, ""
    )
    if system not in ("macos", "windows", "linux") or not arch:
        return "unsupported"
    return f"{system}-{arch}"


def host_matches(hosts: list[str], host: str) -> bool:
    """True when ``host`` is one of ``hosts`` or a subdomain of one."""
    host = host.lower().rstrip(".")
    return bool(host) and any(
        host == h.lower() or host.endswith("." + h.lower()) for h in hosts
    )


def url_host(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        return ""
    return (parts.hostname or "").rstrip(".").lower()


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def extensions_dir() -> Path:
    return data_path("flacora", "extensions")


def extension_data_dir(ext_id: str) -> Path:
    return data_path("flacora", "data", ext_id)


@dataclass
class Installed:
    manifest: Manifest
    path: Path

    def executable(self) -> Path | None:
        relative = self.manifest.executable.get(platform_key())
        if not relative:
            return None
        candidate = self.path / relative
        return candidate if candidate.is_file() else None


def load_installed() -> list[Installed]:
    """Every installed extension with a readable manifest, sorted by name."""
    root = extensions_dir()
    found: list[Installed] = []
    if not root.is_dir():
        return found
    for entry in root.iterdir():
        manifest_file = entry / "extension.json"
        if (
            not entry.is_dir()
            or entry.name.startswith(".")
            or not manifest_file.is_file()
        ):
            continue
        try:
            manifest = parse_manifest(manifest_file.read_text(encoding="utf-8"))
        except (OSError, FlacoraError) as exc:
            logger.warning("[flacora] ignoring %s: %s", entry.name, exc)
            continue
        if manifest.id == entry.name:
            found.append(Installed(manifest, entry))
    return sorted(found, key=lambda i: i.manifest.name.lower())


def get_installed(ext_id: str) -> Installed | None:
    ext_id = ext_id.removeprefix("ext:").removeprefix(SERVICE_PREFIX)
    return next((i for i in load_installed() if i.manifest.id == ext_id), None)


def service_ext_id(service: str) -> str | None:
    """The Flacora id behind ``ext:flacora-<id>``, else None."""
    value = service.strip().removeprefix("ext:")
    if not value.startswith(SERVICE_PREFIX):
        return None
    return value[len(SERVICE_PREFIX) :] or None


def _decrypt(data: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if data[4:5] != _FEXT_HEADER[4:5]:
        raise FlacoraError("This package uses an unsupported format version")
    nonce, payload = data[5:17], data[17:]
    if len(nonce) != 12:
        raise FlacoraError("This package is damaged")
    try:
        return AESGCM(_FEXT_KEY).decrypt(nonce, payload, _FEXT_HEADER)
    except InvalidTag as exc:
        raise FlacoraError(
            "Could not decrypt this package. It may be damaged."
        ) from exc


def _unpack(archive: bytes, target: Path) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as exc:
        raise FlacoraError("This is not a Flacora extension package") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ENTRIES:
            raise FlacoraError("This package contains too many files")
        total = 0
        for info in infos:
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise FlacoraError("This package contains an unsupported symbolic link")
            name = info.filename.rstrip("/")
            if not name:
                continue
            if not _safe_relative(name):
                raise FlacoraError("This package contains an unsafe path")
            destination = target.joinpath(*PurePosixPath(name.replace("\\", "/")).parts)
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            remaining = _MAX_BYTES - total
            with zf.open(info) as src, open(destination, "xb") as out:
                written = 0
                while chunk := src.read(1 << 20):
                    written += len(chunk)
                    if written > remaining:
                        raise FlacoraError(
                            "This package exceeds the maximum allowed size"
                        )
                    out.write(chunk)
            total += written
            if mode and os.name != "nt":
                os.chmod(destination, (mode & 0o777) | 0o600)


def install_package(package: str | os.PathLike[str]) -> Installed:
    """Install (or replace) an extension from a ``.fext``/``.zip`` file."""
    source = Path(package).expanduser()
    data = source.read_bytes()
    if len(data) > _MAX_BYTES + 64:
        raise FlacoraError("This package exceeds the maximum allowed size")
    if data[:4] == b"FEXT":
        data = _decrypt(data)

    root = extensions_dir()
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    try:
        _unpack(data, staging)
        manifest_file = staging / "extension.json"
        if not manifest_file.is_file():
            raise FlacoraError("This package has no extension.json")
        manifest = parse_manifest(manifest_file.read_text(encoding="utf-8"))
        executable = manifest.executable.get(platform_key())
        if executable and (staging / executable).is_file() and os.name != "nt":
            exe = staging / executable
            exe.chmod(exe.stat().st_mode | 0o700)
        target = root / manifest.id
        backup = None
        if target.exists():
            backup = root / f".old-{manifest.id}"
            shutil.rmtree(backup, ignore_errors=True)
            target.rename(backup)
        staging.rename(target)
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        extension_data_dir(manifest.id).mkdir(parents=True, exist_ok=True)
        return Installed(manifest, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def remove(ext_id: str) -> bool:
    installed = get_installed(ext_id)
    if installed is None:
        return False
    shutil.rmtree(installed.path)
    return True


def status_problem(installed: Installed) -> str | None:
    """Why this extension cannot download here, or None when it can."""
    manifest = installed.manifest
    if manifest.kind != "downloader":
        return f"{manifest.kind} extensions are not used by Mornye yet"
    if manifest.requires_update:
        return "Install an updated extension package before using it."
    if manifest.browser and not os.environ.get("CLOAKBROWSER_EXECUTABLE"):
        return "needs Flacora's CloakBrowser (set CLOAKBROWSER_EXECUTABLE)"
    if installed.executable() is None:
        return f"no executable for {platform_key()}"
    missing = [p for p in manifest.requires if shutil.which(p) is None]
    if missing:
        return f"needs {', '.join(missing)} on PATH"
    return None


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


def option_picks_path() -> Path:
    return data_path("flacora", "options.json")


def _read_picks() -> dict[str, Any]:
    try:
        saved = json.loads(option_picks_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def load_option_picks(ext_id: str) -> dict[str, str]:
    """The choices saved for one extension (``--flacora-set``)."""
    picks = _read_picks().get(ext_id)
    return {str(k): str(v) for k, v in picks.items()} if isinstance(picks, dict) else {}


def save_option_pick(ext_id: str, key: str, value: str) -> None:
    installed = get_installed(ext_id)
    if installed is None:
        raise FlacoraError(f"Flacora extension {ext_id!r} is not installed")
    option = next((o for o in installed.manifest.options if o.key == key), None)
    if option is None:
        raise FlacoraError(f"{installed.manifest.name} has no option {key!r}")
    if value not in [c.value for c in option.choices]:
        values = ", ".join(c.value for c in option.choices)
        raise FlacoraError(f"{key} must be one of: {values}")
    saved = _read_picks()
    saved.setdefault(installed.manifest.id, {})[key] = value
    path = option_picks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def fill_in(template: str, values: dict[str, str], value: str | None = None) -> str:
    """Fill ``{url}`` etc. in one pass, so a URL holding ``{output}`` stays literal."""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "value" and value is not None:
            return value
        return values.get(key, match.group(0))

    return re.sub(r"\{([a-z]+)\}", replace, template)


def command_args(
    manifest: Manifest, values: dict[str, str], picks: dict[str, str] | None = None
) -> list[str]:
    """The manifest's args, then each option's args for its picked choice."""
    args = [fill_in(a, values) for a in manifest.args]
    for option in manifest.options:
        choice = (picks or {}).get(option.key) or option.default_value()
        if choice not in [c.value for c in option.choices]:
            choice = option.default_value()
        args.extend(fill_in(a, values, choice) for a in option.args)
    return args


def command_env(manifest: Manifest, values: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env.update({k: fill_in(v, values) for k, v in manifest.env.items()})
    env["FLACORA_EVENTS"] = "1"
    if manifest.browser and not any(
        k.upper() == "CLOAKBROWSER_HOME" for k in manifest.env
    ):
        env["CLOAKBROWSER_HOME"] = values.get("browser", "")
    if "ffmpeg" in manifest.requires:
        env["FLACORA_HOME"] = str(data_path("flacora"))
    return env


def parse_event(line: str) -> dict[str, Any] | None:
    if not line.startswith(EVENT_PREFIX):
        return None
    try:
        event = json.loads(line[len(EVENT_PREFIX) :])
    except ValueError:
        return None
    return (
        event
        if isinstance(event, dict) and isinstance(event.get("event"), str)
        else None
    )


def saved_line(line: str) -> str | None:
    """Fallback for extensions without events: ``Saved <path> (...)``."""
    if not line.startswith("Saved "):
        return None
    rest = line[len("Saved ") :].strip()
    if rest.endswith(")") and " (" in rest:
        rest = rest.rsplit(" (", 1)[0].strip()
    return rest or None


def _spotify_url(metadata: TrackMetadata) -> str:
    from .python_provider import _spotify_track_url

    return _spotify_track_url(metadata)


def _kill(proc: asyncio.subprocess.Process) -> None:
    """Stop the program and everything it started."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)


class FlacoraExtensionProvider(BaseProvider):
    """One installed Flacora downloader, as a Mornye provider."""

    def __init__(self, ext_id: str, *, timeout_s: int = 600, **kwargs: Any) -> None:
        installed = get_installed(ext_id)
        if installed is None:
            raise ValueError(f"Flacora extension '{ext_id}' is not installed")
        problem = status_problem(installed)
        if problem:
            raise ValueError(
                f"Flacora extension '{installed.manifest.name}': {problem}"
            )
        self.installed = installed
        self.manifest = installed.manifest
        self.name = self.manifest.service_name
        self.run_timeout_s = timeout_s
        super().__init__(timeout_s=30, **kwargs)
        self._stop_event: Any = None

    def set_stop_event(self, ev) -> None:
        self._stop_event = ev

    def set_stop_event_async(self, ev) -> None:
        self._stop_event = ev

    def _stop_requested(self) -> bool:
        ev = self._stop_event
        return bool(ev is not None and getattr(ev, "is_set", lambda: False)())

    async def _source_url(self, metadata: TrackMetadata) -> str:
        """A link to this track on a host the extension accepts, or ''."""
        spotify = _spotify_url(metadata)
        external = str(getattr(metadata, "external_url", "") or "")
        for url in (external, spotify):
            if url and host_matches(self.manifest.hosts, url_host(url)):
                return url
        if not spotify:
            return ""

        from mornye.core.link_resolver import LinkResolver

        links = await LinkResolver()._get_resolve_links_by_url_async(spotify)
        ordered = [links.get(k, "") for k in _RESOLVER_ORDER] + list(links.values())
        for url in ordered:
            if url and host_matches(self.manifest.hosts, url_host(url)):
                return url
        return ""

    async def download_track_async(
        self,
        metadata: TrackMetadata,
        output_dir: str,
        *,
        filename_format: Any = "{title} - {artist}",
        position: int = 1,
        include_track_num: bool = False,
        use_album_track_num: bool = False,
        first_artist_only: bool = False,
        **kwargs: Any,
    ) -> DownloadResult:
        final_path = self._build_output_path(
            metadata,
            output_dir,
            filename_format,
            position,
            include_track_num,
            use_album_track_num,
            first_artist_only,
        )
        if self._file_exists(final_path):
            return DownloadResult.skipped_result(self.name, str(final_path), "flac")
        if self._stop_requested():
            return DownloadResult.fail(self.name, "the run was cancelled")

        try:
            url = await self._source_url(metadata)
        except Exception as exc:  # resolver outage: let the next provider try
            return DownloadResult.fail(self.name, f"could not find a link: {exc}")
        if not url:
            where = ", ".join(self.manifest.services) or ", ".join(self.manifest.hosts)
            return DownloadResult.fail(self.name, f"Track not available on {where}")

        staging = Path(tempfile.mkdtemp(prefix=".flacora-", dir=final_path.parent))
        try:
            saved, error = await self._run(url, staging)
            if error:
                return DownloadResult.fail(self.name, error)
            audio = self._pick_audio(saved, staging)
            if audio is None:
                return DownloadResult.fail(
                    self.name, "the extension saved no audio file"
                )
            suffix = audio.suffix.lower()
            if suffix != ".flac":
                final_path = final_path.with_suffix(suffix)
            os.replace(audio, final_path)
            fmt = suffix.lstrip(".")
            return DownloadResult.ok(self.name, str(final_path), fmt, source=url)  # type: ignore[arg-type]
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _pick_audio(saved: list[str], staging: Path) -> Path | None:
        """The audio file the run produced: the last one it reported, else the largest."""
        root = staging.resolve()
        for raw in reversed(saved):
            path = Path(raw)
            if not path.is_absolute():
                path = staging / path
            path = path.resolve()
            if (
                path.is_file()
                and path.suffix.lower() in _AUDIO_SUFFIXES
                and path.is_relative_to(root)
            ):
                return path
        found = [
            p
            for p in staging.rglob("*")
            if p.is_file() and p.suffix.lower() in _AUDIO_SUFFIXES
        ]
        return max(found, key=lambda p: p.stat().st_size) if found else None

    async def _run(self, url: str, staging: Path) -> tuple[list[str], str | None]:
        """Run the extension; return the saved paths and an error, if any."""
        executable = self.installed.executable()
        if executable is None:
            return [], f"no executable for {platform_key()}"
        data_dir = extension_data_dir(self.manifest.id)
        data_dir.mkdir(parents=True, exist_ok=True)
        values = {
            "url": url,
            "output": str(staging),
            "data": str(data_dir),
            "browser": str(data_path("flacora", "browser")),
            "file": "",
        }
        args = command_args(self.manifest, values, load_option_picks(self.manifest.id))
        logger.info("[%s] %s %s", self.name, executable.name, url)

        spawn: dict[str, Any] = {}
        if os.name == "nt":
            spawn["creationflags"] = 0x08000000 | 0x00000200  # no window, own group
        else:
            spawn["start_new_session"] = True
        proc = await asyncio.create_subprocess_exec(
            str(executable),
            *args,
            cwd=str(data_dir),
            env=command_env(self.manifest, values),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_MAX_LINE,
            **spawn,
        )

        saved: list[str] = []
        errors: list[str] = []
        last_line = ""

        async def read(stream: asyncio.StreamReader | None) -> None:
            nonlocal last_line
            if stream is None:
                return
            while True:
                try:
                    raw = await stream.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    continue
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                event = parse_event(line)
                if event is not None:
                    self._on_event(event, saved, errors)
                    continue
                logger.debug("[%s] %s", self.name, line)
                if path := saved_line(line):
                    saved.append(path)
                elif line.startswith("Error: "):
                    errors.append(line[len("Error: ") :])
                else:
                    last_line = line

        async def watch_stop() -> None:
            while proc.returncode is None:
                if self._stop_requested():
                    _kill(proc)
                    return
                await asyncio.sleep(0.25)

        watcher = asyncio.create_task(watch_stop())
        try:
            await asyncio.wait_for(
                asyncio.gather(read(proc.stdout), read(proc.stderr), proc.wait()),
                timeout=self.run_timeout_s,
            )
        except TimeoutError:
            _kill(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
            return saved, f"the extension took longer than {self.run_timeout_s}s"
        except asyncio.CancelledError:
            _kill(proc)
            raise
        finally:
            watcher.cancel()

        if self._stop_requested():
            return saved, "the run was cancelled"
        if proc.returncode != 0:
            message = errors[-1] if errors else last_line or "no output"
            return saved, f"exit code {proc.returncode}: {message}"
        return saved, None

    def _on_event(
        self, event: dict[str, Any], saved: list[str], errors: list[str]
    ) -> None:
        kind = event.get("event")
        if kind == "saved" and str(event.get("path", "")).strip():
            saved.append(str(event["path"]).strip())
        elif kind == "error" and str(event.get("message", "")).strip():
            errors.append(str(event["message"]).strip())
        elif kind == "transfer" and self._progress_cb is not None:
            with contextlib.suppress(Exception):
                self._progress_cb(
                    int(event.get("bytes") or 0), int(event.get("total") or 0)
                )
        elif kind == "progress" and self._progress_cb is not None:
            with contextlib.suppress(Exception):
                value = max(0.0, min(1.0, float(event.get("value") or 0)))
                self._progress_cb(int(value * 1000), 1000)
        elif kind in ("stage", "quality") and event.get("text"):
            logger.info("[%s] %s", self.name, event["text"])
