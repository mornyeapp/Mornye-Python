"""Quality fallback walks the tiers across every service: Hi-Res Lossless from
each service in turn, and only then Lossless from the first one again.

DownloadService runs one engine per service (LegacyDownloadAdapter scopes the
options to it), so this has to be ordered there: each engine on its own would
fall back to Lossless before the next service was ever asked for Hi-Res.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from mornye import DownloadRequest, MornyeConfig
from mornye.application import DownloadService, LegacyDownloadAdapter, ProviderResolver
from mornye.application import download_engine
from mornye.core.models import DownloadResult
from mornye.core.providers import ProviderProfile


def _run(monkeypatch, *, quality, allow_fallback, has):
    """`has`: service -> the tier it can deliver. Returns the runs made, as
    (service, quality, allow_fallback)."""
    runs: list[tuple[str, str, bool]] = []
    rank = {"LOSSLESS": 1, "HI_RES_LOSSLESS": 2}

    class FakeDownloader:
        def __init__(self, options):
            self.options = options

        async def run_async(self, source):
            service = self.options.services[0]
            wanted = self.options.quality
            runs.append((service, wanted, self.options.allow_fallback))
            good = rank[has[service]] >= rank.get(wanted, 1)
            if good or self.options.allow_fallback:
                return DownloadResult.ok(
                    service, f"/music/{service}.flac", source=source
                )
            return DownloadResult.fail(service, "Quality below requested")

    monkeypatch.setattr(download_engine, "MornyeDownloader", FakeDownloader)
    services = list(has)
    options = SimpleNamespace(
        services=services, quality=quality, allow_fallback=allow_fallback
    )
    config = MornyeConfig()
    config.download.services = services
    config.download.quality = quality
    config.download.allow_fallback = allow_fallback
    config.download.retries = 0
    report = asyncio.run(
        DownloadService(
            provider_resolver=ProviderResolver(
                [ProviderProfile(name) for name in services]
            ),
            provider_executor=LegacyDownloadAdapter.from_options(options),
        ).download(DownloadRequest(sources=["spotify:track:x"], config=config))
    )
    return runs, report


def test_every_service_is_asked_for_hi_res_before_any_falls_back(monkeypatch):
    runs, report = _run(
        monkeypatch,
        quality="HI_RES_LOSSLESS",
        allow_fallback=True,
        has={"ext:tidal-web": "LOSSLESS", "ext:qobuz-web": "HI_RES_LOSSLESS"},
    )

    assert runs == [
        ("ext:tidal-web", "HI_RES_LOSSLESS", False),
        ("ext:qobuz-web", "HI_RES_LOSSLESS", False),
    ]
    assert report.succeeded[0].provider == "ext:qobuz-web"


def test_lossless_starts_again_from_the_first_service(monkeypatch):
    runs, report = _run(
        monkeypatch,
        quality="HI_RES_LOSSLESS",
        allow_fallback=True,
        has={
            "ext:tidal-web": "LOSSLESS",
            "ext:qobuz-web": "LOSSLESS",
            "ext:amazon": "LOSSLESS",
        },
    )

    assert runs == [
        ("ext:tidal-web", "HI_RES_LOSSLESS", False),
        ("ext:qobuz-web", "HI_RES_LOSSLESS", False),
        ("ext:amazon", "HI_RES_LOSSLESS", False),
        ("ext:tidal-web", "LOSSLESS", True),
    ]
    assert report.succeeded[0].provider == "ext:tidal-web"


def test_with_fallback_off_each_service_keeps_the_requested_quality(monkeypatch):
    runs, _report = _run(
        monkeypatch,
        quality="HI_RES_LOSSLESS",
        allow_fallback=False,
        has={"ext:tidal-web": "LOSSLESS", "ext:qobuz-web": "LOSSLESS"},
    )

    assert runs == [
        ("ext:tidal-web", "HI_RES_LOSSLESS", False),
        ("ext:qobuz-web", "HI_RES_LOSSLESS", False),
    ]


def test_a_service_with_an_open_circuit_is_skipped_in_every_pass(monkeypatch):
    # Each run hands the engine one service, and the engine keeps a provider
    # whose circuit is open when it is the only one left — so before the fix
    # a broken Deezer was still asked on every track.
    from mornye.core import provider_circuit

    provider_circuit.reset()
    monkeypatch.delenv(provider_circuit.THRESHOLD_ENV, raising=False)
    for _ in range(3):
        provider_circuit.record_failure("ext:deezer", "HTTP 503 for /dl/dzr")
    try:
        runs, report = _run(
            monkeypatch,
            quality="HI_RES_LOSSLESS",
            allow_fallback=True,
            has={
                "ext:tidal-web": "LOSSLESS",
                "ext:deezer-web": "LOSSLESS",
                "ext:qobuz-web": "LOSSLESS",
            },
        )
    finally:
        provider_circuit.reset()

    assert [service for service, _q, _f in runs] == [
        "ext:tidal-web",
        "ext:qobuz-web",
        "ext:tidal-web",
    ]
    assert report.succeeded[0].provider == "ext:tidal-web"


def test_an_open_circuit_is_ignored_when_every_service_has_one(monkeypatch):
    from mornye.core import provider_circuit

    provider_circuit.reset()
    monkeypatch.delenv(provider_circuit.THRESHOLD_ENV, raising=False)
    for name in ("ext:tidal", "ext:qobuz"):
        for _ in range(3):
            provider_circuit.record_failure(name, "HTTP 503")
    try:
        runs, _report = _run(
            monkeypatch,
            quality="LOSSLESS",
            allow_fallback=False,
            has={"ext:tidal-web": "LOSSLESS", "ext:qobuz-web": "LOSSLESS"},
        )
    finally:
        provider_circuit.reset()

    assert runs[0][0] == "ext:tidal-web"


# ── A whole album is one source ─────────────────────────────────────────────
# Its result used to be the first track's: an album whose first track was
# already on disk came back a success even when the first service lacked
# five of its songs, and the next service (or tier) was never asked for them.


def _run_album(monkeypatch, *, has):
    """`has`: service -> the album tracks it can deliver. Returns the runs
    made, the tracks on disk afterwards and the report."""
    on_disk = {"t1"}
    album = ["t1", "t2", "t3"]
    runs: list[tuple[str, str]] = []

    class FakeDownloader:
        def __init__(self, options):
            self.options = options
            self._last_results = {}

        async def run_async(self, source):
            service = self.options.services[0]
            runs.append((service, self.options.quality))
            for track in album:
                if track in on_disk:
                    result = DownloadResult.skipped_result(
                        service, f"/music/{track}.flac"
                    )
                elif track in has[service]:
                    on_disk.add(track)
                    result = DownloadResult.ok(service, f"/music/{track}.flac")
                else:
                    result = DownloadResult.fail(service, "not on this service")
                self._last_results[track] = result
            return None

    monkeypatch.setattr(download_engine, "MornyeDownloader", FakeDownloader)
    services = list(has)
    options = SimpleNamespace(
        services=services, quality="HI_RES_LOSSLESS", allow_fallback=True
    )
    config = MornyeConfig()
    config.download.services = services
    config.download.quality = "HI_RES_LOSSLESS"
    config.download.allow_fallback = True
    config.download.retries = 0
    report = asyncio.run(
        DownloadService(
            provider_resolver=ProviderResolver(
                [ProviderProfile(name) for name in services]
            ),
            provider_executor=LegacyDownloadAdapter.from_options(options),
        ).download(DownloadRequest(sources=["spotify:album:x"], config=config))
    )
    return runs, on_disk, report


def test_an_album_goes_on_to_the_next_service_for_the_tracks_it_lacks(monkeypatch):
    runs, on_disk, report = _run_album(
        monkeypatch,
        has={"ext:tidal-web": {"t2"}, "ext:qobuz-web": {"t3"}},
    )

    assert runs[:2] == [
        ("ext:tidal-web", "HI_RES_LOSSLESS"),
        ("ext:qobuz-web", "HI_RES_LOSSLESS"),
    ]
    assert len(runs) == 2
    assert on_disk == {"t1", "t2", "t3"}
    assert not report.failed


def test_an_album_still_short_after_every_service_keeps_what_it_got(monkeypatch):
    runs, on_disk, report = _run_album(
        monkeypatch,
        has={"ext:tidal-web": {"t2"}, "ext:qobuz-web": set()},
    )

    # Every service at every tier was asked for the missing track…
    assert runs == [
        ("ext:tidal-web", "HI_RES_LOSSLESS"),
        ("ext:qobuz-web", "HI_RES_LOSSLESS"),
        ("ext:tidal-web", "LOSSLESS"),
        ("ext:qobuz-web", "LOSSLESS"),
    ]
    # …and the album is not a failure for the tracks it did get.
    assert on_disk == {"t1", "t2"}
    assert not report.failed


def test_each_run_is_told_which_services_come_after_it(monkeypatch):
    # The engine of a run sees only its own service: without this list a
    # circuit opening partway through an album made every track left wait
    # for that service instead of going on to the next one.
    seen: list[tuple[str, list[str]]] = []

    class FakeDownloader:
        def __init__(self, options):
            self.options = options

        async def run_async(self, source):
            service = self.options.services[0]
            seen.append((service, list(self.options.next_services)))
            if self.options.allow_fallback:
                return DownloadResult.ok(service, f"/music/{service}.flac")
            return DownloadResult.fail(service, "Quality below requested")

    monkeypatch.setattr(download_engine, "MornyeDownloader", FakeDownloader)
    services = ["ext:tidal-web", "ext:qobuz-web"]
    options = SimpleNamespace(
        services=services, quality="HI_RES_LOSSLESS", allow_fallback=True
    )
    config = MornyeConfig()
    config.download.services = services
    config.download.quality = "HI_RES_LOSSLESS"
    config.download.allow_fallback = True
    config.download.retries = 0
    asyncio.run(
        DownloadService(
            provider_resolver=ProviderResolver(
                [ProviderProfile(name) for name in services]
            ),
            provider_executor=LegacyDownloadAdapter.from_options(options),
        ).download(DownloadRequest(sources=["spotify:track:x"], config=config))
    )

    assert seen == [
        ("ext:tidal-web", ["ext:qobuz-web"]),
        ("ext:qobuz-web", ["ext:tidal-web"]),
        ("ext:tidal-web", ["ext:qobuz-web"]),
    ]
