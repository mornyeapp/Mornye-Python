"""The backend pieces the new GUI screens call: resume, setup, list against
library, list import choices, upkeep and one-key settings saves."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mornye.api_mixins import setup
from mornye.app import MornyeAPI
from mornye.application.download_engine import DownloadOptions
from mornye.core import csv_source, db, player_library
from mornye.core.models import TrackMetadata
from mornye.downloader import MornyeDownloader
from tests.application_download_capture import capture_service


@pytest.fixture(autouse=True)
def _isolated_user_files(tmp_path, monkeypatch):
    """Settings and registries: never the developer's own."""
    from mornye.core import history, network_destinations, session_memory
    from mornye.extensions import registry_config

    monkeypatch.setenv("MORNYE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(registry_config, "CONFIG_FILE", tmp_path / "registries.json")
    monkeypatch.setattr(registry_config, "ENV_FILES_TO_CHECK", ())
    # Fixed at import: without this, setup sees the developer's own traces.
    monkeypatch.setattr(
        network_destinations.DESTINATIONS, "path", tmp_path / "destinations.json"
    )
    monkeypatch.setattr(session_memory, "_SESSION_FILE", tmp_path / "session.json")
    monkeypatch.setattr(history, "LEGACY_FILE", tmp_path / "recent-fetches.json")
    for name in list(os.environ):
        if name.startswith("MORNYE_") and name not in (
            "MORNYE_CACHE_DIR",
            "MORNYE_DB_PATH",
            "MORNYE_EXT_DIR",
            "MORNYE_ENRICH_EXTENSIONS",
            "MORNYE_TUI_THEME_FILE",
            "MORNYE_EXT_STORAGE_NO_KEYRING",
        ):
            monkeypatch.delenv(name)
    # Settings, link identity and the rest of ~/.mornye.
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))


def _api(tmp_path: Path, owner: str = "") -> Any:
    api = cast(Any, MornyeAPI())
    api.owner = owner
    api.download_dir = str(tmp_path / (owner or "music"))
    Path(api.download_dir).mkdir(parents=True, exist_ok=True)
    api.pushed = []
    api._push = lambda name, *args: api.pushed.append((name, args))
    return api


def _song(folder: str, name: str, **row) -> str:
    """A file and its library row."""
    path = Path(folder) / f"{name}.flac"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    st = path.stat()
    base = {
        "path": str(path),
        "title": name,
        "artist": "Artist",
        "album": "Album",
        "duration_s": 200,
        "lossless": True,
    }
    player_library.store([(str(path), st.st_mtime_ns, st.st_size, {**base, **row})])
    return str(path)


def _wait_for_threads(before: set) -> None:
    for thread in set(threading.enumerate()) - before:
        while thread.ident is None:  # listed, but still starting
            time.sleep(0.01)
        thread.join(10)


# ── resume ──────────────────────────────────────────────────────────────


def test_resume_is_kept_bounded_and_cleared(tmp_path):
    api = _api(tmp_path)
    path = _song(api.download_dir, "one")

    saved = api.save_resume_state(
        {"path": path, "title": "T" * 900, "position_s": 500, "duration_s": 200}
    )

    assert saved == {"status": "ok", "saved": True}
    state = api.get_resume_state()["state"]
    assert state["position_s"] == 200 and len(state["title"]) == 500
    api.clear_listening_record()
    assert api.get_resume_state() == {"status": "ok", "state": None}


@pytest.mark.parametrize("path", [None, "", 7, "smb://nas/a.flac", "https://x/y"])
def test_resume_ignores_records_without_a_local_path(tmp_path, path):
    assert _api(tmp_path).save_resume_state({"path": path})["saved"] is False


def test_resume_is_null_for_a_missing_or_foreign_file(tmp_path):
    alice, bob = _api(tmp_path, "alice"), _api(tmp_path, "bob")
    theirs = _song(bob.download_dir, "theirs")

    alice.save_resume_state({"path": theirs})
    bob.save_resume_state({"path": theirs})

    assert alice.get_resume_state()["state"] is None
    assert bob.get_resume_state()["state"]["path"] == theirs
    os.remove(theirs)
    assert bob.get_resume_state()["state"] is None


# ── setup ───────────────────────────────────────────────────────────────


def test_a_new_install_needs_setup_until_it_is_finished(tmp_path):
    api = _api(tmp_path)
    api.save_accent("amber")  # written by the page on its own

    first = api.get_setup_state()
    assert first["needed"] and first["can_choose_folder"] and first["can_add_source"]
    assert first["has_source"] is False

    # What the setup screen writes does not end it.
    api.patch_settings({"quality": "HI_RES_LOSSLESS"})
    assert api.get_setup_state()["needed"] is True
    api.finish_setup()
    assert api.get_setup_state()["needed"] is False


@pytest.mark.parametrize("sign", ["settings", "library", "listening", "playlist"])
def test_an_existing_user_is_not_sent_to_setup(tmp_path, sign):
    api = _api(tmp_path)
    if sign == "settings":
        api.save_settings({"quality": "LOSSLESS"})
    elif sign == "library":
        _song(api.download_dir, "one")
    elif sign == "listening":
        api.record_listening({"title": "a", "artist": "b", "ms": 1000})
    else:
        api.create_player_playlist("Mine")

    assert api.get_setup_state()["needed"] is False
    assert db.get_meta("setup_done:") == "1"


def test_another_accounts_songs_are_no_sign_of_use(tmp_path):
    bob = _api(tmp_path, "bob")
    _song(bob.download_dir, "theirs")

    state = _api(tmp_path, "alice").get_setup_state()

    assert state["needed"] is True
    assert state["can_choose_folder"] is False and state["can_add_source"] is False


