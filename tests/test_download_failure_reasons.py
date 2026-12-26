"""Why each provider failed, read off the DownloadReport, and low disk space."""

from __future__ import annotations

import asyncio
import errno
import json
from collections import namedtuple
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from mornye.application import download_engine as DE
from mornye.application.download_service import DownloadService
from mornye.application.legacy_download_adapter import LegacyDownloadAdapter
from mornye.core import disk_space, error_hints, provider_circuit
from mornye.core.config import DownloadReport, DownloadRequest, MornyeConfig
from mornye.core.errors import (
    ErrorKind,
    HttpNotFoundError,
    NetworkError,
    TrackNotFoundError,
    error_kind_of,
)
from mornye.core.http import AsyncHttpClient
from mornye.core.models import (
    DownloadResult,
    TrackMetadata,
    build_filename,
    provider_failure,
)
from mornye.extensions.provider import _answer_kind

_Usage = namedtuple("_Usage", "total used free")


@pytest.fixture(autouse=True)
def _clean_state():
    provider_circuit.reset()
    DE._NOT_THERE.clear()
    DE._HELD.clear()
    yield
    provider_circuit.reset()
    DE._NOT_THERE.clear()


def _track() -> TrackMetadata:
    return TrackMetadata(
        id="t1", title="Song", artists="Artist", album="Album", album_artist="Artist"
    )


class _Provider:
    handles_metadata_injection = True

    def __init__(self, name: str, error: str, kind: ErrorKind | None = None) -> None:
        self.name, self.error, self.kind, self.calls = name, error, kind, 0

    def set_progress_callback(self, callback: Any) -> None:
        pass

    async def download_track_async(
        self, metadata: Any, output_dir: str, **kwargs: Any
    ) -> DownloadResult:
        self.calls += 1
        return DownloadResult.fail(self.name, self.error, self.kind)


def _engine(tmp_path: Path, providers: list[_Provider]) -> DownloadResult:
    opts = DE.DownloadOptions(output_dir=str(tmp_path))
    return asyncio.run(
        DE.download_one_async(_track(), str(tmp_path), cast(Any, providers), opts)
    )


def _down() -> _Provider:
    return _Provider("ext:tidal", "HTTP 503", ErrorKind.NETWORK_ERROR)


def _missing() -> _Provider:
    return _Provider(
        "ext:qobuz", "Track not available: no match", ErrorKind.TRACK_NOT_FOUND
    )


def _free(monkeypatch: pytest.MonkeyPatch, megabytes: int) -> None:
    monkeypatch.setattr(
        disk_space.shutil,
        "disk_usage",
        lambda path: _Usage(10**12, 0, megabytes * 1024 * 1024),
    )


class _Executor(LegacyDownloadAdapter):
    """Each provider run is one engine pass over that provider alone."""

    def __init__(self, tmp_path: Path, providers: list[_Provider]) -> None:
        super().__init__(downloader=object())
        self.tmp_path = tmp_path
        self.providers = {p.name: p for p in providers}
        self.asked: list[str] = []

    async def execute(self, provider: str, source: str) -> None:
        self.asked.append(provider)
        opts = DE.DownloadOptions(output_dir=str(self.tmp_path))
        self._last_result = await DE.download_one_async(
            _track(),
            str(self.tmp_path),
            cast(Any, [self.providers[f"ext:{provider}"]]),
            opts,
        )


def _report(executor: _Executor) -> DownloadReport:
    config = MornyeConfig()
    config.download.services = ["tidal", "qobuz"]
    source = "spotify:track:t1"
    return asyncio.run(
        DownloadService(provider_executor=executor).download(
            DownloadRequest(
                sources=[source], config=config, prefetched={source: _track()}
            )
        )
    )


def test_engine_lists_every_provider_with_its_kind(tmp_path):
    result = _engine(tmp_path, [_down(), _missing()])

    assert [
        (f.provider, f.error_kind, f.retryable) for f in result.provider_failures
    ] == [
        ("ext:tidal", "NETWORK_ERROR", True),
        ("ext:qobuz", "TRACK_NOT_FOUND", False),
    ]
    assert result.error_kind is None
    dumped = json.loads(result.model_dump_json())
    assert dumped["provider_failures"][1]["error_kind"] == "TRACK_NOT_FOUND"


def test_report_keeps_the_provider_that_was_down(tmp_path):
    report = _report(_Executor(tmp_path, [_down(), _missing()]))

    (failure,) = report.failed
    assert failure.provider == "ext:qobuz"
    assert [(f.provider, f.error_kind) for f in failure.provider_failures] == [
        ("ext:tidal", "NETWORK_ERROR"),
        ("ext:qobuz", "TRACK_NOT_FOUND"),
    ]
    assert failure.error_kind is None
    json.dumps(asdict(failure.provider_failures[0]))


def test_report_kind_when_every_provider_agrees(tmp_path):
    a = _Provider("ext:tidal", "nope", ErrorKind.TRACK_NOT_FOUND)
    (failure,) = _report(_Executor(tmp_path, [a, _missing()])).failed
    assert failure.error_kind == "TRACK_NOT_FOUND"


