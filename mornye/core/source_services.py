"""Which download services a batch may use, given the link it came from.

A song found through the YouTube Music search opens as a
`music.youtube.com` link, and the user means *that* recording: the
download goes through YouTube only. The services enabled in Settings, the
preferred one and the fallback chain would otherwise send it to Tidal,
Qobuz or Amazon, matched by title, and fetch a different master — or a
different song. Every other link keeps the services it was given.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from .url_utils import url_host_matches

YOUTUBE_SERVICE = "youtube"
YOUTUBE_HOSTS = ("youtube.com", "youtu.be")

YOUTUBE_NOT_INSTALLED = (
    "This song comes from YouTube and downloads only through YouTube, "
    "but the YouTube Music extension is not installed. Install it from "
    "Settings → Extensions."
)


def is_youtube_link(url: str | None) -> bool:
    return url_host_matches((url or "").strip(), *YOUTUBE_HOSTS)


def _installed_services() -> Iterable[str]:
    from ..extensions.catalog import installed_download_services

    return (str(row.get("id") or "") for row in installed_download_services())


def services_for_source(
    source_url: str | None,
    installed: Callable[[], Iterable[str]] | None = None,
) -> list[str] | None:
    """The services a batch from `source_url` must use, or None when the
    link imposes nothing and the configured ones apply.

    Raises ValueError when the link is YouTube's and no YouTube extension
    is installed: falling back to the other services is what this rules
    out, so the batch stops with a message saying what to install.
    """
    if not is_youtube_link(source_url):
        return None
    if YOUTUBE_SERVICE not in set((installed or _installed_services)()):
        raise ValueError(YOUTUBE_NOT_INSTALLED)
    return [YOUTUBE_SERVICE]
