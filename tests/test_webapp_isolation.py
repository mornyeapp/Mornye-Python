"""Per-account isolation in `--web-multiuser`.

Before this, every account shared one MornyeAPI instance: separate
logins, but one `current_tracks`, one `download_dir` and one event stream.
Two people searching at the same time overwrote each other's results, and
everybody's browser saw everybody's progress and file paths.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi_testclient = pytest.importorskip("fastapi.testclient")
webapp = pytest.importorskip("mornye.webapp")

TestClient = fastapi_testclient.TestClient


@pytest.fixture(autouse=True)
def _accounts(tmp_path, monkeypatch):
    from mornye.core import web_users

    monkeypatch.setattr(web_users, "USERS_FILE", tmp_path / "web_users.json")
    web_users.create_user("alice", "alice-password")
    web_users.create_user("bob", "bob-password")


def _login(app, username, password):
    client = TestClient(app)
    resp = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    return client


# ── ApiRegistry ────────────────────────────────────────────────────────────


def test_each_account_gets_its_own_api_instance() -> None:
    manager = webapp.ConnectionManager()
    registry = webapp.ApiRegistry(manager, "/downloads")

    alice = registry.get("alice")
    bob = registry.get("bob")

    assert alice is not bob
    assert registry.get("alice") is alice, "instance not reused for the same account"


def test_each_account_downloads_into_its_own_folder(tmp_path) -> None:
    registry = webapp.ApiRegistry(webapp.ConnectionManager(), str(tmp_path))
    # Compared as path components, not string suffixes: os.path.join uses a
    # backslash on Windows, where the CI job also runs.
    assert Path(registry.get("alice").download_dir).name.startswith("alice-")
    assert Path(registry.get("bob").download_dir).name.startswith("bob-")


def test_per_account_folders_stay_under_the_shared_root(tmp_path) -> None:
    """A username is user-supplied text on its way into a filesystem path.
    Accounts are created locally, so this is not the last line of defence,
    but `..` should not be spellable there.
    """
    registry = webapp.ApiRegistry(webapp.ConnectionManager(), str(tmp_path))
    path = Path(registry.get("../../etc").download_dir)
    assert ".." not in path.parts
    assert path.parent == tmp_path


@pytest.mark.parametrize(
    ("username", "readable"),
    [
        ("alice", "alice"),
        ("a b", "a_b"),
        ("...", "user"),
        ("Ann-Marie_1", "Ann-Marie_1"),
    ],
)
def test_username_to_folder_name_keeps_a_readable_prefix(username, readable) -> None:
    assert webapp._safe_username(username).startswith(f"{readable}-")


def test_names_that_sanitise_alike_still_get_separate_folders() -> None:
    """Sanitising alone is lossy: "a b", "a_b" and "a/b" all reduce to the
    same string, so three accounts would have silently shared one download
    folder — the exact thing per-account directories exist to prevent.
    """
    names = ["a b", "a_b", "a/b", "a.b", "a-b"]
    folders = {webapp._safe_username(n) for n in names}
    assert len(folders) == len(names)


# ── request routing ────────────────────────────────────────────────────────


def test_a_request_reaches_its_own_accounts_instance() -> None:
    """End-to-end through HTTP. Asserted against the instances themselves,
    not the response body: `set_download_dir` echoes back whatever it was
    just given, so a shared instance would answer identically and the test
    would pass while the bug was still there.
    """
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    _login(app, "bob", "bob-password")

    alice_api = app.state.api_registry.get("alice")
    bob_api = app.state.api_registry.get("bob")
    bob_dir_before = bob_api.download_dir

    alice_dir = Path(alice_api.download_dir) / "alice-music"
    alice_dir.mkdir()
    alice.post("/api/set_download_dir", json=[str(alice_dir)])

    assert alice_api.download_dir == str(alice_dir), "request missed its own instance"
    assert (
        bob_api.download_dir == bob_dir_before
    ), "one account changed another's folder"
    assert app.state.shared_api.download_dir != str(alice_dir)


def test_single_user_mode_keeps_one_shared_instance() -> None:
    """The default must be untouched: no accounts, no per-user anything."""
    app = webapp.create_app()
    client = TestClient(app)
    assert client.post("/api/get_version", json=[]).status_code == 200


def test_queued_bare_url_uses_application_download_service(monkeypatch) -> None:
    seen: dict[str, object] = {}

    class FakeService:
        def __init__(self, *args, **kwargs):
            pass

        async def download(self, request):
            seen["sources"] = list(request.sources)
            seen["quality"] = request.config.download.quality
            seen["output_dir"] = str(request.config.output.directory)
            return object()

    monkeypatch.setattr("mornye.application.DownloadService", FakeService)
    app = webapp.create_app(multiuser=True)

    result = app.state.job_queue._handler(
        {
            "owner": "alice",
            "url": "https://open.spotify.com/track/x",
            "config": {"quality": "HI_RES_LOSSLESS", "output_dir": "/music"},
        }
    )

    assert result == {"status": "dispatched"}
    assert seen["sources"] == ["https://open.spotify.com/track/x"]
    assert seen["quality"] == "HI_RES_LOSSLESS"
    assert Path(str(seen["output_dir"])).as_posix() == "/music"


def test_web_app_builds_one_shared_application_download_service(monkeypatch) -> None:
    instances = []

    class FakeService:
        def __init__(self, *args, **kwargs):
            instances.append(self)

        async def download(self, request):
            return object()

    monkeypatch.setattr("mornye.application.DownloadService", FakeService)

    app = webapp.create_app(multiuser=True)

    assert len(instances) == 1
    assert app.state.application_download_service is instances[0]


# ── event routing ──────────────────────────────────────────────────────────


def test_broadcast_without_an_owner_reaches_everyone() -> None:
    manager = webapp.ConnectionManager()
    manager._connections = {"ws-a": "alice", "ws-b": "bob", "ws-c": None}
    assert manager.count() == 3


def test_count_can_be_narrowed_to_one_owner() -> None:
    manager = webapp.ConnectionManager()
    manager._connections = {"ws-a": "alice", "ws-b": "bob", "ws-c": "alice"}
    assert manager.count("alice") == 2
    assert manager.count("bob") == 1
    assert manager.count("carol") == 0


def test_events_are_addressed_to_one_account() -> None:
    """The isolation that matters most in practice: logs and progress carry
    file paths, so a shared stream leaks what everyone is downloading.
    """
    import asyncio

    sent: list[tuple[str, dict]] = []

    class _FakeWs:
        def __init__(self, name):
            self.name = name

        async def send_json(self, message):
            sent.append((self.name, message))

    manager = webapp.ConnectionManager()
    a, b = _FakeWs("alice-ws"), _FakeWs("bob-ws")
    manager._connections = {a: "alice", b: "bob"}

    asyncio.run(manager._send_all({"fn": "log", "args": ["secret"]}, "alice"))

    assert [name for name, _ in sent] == ["alice-ws"]


def test_application_item_events_are_broadcast_to_websockets() -> None:
    import asyncio

    manager = webapp.ConnectionManager()
    sent = []

    class _Ws:
        async def send_json(self, message):
            sent.append(message)

    async def scenario():
        manager.bind_loop(asyncio.get_running_loop())
        manager._connections = {_Ws(): None}
        manager.broadcast("applicationEvent", ["job.item.updated", {"job_id": "j1"}])
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(scenario())

    assert sent == [
        {
            "fn": "applicationEvent",
            "args": ["job.item.updated", {"job_id": "j1"}],
        }
    ]


def test_a_dead_socket_is_dropped_and_does_not_block_the_others() -> None:
    import asyncio

    delivered: list[str] = []

    class _Ws:
        def __init__(self, name, broken=False):
            self.name, self.broken = name, broken

        async def send_json(self, message):
            if self.broken:
                raise ConnectionError("gone")
            delivered.append(self.name)

    manager = webapp.ConnectionManager()
    broken, healthy = _Ws("broken", broken=True), _Ws("healthy")
    manager._connections = {broken: None, healthy: None}

    asyncio.run(manager._send_all({"fn": "log", "args": []}, None))

    assert delivered == ["healthy"]
    assert broken not in manager._connections


def test_a_full_queue_answers_with_structured_fields_not_an_exception_string() -> None:
    """CodeQL flagged `str(exc)` in the 429 body, and it was right to: an
    exception message is written for a log reader. The caller still learns
    everything actionable, from fields built on purpose.
    """
    app = webapp.create_app(multiuser=True)
    # The class attribute is only a *default argument*, bound at definition
    # time, so patching it after the fact changes nothing — set the limit on
    # the live queue instead.
    app.state.job_queue._max_pending_per_owner = 0
    client = _login(app, "alice", "alice-password")

    resp = client.post(
        "/api/queue/submit-download", json={"selected_indices": [], "config": {}}
    )

    assert resp.status_code == 429
    body = resp.json()
    assert body["limit"] == 0
    assert "pending" in body
    # The username and the internal phrasing stay in the log, not the body.
    assert "alice" not in body["error"]
    assert "wait for some to finish" not in body["error"]


# ── folder browser ─────────────────────────────────────────────────────────


def test_the_folder_browser_cannot_leave_the_callers_own_root() -> None:
    """With $HOME approved, any account could browse to the shared download
    root and read every other account's folder name — and the rest of $HOME
    besides.
    """
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    alice_dir = app.state.api_registry.get("alice").download_dir
    bob_dir = app.state.api_registry.get("bob").download_dir

    denied = alice.get("/api/browse-folder", params={"path": bob_dir})
    assert denied.status_code == 403
    traversed = alice.get(
        "/api/browse-folder",
        params={"path": str(Path(alice_dir).parent / Path(bob_dir).name)},
    )
    assert traversed.status_code == 403

    assert (
        alice.get("/api/browse-folder", params={"path": str(Path.home())}).status_code
        == 403
    )


def test_the_folder_browser_starts_in_the_callers_own_folder() -> None:
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    alice_dir = app.state.api_registry.get("alice").download_dir

    assert alice.get("/api/get-home-dir").json()["home_dir"] == alice_dir
    assert alice.get("/api/browse-folder").json()["path"] == alice_dir


def test_the_folder_browsers_answers_are_not_cacheable_in_multiuser_mode() -> None:
    """A listing of one account's download folder is not something to leave
    in a shared browser cache for whoever logs in next.
    """
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    bob_dir = app.state.api_registry.get("bob").download_dir

    for resp in (
        alice.get("/api/get-home-dir"),
        alice.get("/api/browse-folder"),
        # The denial names no path, but it still answers a question about
        # one, so it gets the same treatment.
        alice.get("/api/browse-folder", params={"path": bob_dir}),
    ):
        assert resp.headers["cache-control"] == "no-store", resp.url


def test_single_user_mode_can_still_browse_home() -> None:
    """There the "other account" is the same person, so confining the
    browser to the download folder would only remove a working feature.
    """
    client = TestClient(webapp.create_app())
    assert (
        client.get("/api/browse-folder", params={"path": str(Path.home())}).status_code
        == 200
    )
    assert client.get("/api/get-home-dir").json()["home_dir"] == str(Path.home())


def test_queued_bare_url_without_a_folder_runs_with_the_saved_settings(
    monkeypatch,
) -> None:
    from mornye.app import MornyeAPI

    seen: dict[str, object] = {}

    def download_link_with_settings(self, url, overrides):
        seen["url"] = url
        seen["overrides"] = dict(overrides)
        return {"tracks": 1}

    monkeypatch.setattr(
        MornyeAPI, "download_link_with_settings", download_link_with_settings
    )
    app = webapp.create_app(multiuser=True)

    result = app.state.job_queue._handler(
        {
            "owner": "alice",
            "url": "https://open.spotify.com/album/x",
            "config": {"quality": "HI_RES_LOSSLESS"},
        }
    )

    assert result == {"status": "dispatched"}
    assert seen == {
        "url": "https://open.spotify.com/album/x",
        "overrides": {"quality": "HI_RES_LOSSLESS"},
    }


# ── account folders ────────────────────────────────────────────────────────
#
# An account may use its own folder and the operator's MORNYE_LIBRARY_SCAN_DIRS,
# nothing else: not the other accounts' folders, not $HOME, not network mounts.


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A throwaway $HOME holding the download folder, a shared folder and a
    folder nobody listed; a network mount outside it."""
    home = tmp_path / "home"
    paths = {
        "home": home,
        "base": home / "Music" / "Mornye",
        "shared": tmp_path / "shared",
        "unlisted": home / "unlisted",
        "mount": tmp_path / "mount",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("MORNYE_LIBRARY_SCAN_DIRS", f" {paths['shared']} ,")
    monkeypatch.setattr("mornye.app.DEFAULT_DOWNLOAD_DIR", str(paths["base"]))
    monkeypatch.setattr(
        "mornye.core.network_paths.network_roots", lambda: [paths["mount"]]
    )
    monkeypatch.setattr(
        "mornye.api_mixins.library_tools._network_roots_cached",
        lambda: [paths["mount"].resolve()],
    )
    return paths


def _song(folder: Path, title: str, artist: str) -> str:
    from mornye.core import player_library

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{title}.mp3"
    path.write_bytes(b"ID3 not really audio")
    row = {"title": title, "artist": artist, "album": title, "genre": "Rock"}
    player_library.store([(str(path), 1, 20, row)])
    return str(path)


def _call(client, method: str, *args):
    resp = client.post(f"/api/{method}", json=list(args))
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def _two_accounts(app):
    alice = _login(app, "alice", "alice-password")
    bob = _login(app, "bob", "bob-password")
    registry = app.state.api_registry
    return alice, bob, registry.get("alice"), registry.get("bob")


_ROCK = {"match": "all", "rules": [{"field": "genre", "op": "is", "value": "Rock"}]}


def _three_songs(app, folders):
    alice, bob, alice_api, bob_api = _two_accounts(app)
    own = _song(Path(alice_api.download_dir), "Mine", "Alice Artist")
    shared = _song(folders["shared"], "Common", "Shared Artist")
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")
    return alice, own, shared, theirs


def test_the_library_readers_leave_out_other_accounts_songs(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, own, shared, theirs = _three_songs(app, folders)

    home = _call(alice, "get_personal_home")
    assert home["library_size"] == 2
    assert theirs not in json.dumps(home) and "Bob Artist" not in json.dumps(home)

    similar = _call(alice, "get_similar_songs", own)
    assert [s["path"] for s in similar["songs"]] == [shared]
    assert _call(alice, "get_similar_songs", theirs)["songs"] == []

    _call(alice, "pin_to_home", {"kind": "genre", "id": "rock", "title": "Rock"})
    pinned = _call(alice, "get_home_pin_songs", "genre:rock")["songs"]
    assert {s["path"] for s in pinned} == {own, shared}

    preview = _call(alice, "preview_smart_playlist", _ROCK)
    assert {t["path"] for t in preview["tracks"]} == {own, shared}

    profile = _call(alice, "get_listener_profile")
    assert profile["collection"]["songs"] == 2


def test_smart_playlists_hold_only_the_accounts_songs(folders) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")  # backups are admin-only
    app = webapp.create_app(multiuser=True)
    alice, own, shared, _theirs = _three_songs(app, folders)

    def paths(playlist):
        return {t["path"] for t in playlist["tracks"]}

    made = _call(alice, "create_player_playlist", "Rock")["playlist"]
    smart = _call(alice, "set_player_playlist_smart", made["id"], _ROCK)
    assert paths(smart["playlist"]) == {own, shared}
    again = _call(alice, "refresh_smart_playlist", made["id"])
    assert paths(again["playlist"]) == {own, shared}

    backup = _call(alice, "export_backup")["text"]
    assert _call(alice, "restore_backup", backup, ["playlists"])["status"] == "ok"
    listed = _call(alice, "get_player_playlists")["playlists"]
    assert [paths(p) for p in listed] == [{own, shared}]


def test_a_shared_folder_listed_through_a_symlink_shows_its_songs(
    folders, tmp_path, monkeypatch
) -> None:
    link = tmp_path / "shared-link"
    try:
        link.symlink_to(folders["shared"], target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    monkeypatch.setenv("MORNYE_LIBRARY_SCAN_DIRS", str(link))
    app = webapp.create_app(multiuser=True)
    alice, *_ = _two_accounts(app)
    _song(link, "Common", "Shared Artist")

    assert _call(alice, "get_personal_home")["library_size"] == 1


def test_the_download_folder_cannot_leave_the_accounts_folders(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    before = alice_api.download_dir
    escapes = [
        bob_api.download_dir,
        f"{before}/../{Path(bob_api.download_dir).name}",
        str(folders["home"]),
        str(folders["base"]),
        str(folders["unlisted"]),
        str(folders["mount"]),
        str(folders["home"] / "does-not-exist"),
    ]
    for escape in escapes:
        result = _call(alice, "set_download_dir", escape)
        assert result["ok"] is False, escape
        assert result["error"].startswith("Access denied"), escape
    assert alice_api.download_dir == before


def test_a_symlink_cannot_lead_out_of_the_accounts_folders(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")
    link = Path(alice_api.download_dir) / "link"
    try:
        link.symlink_to(bob_api.download_dir, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")

    assert _call(alice, "set_download_dir", str(link))["ok"] is False
    assert (
        alice.get("/api/browse-folder", params={"path": str(link)}).status_code == 403
    )
    media = alice.get("/api/media", params={"path": str(link / Path(theirs).name)})
    assert media.status_code == 404


def test_a_listed_shared_folder_serves_every_account(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, bob, _alice_api, _bob_api = _two_accounts(app)
    shared = _song(folders["shared"], "Common", "Shared Artist")
    for client in (alice, bob):
        assert client.get("/api/media", params={"path": shared}).status_code == 200
        listing = client.get(
            "/api/browse-folder", params={"path": str(folders["shared"])}
        )
        assert listing.json()["files"] == ["Common.mp3"]
        assert _call(client, "set_download_dir", str(folders["shared"]))["ok"]


def test_the_other_approval_checks_refuse_another_accounts_file(folders) -> None:
    """The download folder sits under $HOME here, which used to approve it."""
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")
    shared = _song(folders["shared"], "Common", "Shared Artist")

    for path in (theirs, str(folders["home"] / "nothing"), str(folders["mount"])):
        for method in ("read_file_tags", "scan_library_duplicates", "scan_local"):
            result = _call(alice, method, path)
            assert result["status"] == "error", (method, path)
            error = result["error"].lower()
            assert "outside approved directories" in error, (method, path)
        assert not alice_api._is_path_safe(path), path
    assert alice.get("/api/media", params={"path": theirs}).status_code == 404
    assert alice_api._is_path_safe(shared)
    assert alice_api._approved_path(shared) == (shared, "")


@pytest.mark.parametrize("listed", ["base", "home"])
def test_a_listed_folder_containing_the_download_folder_is_not_shared(
    folders, monkeypatch, caplog, listed
) -> None:
    monkeypatch.setenv("MORNYE_LIBRARY_SCAN_DIRS", str(folders[listed]))
    app = webapp.create_app(multiuser=True)
    alice, _bob, _alice_api, bob_api = _two_accounts(app)
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")

    assert alice.get("/api/media", params={"path": theirs}).status_code == 404
    assert caplog.text.count("is not shared between accounts") == 1


_REGISTRY_CHANGES = (
    "add_registry",
    "remove_registry",
    "add_registry_directory",
    "remove_registry_directory",
)


@pytest.fixture
def registry_calls(monkeypatch):
    from mornye.app import MornyeAPI

    calls: list[str] = []
    for name in _REGISTRY_CHANGES:

        def stub(self, url, name=name):
            calls.append(name)
            return {"ok": True}

        monkeypatch.setattr(MornyeAPI, name, stub)
    return calls


def test_only_an_admin_changes_the_registries(registry_calls) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    bob = _login(app, "bob", "bob-password")

    for name in _REGISTRY_CHANGES:
        resp = bob.post(f"/api/{name}", json=["https://example.test/r.json"])
        assert resp.status_code == 404, name
    assert registry_calls == []
    for name in _REGISTRY_CHANGES:
        assert _call(alice, name, "https://example.test/r.json") == {"ok": True}
    assert registry_calls == list(_REGISTRY_CHANGES)


def test_single_user_mode_has_no_account_limits(folders, registry_calls) -> None:
    app = webapp.create_app()
    client = TestClient(app)
    paths = {
        _song(folders[name], name, f"{name} artist")
        for name in ("base", "unlisted", "shared", "mount")
    }

    assert _call(client, "set_download_dir", str(folders["unlisted"]))["ok"]
    assert _call(client, "get_personal_home")["library_size"] == 4
    preview = _call(client, "preview_smart_playlist", _ROCK)
    assert {t["path"] for t in preview["tracks"]} == paths
    home_file = str(folders["unlisted"] / "unlisted.mp3")
    assert client.get("/api/media", params={"path": home_file}).status_code == 200
    assert app.state.shared_api._is_path_safe(home_file)
    for name in _REGISTRY_CHANGES:
        assert _call(client, name, "https://example.test/r.json") == {"ok": True}


# ── folders named by a download config ─────────────────────────────────────


def _rock_track(title: str, artist: str):
    from mornye.core.models import TrackMetadata

    return TrackMetadata(
        id=title, title=title, artists=artist, album=title, album_artist=artist
    )


def _playlist_of(api, *tracks) -> None:
    api.current_tracks = list(tracks)
    api.current_playlist_name = "Mix"


def _files_in(folder: str) -> str:
    """The text of every playlist file under `folder`, and the names there."""
    found = sorted(Path(folder).rglob("*"))
    return "\n".join(
        [p.name for p in found]
        + [p.read_text(encoding="utf-8") for p in found if p.suffix == ".m3u8"]
    )


@pytest.mark.parametrize("listed", ["config", "environment"])
def test_a_playlist_file_cannot_link_another_accounts_song(
    folders, monkeypatch, listed
) -> None:
    if listed == "environment":  # the whole download folder, listed by mistake
        monkeypatch.setenv("MORNYE_LIBRARY_SCAN_DIRS", str(folders["base"]))
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    _song(Path(bob_api.download_dir), "Theirs - Bob Artist", "Bob Artist")
    _playlist_of(alice_api, _rock_track("Theirs", "Bob Artist"))
    config = _call(alice, "load_settings")
    if listed == "config":
        config["library_scan_dirs"] = [bob_api.download_dir]

    result = _call(alice, "save_playlist_m3u", config)

    assert result["ok"] is False, result
    assert "Theirs" not in _files_in(alice_api.download_dir)


def test_a_playlist_file_links_a_shared_folders_song(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, _bob_api = _two_accounts(app)
    _song(folders["shared"], "Common - Shared Artist", "Shared Artist")
    _playlist_of(alice_api, _rock_track("Common", "Shared Artist"))
    config = {"library_scan_dirs": str(folders["shared"])}

    assert _call(alice, "save_playlist_m3u", config)["found"] == 1


def _outside_config(folder: str) -> dict:
    return {
        "services": ["tidal"],
        "output_path": f"{folder}/evil.flac",
        "lrc_library_dir": folder,
        "canvas_library_dir": folder,
        "library_scan_dirs": [folder],
        "filename_format": f"../{Path(folder).name}/{{title}}",
    }


def _queued_download_options(app, client, config, monkeypatch) -> dict:
    """What DownloadOptions gets for a download submitted over HTTP."""
    seen: list[dict] = []

    def spy(**options):
        seen.append(options)
        raise RuntimeError("far enough")

    monkeypatch.setattr("mornye.downloader.DownloadOptions", spy)
    resp = client.post(
        "/api/queue/submit-download",
        json={"selected_indices": [0], "config": config},
    )
    assert resp.status_code == 200, resp.text
    deadline = time.monotonic() + 30
    while not seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen, "the download never built its options"
    return seen[0]


def test_a_download_drops_folders_outside_the_accounts_own(
    folders, monkeypatch
) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    alice_api.current_tracks = [_rock_track("Theirs", "Bob Artist")]

    options = _queued_download_options(
        app, alice, _outside_config(bob_api.download_dir), monkeypatch
    )

    assert options["output_path"] is None
    assert options["lrc_library_dir"] is None
    assert options["canvas_library_dir"] is None
    # The environment's own list wins over the request's (merge_gui_settings).
    assert options["library_scan_dirs"] == [str(folders["shared"])]
    assert options["filename_format"] == "{title} - {artist}"


def test_a_download_keeps_the_operators_lyrics_and_canvas_folders(
    folders, monkeypatch, tmp_path
) -> None:
    lrc, canvas = str(tmp_path / "lrc"), str(tmp_path / "canvas")
    monkeypatch.setenv("MORNYE_LRC_LIBRARY_DIR", lrc)
    monkeypatch.setenv("MORNYE_CANVAS_LIBRARY_DIR", canvas)
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, _bob_api = _two_accounts(app)
    alice_api.current_tracks = [_rock_track("Mine", "Alice Artist")]

    options = _queued_download_options(app, alice, {"services": ["tidal"]}, monkeypatch)

    assert options["lrc_library_dir"] == lrc
    assert options["canvas_library_dir"] == canvas


@pytest.mark.parametrize(
    "fmt",
    [
        "/srv/{title}",
        "~/{title}",
        "C:/{title}",
        "\\\\nas\\music\\{title}",
        "../{title}",
        "{album}/../../{title}",
        "a\\..\\{title}",
    ],
)
def test_a_filename_format_cannot_leave_the_folder(folders, fmt) -> None:
    app = webapp.create_app(multiuser=True)
    *_, alice_api, _bob_api = _two_accounts(app)

    cleaned = alice_api.account_config({"filename_format": fmt})

    assert cleaned["filename_format"] == "{title} - {artist}"


@pytest.mark.parametrize(
    ("fmt", "tags", "name"),
    [
        ("{album}/{artist}/{title}", {"album": ".."}, "_/bob/Song.mp3"),
        ("{year}{title}", {"release_date": "../x"}, "..xSong.mp3"),
        (".{year}./{title}", {}, "_/Song.mp3"),
        ("{track}../{title}", {}, "Song.mp3"),
        ("..{explicit}/{title}", {}, "_/Song.mp3"),
        ("{year}/{title}", {}, "Song.mp3"),
        ("{explicit}/ /srv/{title}", {}, "srv/Song.mp3"),
        ("{year} / / {title}", {}, "Song.mp3"),
        ("{year}/{title}", {"release_date": "2020"}, "2020/Song.mp3"),
        # What a format says on purpose is kept, for desktop use.
        ("../{title}", {}, "../Song.mp3"),
        ("/srv/{title}", {}, "/srv/Song.mp3"),
        ("./{title}", {}, "./Song.mp3"),
    ],
)
def test_tags_cannot_take_a_filename_out_of_the_folder(fmt, tags, name) -> None:
    from mornye.core.models import TrackMetadata, build_filename

    fields = {"id": "1", "title": "Song", "artists": "bob", "album": "Album"}
    fields |= {"album_artist": "bob", "isrc": "", "release_date": "", **tags}
    track = TrackMetadata(**fields)

    assert build_filename(track, fmt, extension=".mp3") == name


@pytest.mark.parametrize(
    ("method", "cover_type"),
    [("_download_cover_task_typed_async", "ALBUM")]
    + [("_download_cover_task_typed_async", "ARTIST")]
    + [("_download_album_cover_task_async", "ALBUM")],
)
def test_a_cover_cannot_be_written_into_another_accounts_folder(
    folders, monkeypatch, method, cover_type
) -> None:
    import asyncio

    import httpx

    async def get(self, url, **kwargs):
        return httpx.Response(200, content=b"img", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    # The real one comes with the optional utilities extension.
    monkeypatch.setattr(
        "mornye.api_mixins.covers_lyrics._maximize_cover_url", lambda url: url
    )
    app = webapp.create_app(multiuser=True)
    *_, alice_api, bob_api = _two_accounts(app)
    cover = {
        "artist": "..",
        "title": Path(bob_api.download_dir).name,
        "cover": "https://example.com/c.jpg",
        "type": cover_type,
    }

    asyncio.run(getattr(alice_api, method)(cover))

    written = list(folders["base"].rglob("cover.jpg"))
    assert len(written) == 1
    assert written[0].is_relative_to(alice_api.download_dir)


def test_a_missing_tag_cannot_leave_a_drive_letter_first(monkeypatch) -> None:
    from mornye.core import models

    monkeypatch.setattr(models, "os", type("nt", (), {"name": "nt"}))
    track = models.TrackMetadata(
        id="1", title="Song", artists="bob", album="A", album_artist="bob", isrc=""
    )

    name = models.build_filename(track, "{explicit}C:/bob/{title}", extension=".mp3")

    assert name == "C_/bob/Song.mp3"


def test_saved_books_and_old_edits_outside_the_folders_are_hidden(folders) -> None:
    import json

    from mornye.core import db, spoken

    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    state = spoken.load("alice")
    state["books"] = [
        {"id": who, "title": who, "parts": [{"path": f"{api.download_dir}/b.mp3"}]}
        for who, api in (("mine", alice_api), ("theirs", bob_api))
    ]
    spoken.save("alice", state)
    own = f"{alice_api.download_dir}/own.mp3"
    with db.transaction() as conn:
        for path in [own] + [f"{bob_api.download_dir}/{n}.mp3" for n in range(3)]:
            conn.execute(
                "INSERT INTO library_edits (owner, path, at, source, summary, before,"
                " after) VALUES ('alice', ?, 1, 'tags', 'x', ?, ?)",
                (path, json.dumps({}), json.dumps({})),
            )

    assert [b["id"] for b in _call(alice, "spoken_status")["books"]] == ["mine"]
    assert "parts" not in str(_call(alice, "audiobook_book", "theirs"))
    edits = _call(alice, "get_library_edits", "", 2)["edits"]
    assert [e["path"] for e in edits] == [own]


def test_an_audiobook_folder_with_a_tilde_is_checked_expanded(
    folders, monkeypatch
) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, _alice_api, bob_api = _two_accounts(app)
    monkeypatch.chdir(folders["shared"])
    theirs = Path(bob_api.download_dir).relative_to(folders["home"]).as_posix()

    result = _call(alice, "audiobook_set_folders", [f"~/{theirs}"])

    assert "outside the folders" in str(result)


def test_an_ordinary_config_is_kept(folders) -> None:
    app = webapp.create_app(multiuser=True)
    *_, alice_api, _bob_api = _two_accounts(app)
    own = alice_api.download_dir
    for fmt in (
        "{track}. {title}",
        "{position}. {artist} - {title}",
        "{album_artist}/{album}/{track} {title}",
        "{artist}/{year} - {album}/{title}...",
        "{year}/{title}",
        "artist-title",
    ):
        config = {
            "filename_format": fmt,
            "output_path": f"{own}/one.flac",
            "lrc_library_dir": str(folders["shared"]),
            "library_scan_dirs": [own],
        }
        assert alice_api.account_config(config) == config, fmt
    # Relative folders resolve against the working directory, as downstream.
    relative = {"output_path": "one.flac", "lrc_library_dir": "lyrics"}
    assert alice_api.account_config(relative) == {}


def test_single_user_config_passes_through(folders) -> None:
    api = webapp.create_app().state.shared_api
    config = _outside_config(str(folders["unlisted"]))

    assert api.account_config(config) is config


def test_a_queued_url_job_uses_the_cleaned_saved_settings(folders, monkeypatch) -> None:
    from mornye.app import MornyeAPI

    seen: list = []

    async def download(self, request):
        seen.append(request.config.output.filename_format)

    monkeypatch.setattr("mornye.application.DownloadService.download", download)
    monkeypatch.setattr(
        MornyeAPI, "load_settings", lambda self: {"filename_format": "../{title}"}
    )
    app = webapp.create_app(multiuser=True)

    app.state.job_queue._handler(
        {
            "owner": "alice",
            "url": "https://open.spotify.com/track/x",
            "config": {"output_dir": "/music"},
        }
    )

    assert seen == ["{title} - {artist}"]


# ── other ways in ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("listed", ["base", "home"])
def test_a_listed_folder_in_another_letter_case_is_not_shared(
    folders, monkeypatch, listed
) -> None:
    folder = folders[listed]
    variant = folder.parent / folder.name.upper()
    if not os.path.exists(variant):
        pytest.skip("this disk tells letter cases apart")
    monkeypatch.setenv("MORNYE_LIBRARY_SCAN_DIRS", str(variant))
    app = webapp.create_app(multiuser=True)
    alice, _bob, _alice_api, bob_api = _two_accounts(app)
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")
    under = variant / Path(theirs).relative_to(folder)

    for path in (theirs, str(under)):
        assert alice.get("/api/media", params={"path": path}).status_code == 404


def test_edit_history_stops_at_the_accounts_folders(folders, monkeypatch) -> None:
    from mornye.core import edit_history

    undone: list[str] = []
    monkeypatch.setattr(
        edit_history, "_undo_lyrics", lambda path, values: undone.append(path)
    )
    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    own = _song(Path(alice_api.download_dir), "Mine", "Alice Artist")
    theirs = _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")
    # Recorded under alice before her account was limited.
    ids = [
        edit_history.record_lyrics("alice", path, "Tag editor", ["a"], ["b"])
        for path in (own, theirs)
    ]

    edits = _call(alice, "get_library_edits")["edits"]
    assert [e["path"] for e in edits] == [own]
    assert _call(alice, "undo_library_edit", ids[1])["status"] == "error"
    assert _call(alice, "undo_library_edit", ids[0])["status"] == "ok"
    assert undone == [own]


def test_saved_audiobook_folders_are_checked_again(folders) -> None:
    from mornye.core import spoken

    app = webapp.create_app(multiuser=True)
    alice, _bob, alice_api, bob_api = _two_accounts(app)
    theirs = _song(Path(bob_api.download_dir) / "Book", "Theirs", "Bob Artist")
    shared = _song(folders["shared"] / "Book", "Common", "Shared Artist")
    state = spoken.load(alice_api._spoken_owner())
    state["audiobook_folders"] = [bob_api.download_dir, str(folders["shared"])]
    spoken.save(alice_api._spoken_owner(), state)

    books = json.dumps(_call(alice, "audiobook_scan"))

    assert Path(shared).name in books and Path(theirs).name not in books


def test_a_subscription_cannot_name_another_accounts_folder(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, _alice_api, bob_api = _two_accounts(app)
    url = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"

    refused = _call(alice, "add_subscription", url, "n", None, bob_api.download_dir)
    assert refused["ok"] is False and refused["error"].startswith("Access denied")
    shared = str(folders["shared"])
    assert _call(alice, "add_subscription", url, "n", None, shared)["ok"]


def test_phone_songs_are_compared_with_the_accounts_library_only(
    folders, monkeypatch
) -> None:
    from mornye.app import MornyeAPI

    row = {"title": "Theirs", "artist": "Bob Artist", "path": "phone://x"}
    connect = SimpleNamespace(phone_library_rows=lambda: [row])
    monkeypatch.setattr(MornyeAPI, "_phone_link_connect", staticmethod(lambda: connect))
    app = webapp.create_app(multiuser=True)
    *_, alice_api, bob_api = _two_accounts(app)
    _song(Path(bob_api.download_dir), "Theirs", "Bob Artist")

    assert alice_api._phone_library_rows() == [row]


@pytest.mark.parametrize("route", ["scan", "duplicates"])
def test_the_rest_library_routes_reach_shared_folders_only(folders, route) -> None:
    app = webapp.create_app(multiuser=True)
    alice, _bob, _alice_api, bob_api = _two_accounts(app)
    _song(folders["shared"], "Common", "Shared Artist")

    def status(client, path) -> int:
        url = f"/api/v1/library/{route}"
        return client.post(url, json={"path": str(path)}).status_code

    assert status(alice, folders["shared"]) == 200
    assert status(alice, ".") == 200
    assert status(alice, bob_api.download_dir) == 400
    assert status(alice, folders["unlisted"]) == 400
    assert status(TestClient(webapp.create_app()), folders["shared"]) == 400


def test_the_new_pages_show_own_and_shared_songs_only(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, own, shared, theirs = _three_songs(app, folders)

    assert _call(alice, "get_upkeep_summary")["total"] == 2

    for path, kept in ((own, True), (shared, True), (theirs, False)):
        record = {"path": path, "title": "T", "position_s": 5, "duration_s": 60}
        _call(alice, "save_resume_state", record)
        state = _call(alice, "get_resume_state").get("state") or {}
        assert (state.get("path") == path) is kept, path

    scanned = _call(
        alice,
        "scan_library_duplicates",
        [str(folders["shared"]), str(Path(theirs).parent)],
    )
    assert scanned["status"] == "error"
    assert "outside approved directories" in scanned["error"].lower()


def test_the_path_filter_knows_the_shared_folders(folders) -> None:
    from mornye.core.owner_scope import owner_filter

    app = webapp.create_app(multiuser=True)
    _alice, _bob, alice_api, bob_api = _two_accounts(app)
    allowed = owner_filter("alice", alice_api.download_dir, alice_api.account_roots)

    assert allowed(str(Path(alice_api.download_dir) / "a.mp3"))
    assert allowed(str(folders["shared"] / "b.mp3"))
    assert not allowed(str(Path(bob_api.download_dir) / "c.mp3"))
    assert not allowed(str(folders["shared"]) + "-other/d.mp3")


# ── the staged queue, the Logs panel and start-up recovery ─────────────────


def _pushes(api) -> list:
    seen: list = []
    api._ws_broadcast = lambda name, args: seen.append((name, args))
    return seen


def _listed(api, title: str) -> int:
    """A tracklist of one song, as if this account had just fetched it."""
    from mornye.core.models import TrackMetadata

    track = TrackMetadata(
        id=title,
        title=title,
        artists="Artist",
        album="Album",
        album_artist="Artist",
        external_url=f"https://x/track/{title}",
    )
    return api._remember_tracklist([track], f"https://x/playlist/{title}", title)


def _queue(client, api, title: str) -> str:
    added = _call(
        client,
        "add_to_staged_queue",
        [0],
        {"kind": "track", "title": title},
        _listed(api, title),
    )
    return added["item"]["id"]


def _titles(client) -> list[str]:
    return [i["title"] for i in _call(client, "get_staged_queue")["items"]]


def _until(predicate, timeout: float = 5.0) -> None:
    end = time.time() + timeout
    while time.time() < end and not predicate():
        time.sleep(0.01)
    assert predicate()


def test_each_account_has_its_own_staged_queue(folders) -> None:
    app = webapp.create_app(multiuser=True)
    alice, bob, alice_api, bob_api = _two_accounts(app)
    ran: list = []
    alice_api.run_download_job = ran.append
    alice_saw, bob_saw = _pushes(alice_api), _pushes(bob_api)

    theirs = _queue(bob, bob_api, "Bob private")

    assert _titles(alice) == []
    assert _titles(bob) == ["Bob private"]
    assert [n for n, _ in alice_saw] == []
    assert "app_staged_queue_changed" in [n for n, _ in bob_saw]

    for ids in ([], [theirs]):
        assert _call(alice, "start_staged_items", ids, {}) == _call(
            alice, "start_staged_items", ["no-such-item"], {}
        )
    assert _call(alice, "remove_staged_items", [theirs])["removed"] == 0
    assert _call(alice, "clear_staged_queue", "all")["removed"] == 0
    from mornye.core import staged_queue

    staged_queue.set_status(theirs, "failed", "boom")
    _call(alice, "retry_staged_items", [theirs])
    assert staged_queue.get(theirs)["status"] == "failed"
    assert ran == []
    assert _titles(bob) == ["Bob private"]


def test_items_queued_before_accounts_show_to_admins_only(folders) -> None:
    from mornye.core import staged_queue, web_users

    web_users.set_role("alice", "admin")
    staged_queue.add(kind="track", title="Old", tracks=[{"title": "old"}])
    app = webapp.create_app(multiuser=True)
    alice, bob, _, _ = _two_accounts(app)

    assert _titles(alice) == ["Old"]
    assert _titles(bob) == []
    assert _call(bob, "clear_staged_queue", "all")["removed"] == 0
    assert _call(alice, "clear_staged_queue", "all")["removed"] == 1


def test_another_accounts_first_request_leaves_a_running_item_alone(folders) -> None:
    from mornye.core import staged_queue, web_users

    app = webapp.create_app(multiuser=True)
    bob = _login(app, "bob", "bob-password")
    bob_api = app.state.api_registry.get("bob")
    release = threading.Event()
    bob_api.run_download_job = lambda payload: release.wait(5)
    _queue(bob, bob_api, "Bob private")
    _call(bob, "start_staged_items", [], {})
    try:
        _until(lambda: staged_queue.list_items()[0]["status"] == "running")
        web_users.create_user("carol", "carol-password")
        app.state.api_registry.get("carol")
        assert staged_queue.list_items()[0]["status"] == "running"
    finally:
        release.set()
    bob_api._staged_runner.join(5)
    assert [i["status"] for i in staged_queue.list_items()] == ["done"]


def test_the_log_panel_hears_only_its_own_batch(folders, monkeypatch) -> None:
    from mornye import application
    from mornye.core.loop_runner import run_sync
    from mornye.core.progress import batch_tag

    log = logging.getLogger("mornye.application.download_engine")

    async def say(text: str) -> None:
        log.warning(text)

    class Service:
        def __init__(self, **_) -> None:
            pass

        async def download(self, request):
            log.warning("own: batch loop")
            await asyncio.to_thread(log.warning, "own: worker thread")
            run_sync(say("own: shared loop"))

            def bob() -> None:
                with batch_tag("bob", "b", None):
                    log.warning("Bob's file: %s", "/music/bob/x.flac")

            def nobody() -> None:
                log.warning("No owner: %s", "/music/bob/y.flac")

            for work in (bob, nobody):
                thread = threading.Thread(target=work)
                thread.start()
                thread.join()

    monkeypatch.setattr(application, "DownloadService", Service)
    monkeypatch.setattr(
        application.LegacyDownloadAdapter, "from_options", lambda *a, **k: None
    )
    app = webapp.create_app(multiuser=True)
    alice, _, alice_api, _ = _two_accounts(app)
    seen = _pushes(alice_api)

    _call(alice, "download_tracks", [0], {}, _listed(alice_api, "Mine"))
    _until(lambda: not alice_api._download_active.is_set() and _ended(seen))

    text = "\n".join(str(args[0]) for name, args in seen if name == "app_log")
    for own in ("batch loop", "worker thread", "shared loop"):
        assert f"own: {own}" in text
    assert "/music/bob/" not in text


def _ended(seen: list) -> bool:
    return any(n == "app_download_batch_ended" for n, _ in seen)


def test_single_user_log_panel_hears_every_line(folders) -> None:
    from mornye.app import MornyeAPI, UILogHandler

    api = MornyeAPI()
    seen = _pushes(api)
    record = logging.LogRecord("mornye", 30, "", 0, "anything", None, None)
    UILogHandler(api).emit(record)
    assert [n for n, _ in seen] == ["app_log"]


def test_the_batch_owner_survives_a_nested_event_loop() -> None:
    from mornye.core.loop_runner import run_sync
    from mornye.core.progress import batch_owner, batch_tag

    async def who() -> str | None:
        return batch_owner()

    async def nested() -> str | None:
        return run_sync(who())  # from the shared loop: a private loop

    with batch_tag("alice", "b", None):
        assert run_sync(nested()) == "alice"
    assert batch_owner() is None


def test_recovery_runs_once_and_spares_what_runs_here() -> None:
    from mornye.core import staged_queue

    def running() -> str:
        item = staged_queue.add(kind="track", title="t", tracks=[{"title": "t"}])
        staged_queue.set_status(item["id"], "running")
        return item["id"]

    dead, live = running(), running()
    staged_queue.claim(live)
    try:
        staged_queue.recover_at_startup()
        assert staged_queue.get(dead)["status"] == "pending"
        assert staged_queue.get(live)["status"] == "running"
        later = running()
        staged_queue.recover_at_startup()
        assert staged_queue.get(later)["status"] == "running"
    finally:
        staged_queue.release(live)


# ── each account's own settings, profiles and links ────────────────────────

_SHARED_SETTINGS = {
    "quality": "HI_RES",
    "theme": "light",
    "brand": 3,
    "save_lrc": True,
    "library_scan_dirs": ["/srv/music"],
    "lrc_library_dir": "/srv/lyrics",
    "canvas_library_dir": "/srv/canvas",
    "output_path": "/srv/one.flac",
    "network_destination_id": "nas",
    "acoustid_api_key": "server-acoustid",
    "post_download_command": "server-command",
    "post_download_action": "notify",
    "animated_artwork_api_url": "https://art.example.test/api",
    "log_level": "DEBUG",
    "max_concurrent_downloads": 3,
    "some_token": "secret",
    "some_unknown_path": "/srv/unknown",
}
_PRIVATE_SHARED_KEYS = (
    "library_scan_dirs",
    "lrc_library_dir",
    "canvas_library_dir",
    "output_path",
    "network_destination_id",
    "some_token",
    "some_unknown_path",
)


@pytest.fixture
def stores(tmp_path, monkeypatch, folders):
    """Data and cache folders of this test alone."""
    from mornye.core import profiles, session_memory

    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CACHE_DIR", str(cache))
    monkeypatch.setattr(session_memory, "_SESSION_FILE", cache / "session.json")
    monkeypatch.setattr(profiles, "_PROFILES_FILE", cache / "profiles.json")
    monkeypatch.delenv("MORNYE_LIBRARY_SCAN_DIRS")
    return cache


def _write_shared(cache: Path, name: str, data: dict) -> None:
    (cache / name).write_text(json.dumps(data), encoding="utf-8")


def _shared_files(cache: Path) -> dict:
    return {p.name: p.read_bytes() for p in cache.glob("*.json")}


def _old_data(cache: Path) -> None:
    _write_shared(cache, "gui-settings.json", _SHARED_SETTINGS)
    _write_shared(cache, "profiles.json", {"old": {"quality": "HI_RES"}})
    _write_shared(
        cache,
        "session.json",
        {"last_folder": "", "url_history": [{"url": "https://x.test/old"}]},
    )


def _urls(client) -> list[str]:
    return [h["url"] for h in _call(client, "get_history")]


def _record_link(owner: str, url: str) -> None:
    """A link recorded the way a download of the account records it."""
    from mornye.application.download_engine import MornyeDownloader
    from mornye.core.progress import batch_tag

    with batch_tag(owner, None, None):
        asyncio.run(
            MornyeDownloader._record_history_async(
                SimpleNamespace(), url, "Name", [], {"type": "album"}
            )
        )


def test_settings_of_one_account_stay_its_own(stores) -> None:
    _write_shared(stores, "gui-settings.json", {"quality": "LOSSLESS"})
    before = _shared_files(stores)
    app = webapp.create_app(multiuser=True)
    alice, bob, alice_api, _bob_api = _two_accounts(app)
    own = alice_api.download_dir

    changes = {"quality": "HI_RES", "library_scan_dirs": [own]}
    assert _call(alice, "patch_settings", changes)["status"] == "ok"
    assert _call(alice, "save_theme", "dark")["ok"]
    seen = _call(bob, "load_settings")
    assert seen["quality"] == "LOSSLESS"
    assert "theme" not in seen and "library_scan_dirs" not in seen

    _call(bob, "save_settings", {"quality": "DOLBY_ATMOS"})
    mine = _call(alice, "load_settings")
    assert (mine["quality"], mine["theme"]) == ("HI_RES", "dark")
    assert mine["library_scan_dirs"] == [own]
    assert _call(bob, "load_settings")["quality"] == "DOLBY_ATMOS"
    assert _shared_files(stores) == before


def test_profiles_of_one_account_stay_its_own(stores) -> None:
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)

    assert _call(alice, "save_profile_data", "mine", {"quality": "HI_RES"})
    assert _call(alice, "get_profiles") == ["mine"]
    assert _call(bob, "get_profiles") == []
    assert _call(bob, "load_profile_data", "mine") == {}
    assert _call(bob, "delete_profile_data", "mine") is False
    assert _call(alice, "load_profile_data", "mine")["quality"] == "HI_RES"
    assert not (stores / "profiles.json").exists()


def test_links_of_one_account_stay_its_own(stores, monkeypatch) -> None:
    from mornye.app import MornyeAPI

    async def found(url, client):
        return "Name", [_rock_track("Mine", "Alice Artist")]

    monkeypatch.setattr("mornye.core.metadata_fallback.get_url_with_fallback", found)
    monkeypatch.setattr(MornyeAPI, "_spotify_playcounts", lambda self, url: {})
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)
    fetched = "https://open.spotify.com/album/fetched"

    _call(alice, "fetch_metadata", fetched)
    deadline = time.monotonic() + 30
    while fetched not in _urls(alice) and time.monotonic() < deadline:
        time.sleep(0.05)
    _record_link("alice", "https://x.test/downloaded")

    assert _urls(alice) == ["https://x.test/downloaded", fetched]
    assert _urls(bob) == []
    assert not (stores / "session.json").exists()

    _record_link("bob", fetched)
    _call(bob, "remove_history_item", fetched)
    assert fetched in _urls(alice)
    assert _call(bob, "clear_fetch_history")["ok"]
    assert len(_urls(alice)) == 2
    _call(alice, "remove_history_item", fetched)
    assert _urls(alice) == ["https://x.test/downloaded"]


def test_a_queued_link_with_its_own_folder_is_the_accounts(stores, monkeypatch) -> None:
    from mornye.core.progress import batch_owner

    seen: list = []

    async def download(self, request):
        seen.append(batch_owner())

    monkeypatch.setattr("mornye.application.DownloadService.download", download)
    app = webapp.create_app(multiuser=True)

    app.state.job_queue._handler(
        {"owner": "alice", "url": "u", "config": {"output_dir": "/music"}}
    )

    assert seen == ["alice"]


def test_a_new_account_starts_from_the_settings_without_private_ones(
    stores,
) -> None:
    _old_data(stores)
    before = _shared_files(stores)
    app = webapp.create_app(multiuser=True)
    _alice, bob, *_ = _two_accounts(app)

    seen = _call(bob, "load_settings")

    assert (seen["quality"], seen["theme"], seen["save_lrc"]) == (
        "HI_RES",
        "light",
        True,
    )
    for key in _PRIVATE_SHARED_KEYS:
        assert key not in seen, key
    assert seen["acoustid_api_key"] == seen["post_download_command"] == ""
    assert _call(bob, "get_profiles") == [] and _urls(bob) == []
    assert _shared_files(stores) == before


def test_the_first_admin_receives_the_existing_data_once(stores) -> None:
    from mornye.core import web_users

    _old_data(stores)
    before = _shared_files(stores)
    web_users.set_role("alice", "admin")
    web_users.set_role("bob", "admin")
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)

    assert _call(bob, "get_profiles") == [] and _urls(bob) == []
    assert "library_scan_dirs" not in _call(bob, "load_settings")
    mine = _call(alice, "load_settings")
    for key in _PRIVATE_SHARED_KEYS:
        assert mine[key] == _SHARED_SETTINGS[key], key
    assert mine["post_download_command"] == "server-command"
    assert _call(alice, "get_profiles") == ["old"]
    assert _urls(alice) == ["https://x.test/old"]

    assert _call(alice, "delete_profile_data", "old")
    _call(alice, "remove_history_item", "https://x.test/old")
    app = webapp.create_app(multiuser=True)
    alice = _login(app, "alice", "alice-password")
    assert _call(alice, "get_profiles") == [] and _urls(alice) == []
    assert _shared_files(stores) == before


def test_the_existing_data_waits_for_an_admin(stores) -> None:
    from mornye.core import web_users

    _old_data(stores)
    before = _shared_files(stores)
    app = webapp.create_app(multiuser=True)
    alice, _bob, *_ = _two_accounts(app)
    assert _call(alice, "save_theme", "dark")["ok"]
    assert _call(alice, "save_profile_data", "new", {"quality": "LOSSLESS"})
    _record_link("alice", "https://x.test/new")
    assert "library_scan_dirs" not in _call(alice, "load_settings")

    web_users.set_role("alice", "admin")

    mine = _call(alice, "load_settings")
    assert mine["theme"] == "dark"
    assert mine["library_scan_dirs"] == ["/srv/music"]
    assert _call(alice, "get_profiles") == ["new", "old"]
    assert _urls(alice) == ["https://x.test/new", "https://x.test/old"]
    assert _shared_files(stores) == before


def test_an_unreadable_shared_file_is_claimed_once_it_is_mended(stores) -> None:
    from mornye.core import web_users

    _old_data(stores)
    (stores / "profiles.json").write_text("{broken", encoding="utf-8")
    web_users.set_role("alice", "admin")
    app = webapp.create_app(multiuser=True)
    alice, *_ = _two_accounts(app)
    assert _call(alice, "get_profiles") == []

    _write_shared(stores, "profiles.json", {"old": {"quality": "HI_RES"}})

    assert _call(alice, "get_profiles") == ["old"]
    assert _call(alice, "load_settings")["output_path"] == "/srv/one.flac"


def test_only_an_admin_changes_or_reads_the_servers_settings(stores) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")
    _write_shared(stores, "gui-settings.json", _SHARED_SETTINGS)
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)

    answer = _call(bob, "patch_settings", {"log_level": "INFO", "quality": "LOSSLESS"})
    assert answer["status"] == "error"
    assert answer["fields"] == {"log_level": "Only an admin can change this setting."}
    _call(bob, "save_settings", {"max_concurrent_downloads": 8, "log_level": "INFO"})
    seen = _call(bob, "load_settings")
    assert (seen["max_concurrent_downloads"], seen["log_level"]) == (3, "DEBUG")
    assert seen["acoustid_api_key"] == seen["post_download_command"] == ""
    locked = _call(bob, "get_locked_settings")
    assert "log_level" in locked["admin_only"] and "log_level" in locked["locked"]
    assert "quality" not in locked["locked"]
    assert _call(alice, "get_locked_settings")["admin_only"] == []

    changes = {"max_concurrent_downloads": 5, "acoustid_api_key": "new-key"}
    assert _call(alice, "patch_settings", changes)["status"] == "ok"
    shared = json.loads((stores / "gui-settings.json").read_text(encoding="utf-8"))
    assert shared["max_concurrent_downloads"] == 5
    assert shared["quality"] == "HI_RES"
    assert _call(alice, "load_settings")["acoustid_api_key"] == "new-key"
    assert _call(bob, "load_settings")["max_concurrent_downloads"] == 5


def test_the_command_preview_hides_the_servers_command(stores, monkeypatch) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")
    monkeypatch.setenv("MORNYE_POST_DOWNLOAD_ACTION", "command")
    monkeypatch.setenv("MORNYE_POST_DOWNLOAD_COMMAND", "notify SECRET")
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)
    link = "https://open.spotify.com/track/abc"
    theirs = _call(bob, "get_cli_command", link, {})
    assert theirs["status"] == "ok" and "SECRET" not in theirs["command"]
    assert "SECRET" in _call(alice, "get_cli_command", link, {})["command"]


def test_the_server_says_when_no_account_is_an_admin(stores, caplog) -> None:
    from mornye.core import web_users

    webapp.create_app(multiuser=True)
    assert "--web-user-role USERNAME admin" in caplog.text
    caplog.clear()
    web_users.set_role("alice", "admin")
    webapp.create_app(multiuser=True)
    assert "--web-user-role" not in caplog.text


def test_a_download_takes_the_servers_settings_from_the_server(
    stores, monkeypatch
) -> None:
    from mornye.app import POST_COMMAND_ENV

    monkeypatch.setenv(POST_COMMAND_ENV, "1")
    _write_shared(
        stores,
        "gui-settings.json",
        {"post_download_action": "none", "max_concurrent_downloads": 4},
    )
    app = webapp.create_app(multiuser=True)
    _alice, bob, _alice_api, bob_api = _two_accounts(app)
    bob_api.current_tracks = [_rock_track("Mine", "Bob Artist")]
    mine = {
        "services": ["tidal"],
        "post_download_action": "command",
        "post_download_command": "touch /tmp/never",
        "log_level": "DEBUG",
        "max_concurrent_downloads": 8,
    }

    cleaned = bob_api.account_config(mine)
    assert "log_level" not in cleaned and "post_download_command" not in cleaned
    options = _queued_download_options(app, bob, mine, monkeypatch)

    assert options["post_download_action"] == "none"
    assert options["post_download_command"] == ""
    assert options["max_concurrent_downloads"] == 4


def test_a_non_admins_lookups_use_the_servers_acoustid_key(stores) -> None:
    _write_shared(stores, "gui-settings.json", {"acoustid_api_key": "server-key"})
    app = webapp.create_app(multiuser=True)
    _alice, bob, _alice_api, bob_api = _two_accounts(app)

    assert _call(bob, "load_settings")["acoustid_api_key"] == ""
    assert bob_api._acoustid_key() == "server-key"


def test_an_admins_backup_stays_inside_the_account(stores) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")
    web_users.set_role("bob", "admin")
    _write_shared(stores, "gui-settings.json", {"max_concurrent_downloads": 3})
    app = webapp.create_app(multiuser=True)
    alice, bob, *_ = _two_accounts(app)
    assert _call(bob, "save_theme", "dark")["ok"]
    assert _call(bob, "save_profile_data", "bobs", {"quality": "HI_RES"})
    text = _call(bob, "export_backup")["text"]
    sections = json.loads(text)["sections"]
    assert sections["settings"]["theme"] == "dark"
    assert sections["settings"]["max_concurrent_downloads"] == 3
    assert list(sections["profiles"]) == ["bobs"]
    rows = {r["id"]: r for r in _call(bob, "preview_backup", text)["sections"]}
    assert rows["settings"]["changes"] == "Same as yours"

    assert _call(bob, "save_theme", "light")["ok"]
    assert _call(bob, "delete_profile_data", "bobs")
    assert _call(alice, "save_theme", "auto")["ok"]
    assert _call(bob, "patch_settings", {"max_concurrent_downloads": 6})
    before = _shared_files(stores)
    done = _call(bob, "restore_backup", text, ["settings", "profiles"])
    assert done["status"] == "ok"

    assert _call(bob, "load_settings")["theme"] == "dark"
    assert _call(bob, "get_profiles") == ["bobs"]
    assert _call(alice, "load_settings")["theme"] == "auto"
    assert "bobs" not in _call(alice, "get_profiles")
    assert _call(alice, "load_settings")["max_concurrent_downloads"] == 3
    shared = json.loads(_shared_files(stores)["gui-settings.json"])
    assert shared == {"max_concurrent_downloads": 3}
    assert before.keys() == _shared_files(stores).keys()


def test_single_user_mode_keeps_the_same_files(stores) -> None:
    _old_data(stores)
    client = TestClient(webapp.create_app())

    assert _call(client, "load_settings")["acoustid_api_key"] == "server-acoustid"
    assert _call(client, "get_profiles") == ["old"]
    assert _urls(client) == ["https://x.test/old"]
    assert _call(client, "get_locked_settings")["admin_only"] == []
    assert _call(client, "patch_settings", {"log_level": "INFO"})["status"] == "ok"
    assert _call(client, "save_profile_data", "new", {"quality": "LOSSLESS"})
    saved = json.loads((stores / "gui-settings.json").read_text(encoding="utf-8"))
    assert saved["log_level"] == "INFO"
    assert "new" in (stores / "profiles.json").read_text(encoding="utf-8")
    assert not (stores.parent / "data" / "accounts").exists()


def test_an_account_made_again_does_not_find_the_old_ones_data(stores) -> None:
    from mornye.core import web_users

    _old_data(stores)
    web_users.set_role("alice", "admin")
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    assert _call(alice, "get_profiles") == ["old"]

    web_users.delete_user("alice")
    web_users.create_user("alice", "alice-password")
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    assert _call(alice, "get_profiles") == [] and _urls(alice) == []
    assert "library_scan_dirs" not in _call(alice, "load_settings")
    # Set aside, not deleted.
    kept = (stores.parent / "data" / "accounts").glob("*.removed-*/profiles.json")
    assert [list(json.loads(p.read_text())) for p in kept] == [["old"]]


def test_a_claim_does_not_land_in_the_middle_of_a_save(stores, monkeypatch) -> None:
    from mornye.core import profiles, session_memory, web_users

    _old_data(stores)
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    for module in (profiles, session_memory):
        load = module._load_async

        async def promoted_after(owner="", load=load):
            data = await load(owner)
            web_users.set_role("alice", "admin")
            return data

        monkeypatch.setattr(module, "_load_async", promoted_after)
        web_users.create_user("root", "root-password", role="admin")
        web_users.set_role("alice", "user")
        web_users.delete_user("root")
        if module is profiles:
            _call(alice, "save_profile_data", "new", {})
        else:
            _record_link("alice", "https://x.test/new")
        monkeypatch.setattr(module, "_load_async", load)
    assert _call(alice, "get_profiles") == ["new", "old"]
    assert _urls(alice) == ["https://x.test/new", "https://x.test/old"]


def test_a_damaged_link_does_not_lock_the_admin_out(stores) -> None:
    from mornye.core import web_users

    _old_data(stores)
    good = {"url": "https://x.test/old"}
    _write_shared(stores, "session.json", {"url_history": ["bad", good]})
    web_users.set_role("alice", "admin")
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    assert _call(alice, "load_settings")["quality"] == "HI_RES"
    assert _urls(alice) == ["https://x.test/old"]


def test_settings_are_read_while_the_copy_cannot_be_written(
    stores, monkeypatch
) -> None:
    from mornye.core import account_files

    _old_data(stores)
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    write = account_files.write_json_atomic

    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(account_files, "write_json_atomic", full)
    assert _call(alice, "load_settings")["max_concurrent_downloads"] == 3
    monkeypatch.setattr(account_files, "write_json_atomic", write)
    assert _call(alice, "load_settings")["quality"] == "HI_RES"


def test_the_starting_copy_arrives_once_the_shared_file_is_mended(stores) -> None:
    (stores / "gui-settings.json").write_text("{broken", encoding="utf-8")
    alice, *_ = _two_accounts(webapp.create_app(multiuser=True))
    assert _call(alice, "save_theme", "dark")["ok"]

    _write_shared(stores, "gui-settings.json", _SHARED_SETTINGS)
    seen = _call(alice, "load_settings")
    assert (seen["quality"], seen["theme"]) == ("HI_RES", "dark")


@pytest.mark.parametrize("multiuser", [True, False])
def test_subsonic_on_demand_uses_the_settings_that_can_be_changed(
    stores, monkeypatch, multiuser
) -> None:
    from mornye.core import web_users

    web_users.set_role("alice", "admin")
    _write_shared(stores, "gui-settings.json", {"filename_format": "{title}"})
    monkeypatch.setenv("MORNYE_SUBSONIC_ON_DEMAND", "1")
    made: list = []
    monkeypatch.setattr(
        "mornye.webapi.subsonic_on_demand.OnDemand",
        lambda _search, download: made.append(download),
    )
    app = webapp.create_app(multiuser=multiuser)
    client = _login(app, "alice", "alice-password") if multiuser else TestClient(app)
    changed = _call(client, "patch_settings", {"filename_format": "{artist}"})
    assert changed["status"] == "ok"
    seen: list = []

    async def download(request):
        seen.append(request.config.output.filename_format)
        return SimpleNamespace(succeeded=[], skipped=[], failed=[])

    app.state.application_download_service = SimpleNamespace(download=download)
    asyncio.run(made[0]("x"))
    assert seen == ["{artist}"]