def test_unstated_cause_stays_unknown(tmp_path):
    result = _engine(
        tmp_path, [_Provider("ext:tidal", "Track not available: not found")]
    )
    assert result.error_kind is None
    assert result.provider_failures[0].error_kind is None
    assert result.provider_failures[0].retryable is False


def test_low_space_fails_at_once_without_blaming_a_provider(tmp_path, monkeypatch):
    _free(monkeypatch, 120)
    executor = _Executor(tmp_path, [_down(), _missing()])

    (failure,) = _report(executor).failed

    assert failure.reason == f"Not enough disk space in {tmp_path}: 120 MB free"
    assert (failure.error_kind, failure.provider) == ("FILE_IO", "none")
    assert failure.provider_failures == []
    assert executor.asked == ["tidal"]
    assert [p.calls for p in executor.providers.values()] == [0, 0]
    assert provider_circuit.status() == {}


@pytest.mark.parametrize("fmt", ["{title} - {artist}", "{title} [{id}]"])
def test_low_space_still_lets_an_existing_file_be_skipped(tmp_path, monkeypatch, fmt):
    _free(monkeypatch, 1)
    name = build_filename(_track(), fmt=fmt, native_id="42", extension=".m4a")
    (tmp_path / name).write_bytes(b"audio")
    provider = _down()
    opts = DE.DownloadOptions(output_dir=str(tmp_path), filename_format=fmt)

    asyncio.run(
        DE.download_one_async(_track(), str(tmp_path), cast(Any, [provider]), opts)
    )

    assert provider.calls > 0


def test_unknown_free_space_never_blocks(tmp_path, monkeypatch):
    def broken(path: Any) -> Any:
        raise OSError("stale mount")

    monkeypatch.setattr(disk_space.shutil, "disk_usage", broken)
    provider = _down()

    assert disk_space.free_bytes(tmp_path) is None
    _engine(tmp_path, [provider])
    assert provider.calls == 1


def test_a_mount_that_reports_no_size_is_unknown_space(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_space.shutil, "disk_usage", lambda path: _Usage(0, 0, 0))

    assert disk_space.free_bytes(tmp_path) is None


def test_free_space_is_read_from_the_nearest_existing_folder(tmp_path):
    assert disk_space.free_bytes(tmp_path / "not" / "yet") is not None


def test_enospc_is_recognised():
    error = OSError(errno.ENOSPC, "No space left on device")
    assert error_kind_of(error) is ErrorKind.FILE_IO
    assert "disk is full" in error_hints.explain(str(error), "Download")


def test_a_404_is_its_own_kind_and_reads_as_before():
    response = httpx.Response(404, request=httpx.Request("GET", "https://relay/x"))
    with pytest.raises(TrackNotFoundError) as caught:
        AsyncHttpClient("t")._raise_for_status(response)

    error = caught.value
    assert isinstance(error, HttpNotFoundError)
    assert error.kind is ErrorKind.HTTP_NOT_FOUND
    assert not error.is_retryable()
    assert str(error) == str(TrackNotFoundError("t", "https://relay/x"))
    assert error_kind_of(NetworkError("t", "down")) is ErrorKind.NETWORK_ERROR


def test_an_extension_answer_has_a_kind_only_when_it_states_one():
    assert _answer_kind({"error_type": "not_found"}) is ErrorKind.TRACK_NOT_FOUND
    assert _answer_kind({"reason": "not found"}) is None
    assert _answer_kind({"error_type": "download_error"}) is None
    assert provider_failure("a", "x", None, True).retryable is True


@pytest.mark.parametrize("low_space", [False, True])
def test_the_default_flow_reports_every_provider(tmp_path, monkeypatch, low_space):
    providers = {"tidal": _down(), "qobuz": _missing()}
    monkeypatch.setattr(
        DE,
        "_build_providers_for_name",
        lambda name, opts: [providers[name.removeprefix("ext:").removesuffix("-web")]],
    )
    if low_space:
        _free(monkeypatch, 5)
    config = MornyeConfig()
    config.download.services = ["tidal", "qobuz"]
    config.output.directory = tmp_path
    source = "spotify:track:t1"
    adapter = LegacyDownloadAdapter.from_options(
        LegacyDownloadAdapter.options_for(
            DownloadRequest(sources=[source], config=config)
        ),
        prefetched={source: _track()},
    )

    report = asyncio.run(
        DownloadService(provider_executor=adapter).download(
            DownloadRequest(
                sources=[source], config=config, prefetched={source: _track()}
            )
        )
    )

    (failure,) = report.failed
    listed = [(f.provider, f.error_kind) for f in failure.provider_failures]
    if low_space:
        assert (failure.error_kind, listed) == ("FILE_IO", [])
        assert [p.calls for p in providers.values()] == [0, 0]
    else:
        assert list(dict.fromkeys(listed)) == [
            ("ext:tidal", "NETWORK_ERROR"),
            ("ext:qobuz", "TRACK_NOT_FOUND"),
        ]
