"""The duplicate clean-up and its undo: stopped processes, folders that are
away, and copies that must not be removed."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, cast

import pytest

from mornye.app import MornyeAPI
from mornye.core import db, library_dedup, player_library

REPO = Path(__file__).resolve().parents[1]

#: Every file reads as one of a few recordings, so no ffmpeg is needed: the
#: title is the file name up to the first "-".
SAME_TAGS = """
from mornye.core import library_dedup

def read_file(path):
    import os
    from pathlib import Path
    st = Path(path).stat()
    name = Path(path).stem.split("-")[0].split(" (")[0]
    return library_dedup.LibraryFile(
        path=str(path), size=st.st_size, mtime_ns=st.st_mtime_ns,
        duration_ms=2000, title=name, artist="Band",
        tier=2 if str(path).endswith(".flac") else 1,
        error="" if os.access(path, os.R_OK) else "cannot open",
    )

library_dedup.read_file = read_file
"""


@pytest.fixture(autouse=True)
def same_tags(monkeypatch, tmp_path):
    monkeypatch.setattr(library_dedup, "read_file", library_dedup.read_file)
    exec(SAME_TAGS, {})
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    # Also for the processes started here: never the developer's ~/.mornye.
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CACHE_DIR", str(tmp_path / "cache"))


def _api(tmp_path: Path) -> Any:
    api = cast(Any, MornyeAPI())
    api.owner = ""
    api.download_dir = str(tmp_path / "music")
    Path(api.download_dir).mkdir(parents=True, exist_ok=True)
    api.pushed = []
    api._push = lambda name, *args: api.pushed.append((name, args))
    return api


def _files(*paths: Path) -> dict[Path, bytes]:
    out = {}
    for n, path in enumerate(paths):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"audio {path.stem}".encode() * (50 + n))
        out[path] = path.read_bytes()
    return out


def _library(tmp_path: Path) -> dict[Path, bytes]:
    """Two folders: s, t and u in each, plus a second copy inside A."""
    paths = []
    for name in "stu":
        paths += [
            tmp_path / "A" / f"{name}.flac",
            tmp_path / "B" / f"{name}.mp3",
            tmp_path / "A" / "sub" / f"{name}.mp3",
        ]
    return _files(*paths)


def _scan(api: Any, *roots: Path) -> dict:
    threads = set(threading.enumerate())
    started = api.scan_library_duplicates([str(r) for r in roots])
    assert started == {"status": "started"}, started
    for thread in set(threading.enumerate()) - threads:
        thread.join(10)
    return [a[0] for n, a in api.pushed if n == "app_library_dedup_results"][-1]


def _count(api: Any) -> int | None:
    jobs = api.get_upkeep_summary()["jobs"]
    return next(j["count"] for j in jobs if j["id"] == "duplicates")


def _index(*paths: Path) -> None:
    rows = []
    for path in paths:
        st = path.stat()
        rows.append((str(path), st.st_mtime_ns, st.st_size, {"path": str(path)}))
    player_library.store(rows)


def _assert_whole(before: dict[Path, bytes]) -> None:
    assert {p: p.read_bytes() for p in before if p.exists()} == before


# ── a process that dies ─────────────────────────────────────────────────

CRASH = """
import errno, os, shutil, sys, threading
from pathlib import Path
tmp = Path(sys.argv[1])
Path.home = classmethod(lambda cls: tmp)
exec(sys.argv[3])
from mornye.app import MornyeAPI
api = MornyeAPI()
api.owner, api.download_dir = "", str(tmp / "music")
api.pushed = []
api._push = lambda name, *args: api.pushed.append(name)
threads = set(threading.enumerate())
api.scan_library_duplicates([str(tmp / "A"), str(tmp / "B")])
for thread in set(threading.enumerate()) - threads:
    thread.join(10)

how = sys.argv[2]
moves = [0]
rename, copy2 = os.rename, shutil.copy2

