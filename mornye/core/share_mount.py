"""share_mount.py — mount a network share for the user, so they need not.

A library path such as ``smb://nas/Music`` only opens once the OS has mounted
the share (core/network_paths.py). Before this module that meant Finder ▸
Connect to Server first, every time the Mac had been restarted. Now, when the
share is not mounted, Mornye mounts it itself:

* the credentials come from a saved SMB network destination for the same
  server and share (Settings ▸ Network destinations), whose password sits in
  the OS credential store; without one, macOS still tries the Keychain, where
  Finder keeps the password it was given the first time;
* on macOS through AppleScript's ``mount volume``, which mounts under
  /Volumes as Finder does, with no administrator rights;
* on Linux through ``gio mount`` (GVFS, the file managers' own mounts);
* Windows opens ``\\\\server\\share`` directly, so there is nothing to mount.

Passwords never appear on a command line (other processes can read those):
they go to the mount command on its standard input.

A share that could not be mounted is not tried again for a while, so a path
that is checked often (a settings field, the folder browser) does not run
the mount, or a password prompt, over and over.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: How long a share that would not mount is left alone.
RETRY_AFTER_S = 60.0
#: macOS may show its own sign-in sheet when the Keychain has no password;
#: the person gets this long to answer it.
MOUNT_TIMEOUT_S = 60

_failures: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


@dataclass(frozen=True)
class Credentials:
    username: str = ""
    password: str = ""
    domain: str = ""


def same_host(a: str, b: str) -> bool:
    """``nas`` and ``nas.local`` are the same server."""
    a, b = a.lower(), b.lower()
    return a == b or a.split(".")[0] == b.split(".")[0]


def saved_smb_profile(host: str, share: str):
    """The saved SMB destination for this server and share, or None."""
    try:
        from .network_destinations import DESTINATIONS, SMBProfile

        entries = DESTINATIONS.list()
    except Exception:
        return None
    for entry in entries:
        profile = DESTINATIONS.get(str(entry.get("id", "")))
        if (
            isinstance(profile, SMBProfile)
            and same_host(profile.host, host)
            and profile.share.lower() == share.lower()
        ):
            return profile
    return None


def credentials_for(host: str, share: str, *, owner: str = "") -> Credentials | None:
    """The saved destination's account for this share, or None.

    None also when the password is not available this session (a profile
    saved with "remember" off): the mount then falls back to the Keychain.
    """
    profile = saved_smb_profile(host, share)
    if profile is None:
        return None
    if not profile.username:
        return Credentials()
    try:
        from .network_destinations import DESTINATIONS

        password = DESTINATIONS.credentials(profile, owner=owner)
    except Exception:
        return None
    return Credentials(profile.username, password, profile.domain)


def _applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def macos_mount_script(host: str, share: str, creds: Credentials | None) -> str:
    """The AppleScript that mounts ``smb://host/share`` under /Volumes."""
    url = f"smb://{host}/{quote(share, safe='')}"
    script = f"mount volume {_applescript_string(url)}"
    if creds and creds.username:
        user = f"{creds.domain};{creds.username}" if creds.domain else creds.username
        script += f" as user name {_applescript_string(user)}"
        if creds.password:
            script += f" with password {_applescript_string(creds.password)}"
    return script + "\n"


def _mount_macos(host: str, share: str, creds: Credentials | None) -> str:
    result = subprocess.run(
        ["osascript", "-"],
        input=macos_mount_script(host, share, creds),
        capture_output=True,
        text=True,
        timeout=MOUNT_TIMEOUT_S,
        check=False,
    )
    return "" if result.returncode == 0 else (result.stderr or "failed").strip()


def _mount_linux(host: str, share: str, creds: Credentials | None) -> str:
    gio = shutil.which("gio")
    if gio is None:
        return "gio is not installed"
    # gio asks for user, domain and password in turn when the server wants
    # them; they are answered from stdin.
    answers = ""
    if creds and creds.username:
        answers = f"{creds.username}\n{creds.domain or 'WORKGROUP'}\n{creds.password}\n"
    result = subprocess.run(
        [gio, "mount", f"smb://{host}/{quote(share, safe='')}"],
        input=answers,
        capture_output=True,
        text=True,
        timeout=MOUNT_TIMEOUT_S,
        check=False,
    )
    return "" if result.returncode == 0 else (result.stderr or "failed").strip()


def auto_mount(
    host: str,
    share: str,
    *,
    platform: str | None = None,
    owner: str = "",
) -> bool:
    """Mount ``smb://host/share`` if this system can. True when it did.

    Never raises; a failure is logged once and then left alone for
    RETRY_AFTER_S.
    """
    platform = platform or sys.platform
    if platform != "darwin" and not platform.startswith("linux"):
        return False
    key = (host.lower(), share.lower())
    with _lock:
        failed_at = _failures.get(key)
        if failed_at is not None and time.monotonic() - failed_at < RETRY_AFTER_S:
            return False
    creds = credentials_for(host, share, owner=owner)
    if platform.startswith("linux") and creds is None:
        # No saved account and no Keychain to fall back on: gio would wait
        # on a prompt nobody sees.
        with _lock:
            _failures[key] = time.monotonic()
        return False
    try:
        if platform == "darwin":
            error = _mount_macos(host, share, creds)
        else:
            error = _mount_linux(host, share, creds)
    except (OSError, subprocess.SubprocessError) as exc:
        error = type(exc).__name__
    if error:
        logger.info("[share] could not mount %s on %s: %s", share, host, error[:200])
        with _lock:
            _failures[key] = time.monotonic()
        return False
    logger.info("[share] mounted %s on %s", share, host)
    with _lock:
        _failures.pop(key, None)
    return True


def forget_failures() -> None:
    """Lets the next path check try again at once (a destination was saved)."""
    with _lock:
        _failures.clear()
