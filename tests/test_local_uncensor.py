"""Censored words in lyrics already saved in local files (core/local_uncensor,
its API method and auto-fix). Every line of text here is invented."""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path

import mutagen.flac
import pytest

from mornye.api_mixins.local_tagging import LocalTaggingMixin
from mornye.core import edit_history, local_autofix, tag_editor
from mornye.core import library_health as H
from mornye.core import lyrics as L
from mornye.core.local_scanner import scan_file
from mornye.core.local_uncensor import restore_file_async
from mornye.webapp import ALLOWED_METHODS

CENSORED = "[00:01.00]The keeper said f**k the harbour\n[00:05.00]Paint it blue"
OPEN = "[00:01.00]The keeper said fuck the harbour\n[00:05.00]Paint it blue"


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(L, "get_cached_response", lambda *a, **k: None)
    monkeypatch.setattr(L, "put_cached_response", lambda *a, **k: None)


def _providers(monkeypatch, answer: str | Exception = OPEN) -> list[str]:
    calls: list[str] = []

    async def fetch(_ctx):
        calls.append("lrclib")
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(L, "_PROVIDER_MAP", {"lrclib": fetch})
    return calls


def _flac(path: Path) -> None:
    info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    packed = (44100 << 44) | (1 << 41) | (15 << 36)
    info += packed.to_bytes(8, "big") + b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)


def _mp3(path: Path) -> None:
    # MPEG1 layer III, 128 kbit/s, 44.1 kHz: silent frames.
    path.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)


def _m4a(path: Path) -> None:
    def atom(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + name + body

    ftyp = atom(b"ftyp", b"M4A \x00\x00\x00\x00M4A mp42isom")
    mvhd = atom(b"mvhd", b"\x00" * 12 + struct.pack(">II", 1000, 9000) + b"\x00" * 80)
    path.write_bytes(ftyp + atom(b"moov", mvhd) + atom(b"mdat", b"\x00" * 64))


def _song(path: Path, lyrics: str = CENSORED, **extra: str) -> Path:
    {".flac": _flac, ".mp3": _mp3, ".m4a": _m4a}[path.suffix](path)
    tags = {"TITLE": "Harbour", "ARTIST": "Nobody", "ALBUM": "Tides", **extra}
    asyncio.run(
        tag_editor.save_file_tags_async(path, tags, lyrics=lyrics, backup=False)
    )
    return path


def _restore(path: Path, **kwargs):
    kwargs.setdefault("providers", ["lrclib"])
    return asyncio.run(restore_file_async(path, **kwargs))


@pytest.mark.parametrize("suffix", [".flac", ".mp3", ".m4a"])
def test_only_the_embedded_words_change(tmp_path, monkeypatch, suffix) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / f"song{suffix}", GENRE="Folk")
    before = tag_editor.read_file_tags(song)

    outcome = _restore(song)

    assert (outcome.status, outcome.words, outcome.left) == ("restored", 1, 0)
    after = tag_editor.read_file_tags(song)
    assert after.lyrics == OPEN
    assert after.tags == before.tags
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == [song.name]


def test_frames_mornye_does_not_write_and_id3v23_are_kept(tmp_path, monkeypatch):
    from mutagen.id3 import APIC, ID3, PRIV, TIT2, TPE1, TYER, USLT

    _providers(monkeypatch)
    song = tmp_path / "song.mp3"
    _mp3(song)
    tags = ID3()
    tags.add(TIT2(encoding=1, text="Harbour"))
    tags.add(TPE1(encoding=1, text="Nobody"))
    tags.add(TYER(encoding=1, text="1999"))
    tags.add(PRIV(owner="someone", data=b"kept"))
    tags.add(APIC(encoding=0, mime="image/png", type=3, desc="", data=b"png"))
    tags.add(USLT(encoding=1, lang="ita", desc="x", text=CENSORED))
    tags.save(song, v2_version=3)

    assert _restore(song).status == "restored"

    after = ID3(song, translate=False)
    assert after.version == (2, 3, 0)
    assert str(after["TYER"]) == "1999"
    assert after["PRIV:someone:kept"].data == b"kept"
    assert after["APIC:"].data == b"png"
    [lyrics] = after.getall("USLT")
    assert (lyrics.lang, lyrics.desc, lyrics.text) == ("ita", "x", OPEN)


