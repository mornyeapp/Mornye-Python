"""core/link_exchange.py — the cryptography of Mornye Link pairing.

The counterpart of the app's `crates/link/src/pake.rs` and `compare.rs`
(5.6.0 on), byte for byte:

- With a PIN (feature ``pair.pake``): SPAKE2 over Ed25519, then one
  confirmation per direction. Each side puts in the certificate it sees
  itself, so with someone in between the two keys differ even when the PIN
  is right, and nothing that was sent lets them try PINs offline.
- Without a PIN (feature ``pair.compare``): both screens show the same six
  digits. The asking side commits to a random value before it sees the
  other's, so nobody in between can pick values until two codes match.

Nothing here keeps state; core/link.py holds the windows and requests.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from dataclasses import dataclass

PAKE_VERSION = "mornye-link-pair-v2"
COMPARE_VERSION = "mornye-link-compare-v1"
#: Where the shared secret comes from. The app also knows ``qr``, for a
#: scanned code; no code to scan is shown here.
METHOD_PIN = "pin"
#: The bytes of a random value, or of a commitment to one.
BLOCK = 32


class ExchangeError(Exception):
    """What the other side sent is not a message of this exchange."""


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode(text: object) -> bytes | None:
    """Unpadded base64url, or None: only the one spelling ``encode`` gives."""
    if not isinstance(text, str):
        return None
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return data if encode(data) == text else None


def decode_block(text: object) -> bytes | None:
    data = decode(text)
    return data if data is not None and len(data) == BLOCK else None


def _hash(*fields: bytes) -> bytes:
    digest = hashlib.sha256()
    for item in fields:
        digest.update(len(item).to_bytes(8, "big"))
        digest.update(item)
    return digest.digest()


# ── with a PIN ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Context:
    """Who pairs with whom, as one side sees it. ``fingerprint`` is the
    certificate this side sees: the phone's from its own handshake, the
    computer's own."""

    device_id: str
    server_id: str
    fingerprint: str
    method: str = METHOD_PIN

    def _phone(self) -> bytes:
        return f"{PAKE_VERSION}:phone:{self.device_id}".encode()

    def _computer(self) -> bytes:
        return f"{PAKE_VERSION}:computer:{self.server_id}:{self.fingerprint}".encode()

    def _password(self, secret: str) -> bytes:
        return f"{self.method}:{secret}".encode()

    def _transcript(self, phone_message: bytes, computer_message: bytes) -> bytes:
        return _hash(
            PAKE_VERSION.encode(),
            self.method.encode(),
            self.device_id.encode(),
            self.server_id.encode(),
            self.fingerprint.encode(),
            phone_message,
            computer_message,
        )


@dataclass(frozen=True)
class Confirmations:
    """What each side sends to prove it derived the same key."""

    phone: str
    computer: str

    @classmethod
    def derive(cls, key: bytes, transcript: bytes) -> Confirmations:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        def confirmation(direction: str) -> str:
            mac_key = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=transcript,
                info=f"{PAKE_VERSION} {direction}".encode(),
            ).derive(key)
            return encode(hmac.digest(mac_key, transcript, "sha256"))

        return cls(confirmation("phone confirms"), confirmation("computer confirms"))

    def is_phone(self, confirm: object) -> bool:
        return _same(self.phone, confirm)

    def is_computer(self, confirm: object) -> bool:
        return _same(self.computer, confirm)


def _same(expected: str, given: object) -> bool:
    data = decode(given)
    return data is not None and hmac.compare_digest(expected, encode(data))


def _finish(exchange, message: bytes) -> bytes:
    try:
        return exchange.finish(message)
    except Exception as exc:
        # spake2 raises whatever its curve arithmetic runs into (its own
        # errors, ValueError, AssertionError) for bytes that are no message.
        raise ExchangeError("not a pairing message") from exc


class Phone:
    """The half of the device that types the PIN."""

    def __init__(self, context: Context, secret: str) -> None:
        from spake2 import SPAKE2_A

        self._context = context
        self._exchange = SPAKE2_A(
            context._password(secret), context._phone(), context._computer()
        )
        self._message = self._exchange.start()
        self.message = encode(self._message)

    def finish(self, message: object) -> Confirmations:
        """Takes the computer's message."""
        data = decode(message)
        if data is None:
            raise ExchangeError("not a pairing message")
        key = _finish(self._exchange, data)
        return Confirmations.derive(key, self._context._transcript(self._message, data))


def answer(context: Context, secret: str, message: object) -> tuple[str, Confirmations]:
    """The half of the computer that shows the PIN: its message for the
    phone, and the confirmations to expect and to send."""
    from spake2 import SPAKE2_B

    data = decode(message)
    if data is None:
        raise ExchangeError("not a pairing message")
    exchange = SPAKE2_B(
        context._password(secret), context._phone(), context._computer()
    )
    own = exchange.start()
    key = _finish(exchange, data)
    return encode(own), Confirmations.derive(key, context._transcript(data, own))


# ── without a PIN ────────────────────────────────────────────────────────


def new_value() -> bytes:
    return secrets.token_bytes(BLOCK)


def commitment(device_id: str, fingerprint: str, value: bytes) -> bytes:
    """What the asking side sends first: binds it to ``value``."""
    return _hash(
        f"{COMPARE_VERSION} commitment".encode(),
        device_id.encode(),
        fingerprint.encode(),
        value,
    )


def compare_code(
    device_id: str, fingerprint: str, phone: bytes, computer: bytes
) -> str:
    """The six digits a person compares."""
    digest = _hash(
        f"{COMPARE_VERSION} code".encode(),
        device_id.encode(),
        fingerprint.encode(),
        phone,
        computer,
    )
    return f"{int.from_bytes(digest[:8], 'big') % 1_000_000:06d}"


__all__ = [
    "METHOD_PIN",
    "Confirmations",
    "Context",
    "ExchangeError",
    "Phone",
    "answer",
    "commitment",
    "compare_code",
    "decode",
    "decode_block",
    "encode",
    "new_value",
]