def test_the_chosen_folder_survives_a_restart(tmp_path, monkeypatch):
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    _api(tmp_path).set_download_dir(str(chosen))

    api = cast(Any, MornyeAPI())
    default = api.download_dir
    api._restore_download_dir()
    assert api.download_dir == str(chosen)

    monkeypatch.setenv("MORNYE_DOWNLOAD_DIR", str(tmp_path / "env"))
    api.download_dir = default
    api._restore_download_dir()
    assert api.download_dir == default

    monkeypatch.delenv("MORNYE_DOWNLOAD_DIR")
    chosen.rmdir()
    api._restore_download_dir()
    assert api.download_dir == default
    assert db.loads(db.get_meta("download_dir"))["path"] == str(chosen)


def test_web_restores_the_folder_only_in_single_user_mode(tmp_path):
    webapp = pytest.importorskip("mornye.webapp")
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    db.set_meta("download_dir", db.dumps({"path": str(chosen), "mount": False}))

    assert webapp.create_app().state.shared_api.download_dir == str(chosen)
    assert webapp.create_app(multiuser=True).state.shared_api.download_dir != str(
        chosen
    )


def test_an_account_never_saves_the_folder(tmp_path):
    api = _api(tmp_path, "alice")
    api.set_download_dir(api.download_dir)
    assert db.get_meta("download_dir") is None


# ── list against library ────────────────────────────────────────────────


def _listed(*titles: str) -> list[TrackMetadata]:
    return [
        TrackMetadata(
            id=t, title=t, artists="Artist", album="Album", album_artist="Artist"
        )
        for t in titles
    ]


def test_match_list_library(tmp_path):
    api = _api(tmp_path)
    list_id = api._remember_tracklist(_listed("one", "two", "gone"), "u", "Mix")
    assert api.match_list_library(list_id)["scanned"] is False

    _song(api.download_dir, "one")
    os.remove(_song(api.download_dir, "gone"))
    db.reset_for_tests()

    assert api.match_list_library(list_id) == {
        "status": "ok",
        "scanned": True,
        "total": 3,
        "owned": [0],
        "missing": [1, 2],
    }
    assert api.match_list_library(999)["status"] == "error"


def test_match_list_library_ignores_other_accounts(tmp_path):
    bob, alice = _api(tmp_path, "bob"), _api(tmp_path, "alice")
    _song(bob.download_dir, "one")
    list_id = alice._remember_tracklist(_listed("one"), "u", "")

    result = alice.match_list_library(list_id)

    assert result["scanned"] is False and result["missing"] == [0]


def test_a_partial_playlist_keeps_its_folder_only_when_asked(tmp_path):
    api = _api(tmp_path)
    context = (_listed("one", "two"), "u", "Mix")

    plain = api._download_job_payload([1], {}, context)
    kept = api._download_job_payload([1], {"keep_playlist_folder": True}, context)
    whole = api._download_job_payload([0, 1], {"keep_playlist_folder": True}, context)

    assert "playlist_name" not in plain and "playlist_tracks" not in plain
    assert kept["playlist_name"] == "Mix"
    assert [t["title"] for t in kept["playlist_tracks"]] == ["one", "two"]
    assert "playlist_name" not in whole


# ── list import ─────────────────────────────────────────────────────────


def _hit(ident: str, title: str = "Yellow", duration_ms: int = 0):
    return SimpleNamespace(
        id=ident,
        title=title,
        artists="Coldplay",
        first_artist="Coldplay",
        album="Parachutes",
        duration_ms=duration_ms,
        external_url=f"https://open.spotify.com/track/{ident}",
        cover_url="c",
    )


class _Catalogue:
    def __init__(self, hits: list, by_isrc: list | None = None) -> None:
        self.hits, self.by_isrc, self.queries = hits, by_isrc or [], []

    async def search_tracks_async(self, query: str, limit: int = 8) -> list:
        self.queries.append(query)
        return self.by_isrc if query.startswith("isrc:") else self.hits


class _NoResolver:
    async def spotify_url_for_isrc_async(self, isrc: str) -> str:
        return ""


def _resolve(rows, catalogue, **kwargs):
    return asyncio.run(
        csv_source.resolve_rows(
            rows, client=catalogue, resolver=_NoResolver(), **kwargs
        )
    )


def _row(title: str = "Yellow", **kwargs) -> csv_source.CsvRow:
    return csv_source.CsvRow(line=2, title=title, artist="Coldplay", **kwargs)


def test_an_isrc_wins_over_a_good_text_match():
    exact = _hit("exact")
    exact.isrc = "GBAYE0000267"
    catalogue = _Catalogue([_hit("text")], by_isrc=[exact])

    result = _resolve([_row(isrc="GBAYE0000267")], catalogue)

    assert result.resolved[0].url.endswith("exact")
    assert catalogue.queries == ["isrc:GBAYE0000267"]


def test_the_candidate_with_the_same_version_words_is_preferred():
    hits = [_hit("live", "Yellow - Live"), _hit("k", "Yellow (Karaoke Version)")]

    result = _resolve([_row("Yellow - Live")], _Catalogue(hits[::-1]))

    assert result.resolved[0].url.endswith("live")


@pytest.mark.parametrize(
    "hits, reason",
    [
        ([_hit("l", "Yellow - Live")], "version_mismatch"),
        (
            [_hit("a", duration_ms=200_000), _hit("b", duration_ms=260_000)],
            "ambiguous",
        ),
        ([_hit("x", "Another")], "low_score"),
        ([], "not_found"),
    ],
)
def test_doubtful_rows_are_reported_with_candidates(hits, reason):
    (doubt,) = _resolve([_row()], _Catalogue(hits)).uncertain

    assert (doubt.reason, doubt.index) == (reason, 0)
    assert len(doubt.candidates) == len(hits)


