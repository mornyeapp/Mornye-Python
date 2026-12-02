"""Updating Mornye from inside Mornye, the way it was installed.

The same program ships several ways, and each one updates differently:

* ``Mornye.app`` from the macOS .dmg: the new .dmg is downloaded, its app
  copied next to the installed one, and swapped in once this one has quit.
* the Windows installer: the new Setup.exe runs silently over the old copy
  (``/relaunch=1`` starts Mornye again when it is done, see mornye.iss).
* the AppImage and the single-file builds (``Mornye-macOS``,
  ``Mornye-Linux-*``, ``Mornye-Windows.exe``): the file itself is replaced.
* ``pip install mornye`` (``mornye --gui``), pipx and ``uv tool``: the
  package manager that installed it upgrades it.
* Flatpak, Docker and a source checkout are not Mornye's to change; the
  user gets the command that does it.

detect_install() only reads its arguments, so every case is testable from
any platform; the rest does the work.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

import httpx

RELEASES_API = "https://api.github.com/repos/mornyeapp/Mornye-Python/releases/latest"
RELEASES_PAGE = "https://github.com/mornyeapp/Mornye-Python/releases/latest"
PYPI_PROJECT = "mornye"
#: Watchtower's HTTP API inside the compose network (service `watchtower`),
#: and the image it is asked to update: only Mornye's, never the others.
WATCHTOWER_URL = "http://watchtower:8080"
WATCHTOWER_IMAGE = "ghcr.io/mornyeapp/mornye-python"

#: Progress callback: (stage, percent 0-100 or -1 when unknown, message).
Progress = Callable[[str, int, str], None]


@dataclass(frozen=True)
class InstallInfo:
    """How this copy of Mornye was installed, and so how it is updated."""

    mode: str
    label: str
    #: Release asset that replaces this copy ("" for package managers).
    asset: str = ""
    #: What gets replaced: the .app folder, the .exe, the AppImage file.
    target: str = ""
    #: Package-manager command that upgrades it.
    command: tuple[str, ...] = ()
    #: False: Mornye cannot do it itself; `hint` says what to run.
    auto: bool = True
    hint: str = ""


def _pure(path: str, platform_name: str) -> PurePath:
    return PureWindowsPath(path) if platform_name == "win32" else PurePosixPath(path)


def _linux_arch(machine: str) -> str:
    m = (machine or "").lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return ""


def detect_install(
    *,
    frozen: bool,
    platform_name: str,
    executable: str,
    env: Mapping[str, str],
    prefix: str,
    package_dir: str,
    machine: str = "",
    exists: Callable[[str], bool] = os.path.exists,
) -> InstallInfo:
    """Works out the install mode from the process's own facts."""
    if frozen:
        return _detect_frozen(platform_name, executable, env, machine, exists)

    # The image *is* the program: an upgrade made inside the container is
    # gone the next time it is recreated, so the host has to do it.
    # /run/.containerenv is Podman's marker.
    if (
        exists("/.dockerenv")
        or exists("/run/.containerenv")
        or env.get("MORNYE_DOCKER")
    ):
        # With Watchtower's HTTP API at hand the host side is one request
        # away: Mornye asks, Watchtower pulls the image and recreates this
        # container. Mornye never gets the Docker socket itself.
        if env.get("MORNYE_WATCHTOWER_TOKEN"):
            return InstallInfo(
                "docker-watchtower",
                "Docker (Watchtower)",
                target=env.get("MORNYE_WATCHTOWER_URL") or WATCHTOWER_URL,
            )
        return InstallInfo(
            "docker",
            "Docker",
            auto=False,
            hint="Mornye runs in a container, so it is updated from the host, "
            "in the folder of your docker-compose.yml: "
            "docker compose pull && docker compose up -d "
            "(with build: . instead of image:, git pull && docker compose up "
            "-d --build). With Watchtower's HTTP API this button can do it: "
            "set WATCHTOWER_TOKEN as in docker-compose.portainer.yml.",
        )
    checkout = PurePosixPath(package_dir.replace("\\", "/")).parent
    if exists(str(checkout / ".git")):
        return InstallInfo(
            "source",
            "source checkout",
            auto=False,
            hint=f"Update the checkout: git -C {checkout} pull, then pip install -e .",
        )
    norm_prefix = prefix.replace("\\", "/").lower()
    if "/pipx/venvs/" in norm_prefix:
        return InstallInfo("pipx", "pipx", command=("pipx", "upgrade", PYPI_PROJECT))
    if "/uv/tools/" in norm_prefix:
        return InstallInfo(
            "uv", "uv tool", command=("uv", "tool", "upgrade", PYPI_PROJECT)
        )
    return InstallInfo(
        "pip",
        "pip",
        command=(executable, "-m", "pip", "install", "--upgrade", PYPI_PROJECT),
    )


