from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, cast

from mornye.core.config import DownloadRequest
from mornye.core.models import DownloadResult, TrackMetadata
from mornye.application.provider_executor import ProviderExecutor

if TYPE_CHECKING:
    from mornye.downloader import DownloadOptions


class LegacyDownloadAdapter(ProviderExecutor):
    """Compatibility adapter that keeps the legacy downloader behind the
    application-layer execution contract.

    The app layer uses the provider resolver to pick a candidate, then hands the
    final provider + source pair to this adapter. The adapter bridges back into
    the legacy downloader implementation without exposing its orchestration
    details to the rest of the codebase.
    """

    def __init__(
        self,
        downloader: object,
        prefetched: dict[str, TrackMetadata] | None = None,
        options: object | None = None,
        forward_metadata: bool = False,
    ) -> None:
        super().__init__()
        self._downloader = downloader
        self._prefetched = prefetched or {}
        self._options = options
        self._last_result: DownloadResult | None = None
        #: Tracks of the last collection run that were neither downloaded
        #: nor already on disk (see incomplete_tracks).
        self._incomplete_tracks = 0
        #: Whether the last run had nothing to do: its tracks were dropped.
        self._all_dropped = False
        self._forward_metadata = forward_metadata
        #: (tier, allow_fallback) for the next provider runs, set by
        #: DownloadService while it walks the quality tiers; None keeps the
        #: options' own quality.
        self._quality: tuple[str, bool] | None = None
        #: The services DownloadService asks after the next provider run
        #: (DownloadOptions.next_services).
        self._next_services: list[str] = []

    @property
    def can_scope_quality(self) -> bool:
        """Whether each provider run can be given its own quality tier: only
        when the adapter builds a fresh engine per provider from options."""
        return self._options is not None

    def use_quality(self, tier: str | None, allow_fallback: bool = True) -> None:
        """Run the next providers at `tier` (strict unless `allow_fallback`),
        or with the options' own quality again when `tier` is None."""
        self._quality = (tier, allow_fallback) if tier else None

    def use_next_services(self, names: list[str]) -> None:
        """Tell the next provider run which services come after it, so a
        track whose service is failing is left to them instead of waiting."""
        self._next_services = list(names)

    @property
    def downloader(self) -> Any:
        """Return the wrapped engine for compatibility lifecycle wiring."""
        return self._downloader

    @property
    def last_result(self) -> DownloadResult | None:
        """Return the latest structured result exposed by the legacy engine."""
        return self._last_result

    @property
    def incomplete_tracks(self) -> int:
        """How many tracks the last album/playlist run did not get.

        A collection link runs as one source, and its result is the first
        track's: an album where the first service lacked five songs at the
        requested tier came back as a success, and DownloadService never
        asked the next service (or the next tier) for those five. This count
        is what lets it go on. Always 0 after a single-track run, whose own
        result already says whether it failed.
        """
        return self._incomplete_tracks

    @property
    def all_dropped(self) -> bool:
        """True when the last run left out every track as dropped by the user:
        it has no result, and the source neither failed nor succeeded."""
        return self._all_dropped

    @property
    def forwards_metadata(self) -> bool:
        return self._forward_metadata

    def set_prefetched(self, metadata: dict[str, TrackMetadata]) -> None:
        self._prefetched = dict(metadata)

    def set_output_dir(self, output_dir: str) -> None:
        """Keep both the adapter options and wrapped legacy engine in sync."""
        for options in (
            self._options,
            getattr(self._downloader, "_opts", None),
        ):
            if options is not None and hasattr(options, "output_dir"):
                setattr(options, "output_dir", output_dir)

    async def resolve_metadata(self, source: str) -> object:
        """Compatibility bridge for callers still using legacy metadata APIs."""
        resolver = getattr(self._downloader, "_resolve_metadata_async", None)
        if not callable(resolver):
            raise AttributeError(
                "legacy downloader does not implement _resolve_metadata_async()"
            )
        return await resolver(source)

    async def run_async(self, source: str | list[str], **kwargs: Any) -> Any:
        runner = getattr(self._downloader, "run_async")
        return await runner(source, **kwargs)

    async def run_csv_async(self, path: str, **kwargs: Any) -> Any:
        runner = getattr(self._downloader, "run_csv_async")
        return await runner(path, **kwargs)

    async def run_playlists_async(self, urls: list[str], **kwargs: Any) -> Any:
        runner = getattr(self._downloader, "run_playlists_async")
        return await runner(urls, **kwargs)

    @staticmethod
    def options_for(request: DownloadRequest) -> object:
        """Translate request configuration into legacy downloader options."""
        from mornye.downloader import DownloadOptions

        config = request.config
        return DownloadOptions(
            output_dir=str(config.output.directory),
            services=list(config.download.services),
            filename_format=config.output.filename_format,
            use_artist_subfolders=config.output.artist_subfolders,
            use_album_subfolders=config.output.album_subfolders,
            album_folder_year=config.output.album_folder_year,
            create_playlist_subfolders=config.output.playlist_subfolders,
            quality=config.download.quality,
            allow_fallback=config.download.allow_fallback,
            preferred_service=config.download.preferred_service,
            fallback_services=config.download.fallback_services,
            max_concurrent_downloads=config.download.max_concurrent,
            track_max_retries=config.download.retries,
            timeout_s=config.download.timeout,
            resume=config.download.resume,
            metadata_delay_min_s=config.download.metadata_delay_min_s,
            metadata_delay_max_s=config.download.metadata_delay_max_s,
            provider_delay_min_s=config.download.provider_delay_min_s,
            provider_delay_max_s=config.download.provider_delay_max_s,
            auto_rate_limit_cooldown=config.download.auto_rate_limit_cooldown,
            embed_lyrics=config.lyrics.enabled,
            lyrics_providers=config.lyrics.providers,
            save_lrc=config.lyrics.save_lrc,
            apple_lyrics_word_by_word=config.lyrics.word_by_word,
            save_animated_artwork=config.metadata.save_animated_artwork,
            enrich_metadata=config.metadata.enrich,
            enrich_providers=config.metadata.providers,
            animated_artwork_api_url=config.metadata.animated_artwork_api_url,
            output_path=None,
        )

    @classmethod
    def from_options(
        cls,
        options: object,
        prefetched: dict[str, TrackMetadata] | None = None,
        forward_metadata: bool = True,
    ) -> LegacyDownloadAdapter:
        from mornye.downloader import MornyeDownloader
        from mornye.extensions.provider import apply_legacy_endpoint_options

        apply_legacy_endpoint_options(options)
        return cls(
            MornyeDownloader(cast("DownloadOptions", options)),
            prefetched=prefetched,
            options=options,
            forward_metadata=forward_metadata,
        )

    def _service_name(self, provider: str) -> str:
        """Map an application provider id to the legacy service spelling."""
        configured = list(getattr(self._options, "services", []) or [])
        normalized = (
            provider.removeprefix("ext:").removesuffix("-web").removesuffix("-py")
        )
        for service in configured:
            service_id = (
                str(service)
                .removeprefix("ext:")
                .removesuffix("-web")
                .removesuffix("-py")
            )
            if service_id == normalized:
                return str(service)
        return provider if provider.startswith("ext:") else f"ext:{provider}-web"

    def _provider_downloader(self, provider: str) -> object:
        """Create a legacy engine constrained to one application provider."""
        if self._options is None:
            return self._downloader

        from mornye.downloader import MornyeDownloader

        scoped_options = cast("DownloadOptions", copy.copy(self._options))
        scoped_options.services = [self._service_name(provider)]
        scoped_options.next_services = list(self._next_services)
        if self._quality is not None:
            scoped_options.quality, scoped_options.allow_fallback = self._quality
            # Strict only because fallback walks the tiers (issue #300).
            scoped_options.quality_tier_pass = bool(
                getattr(self._options, "allow_fallback", True)
                and not scoped_options.allow_fallback
            )
        return MornyeDownloader(scoped_options)

    async def execute(self, provider: str, source: str) -> None:
        self._last_result = None
        self._incomplete_tracks = 0
        self._all_dropped = False
        downloader = self._provider_downloader(provider)
        before = getattr(downloader, "_dropped", 0)

        def nothing_left() -> bool:
            self._all_dropped = getattr(
                downloader, "_dropped", 0
            ) > before and not getattr(downloader, "_last_results", None)
            return self._all_dropped

        batch_runner = getattr(downloader, "run_tracks_async", None)
        # Only a source that *is* one of the prefetched tracks goes through the
        # track runner. A whole album/playlist link arrives here alongside the
        # metadata of every track in it (DownloadService resolves the request
        # up front), and run_tracks_async() downloads whatever it is handed as
        # loose tracks — so the playlist subfolder was never created and the
        # files landed straight in the download folder (issue #265). The
        # collection link needs run_async(), which knows it is a playlist.
        if source in self._prefetched and callable(batch_runner):
            result = await batch_runner([source], prefetched=self._prefetched)
            if isinstance(result, DownloadResult):
                self._last_result = result
            elif not nothing_left():
                self._last_result = self._result_from_engine(
                    downloader, provider, source
                )
            return
        runner = getattr(downloader, "run_async", None)
        if runner is None:
            raise AttributeError("legacy downloader does not implement run_async()")
        if callable(runner):
            result = runner(source)
            if hasattr(result, "__await__"):
                result = await result
            if isinstance(result, DownloadResult):
                self._last_result = result
            elif not nothing_left():
                self._last_result = self._result_from_engine(
                    downloader, provider, source
                )
            self._incomplete_tracks = self._count_incomplete(downloader)

    @staticmethod
    def _count_incomplete(downloader: object) -> int:
        results = getattr(downloader, "_last_results", {})
        if not isinstance(results, dict):
            return 0
        return sum(
            1
            for result in results.values()
            if isinstance(result, DownloadResult)
            and not result.success
            and not result.skipped
        )

    def _result_from_engine(
        self, downloader: object, provider: str, source: str
    ) -> DownloadResult:
        results = getattr(downloader, "_last_results", {})
        if isinstance(results, dict):
            for result in results.values():
                if isinstance(result, DownloadResult):
                    return result.model_copy(
                        update={"provider": provider, "source": source}
                    )
        raise RuntimeError("legacy downloader returned no structured result")

    async def __call__(self, provider: str, source: str) -> None:
        await self.execute(provider, source)
