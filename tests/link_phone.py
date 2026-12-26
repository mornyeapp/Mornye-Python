"""What the phone app (5.6.0) sends to pair, for the Link tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mornye.core import link_exchange

#: ``post(path, json)`` below ``/mornye/v1/``; an httpx or TestClient answer.
Post = Callable[[str, dict[str, Any]], Any]


def pair_with_pin(
    post: Post,
    pin: str,
    server_id: str,
    fingerprint: str,
    device_id: str = "phone-1",
    name: str = "Pixel",
) -> Any:
    """The answer that ended it: ``pair/start``'s when refused, else
    ``pair/finish``'s, whose confirmation is checked."""
    context = link_exchange.Context(device_id, server_id, fingerprint)
    phone = link_exchange.Phone(context, pin)
    started = post(
        "pair/start",
        {"deviceId": device_id, "method": "pin", "message": phone.message},
    )
    if started.status_code != 200:
        return started
    confirmations = phone.finish(started.json()["message"])
    finished = post(
        "pair/finish",
        {
            "session": started.json()["session"],
            "name": name,
            "platform": "android",
            "confirm": confirmations.phone,
        },
    )
    if finished.status_code == 200:
        assert confirmations.is_computer(finished.json()["confirm"])
    return finished


def ask_without_pin(
    post: Post,
    fingerprint: str,
    device_id: str = "phone-9",
    name: str = "Pixel",
) -> tuple[Any, str]:
    """The answer to ``pair/reveal`` and the code the phone shows."""
    own = link_exchange.new_value()
    commitment = link_exchange.commitment(device_id, fingerprint, own)
    started = post(
        "pair/request",
        {"deviceId": device_id, "commitment": link_exchange.encode(commitment)},
    )
    if started.status_code != 200:
        return started, ""
    theirs = link_exchange.decode_block(started.json()["value"])
    assert theirs is not None
    revealed = post(
        "pair/reveal",
        {
            "requestId": started.json()["requestId"],
            "deviceId": device_id,
            "name": name,
            "platform": "android",
            "value": link_exchange.encode(own),
        },
    )
    return revealed, link_exchange.compare_code(device_id, fingerprint, own, theirs)