@pytest.mark.parametrize(
    "hits",
    [
        [_hit("a")],
        # Other versions are no rival to the one asked for.
        [_hit("a"), _hit("l", "Yellow - Live")],
        [_hit("k", "Yellow (Karaoke Version)"), _hit("a")],
        # One recording on an album and on a compilation.
        [_hit("a", duration_ms=266_000), _hit("b", duration_ms=269_000)],
        [_hit("a", duration_ms=266_000), _hit("b")],
    ],
)
def test_a_clear_match_is_not_uncertain(hits):
    result = _resolve([_row()], _Catalogue(hits))

    assert result.uncertain == ()
    assert result.resolved[0].url.endswith("a")


def test_an_equally_good_match_by_other_artists_is_ambiguous():
    other = _hit("b")
    other.artists = "Coldplay, Someone Else"

    (doubt,) = _resolve([_row()], _Catalogue([_hit("a"), other])).uncertain

    assert doubt.reason == "ambiguous"


def test_offline_is_not_reported_as_nothing_found():
    async def offline() -> bool:
        return False

    result = _resolve([_row()], _Catalogue([]), online=offline)

    assert result.unresolved[0].error
    assert result.unresolved[0].reason == csv_source.SEARCH_FAILED
    assert result.uncertain[0].reason == "search_error"


def test_choices_rebuild_the_list_in_file_order(tmp_path, monkeypatch):
    api = _api(tmp_path)
    catalogue = _Catalogue(
        [
            _hit("studio", duration_ms=200_000),
            _hit("live", duration_ms=260_000),
        ]
    )
    real = csv_source.resolve_rows

    async def resolve(rows, **kwargs):
        return await real(rows, client=catalogue, **kwargs)

    fetched: list = []

    async def tracks(urls, on_progress=None, groups=None):
        fetched.append(urls)
        for url in urls:
            groups[url] = _listed(url.rsplit("/", 1)[1])
        return [t for url in urls for t in groups[url]], 0

    monkeypatch.setattr(csv_source, "resolve_rows", resolve)
    monkeypatch.setattr(api, "_csv_tracks_async", tracks)
    content = "Title,Artist\nYellow,Coldplay\nhttps://open.spotify.com/track/z,\n"
    content = (
        "Title,Artist,Link\nYellow,Coldplay,\n,,https://open.spotify.com/track/z\n"
        "Yellow,Coldplay,https://open.spotify.com/track/y\n"
    )
    before = set(threading.enumerate())
    api._fetch_csv_thread(content, "a.csv", None, None)
    loaded = [a for n, a in api.pushed if n == "app_csv_loaded"][-1][0]
    assert [t.title for t in api.current_tracks] == ["studio", "z", "y"]
    assert [u["row"] for u in loaded["uncertain"]] == [0]

    live = "https://open.spotify.com/track/live"
    assert api.apply_csv_choices(loaded["list_id"], {"0": "https://evil"}) == {
        "status": "error",
        "error": "Not a choice for row 0.",
    }
    assert api.apply_csv_choices(loaded["list_id"], {"0": live}) == {"status": "ok"}
    _wait_for_threads(before)

    assert [t.title for t in api.current_tracks] == ["live", "z", "y"]
    assert fetched[-1] == [live]
    again = [a for n, a in api.pushed if n == "app_csv_loaded"][-1][0]
    start = len(api.pushed)
    api.apply_csv_choices(again["list_id"], {0: None}, "t0")
    _wait_for_threads(before)
    assert [t.title for t in api.current_tracks] == ["z", "y"]
    pushed = {n: a[0] for n, a in api.pushed[start:]}
    names = [n for n, _ in api.pushed[start:]]
    assert names.index("app_csv_rebuild") < names.index("showTracklist")
    assert pushed["app_csv_rebuild"]["token"] == "t0"
    assert pushed["app_csv_loaded"]["token"] == "t0"
    assert pushed["app_csv_rebuild"]["list_id"] == pushed["app_csv_loaded"]["list_id"]

    # A rebuild that fails says it is one; an import's error does not.
    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(api, "_csv_tracks_async", broken)
    show, api._show_csv = api._show_csv, lambda *a, **k: 1 / 0
    last = [a for n, a in api.pushed if n == "app_csv_loaded"][-1][0]
    api.apply_csv_choices(last["list_id"], {"0": live}, "t1")
    _wait_for_threads(before)
    api._show_csv = show
    api._fetch_csv_thread(
        "Title,Artist,Link\n,,https://open.spotify.com/track/q\n", "b.csv", None, None
    )
    errors = [a[0] for n, a in api.pushed if n == "app_csv_error"]
    assert [e.get("token") for e in errors] == ["t1", None]


# ── upkeep ──────────────────────────────────────────────────────────────


def _jobs(summary: dict) -> dict:
    return {j["id"]: j["count"] for j in summary["jobs"]}


def test_upkeep_counts_only_checked_files_as_good(tmp_path, monkeypatch):
    from mornye.core import upkeep

    api = _api(tmp_path)
    _song(api.download_dir, "good")
    _song(api.download_dir, "bare", artist="", lossless=False)

    before_check = api.get_upkeep_summary()
    assert (before_check["total"], before_check["checked"], before_check["good"]) == (
        2,
        0,
        0,
    )
    assert _jobs(before_check) == {
        "missing_artist_album": 1,
        "low_quality": 1,
        "missing_cover": 0,
        "missing_lyrics": 0,
        "duplicates": None,
    }

    read: list = []

    def marks(path: Path):
        read.append(path.stem)
        good = path.stem == "good"
        return good, good, "la" if good else ""

    monkeypatch.setattr(upkeep, "_read_marks", marks)
    threads = set(threading.enumerate())
    assert api.start_upkeep_check() == {"status": "ok", "started": True}
    _wait_for_threads(threads)

    after = api.get_upkeep_summary()
    assert (after["checked"], after["good"], after["running"]) == (2, 1, False)
    assert after["last_checked"]
    assert _jobs(after)["missing_cover"] == 1
    assert api.get_upkeep_files("missing_lyrics")["files"][0]["title"] == "bare"
    name, (last,) = api.pushed[-1]
    assert name == "app_upkeep_progress"
    assert last == {
        "done": 2,
        "total": 2,
        "running": False,
        "cancelled": False,
        "error": "",
        "unreachable": 0,
    }

    api.start_upkeep_check()
    _wait_for_threads(threads)
    assert sorted(read) == ["bare", "good"]  # unchanged files are not reopened


