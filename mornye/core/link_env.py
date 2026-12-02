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

A value that does not parse is ignored with a warning, as in env_settings.py.
"""

from __future__ import annotations

import ipaddress
import logging
import os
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
    if public_url:
        from urllib.parse import urlsplit

        candidate = public_url if "://" in public_url else f"https://{public_url}"
        try:
            parsed = urlsplit(candidate)
            valid = (
                parsed.scheme == "https"
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535)
            )
            if not valid:
                raise ValueError
            host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
            public_url = f"https://{host}" + (f":{parsed.port}" if parsed.port else "")
        except ValueError:
            logger.warning(
                "Ignoring MORNYE_LINK_PUBLIC_URL=%r: expected host[:port] or https://host[:port].",
                public_url,
            )
            public_url = ""

    return LinkEnv(
        enabled=enabled,
        name=text("MORNYE_LINK_NAME")[:80],
        port=port,
        bind=bind,
        account=text("MORNYE_LINK_ACCOUNT"),
        public_url=public_url,
    )


__all__ = ["LinkEnv", "link_env"]
