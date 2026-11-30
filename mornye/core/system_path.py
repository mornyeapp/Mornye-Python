"""Complete ``PATH`` with the folders tools are usually installed in.

Mornye finds ffmpeg, node, fpcalc and the package managers it installs them
with through ``shutil.which``, so it sees exactly the ``PATH`` it was started
with. From a terminal that is the user's shell ``PATH``; the packaged app
gets less:

* **macOS** — an app opened from Finder or the Dock is started by launchd
  with ``/usr/bin:/bin:/usr/sbin:/sbin``. Homebrew (``/opt/homebrew/bin``,
  ``/usr/local/bin``) and MacPorts are not on it, nor is anything
  ``/etc/paths.d`` adds, so tools a terminal finds look missing.
* **Windows** — a program inherits the ``PATH`` Explorer had when the user
  logged in. A tool installed since (by winget, or by Mornye itself) is in
  the registry's ``PATH`` but not in the running process's until the next
  login.
* **Linux** — a launcher started from the desktop gets the session's
  ``PATH``, which often lacks per-user folders a shell profile adds, like
  ``~/.local/bin`` or Homebrew on Linux.

:func:`extend_path` appends the folders that exist and are missing. It only
appends, so whatever the user's own ``PATH`` finds first still wins.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)


def _norm(folder: str) -> str:
    return os.path.normcase(os.path.normpath(folder))


def _macos_folders(home: Path) -> list[str]:
    folders = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        "/opt/local/bin",
    ]
    # What path_helper adds for a login shell: /etc/paths, then each file in
    # /etc/paths.d, one folder per line.
    sources = [Path("/etc/paths")]
    try:
        sources += sorted(Path("/etc/paths.d").iterdir())
    except OSError:
        pass
    for source in sources:
        try:
            lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        folders += [line.strip() for line in lines if line.strip()]
    folders += [str(home / ".volta" / "bin"), str(home / ".local" / "bin")]
    return folders


def _linux_folders(home: Path) -> list[str]:
    return [
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/snap/bin",
        "/home/linuxbrew/.linuxbrew/bin",
        str(home / ".linuxbrew" / "bin"),
        str(home / ".local" / "bin"),
        str(home / ".volta" / "bin"),
        str(home / "bin"),
    ]


def _windows_registry_path() -> list[str]:
    """The machine and user ``PATH`` as saved now, not as at login."""
    # Also tells mypy, which checks on Linux in CI, that winreg's names below
    # exist only on Windows.
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    keys = (
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    )
    folders: list[str] = []
    for root, sub_key in keys:
        try:
            with winreg.OpenKey(root, sub_key) as key:
                value, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        if isinstance(value, str):
            folders += [
                os.path.expandvars(f) for f in value.split(os.pathsep) if f.strip()
            ]
    return folders


def _windows_folders(home: Path) -> list[str]:
    env = os.environ
    local = env.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
    program_files = env.get("ProgramFiles") or r"C:\Program Files"
    program_data = env.get("ProgramData") or r"C:\ProgramData"
    return [
        *_windows_registry_path(),
        str(Path(local) / "Microsoft" / "WinGet" / "Links"),
        str(Path(program_files) / "nodejs"),
        str(Path(program_data) / "chocolatey" / "bin"),
        str(home / "scoop" / "shims"),
        str(home / ".volta" / "bin"),
    ]


def extra_folders(platform: str | None = None, home: Path | None = None) -> list[str]:
    """Folders worth searching on ``platform`` (``sys.platform`` by default)."""
    platform = platform or sys.platform
    home = home or Path.home()
    if platform == "darwin":
        return _macos_folders(home)
    if platform.startswith("win"):
        return _windows_folders(home)
    if platform.startswith("linux"):
        return _linux_folders(home)
    return []


def merged_path(current: str, folders: Iterable[str]) -> str:
    """``current`` with each folder in ``folders`` that exists and is missing appended."""
    parts = [p for p in current.split(os.pathsep) if p]
    seen = {_norm(p) for p in parts}
    for folder in folders:
        key = _norm(folder)
        if key in seen or not os.path.isdir(folder):
            continue
        seen.add(key)
        parts.append(folder)
    return os.pathsep.join(parts)


def extend_path() -> list[str]:
    """Append the missing tool folders to ``os.environ["PATH"]``; return the ones added."""
    try:
        current = os.environ.get("PATH", "")
        new = merged_path(current, extra_folders())
    except Exception:  # never stop the app from starting over this
        logger.debug("[path] could not extend PATH", exc_info=True)
        return []
    if new == current:
        return []
    os.environ["PATH"] = new
    before = {_norm(p) for p in current.split(os.pathsep) if p}
    added = [p for p in new.split(os.pathsep) if _norm(p) not in before]
    logger.debug("[path] added to PATH: %s", added)
    return added
