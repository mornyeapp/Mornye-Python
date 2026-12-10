"""Mornye Link configured from the environment, for a server with no screen.

A NAS or a container is set up with environment variables (docker-compose's
``environment:``/``env_file:``, systemd's ``EnvironmentFile=``, or ``.env``),
not with a click on the Link page:

* ``MORNYE_LINK=1`` starts Link with the process and leaves its switch on;
  ``0`` keeps it off at start-up whatever the page last saved. Unset, the
  page's switch decides, as before.
* ``MORNYE_LINK_NAME``: the name the phone lists (default: the host name).
* ``MORNYE_LINK_PORT``: the one port to listen on, so a container can
  publish it. Unset, the saved port, then 47710..47729, then any.
* ``MORNYE_LINK_BIND``: one address to listen on instead of every interface.
* ``MORNYE_LINK_ACCOUNT``: in ``--web-multiuser``, the account whose
  library and players the phones see (default: the first admin).
* ``MORNYE_LINK_PUBLIC_URL``: the public ``host[:port]`` or
  ``https://host[:port]`` that forwards TCP without terminating TLS.
* ``MORNYE_LINK_TRUSTED_PROXY``: comma-separated proxy IPs/CIDRs allowed to
  supply forwarding headers; ``MORNYE_LINK_PLAIN_HTTP=1`` permits HTTP only
  from those proxies.
* ``MORNYE_LINK_DOWNLOADS``: ``0`` refuses downloads started from paired
  phones, ``1`` accepts them, whatever the Link page saved. Unset, the page's
  switch decides (on by default).

A value that does not parse is ignored with a warning, as in env_settings.py.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class LinkEnv:
    #: None when MORNYE_LINK is unset: the saved switch decides.
    enabled: bool | None = None
    name: str = ""
    #: 0: the usual port policy (link_server.bind_listener).
    port: int = 0
    bind: str = ""
    account: str = ""
    public_url: str = ""
    trusted_proxy: tuple[str, ...] = ()
    plain_http: bool = False
    public_tls: bool = False
    #: None when MORNYE_LINK_DOWNLOADS is unset: the saved switch decides.
    downloads: bool | None = None


def link_env(environ: dict[str, str] | None = None) -> LinkEnv:
    source = os.environ if environ is None else environ

    def text(key: str) -> str:
        return (source.get(key) or "").strip()

    enabled: bool | None = None
    raw = text("MORNYE_LINK").lower()
    if raw in _TRUE:
        enabled = True
    elif raw in _FALSE:
        enabled = False
    elif raw:
        logger.warning("Ignoring MORNYE_LINK=%r: expected 1 or 0.", raw)

    port = 0
    raw = text("MORNYE_LINK_PORT")
    if raw:
        if raw.isdigit() and 1 <= int(raw) <= 65535:
            port = int(raw)
        else:
            logger.warning("Ignoring MORNYE_LINK_PORT=%r: expected 1-65535.", raw)

    bind = text("MORNYE_LINK_BIND")
    if bind:
        try:
            ipaddress.ip_address(bind)
        except ValueError:
            logger.warning("Ignoring MORNYE_LINK_BIND=%r: not an IP address.", bind)
            bind = ""

    public_url = text("MORNYE_LINK_PUBLIC_URL")
    raw_public_url = public_url
    if public_url:
        from urllib.parse import urlsplit

        candidate = public_url if "://" in public_url else f"https://{public_url}"
        try:
            parsed = urlsplit(candidate)
            hostname = parsed.hostname or ""
            try:
                ipaddress.ip_address(hostname)
                valid_hostname = True
            except ValueError:
                labels = hostname.rstrip(".").split(".")
                valid_hostname = (
                    bool(hostname)
                    and len(hostname) <= 254
                    and all(
                        len(label) <= 63
                        and re.fullmatch(
                            r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label
                        )
                        for label in labels
                    )
                )
            valid = (
                parsed.scheme == "https"
                and valid_hostname
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
                and "?" not in candidate
                and "#" not in candidate
                and not parsed.netloc.endswith(":")
                and (parsed.port is None or 1 <= parsed.port <= 65535)
            )
            if not valid:
                raise ValueError
            host = f"[{hostname}]" if ":" in hostname else hostname
            public_url = f"https://{host}" + (f":{parsed.port}" if parsed.port else "")
        except ValueError:
            logger.warning(
                "Ignoring MORNYE_LINK_PUBLIC_URL=%r: expected host[:port] or https://host[:port].",
                public_url,
            )
            public_url = ""

    trusted_proxy: list[str] = []
    raw = text("MORNYE_LINK_TRUSTED_PROXY")
    if raw:
        try:
            trusted_proxy = [
                str(ipaddress.ip_network(part.strip(), strict=False))
                for part in raw.split(",")
                if part.strip()
            ]
            if not trusted_proxy:
                raise ValueError
        except ValueError:
            logger.warning(
                "Ignoring MORNYE_LINK_TRUSTED_PROXY=%r: expected comma-separated IPs/CIDRs.",
                raw,
            )
            trusted_proxy = []

    plain_http = False
    raw = text("MORNYE_LINK_PLAIN_HTTP").lower()
    if raw in _TRUE:
        if trusted_proxy:
            plain_http = True
        else:
            logger.warning(
                "Ignoring MORNYE_LINK_PLAIN_HTTP: MORNYE_LINK_TRUSTED_PROXY is required."
            )
    elif raw and raw not in _FALSE:
        logger.warning("Ignoring MORNYE_LINK_PLAIN_HTTP=%r: expected 1 or 0.", raw)

    public_tls = False
    raw = text("MORNYE_LINK_PUBLIC_TLS").lower()
    if raw in _TRUE:
        if raw_public_url.startswith("https://") and public_url:
            public_tls = True
        else:
            logger.warning(
                "Ignoring MORNYE_LINK_PUBLIC_TLS: set MORNYE_LINK_PUBLIC_URL to an explicit https:// URL."
            )
    elif raw and raw not in _FALSE:
        logger.warning("Ignoring MORNYE_LINK_PUBLIC_TLS=%r: expected 1 or 0.", raw)

    downloads: bool | None = None
    raw = text("MORNYE_LINK_DOWNLOADS").lower()
    if raw in _TRUE:
        downloads = True
    elif raw in _FALSE:
        downloads = False
    elif raw:
        logger.warning("Ignoring MORNYE_LINK_DOWNLOADS=%r: expected 1 or 0.", raw)

    return LinkEnv(
        enabled=enabled,
        name=text("MORNYE_LINK_NAME")[:80],
        port=port,
        bind=bind,
        account=text("MORNYE_LINK_ACCOUNT"),
        public_url=public_url,
        trusted_proxy=tuple(trusted_proxy),
        plain_http=plain_http,
        public_tls=public_tls,
        downloads=downloads,
    )


__all__ = ["LinkEnv", "link_env"]