def test_upkeep_is_scoped_to_the_account(tmp_path):
    bob, alice = _api(tmp_path, "bob"), _api(tmp_path, "alice")
    _song(bob.download_dir, "theirs", artist="")

    assert alice.get_upkeep_summary()["total"] == 0
    assert alice.get_upkeep_files("missing_artist_album")["files"] == []
    assert alice.get_upkeep_files("nope")["status"] == "error"


def test_upkeep_counts_the_duplicates_of_the_last_scan(tmp_path):
    api = _api(tmp_path)
    keep = _song(api.download_dir, "a")
    extra = _song(api.download_dir, "b")
    group = SimpleNamespace(duplicates=[SimpleNamespace(path=extra)])

    api._remember_duplicates(SimpleNamespace(groups=[group]), api.download_dir)

    assert keep and _jobs(api.get_upkeep_summary())["duplicates"] == 1
    assert api.get_upkeep_files("duplicates")["files"][0]["path"] == extra


# ── patch_settings ──────────────────────────────────────────────────────


def _stored() -> dict:
    from mornye.app import _settings_file

    return json.loads(_settings_file().read_text())


def test_patch_keeps_other_keys_and_env_values_out(tmp_path, monkeypatch):
    api = _api(tmp_path)
    api.save_settings({"local_autofix": True, "quality": "LOSSLESS"})
    monkeypatch.setenv("MORNYE_SAVE_LRC", "true")
    monkeypatch.setenv("MORNYE_SERVICES", "a")

    result = api.patch_settings({"accent": "teal"})

    assert result == {"status": "ok", "saved": {"accent": "teal"}}
    assert _stored() == {
        "local_autofix": True,
        "quality": "LOSSLESS",
        "accent": "teal",
        "brand": api.BRAND_VERSION,
    }
    assert api.get_locked_settings()["locked"] == ["save_lrc", "services"]
    refused = api.patch_settings({"services": ["b"]})
    assert "MORNYE_SERVICES" in refused["fields"]["services"]


@pytest.mark.parametrize(
    "key, value",
    [
        ("nonsense", 1),
        ("services", []),
        ("max_concurrent_downloads", 9),
        ("track_max_retries", True),
        ("metadata_delay_min_s", float("nan")),
        ("quality", "BEST"),
        ("transcode_to", "doc"),
        ("filename_format", " "),
        ("lyrics", "false"),
        ("start_page", "settings"),
    ],
)
def test_patch_is_all_or_nothing(tmp_path, key, value):
    api = _api(tmp_path)

    result = api.patch_settings({"loop": 5, key: value})

    assert result["status"] == "error" and list(result["fields"]) == [key]
    assert not (tmp_path / "cache" / "gui-settings.json").exists()


@pytest.mark.parametrize("page", ["home", "downloads", "last"])
def test_patch_stores_the_start_page(tmp_path, page):
    api = _api(tmp_path)

    assert api.patch_settings({"start_page": page})["status"] == "ok"

    assert _stored()["start_page"] == page


def test_patch_checks_a_delay_against_the_stored_other_half(tmp_path):
    api = _api(tmp_path)
    assert api.patch_settings({"provider_delay_min_s": 3})["status"] == "ok"
    assert api.patch_settings({"provider_delay_max_s": 2})["status"] == "error"
    assert api.patch_settings({"provider_delay_max_s": 4})["status"] == "ok"
    assert api.patch_settings({"provider_delay_min_s": 5})["status"] == "error"


def test_patch_reports_a_failed_write(tmp_path, monkeypatch):
    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("mornye.app.write_json_atomic", fail)

    assert _api(tmp_path).patch_settings({"loop": 1}) == {
        "status": "error",
        "error": "disk full",
        "fields": {},
    }


