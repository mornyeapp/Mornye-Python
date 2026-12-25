"""Why each provider failed, read off the DownloadReport, and low disk space."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from mornye.application import download_engine as DE
from mornye.application.download_service import DownloadService
from mornye.application.legacy_download_adapter import LegacyDownloadAdapter
from mornye.core import provider_circuit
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
    provider_failure,
)
from mornye.extensions.provider import _answer_kind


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
