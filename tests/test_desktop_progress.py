"""Download progress on the app icon: the value, the thread, the adapters."""

from __future__ import annotations

import ctypes
import inspect
import logging
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from mornye import app, desktop_icon
from mornye.core import desktop_progress as dp
from mornye.core.job_queue import Job, JobQueue, JobStatus, current_job


def _job(name, songs=4, status=JobStatus.QUEUED, **payload):
    payload["tracks"] = [{"id": f"{name}{i}"} for i in range(songs)]
    return Job(id=name, owner="", payload=payload, status=status)


class FakeQueue:
    def __init__(self, *jobs):
        self.jobs = list(jobs)
        self.listeners = []

    def list_for(self, owner):
        return list(self.jobs)

    def add_change_listener(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


class FakeAdapter:
    def __init__(self, ready=True):
        self.calls = []
        self.ready = ready
        self.closed = False

    def open(self):
        pass

    def show(self, state, percent):
        if not self.ready:
            return False
        self.calls.append((state, percent))
        return True

    def close(self):
        self.closed = True


def _tracker(queue, adapter, active=None, clock=lambda: 0.0):
    active = {} if active is None else active
    return dp.ProgressTracker(
        queue, adapter, fractions=lambda _owner: active, clock=clock
    )


def _finish(job, *outcomes):
    job.payload = {
        **job.payload,
        "_finished": {f"{job.id}{i}": o for i, o in enumerate(outcomes)},
    }


def test_several_batches_never_go_backwards():
    first, second = _job("a", status=JobStatus.RUNNING), _job("b")
    queue, adapter, active = FakeQueue(first, second), FakeAdapter(), {}
    tracker = _tracker(queue, adapter, active)

    active["a"] = [0.5, 0.5]
    tracker.step()
    # A song starting over with another provider does not take the bar back.
    active["a"] = [0.0]
    tracker.step()
    _finish(first, *["completed"] * 4)
    first.status, second.status = JobStatus.DONE, JobStatus.RUNNING
    active.clear()
    tracker.step()
    second.status = JobStatus.DONE
    assert tracker.step() is None

    assert adapter.calls == [("running", 12), ("running", 50), ("none", 0)]


def test_adding_songs_lowers_the_percent():
    job = _job("a", status=JobStatus.RUNNING)
    queue, adapter = FakeQueue(job), FakeAdapter()
    tracker = _tracker(queue, adapter)
    _finish(job, "completed", "completed")
    tracker.step()
    queue.jobs.append(_job("b"))
    tracker.step()

    assert adapter.calls == [("running", 50), ("running", 25)]


def test_a_finished_run_is_not_counted_in_the_next():
    job = _job("a", status=JobStatus.RUNNING)
    queue, adapter = FakeQueue(job), FakeAdapter()
    tracker = _tracker(queue, adapter)
    tracker.step()
    job.status = JobStatus.DONE
    tracker.step()
    queue.jobs.append(_job("b", status=JobStatus.RUNNING))
    _finish(queue.jobs[1], "completed")
    tracker.step()

    assert adapter.calls[-1] == ("running", 25)


def test_dropped_and_skipped_songs_count_as_done():
    job = _job("a", status=JobStatus.RUNNING, _dropped=["a3"])
    _finish(job, "skipped")
    job.skipped = 1

    assert dp.run_progress([job], {}) == ("running", 50)


def test_a_resumed_job_is_not_counted_twice():
    job = _job("a", status=JobStatus.RUNNING)
    _finish(job, "completed", "completed")
    job.skipped = 2  # the same two, found on disk again

    assert dp.run_progress([job], {}) == ("running", 50)


def test_songs_the_job_does_not_name_are_counted():
    job = _job("a", status=JobStatus.RUNNING)
    job.completed = 3

    assert dp.run_progress([job], {}) == ("running", 75)


def test_cancelled_job_counts_as_done_and_percent_stops_at_99():
    gone = _job("a", status=JobStatus.CANCELLED)
    job = _job("b", status=JobStatus.RUNNING)

    assert dp.run_progress([gone, job], {}) == ("running", 50)
    assert dp.run_progress([job], {"b": [1.0] * 4}) == ("running", 99)


def test_unknown_sizes_count_as_nothing(monkeypatch):
    from mornye.core.progress import DownloadManager

    def item(progress, total, status="downloading"):
        return {
            "status": status,
            "progress": progress,
            "total_size": total,
            "job": "a",
        }

    stats = {"downloads": [item(3, 0), item(1, 2), item(2, 2, "completed")]}
    monkeypatch.setattr(DownloadManager, "get_stats_sync", lambda self, owner: stats)
    found = dp.active_fractions("")

    assert found == {"a": [0.0, 0.5]}
    job = _job("a", status=JobStatus.RUNNING)
    assert dp.run_progress([job], found) == ("running", 12)


def test_all_failed_shows_failing_then_clears():
    job = _job("a", status=JobStatus.RUNNING)
    queue, adapter = FakeQueue(job), FakeAdapter()
    tracker = _tracker(queue, adapter)
    _finish(job, "failed", "failed")
    job.failed = 2
    tracker.step()
    _finish(job, "failed", "failed", "completed")
    tracker.step()
    job.status = JobStatus.DONE
    tracker.step()

    assert adapter.calls == [("failing", 50), ("running", 75), ("none", 0)]


def test_pause_and_resume_and_the_one_minute_clear():
    now = [0.0]
    job = _job("a", status=JobStatus.RUNNING)
    _finish(job, "completed")
    queue, adapter = FakeQueue(job), FakeAdapter()
    tracker = _tracker(queue, adapter, clock=lambda: now[0])

    tracker.step()
    job.status = JobStatus.PAUSED
    assert tracker.step() == dp.INTERVAL_S
    now[0] = dp.PAUSED_FOR_S - 1
    tracker.step()
    assert adapter.calls[-1] == ("paused", 25)
    now[0] = dp.PAUSED_FOR_S
    assert tracker.step() is None  # nothing more until the queue changes
    assert adapter.calls[-1] == ("none", 0)
    assert tracker.step() is None
    job.status = JobStatus.RUNNING
    tracker.step()

    assert adapter.calls == [
        ("running", 25),
        ("paused", 25),
        ("none", 0),
        ("running", 25),
    ]


def test_paused_all_along_shows_nothing():
    queue, adapter = FakeQueue(_job("a", status=JobStatus.PAUSED)), FakeAdapter()

    assert _tracker(queue, adapter).step() is None
    assert adapter.calls == []


def test_a_job_that_raised_counts_as_a_failure():
    crashed = _job("a", status=JobStatus.FAILED)
    crashed.started_at = 1.0
    never_started = _job("b", status=JobStatus.FAILED)
    job = _job("c", status=JobStatus.RUNNING)

    assert dp.run_progress([crashed, job], {})[0] == "failing"
    assert dp.run_progress([never_started, job], {})[0] == "running"


@pytest.mark.parametrize("bar_shown", [True, False])
def test_jobs_left_paused_do_not_weigh_on_a_new_run(bar_shown):
    now = [0.0]
    done = _job("a", songs=200, status=JobStatus.RUNNING)
    held = _job("b", songs=100, status=JobStatus.PAUSED)
    queue, adapter = FakeQueue(done, held), FakeAdapter()
    tracker = _tracker(queue, adapter, clock=lambda: now[0])
    if bar_shown:
        tracker.step()
        done.status = JobStatus.DONE
        tracker.step()
        now[0] = dp.PAUSED_FOR_S
    else:
        done.status = JobStatus.DONE
    assert tracker.step() is None
    adapter.calls.clear()

    new = _job("c", songs=10, status=JobStatus.RUNNING)
    queue.jobs.append(new)
    tracker.step()
    new.status = JobStatus.DONE
    assert tracker.step() is None
    assert adapter.calls == [("running", 0), ("none", 0)]

    # Resumed, it joins with its own progress.
    held.status = JobStatus.RUNNING
    _finish(held, *["completed"] * 50)
    tracker.step()
    assert adapter.calls[-1] == ("running", 50)


def test_a_failure_while_quitting_is_only_debug(caplog):
    class Gone(FakeAdapter):
        def show(self, state, percent):
            raise OSError("no window")

    tracker = _tracker(FakeQueue(), Gone())
    tracker.close()
    with caplog.at_level(logging.DEBUG, logger=dp.__name__):
        tracker._show(("running", 1))

    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


@pytest.mark.parametrize(
    "status, marks",
    [
        (JobStatus.CANCELLED, {}),
        (JobStatus.RUNNING, {"_stopped": True}),
        (JobStatus.RUNNING, {"_asked": "cancel"}),
    ],
)
def test_songs_cut_off_by_a_stop_are_not_failures(status, marks):
    job = _job("a", status=status, **marks)
    _finish(job, "failed")
    job.failed = 1
    waiting = _job("b")
    assert dp.run_progress([job, waiting], {})[0] == "running"


def test_empty_queue():
    adapter = FakeAdapter()

    assert dp.run_progress([], {}) == dp.NO_PROGRESS
    assert _tracker(FakeQueue(), adapter).step() is None
    assert adapter.calls == []


def test_a_window_not_there_yet_is_tried_again():
    queue = FakeQueue(_job("a", status=JobStatus.RUNNING))
    adapter = FakeAdapter(ready=False)
    tracker = _tracker(queue, adapter)
    tracker.step()
    adapter.ready = True
    tracker.step()

    assert adapter.calls == [("running", 0)]


def test_close_clears_the_icon_and_ends_the_thread():
    shown = threading.Event()

    class Signalling(FakeAdapter):
        def show(self, state, percent):
            super().show(state, percent)
            shown.set()
            return True

    queue = FakeQueue(_job("a", status=JobStatus.RUNNING))
    adapter = Signalling()
    tracker = _tracker(queue, adapter)
    tracker.start()
    assert shown.wait(10)
    tracker.close(timeout=10)

    assert adapter.calls == [("running", 0), ("none", 0)]
    assert adapter.closed
    assert queue.listeners == []


def test_an_adapter_that_raises_is_turned_off_once(caplog):
    release, ended = threading.Event(), threading.Event()
    calls = []

    class Broken(FakeAdapter):
        def show(self, state, percent):
            calls.append(state)
            raise OSError("no icon")

        def close(self):
            ended.set()

    def handler(payload):
        assert release.wait(10)
        current_job().track_finished(SimpleNamespace(success=True, skipped=False))

    queue = JobQueue(handler, max_pending_per_owner=None)
    tracker = _tracker(queue, Broken())
    finished = threading.Event()
    queue.add_change_listener(
        lambda _o: queue.list_all()[0].status is JobStatus.DONE and finished.set()
    )
    with caplog.at_level(logging.WARNING, logger=dp.__name__):
        tracker.start()
        job = queue.submit("", {"tracks": [{"id": "x"}]})
        assert ended.wait(10)
        release.set()
        assert finished.wait(10)

    assert queue.get(job.id).completed == 1
    assert len(calls) == 1
    assert len([r for r in caplog.records if r.name == dp.__name__]) == 1


def test_a_blocked_adapter_holds_up_neither_the_queue_nor_quit():
    entered, release = threading.Event(), threading.Event()

    class Stuck(FakeAdapter):
        def show(self, state, percent):
            entered.set()
            release.wait(30)
            return True

    queue = JobQueue(lambda payload: release.wait(30), max_pending_per_owner=None)
    tracker = _tracker(queue, Stuck())
    tracker.start()
    try:
        queue.submit("", {"tracks": [{"id": "x"}]})
        assert entered.wait(10)
        queue.submit("", {"tracks": [{"id": "y"}]})  # notifies, returns
        tracker.close(timeout=0.05)
        assert not tracker._done.is_set()
        assert not release.is_set()
    finally:
        release.set()


def test_quit_clears_the_icon_before_the_window_and_the_exit(monkeypatch):
    order = []
    monkeypatch.setattr(app.os, "_exit", lambda code: order.append("exit"))
    monkeypatch.setattr(app.bulk_lyrics, "stop_all", lambda: True)
    api = app.MornyeAPI.__new__(app.MornyeAPI)
    api._window = SimpleNamespace(destroy=lambda: order.append("destroy"))
    api._desktop_progress = SimpleNamespace(close=lambda: order.append("clear"))
    api.Quit()

    assert order == ["clear", "destroy", "exit"]
    assert inspect.signature(dp.ProgressTracker.close).parameters["timeout"].default < 1


def test_only_the_desktop_window_starts_it():
    root = Path(app.__file__).parent
    users = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "desktop_icon" in path.read_text(encoding="utf-8")
        or "ProgressTracker" in path.read_text(encoding="utf-8")
    }
    assert users == {
        "app.py",
        "desktop_icon.py",
        "core/desktop_progress.py",
    }
    source = inspect.getsource(app)
    assert source.count("start_desktop_progress(") == 1
    assert "start_desktop_progress(" in inspect.getsource(app.run_gui)


