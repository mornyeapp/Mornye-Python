"""One line per HTTP request is not what INFO is for.

A single Qobuz lookup printed 38 "HTTP Request: GET https://api.zarz.moe/…"
lines: the utilities extension's signed session logs them itself, under a
logger of its own, so the httpx pin did not reach them.
"""

from __future__ import annotations

import logging

import pytest

from mornye import launcher

TRACE = "mornye.core.signed_session_mobile"


@pytest.fixture(autouse=True)
def restore():
    yield
    launcher._quiet_noisy_libraries(logging.INFO)
    logging.getLogger(TRACE).removeFilter(launcher._REQUEST_TRACE_FILTER)


def _passes(level: int, msg: str) -> bool:
    record = logging.LogRecord(TRACE, level, __file__, 1, msg, (), None)
    return logging.getLogger(TRACE).filter(record)


def test_request_lines_are_dropped_at_info():
    launcher._quiet_noisy_libraries(logging.INFO)
    assert not _passes(logging.INFO, 'HTTP Request: %s %s "HTTP/1.1 %s %s"')
    # What else the session says, and any warning, still gets through.
    assert _passes(logging.INFO, "session renewed")
    assert _passes(logging.WARNING, "HTTP Request: GET … 503")


def test_debug_shows_them_again():
    launcher._quiet_noisy_libraries(logging.INFO)
    launcher._quiet_noisy_libraries(logging.DEBUG)
    assert _passes(logging.INFO, "HTTP Request: GET …")


def test_the_httpx_fork_is_pinned_too():
    launcher._quiet_noisy_libraries(logging.INFO)
    assert logging.getLogger("httpx2").level == logging.WARNING
    assert logging.getLogger("httpcore2").level == logging.WARNING
