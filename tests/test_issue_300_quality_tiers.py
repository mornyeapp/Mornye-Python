"""Issue #300: with quality fallback ON, the strict Hi-Res pass that
fallback walks first reported "quality fallback is off" and counted every
16-bit answer as a provider failure in the extension health panel."""

from __future__ import annotations

from types import SimpleNamespace

from mornye.application import download_engine as DE


def test_a_tier_pass_says_why_it_is_strict() -> None:
    tier = SimpleNamespace(quality_tier_pass=True)
    off = SimpleNamespace(quality_tier_pass=False)
    assert "fallback is off" not in DE._strict_reason(tier)
    assert DE._strict_reason(off) == "quality fallback is off"


def test_a_tier_miss_is_not_a_provider_failure() -> None:
    tier = SimpleNamespace(quality_tier_pass=True)
    off = SimpleNamespace(quality_tier_pass=False)
    miss = "Quality below requested: got 16-bit/44.1 kHz stereo, wanted HI_RES_LOSSLESS"
    assert DE._is_tier_miss(tier, miss)
    # With fallback really off it is the answer the user asked to see.
    assert not DE._is_tier_miss(off, miss)
    assert not DE._is_tier_miss(tier, "HTTP 503")


def test_the_tier_walk_marks_every_strict_pass(monkeypatch) -> None:
    import asyncio

    seen = []

    async def one_pass(metadata, output_dir, providers, opts, position, is_album):
        seen.append((opts.quality, opts.allow_fallback, opts.quality_tier_pass))
        return DE.DownloadResult.fail("x", "nope")

    monkeypatch.setattr(DE, "_download_one_pass_async", one_pass)
    monkeypatch.setattr(DE, "_restore_metadata", lambda *a: None)
    meta = SimpleNamespace(title="T", artists="A")
    asyncio.run(
        DE._download_by_tier_async(
            meta,
            "/tmp",
            [object()],
            DE.DownloadOptions(output_dir="/tmp", quality="HI_RES_LOSSLESS"),
            1,
            False,
            meta,
            ["HI_RES_LOSSLESS", "LOSSLESS"],
        )
    )
    assert seen == [("HI_RES_LOSSLESS", False, True), ("LOSSLESS", True, False)]


def test_the_download_service_tier_walk_is_marked_too(monkeypatch) -> None:
    import mornye.downloader as downloader_mod
    from mornye.application.legacy_download_adapter import LegacyDownloadAdapter

    built = []
    monkeypatch.setattr(
        downloader_mod, "MornyeDownloader", lambda opts: built.append(opts)
    )
    adapter = LegacyDownloadAdapter(
        object(), options=DE.DownloadOptions(output_dir="/tmp", allow_fallback=True)
    )
    adapter.use_quality("HI_RES_LOSSLESS", False)
    adapter._provider_downloader("tidal")
    adapter.use_quality("LOSSLESS", True)
    adapter._provider_downloader("tidal")
    assert [(o.allow_fallback, o.quality_tier_pass) for o in built] == [
        (False, True),
        (True, False),
    ]
