#!/usr/bin/env python3
"""Show protocol drift since the Link parity plan's upstream baseline.

This compares the protocol and sync contract files in Mornye at the pinned
baseline and at the current ``main`` branch. It does not modify the checkout.
"""

from __future__ import annotations

import difflib
import sys
from urllib.error import URLError
from urllib.request import urlopen

BASELINE = "4907776908cbcc88063a94336c9ebc0bf5d05a0a"
REPOSITORY = "mornyeapp/Mornye"
FILES = (
    "lib/services/link/link_protocol.dart",
    "lib/services/link/sync/link_sync_protocol.dart",
    "lib/services/link/sync/link_sound_sync_protocol.dart",
)


def read(ref: str, path: str) -> str:
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{ref}/{path}"
    with urlopen(url, timeout=20) as response:
        return response.read().decode("utf-8")


def main() -> int:
    changed = False
    try:
        for path in FILES:
            old = read(BASELINE, path).splitlines(keepends=True)
            current = read("main", path).splitlines(keepends=True)
            if old == current:
                print(f"unchanged: {path}")
                continue
            changed = True
            print(f"upstream changed: {path}")
            sys.stdout.writelines(
                difflib.unified_diff(
                    old,
                    current,
                    fromfile=f"{BASELINE[:7]}/{path}",
                    tofile=f"main/{path}",
                )
            )
    except (OSError, UnicodeError, URLError) as exc:
        print(f"could not check upstream: {exc}", file=sys.stderr)
        return 2
    if not changed:
        print("No Link protocol drift since the baseline.")
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
