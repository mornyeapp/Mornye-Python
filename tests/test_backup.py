from __future__ import annotations

import json
from pathlib import Path

import pytest

from mornye.api_mixins.backup import BackupMixin
from mornye.core import backup, player_favorites, player_playlists, spoken
from mornye.webapp import ALLOWED_METHODS, BACKUP_ADMIN_METHODS


@pytest.fixture(autouse=True)
def _dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "data").mkdir()
    (tmp_path / "cache").mkdir()
    return tmp_path


class _Api(BackupMixin):
    owner = ""

    def __init__(self) -> None:
        self.audio: list[dict] = []

    def native_player_set_options(self, options: dict) -> dict:
        self.audio.append(options)
        return {"status": "ok", "options": options}


def _write(path: Path, data: object) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def _track(path: str, title: str = "Song") -> dict:
    return {"path": path, "title": title, "artist": "A", "album": "B", "duration_s": 60}


def _seed() -> None:
    _write(
        backup.settings_file(),
        {
            "theme": "dark",
            "quality": "HI_RES",
            "acoustid_api_key": "k-123",
            "post_download_command": "echo hi",
        },
    )
    _write(backup.profiles_file(), {"hires": {"quality": "HI_RES", "api_token": "t"}})
    player_playlists.create_playlist(
        "Road", "for the car", "", [_track("/m/1.flac"), _track("/m/2.flac")]
    )
    player_favorites.set_favorite("", ["/m/1.flac"], True)
    state = spoken.load()
    state["stations"] = [{"id": "s1", "name": "Jazz", "url": "https://r.example/j"}]
    state["podcasts"] = {"p1": {"title": "Talk", "feed": "https://f.example/rss"}}
    spoken.save("", state)
    _write(backup.audio_file(), {"eq_enabled": True})


def test_a_backup_holds_every_section_but_no_credentials() -> None:
    _seed()
    data = backup.build("", {"mornye-theme-mode": "dark", "api_key": "x"}, "2.2.9")
    s = data["sections"]
    assert data["format"] == backup.FORMAT and data["version"] == backup.VERSION
    assert s["settings"] == {"theme": "dark", "quality": "HI_RES"}
    assert s["profiles"] == {"hires": {"quality": "HI_RES"}}
    assert [p["name"] for p in s["playlists"]] == ["Road"]
    assert [t["path"] for t in s["playlists"][0]["tracks"]] == [
        "/m/1.flac",
        "/m/2.flac",
    ]
    assert s["favorites"] == ["/m/1.flac"]
    assert s["spoken"]["podcasts"]["p1"]["title"] == "Talk"
    assert "books" not in s["spoken"]
    assert s["audio"] == {"eq_enabled": True}
    assert s["device"] == {"mornye-theme-mode": "dark"}


def test_restoring_on_a_fresh_install_brings_everything_back() -> None:
    _seed()
    text = json.dumps(backup.build("", {"mornye-density": "compact"}))
    # A fresh computer: nothing of the above, but its own API key.
    for path in (backup.settings_file(), backup.profiles_file(), backup.audio_file()):
        path.unlink()
    for p in player_playlists.list_playlists():
        player_playlists.delete_playlist(p["id"], "")
    player_favorites.set_favorite("", ["/m/1.flac"], False)
    spoken.save("", spoken._empty())
    _write(backup.settings_file(), {"acoustid_api_key": "mine"})

    api = _Api()
    preview = api.preview_backup(text)
    assert preview["status"] == "ok"
    rows = {r["id"]: r for r in preview["sections"]}
    assert rows["playlists"]["changes"] == "1 new"
    assert rows["favorites"]["changes"] == "1 song to add"
    assert rows["spoken"]["items"] == ["Talk"]

    answer = api.restore_backup(text, list(backup.SECTIONS))
    assert answer["status"] == "ok"
    assert answer["device"] == {"mornye-density": "compact"}
    settings = json.loads(backup.settings_file().read_text())
    assert settings == {
        "acoustid_api_key": "mine",
        "theme": "dark",
        "quality": "HI_RES",
    }
    profiles = json.loads(backup.profiles_file().read_text())
    assert profiles["hires"]["quality"] == "HI_RES"
    [road] = player_playlists.list_playlists()
    assert road["name"] == "Road" and len(road["tracks"]) == 2
    assert [f["path"] for f in player_favorites.list_favorites()] == ["/m/1.flac"]
    assert spoken.load()["stations"][0]["name"] == "Jazz"
    assert api.audio == [{"eq_enabled": True}]


