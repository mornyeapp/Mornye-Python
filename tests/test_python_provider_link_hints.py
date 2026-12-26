import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.core.base import BaseProvider
from mornye.core.models import DownloadResult, TrackMetadata
from mornye.extensions import python_provider


def _metadata() -> TrackMetadata:
    """Build Spotify metadata for testing Python provider ID adaptation."""
    return TrackMetadata(
        id="0JYt03Y1nb8wHWxPBkVncG",
        title="Example",
        artists="Artist",
        album="Album",
        album_artist="Artist",
        external_url="https://open.spotify.com/track/0JYt03Y1nb8wHWxPBkVncG",
    )


def test_native_ids_are_extracted_from_provider_links() -> None:
    """Verify numeric track IDs and Amazon ASINs are extracted from provider URLs."""
    assert (
        python_provider._native_track_id("tidal", "https://tidal.com/browse/track/123")
        == "123"
    )
    assert (
        python_provider._native_track_id("qobuz", "https://open.qobuz.com/track/456")
        == "456"
    )
    assert (
        python_provider._native_track_id(
            "amazon", "https://music.amazon.com/tracks/B012345678"
        )
        == "B012345678"
    )


def test_python_hint_adapts_tidal_id_without_editing_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Tidal ID adaptation preserves the original Spotify external URL."""

    class FakeResolver:
        async def resolve_provider_url_async(
            self, source_url: str, provider: str
        ) -> str:
            """Require a Tidal lookup and return a deterministic native track URL."""
            assert provider == "tidal"
            return "https://tidal.com/browse/track/123"

    monkeypatch.setattr(python_provider, "LinkResolver", FakeResolver)
    fake_provider = type("Provider", (), {"name": "tidal"})()

    adapted = asyncio.run(
        python_provider._metadata_with_provider_hint(fake_provider, _metadata())
    )

    assert adapted.id == "tidal_123"
    assert adapted.external_url == _metadata().external_url


@pytest.mark.parametrize(
    ("isrc", "filename_format", "expected"),
    [
        ("USQX92405794", "{isrc} - {title}", "USQX92405794 - Example.flac"),
        ("USQX92405794", "{isrc}", "USQX92405794.flac"),
        ("USQX92405794", "{album}/{isrc}", "Album/USQX92405794.flac"),
        ("USQX92405794", lambda metadata, **_: metadata.isrc, "USQX92405794.flac"),
        # No ISRC to use: the key at least keeps the names apart.
        ("", "{isrc}", "qobuz_1234567.flac"),
    ],
)
def test_qobuz_lookup_key_stays_out_of_the_file_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path, isrc, filename_format, expected
) -> None:
    """The extension looks the track up by `qobuz_<id>` but names it by its ISRC."""
    seen: list[str] = []

    class QobuzProvider(BaseProvider):
        name = "qobuz"

        async def download_track_async(self, metadata, output_dir, **kwargs):
            seen.append(metadata.isrc)
            path = self._build_output_path(
                metadata, output_dir, kwargs["filename_format"], 1, False, False, False
            )
            return DownloadResult.ok(self.name, str(path))

    class FakeManager:
        def __init__(self, **_kwargs) -> None: ...

        def preload_python_modules(self) -> None: ...

        def find_python_extension(self, name: str) -> str:
            return name

        def get_installed(self, name: str) -> SimpleNamespace:
            return SimpleNamespace(name=name)

    class FakeResolver:
        async def resolve_provider_url_async(self, _url: str, _provider: str) -> str:
            return "https://open.qobuz.com/track/1234567"

    monkeypatch.setattr(python_provider, "ExtensionManager", FakeManager)
    monkeypatch.setattr(python_provider, "LinkResolver", FakeResolver)
    monkeypatch.setattr(
        python_provider, "_load", lambda _ext: SimpleNamespace(provider=QobuzProvider)
    )

    provider = python_provider.PythonExtensionProvider("qobuz")
    result = asyncio.run(
        provider.download_track_async(
            _metadata().model_copy(update={"isrc": isrc}),
            str(tmp_path),
            filename_format=filename_format,
        )
    )

    assert seen == ["qobuz_1234567"]
    assert Path(result.file_path) == (tmp_path / expected).resolve()
