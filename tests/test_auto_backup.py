"""Automatic backups (core/backup.py, api_mixins/backup.py)."""

from __future__ import annotations

import json
import os
import stat
import time

import pytest

from mornye.api_mixins.backup import BackupMixin
from mornye.core import backup, db


@pytest.fixture(autouse=True)
def _own_data_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(db.DB_PATH_ENV, str(tmp_path / "mornye.db"))


class _Api(BackupMixin):
    def __init__(self, owner=""):
        self.owner, self.settings = owner, {}

    def load_settings(self):
        return dict(self.settings)

    def _update_settings(self, changes):
        self.settings.update(changes)


def _old(n):
    backup.auto_dir().mkdir(parents=True, exist_ok=True)
    path = backup.auto_dir() / f"mornye-auto-backup-2020010{n}-000000.json"
    path.write_text("{}")
    return path


def test_off_by_default_then_due_by_interval_and_an_hour_after_a_failure(
    monkeypatch,
):
    api = _Api()
    api._auto_backup_tick()
    assert backup.auto_files() == []
    assert not backup.auto_due("")
    assert backup.auto_due("daily")

    real = backup.build

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "build", broken)
    with pytest.raises(OSError):
        backup.auto_run(5)
    failed = float(db.get_meta("auto_backup_failed"))
    assert not backup.auto_due("daily", failed + 3599)
    assert backup.auto_due("daily", failed + 3601)

    monkeypatch.setattr(backup, "build", real)
    backup.auto_run(5)
    last = backup.auto_last_run()
    assert not backup.auto_due("daily", last + 3600)
    assert backup.auto_due("daily", last + 86400)
    assert not backup.auto_due("weekly", last + 86400)


def test_a_run_writes_a_private_restorable_file_and_prunes_only_its_own():
    olds = [_old(n) for n in range(1, 5)]
    other = backup.auto_dir() / "mornye-backup-2020-01-01-0000.json"
    other.write_text("mine")

    made = backup.auto_run(3)

    assert backup.auto_files() == [made, olds[3], olds[2]]
    assert other.read_text() == "mine"
    assert backup.parse(made.read_text())["sections"]["device"] == {}
    if os.name != "nt":
        assert stat.S_IMODE(made.stat().st_mode) == 0o600


def test_the_api_saves_the_choice_and_reads_only_its_own_names():
    api = _Api()
    assert api.get_auto_backups()["interval"] == ""
    assert api.set_auto_backup("hourly", 5)["status"] == "error"
    assert api.set_auto_backup("daily", 7)["status"] == "error"
    assert api.set_auto_backup("daily", 10)["keep"] == 10

    api._auto_backup_tick()
    (entry,) = api.get_auto_backups()["backups"]
    text = api.read_auto_backup(entry["name"])["text"]
    assert json.loads(text)["format"] == "mornye-backup"
    (backup.auto_dir().parent / "secret.json").write_text("{}")
    for name in ("../secret.json", "secret.json", entry["name"] + "/.."):
        assert api.read_auto_backup(name)["status"] == "error"


def test_accounts_get_neither_the_files_nor_the_switch():
    made = backup.auto_run(5)
    api = _Api("alice")
    assert api.get_auto_backups() == {
        "status": "ok",
        "available": False,
        "backups": [],
    }
    assert api.set_auto_backup("daily", 5)["status"] == "error"
    assert api.read_auto_backup(made.name)["status"] == "error"
    assert api.settings == {}


def test_a_clock_set_back_neither_holds_up_nor_prunes_the_new_backup():
    backup.auto_dir().mkdir(parents=True, exist_ok=True)
    later = [
        backup.auto_dir() / f"mornye-auto-backup-2099010{n}-000000.json"
        for n in (1, 2, 3)
    ]
    for path in later:
        path.write_text("{}")
    now = time.time()
    for key in ("auto_backup_last", "auto_backup_failed"):
        db.set_meta(key, str(now + 86400 * 365))
        assert backup.auto_due("daily", now)
        db.set_meta(key, "0")

    made = backup.auto_run(3)

    assert backup.auto_files() == [later[2], later[1], made]


def test_restoring_leaves_the_schedule_as_it_is():
    path = backup.settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({backup.AUTO_INTERVAL_KEY: "daily", backup.AUTO_KEEP_KEY: 3})
    )
    text = backup.auto_run(3).read_text()
    assert backup.AUTO_INTERVAL_KEY not in text
    # A file that carries them anyway, and one setting that is restored.
    data = json.loads(text)
    data["sections"]["settings"] = {
        backup.AUTO_INTERVAL_KEY: "weekly",
        backup.AUTO_KEEP_KEY: 5,
        "sound_enabled": False,
    }
    path.write_text(
        json.dumps({backup.AUTO_INTERVAL_KEY: "", backup.AUTO_KEEP_KEY: 10})
    )

    backup.restore(backup.parse(json.dumps(data)), ["settings"])

    assert json.loads(path.read_text()) == {
        backup.AUTO_INTERVAL_KEY: "",
        backup.AUTO_KEEP_KEY: 10,
        "sound_enabled": False,
    }


def test_the_first_check_comes_after_a_minute(monkeypatch):
    waits = []

    class _Stop:
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) > 2

        def set(self):
            pass

    class _Thread:
        def __init__(self, target, **kwargs):
            self.start = target

    monkeypatch.setattr("mornye.api_mixins.backup.threading.Event", _Stop)
    monkeypatch.setattr("mornye.api_mixins.backup.threading.Thread", _Thread)
    api = _Api()

    api._start_auto_backup_scheduler()

    assert waits == [60.0, 600.0, 600.0]
    assert set(api.get_auto_backups()) == {
        "status",
        "available",
        "interval",
        "keep",
        "backups",
    }


def test_backups_dated_ahead_do_not_crowd_out_real_ones():
    real = [_old(n) for n in (1, 2)]
    for n in (1, 2, 3):
        path = backup.auto_dir() / f"mornye-auto-backup-2099010{n}-000000.json"
        path.write_text("{}")

    made = backup.auto_run(3)

    assert sorted(backup.auto_files()) == sorted([made, *real])
