"""CloakBrowser, installed by Mornye for Flacora extensions.

Flacora's browser extensions drive CloakBrowser, a Chromium build with
fingerprint patches. Each one can download it itself into
``CLOAKBROWSER_HOME``; Mornye does it once, ahead of time: installing any
Flacora extension starts the download in the background
(:func:`install_in_background`), and a browser extension that runs before it
is done waits for it (:func:`ensure`).

The build is the one the extensions pin, from CloakBrowser's GitHub releases,
checked against the SHA-256 they carry: no licence key, nothing newer than
what they were made for. It goes where they look,
``<data>/flacora/cloakbrowser/chromium-<version>/``. A copy the Flacora app
already downloaded is used in place of a second one, and
``CLOAKBROWSER_EXECUTABLE`` names a CloakBrowser of one's own.
"""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mornye.core.paths import data_path

logger = logging.getLogger(__name__)

RELEASES = "https://github.com/CloakHQ/CloakBrowser/releases/download"


@dataclass(frozen=True)
class Build:
    version: str
    archive: str
    sha256: str
    executable: str


_MAC_EXE = "Chromium.app/Contents/MacOS/Chromium"
#: The builds Flacora's browser extensions pin (Apollo 1.0.10, Zeus 1.0.9, …).
BUILDS: dict[str, Build] = {
    "darwin-arm64": Build(
        "145.0.7632.109.2",
        "cloakbrowser-darwin-arm64.tar.gz",
        "505582aa1bd3971c577f70e0cbbe016431702bdb693529abfd943b5bd9120c1c",
        _MAC_EXE,
    ),
    "darwin-x64": Build(
        "145.0.7632.109.2",
        "cloakbrowser-darwin-x64.tar.gz",
        "a0a061b1945db55b3bbe95986a82b67803311c0fedabb3946e7ab0172273daac",
        _MAC_EXE,
    ),
    "linux-x64": Build(
        "145.0.7632.159.7",
        "cloakbrowser-linux-x64.tar.gz",
        "5279d23c7a28183259334af1f13545107a2aeb57179b80114a3958057648ec02",
        "chrome",
    ),
    "linux-arm64": Build(
        "145.0.7632.159.7",
        "cloakbrowser-linux-arm64.tar.gz",
        "1c34ab0adb15fd67c3e433cddc76079f8e4e186ab75bd3a12aaaa871869f3c77",
        "chrome",
    ),
    "windows-x64": Build(
        "145.0.7632.159.7",
        "cloakbrowser-windows-x64.zip",
        "a0d04635bb85b669299d1e8d7952c2157ab57ac442abe18b6db8dee8baaa1371",
        "chrome.exe",
    ),
}

_lock = threading.Lock()
_done = threading.Condition(_lock)
_state: dict[str, Any] = {"state": "missing", "path": "", "error": "", "progress": 0}
_running = False


def platform_tag() -> str:
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if sys.platform == "darwin":
        return f"darwin-{arch}"
    if sys.platform == "win32":
        return f"windows-{arch}"
    return f"linux-{arch}"


def build() -> Build | None:
    """The build for this machine, or None where CloakBrowser has none."""
    return BUILDS.get(platform_tag())


def home() -> Path:
    """Mornye's ``CLOAKBROWSER_HOME``, given to every browser extension."""
    return data_path("flacora", "cloakbrowser")


def _flacora_app_homes() -> list[Path]:
    """Where the Flacora app keeps its own CloakBrowser."""
    homes = []
    if own := os.environ.get("FLACORA_HOME"):
        homes.append(Path(own) / "cloakbrowser")
    if sys.platform == "darwin":
        homes.append(Path.home() / "Library/Application Support/Flacora/cloakbrowser")
    elif sys.platform == "win32":
        if appdata := os.environ.get("APPDATA"):
            homes.append(Path(appdata) / "Flacora" / "cloakbrowser")
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
        homes.append(Path(xdg) / "flacora" / "cloakbrowser")
    return homes


def _version_key(name: str) -> tuple[int, ...]:
    version = name.removeprefix("chromium-")
    return tuple(int(p) if p.isdigit() else 0 for p in version.split("."))


def _find_in(root: Path, executable: str) -> Path | None:
    """The newest finished ``chromium-<version>`` build under ``root``."""
    try:
        builds = [
            d
            for d in root.iterdir()
            if d.name.startswith("chromium-")
            and not d.name.endswith(".tmp")
            and (d / executable).is_file()
        ]
    except OSError:
        return None
    if not builds:
        return None
    return max(builds, key=lambda d: _version_key(d.name)) / executable


def installed_executable() -> str | None:
    """The CloakBrowser to use: ``CLOAKBROWSER_EXECUTABLE`` when set, else
    Mornye's own, else the Flacora app's; None when there is none."""
    own = os.environ.get("CLOAKBROWSER_EXECUTABLE", "").strip()
    if own:
        return own if Path(own).is_file() else None
    b = build()
    if b is None:
        return None
    for root in [home(), *_flacora_app_homes()]:
        found = _find_in(root, b.executable)
        if found is not None:
            return str(found)
    return None


def status() -> dict[str, Any]:
    """``state`` (installed, installing, failed, unsupported or missing),
    with the ``path``, the download ``progress`` (0-100) or the ``error``."""
    with _lock:
        current = dict(_state)
    if current["state"] != "installing":
        if path := installed_executable():
            return {"state": "installed", "path": path, "error": "", "progress": 100}
        if build() is None:
            return {
                "state": "unsupported",
                "path": "",
                "error": f"CloakBrowser has no build for {platform_tag()}",
                "progress": 0,
            }
        if current["state"] == "installed":
            current["state"] = "missing"
    return current