def test_concurrent_patches_both_survive(tmp_path):
    api = _api(tmp_path)
    threads = [
        threading.Thread(target=api.patch_settings, args=({key: True},))
        for key in ("lyrics", "allow_fallback", "verify_hires", "check_clean_edits")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(_stored()) == 4


def test_patch_accepts_every_key_the_page_builds(tmp_path):
    from mornye.core.settings_schema import schema

    source = (
        Path(__file__).parents[1] / "mornye" / "frontend" / "js" / "config.js"
    ).read_text(encoding="utf-8")
    body = source[source.index("function buildConfig") :]
    body = body[: body.index("\n}\n")]
    keys = set(re.findall(r"^    (\w+):", body, re.MULTILINE))
    keys |= {"services"}  # written in shorthand
    keys |= {
        f"{kind}_delay_{edge}_s"
        for kind in ("metadata", "provider")
        for edge in ("min", "max")
    }

    assert len(keys) == 47
    accepted = set(schema(MornyeAPI.ACCENTS, MornyeAPI.DENSITIES))
    assert keys <= accepted
    assert accepted - keys == {
        "theme",
        "accent",
        "density",
        "font",
        "preview_volume",
        "start_page",
        "player_off",
    }


def test_the_missing_songs_of_a_playlist_download_into_its_folder(
    tmp_path, monkeypatch
):
    seen: list = []
    capture_service(monkeypatch, seen)
    api = _api(tmp_path)
    listed = _listed("one", "two")
    for track in listed:
        track.external_url = f"https://open.spotify.com/track/{track.id}"
    payload = api._download_job_payload(
        [1], {"keep_playlist_folder": True, "services": ["tidal"]}, (listed, "u", "Mix")
    )

    api.run_download_job(payload)

    (options,) = seen
    assert options["output_dir"] == str(Path(api.download_dir) / "Mix")
    assert options["library_dir"] == api.download_dir
    assert [t.title for t in options["m3u_playlist_tracks"]] == ["one", "two"]


def test_resolved_duplicates_leave_the_upkeep_count(tmp_path):
    api = _api(tmp_path)
    extra = _song(api.download_dir, "b")
    group = SimpleNamespace(duplicates=[SimpleNamespace(path=extra)])
    api._remember_duplicates(SimpleNamespace(groups=[group]), api.download_dir)

    os.remove(extra)
    api._forget_resolved_duplicates({extra})

    assert _jobs(api.get_upkeep_summary())["duplicates"] == 0


# ── review findings ─────────────────────────────────────────────────────


def _restart(tmp_path: Path) -> Any:
    api = _api(tmp_path)
    api.download_dir = str(tmp_path / "default")
    api._restore_download_dir()
    return api


def _remembered(folder: Path, tmp_path: Path, mount: bool = False) -> None:
    db.set_meta("download_dir", db.dumps({"path": str(folder), "mount": mount}))


@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.ESTALE])
def test_an_unreachable_folder_never_stops_start_up(tmp_path, monkeypatch, code):
    folder = tmp_path / "nas"
    folder.mkdir()
    _remembered(folder, tmp_path)
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(folder):
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)

    api = _restart(tmp_path)

    assert api.download_dir == str(tmp_path / "default")
    assert api.get_setup_state()["unavailable_dir"] == str(folder)


def test_a_hanging_folder_does_not_hang_start_up(tmp_path, monkeypatch):
    folder = tmp_path / "nas"
    _remembered(folder, tmp_path)
    release = threading.Event()
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(folder):
            release.wait(10)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(setup, "FOLDER_TIMEOUT_S", 0.05)
    try:
        assert _restart(tmp_path)._unavailable_dir == str(folder)
    finally:
        release.set()


def test_an_empty_mount_point_is_unavailable_and_told(tmp_path, monkeypatch):
    folder = tmp_path / "nas"
    folder.mkdir()  # left behind by the unmount, on the root filesystem
    _remembered(folder, tmp_path, mount=True)
    monkeypatch.setattr(setup, "WARN_DELAY_S", 0)
    followed: list = []

    def add(url, **kwargs):
        followed.append(kwargs["output_dir"])
        raise RuntimeError("enough")

    monkeypatch.setattr("mornye.core.subscriptions.add", add)

    api = _restart(tmp_path)
    before = set(threading.enumerate())
    api.get_download_dir()
    _wait_for_threads(before)
    api.add_subscription("https://open.spotify.com/artist/x")

    name, (message, kind) = api.pushed[0]
    assert (name, kind) == ("app_log", "warn") and str(folder) in message
    assert followed == [str(folder)]
    assert db.loads(db.get_meta("download_dir"))["path"] == str(folder)

    monkeypatch.setattr(setup, "_inspect_folder", lambda path: True)
    assert _restart(tmp_path).download_dir == str(folder)
    api.set_download_dir(str(folder))
    assert api.get_setup_state()["unavailable_dir"] == ""


def _playlist_run(tmp_path, *, old: str | None, owned: dict, completed: dict):
    """The M3U a "missing only" run of a four-song playlist leaves."""
    folder = tmp_path / "Mix"
    folder.mkdir(exist_ok=True)
    target = folder / "Mix.m3u8"
    if old is not None:
        target.write_text(old, encoding="utf-8")
    options = DownloadOptions(
        output_dir=str(folder), library_dir=str(tmp_path), m3u_owned_paths=owned
    )
    worker = SimpleNamespace(output_dir=str(folder), completed_paths=completed)
    asyncio.run(
        MornyeDownloader._write_run_playlist_file_async(
            options,
            "rewrite",
            "Mix",
            _listed("one", "two", "three", "four"),
            cast(Any, worker),
        )
    )
    if not target.exists():
        return None
    return [
        line
        for line in target.read_text(encoding="utf-8").splitlines()
        if not line.startswith("#")
    ]


_COMPLETE = "#EXTM3U\none.flac\ntwo.flac\nthree.flac\nfour.flac\n"


def test_converting_the_missing_song_keeps_the_playlist_complete(tmp_path):
    api = _api(tmp_path)
    folder = Path(api.download_dir) / "Mix"
    for name in ("one", "two", "three"):
        _song(str(folder), name)
    listed = _listed("one", "two", "three", "four")

    payload = api._download_job_payload(
        [3],
        {"keep_playlist_folder": True, "transcode_to": "mp3"},
        (listed, "u", "Mix"),
    )
    new = folder / "four.mp3"
    new.write_bytes(b"audio")

    lines = _playlist_run(
        Path(api.download_dir),
        old=_COMPLETE,
        owned=payload["m3u_owned"],
        completed={"four": str(new)},
    )

    assert lines == ["one.flac", "two.flac", "three.flac", "four.mp3"]


@pytest.mark.parametrize(
    "old, expected",
    [
        (_COMPLETE, ["one.flac", "two.flac", "three.flac", "four.flac", "four.mp3"]),
        (None, None),
    ],
)
def test_an_unfound_owned_song_never_shortens_the_playlist(tmp_path, old, expected):
    new = tmp_path / "Mix" / "four.mp3"

    lines = _playlist_run(
        tmp_path,
        old=old,
        owned={"one": "", "two": "", "three": ""},
        completed={"four": str(new)},
    )

    assert lines == expected


