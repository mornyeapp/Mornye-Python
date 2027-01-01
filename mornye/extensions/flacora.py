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

The other kinds:

- ``resolver``: given the Spotify link, prints a ``links`` event. Asked when
  Mornye's own resolver has no link for a downloader's hosts.
- ``lyrics``: a lyrics provider, ``flacora:<id>``, ranked in Mornye's own
  lyrics provider list (``fetch_lyrics``): it runs on a tagged copy of the
  FLAC and the ``.lrc`` it writes is the answer.
- ``metadata``: a metadata provider, ``flacora:<id>``, in Mornye's
  enrichment list; when picked there it runs on the finished FLAC after
  Mornye has tagged it (``run_metadata``). One that lists hosts (a service's
  tag writer) only runs on tracks from them.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import io
import json
import logging
import os
import platform as _platform
import re
import shutil
import signal
import socket
import stat
import sys
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from mornye.core.base import BaseProvider
from mornye.core.errors import error_kind_of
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


#: Flacora's audio_quality values.
_AUDIO_QUALITIES = ("cd", "hires", "best")


@dataclass
class Choice:
    value: str
    label: str
    #: "cd", "hires" or "best" when this choice picks a download quality.
    audio_quality: str | None = None
    #: The extension may then deliver less than ``audio_quality``.
    allow_lower_quality: bool = False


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

    @property
    def is_quality(self) -> bool:
        """A quality option follows Mornye's own download quality setting,
        so it is never offered as a choice of its own."""
        return any(c.audio_quality for c in self.choices)

    def choice_for(self, tier: str, allow_fallback: bool) -> str | None:
        """The choice for one of Mornye's canonical quality tiers.

        Hi-Res (and Atmos, which no Flacora extension has) asks for
        ``hires``, anything else for ``cd``; ``best`` stands in for either
        when the extension has no exact match. Among equal ones, the choice
        whose ``allow_lower_quality`` matches ``allow_fallback`` wins, so a
        strict request is not quietly served below the tier asked for.
        """
        wanted = (
            ("hires", "best")
            if tier in ("HI_RES_LOSSLESS", "HI_RES", "DOLBY_ATMOS")
            else ("cd", "best")
        )
        for quality in wanted:
            matches = [c for c in self.choices if c.audio_quality == quality]
            if matches:
                matches.sort(key=lambda c: c.allow_lower_quality != allow_fallback)
                return matches[0].value
        return None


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
    catalog: bool = False
    writes_tags: bool = False
    #: Status check: arguments that make it print a ``services`` event,
    #: else an HTTPS endpoint (``status_url``, or the ``description``
    #: domain of older manifests) with an optional JSON ``status_response``.
    status: list[str] = field(default_factory=list)
    status_url: str = ""
    status_response: dict[str, Any] | None = None

    @property
    def is_lookup(self) -> bool:
        """Lyrics and metadata extensions work on a FLAC file (``{file}``)."""
        return self.kind in ("lyrics", "metadata")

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
    catalog = bool(raw.get("catalog", False))
    writes_tags = bool(raw.get("writes_tags", False))
    if catalog and (kind != "metadata" or not hosts):
        raise FlacoraError("Catalog extensions must be metadata providers with hosts")
    if catalog_only and (not catalog or writes_tags):
        raise FlacoraError(
            "Catalog-only extensions must provide a catalog without a tag writer"
        )
    if writes_tags and kind != "metadata":
        raise FlacoraError("Tag writers must be metadata providers")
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
            Choice(
                str(c["value"]),
                str(c.get("label", c["value"])),
                audio_quality=(
                    c.get("audio_quality")
                    if c.get("audio_quality") in _AUDIO_QUALITIES
                    else None
                ),
                allow_lower_quality=bool(c.get("allow_lower_quality", False)),
            )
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
        catalog=catalog,
        writes_tags=writes_tags,
        status=strings("status"),
        status_url=_https(raw.get("status_url")),
        status_response=(
            dict(raw["status_response"])
            if isinstance(raw.get("status_response"), dict)
            else None
        ),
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