def _set(**values: Any) -> None:
    with _lock:
        _state.update({"path": "", "error": "", "progress": 0} | values)
        _done.notify_all()


def _progress(percent: int) -> None:
    with _lock:
        _state["progress"] = percent
        _done.notify_all()


def _fetch(url: str, dest: Path) -> str:
    """Download ``url`` to ``dest``; the SHA-256 of what arrived."""
    import httpx

    digest = hashlib.sha256()
    with (
        httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as response,
        dest.open("wb") as out,
    ):
        response.raise_for_status()
        total = int(response.headers.get("content-length") or 0)
        done = 0
        for chunk in response.iter_bytes(1 << 20):
            out.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if total:
                _progress(min(99, done * 100 // total))
    return digest.hexdigest()


def _extract(archive: Path, target: Path) -> None:
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            root = target.resolve()
            for name in z.namelist():
                if not (target / name).resolve().is_relative_to(root):
                    raise RuntimeError(f"unsafe path in the archive: {name}")
            z.extractall(target)
        return
    with tarfile.open(archive) as t:
        if hasattr(tarfile, "data_filter"):
            # "data" refuses absolute paths and links that leave the
            # folder, and keeps the app bundle's own relative symlinks.
            t.extractall(target, filter="data")
            return
        root = target.resolve()
        for member in t.getmembers():
            dest = (target / member.name).resolve()
            link_ok = not (member.issym() or member.islnk()) or (
                (dest.parent / member.linkname).resolve().is_relative_to(root)
            )
            if not dest.is_relative_to(root) or not link_ok:
                raise RuntimeError(f"unsafe path in the archive: {member.name}")
        t.extractall(target)


def _download(b: Build, root: Path | None = None) -> str:
    root = root or home()
    root.mkdir(parents=True, exist_ok=True)
    final = root / f"chromium-{b.version}"
    work = Path(
        tempfile.mkdtemp(
            prefix=f"chromium-{b.version}.mornye-", suffix=".tmp", dir=root
        )
    )
    try:
        archive = work / b.archive
        url = f"{RELEASES}/chromium-v{b.version}/{b.archive}"
        logger.info("Downloading CloakBrowser %s from %s", b.version, url)
        if _fetch(url, archive) != b.sha256:
            raise RuntimeError("the download does not match its SHA-256")
        unpacked = work / "build"
        _extract(archive, unpacked)
        exe = unpacked / b.executable
        if not exe.is_file():
            raise RuntimeError(f"the archive has no {b.executable}")
        if os.name != "nt":
            exe.chmod(exe.stat().st_mode | 0o755)
        if not (final / b.executable).is_file():
            shutil.rmtree(final, ignore_errors=True)
            unpacked.rename(final)
        return str(final / b.executable)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _install() -> None:
    global _running
    try:
        if path := installed_executable():
            _set(state="installed", path=path, progress=100)
            return
        if os.environ.get("CLOAKBROWSER_EXECUTABLE", "").strip():
            _set(state="failed", error="CLOAKBROWSER_EXECUTABLE names no file")
            return
        b = build()
        if b is None:
            _set(
                state="unsupported", error=f"no CloakBrowser build for {platform_tag()}"
            )
            return
        try:
            path = _download(b)
        except Exception as e:  # noqa: BLE001 - reported, never raised
            logger.warning("CloakBrowser could not be installed: %s", e)
            _set(state="failed", error=str(e))
            return
        logger.info("CloakBrowser installed: %s", path)
        _set(state="installed", path=path, progress=100)
    finally:
        with _lock:
            _running = False
            _done.notify_all()


def install_in_background() -> bool:
    """Start the install unless it is there or already under way.
    True when a new install was started."""
    global _running
    if installed_executable() or build() is None:
        return False
    with _lock:
        if _running:
            return False
        _running = True
        _state.update(state="installing", path="", error="", progress=0)
    threading.Thread(target=_install, name="cloakbrowser-install", daemon=True).start()
    return True


def wait(timeout_s: float) -> bool:
    """Wait up to ``timeout_s`` for news; False once no install runs."""
    with _lock:
        if not _running:
            return False
        _done.wait(timeout_s)
        return _running


def ensure(timeout_s: float = 900.0) -> str | None:
    """The executable, installing it first when needed and waiting up to
    ``timeout_s``. None when it is not there in time (see :func:`status`)."""
    if path := installed_executable():
        return path
    install_in_background()
    deadline = time.monotonic() + timeout_s
    while (remaining := deadline - time.monotonic()) > 0 and wait(remaining):
        pass
    return installed_executable()


__all__ = [
    "BUILDS",
    "build",
    "ensure",
    "home",
    "install_in_background",
    "installed_executable",
    "platform_tag",
    "status",
    "wait",
]


def _main(argv: list[str]) -> int:
    """``python -m mornye.extensions.cloakbrowser install DIR``: put the
    pinned build for this machine into DIR (as ``chromium-<version>``) and
    link ``DIR/chrome`` (``chrome.exe``, ``Chromium``…) to it. The Docker
    image does this at build time and points CLOAKBROWSER_EXECUTABLE at the
    link, so containers never download it."""
    if len(argv) != 2 or argv[0] != "install":
        print("usage: python -m mornye.extensions.cloakbrowser install DIR")
        return 2
    b = build()
    if b is None:
        print(f"no CloakBrowser build for {platform_tag()}")
        return 1
    root = Path(argv[1])
    exe = Path(_download(b, root))
    link = root / Path(b.executable).name
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(exe.relative_to(root))
    print(link)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(_main(sys.argv[1:]))
