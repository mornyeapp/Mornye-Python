"""A small phone-shaped Link client for end-to-end conformance tests."""

from __future__ import annotations

import ssl
from typing import Any

import httpx

from mornye.core import link_exchange


class FakeLinkClient:
    """Pairs through the PIN flow, then uses the device's bearer key."""

    def __init__(
        self,
        origin: str,
        *,
        device_id: str = "conformance-phone",
        name: str = "Conformance phone",
        platform: str = "android",
        verify: bool = False,
    ) -> None:
        self.origin = origin.rstrip("/")
        self.device_id = device_id
        self.name = name
        self.platform = platform
        self.verify = verify
        self.api_key = ""
        self.http = httpx.Client(verify=verify, timeout=10)

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> FakeLinkClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def pair(self, pin: str) -> dict[str, Any]:
        info = self.http.get(f"{self.origin}/mornye/v1/info").json()
        exchange = link_exchange.Phone(
            link_exchange.Context(
                self.device_id, info["serverId"], info["fingerprint"]
            ),
            pin,
        )
        started = self.http.post(
            f"{self.origin}/mornye/v1/pair/start",
            json={
                "deviceId": self.device_id,
                "method": "pin",
                "message": exchange.message,
            },
        )
        started.raise_for_status()
        confirmations = exchange.finish(started.json()["message"])
        response = self.http.post(
            f"{self.origin}/mornye/v1/pair/finish",
            json={
                "session": started.json()["session"],
                "name": self.name,
                "platform": self.platform,
                "confirm": confirmations.phone,
            },
        )
        response.raise_for_status()
        result = response.json()
        assert confirmations.is_computer(result["confirm"])
        self.api_key = str(result["apiKey"])
        return result

    def call(
        self,
        op: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if not self.api_key:
            raise RuntimeError("Pair the fake Link client before calling an op")
        return self.http.request(
            method,
            f"{self.origin}/mornye/v1/{op.lstrip('/')}",
            params=params,
            json=body if method.upper() != "GET" else None,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    def websocket(self, *, extra_headers: dict[str, str] | None = None):
        """Return a websockets connection context authenticated as this phone."""
        import websockets

        host = self.origin.removeprefix("https://").removeprefix("http://")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        headers = {"Authorization": f"Bearer {self.api_key}"}
        headers.update(extra_headers or {})
        return websockets.connect(
            f"wss://{host}/mornye/v1/ws",
            ssl=context,
            additional_headers=headers,
        )