def _detect_frozen(
    platform_name: str,
    executable: str,
    env: Mapping[str, str],
    machine: str,
    exists: Callable[[str], bool],
) -> InstallInfo:
    exe = _pure(executable, platform_name)

    if env.get("FLATPAK_ID") or exists("/.flatpak-info"):
        return InstallInfo(
            "flatpak",
            "Flatpak",
            auto=False,
            hint="Download Mornye-Linux-x86_64.flatpak from the release and "
            "install it with: flatpak install --user Mornye-Linux-x86_64.flatpak",
        )

    appimage = env.get("APPIMAGE", "")
    if platform_name.startswith("linux") and appimage:
        if _linux_arch(machine) != "x86_64":
            return InstallInfo(
                "appimage",
                "AppImage",
                auto=False,
                hint="No AppImage is published for this processor; "
                "download the Linux build from the release page.",
            )
        return InstallInfo(
            "appimage",
            "AppImage",
            asset="Mornye-Linux-x86_64.AppImage",
            target=appimage,
        )

    if platform_name == "darwin":
        parts = exe.parts
        for i, part in enumerate(parts):
            if part.endswith(".app") and parts[i + 1 : i + 3] == ("Contents", "MacOS"):
                return InstallInfo(
                    "macos-app",
                    "macOS app",
                    asset="Mornye-macOS.dmg",
                    target=str(PurePosixPath(*parts[: i + 1])),
                )
        return InstallInfo(
            "binary", "macOS binary", asset="Mornye-macOS", target=executable
        )

    if platform_name == "win32":
        if exists(str(exe.parent / "unins000.exe")):
            return InstallInfo(
                "windows-installer",
                "Windows installer",
                asset="Mornye-Windows-Setup.exe",
                target=executable,
            )
        return InstallInfo(
            "windows-exe",
            "Windows executable",
            asset="Mornye-Windows.exe",
            target=executable,
        )

    arch = _linux_arch(machine)
    if not arch:
        return InstallInfo(
            "binary",
            "Linux binary",
            auto=False,
            hint="No build is published for this processor.",
        )
    return InstallInfo(
        "binary", "Linux binary", asset=f"Mornye-Linux-{arch}", target=executable
    )


def current_install() -> InstallInfo:
    """detect_install() for this very process."""
    return detect_install(
        frozen=bool(getattr(sys, "frozen", False)),
        platform_name=sys.platform,
        executable=sys.executable,
        env=os.environ,
        prefix=sys.prefix,
        package_dir=str(Path(__file__).resolve().parents[1]),
        machine=platform.machine(),
    )


# ---------------------------------------------------------------------------
# Release lookup
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    version: str
    assets: dict[str, dict]


def latest_release(timeout: float = 15.0) -> Release:
    resp = httpx.get(
        RELEASES_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Mornye-Updater",
        },
        timeout=timeout,
        follow_redirects=True,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    return Release(
        version=str(data.get("tag_name") or "").lstrip("v").strip(),
        assets={str(a["name"]): a for a in data.get("assets") or [] if a.get("name")},
    )


def is_newer(latest: str, current: str) -> bool:
    def parts(v: str) -> tuple:
        return tuple(
            (0, int(p), "") if p.isdigit() else (1, 0, p)
            for p in str(v or "").lstrip("v").replace("-", ".").split(".")
        )

    return bool(latest) and parts(latest) > parts(current)


def download(
    url: str, dest: Path, progress: Progress | None = None, digest: str = ""
) -> Path:
    """Streams `url` into `dest`, checking GitHub's sha256 digest when given."""
    sha = hashlib.sha256()
    with httpx.stream(
        "GET",
        url,
        headers={"User-Agent": "Mornye-Updater"},
        follow_redirects=True,
        timeout=httpx.Timeout(30.0, read=120.0),
    ) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0)
        done, last = 0, -2
        with open(dest, "wb") as fh:
            for chunk in resp.iter_bytes(1 << 16):
                fh.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                pct = int(done * 100 / total) if total else -1
                if progress and pct != last:
                    last = pct
                    progress("download", pct, f"Downloading… {done / 1_048_576:.1f} MB")
    algo, _, expected = digest.partition(":")
    if algo == "sha256" and expected and sha.hexdigest() != expected.lower():
        dest.unlink(missing_ok=True)
        raise RuntimeError("The downloaded file is damaged (checksum mismatch).")
    return dest