def test_only_the_chosen_sections_are_restored() -> None:
    _seed()
    text = json.dumps(backup.build(""))
    _write(backup.settings_file(), {"theme": "light"})
    [road] = player_playlists.list_playlists()
    player_playlists.set_tracks(road["id"], "", [])

    answer = _Api().restore_backup(text, ["playlists"])
    assert answer["restored"] == {"playlists": 1}
    assert json.loads(backup.settings_file().read_text()) == {"theme": "light"}
    [road] = player_playlists.list_playlists()
    assert len(road["tracks"]) == 2  # replaced in place, not duplicated


def test_a_playlist_of_the_same_name_is_replaced_not_duplicated() -> None:
    _seed()
    data = backup.build("")
    data["sections"]["playlists"][0]["id"] = "from-another-computer"
    data["sections"]["playlists"][0]["tracks"] = [_track("/m/9.flac", "Nine")]
    text = json.dumps(data)
    rows = {r["id"]: r for r in _Api().preview_backup(text)["sections"]}
    assert rows["playlists"]["changes"] == "1 replace yours"
    _Api().restore_backup(text, ["playlists"])
    [road] = player_playlists.list_playlists()
    assert [t["title"] for t in road["tracks"]] == ["Nine"]


def test_a_backup_cannot_set_a_command_credentials_or_odd_covers() -> None:
    data = backup.build("")
    data["sections"]["settings"] = {
        "post_download_command": "rm -rf ~",
        "lastfm_password": "p",
        "theme": "dark",
    }
    data["sections"]["playlists"] = [
        {
            "name": "Odd",
            "cover": "javascript:alert(1)",
            "source_url": "file:///etc/passwd",
            "tracks": [
                {"path": "/m/x.flac", "duration_s": "nan"},
                "junk",
                {"path": ""},
            ],
        }
    ]
    parsed = backup.parse(json.dumps(data))
    assert parsed["sections"]["settings"] == {"theme": "dark"}
    [odd] = parsed["sections"]["playlists"]
    assert odd["cover"] == "" and odd["source_url"] == ""
    assert [t["path"] for t in odd["tracks"]] == ["/m/x.flac"]
    assert odd["tracks"][0]["duration_s"] == 0.0


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Choose a Mornye backup file."),
        ("{", "not a Mornye backup"),
        ('{"format": "other", "version": 1}', "not a Mornye backup"),
        ('{"format": "mornye-backup", "version": true}', "not a Mornye backup"),
        ('{"format": "mornye-backup", "version": 99}', "newer Mornye"),
    ],
)
def test_files_that_are_not_backups_are_refused(text: str, message: str) -> None:
    answer = _Api().preview_backup(text)
    assert answer["status"] == "error" and message in answer["error"]


def test_restoring_nothing_is_refused() -> None:
    text = json.dumps(backup.build(""))
    assert _Api().restore_backup(text, [])["status"] == "error"
    assert _Api().restore_backup(text, "settings")["status"] == "error"


def test_the_web_app_exposes_backups_to_the_admin_only() -> None:
    methods = {"export_backup", "preview_backup", "restore_backup"}
    assert methods <= ALLOWED_METHODS
    assert methods <= BACKUP_ADMIN_METHODS


def test_export_names_the_file_by_date() -> None:
    answer = _Api().export_backup({"mornye-style": "music"})
    assert answer["status"] == "ok"
    assert answer["name"].startswith("mornye-backup-") and answer["name"].endswith(
        ".json"
    )
    assert json.loads(answer["text"])["sections"]["device"] == {"mornye-style": "music"}


def test_a_smart_playlist_comes_back_smart() -> None:
    from mornye.core import smart_playlists

    created = player_playlists.create_playlist("Repeat")
    spec = {"rules": [{"field": "plays", "op": "at_least", "value": 3}]}
    smart_playlists.set_rules(created["id"], "", spec)
    text = json.dumps(backup.build(""))
    player_playlists.delete_playlist(created["id"], "")

    _Api().restore_backup(text, ["playlists"])
    [repeat] = player_playlists.list_playlists()
    assert repeat["smart"]["rules"] == [
        {"field": "plays", "op": "at_least", "value": 3}
    ]