def moving(src, dst, *a, **k):
    if not str(src).endswith((".mp3", ".flac")):
        return rename(src, dst, *a, **k)
    if how.startswith("cross"):
        raise OSError(errno.EXDEV, "another device")
    if moves[0] == int(how):
        os._exit(9)
    moves[0] += 1
    return rename(src, dst, *a, **k)

def copying(src, dst, *a, **k):
    if how == "cross-half":
        Path(dst).write_bytes(Path(src).read_bytes()[:20])
        os._exit(9)
    copy2(src, dst, *a, **k)
    return dst

os.rename, shutil.copy2 = moving, copying
if how == "cross-copied":
    unlink = Path.unlink
    def dying(self, *a, **k):
        if self.suffix in (".mp3", ".flac") and tmp in self.parents:
            os._exit(9)
        return unlink(self, *a, **k)
    Path.unlink = dying
api.resolve_library_duplicates(action="trash")
"""


@pytest.mark.parametrize("how", ["0", "1", "4", "cross-half", "cross-copied"])
def test_a_killed_clean_up_is_undone_whole(tmp_path, how):
    before = _library(tmp_path)

    child = subprocess.run(
        [sys.executable, "-c", CRASH, str(tmp_path), how, SAME_TAGS],
        cwd=REPO,
        capture_output=True,
        timeout=60,
    )
    assert child.returncode == 9, child.stderr.decode()

    api = _api(tmp_path)
    offered = api.get_upkeep_summary()["last_cleanup"]
    if offered:
        undone = api.restore_library_duplicates(offered["manifest"])
        assert undone["status"] == "ok" and undone["skipped"] == 0, undone
        assert undone["last_cleanup"] is None
    else:
        assert how in ("0", "cross-half")
    _assert_whole(before)
    # A half copy in quarantine is inert; none may sit among the music.
    assert not [
        p
        for p in tmp_path.rglob("*.mornye-part")
        if library_dedup.TRASH_DIRNAME not in p.parts
    ]
    left = [p for p in tmp_path.rglob("*") if p.suffix in (".mp3", ".flac")]
    assert sorted(left) == sorted(before)


def _no_record_in(monkeypatch, *folders: str) -> None:
    from mornye.core import atomic_io

    real = atomic_io.write_json_atomic

    def full(path, data, **kwargs):
        if "dedup-" in str(path) and set(folders) & set(Path(path).parts):
            raise OSError(28, "No space left on device")
        real(path, data, **kwargs)

    monkeypatch.setattr(atomic_io, "write_json_atomic", full)


def test_a_folder_without_an_undo_record_is_left_alone_and_named(tmp_path, monkeypatch):
    before = _library(tmp_path)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    _no_record_in(monkeypatch, "B")

    result = api.resolve_library_duplicates()

    assert result["resolved"] == 3 and result["skipped"] == 3, result
    assert str(tmp_path / "B") in result["actions"][0]["error"]
    assert all(p.exists() for p in before if tmp_path / "B" in p.parents)
    assert api.restore_library_duplicates(result["manifest"])["resolved"] == 3
    _assert_whole(before)


def test_nothing_moves_when_no_undo_record_can_be_written(tmp_path, monkeypatch):
    before = _library(tmp_path)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    _no_record_in(monkeypatch, "A", "B")

    result = api.resolve_library_duplicates()

    assert result["status"] == "error"
    assert "nothing was moved" in result["error"]
    _assert_whole(before)
    assert all(p.exists() for p in before)
    assert not list(tmp_path.rglob("dedup-*.json"))


def test_an_error_halfway_reports_what_was_moved(tmp_path, monkeypatch):
    before = _library(tmp_path)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    rename, moves = os.rename, []

    def failing(src, dst, *args, **kwargs):
        if str(src).endswith((".mp3", ".flac")):
            moves.append(src)
            if len(moves) > 2:
                raise PermissionError("read-only")
        return rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", failing)
    result = api.resolve_library_duplicates()
    monkeypatch.undo()

    gone = [p for p in before if not p.exists()]
    assert result["status"] == "ok" and result["resolved"] == len(gone) == 2
    assert result["last_cleanup"]["files"] == 2


# ── the record ──────────────────────────────────────────────────────────


def test_undo_needs_no_database_and_the_command_line_restores_every_folder(tmp_path):
    from mornye.tools.library_dedup_cli import run_restore

    before = _library(tmp_path)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    manifest = api.resolve_library_duplicates()["manifest"]
    with db.transaction() as conn:
        conn.execute("DELETE FROM meta WHERE key LIKE 'dedup%'")

    assert run_restore(manifest) == 0

    _assert_whole(before)
    assert all(p.exists() for p in before)


def test_earlier_clean_ups_stay_undoable(tmp_path):
    api = _api(tmp_path)
    manifests = []
    for folder in ("one", "two"):
        _files(tmp_path / folder / "s.flac", tmp_path / folder / "s.mp3")
        _scan(api, tmp_path / folder)
        manifests.append(api.resolve_library_duplicates()["manifest"])
    assert manifests[0] != manifests[1]

    offered = _api(tmp_path).get_upkeep_summary()["last_cleanup"]
    assert offered["manifest"] == manifests[1]
    then = _api(tmp_path).restore_library_duplicates(manifests[1])["last_cleanup"]
    assert then["manifest"] == manifests[0]
    assert (
        _api(tmp_path).restore_library_duplicates(manifests[0])["last_cleanup"] is None
    )
    assert len(list(tmp_path.glob("*/s.mp3"))) == 2


def test_two_runs_within_a_second_keep_their_own_records(tmp_path):
    _files(*(tmp_path / "one" / f"{n}{s}" for n in "st" for s in (".flac", ".mp3")))
    api = _api(tmp_path)
    _scan(api, tmp_path / "one")
    report = api._library_dedup_report
    extras = [f.path for g in report.groups for f in g.duplicates]
    first = api.resolve_library_duplicates(extras[:1])["manifest"]
    api._library_dedup_report = report
    second = api.resolve_library_duplicates(extras[1:])["manifest"]

    assert first != second
    for manifest in (second, first):
        assert api.restore_library_duplicates(manifest)["resolved"] == 1


def test_a_manifest_naming_another_folder_is_refused(tmp_path):
    away = tmp_path / "elsewhere" / "x.txt"
    (tmp_path / "F" / "q").mkdir(parents=True)
    (tmp_path / "F" / "q" / "x.txt").write_text("x")
    forged = tmp_path / "F" / "q" / "m.json"
    move = {"from": str(away), "to": str(tmp_path / "F" / "q" / "x.txt")}
    forged.write_text(
        json.dumps({"restorable": True, "root": str(tmp_path), "moves": [move]})
    )

    result = _api(tmp_path).restore_library_duplicates(str(forged))

    assert result["status"] == "error" and not away.exists()


# ── folders that cannot be read ─────────────────────────────────────────


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs permissions that bind",
)
@pytest.mark.parametrize("blocked", ["A/sub", "A", "A/sub/s.mp3"])
def test_what_cannot_be_read_is_named_and_never_counts_as_clean(tmp_path, blocked):
    _files(tmp_path / "A" / "sub" / "s.mp3", tmp_path / "B" / "s.flac")
    api = _api(tmp_path)
    path = tmp_path / blocked
    mode = path.stat().st_mode
    path.chmod(0)
    try:
        report = _scan(api, tmp_path / "A", tmp_path / "B")
    finally:
        path.chmod(mode)

    assert report["skipped_folders"] == [str(path)]
    assert _count(api) is None


def test_an_empty_folder_the_library_has_songs_in_is_not_read_as_empty(tmp_path):
    _files(tmp_path / "A" / "k.flac", tmp_path / "mnt" / "s.flac")
    _index(tmp_path / "mnt" / "s.flac")
    (tmp_path / "mnt" / "s.flac").unlink()  # the share is not mounted
    api = _api(tmp_path)

    report = _scan(api, tmp_path / "A", tmp_path / "mnt")

    assert report["skipped_folders"] == [str(tmp_path / "mnt")]
    assert _count(api) is None


def test_duplicates_on_a_drive_that_is_away_stay_counted(tmp_path):
    before = _library(tmp_path)
    _index(*before)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    assert _count(api) == 6
    (tmp_path / "B").rename(tmp_path / "Bx")

    api.resolve_library_duplicates([str(tmp_path / "A" / "sub" / "s.mp3")])
    assert _count(api) == 5
    _scan(api, tmp_path / "A", tmp_path / "B")

    # A's two, and the three on the drive that could not be looked at.
    assert _count(api) == 5


# ── what is owned ───────────────────────────────────────────────────────


def test_a_song_is_owned_while_any_copy_of_it_is_there():
    from mornye.api_mixins.player_playlists import _LibraryIndex

    rows = [
        {"path": p, "title": "Song", "artist": "Band", "duration_s": 2, "isrc": "X"}
        for p in ("/gone/a.mp3", "/kept/a.flac")
    ]
    wanted = {
        "title": "Song",
        "artist": "Band",
        "duration_s": 2,
        "isrc": "X",
        "source_url": "",
    }
    for isrc in ("X", ""):
        found = _LibraryIndex(rows).match(
            {**wanted, "isrc": isrc}, lambda row: row["path"].startswith("/kept")
        )
        assert found and found["path"] == "/kept/a.flac"


# ── copies that must stay ───────────────────────────────────────────────


def _twice(tmp_path: Path, monkeypatch, *, same_share: bool) -> Path:
    """Two folders listing the same file: a mirror, or one share mounted
    twice, where what is made in one shows in the other."""
    (tmp_path / "one" / "d").mkdir(parents=True)
    (tmp_path / "one" / "d" / "s.flac").write_bytes(b"audio" * 100)
    shutil.copytree(tmp_path / "one", tmp_path / "two")  # keeps mtime
    if same_share:
        touch = Path.touch

        def seen_in_both(self, *args, **kwargs):
            touch(self, *args, **kwargs)
            if self.parent.name in ("one", "two"):
                other = "two" if self.parent.name == "one" else "one"
                touch(tmp_path / other / self.name)

        monkeypatch.setattr(Path, "touch", seen_in_both)
    return tmp_path / "two" / "d" / "s.flac"


@pytest.mark.parametrize("action", ["trash", "delete"])
def test_one_share_mounted_twice_loses_nothing(tmp_path, monkeypatch, action):
    other = _twice(tmp_path, monkeypatch, same_share=True)
    api = _api(tmp_path)
    _scan(api, tmp_path / "one", tmp_path / "two")

    result = api.resolve_library_duplicates(action=action)

    assert result["resolved"] == 0
    assert "mounted twice" in result["actions"][0]["error"]
    assert other.exists() and (tmp_path / "one" / "d" / "s.flac").exists()


@pytest.mark.parametrize("action", ["trash", "delete"])
def test_a_separate_mirror_can_be_cleaned(tmp_path, monkeypatch, action):
    other = _twice(tmp_path, monkeypatch, same_share=False)
    api = _api(tmp_path)
    _scan(api, tmp_path / "one", tmp_path / "two")

    assert api.resolve_library_duplicates(action=action)["resolved"] == 1
    assert (tmp_path / "one" / "d" / "s.flac").exists() != other.exists()
    assert not [p for p in tmp_path.rglob("*probe*")]


@pytest.mark.parametrize("action", ["trash", "delete"])
def test_a_dry_run_writes_nothing_and_says_what_is_still_to_check(
    tmp_path, monkeypatch, action
):
    _twice(tmp_path, monkeypatch, same_share=False)
    api = _api(tmp_path)
    _scan(api, tmp_path / "one", tmp_path / "two")
    made = []
    monkeypatch.setattr(Path, "touch", lambda self, *a, **k: made.append(self))
    before = sorted(tmp_path.rglob("*"))

    result = api.resolve_library_duplicates(action=action, dry_run=True)

    assert not made and sorted(tmp_path.rglob("*")) == before
    assert result["resolved"] == 1
    assert result["actions"][0]["note"] == "will be checked before removing"


def test_nothing_is_deleted_when_the_kept_copy_cannot_be_read(tmp_path, monkeypatch):
    keeper, extra = _files(tmp_path / "A" / "s.flac", tmp_path / "A" / "s.mp3")
    api = _api(tmp_path)
    _scan(api, tmp_path / "A")
    real = os.open

    def stale(path, *args, **kwargs):
        if str(path) == str(keeper):  # still listed, no longer there
            raise OSError(70, "Stale file handle")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", stale)
    result = api.resolve_library_duplicates(action="delete")

    assert result["resolved"] == 0 and extra.exists()


@pytest.mark.parametrize("action", ["trash", "delete"])
def test_a_removal_that_takes_the_kept_copy_is_put_back(tmp_path, action, monkeypatch):
    keeper, extra = _files(tmp_path / "A" / "s.flac", tmp_path / "A" / "s.mp3")
    second = _files(tmp_path / "A" / "t.flac", tmp_path / "A" / "t.mp3")
    api = _api(tmp_path)
    _scan(api, tmp_path / "A")
    rename = os.rename

    def aliased(src, dst, *args, **kwargs):
        rename(src, dst, *args, **kwargs)
        if str(src) == str(extra):  # the "other" file was the same one
            keeper.unlink()

    monkeypatch.setattr(os, "rename", aliased)
    result = api.resolve_library_duplicates(
        [str(extra), *map(str, list(second)[1:])], action=action
    )

    assert extra.exists() and result["resolved"] == 0
    assert all(p.exists() for p in second)


def test_choosing_the_other_copy_and_choosing_none(tmp_path):
    keeper, extra = _files(tmp_path / "A" / "s.flac", tmp_path / "A" / "s.mp3")
    api = _api(tmp_path)
    _scan(api, tmp_path / "A")

    assert api.resolve_library_duplicates([], action="delete")["resolved"] == 0
    assert keeper.exists() and extra.exists()
    swapped = api.resolve_library_duplicates([str(keeper)], [str(extra)])

    assert swapped["resolved"] == 1
    assert extra.exists() and not keeper.exists()


def test_one_folder_in_two_letter_cases_is_scanned_once(tmp_path):
    _files(tmp_path / "Music" / "s.flac")
    if not (tmp_path / "music").exists():
        pytest.skip("case-sensitive disk")

    report = _scan(_api(tmp_path), tmp_path / "Music", tmp_path / "music")

    assert report["library"]["files"] == 1


# ── Add to queue ────────────────────────────────────────────────────────


def test_add_to_queue_reads_the_named_list_and_refuses_a_forgotten_one(tmp_path):
    from mornye.core.models import TrackMetadata

    def track(title):
        return TrackMetadata(
            id=title, title=title, artists="B", album_artist="B", album="C"
        )

    api = _api(tmp_path)
    shown = api._remember_tracklist([track("one"), track("two")], "", "")
    api.current_tracks = [track("other")]
    api.current_url = "https://open.spotify.com/playlist/previous"

    added = api.add_to_staged_queue([1], {"source_url": api.current_url}, shown)

    assert added["ok"], added
    from mornye.core import staged_queue

    item = staged_queue.get(added["item"]["id"])
    assert [t["title"] for t in item["tracks"]] == ["two"]
    assert not item["source_url"]
    refused = api.add_to_staged_queue([0], {}, 999)
    assert not refused["ok"] and "no longer loaded" in refused["error"]


# ── what is offered ─────────────────────────────────────────────────────


def _pair(tmp_path: Path, name: str) -> tuple[Path, Path]:
    a, b = tmp_path / name / "A", tmp_path / name / "B"
    _files(a / "s.flac", a / "x" / "s.mp3", b / "s.mp3")
    return a, b


def _offered(api: Any) -> dict | None:
    return api.get_upkeep_summary()["last_cleanup"]


@pytest.mark.parametrize("action", ["trash", "delete"])
def test_nothing_is_offered_after_an_undo_or_a_delete(tmp_path, action):
    a, b = _pair(tmp_path, "one")
    api = _api(tmp_path)
    _scan(api, a, b)
    result = api.resolve_library_duplicates(action=action)
    if action == "trash":
        api.restore_library_duplicates(result["manifest"])

    b.rename(b.with_name("away"))

    assert _offered(api) is None


def test_an_absent_drive_does_not_hide_an_older_clean_up(tmp_path):
    api = _api(tmp_path)
    a, b = _pair(tmp_path, "old")
    _scan(api, a, b)
    older = api.resolve_library_duplicates()["manifest"]
    c, d = _pair(tmp_path, "new")
    _scan(api, d)
    _files(d / "s.flac")
    _scan(api, d)
    api.resolve_library_duplicates()
    d.rename(d.with_name("away"))

    offered = _offered(api)

    assert offered["manifest"] == older and offered["files"] == 2
    assert offered["missing"] == [str(d)]


# ── symlinks ────────────────────────────────────────────────────────────


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_symlink_among_the_copies_comes_back_as_a_link(tmp_path):
    a = tmp_path / "A"
    _files(a / "s.flac", a / "store" / "s.data")
    os.symlink(a / "store" / "s.data", a / "s.mp3")
    api = _api(tmp_path)
    _scan(api, a)

    result = api.resolve_library_duplicates()
    assert result["resolved"] == 1 and not os.path.lexists(a / "s.mp3")
    undone = api.restore_library_duplicates(result["manifest"])

    assert undone["resolved"] == 1 and undone["skipped"] == 0, undone
    assert os.readlink(a / "s.mp3") == str(a / "store" / "s.data")
    assert undone["last_cleanup"] is None


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_link_to_the_set_aside_file_never_costs_the_file(tmp_path):
    a = tmp_path / "A"
    keeper, extra = _files(a / "s.flac", a / "s.mp3")
    api = _api(tmp_path)
    _scan(api, a)
    result = api.resolve_library_duplicates()
    aside = Path(result["actions"][0]["destination"])
    extra_bytes = aside.read_bytes()
    extra_path = a / "s.mp3"
    extra_path.symlink_to(aside)

    undone = api.restore_library_duplicates(result["manifest"])

    assert undone["resolved"] == 0 and undone["skipped"] == 1
    assert aside.read_bytes() == extra_bytes


# ── speed ───────────────────────────────────────────────────────────────


def test_one_removal_does_not_look_at_every_file(tmp_path, monkeypatch):
    for folder in "AB":
        for n in range(200):
            _files(tmp_path / folder / f"n{n}.flac")
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    one = api._library_dedup_report.groups[0].duplicates[0].path
    resolve, calls = Path.resolve, []

    def counting(self, *args, **kwargs):
        calls.append(self)
        return resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting)
    api.resolve_library_duplicates([one], dry_run=True)

    assert len(calls) < 50


# ── damage and leftovers ────────────────────────────────────────────────


def test_a_damaged_record_does_not_stop_the_other_folders(tmp_path):
    before = _library(tmp_path)
    api = _api(tmp_path)
    _scan(api, tmp_path / "A", tmp_path / "B")
    result = api.resolve_library_duplicates()
    Path(result["manifest"]).write_text("{")

    undone = api.restore_library_duplicates(result["manifest"])

    assert undone["status"] == "ok" and undone["resolved"] == 3, undone
    assert "damaged" in undone["actions"][0]["error"]
    assert undone["last_cleanup"] is None
    assert all(p.exists() for p in before if tmp_path / "B" in p.parents)


def test_a_single_damaged_record_is_said_plainly(tmp_path):
    a = tmp_path / "A"
    _files(a / "s.flac", a / "s.mp3")
    api = _api(tmp_path)
    _scan(api, a)
    manifest = api.resolve_library_duplicates()["manifest"]
    Path(manifest).write_text("{")

    undone = api.restore_library_duplicates(manifest)

    assert undone["status"] == "error" and "damaged" in undone["error"]


def test_a_half_copy_left_in_quarantine_is_cleared(tmp_path):
    a = tmp_path / "A"
    _files(a / "s.flac", a / "s.mp3")
    part = a / library_dedup.TRASH_DIRNAME / "old.mp3.mornye-part"
    _files(part)
    api = _api(tmp_path)
    _scan(api, a)

    api.resolve_library_duplicates()

    assert not part.exists()


def test_undoing_an_older_run_first_keeps_every_file_name(tmp_path, monkeypatch):
    a = tmp_path / "A"
    _files(a / "s.flac", a / "s.mp3")
    api = _api(tmp_path)
    _scan(api, a)
    api.resolve_library_duplicates()
    _files(a / "s.mp3")  # downloaded again
    _scan(api, a)

    def stopped(source, target):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(library_dedup, "_move", stopped)
        with pytest.raises(KeyboardInterrupt):
            api.resolve_library_duplicates()
    planned = api.get_upkeep_summary()  # the stopped run's record stays
    assert planned
    from mornye.api_mixins.dedup import _runs

    second = _runs("")[-1]["manifests"][0]["manifest"]
    later = a / "s (2).mp3"
    later.write_bytes((a / "s.mp3").read_bytes())
    _scan(api, a)
    third = api.resolve_library_duplicates([str(later)])
    assert third["resolved"] == 1

    api.restore_library_duplicates(second)
    api.restore_library_duplicates(third["manifest"])

    assert later.exists(), "the later file lost its name"


# ── the staged queue ────────────────────────────────────────────────────


def _tracks(n: int, **extra: Any) -> list:
    from mornye.core.models import TrackMetadata

    return [
        TrackMetadata(
            id=f"t{i}",
            title=f"t{i}",
            artists="B",
            album_artist="B",
            album="C",
            track_number=i + 1,
            **extra,
        )
        for i in range(n)
    ]


def _run_item(api: Any, item: dict) -> dict:
    sent: list[dict] = []
    api._download_queue = None
    api._staged_config = {}
    api.run_download_job = sent.append
    api._run_staged_item(item)
    return sent[0]


@pytest.mark.parametrize("picked, whole", [([1, 2], False), ([0, 1, 2, 3], True)])
def test_a_queued_pick_is_not_downloaded_as_the_whole_list(tmp_path, picked, whole):
    from mornye.core import staged_queue

    api = _api(tmp_path)
    shown = api._remember_tracklist(_tracks(4), "", "")
    added = api.add_to_staged_queue(picked, {}, shown)

    payload = _run_item(api, staged_queue.get(added["item"]["id"]))

    assert payload["whole"] is whole
    assert [t["title"] for t in payload["tracks"]] == [f"t{i}" for i in picked]


@pytest.mark.parametrize(
    "kind, total, whole",
    [("album", 2, True), ("album", 9, False), ("playlist", 2, False)],
)
def test_an_item_stored_without_whole(tmp_path, kind, total, whole):
    tracks = [t.model_dump(mode="json") for t in _tracks(2, total_tracks=total)]
    item = {"id": "x", "kind": kind, "tracks": tracks, "source_url": "u"}

    assert _run_item(_api(tmp_path), item)["whole"] is whole


@pytest.mark.parametrize("picked", [[1, 1], [-1], [4]])
def test_positions_that_are_not_in_the_list_are_refused(tmp_path, picked):
    api = _api(tmp_path)
    shown = api._remember_tracklist(_tracks(4), "", "")

    assert not api.add_to_staged_queue(picked, {}, shown)["ok"]