def test_unknown_platform_starts_nothing():
    assert (
        desktop_icon.start_desktop_progress(FakeQueue(), None, platform="sunos5")
        is None
    )


# ── Adapters ──────────────────────────────────────────────────────────────


def _taskbar(calls, failing=()):
    """A TaskbarIcon over a fake vtable; methods named in `failing` fail."""
    functype = desktop_icon._FUNCTYPE
    hwnd, ull = ctypes.c_void_p, ctypes.c_ulonglong

    def method(name, *types):
        def run(_this, *args):
            calls.append((name, *args))
            return -1 if name in failing else 0

        return functype(ctypes.c_long, ctypes.c_void_p, *types)(run)

    methods = {
        2: method("release"),
        3: method("init"),
        9: method("value", hwnd, ull, ull),
        10: method("state", hwnd, ctypes.c_int),
    }
    vtable = (ctypes.c_void_p * 11)()
    for index, function in methods.items():
        vtable[index] = ctypes.cast(function, ctypes.c_void_p)
    com_object = ctypes.pointer(ctypes.cast(vtable, ctypes.c_void_p))

    def create(clsid, outer, context, iid, out):
        out._obj.value = ctypes.addressof(com_object.contents)
        return 0

    def com(result):
        return lambda *args: result

    ole32 = SimpleNamespace(
        CoInitialize=com(1),
        CoUninitialize=lambda: calls.append(("uninit",)),
        CoCreateInstance=create,
    )
    window = SimpleNamespace(native=None)
    icon = desktop_icon.TaskbarIcon(window, ole32=ole32)
    # The callbacks must outlive the icon.
    icon.keep = (methods, vtable, com_object)
    icon.open()
    return icon, window


