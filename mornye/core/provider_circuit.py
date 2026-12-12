"""A circuit breaker per download provider.

provider_cooldown.py handles the provider that says when it will work again
("try again in about 51 minutes"). This handles the one that says nothing:
an extension whose API is down times out, or answers 502, on every track,
and in a 300-track queue every track waits for it before moving on to the
provider that works.

After `MORNYE_PROVIDER_CIRCUIT_THRESHOLD` consecutive failures (3) the
provider is left out of the rotation for `MORNYE_PROVIDER_CIRCUIT_COOLDOWN_S`
seconds (300). Then one track tries it again: a success puts it back, a
failure keeps it out for another cooldown. A threshold of 0 turns it off.

When every provider a track can use is out, the track waits for the first
one to come back rather than asking it anyway: a service that times out
after 180 s would otherwise cost every track of the queue those 180 s and a
"failed" in the report. Once a provider has been taken out
`MORNYE_PROVIDER_CIRCUIT_GIVE_UP` times in a row (3) it is given up on:
the tracks fail at once, saying the service is not answering, and one track
per cooldown still probes it. 0 means never give up, wait as long as it takes.

Only failures that say the provider is broken count. "Not found" is an
answer — the provider is working, it just does not carry that track — so it
resets the count, as a success does. The state is in memory: a restart
starts every provider afresh, which is what a restart is usually for.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from .env import env_value

logger = logging.getLogger(__name__)

THRESHOLD_ENV = "MORNYE_PROVIDER_CIRCUIT_THRESHOLD"
COOLDOWN_ENV = "MORNYE_PROVIDER_CIRCUIT_COOLDOWN_S"
GIVE_UP_ENV = "MORNYE_PROVIDER_CIRCUIT_GIVE_UP"
_DEFAULT_THRESHOLD = 3
_DEFAULT_COOLDOWN_S = 300.0
_DEFAULT_GIVE_UP = 3


class CircuitBreaker:
    """Closed → open after `threshold` failures in a row → half-open once
    `cooldown` seconds have passed.

    In half-open, allow() lets one caller through and re-arms the cooldown
    at that moment, so the tracks running alongside it do not all probe the
    same broken provider at once.
    """

    def __init__(
        self,
        threshold: int,
        cooldown: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = max(1, threshold)
        self.cooldown = max(0.0, cooldown)
        self.clock = clock
        self.failures = 0
        #: How many times in a row it has opened, the first time included.
        self.openings = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at >= self.cooldown:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        state = self.state
        if state == "half_open":
            self.opened_at = self.clock()
            return True
        return state == "closed"

    def remaining(self) -> float:
        if self.opened_at is None:
            return 0.0
        return max(0.0, self.cooldown - (self.clock() - self.opened_at))

    def success(self) -> None:
        self.failures, self.openings, self.opened_at = 0, 0, None

    def failure(self) -> bool:
        """Counts a failure; True when it opened (or re-opened) the circuit."""
        self.failures += 1
        if self.failures >= self.threshold or self.opened_at is not None:
            self.opened_at = self.clock()
            self.openings += 1
            return True
        return False


def _setting(name: str, default: float) -> float:
    raw = (env_value(name, "") or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("[circuit] %s=%r is not a number; using %s", name, raw, default)
        return default


_lock = threading.Lock()
_breakers: dict[str, CircuitBreaker] = {}


def enabled() -> bool:
    return _setting(THRESHOLD_ENV, _DEFAULT_THRESHOLD) > 0


def record_success(name: str) -> None:
    """The provider answered: a download, a skip, or a definite "not found"."""
    with _lock:
        breaker = _breakers.get(name)
        if breaker is not None:
            breaker.success()


def record_failure(name: str, error: str = "") -> None:
    """The provider failed in a way that says it is broken: a timeout, a
    5xx, a dropped connection, an exception."""
    if not name or not enabled():
        return
    with _lock:
        breaker = _breakers.get(name)
        if breaker is None:
            breaker = _breakers[name] = CircuitBreaker(
                int(_setting(THRESHOLD_ENV, _DEFAULT_THRESHOLD)),
                _setting(COOLDOWN_ENV, _DEFAULT_COOLDOWN_S),
            )
        opened = breaker.failure()
        failures, cooldown = breaker.failures, breaker.cooldown
    if opened:
        logger.warning(
            "[circuit] %s failed %d time(s) in a row (%s): skipping it for %d s",
            name,
            failures,
            (error or "unknown error")[:120],
            round(cooldown),
        )


def usable_providers(providers: list) -> list:
    """`providers` without the ones whose circuit is open, in the same order.

    All of them when every one is open: a track with nothing left to try
    would fail without an attempt, and an open circuit is a guess that the
    provider is down, not a ban.
    """
    if not enabled():
        return list(providers)
    with _lock:
        states = {
            id(p): _breakers[p.name].state
            for p in providers
            if getattr(p, "name", "") in _breakers
        }
        active = [p for p in providers if states.get(id(p)) != "open"]
        if not active:
            return list(providers)
        for p in active:
            if states.get(id(p)) == "half_open":
                _breakers[p.name].allow()
        skipped = [
            (p.name, _breakers[p.name].remaining())
            for p in providers
            if states.get(id(p)) == "open"
        ]
    for name, left in skipped:
        logger.info("[circuit] Skipping %s: failing, retried in %d s", name, left)
    return active


def _give_up_after() -> int:
    return max(0, int(_setting(GIVE_UP_ENV, _DEFAULT_GIVE_UP)))


def select(providers: list) -> tuple[list, float, list[str]]:
    """What a track should do with `providers` now.

    Returns `(usable, wait_s, given_up)`:

    - `usable` not empty: try these (as usable_providers() would, probe
      included).
    - `usable` empty and `wait_s` > 0: every provider is out; wait that long
      and ask again.
    - `usable` empty and `wait_s` == 0: every provider is out and has been
      given up on (`given_up` names them); fail without asking.

    Done under one lock, so of the tracks running alongside each other only
    one takes the half-open probe and the others go on waiting.
    """
    if not enabled() or not providers:
        return list(providers), 0.0, []
    give_up = _give_up_after()
    with _lock:
        breakers = {
            id(p): _breakers[p.name]
            for p in providers
            if getattr(p, "name", "") in _breakers
        }
        states = {key: b.state for key, b in breakers.items()}
        active = [p for p in providers if states.get(id(p)) != "open"]
        if active:
            for p in active:
                if states.get(id(p)) == "half_open":
                    breakers[id(p)].allow()
            skipped = [
                (p.name, breakers[id(p)].remaining())
                for p in providers
                if states.get(id(p)) == "open"
            ]
        else:
            waiting = [
                b for b in breakers.values() if not give_up or b.openings < give_up
            ]
            if waiting:
                return [], max(0.01, min(b.remaining() for b in waiting)), []
            return [], 0.0, [p.name for p in providers]
    for name, left in skipped:
        logger.info("[circuit] Skipping %s: failing, retried in %d s", name, left)
    return active, 0.0, []


def _service_key(name: str) -> str:
    return (
        str(name or "")
        .removeprefix("ext:")
        .removesuffix("-web")
        .removesuffix("-py")
        .lower()
    )


def open_remaining(name: str) -> float:
    """Seconds left before `name` is tried again; 0.0 unless its circuit is open.

    `name` may be spelt as DownloadService knows it ("deezer") or as the
    engine records it ("ext:deezer"). Half-open counts as not open: the next
    track is the one that probes it.
    """
    if not enabled():
        return 0.0
    key = _service_key(name)
    with _lock:
        return max(
            (
                b.remaining()
                for n, b in _breakers.items()
                if _service_key(n) == key and b.state == "open"
            ),
            default=0.0,
        )


def is_closed(name: str) -> bool:
    """Whether `name` has no open or half-open circuit."""
    if not enabled():
        return True
    key = _service_key(name)
    with _lock:
        for breaker_name, breaker in _breakers.items():
            if _service_key(breaker_name) == key:
                if breaker.state != "closed":
                    return False
        return True


def status() -> dict[str, dict[str, float | int | str]]:
    """Every provider that has failed at least once since start-up."""
    with _lock:
        return {
            name: {
                "state": b.state,
                "failures": b.failures,
                "openings": b.openings,
                "retry_in_s": round(b.remaining()),
            }
            for name, b in _breakers.items()
        }


def reset() -> None:
    with _lock:
        _breakers.clear()


__all__ = [
    "COOLDOWN_ENV",
    "GIVE_UP_ENV",
    "THRESHOLD_ENV",
    "CircuitBreaker",
    "enabled",
    "is_closed",
    "open_remaining",
    "record_failure",
    "record_success",
    "reset",
    "select",
    "status",
    "usable_providers",
]