def test_a_network_destination_gets_no_partial_m3u(tmp_path):
    api = _api(tmp_path)

    payload = api._download_job_payload(
        [1],
        {"keep_playlist_folder": True, "network_destination_id": "nas"},
        (_listed("one", "two"), "u", "Mix"),
    )

    assert payload["config"]["m3u_format"] == "none"
    assert "playlist_tracks" not in payload and "m3u_owned" not in payload


def test_patching_services_moves_the_preferred_one(tmp_path):
    api = _api(tmp_path)
    api.save_settings({"services": ["tidal"], "preferred_service": "tidal"})

    saved = api.patch_settings({"services": ["qobuz"]})["saved"]

    assert saved["preferred_service"] == "qobuz"
    assert _stored()["preferred_service"] == "qobuz"
    assert api.patch_settings({"preferred_service": "tidal"})["status"] == "error"
    api.patch_settings({"sound_enabled": False})
    assert _stored()["notification_sound"] is False
    both = {"sound_enabled": True, "notification_sound": False}
    assert api.patch_settings(both)["status"] == "error"


def test_oversized_and_malformed_input_is_an_error(tmp_path):
    api = _api(tmp_path)

    assert api.patch_settings({"loop": 10**400})["status"] == "error"
    assert api.save_resume_state({"path": "/a", "position_s": 10**400})["saved"]
    api.current_tracks = []
    api._keep_csv_import(
        1,
        {"urls": [""], "uncertain": [{"row": 0, "url": "", "candidates": []}]},
    )
    assert api.apply_csv_choices(1, {"0": ["u"]})["status"] == "error"
    assert api.apply_csv_choices(float("inf"), {})["status"] == "error"


def test_setup_is_not_ended_by_the_songs_it_brought(tmp_path, monkeypatch):
    api = _api(tmp_path)
    assert api.get_setup_state()["needed"]

    _song(api.download_dir, "one")
    assert api.get_setup_state()["needed"]

    monkeypatch.setattr(db, "set_meta", lambda *a: None)
    assert api.finish_setup()["status"] == "error"


def test_setup_ends_with_real_listening(tmp_path):
    api = _api(tmp_path)
    assert api.get_setup_state()["needed"]
    api.record_listening({"title": "a", "artist": "b", "ms": 1000})
    assert api.get_setup_state()["needed"] is False


def test_an_empty_search_asks_again_after_offline():
    answers = iter([False, True])

    async def online() -> bool:
        return next(answers)

    rows = [_row(), csv_source.CsvRow(line=3, title="Other", artist="x")]
    result = _resolve(rows, _Catalogue([]), online=online, concurrency=1)

    assert [u.error for u in result.unresolved] == [True, False]


@pytest.mark.parametrize(
    "carried, how",
    [("GBAYE0000267", "isrc"), ("", "search"), ("USXXX0000001", "search")],
)
def test_only_a_verified_isrc_beats_a_text_match(carried, how):
    found = _hit("by-isrc")

    class Catalogue(_Catalogue):
        async def get_track_async(self, track_id: str):
            return SimpleNamespace(isrc=carried)

    catalogue = Catalogue([_hit("text")], by_isrc=[found])
    (resolved,) = _resolve([_row(isrc="GBAYE0000267")], catalogue).resolved

    assert resolved.how == how


def test_an_unreadable_library_does_not_look_checked(tmp_path):
    api = _api(tmp_path)
    os.remove(_song(api.download_dir, "gone"))

    before = set(threading.enumerate())
    api.start_upkeep_check()
    _wait_for_threads(before)

    last = api.pushed[-1][1][0]
    assert last["unreachable"] == 1 and last["error"]
    summary = api.get_upkeep_summary()
    assert summary["unreachable"] == 1 and summary["last_checked"] is None


def test_a_check_started_right_after_cancel_runs(tmp_path, monkeypatch):
    from mornye.core import upkeep

    api = _api(tmp_path)
    _song(api.download_dir, "one")
    entered, release, reads = threading.Event(), threading.Event(), []

    def marks(path: Path):
        reads.append(path)
        entered.set()
        release.wait(10)
        return True, True, "la"

    monkeypatch.setattr(upkeep, "_read_marks", marks)
    before = set(threading.enumerate())
    api.start_upkeep_check()
    assert entered.wait(10)
    assert api.start_upkeep_check()["started"] is False
    api.cancel_upkeep_check()
    assert api.start_upkeep_check()["started"] is True
    release.set()
    _wait_for_threads(before)

    assert api.get_upkeep_summary()["checked"] == 1
    finals = [a[0] for n, a in api.pushed if not a[0]["running"]]
    assert len(finals) == 1 and finals[0]["cancelled"] is False


def test_a_partial_duplicate_scan_leaves_the_count(tmp_path):
    api = _api(tmp_path)
    _song(f"{api.download_dir}/a", "one")
    extra = _song(f"{api.download_dir}/b", "two")
    group = SimpleNamespace(duplicates=[SimpleNamespace(path=extra)])
    report = SimpleNamespace(groups=[group])
    api._remember_duplicates(report, api.download_dir)

    api._remember_duplicates(SimpleNamespace(groups=[]), f"{api.download_dir}/a")

    assert _jobs(api.get_upkeep_summary())["duplicates"] == 1