# ---------------------------------------------------------------------------
# Applying an update
# ---------------------------------------------------------------------------


@dataclass
class UpdateResult:
    ok: bool
    message: str
    #: The new version takes over once this process quits (a helper or the
    #: installer is waiting for it): the caller should quit now.
    quit_now: bool = False
    #: The new version is installed; restarting Mornye starts it.
    restart: bool = False
    #: The server is about to be replaced from outside (Watchtower): a web
    #: page should wait for it to come back and reload.
    reload_when_back: bool = False
    output: str = ""


def _watchtower_update(info: InstallInfo, progress: Progress | None) -> UpdateResult:
    """Asks Watchtower (WATCHTOWER_HTTP_API_UPDATE) to update this container.

    Watchtower answers only once it is done, and when there is a new image
    "done" includes stopping this very container: a request cut off or
    timed out is the update happening, not a failure.
    """
    token = os.environ.get("MORNYE_WATCHTOWER_TOKEN", "")
    url = info.target.rstrip("/") + "/v1/update"
    if progress:
        progress("install", -1, "Asking Watchtower for the new image…")
    try:
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params={"image": WATCHTOWER_IMAGE},
            timeout=httpx.Timeout(10.0, read=600.0),
        )
    except (httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ReadError):
        return UpdateResult(
            True,
            "Watchtower is replacing Mornye with the new image…",
            reload_when_back=True,
        )
    except httpx.ConnectError:
        return UpdateResult(
            False,
            f"Watchtower is not reachable at {info.target}. Is it running in "
            "the same compose project with WATCHTOWER_HTTP_API_UPDATE=true?",
        )
    if resp.status_code == 401:
        return UpdateResult(
            False,
            "Watchtower refused the token: MORNYE_WATCHTOWER_TOKEN must equal "
            "WATCHTOWER_HTTP_API_TOKEN.",
        )
    if resp.status_code >= 400:
        return UpdateResult(False, f"Watchtower answered HTTP {resp.status_code}.")
    # Answered while this container still runs: Watchtower found nothing
    # newer to pull (GHCR may not have the image of the new release yet).
    return UpdateResult(
        True,
        "Watchtower found no newer image yet; the container image of a new "
        "release is published a few minutes after it. Try again later.",
    )