def read_package_manifest(package: str | os.PathLike[str]) -> Manifest:
    """The manifest of a ``.fext``/``.zip`` package, read without
    installing or unpacking anything."""
    source = Path(package).expanduser()
    if source.stat().st_size > _MAX_BYTES + 64:
        raise FlacoraError("This package exceeds the maximum allowed size")
    data = source.read_bytes()
    if data[:4] == b"FEXT":
        data = _decrypt(data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            info = zf.getinfo("extension.json")
            if info.file_size > 1024 * 1024:
                raise FlacoraError("This package's extension.json is too large")
            text = zf.read(info).decode("utf-8")
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as exc:
        raise FlacoraError("This is not a Flacora extension package") from exc
    return parse_manifest(text)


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
        _start_cloakbrowser_install()
        return Installed(manifest, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _start_cloakbrowser_install() -> None:
    """Once any Flacora extension is installed, CloakBrowser is installed
    too, in the background (``MORNYE_CLOAKBROWSER_AUTO_INSTALL=0`` skips it):
    browser extensions need it, and it is a large download better done
    before the first track than during it."""
    if os.environ.get("MORNYE_CLOAKBROWSER_AUTO_INSTALL", "").strip() == "0":
        return
    from . import cloakbrowser

    cloakbrowser.install_in_background()


def _cloakbrowser_home() -> Path:
    from . import cloakbrowser

    return cloakbrowser.home()


def _cloakbrowser_problem() -> str | None:
    from . import cloakbrowser

    current = cloakbrowser.status()
    if current["state"] == "failed":
        return f"CloakBrowser could not be installed: {current['error']}"
    if current["state"] == "unsupported":
        return current["error"]
    return None


def status_problem(installed: Installed) -> str | None:
    """Why this extension cannot run here, or None when it can."""
    manifest = installed.manifest
    if manifest.requires_update:
        return "Install an updated extension package before using it."
    if manifest.catalog_only:
        return "catalog-only extensions are not used by Mornye"
    if manifest.browser and (problem := _cloakbrowser_problem()):
        return problem
    if installed.executable() is None:
        return f"no executable for {platform_key()}"
    missing = [p for p in manifest.requires if shutil.which(p) is None]
    if missing:
        return f"needs {', '.join(missing)} on PATH"
    return None


def usage(installed: Installed) -> str:
    """How Mornye uses this extension, in a few words."""
    manifest = installed.manifest
    if manifest.kind == "downloader":
        from .catalog import service_label

        services = sorted(manifest_services(manifest))
        if not services:
            return f"download service {manifest.service_name}"
        return "a source of " + ", ".join(service_label(s) for s in services)
    if manifest.kind == "resolver":
        return "finds links for the Flacora downloaders"
    what = "lyrics" if manifest.kind == "lyrics" else "metadata"
    return f"a {what} provider: switch it on in Settings → Files"


# ---------------------------------------------------------------------------
# Settings: option picks; lookups picked in Mornye's provider lists
# ---------------------------------------------------------------------------


def option_picks_path() -> Path:
    return data_path("flacora", "options.json")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_option_picks(ext_id: str) -> dict[str, str]:
    """The choices saved for one extension (``--flacora-set``)."""
    picks = _read_json(option_picks_path()).get(ext_id)
    return {str(k): str(v) for k, v in picks.items()} if isinstance(picks, dict) else {}


def save_option_pick(ext_id: str, key: str, value: str) -> None:
    installed = get_installed(ext_id)
    if installed is None:
        raise FlacoraError(f"Flacora extension {ext_id!r} is not installed")
    option = next((o for o in installed.manifest.options if o.key == key), None)
    if option is None:
        raise FlacoraError(f"{installed.manifest.name} has no option {key!r}")
    if option.is_quality:
        raise FlacoraError(
            f"{option.label} follows Mornye's download quality setting; change it there"
        )
    if value not in [c.value for c in option.choices]:
        values = ", ".join(c.value for c in option.choices)
        raise FlacoraError(f"{key} must be one of: {values}")
    saved = _read_json(option_picks_path())
    saved.setdefault(installed.manifest.id, {})[key] = value
    _write_json(option_picks_path(), saved)


LOOKUP_PREFIX = "flacora:"


def lookup_providers(kind: str) -> list[dict[str, str]]:
    """The usable lyrics or metadata extensions, as entries of Mornye's
    provider lists: ``[{"id": "flacora:lrclib", "name", "label"}]``."""
    return [
        {
            "id": LOOKUP_PREFIX + i.manifest.id,
            "name": i.manifest.id,
            "label": i.manifest.name,
        }
        for i in sorted(usable(kind), key=lambda i: i.manifest.name.lower())
    ]


def lookup_ids(providers: list[str] | None) -> list[str]:
    """The Flacora extension ids among a provider list, in its order."""
    return [
        p[len(LOOKUP_PREFIX) :]
        for p in (providers or [])
        if isinstance(p, str) and p.startswith(LOOKUP_PREFIX)
    ]


def remove(ext_id: str) -> bool:
    installed = get_installed(ext_id)
    if installed is None:
        return False
    shutil.rmtree(installed.path)
    return True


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


def quality_picks(
    manifest: Manifest, quality: str | None, allow_fallback: bool = True
) -> dict[str, str]:
    """The quality options' choices for a canonical Mornye quality tier."""
    if not quality:
        return {}
    from mornye.core.quality import normalize_quality

    tier = normalize_quality(quality)
    picks: dict[str, str] = {}
    for option in manifest.options:
        if option.is_quality and (value := option.choice_for(tier, allow_fallback)):
            picks[option.key] = value
    return picks


def command_args(
    manifest: Manifest, values: dict[str, str], picks: dict[str, str] | None = None
) -> list[str]:
    """The manifest's args, then each option's args for its picked choice.

    A saved pick never sets a quality option: those come from ``picks``
    only when the caller derived them from Mornye's quality
    (``quality_picks``), else from the manifest's default.
    """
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
    if manifest.browser and not any(
        k.upper() == "CLOAKBROWSER_EXECUTABLE" for k in manifest.env
    ):
        from . import cloakbrowser

        if executable := cloakbrowser.installed_executable():
            env["CLOAKBROWSER_EXECUTABLE"] = executable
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


def _https(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    url = url.strip()
    parts = urlsplit(url)
    return (
        url if parts.scheme == "https" and parts.hostname and not parts.username else ""
    )


def _kill(proc: asyncio.subprocess.Process) -> None:
    """Stop the program and everything it started."""
    if proc.returncode is not None:
        return
    _kill_tree(proc.pid)


def _kill_tree(pid: int) -> None:
    """Kill a program and what it started: its process group (it runs in a
    session of its own), or on Windows its process tree, browser included."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if os.name == "nt":
            import subprocess

            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=0x08000000,  # no window
            )
        else:
            # The browser an extension opens may be in a group of its own
            # (CloakBrowser is): every group in the tree goes.
            groups = _tree_groups(pid, _process_table()) | {pid}
            for group in groups:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(group, signal.SIGKILL)


def _process_table() -> list[tuple[int, int, int, str]]:
    """(pid, ppid, pgid, command) of every process (POSIX).

    ``-A``, not ``-ax``: on Linux (procps) ``-a`` leaves out session leaders
    and processes with no terminal, which is exactly what an extension
    started in its own session is, so nothing it left was found there.
    ``-ww``: procps cuts every line at 80 columns when its output is not
    a terminal, which loses the paths the command is matched on."""
    import subprocess

    try:
        out = subprocess.run(
            ["ps", "-wwAo", "pid=,ppid=,pgid=,command="],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    table = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        table.append((pid, ppid, pgid, parts[3] if len(parts) > 3 else ""))
    return table


def _tree_groups(root: int, table: list[tuple[int, int, int, str]]) -> set[int]:
    """The process groups of ``root``'s descendants."""
    children: dict[int, list[tuple[int, int]]] = {}
    for pid, ppid, pgid, _command in table:
        children.setdefault(ppid, []).append((pid, pgid))
    groups: set[int] = set()
    todo, seen = [root], {root}
    while todo:
        for pid, pgid in children.get(todo.pop(), []):
            if pid not in seen:
                seen.add(pid)
                groups.add(pgid)
                todo.append(pid)
    groups.discard(os.getpgrp())
    return groups


def kill_orphaned_browsers() -> list[int]:
    """Kill browsers an extension left behind: no longer anyone's child
    (parent 1) and with their profile in Mornye's Flacora folder, so no
    running extension owns them and the Flacora app's own are not among
    them. Returns the process groups killed (POSIX; none on Windows)."""
    if os.name == "nt":
        return []
    ours = str(data_path("flacora", "data")) + os.sep
    groups = sorted(
        {
            pgid
            for pid, ppid, pgid, command in _process_table()
            if ppid == 1 and ours in command and pgid not in (0, 1, os.getpgrp())
        }
    )
    for group in groups:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(group, signal.SIGKILL)
    if groups:
        logger.info("[flacora] closed %d browser(s) left open", len(groups))
    return groups


def clear_foreign_browser_locks(data_dir: Path) -> None:
    """Remove the profile locks a browser left under another host name.

    Chromium's lock is a link to ``<host>-<pid>``. It replaces one of its own
    host when that process is gone, but refuses to start (exit status 21) on
    one of another host: what a recreated container finds in its data volume
    when the browser was killed. No such link on Windows.
    """
    host = socket.gethostname()
    for profile in data_dir.glob("cloakbrowser/*"):
        # Not in the pattern: Python 3.11's glob skips a link to nothing.
        lock = profile / "SingletonLock"
        with contextlib.suppress(OSError):
            owner = os.readlink(lock).rpartition("-")[0]
            if owner and owner != host:
                lock.unlink()
                logger.info("[flacora] removed a browser lock left by %s", owner)


# ---------------------------------------------------------------------------
# Nothing outlives Mornye
# ---------------------------------------------------------------------------
# An extension runs in a process group of its own, so a Ctrl+C in the
# terminal does not reach it or the browser it opened. What is running is
# killed when Mornye exits (atexit, SIGTERM, SIGHUP) and is written down, so
# what survived a Mornye that could not clean up (killed, crashed) is killed
# when Mornye starts again.

_running: dict[int, str] = {}
_running_lock = threading.Lock()


def _running_dir() -> Path:
    return data_path("flacora", "running")


def _running_path() -> Path:
    """This Mornye's record: one per process, so a second Mornye (the GUI
    and a command in a terminal) leaves the first one's extensions alone."""
    return _running_dir() / f"{os.getpid()}.json"


def _save_running() -> None:
    with contextlib.suppress(OSError):
        path = _running_path()
        if _running:
            path.parent.mkdir(parents=True, exist_ok=True)
            entries = [{"pid": pid, "exe": exe} for pid, exe in _running.items()]
            path.write_text(json.dumps(entries), encoding="utf-8")
        else:
            path.unlink(missing_ok=True)


def _track(pid: int, exe: str) -> None:
    with _running_lock:
        _running[pid] = exe
        _save_running()


def _untrack(pid: int) -> None:
    with _running_lock:
        if _running.pop(pid, None) is not None:
            _save_running()


def kill_running() -> None:
    """Kill every extension still running, with whatever it started."""
    with _running_lock:
        pids = list(_running)
        _running.clear()
        _save_running()
    for pid in pids:
        _kill_tree(pid)
    with contextlib.suppress(Exception):
        kill_orphaned_browsers()


def _command_of(pid: int) -> str:
    """The command line of a live process, "" when there is none."""
    import subprocess

    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=0x08000000,
            ).stdout
            return out.split('","')[0].strip('"') if f'"{pid}"' in out else ""
        return subprocess.run(
            ["ps", "-wwo", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _alive(pid: int) -> bool:
    if os.name == "nt":
        return bool(_command_of(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def kill_leftovers() -> list[int]:
    """Kill the extensions left running by a Mornye that is no longer
    running. Only a process still running the recorded extension program
    is touched: its pid may have been reused since. Returns the pids
    killed."""
    killed: list[int] = []
    try:
        records = list(_running_dir().glob("*.json"))
    except OSError:
        return killed
    for record in records:
        try:
            owner = int(record.stem)
        except ValueError:
            continue
        if owner == os.getpid() or _alive(owner):
            continue
        try:
            entries = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = []
        killed += _kill_recorded(entries)
        with contextlib.suppress(OSError):
            record.unlink()
    with contextlib.suppress(Exception):
        kill_orphaned_browsers()
    if killed:
        logger.info("[flacora] stopped %d extension(s) left running", len(killed))
    return killed


def _group_commands(pgid: int) -> list[str]:
    """The command lines of the processes in a process group (POSIX)."""
    import subprocess

    try:
        out = subprocess.run(
            ["ps", "-wwAo", "pgid=,command="],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    commands = []
    for line in out.splitlines():
        group, _, command = line.strip().partition(" ")
        if group == str(pgid):
            commands.append(command.strip())
    return commands


def _kill_recorded(entries: Any) -> list[int]:
    """Kill the recorded extensions that are still there, with what they
    started. An extension that died first can leave its browser behind in
    its group, so the group's members are what is checked: one running the
    extension program or with a path under Mornye's Flacora folder (the
    browser's profile) is ours; a pid reused by something else is not."""
    ours = str(data_path("flacora"))
    killed = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            pid, exe = int(entry["pid"]), str(entry["exe"])
        except (KeyError, TypeError, ValueError):
            continue
        if os.name == "nt":
            if _command_of(pid) == Path(exe).name:
                _kill_tree(pid)
                killed.append(pid)
            continue
        commands = _group_commands(pid)
        if any(c.startswith(exe) or ours in c for c in commands):
            _kill_tree(pid)
            killed.append(pid)
    return killed


def _on_exit_signal(signum: int, frame: Any) -> None:
    kill_running()
    # Then exit as the signal would have.
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def install_exit_handlers() -> None:
    """At start-up, from the main thread: kill what a previous run left,
    and have this one kill what it started when it exits. A signal that
    already has a handler (a web server's) keeps it: that one exits
    cleanly, and atexit covers it."""
    with contextlib.suppress(Exception):
        kill_leftovers()
    atexit.register(kill_running)
    if os.name == "nt" or threading.current_thread() is not threading.main_thread():
        return
    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            if signal.getsignal(signum) in (signal.SIG_DFL, None):
                signal.signal(signum, _on_exit_signal)


@dataclass
class RunResult:
    """What one run of an extension reported."""

    returncode: int | None = None
    saved: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)
    #: The services a status check reported working.
    services: list[str] | None = None
    last_line: str = ""
    error: str | None = None


async def run_extension(
    installed: Installed,
    *,
    url: str = "",
    file: str = "",
    output: str = "",
    timeout_s: float = 600,
    stop_requested: Any = None,
    on_event: Any = None,
    quality: str | None = None,
    allow_fallback: bool = True,
    status_check: bool = False,
) -> RunResult:
    """Run an extension once and collect what it printed.

    ``result.error`` is None only for exit code 0; otherwise it says why, in
    the extension's own words when it printed an ``error`` event or an
    ``Error:`` line.
    """
    manifest = installed.manifest
    result = RunResult()
    executable = installed.executable()
    if executable is None:
        result.error = f"no executable for {platform_key()}"
        return result
    if manifest.browser:
        from . import cloakbrowser

        # Still downloading after the install: wait for it, not the track.
        if await asyncio.to_thread(cloakbrowser.ensure, timeout_s) is None:
            result.error = (
                _cloakbrowser_problem() or "CloakBrowser is not installed yet"
            )
            return result
    data_dir = extension_data_dir(manifest.id)
    data_dir.mkdir(parents=True, exist_ok=True)
    # Not while it already runs: a computer that changed name meanwhile would
    # take the lock in use for a foreign one.
    if manifest.browser and str(executable) not in tuple(_running.values()):
        await asyncio.to_thread(clear_foreign_browser_locks, data_dir)
    values = {
        "url": url,
        "file": file,
        "output": output,
        "data": str(data_dir),
        "browser": str(_cloakbrowser_home()),
    }
    quality_keys = {o.key for o in manifest.options if o.is_quality}
    picks = {
        k: v for k, v in load_option_picks(manifest.id).items() if k not in quality_keys
    }
    picks.update(quality_picks(manifest, quality, allow_fallback))
    args = (
        [fill_in(a, values) for a in manifest.status]
        if status_check
        else command_args(manifest, values, picks)
    )
    # A status check (Settings -> System -> Check) runs one per extension:
    # not news for the terminal, only for the logs.
    (logger.debug if status_check else logger.info)(
        "[flacora:%s] %s %s", manifest.id, executable.name, url or file
    )

    spawn: dict[str, Any] = {}
    if os.name == "nt":
        spawn["creationflags"] = 0x08000000 | 0x00000200  # no window, own group
    else:
        spawn["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(
            str(executable),
            *args,
            cwd=str(data_dir),
            env=command_env(manifest, values),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_MAX_LINE,
            **spawn,
        )
    except OSError as exc:
        result.error = f"could not start {executable.name}: {exc}"
        return result
    _track(proc.pid, str(executable))
    try:
        return await _follow(
            proc, manifest, result, timeout_s, stop_requested, on_event
        )
    finally:
        if proc.returncode is None:
            _kill(proc)
        _untrack(proc.pid)
        if manifest.browser:
            # One that crashed (or was killed) leaves its browser running.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(kill_orphaned_browsers)


async def _follow(
    proc: asyncio.subprocess.Process,
    manifest: Manifest,
    result: RunResult,
    timeout_s: float,
    stop_requested: Any,
    on_event: Any,
) -> RunResult:
    """Read a running extension's output until it exits, is stopped or
    runs out of time."""

    def handle(event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "saved" and str(event.get("path", "")).strip():
            result.saved.append(str(event["path"]).strip())
        elif kind == "error" and str(event.get("message", "")).strip():
            result.errors.append(str(event["message"]).strip())
        elif kind == "links" and isinstance(event.get("links"), dict):
            for service, link in event["links"].items():
                if checked := _https(link):
                    result.links.setdefault(str(service), checked)
        elif kind == "services" and isinstance(event.get("services"), list):
            if result.services is None:
                result.services = [str(x) for x in event["services"]]
        elif kind in ("stage", "quality") and event.get("text"):
            logger.info("[flacora:%s] %s", manifest.id, event["text"])
        if on_event is not None:
            with contextlib.suppress(Exception):
                on_event(event)

    async def read(stream: asyncio.StreamReader | None) -> None:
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
                handle(event)
                continue
            logger.debug("[flacora:%s] %s", manifest.id, line)
            if path := saved_line(line):
                result.saved.append(path)
            elif line.startswith("Error: "):
                result.errors.append(line[len("Error: ") :])
            else:
                result.last_line = line

    def stopping() -> bool:
        return bool(stop_requested is not None and stop_requested())

    async def watch_stop() -> None:
        while proc.returncode is None:
            if stopping():
                _kill(proc)
                return
            await asyncio.sleep(0.25)

    watcher = asyncio.create_task(watch_stop())
    try:
        await asyncio.wait_for(
            asyncio.gather(read(proc.stdout), read(proc.stderr), proc.wait()),
            timeout=timeout_s,
        )
    except TimeoutError:
        _kill(proc)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        result.error = f"the extension took longer than {int(timeout_s)}s"
        return result
    except asyncio.CancelledError:
        _kill(proc)
        raise
    finally:
        watcher.cancel()

    result.returncode = proc.returncode
    if stopping():
        result.error = "the run was cancelled"
    elif proc.returncode != 0:
        message = (
            result.errors[-1] if result.errors else result.last_line or "no output"
        )
        result.error = f"exit code {proc.returncode}: {message}"
    return result


# ---------------------------------------------------------------------------
# Resolvers
# ---------------------------------------------------------------------------

_LINK_CACHE: dict[str, dict[str, str]] = {}
_LINK_CACHE_SIZE = 512


def manifest_services(manifest: Manifest) -> set[str]:
    """Mornye's ids for the services a manifest names ("Amazon Music" is
    ``amazon``, "Tidal" is ``tidal``)."""
    from .catalog import canonical_service_name

    ids = (
        canonical_service_name(s.strip().replace(" ", "-")) for s in manifest.services
    )
    return {i for i in ids if i}


def downloaders_by_service() -> dict[str, list[Installed]]:
    """The usable downloaders under each Mornye service id they serve."""
    services: dict[str, list[Installed]] = {}
    for installed in usable("downloader"):
        for service in sorted(manifest_services(installed.manifest)):
            services.setdefault(service, []).append(installed)
    return services


def usable(kind: str) -> list[Installed]:
    """Installed extensions of one kind that can run here."""
    return [
        i
        for i in load_installed()
        if i.manifest.kind == kind and status_problem(i) is None
    ]


async def resolver_links(source_url: str, *, timeout_s: float = 120) -> dict[str, str]:
    """Service → link, from every installed resolver that accepts ``source_url``.

    Answers are kept for the rest of the process, so the downloaders tried
    one after another for a track ask the resolvers once.
    """
    if source_url in _LINK_CACHE:
        return dict(_LINK_CACHE[source_url])
    host = url_host(source_url)
    links: dict[str, str] = {}
    for installed in usable("resolver"):
        if not host_matches(installed.manifest.hosts, host):
            continue
        with tempfile.TemporaryDirectory(prefix="flacora-resolve-") as tmp:
            result = await run_extension(
                installed, url=source_url, output=tmp, timeout_s=timeout_s
            )
        if result.error:
            logger.info("[flacora:%s] %s", installed.manifest.id, result.error)
        for service, link in result.links.items():
            links.setdefault(service, link)
    if len(_LINK_CACHE) >= _LINK_CACHE_SIZE:
        _LINK_CACHE.pop(next(iter(_LINK_CACHE)))
    _LINK_CACHE[source_url] = links
    return dict(links)


# ---------------------------------------------------------------------------
# Lookups (lyrics, metadata) on a finished FLAC
# ---------------------------------------------------------------------------


def _lookup(ext_id: str, kind: str) -> Installed | None:
    installed = get_installed(ext_id)
    if installed is None or installed.manifest.kind != kind:
        return None
    if status_problem(installed) is not None:
        return None
    return installed


def _write_lookup_tags(flac: Path, tags: dict[str, str]) -> None:
    """What a lyrics extension reads to search: title, artist, album, ISRC."""
    from mutagen.flac import FLAC

    audio = FLAC(flac)
    for key, value in tags.items():
        if value:
            audio[key] = [str(value)]
    audio.save()


async def fetch_lyrics(
    ext_id: str,
    flac: str | os.PathLike[str],
    tags: dict[str, str],
    *,
    timeout_s: float = 60,
) -> str:
    """Lyrics from one Flacora lyrics extension, ``""`` when it has none.

    It searches by the FLAC's own tags, and Mornye asks for lyrics before it
    tags the file, so it gets a copy tagged with ``tags``; the ``.lrc`` it
    writes (or the LYRICS tag it embeds) is the answer.
    """
    installed = _lookup(ext_id, "lyrics")
    source = Path(flac)
    if installed is None or source.suffix.lower() != ".flac" or not source.is_file():
        return ""
    with tempfile.TemporaryDirectory(prefix="flacora-lyrics-") as tmp:
        copy = Path(tmp) / "track.flac"
        try:
            await asyncio.to_thread(shutil.copyfile, source, copy)
            await asyncio.to_thread(_write_lookup_tags, copy, tags)
        except Exception as exc:
            logger.warning("[flacora:%s] could not prepare the file: %s", ext_id, exc)
            return ""
        result = await run_extension(
            installed, file=str(copy), output=tmp, timeout_s=timeout_s
        )
        if result.error:
            logger.info("[flacora:%s] no lyrics: %s", ext_id, result.error)
            return ""
        written = [Path(p) for p in result.saved] + sorted(Path(tmp).glob("*.lrc"))
        for path in written:
            try:
                inside = path.resolve().is_relative_to(Path(tmp).resolve())
                if (
                    inside
                    and path.suffix.lower() in (".lrc", ".txt")
                    and path.is_file()
                ):
                    text = path.read_text(encoding="utf-8", errors="replace").strip()
                    if text:
                        return text
            except OSError:
                continue
        try:
            from mutagen.flac import FLAC

            audio = FLAC(copy)
            for key in ("LYRICS", "UNSYNCEDLYRICS"):
                if values := audio.get(key):
                    return str(values[0]).strip()
        except Exception:
            pass
    return ""


async def run_metadata(
    ext_ids: list[str],
    flac: str | os.PathLike[str],
    source_url: str,
    *,
    timeout_s: float = 300,
) -> list[str]:
    """Run the picked metadata extensions, in order, on a tagged FLAC.

    As in Flacora, one whose manifest lists hosts (a tag writer for a
    service) only runs when the track came from one of them. Returns a line
    per extension saying what happened; a failure never fails the download.
    """
    path = Path(flac)
    if path.suffix.lower() != ".flac" or not path.is_file():
        return []
    report: list[str] = []
    host = url_host(source_url)
    for ext_id in dict.fromkeys(ext_ids):
        installed = _lookup(ext_id, "metadata")
        if installed is None:
            continue
        manifest = installed.manifest
        if manifest.hosts and not host_matches(manifest.hosts, host):
            continue
        result = await run_extension(
            installed,
            url=source_url,
            file=str(path),
            output=str(path.parent),
            timeout_s=timeout_s,
        )
        if result.error:
            line = f"{manifest.name}: {result.error}"
            logger.warning(
                "[flacora:%s] %s on %s", manifest.id, result.error, path.name
            )
        else:
            saved = _absorb_sidecars(path, [Path(s) for s in result.saved])
            names = ", ".join(saved) or "done"
            line = f"{manifest.name}: {names}"
            logger.info("[flacora:%s] %s", manifest.id, names)
        report.append(line)
    return report


#: What a metadata extension leaves beside the track that Mornye turns into
#: tags and then deletes: the suffix after the track's name, and the reader.
_SIDECAR = ".musicbrainz.json"


def _absorb_sidecars(flac: Path, saved: list[Path]) -> list[str]:
    """Fold the sidecar files a metadata extension wrote into the FLAC.

    Flacora's MusicBrainz extension does not tag the file: it saves
    musicbrainz.org's answer as "<track>.musicbrainz.json" beside it. Mornye
    reads it, writes the tags the file does not have yet, and deletes it, so
    the library holds only the music. Returns what is left to report: the
    other files, and the tags written.
    """
    sidecar = flac.with_name(flac.stem + _SIDECAR)
    left = [s.name for s in saved if s != sidecar and s.name != sidecar.name]
    if not sidecar.is_file():
        return left
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        added = _tag_missing(flac, musicbrainz_tags(data, flac))
        left.append(
            f"{len(added)} tag(s) from MusicBrainz" if added else "tags already there"
        )
    except (OSError, ValueError) as exc:
        logger.warning("[flacora] could not read %s: %s", sidecar.name, exc)
        left.append(sidecar.name)
        return left
    with contextlib.suppress(OSError):
        sidecar.unlink()
    return left


def musicbrainz_tags(data: Any, flac: Path | None = None) -> dict[str, list[str]]:
    """The Vorbis tags in a MusicBrainz recording answer (the sidecar's
    ``recording``), named as Picard names them. The release is the one whose
    title and track count match the FLAC's, else the first."""
    recording = (data or {}).get("recording") if isinstance(data, dict) else None
    if not isinstance(recording, dict) or not recording.get("id"):
        return {}

    def ids(credit: Any) -> list[str]:
        return [
            str(c["artist"]["id"])
            for c in credit or []
            if isinstance(c, dict)
            and isinstance(c.get("artist"), dict)
            and c["artist"].get("id")
        ]

    tags: dict[str, list[str]] = {"musicbrainz_trackid": [str(recording["id"])]}
    if artists := ids(recording.get("artist-credit")):
        tags["musicbrainz_artistid"] = artists
    if isrcs := [str(i) for i in recording.get("isrcs") or [] if i]:
        tags["isrc"] = isrcs
    if first := recording.get("first-release-date"):
        tags["originaldate"] = [str(first)]
        tags["originalyear"] = [str(first)[:4]]

    releases = [r for r in recording.get("releases") or [] if isinstance(r, dict)]
    album, total = "", ""
    if flac is not None:
        with contextlib.suppress(Exception):
            from mutagen.flac import FLAC

            audio = FLAC(flac)
            album = (audio.get("album") or [""])[0].casefold()
            total = (audio.get("tracktotal") or audio.get("totaltracks") or [""])[0]

    def fit(release: dict) -> tuple[bool, bool]:
        # Same album title first, then the same number of tracks: a standard
        # edition and its Deluxe share the title, not the count.
        return (
            bool(album) and str(release.get("title", "")).casefold() == album,
            bool(total) and str(release.get("track-count", "")) == str(total),
        )

    release = max(releases, key=fit, default=None)
    if release is None:
        return tags
    if release.get("id"):
        tags["musicbrainz_albumid"] = [str(release["id"])]
    if artists := ids(release.get("artist-credit")):
        tags["musicbrainz_albumartistid"] = artists
    group = release.get("release-group")
    if isinstance(group, dict):
        if group.get("id"):
            tags["musicbrainz_releasegroupid"] = [str(group["id"])]
        if group.get("primary-type"):
            tags["releasetype"] = [str(group["primary-type"])]
    if release.get("status"):
        tags["releasestatus"] = [str(release["status"])]
    if release.get("country"):
        tags["releasecountry"] = [str(release["country"])]
    for medium in release.get("media") or []:
        for track in (medium or {}).get("track") or []:
            if isinstance(track, dict) and track.get("id"):
                tags["musicbrainz_releasetrackid"] = [str(track["id"])]
                break
    return tags


def _tag_missing(flac: Path, tags: dict[str, list[str]]) -> list[str]:
    """Write the tags the FLAC does not have; the ones it has stay as they
    are (Mornye's own tagging came first). Returns the names written."""
    if not tags:
        return []
    from mutagen.flac import FLAC

    audio = FLAC(flac)
    added = [name for name, values in tags.items() if values and not audio.get(name)]
    for name in added:
        audio[name] = tags[name]
    if added:
        audio.save()
    return added


# ---------------------------------------------------------------------------
# Status checks (Settings -> Extensions -> check), as Flacora runs them
# ---------------------------------------------------------------------------

HEALTH_PREFIX = "flacora-"


def status_endpoint(manifest: Manifest) -> str:
    """The HTTPS endpoint to probe: ``status_url``, else (older manifests)
    the site named in ``description``."""
    if manifest.status_url:
        return manifest.status_url
    domain = manifest.description.strip().removeprefix("https://")
    if "." not in domain or any(c in domain for c in "/?#@:\\ "):
        return ""
    return _https(f"https://{domain}/")


def _endpoint_verdict(
    manifest: Manifest, status: int, body: Any
) -> tuple[bool | None, str]:
    """Flacora's reading of a status endpoint's answer: ok, or why not."""
    if not 200 <= status < 300:
        return False, f"HTTP {status}"
    check = manifest.status_response
    if not check:
        return True, f"HTTP {status}"
    if not isinstance(body, dict):
        return None, "the endpoint did not return the expected result"
    if check.get("type") == "nonempty_array":
        items = body.get(str(check.get("field") or ""))
        found = isinstance(items, list) and any(
            isinstance(i, dict) and isinstance(i.get("id"), str) and i["id"]
            for i in items
        )
        return (True, "OK") if found else (None, "the endpoint returned nothing")
    state = body.get("status")
    if state == "ok":
        return True, "OK"
    if state == "degraded":
        return True, "degraded"
    if state == "unhealthy":
        return False, "the endpoint reports a service outage"
    return None, "the endpoint did not return the expected result"


async def _probe_endpoint(manifest: Manifest, url: str) -> dict[str, Any]:
    import time

    import httpx

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            # As Flacora: JSON is asked for only by a list check; some
            # endpoints (Odesli's) refuse a plain GET that insists on it.
            wants_json = (manifest.status_response or {}).get(
                "type"
            ) == "nonempty_array"
            # httpx's own User-Agent is refused by some (song.link: 406),
            # and MusicBrainz wants one that says who is asking.
            from ..core.musicbrainz import _USER_AGENT

            headers = {"User-Agent": _USER_AGENT}
            if wants_json:
                headers["Accept"] = "application/json"
            response = await client.get(url, headers=headers)
            # A list check (an API, e.g. MusicBrainz) that is rate limiting
            # gets one retry after a short Retry-After, and then counts as
            # busy rather than down.
            if wants_json and response.status_code in (429, 503):
                delay = _retry_after_s(response.headers.get("Retry-After"))
                if delay is not None:
                    await asyncio.sleep(delay)
                    response = await client.get(url, headers=headers)
        if wants_json and response.status_code in (429, 503):
            ok, detail = None, f"busy or rate limiting (HTTP {response.status_code})"
            return _endpoint_check(url, ok, detail, started)
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        ok, detail = _endpoint_verdict(manifest, response.status_code, body)
    except httpx.TimeoutException:
        ok, detail = False, "the status endpoint timed out"
    except httpx.HTTPError:
        ok, detail = False, "could not reach the status endpoint"
    return _endpoint_check(url, ok, detail, started)


def _endpoint_check(
    url: str, ok: bool | None, detail: str, started: float
) -> dict[str, Any]:
    import time

    return {
        "id": "status",
        "label": "Status endpoint",
        "url": url,
        "ok": ok,
        "required": True,
        "latency": round((time.monotonic() - started) * 1000),
        "detail": detail,
    }


def _retry_after_s(value: str | None) -> float | None:
    """Seconds to wait before the one retry, as Flacora: Retry-After in
    seconds or as a date, 3 s without one, no retry past 8 s."""
    import email.utils
    import time

    delay = 3.0
    if value:
        value = value.strip()
        if value.isdigit():
            delay = float(value)
        else:
            try:
                at = email.utils.parsedate_to_datetime(value).timestamp()
            except (TypeError, ValueError):
                at = None
            if at is not None:
                delay = max(0.0, at - time.time())
    return max(delay, 1.0) if delay <= 8 else None


async def _status_command_checks(installed: Installed) -> list[dict[str, Any]]:
    """One check per service the manifest declares, from the ``services``
    event its status command prints (as Flacora's Extensions page)."""
    import time

    started = time.monotonic()
    # A browser extension's first check can include CloakBrowser's download.
    result = await run_extension(
        installed,
        timeout_s=300 if installed.manifest.browser else 65,
        status_check=True,
    )
    latency = round((time.monotonic() - started) * 1000)
    declared = installed.manifest.services or [installed.manifest.name]
    if result.services is None:
        detail = result.error or "it did not report its services"
        return [
            {
                "id": "status",
                "label": "Status",
                "url": "",
                "ok": False,
                "required": True,
                "latency": latency,
                "detail": detail,
            }
        ]
    working = {s.strip().lower() for s in result.services}
    return [
        {
            "id": service,
            "label": service,
            "url": "",
            "ok": service.strip().lower() in working,
            "required": False,
            "latency": latency,
            "detail": (
                "working" if service.strip().lower() in working else "not working"
            ),
        }
        for service in declared
    ]


def _health_row(installed: Installed) -> dict[str, Any]:
    m = installed.manifest
    return {
        "name": HEALTH_PREFIX + m.id,
        "display_name": f"{m.name} (Flacora)",
        "service": ", ".join(m.services) or m.kind,
        "kind": m.kind,
        # The providers it serves, as written in its manifest: the check
        # shows under each of them (group_by_provider).
        "services": list(m.services),
        "ok": None,
        "checks": [],
    }


def _provider_id(service: str) -> str:
    from .catalog import canonical_service_name

    return canonical_service_name(service.strip().replace(" ", "-")) or ""


def group_by_provider(
    own: list[dict[str, Any]], flacora_rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fold the Flacora checks into one row per provider.

    Each Flacora extension becomes a line, "<name> (Flacora)", under every
    provider it serves: the row of Mornye's own extension for it (Tidal,
    Qobuz…) or a new row (MusicBrainz). A status command reports per
    service, so each provider gets its own answer; a status endpoint
    speaks for all of them. Lyrics extensions are returned apart, as
    ``(rows, lyrics)``, for the Lyrics section's cards. A provider is
    online when any of its APIs works.
    """
    rows = [dict(r, checks=list(r.get("checks") or [])) for r in own]
    by_service: dict[str, dict[str, Any]] = {}
    for row in rows:
        by_service.setdefault(str(row.get("service") or ""), row)
    lyrics: dict[str, dict[str, Any]] = {}
    added: set[int] = set()

    for theirs in flacora_rows:
        name = theirs["display_name"]
        checks = theirs.get("checks") or []
        for service in theirs.get("services") or [theirs["display_name"]]:
            pid = _provider_id(service) or service
            own_check = next(
                (c for c in checks if c.get("id") == service),
                None,
            )
            for check in [own_check] if own_check else checks:
                line = dict(check)
                line.update(
                    id=theirs["name"],
                    label=name,
                    required=False,
                    source=theirs["name"],
                )
                if theirs.get("kind") == "lyrics":
                    target = lyrics.setdefault(
                        pid,
                        {
                            "name": pid,
                            "display_name": service,
                            "service": pid,
                            "ok": None,
                            "checks": [],
                        },
                    )
                elif (found := by_service.get(pid)) is not None:
                    target = found
                else:
                    target = {
                        "name": pid,
                        "display_name": service,
                        "service": pid,
                        "ok": None,
                        "checks": [],
                    }
                    by_service[pid] = target
                    rows.append(target)
                    added.add(id(target))
                target["checks"].append(line)

    added |= {id(row) for row in lyrics.values()}
    for row in [*rows, *lyrics.values()]:
        extra = [c for c in row["checks"] if c.get("source")]
        if not extra:
            continue
        theirs_ok = [c["ok"] for c in extra]
        own_ok = None if id(row) in added else row["ok"]
        if own_ok is True or True in theirs_ok:
            row["ok"] = True
        elif own_ok is False or (own_ok is None and False in theirs_ok):
            row["ok"] = False
        else:
            row["ok"] = None
    rows.sort(key=lambda r: str(r["display_name"]).lower())
    return rows, sorted(lyrics.values(), key=lambda r: r["display_name"].lower())


async def check_health(
    names: list[str] | None = None, *, probe: bool = True
) -> list[dict[str, Any]]:
    """Rows for Mornye's extension check, one per installed Flacora
    extension that has a status command or endpoint, named
    ``flacora-<id>``. Same shape as ``core.health_check``; with
    ``probe=False`` nothing runs and every ``ok`` is None."""
    targets: list[tuple[Installed, str]] = []
    for installed in load_installed():
        m = installed.manifest
        if names and HEALTH_PREFIX + m.id not in names:
            continue
        if m.catalog_only or m.requires_update:
            continue
        url = "" if m.status else status_endpoint(m)
        if not m.status and not url:
            continue
        targets.append((installed, url))

    async def one(installed: Installed, url: str) -> dict[str, Any]:
        row = _health_row(installed)
        m = installed.manifest
        if not probe:
            row["checks"] = [
                {
                    "id": "status",
                    "label": "Status" if m.status else "Status endpoint",
                    "url": url,
                    "ok": None,
                    "required": True,
                    "latency": -1,
                    "detail": "",
                }
            ]
            return row
        problem = status_problem(installed)
        if m.status and problem:
            checks = [
                {
                    "id": "status",
                    "label": "Status",
                    "url": "",
                    "ok": False,
                    "required": True,
                    "latency": -1,
                    "detail": problem,
                }
            ]
        elif m.status:
            checks = await _status_command_checks(installed)
        else:
            checks = [await _probe_endpoint(m, url)]
        row["checks"] = checks
        # Every required check passes; with none required (one per
        # service), at least one service works.
        required = [c for c in checks if c["required"]]
        if required:
            row["ok"] = all(c["ok"] for c in required)
        else:
            row["ok"] = any(c["ok"] for c in checks)
        return row

    rows = list(await asyncio.gather(*(one(i, u) for i, u in targets)))
    rows.sort(key=lambda row: row["display_name"].lower())
    return rows


def health_index() -> dict[str, dict[str, Any]]:
    """For the reliability list: ``{"ext:flacora-<id>": {version, ...}}``,
    keyed as the download path records a Flacora downloader's attempts."""
    return {
        i.manifest.service_name: {
            "version": i.manifest.version,
            "display_name": f"{i.manifest.name} (Flacora)",
            "installed": True,
        }
        for i in load_installed()
        if i.manifest.kind == "downloader"
    }


# ---------------------------------------------------------------------------
# Downloaders
# ---------------------------------------------------------------------------


def _spotify_url(metadata: TrackMetadata) -> str:
    from .python_provider import _spotify_track_url

    return _spotify_track_url(metadata)


def _pick_link(links: dict[str, str], hosts: list[str], service: str = "") -> str:
    """A link the extension accepts; with ``service``, one on that service
    first (Apollo serves Qobuz, Tidal and Deezer: under Tidal it gets the
    Tidal link)."""
    ordered = [links.get(k, "") for k in _RESOLVER_ORDER] + list(links.values())
    accepted = [u for u in ordered if u and host_matches(hosts, url_host(u))]
    if service:
        for url in accepted:
            if service in url_host(url).split("."):
                return url
    return accepted[0] if accepted else ""


class FlacoraExtensionProvider(BaseProvider):
    """One installed Flacora downloader, as a Mornye provider."""

    def __init__(
        self, ext_id: str, *, timeout_s: int = 600, service: str = "", **kwargs: Any
    ) -> None:
        installed = get_installed(ext_id)
        if installed is None:
            raise ValueError(f"Flacora extension '{ext_id}' is not installed")
        if installed.manifest.kind != "downloader":
            raise ValueError(
                f"Flacora extension '{installed.manifest.name}' is a "
                f"{installed.manifest.kind}, not a downloader"
            )
        problem = status_problem(installed)
        if problem:
            raise ValueError(
                f"Flacora extension '{installed.manifest.name}': {problem}"
            )
        self.installed = installed
        self.manifest = installed.manifest
        self.name = self.manifest.service_name
        self.run_timeout_s = timeout_s
        #: The Mornye service it downloads for ("tidal"), when it runs as
        #: one of that service's sources: links on it come first.
        self.service = service
        super().__init__(timeout_s=30, **kwargs)
        self._stop_event: Any = None
        #: The running download's staging folder and what is known of its
        #: size (see _on_event).
        self._staging: Path | None = None
        self._transfer: Any = None

    def set_stop_event(self, ev) -> None:
        self._stop_event = ev

    def set_stop_event_async(self, ev) -> None:
        self._stop_event = ev

    def _stop_requested(self) -> bool:
        ev = self._stop_event
        return bool(ev is not None and getattr(ev, "is_set", lambda: False)())

    async def _source_url(self, metadata: TrackMetadata) -> str:
        """A link to this track on a host the extension accepts, or ''.

        Mornye's own resolver first; when it has no link for these hosts,
        the installed Flacora resolvers.
        """
        spotify = _spotify_url(metadata)
        external = str(getattr(metadata, "external_url", "") or "")
        for url in (external, spotify):
            if (
                url
                and host_matches(self.manifest.hosts, url_host(url))
                and (
                    not self.service
                    or _pick_link({"u": url}, self.manifest.hosts, self.service)
                )
            ):
                return url
        source = spotify or external
        if not source:
            return ""

        if spotify:
            from mornye.core.link_resolver import LinkResolver

            try:
                links = await LinkResolver()._get_resolve_links_by_url_async(spotify)
            except Exception as exc:
                logger.info("[%s] link resolver unavailable: %s", self.name, exc)
                links = {}
            if url := _pick_link(links, self.manifest.hosts, self.service):
                return url
        return _pick_link(
            await resolver_links(source), self.manifest.hosts, self.service
        )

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
        allow_fallback: bool = True,
        quality: str | None = None,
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
            return DownloadResult.fail(
                self.name, f"could not find a link: {exc}", error_kind_of(exc)
            )
        if not url:
            where = ", ".join(self.manifest.services) or ", ".join(self.manifest.hosts)
            return DownloadResult.fail(self.name, f"Track not available on {where}")

        staging = Path(tempfile.mkdtemp(prefix=".flacora-", dir=final_path.parent))
        from .provider import _TransferProgress

        self._staging, self._transfer = staging, _TransferProgress()
        try:
            result = await run_extension(
                self.installed,
                url=url,
                output=str(staging),
                timeout_s=self.run_timeout_s,
                stop_requested=self._stop_requested,
                on_event=self._on_event,
                # Mornye's own Download quality setting, as the engine
                # passes it for this tier (see quality_picks).
                quality=quality,
                allow_fallback=allow_fallback,
            )
            if result.error:
                return DownloadResult.fail(self.name, result.error)
            audio = self._pick_audio(result.saved, staging)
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
            self._staging = self._transfer = None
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

    def _on_event(self, event: dict[str, Any]) -> None:
        if self._progress_cb is None:
            return
        kind = event.get("event")
        transfer = self._transfer
        if kind == "transfer":
            received = int(event.get("bytes") or 0)
            total = int(event.get("total") or 0)
            if transfer is not None:
                transfer.note(received, total, from_bridge=True)
            self._progress_cb(received, total)
        elif kind == "progress":
            # Real byte counts, when the extension sends them, win.
            if transfer is None or transfer.bridge_reporting:
                return
            # A bare fraction. It used to go to the bar as "bytes of 1000",
            # which drew "180/0.98k" at 18% and a speed in B/s. The bytes
            # are the file growing in the staging folder; the total is
            # estimated from them as for Mornye's own extensions.
            value = max(0.0, min(1.0, float(event.get("value") or 0)))
            received = self._staged_bytes()
            if not received:
                return
            transfer.note(received, None)
            self._progress_cb(received, transfer.estimate_total(value))

    def _staged_bytes(self) -> int:
        """The size of the largest file in the staging folder: the audio
        the extension is writing."""
        staging = self._staging
        if staging is None:
            return 0
        sizes = [0]
        with contextlib.suppress(OSError):
            for entry in staging.rglob("*"):
                with contextlib.suppress(OSError):
                    if entry.is_file():
                        sizes.append(entry.stat().st_size)
        return max(sizes)