def test_csv_choices_last_call_wins_and_old_lists_are_refused(tmp_path, monkeypatch):
    api = _api(tmp_path)
    a, b = "https://x.test/a", "https://x.test/b"
    gate = threading.Event()

    async def tracks(urls, on_progress=None, groups=None):
        await asyncio.to_thread(gate.wait, 10)
        for url in urls:
            groups[url] = _listed(url[-1])
        return [], 0

    monkeypatch.setattr(api, "_csv_tracks_async", tracks)
    api.current_tracks = []
    api._keep_csv_import(
        1,
        {
            "file": "f.csv",
            "urls": [""],
            "uncertain": [
                {
                    "row": 0,
                    "line": 2,
                    "url": "",
                    "candidates": [{"url": a}, {"url": b}],
                }
            ],
            "unresolved": [],
            "search_errors": 0,
            "groups": {},
        },
    )
    api._tracklist_seq = 1
    before = set(threading.enumerate())
    assert api.apply_csv_choices(1, {0: a})["status"] == "ok"
    assert api.apply_csv_choices(1, {0: b})["status"] == "ok"
    gate.set()
    _wait_for_threads(before)

    assert [t.title for t in api.current_tracks] == ["b"]
    assert len([n for n, _ in api.pushed if n == "showTracklist"]) == 1
    assert api.apply_csv_choices(1, {0: a})["status"] == "error"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_duplicates_are_found_and_resolved_across_library_folders(
    tmp_path, monkeypatch
):
    api = _api(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    one, two = tmp_path / "one", tmp_path / "two"
    paths = []
    for folder, name in ((one, "a"), (two, "b")):
        folder.mkdir()
        path = folder / f"{name}.flac"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=2"]
            + ["-metadata", "title=Same", "-metadata", "artist=Band", str(path)],
            check=True,
        )
        st = path.stat()
        player_library.store(
            [(str(path), st.st_mtime_ns, st.st_size, {"path": str(path)})]
        )
        paths.append(str(path))
    monkeypatch.setattr(
        "mornye.core.owner_scope.owner_filter", lambda *a: lambda p: True
    )

    threads = set(threading.enumerate())
    assert api.scan_library_duplicates([str(one), str(two)]) == {"status": "started"}
    _wait_for_threads(threads)

    assert _jobs(api.get_upkeep_summary())["duplicates"] == 1
    extra = api._library_dedup_report.groups[0].duplicates[0].path
    result = api.resolve_library_duplicates([extra])
    assert result["resolved"] == 1 and not os.path.exists(extra)
    assert _jobs(api.get_upkeep_summary())["duplicates"] == 0
    assert api.restore_library_duplicates(result["manifest"])["resolved"] == 1
    assert all(os.path.exists(p) for p in paths)


def _cleanup(tmp_path, monkeypatch, folders=("one", "two", "three")):
    """A clean-up across several folders: the same recording is in each, so
    all but the kept copy are quarantined. Returns (api, result, moved)."""
    api = _api(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    roots = []
    for name in folders:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "song.flac").write_bytes(b"x" * 2000)
        roots.append(str(folder))
    threads = set(threading.enumerate())
    assert api.scan_library_duplicates(roots)["status"] == "started"
    _wait_for_threads(threads)
    moved = [f.path for g in api._library_dedup_report.groups for f in g.duplicates]
    assert len(moved) == len(folders) - 1
    return api, api.resolve_library_duplicates(moved), moved


@pytest.fixture
def same_tags(monkeypatch):
    """Every file reads as the same recording, so no ffmpeg is needed."""
    from mornye.core import library_dedup

    real = library_dedup.group_duplicates

    def grouped(entries, **options):
        for entry in entries:
            entry.title, entry.artist, entry.duration_ms = "Same", "Band", 2000
            entry.error = ""
        return real(entries, **options)

    monkeypatch.setattr(library_dedup, "group_duplicates", grouped)


def test_undo_after_a_restart_restores_every_folder(tmp_path, monkeypatch, same_tags):
    _api1, result, moved = _cleanup(tmp_path, monkeypatch)
    assert not any(os.path.exists(p) for p in moved)

    undone = _api(tmp_path).restore_library_duplicates(result["manifest"])

    assert undone["status"] == "ok" and undone["resolved"] == 2
    assert all(os.path.exists(p) for p in moved)


def test_undo_names_a_missing_folder_and_can_be_retried(
    tmp_path, monkeypatch, same_tags
):
    _api1, result, moved = _cleanup(tmp_path, monkeypatch)
    # The folder whose manifest the page holds is the one that goes away.
    gone = Path(result["manifest"]).parent.parent
    gone.rename(tmp_path / "unplugged")

    undone = _api(tmp_path).restore_library_duplicates(result["manifest"])

    assert undone["status"] == "ok" and undone["resolved"] == 1
    assert undone["actions"][0]["path"] == str(gone)
    assert "not available" in undone["actions"][0]["error"]

    (tmp_path / "unplugged").rename(gone)
    again = _api(tmp_path).restore_library_duplicates(result["manifest"])

    assert again["resolved"] == 1 and again["skipped"] == 0
    assert all(os.path.exists(p) for p in moved)


def test_undo_never_overwrites_and_old_manifests_still_restore(
    tmp_path, monkeypatch, same_tags
):
    _api1, result, moved = _cleanup(tmp_path, monkeypatch)
    Path(moved[0]).write_bytes(b"new")

    undone = _api(tmp_path).restore_library_duplicates(result["manifest"])

    assert undone["resolved"] == 1 and undone["skipped"] == 1
    assert Path(moved[0]).read_bytes() == b"new"

    # A manifest from before there were groups: its own name, no record.
    _api2, old, (extra,) = _cleanup(tmp_path, monkeypatch, ("four", "five"))
    plain = Path(old["manifest"]).with_name("dedup-20260101-000000.json")
    Path(old["manifest"]).rename(plain)
    assert _api(tmp_path).restore_library_duplicates(str(plain))["resolved"] == 1
    assert os.path.exists(extra)


