from __future__ import annotations

import pytest

from mornye.core.connect.model import CommandError
from mornye.core.connect.router import LinkHostRouter


def test_router_dispatches_exact_and_namespace_routes():
    router = LinkHostRouter()
    router.register(
        "state", "GET", lambda op, method, args, device: [op, method, device]
    )
    router.register_prefix(
        "collections",
        lambda op, method, args, device: {"op": op, "method": method},
    )

    assert router.dispatch("state", "get", {}, "phone") == ["state", "GET", "phone"]
    assert router.dispatch("collections", "GET", {}, "phone") == {
        "op": "collections",
        "method": "GET",
    }
    assert (
        router.dispatch("collections/changed", "POST", {}, "phone")["op"]
        == "collections/changed"
    )


def test_router_rejects_duplicate_registration():
    router = LinkHostRouter()

    def handler(*args):
        return None

    router.register("state", "GET", handler)
    with pytest.raises(ValueError, match="already registered"):
        router.register("state", "GET", handler)


def test_router_reports_unknown_and_wrong_method_as_protocol_errors():
    router = LinkHostRouter()
    router.register("state", "GET", lambda *args: None)

    with pytest.raises(CommandError) as unknown:
        router.dispatch("missing", "GET", {}, "phone")
    assert unknown.value.code == "not_found"

    with pytest.raises(CommandError) as wrong_method:
        router.dispatch("state", "POST", {}, "phone")
    assert wrong_method.value.code == "invalid"


def test_router_converts_unexpected_handler_errors_to_unavailable():
    router = LinkHostRouter()

    def broken(*args):
        raise RuntimeError("private implementation detail")

    router.register("state", "GET", broken)
    with pytest.raises(CommandError) as error:
        router.dispatch("state", "GET", {}, "phone")
    assert error.value.code == "unavailable"
    assert "private implementation detail" not in error.value.message
