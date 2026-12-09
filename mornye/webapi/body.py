"""webapi/body.py — request bodies read with a size limit.

``Request.body()`` reads whatever arrives. A ``Content-Length`` check alone
does not bound it: a body sent with ``Transfer-Encoding: chunked`` declares
no length, and was read whole into memory before any credential was looked
at. These count the bytes as they arrive and stop at the limit.
"""

from __future__ import annotations

from starlette.requests import Request


class BodyTooLarge(Exception):
    """The body is longer than the limit it was read with."""


async def read_body(request: Request, limit: int) -> bytes:
    """The whole body, or :class:`BodyTooLarge` once it passes ``limit``
    bytes: at once when ``Content-Length`` says so, else as it arrives."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise BodyTooLarge
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


__all__ = ["BodyTooLarge", "read_body"]