@pytest.mark.parametrize("copies", [1, 2])
def test_folders_left_out_of_the_scan_are_named(
    tmp_path, monkeypatch, same_tags, copies
):
    api = _api(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / "one").mkdir()
    for n in range(copies):
        path = tmp_path / "one" / f"{n}.flac"
        path.write_bytes(b"x" * (2000 + n))
        st = path.stat()
        player_library.store(
            [(str(path), st.st_mtime_ns, st.st_size, {"path": str(path)})]
        )
    monkeypatch.setattr(
        "mornye.core.owner_scope.owner_filter", lambda *a: lambda p: True
    )
    left_out = ["smb://nas/Music", str(tmp_path / "unplugged")]
    from mornye.core import db
    from mornye.api_mixins.upkeep import duplicates_key

    db.set_meta(duplicates_key(""), db.dumps([]))  # "no duplicates" from before

    threads = set(threading.enumerate())
    started = api.scan_library_duplicates([str(tmp_path / "one"), *left_out])
    assert started == {"status": "started"}
    _wait_for_threads(threads)

    (report,) = [a[0] for e, a in api.pushed if e == "app_library_dedup_results"]
    assert report["skipped_folders"] == left_out
    assert any("smb://nas/Music" in note for note in report["notes"])
    # A partial look never says there are none.
    found = _jobs(api.get_upkeep_summary())["duplicates"]
    assert found == (1 if copies == 2 else None)


# ── the undo of the last clean-up ───────────────────────────────────────


def test_the_last_clean_up_is_offered_until_everything_is_back(
    tmp_path, monkeypatch, same_tags
):
    _api1, result, moved = _cleanup(tmp_path, monkeypatch)

    offered = _api(tmp_path).get_upkeep_summary()["last_cleanup"]
    assert offered["manifest"] == result["manifest"] and offered["date"]
    assert offered["files"] == 2 and offered["missing"] == []
    assert _api(tmp_path, "bob").get_upkeep_summary()["last_cleanup"] is None

    gone = Path(result["manifest"]).parent.parent
    gone.rename(tmp_path / "unplugged")
    left = _api(tmp_path).restore_library_duplicates(offered["manifest"])[
        "last_cleanup"
    ]
    assert left["files"] == 1 and left["missing"] == [str(gone)]
    assert _api(tmp_path).get_upkeep_summary()["last_cleanup"] == left

    (tmp_path / "unplugged").rename(gone)
    again = _api(tmp_path).restore_library_duplicates(left["manifest"])
    assert again["last_cleanup"] is None
    summary = _api(tmp_path).get_upkeep_summary()
    # The copies are back: not "no duplicates".
    assert summary["last_cleanup"] is None
    assert _jobs(summary)["duplicates"] is None


def test_a_single_folder_clean_up_is_offered_and_a_delete_adds_nothing(
    tmp_path, monkeypatch, same_tags
):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "one"
    folder.mkdir()

    def clean(action: str) -> dict:
        for name in ("a", "b"):
            (folder / f"{name}.flac").write_bytes(b"x" * 2000)
        api = _api(tmp_path)
        threads = set(threading.enumerate())
        api.scan_library_duplicates(str(folder))
        _wait_for_threads(threads)
        return api.resolve_library_duplicates(action=action)

    done = clean("trash")
    assert done["last_cleanup"]["files"] == 1
    offered = _api(tmp_path).get_upkeep_summary()["last_cleanup"]
    assert offered == done["last_cleanup"]

    # The delete has nothing to undo; the quarantined copy from before has.
    clean("delete")
    assert _api(tmp_path).get_upkeep_summary()["last_cleanup"] == offered


# ── Changes that start deleting originals need a confirmation ───────────


@pytest.mark.parametrize(
    "stored, changes, asked",
    [
        ({"transcode_keep_original": False}, {"transcode_to": "mp3"}, "transcode_to"),
        # The file says nothing about keeping: the page's default deletes.
        ({}, {"transcode_to": "mp3"}, "transcode_to"),
        (
            {"transcode_to": "mp3", "transcode_keep_original": True},
            {"transcode_keep_original": False},
            "transcode_keep_original",
        ),
        (
            {"dolby_to_ac3": False, "dolby_ac3_keep_original": False},
            {"dolby_to_ac3": True},
            "dolby_to_ac3",
        ),
        (
            {"dolby_to_ac3": True, "dolby_ac3_keep_original": True},
            {"dolby_ac3_keep_original": False},
            "dolby_ac3_keep_original",
        ),
    ],
)
def test_patch_needs_a_confirmation_to_start_deleting(tmp_path, stored, changes, asked):
    api = _api(tmp_path)
    api.save_settings(stored)
    answer = api.patch_settings({**changes, "loop": 3})
    assert answer["status"] == "confirm" and answer["confirm"] == [asked]
    assert answer["values"][asked] != changes[asked]
    assert _stored() == stored, "nothing is saved"
    assert api.patch_settings(changes, ["other"])["status"] == "confirm"
    assert api.patch_settings(changes, [asked])["status"] == "ok"
    # Already deleting: nothing newly starts.
    assert api.patch_settings(changes)["status"] == "ok"


def test_patch_counts_a_locked_keep_as_the_value_in_force(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DOLBY_AC3_KEEP_ORIGINAL", "false")
    api = _api(tmp_path)
    api.save_settings({"dolby_to_ac3": False, "dolby_ac3_keep_original": True})
    answer = api.patch_settings({"dolby_to_ac3": True})
    assert answer["status"] == "confirm" and answer["confirm"] == ["dolby_to_ac3"]
    assert answer["values"]["dolby_ac3_keep_original"] is False


def test_extension_health_says_what_each_installed_extension_is(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from mornye.extensions import manager

    ext = SimpleNamespace(
        name="words",
        version="1",
        display_name="Words",
        manifest={},
        types=["lyrics_provider"],
    )
    monkeypatch.setattr(manager.ExtensionManager, "__init__", lambda self, **k: None)
    monkeypatch.setattr(manager.ExtensionManager, "list_installed", lambda self: [ext])
    index = _api(tmp_path)._installed_extension_index()
    assert index["ext:words"]["types"] == ["lyrics_provider"]