def test_taskbar_calls_the_right_com_methods():
    calls = []
    icon, window = _taskbar(calls)
    assert icon.show("running", 40) is False  # no window yet
    window.native = SimpleNamespace(Handle=77)
    for state in ("running", "paused", "failing", "none"):
        assert icon.show(state, 40) is True
    icon.close()

    assert calls == [
        ("init",),
        ("value", 77, 40, 100),
        ("state", 77, 2),
        ("value", 77, 40, 100),
        ("state", 77, 8),
        ("value", 77, 40, 100),
        ("state", 77, 4),
        ("state", 77, 0),
        ("state", 77, 0),  # once more on close
        ("release",),
        ("uninit",),
    ]


def test_taskbar_is_cleared_after_a_later_failure():
    calls, failing = [], set()
    icon, window = _taskbar(calls, failing)
    window.native = SimpleNamespace(Handle=77)
    icon.show("running", 40)
    failing.add("value")
    with pytest.raises(OSError):
        icon.show("running", 50)
    icon.close()

    assert calls[-3:] == [("state", 77, 0), ("release",), ("uninit",)]


def test_taskbar_failure_is_raised():
    def failing(*args):
        return -2147467259  # E_FAIL

    ole32 = SimpleNamespace(
        CoInitialize=failing, CoUninitialize=failing, CoCreateInstance=failing
    )
    with pytest.raises(OSError, match="80004005"):
        desktop_icon.TaskbarIcon(None, ole32=ole32).open()