def run_package_manager(
    info: InstallInfo, progress: Progress | None = None
) -> UpdateResult:
    if progress:
        progress("install", -1, f"Updating with {info.label}…")
    try:
        proc = subprocess.run(  # noqa: S603
            list(info.command),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except FileNotFoundError:
        return UpdateResult(False, f"{info.command[0]} was not found on this system.")
    except subprocess.TimeoutExpired:
        return UpdateResult(False, f"{info.label} did not finish within 10 minutes.")
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        lines = output.strip().splitlines()
        last = lines[-1] if lines else f"exit code {proc.returncode}"
        return UpdateResult(False, f"{info.label} failed: {last}", output=output)
    return UpdateResult(
        True,
        "Mornye was updated. Restart it to use the new version.",
        restart=True,
        output=output,
    )


def replace_file(new: Path, target: Path) -> None:
    """Puts `new` where `target` is, even while `target` is running."""
    if sys.platform == "win32":
        # A running .exe cannot be overwritten, but it can be renamed.
        old = target.with_name(target.name + ".old")
        old.unlink(missing_ok=True)
        os.replace(target, old)
        try:
            os.replace(new, target)
        except OSError:
            os.replace(old, target)
            raise
    else:
        new.chmod(0o755)
        os.replace(new, target)


def cleanup_leftovers(info: InstallInfo) -> None:
    """Deletes the .old copy a Windows update could not remove while running."""
    if info.target and sys.platform == "win32":
        target = Path(info.target)
        try:
            target.with_name(target.name + ".old").unlink(missing_ok=True)
        except OSError:
            pass


def spawn_detached(command: list[str]) -> None:
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED | NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(command, **kwargs)  # noqa: S603


def _fetch(
    info: InstallInfo, release: Release, into: Path, progress: Progress | None
) -> Path:
    asset = release.assets[info.asset]
    return download(
        str(asset["browser_download_url"]),
        into / info.asset,
        progress,
        str(asset.get("digest") or ""),
    )


def _install_file(
    info: InstallInfo, release: Release, progress: Progress | None, relaunch: bool
) -> UpdateResult:
    target = Path(info.target)
    if not os.access(target.parent, os.W_OK):
        return UpdateResult(False, f"No permission to replace {target}.")
    # Next to the target, so the final move is a rename on the same volume.
    stage = Path(tempfile.mkdtemp(prefix=".mornye-update-", dir=target.parent))
    try:
        new = _fetch(info, release, stage, progress)
        if progress:
            progress("install", -1, "Installing…")
        replace_file(new, target)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    if relaunch:
        spawn_detached([str(target), *sys.argv[1:]])
        return UpdateResult(
            True, f"Updated to {release.version}. Restarting…", quit_now=True
        )
    return UpdateResult(True, f"Updated to {release.version}.", restart=True)


#: Runs detached: waits for Mornye ($1 = pid) to quit, swaps the staged app
#: ($3) in for the installed one ($2), cleans the work folder ($4), reopens.
_MAC_SWAP = """#!/bin/sh
while kill -0 "$1" 2>/dev/null; do sleep 0.5; done
rm -rf "$2.previous"
if mv "$2" "$2.previous"; then
  if mv "$3" "$2"; then rm -rf "$2.previous"; else mv "$2.previous" "$2"; fi
fi
xattr -dr com.apple.quarantine "$2" 2>/dev/null
rm -rf "$4"
open "$2"
"""


def _install_macos_app(
    info: InstallInfo, release: Release, progress: Progress | None
) -> UpdateResult:
    app = Path(info.target)
    work = Path(tempfile.mkdtemp(prefix="mornye-update-"))
    dmg = _fetch(info, release, work, progress)
    if not os.access(app.parent, os.W_OK):
        # No write access to the Applications folder: the user drags it in.
        subprocess.run(["open", str(dmg)], check=False)
        return UpdateResult(
            True,
            "The new version is open in Finder: drag Mornye into Applications "
            "to replace this one.",
        )
    if progress:
        progress("install", -1, "Preparing the new version…")
    mount = work / "mnt"
    mount.mkdir()
    subprocess.run(
        [
            "hdiutil",
            "attach",
            "-nobrowse",
            "-readonly",
            "-noautoopen",
            "-mountpoint",
            str(mount),
            str(dmg),
        ],
        check=True,
        capture_output=True,
    )
    staged = app.with_name(app.name + ".new")
    try:
        new_app = next(mount.glob("*.app"), None)
        if new_app is None:
            raise RuntimeError("the .dmg holds no app")
        shutil.rmtree(staged, ignore_errors=True)
        subprocess.run(
            ["ditto", str(new_app), str(staged)], check=True, capture_output=True
        )
    finally:
        subprocess.run(
            ["hdiutil", "detach", str(mount), "-quiet"],
            check=False,
            capture_output=True,
        )
    script = work / "swap.sh"
    script.write_text(_MAC_SWAP)
    script.chmod(0o755)
    spawn_detached(
        ["/bin/sh", str(script), str(os.getpid()), str(app), str(staged), str(work)]
    )
    return UpdateResult(
        True, f"Updated to {release.version}. Restarting…", quit_now=True
    )


def _install_windows_setup(
    info: InstallInfo, release: Release, progress: Progress | None
) -> UpdateResult:
    work = Path(tempfile.mkdtemp(prefix="mornye-update-"))
    setup = _fetch(info, release, work, progress)
    if progress:
        progress("install", -1, "Starting the installer…")
    # CloseApplications (mornye.iss) waits for this process to be gone.
    spawn_detached(
        [
            str(setup),
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
            "/relaunch=1",
        ]
    )
    return UpdateResult(
        True,
        f"Installing {release.version}. Mornye restarts when it is done.",
        quit_now=True,
    )


def apply_update(
    info: InstallInfo,
    release: Release,
    progress: Progress | None = None,
    *,
    relaunch: bool = True,
) -> UpdateResult:
    """Updates this copy to `release`. Never raises: failures are results."""
    if not info.auto:
        return UpdateResult(False, info.hint)
    try:
        if info.mode == "docker-watchtower":
            return _watchtower_update(info, progress)
        if info.command:
            return run_package_manager(info, progress)
        if info.asset not in release.assets:
            return UpdateResult(
                False, f"The {release.version} release has no {info.asset}."
            )
        if info.mode == "macos-app":
            return _install_macos_app(info, release, progress)
        if info.mode == "windows-installer":
            return _install_windows_setup(info, release, progress)
        return _install_file(info, release, progress, relaunch)
    except Exception as exc:  # shown to the user, never a crash
        return UpdateResult(False, f"Update failed: {exc}")
