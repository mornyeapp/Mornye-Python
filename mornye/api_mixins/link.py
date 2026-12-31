"""api_mixins/link.py — Settings → Mornye Link: pairing the phone app.

The adapter between the settings page and link_server.py (see that module
for the protocol). Every call returns the same status object, so the page
redraws from one shape: on/off, the addresses to type on the phone, the
certificate's short fingerprint, the open PIN with its expiry, and the
paired devices (never their keys).

The server is one per process; in --web multi-user mode these calls are
admin-only (webapp.py's LINK_ADMIN_METHODS), since a paired phone sees the
whole library.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any


class LinkMixin:
    if TYPE_CHECKING:
        download_dir: str
        log: Any

    def _link_roots(self) -> list[str]:
        from ..core.env import env_value

        extra = env_value("MORNYE_LIBRARY_SCAN_DIRS", "") or ""
        folders = [
            getattr(self, "download_dir", ""),
            *(p.strip() for p in extra.split(",")),
        ]
        return list(dict.fromkeys(f for f in folders if f))

    def _link(self):
        from ..link_server import get_link_server

        return get_link_server(self._link_roots)

    def _link_autostart(self) -> None:
        """Starts the server when it was left on; off the caller's thread,
        since a first start creates the certificate."""

        def run() -> None:
            from ..core.link_env import link_env

            try:
                server = self._link()
                # The desktop window has no download queue to bring them
                # (--web set them up with its own accounts).
                server.connect.configure_transfers(lambda _owner: self)
                # MORNYE_LINK=1/0 decides over the saved switch (link_env.py);
                # 1 also turns the switch on, so the page shows it on.
                wanted = link_env().enabled
                if wanted:
                    server.store.set_enabled(True)
                should_start = server.store.enabled if wanted is None else wanted
                if should_start and not server.running():
                    status = server.start()
                    if status.get("error"):
                        self.log(
                            f"Mornye Link did not start: {status['error']}", "warn"
                        )
            except Exception as exc:
                self.log(f"Mornye Link did not start: {exc}", "warn")
            try:
                # "Serve this library to phones" (core/connect/link_direct.py).
                self._link().apply_direct_serve()
            except Exception as exc:
                self.log(f"Could not serve the library to phones: {exc}", "warn")
            try:
                # The other computers this one is paired with (link_peers.py).
                self._link_peers().start()
            except Exception as exc:
                self.log(f"Could not reach the paired computers: {exc}", "warn")

        threading.Thread(target=run, name="mornye-link-start", daemon=True).start()

    def link_status(self) -> dict[str, Any]:
        return self._link().status()

    def link_set_enabled(self, on: bool) -> dict[str, Any]:
        return self._link().set_enabled(bool(on))

    def link_begin_pairing(self) -> dict[str, Any]:
        """A new 6-digit PIN for five minutes; starts the server if needed."""
        return self._link().begin_pairing()

    def link_end_pairing(self) -> dict[str, Any]:
        return self._link().end_pairing()

    def link_answer_pair_request(self, request_id: str, allow: bool) -> dict[str, Any]:
        """Allows (or refuses) a device asking to connect without a PIN."""
        return self._link().answer_request(str(request_id or ""), bool(allow))

    def link_set_trust_network(self, on: bool) -> dict[str, Any]:
        """Devices on the local network connect without a PIN or a click."""
        return self._link().set_trust_network(bool(on))

    def link_set_accept_downloads(self, on: bool) -> dict[str, Any]:
        """Paired phones may start downloads here ("Accept downloads from
        phones"); MORNYE_LINK_DOWNLOADS overrides it."""
        return self._link().set_accept_downloads(bool(on))

    def link_set_send_format(self, fmt: str) -> dict[str, Any]:
        """The format songs are sent in: "" (as stored, lossless), "aac",
        "opus" or "mp3" (core/connect/link_send_format.py)."""
        return self._link().set_send_format(str(fmt or ""))

    def link_set_direct_source(
        self, url: str, mount: str, secret: str = "", external_url: str = ""
    ) -> dict[str, Any]:
        """Phones fetch songs under `mount` straight from `url`, a device
        serving that library (core/connect/link_direct.py), with its key,
        and from `external_url` (optional) away from home; "" turns it off.
        A wrong value comes back as ``directSourceError``."""
        server = self._link()
        try:
            return server.set_direct_source(
                str(url or ""),
                str(mount or ""),
                str(secret or ""),
                str(external_url or ""),
            )
        except ValueError as exc:
            return {**server.status(), "directSourceError": str(exc)}

    def link_check_direct_source(self) -> dict[str, Any]:
        """Whether a phone could fetch a song from that server now."""
        return self._link().check_direct_source()

    def link_set_direct_serve(self, on: bool, port: int = 0) -> dict[str, Any]:
        """Serve this device's library folder to phones on signed urls
        ("Serve this library to phones"); a wrong port comes back as
        ``directServeError``."""
        server = self._link()
        try:
            return server.set_direct_serve(bool(on), port)
        except ValueError as exc:
            return {**server.status(), "directServeError": str(exc)}

    def link_direct_serve_secret(self) -> str:
        """The key to type on the computer that sends songs to phones."""
        return self._link().direct_serve_secret()

    # -- profile and settings sync (core/connect/link_preferences.py) -------

    def link_sync_status(self) -> dict[str, Any]:
        """The two switches, the profile and the synced settings held here."""
        return self._link().preferences.status()

    def link_set_sync(self, group: str, on: bool) -> dict[str, Any]:
        """ "Sync profile" (`profile`) or "Sync settings" (`app`) on or off."""
        try:
            return self._link().preferences.set_enabled(str(group), bool(on))
        except ValueError as exc:
            return {"error": str(exc)}

    def link_set_profile(
        self, name: str | None = None, photo: str = "", remove_photo: bool = False
    ) -> dict[str, Any]:
        """This computer's profile: a name, and a picture as a PNG data URL."""
        import base64
        import binascii

        png = None
        if photo:
            head, _, body = str(photo).partition(",")
            if head != "data:image/png;base64":
                return {"error": "The picture must be a PNG."}
            try:
                png = base64.b64decode(body, validate=True)
            except (binascii.Error, ValueError):
                return {"error": "The picture could not be read."}
        try:
            return self._link().preferences.set_profile(
                name=name, photo_png=png, remove_photo=bool(remove_photo)
            )
        except ValueError as exc:
            return {"error": str(exc)}

    def link_set_synced_setting(self, key: str, value: Any) -> dict[str, Any]:
        """A synced setting changed on this computer (the translation language)."""
        try:
            return self._link().preferences.set_app_setting(str(key), value)
        except ValueError as exc:
            return {"error": str(exc)}

    def link_revoke_device(self, device_id: str) -> dict[str, Any]:
        """Unpairs a device: its key stops working at once."""
        return self._link().revoke(str(device_id or ""))

    def link_set_permissions(
        self, device_id: str, changes: dict[str, bool]
    ) -> dict[str, Any]:
        """Turns what a paired device may do here on or off:
        ``{"files": false}`` (core/link_permissions.py)."""
        from ..core.link_permissions import PERMISSIONS

        if not isinstance(changes, dict) or not all(
            name in PERMISSIONS and isinstance(on, bool) for name, on in changes.items()
        ):
            return {"error": "Unknown permission"}
        try:
            return self._link().set_permissions(str(device_id or ""), changes)
        except OSError as exc:
            self.log(f"The permissions were not saved: {exc}", "warn")
            return {"error": "The permissions could not be saved"}

    def _link_transfer(self, run: Any) -> dict[str, Any]:
        """``run(connect)``, its refusal as ``{"error", "message"}``."""
        try:
            return run(self._link().connect) or {"status": "ok"}
        except Exception as exc:
            from ..core.connect.model import CommandError

            if isinstance(exc, CommandError):
                return {"error": exc.code, "message": exc.message}
            self.log("Could not send Link transfer", "warn")
            return {"error": "unavailable", "message": "Transfer could not start"}

    def link_send_tracks(self, device_id: str, song_ids: list[str]) -> dict[str, Any]:
        """Offers library tracks to one connected Link phone."""
        return self._link_transfer(
            lambda c: c.send_tracks_to_phone(str(device_id or ""), song_ids)
        )

    def link_save_phone_songs(self, paths: list[str]) -> dict[str, Any]:
        """Copies songs of a phone's library into the download folder."""
        return self._link_transfer(
            lambda c: c.save_phone_songs([str(p) for p in paths or []])
        )

    def link_transfer_cancel(self, transfer_id: str) -> dict[str, Any]:
        return self._link_transfer(lambda c: c.cancel_transfer(str(transfer_id)))

    def link_transfer_retry(self, transfer_id: str) -> dict[str, Any]:
        return self._link_transfer(lambda c: c.retry_transfer(str(transfer_id)))

    def link_transfers_clear(self) -> dict[str, Any]:
        return self._link_transfer(lambda c: c.clear_transfers())

    def link_transfer_status(self) -> dict[str, Any]:
        """The transfers the current Link process still remembers."""
        return self._link().connect.transfer_status()

    def link_library_jobs(self) -> dict[str, Any]:
        """The file jobs this Link process still remembers."""
        jobs = self._link().connect.library_jobs
        return {"jobs": jobs.local_status() if jobs is not None else []}

    # -- other computers running Mornye (core/connect/link_peers.py) --------

    def _link_peers(self):
        from ..core.connect.link_peers import get_link_peers

        self._link()  # the peers live next to the server's files
        return get_link_peers()

    def link_computers(self) -> dict[str, Any]:
        """The computers this one is paired with, and how each is doing."""
        return {"computers": self._link_peers().status()}

    def link_find_computers(self) -> dict[str, Any]:
        """The computers announcing Mornye Link on this network (~3 s)."""
        return {"found": self._link_peers().discover()}

    def link_pair_computer(
        self, host: str, port: int, pin: str, fingerprint: str = ""
    ) -> dict[str, Any]:
        """Pairs with another computer showing ``pin`` in its settings."""
        from ..core.connect.link_peers import PeerError

        try:
            port = int(port)
        except (TypeError, ValueError):
            return {"ok": False, "message": "The port must be a number."}
        host = str(host or "").strip()
        if not host or not 0 < port < 65536:
            return {"ok": False, "message": "Type the address shown there."}
        try:
            computer = self._link_peers().pair(
                host, port, str(pin or ""), str(fingerprint or "")
            )
        except PeerError as exc:
            return {"ok": False, "message": str(exc)}
        except Exception as exc:
            self.log(f"Pairing with {host} failed: {exc}", "warn")
            return {"ok": False, "message": "Pairing failed."}
        return {"ok": True, "computer": computer, **self.link_computers()}

    def link_connect_computer(
        self, host: str, port: int, fingerprint: str = "", name: str = ""
    ) -> dict[str, Any]:
        """Asks another computer to connect without a PIN: someone allows it
        there (or it trusts this network) and here. The list shows it waiting,
        with the code to compare."""
        try:
            port = int(port)
        except (TypeError, ValueError):
            return {"ok": False, "message": "The port must be a number."}
        host = str(host or "").strip()
        if not host or not 0 < port < 65536:
            return {"ok": False, "message": "Type the address shown there."}
        self._link_peers().ask(host, port, str(fingerprint or ""), str(name or ""))
        return {"ok": True, **self.link_computers()}

    def link_agree_computer(self, key: str) -> dict[str, Any]:
        """The code matches the one the other computer shows: pair with it."""
        self._link_peers().agree(str(key or ""))
        return self.link_computers()

    def link_remove_computer(self, server_id: str) -> dict[str, Any]:
        """Forgets a paired computer (it may still list this one: unpair it
        there too)."""
        self._link_peers().remove(str(server_id or ""))
        return self.link_computers()