class _Tile:
    def __init__(self):
        self.original = self.view = object()

    def size(self):
        return SimpleNamespace(width=128, height=128)

    def contentView(self):
        return self.view

    def setContentView_(self, view):
        self.view = view

    def display(self):
        pass


def _dock(monkeypatch):
    tile = _Tile()
    application = SimpleNamespace(dockTile=lambda: tile)
    view = SimpleNamespace(setImage_=lambda image: None)
    appkit = SimpleNamespace(
        NSApplication=SimpleNamespace(sharedApplication=lambda: application),
        NSImageView=SimpleNamespace(
            alloc=lambda: SimpleNamespace(initWithFrame_=lambda frame: view)
        ),
    )
    later = []
    icon = desktop_icon.DockIcon(appkit, lambda f, *args: later.append((f, args)))
    monkeypatch.setattr(icon, "_draw", lambda *args: object())
    icon.open()

    def run():
        while later:
            function, args = later.pop(0)
            function(*args)

    return icon, tile, view, run


def test_dock_only_draws_on_the_main_thread_and_restores(monkeypatch):
    icon, tile, view, run = _dock(monkeypatch)
    icon.show("running", 40)
    assert tile.view is tile.original  # nothing before the main thread runs
    run()
    assert tile.view is view
    icon.show("paused", 40)
    icon.show("none", 0)
    run()
    assert tile.view is tile.original


