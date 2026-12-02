"""Dispatch Link operations by path and HTTP method.

Each feature registers its operations with the shared host router. A broken
handler is logged and returned as the protocol's ``unavailable`` error; it
does not leak implementation details to a paired device.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .model import CommandError

logger = logging.getLogger(__name__)

Handler = Callable[[str, str, dict[str, Any], str], Any]


class LinkHostRouter:
    """Routes ``(op, method)`` to feature handlers.

    Exact registrations take precedence over prefix registrations. Prefixes
    support feature modules that own a family such as ``playlists/*``.
    """

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], Handler] = {}
        self._prefixes: list[tuple[str, Handler]] = []

    def register(
        self, op: str, methods: str | tuple[str, ...], handler: Handler
    ) -> None:
        if isinstance(methods, str):
            methods = (methods,)
        for method in methods:
            key = (op, method.upper())
            if key in self._routes:
                raise ValueError(f"Link route already registered: {key}")
            self._routes[key] = handler

    def register_prefix(self, prefix: str, handler: Handler) -> None:
        if not prefix:
            raise ValueError("Link route prefix cannot be empty")
        if any(existing == prefix for existing, _ in self._prefixes):
            raise ValueError(f"Link route prefix already registered: {prefix}")
        self._prefixes.append((prefix, handler))
        self._prefixes.sort(key=lambda item: len(item[0]), reverse=True)

    def dispatch(
        self, op: str, method: str, args: dict[str, Any], device_id: str
    ) -> Any:
        method = method.upper()
        handler = self._routes.get((op, method))
        if handler is None:
            handler = next(
                (
                    fn
                    for prefix, fn in self._prefixes
                    if op == prefix or op.startswith(prefix + "/")
                ),
                None,
            )
        if handler is None:
            known = any(route_op == op for route_op, _ in self._routes) or any(
                op == prefix or op.startswith(prefix + "/")
                for prefix, _ in self._prefixes
            )
            if known:
                raise CommandError("invalid", f"{method} is not allowed for {op}")
            raise CommandError("not_found", f"No such op: {op}")
        try:
            return handler(op, method, args, device_id)
        except CommandError:
            raise
        except Exception as exc:
            logger.warning("[link] %s %s handler failed", method, op, exc_info=True)
            raise CommandError(
                "unavailable", "Something went wrong on this computer"
            ) from exc


__all__ = ["Handler", "LinkHostRouter"]