def test_sidecars_keep_their_bytes_and_a_backup(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac", lyrics="")
    lrc = song.with_suffix(".lrc")
    lrc.write_bytes(b"\xef\xbb\xbf" + CENSORED.replace("\n", "\r\n").encode())
    mlrc = song.with_suffix(".mlrc")
    mlrc.write_text(
        f"[x-mlrc:2]\n{CENSORED}\n[x-translated:5000:un f**k]\n", encoding="utf-16"
    )
    old = lrc.read_bytes(), mlrc.read_bytes()
    audio = song.read_bytes()

    assert _restore(song).status == "restored"

    assert lrc.read_bytes() == old[0].replace(b"f**k", b"fuck")
    assert mlrc.read_text("utf-16") == (
        f"[x-mlrc:2]\n{OPEN}\n[x-translated:5000:un f**k]\n"
    )
    assert song.read_bytes() == audio
    assert (tmp_path / "song.lrc.bak").read_bytes() == old[0]
    assert (tmp_path / "song.mlrc.bak").read_bytes() == old[1]


@pytest.mark.parametrize(
    "answer", ["[00:01.00]something else entirely", "", RuntimeError("down")]
)
def test_nothing_found_leaves_the_bytes_alone(tmp_path, monkeypatch, answer):
    _providers(monkeypatch, answer)
    song = _song(tmp_path / "song.flac")
    before = song.read_bytes(), song.stat().st_mtime_ns

    outcome = _restore(song)

    assert outcome.status == "nothing" and not outcome.written
    assert outcome.searched is not isinstance(answer, RuntimeError)
    assert (song.read_bytes(), song.stat().st_mtime_ns) == before


def test_lyrics_off_and_clean_editions_ask_nothing(tmp_path, monkeypatch) -> None:
    calls = _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    assert _restore(song, providers=[]).status == "nothing"
    clean = _song(tmp_path / "clean.flac", TITLE="Harbour (Clean)")
    assert _restore(clean).status == "nothing"
    assert calls == []


def test_a_file_that_cannot_be_written_is_failed(tmp_path, monkeypatch) -> None:
    from mornye.core import local_uncensor

    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    before = song.read_bytes()

    def refuse(*_a, **_k):
        raise PermissionError("read-only share")

    monkeypatch.setattr(local_uncensor.shutil, "copy2", refuse)
    outcome = _restore(song)

    assert outcome.status == "failed" and "read-only" in outcome.error
    assert song.read_bytes() == before


def test_the_issue_is_found(tmp_path) -> None:
    assert H.lyrics_issue(CENSORED, 9) == "lyrics_censored"
    assert H.lyrics_issue(OPEN, 9) is None
    assert H.lyrics_issue("said f**k", 9) == "lyrics_unsynced"
    assert H.lyrics_issue(CENSORED, 9, ("Song (Clean)",)) is None

    plain = _song(tmp_path / "plain.flac", lyrics="said f**k")
    assert scan_file(plain).issues[-2:] == ["lyrics_unsynced", "lyrics_censored"]

    sidecar = _song(tmp_path / "side.flac", lyrics=OPEN)
    assert "lyrics_censored" not in scan_file(sidecar).issues
    sidecar.with_suffix(".lrc").write_text(CENSORED, encoding="utf-8")
    assert scan_file(sidecar).issues.count("lyrics_censored") == 1


# --- the API and auto-fix ----------------------------------------------------


class _Api(LocalTaggingMixin):
    owner = ""

    def __init__(self, root: Path, settings: dict | None = None) -> None:
        self.download_dir = str(root)
        self.settings = {"lyrics_providers": ["lrclib"], **(settings or {})}
        self.pushed: list[tuple[str, tuple]] = []

    def load_settings(self):
        return dict(self.settings)

    def log(self, *a, **k):
        pass

    def _push(self, name, *args):
        self.pushed.append((name, args))

    def finished(self) -> dict:
        [(payload,)] = [a for n, a in self.pushed if n == "app_local_censored_finished"]
        return payload


def test_the_api_restores_records_and_undoes(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    api = _Api(tmp_path)

    api._restore_censored_thread([str(song)])

    done = api.finished()
    assert (done["restored"], done["nothing"], done["failed"]) == (1, 0, 0)
    [edit] = edit_history.entries()
    assert edit["summary"] == "Lyrics" and edit["can_undo"]
    edit_history.undo("", edit["id"])
    assert tag_editor.read_file_tags(song).lyrics == CENSORED
    assert "restore_censored_lyrics" in ALLOWED_METHODS


def test_an_unsafe_path_is_refused(tmp_path, monkeypatch) -> None:
    calls = _providers(monkeypatch)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    song = _song(tmp_path / "song.flac")
    before = song.read_bytes()
    api = _Api(tmp_path / "downloads")

    api._restore_censored_thread([str(song)])

    assert api.finished()["results"][0]["error"].startswith("Access denied")
    assert song.read_bytes() == before and calls == []
    assert api.restore_censored_lyrics([])["status"] == "error"


def _entry(path: Path, issues: list[str]) -> dict:
    return {
        "file_path": str(path),
        "issues": issues,
        "candidates": [{"is_safe": True, "metadata": {"id": "x", "title": "T"}}],
    }


def test_the_issue_alone_never_retags() -> None:
    skip = lambda _p: False  # noqa: E731
    alone = _entry(Path("/m/a.flac"), ["lyrics_censored"])
    both = _entry(Path("/m/b.flac"), ["lyrics_censored", "missing_cover"])
    assert [i["file_path"] for i in local_autofix.pick([alone, both], skip=skip)] == [
        both["file_path"]
    ]
    assert local_autofix.pick_censored([alone, both], skip=skip) == [
        alone["file_path"],
        both["file_path"],
    ]


@pytest.mark.parametrize("enabled", [False, True])
def test_auto_fix_restores_only_when_on(tmp_path, monkeypatch, enabled) -> None:
    import threading

    calls = _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    entry = {**_entry(song, ["lyrics_censored"]), "candidates": []}
    api = _Api(tmp_path, {local_autofix.ENABLED_KEY: enabled})
    before = song.read_bytes()

    assert api._autofix_after_scan([entry]) == 0
    for thread in threading.enumerate():
        if thread.name.endswith("(run)"):
            thread.join(10)

    assert (song.read_bytes() != before) is enabled
    assert bool(calls) is enabled
    assert local_autofix.censored_tried(str(song)) is enabled


def test_a_file_with_nothing_to_find_is_not_asked_again(tmp_path, monkeypatch):
    calls = _providers(monkeypatch, "[00:01.00]nothing alike")
    song = _song(tmp_path / "song.flac")
    entry = _entry(song, ["lyrics_censored"])
    api = _Api(tmp_path)

    api._restore_censored_thread(local_autofix.pick_censored([entry]), remember=True)
    assert calls and local_autofix.pick_censored([entry]) == []
    song.write_bytes(song.read_bytes() + b"\x00")
    assert local_autofix.pick_censored([entry]) == [str(song)]


def test_several_values_in_an_id3v23_frame_stay_several(tmp_path, monkeypatch):
    from mutagen.id3 import ID3, TCON, TIT2, TPE1, USLT

    _providers(monkeypatch)
    song = tmp_path / "song.mp3"
    _mp3(song)
    tags = ID3()
    tags.add(TIT2(encoding=1, text="Harbour"))
    tags.add(TPE1(encoding=1, text=["Nobody", "Other"]))
    tags.add(TCON(encoding=1, text=["Rock", "Folk"]))
    tags.add(USLT(encoding=1, lang="eng", desc="", text=CENSORED))
    tags.save(song, v2_version=3, v23_sep=None)

    assert _restore(song).status == "restored"

    after = ID3(song, translate=False)
    assert after["TPE1"].text == ["Nobody", "Other"]
    assert after["TCON"].text == ["Rock", "Folk"]


def test_undo_puts_back_the_lyrics_and_nothing_else(tmp_path, monkeypatch) -> None:
    from mutagen.id3 import ID3, POPM, PRIV, TIT2, TPE1, USLT

    _providers(monkeypatch)
    song = tmp_path / "song.mp3"
    _mp3(song)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Harbour"))
    tags.add(TPE1(encoding=3, text=["Nobody", "Other"]))
    tags.add(POPM(email="a", rating=255, count=3))
    tags.add(PRIV(owner="z", data=b"q"))
    tags.add(USLT(encoding=3, lang="eng", desc="", text="nothing masked here"))
    tags.add(USLT(encoding=3, lang="ita", desc="x", text=CENSORED))
    tags.save(song)
    api = _Api(tmp_path)

    # Only the second lyrics frame changes: still recorded.
    api._restore_censored_thread([str(song)])
    [edit] = edit_history.entries()
    assert edit["summary"] == "Lyrics"
    keys = set(ID3(song).keys())
    edit_history.undo("", edit["id"])

    after = ID3(song)
    assert set(after.keys()) == keys
    assert after["TPE1"].text == ["Nobody", "Other"]
    assert sorted(f.text for f in after.getall("USLT")) == sorted(
        [CENSORED, "nothing masked here"]
    )
    # Auto-fix does not apply it again.
    assert local_autofix.censored_tried(str(song))


def test_a_file_changed_since_is_not_undone(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    _Api(tmp_path)._restore_censored_thread([str(song)])
    [edit] = edit_history.entries()
    song.write_bytes(song.read_bytes() + b"x")
    with pytest.raises(edit_history.UndoError):
        edit_history.undo("", edit["id"])


@pytest.mark.parametrize("suffix", [".flac", ".mp3", ".m4a"])
def test_a_clean_advisory_is_a_clean_edition(tmp_path, monkeypatch, suffix):
    calls = _providers(monkeypatch)
    song = _song(tmp_path / f"song{suffix}", ITUNESADVISORY="2")
    assert "lyrics_censored" not in scan_file(song).issues
    assert _restore(song).status == "nothing" and calls == []


def test_an_mp4_rating_of_clean_counts_too(tmp_path, monkeypatch) -> None:
    from mutagen.mp4 import MP4

    calls = _providers(monkeypatch)
    song = _song(tmp_path / "song.m4a")
    audio = MP4(song)
    audio["rtng"] = [2]
    audio.save()
    assert "lyrics_censored" not in scan_file(song).issues
    assert _restore(song).status == "nothing" and calls == []


def test_a_failed_sidecar_write_leaves_no_backup(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac", lyrics="")
    lrc = song.with_suffix(".lrc")
    lrc.write_text(CENSORED, encoding="utf-8")

    def full(self, _data):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", full)
        assert _restore(song).status == "failed"

    assert lrc.read_text(encoding="utf-8") == CENSORED
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == [
        "song.flac",
        "song.lrc",
    ]


def test_links_and_attributes_survive(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    song.chmod(0o640)
    link = tmp_path / "linked.flac"
    link.symlink_to(song)
    other = tmp_path / "hard.flac"
    other.hardlink_to(song)
    real = tmp_path / "real.txt"
    real.write_text(CENSORED, encoding="utf-8")
    link.with_suffix(".lrc").symlink_to(real)
    before = song.stat()  # Windows keeps only the read-only bit of the mode

    assert _restore(link).status == "restored"

    assert link.is_symlink() and link.with_suffix(".lrc").is_symlink()
    assert real.read_text(encoding="utf-8") == OPEN
    assert song.stat().st_ino == before.st_ino == other.stat().st_ino
    assert song.stat().st_mode == before.st_mode


def test_auto_fix_skips_what_it_cannot_do_without_a_word(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    outside = _song(tmp_path / "out.flac")
    nameless = tmp_path / "downloads" / "nameless.flac"
    nameless.parent.mkdir()
    _song(nameless, ARTIST="")
    api = _Api(tmp_path / "downloads")

    api._restore_censored_thread([str(outside), str(nameless)], remember=True)
    assert api.pushed == [] and calls == []

    # The button says why, file by file, and ends with one summary.
    api._restore_censored_thread([str(outside), str(nameless)])
    assert api.finished()["failed"] == 2
    assert all(r["error"] for r in api.finished()["results"])


@pytest.mark.parametrize("where", ["embedded", "sidecar"])
def test_an_edit_made_during_the_lookup_is_kept(tmp_path, monkeypatch, where):
    song = _song(tmp_path / "song.flac", lyrics=CENSORED if where == "embedded" else "")
    lrc = song.with_suffix(".lrc")
    if where == "sidecar":
        lrc.write_text(CENSORED, encoding="utf-8")
    mine = "[00:01.00]my own text"

    async def edit_then_answer(_ctx):
        if where == "sidecar":
            lrc.write_text(mine, encoding="utf-8")
        else:
            await tag_editor.save_file_tags_async(song, {}, lyrics=mine)
        return OPEN

    monkeypatch.setattr(L, "_PROVIDER_MAP", {"lrclib": edit_then_answer})
    api = _Api(tmp_path)
    api._restore_censored_thread([str(song)], remember=True)

    [result] = api.finished()["results"]
    assert result["status"] == "failed" and "changed meanwhile" in result["error"]
    saved = tag_editor.read_file_tags(song).lyrics
    assert (lrc.read_text("utf-8") if where == "sidecar" else saved) == mine
    assert not local_autofix.censored_tried(str(song))
    assert not list(tmp_path.glob("*.bak*"))


@pytest.mark.parametrize("fails", ["copy", "write"])
def test_a_full_disk_leaves_no_backup(tmp_path, monkeypatch, fails) -> None:
    from mornye.core import local_uncensor

    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    song.chmod(0o444 if fails == "write" else 0o644)
    before = song.read_bytes()

    def half_copy(_source, target, **_kwargs):
        Path(target).write_bytes(b"half")
        raise OSError("disk full")

    def full(*_a, **_k):
        raise OSError("disk full")

    # As on Windows: a read-only file is not deleted.
    unlink = Path.unlink

    def windows_unlink(self, *args, **kwargs):
        if self.exists() and not self.stat().st_mode & 0o200:
            raise PermissionError("read-only")
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", windows_unlink)
    if fails == "copy":
        monkeypatch.setattr(local_uncensor.shutil, "copy2", half_copy)
    else:
        monkeypatch.setattr(mutagen.flac.FLAC, "save", full)

    outcome = _restore(song)

    assert outcome.status == "failed" and "disk full" in outcome.error
    assert song.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["song.flac"]


def test_one_song_is_restored_by_one_writer_at_a_time(tmp_path, monkeypatch) -> None:
    _providers(monkeypatch)
    song = _song(tmp_path / "song.flac")
    api = _Api(tmp_path)
    api._restore_censored_thread([str(song)] * 3)
    assert [r["status"] for r in api.finished()["results"]] == ["restored"]

    # The button while auto-fix is at work, and a second format sharing
    # the sidecar.
    other = _song(tmp_path / "song.mp3")
    song = _song(tmp_path / "song.flac")
    song.with_suffix(".lrc").write_text(CENSORED, encoding="utf-8")

    async def together():
        return await asyncio.gather(
            *(restore_file_async(p, providers=["lrclib"]) for p in (song, song, other))
        )

    outcomes = asyncio.run(together())
    assert not [o.error for o in outcomes if o.error]
    assert tag_editor.read_file_tags(song).lyrics == OPEN
    assert tag_editor.read_file_tags(other).lyrics == OPEN
    assert len(list(tmp_path.glob("*.bak*"))) == 1