def test_dock_failure_on_the_main_thread_is_raised_by_the_next_show(monkeypatch):
    icon, tile, _view, run = _dock(monkeypatch)
    monkeypatch.setattr(icon, "_draw", lambda *args: 1 / 0)
    icon.show("running", 40)
    run()

    assert tile.view is tile.original
    with pytest.raises(ZeroDivisionError):
        icon.show("running", 41)


def test_dock_is_restored_after_a_later_failure(monkeypatch):
    icon, tile, view, run = _dock(monkeypatch)
    icon.show("running", 40)
    run()
    assert tile.view is view
    monkeypatch.setattr(icon, "_draw", lambda *args: 1 / 0)
    icon.show("running", 50)
    run()

    assert tile.view is tile.original


@pytest.mark.skipif(sys.platform != "darwin", reason="draws with AppKit")
@pytest.mark.parametrize("state", ["running", "paused", "failing"])
def test_dock_drawing(state):
    appkit = pytest.importorskip("AppKit")
    icon = desktop_icon.DockIcon(appkit, lambda *args: None)

    def bar_pixel(percent):
        image = icon._draw(128, 128, state, percent)
        assert (image.size().width, image.size().height) == (128, 128)
        rep = appkit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
        # Halfway along the bar; pixel rows count from the top.
        x, y = rep.pixelsWide() // 2, int(rep.pixelsHigh() * (1 - 0.1875))
        color = rep.colorAtX_y_(x, y)
        return color.redComponent(), color.greenComponent(), color.blueComponent()

    assert bar_pixel(10) != bar_pixel(90)


@pytest.mark.parametrize(
    ("flatpak", "entry"),
    [(None, "mornye.desktop"), ("app.mornye.Mornye", "app.mornye.Mornye.desktop")],
)
def test_launcher_entry_signal(monkeypatch, flatpak, entry):
    sent = []
    jeepney, io, blocking = (
        ModuleType(n) for n in ("jeepney", "jeepney.io", "jeepney.io.blocking")
    )
    jeepney.DBusAddress = lambda path, interface: (path, interface)
    jeepney.new_signal = lambda *args: args
    blocking.open_dbus_connection = lambda **kwargs: SimpleNamespace(
        send=sent.append, close=lambda: None
    )
    for module in (jeepney, io, blocking):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    if flatpak:
        monkeypatch.setenv("FLATPAK_ID", flatpak)
    else:
        monkeypatch.delenv("FLATPAK_ID", raising=False)
        monkeypatch.setattr(desktop_icon.Path, "exists", lambda self: False)
    icon = desktop_icon.LauncherIcon()
    icon.open()
    icon.show("running", 40)
    icon.show("none", 0)
    icon.close()

    (source, name, signature, (uri, properties)), cleared, _on_close = sent
    assert source[1] == "com.canonical.Unity.LauncherEntry"
    assert (name, signature, uri) == ("Update", "sa{sv}", f"application://{entry}")
    assert properties == {"progress": ("d", 0.4), "progress-visible": ("b", True)}
    assert cleared[3][1]["progress-visible"] == ("b", False)


def test_launcher_is_cleared_after_a_later_failure(monkeypatch):
    sent, broken = [], []
    jeepney = ModuleType("jeepney")
    jeepney.DBusAddress = lambda path, interface: path
    jeepney.new_signal = lambda *args: args
    monkeypatch.setitem(sys.modules, "jeepney", jeepney)

    def send(message):
        if broken:
            broken.pop()
            raise OSError("bus")
        sent.append(message[3][1]["progress-visible"][1])

    icon = desktop_icon.LauncherIcon()
    icon._connection = SimpleNamespace(send=send, close=lambda: None)
    icon.show("running", 40)
    broken.append(True)
    with pytest.raises(OSError):
        icon.show("running", 50)
    icon.close()

    assert sent == [True, False]


def test_no_jeepney_is_silent(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "jeepney", None)
    monkeypatch.setitem(sys.modules, "jeepney.io.blocking", None)
    queue = FakeQueue(_job("a", status=JobStatus.RUNNING))
    with caplog.at_level(logging.INFO):
        tracker = desktop_icon.start_desktop_progress(queue, None, platform="linux")
        assert tracker is not None
        assert tracker._done.wait(10)

    assert not caplog.records
    assert queue.listeners == []
