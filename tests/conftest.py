"""Shared test setup.

The suite was reaching the network and installing real extensions. Any test
that builds the `--web` app runs its lifespan, which constructs an
`ExtensionManager` with `auto_install_downloads=True`; that reads whatever
registries the developer happens to have in `.env` or the environment,
downloads whatever they list, and unpacks it into `~/.mornye/extensions`.

So the suite was slow, dependent on someone else's server being up, and
capable of modifying the machine it ran on — and its results depended on
the developer's own configuration, which is the opposite of what a test
suite is for.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile

import pytest

# Before anything of mornye is imported: whatever a test writes without a
# folder of its own lands here, never in the developer's ~/.mornye. The real
# utilities extension is read from there, so that opt-in keeps it.
if os.environ.get("MORNYE_TEST_REAL_EXT_DIR") != "1":
    _data_dir = tempfile.TemporaryDirectory(prefix="mornye-tests-")
    os.environ["MORNYE_DATA_DIR"] = _data_dir.name
    os.environ.pop("MORNYE_CACHE_DIR", None)

_OPTIONAL_UTILITIES_TESTS = {
    "test_app_api_mixins.py",
    "test_canvas.py",
    "test_canvas_sidecar.py",
    "test_disc_number_from_album.py",
    "test_extension_metadata.py",
    "test_m4a_no_roundtrip.py",
    "test_mono_page_fallback.py",
    "test_parse_spotify_url_id_shape.py",
    "test_playcount_throttle.py",
    "test_post_download_command_gate.py",
    "test_progress_and_csv_counters.py",
    "test_rate_limit_logging.py",
    "test_release_date_hydration.py",
    "test_search_mixin.py",
    "test_subscriptions.py",
    "test_solver_profile_cleanup.py",
    "test_solver_turnstile_locate.py",
    "test_solver_virtual_display.py",
    "test_solver_grant_capture.py",
    "test_signed_session_backoff.py",
    "test_signed_session_errors.py",
    "test_signed_session_status.py",
    "test_spotify_metadata_nulls.py",
    "test_track_isrc_wiring.py",
    "test_tui_signed_sessions.py",
}


def pytest_collection_modifyitems(config, items):
    """Skip optional utility-backed tests until the real utilities extension is
    intentionally enabled for a run.

    These tests import `mornye.core.*` modules supplied by the user-installed
    `utilities.sflx` package. They do not belong in the default suite when the
    project runs in its isolated-extension test mode, but they can be exercised
    explicitly with `MORNYE_TEST_REAL_EXT_DIR=1`.
    """
    if os.environ.get("MORNYE_TEST_REAL_EXT_DIR") == "1":
        return
    skip = pytest.mark.skip(
        reason="requires user-installed utilities extension; opt in with MORNYE_TEST_REAL_EXT_DIR=1"
    )
    for item in list(items):
        if item.fspath and item.fspath.basename in _OPTIONAL_UTILITIES_TESTS:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _real_utility_modules(request, monkeypatch):
    """Points a test file's utility imports at the real modules.

    `from mornye.core import solver` at the top of a file binds the lazy proxy
    in `mornye.core`, not the module it loads. A stub set on the proxy is
    never seen by the module's own functions, so a test that stubbed the
    solver launched a real Chromium instead.

    Without MORNYE_TEST_REAL_EXT_DIR=1 nothing is loaded here, but importing
    `mornye.app` during collection, before the extension folder is isolated,
    already loads the modules of an extension installed on this machine.
    """
    from mornye.core import _UtilityModuleProxy
    from mornye.extensions.utilities import load_module

    load = os.environ.get("MORNYE_TEST_REAL_EXT_DIR") == "1"
    for name, value in list(vars(request.module).items()):
        if isinstance(value, _UtilityModuleProxy):
            if load:
                real = load_module(value.__name__.rsplit(".", 1)[-1])
            else:
                real = sys.modules.get(value.__name__, value)
            monkeypatch.setattr(request.module, name, real)


_SPOTIFY_URL = re.compile(
    r"^(?:https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:user/[^/]+/)?"
    r"|spotify:(?:user:[^:]+:)?)"
    r"(?P<type>track|album|playlist|artist|show|episode)[/:](?P<id>[0-9A-Za-z]+)"
)


def _stand_in_parse_spotify_url(url: str) -> dict:
    """A minimal `parse_spotify_url` for runs without the utilities extension.

    The real one ships in `utilities.sflx`, which the isolated suite does not
    install. Tests that merely *route* on a link's type (subscriptions, the
    web API) were failing there because the placeholder raises, and callers
    read that as \"not a Spotify link\". Tests of the real parser are in the
    opt-in list above and still need the extension.
    """
    match = _SPOTIFY_URL.match((url or "").strip())
    if match is None:
        raise ValueError(f"Not a Spotify link: {url!r}")
    return {"type": match["type"], "id": match["id"]}


@pytest.fixture(autouse=True)
def _fresh_provider_circuits():
    """Each test starts with every provider's circuit closed: the breaker
    is process-wide, and fake providers failing in one test would otherwise
    be skipped in the next."""
    from mornye.core import provider_circuit

    provider_circuit.reset()
    yield
    provider_circuit.reset()


@pytest.fixture(autouse=True)
def _spotify_url_parser_without_extension(monkeypatch):
    """Gives link-routing tests a parser when the extension is absent."""
    if os.environ.get("MORNYE_TEST_REAL_EXT_DIR") == "1":
        return
    monkeypatch.setattr(
        "mornye.core.spotify_metadata.parse_spotify_url",
        _stand_in_parse_spotify_url,
        raising=False,
    )


@pytest.fixture(autouse=True)
def _no_installed_flacora_extensions(monkeypatch):
    """The Flacora extensions installed on this machine (~/.mornye/flacora)
    join the download services and the provider lists; a test sees none of
    them unless it points MORNYE_DATA_DIR at a folder of its own, as
    tests/test_flacora_extensions.py does."""
    from mornye.extensions import flacora

    real = flacora.load_installed

    def isolated() -> list:
        return real() if os.environ.get("MORNYE_DATA_DIR") else []

    monkeypatch.setattr(flacora, "load_installed", isolated)


@pytest.fixture(autouse=True)
def _no_registry_bootstrap(request, monkeypatch):
    """Neutralises the automatic registry fetch for every test.

    Patched at `ensure_download_providers` rather than by blanking the
    environment: registry URLs are merged from the environment, `.env` files
    *and* the saved GUI config (see registry_config.effective_urls), so
    unsetting a variable is not enough to be sure nothing is reachable.

    A test that genuinely exercises the bootstrap opts back in with
    `@pytest.mark.uses_registry` — tests/test_core_logic.py's
    dedup-per-process checks do, and pass their own fake registry URL.
    """
    if request.node.get_closest_marker("uses_registry"):
        return

    from mornye.extensions.manager import ExtensionManager

    monkeypatch.setattr(
        ExtensionManager,
        "ensure_download_providers",
        lambda self, registry_url=None: None,
    )


@pytest.fixture(autouse=True)
def _isolated_download_dir(request, monkeypatch, tmp_path_factory):
    """Keeps the suite out of the user's real music library.

    `MornyeAPI.__init__` starts every instance at DEFAULT_DOWNLOAD_DIR —
    ~/Music/Mornye — and several code paths mkdir it before doing
    anything else. `--web-multiuser` is the loud one: webapp's ApiRegistry
    gives each account its own folder under the base download dir, so
    merely logging a test account in left `alice-2bd806c9` and
    `bob-81b637d8` sitting in the developer's library, in among their
    actual albums (tests/test_webapp_multiuser.py,
    test_webapp_isolation.py, test_webapi_integration.py all did it).
    test_playcount_throttle.py had already worked around the same thing one
    test at a time; this closes it for the whole suite.

    Only the constant is moved, not `paths.default_download_dir()` itself.
    Modules and tests that did `from ... import default_download_dir` at
    import time hold the original function and would not see a patch there
    anyway, so patching it buys nothing and makes the two disagree — which
    is a difference some tests quite reasonably assert on.

    The stand-in still ends in "Music/Mornye": that suffix is itself
    asserted, and a temporary directory is no reason to change the shape of
    the path under test.
    """
    if request.node.get_closest_marker("uses_real_download_dir"):
        return

    import os

    stand_in = os.path.join(str(tmp_path_factory.mktemp("home")), "Music", "Mornye")
    monkeypatch.setattr("mornye.app.DEFAULT_DOWNLOAD_DIR", stand_in)


@pytest.fixture(autouse=True)
def _isolated_extension_dir(request, monkeypatch, tmp_path_factory):
    """Keeps anything that *does* install from touching ~/.mornye."""
    if (
        request.node.get_closest_marker("uses_real_ext_dir")
        or os.environ.get("MORNYE_TEST_REAL_EXT_DIR") == "1"
    ):
        return
    monkeypatch.setenv("MORNYE_EXT_DIR", str(tmp_path_factory.mktemp("extensions")))


@pytest.fixture(autouse=True)
def _isolated_tui_theme(monkeypatch, tmp_path_factory):
    """The theme picked with `t` is saved; keep it out of ~/.mornye and
    from carrying over from one test to the next."""
    base = tmp_path_factory.mktemp("tui_theme")
    monkeypatch.setenv("MORNYE_TUI_THEME_FILE", str(base / "tui-theme"))


@pytest.fixture(autouse=True)
def _isolated_extension_storage(monkeypatch, tmp_path_factory):
    """Keeps extension `storage.set` (extensions/storage.py) out of ~/.mornye
    and away from the real OS credential store."""
    base = tmp_path_factory.mktemp("extension_storage")
    monkeypatch.setattr("mornye.extensions.storage.storage_dir", lambda: base)
    monkeypatch.setenv("MORNYE_EXT_STORAGE_NO_KEYRING", "1")


@pytest.fixture(autouse=True)
def _no_extension_enrichment(request, monkeypatch):
    """Keeps tagging from starting Node runtimes and reaching the services.

    Enrichment asks every installed JavaScript extension for its metadata
    (core/extension_enrichment.py). The extension directory is already a
    temporary one, but a test that installs something, or points at a real
    directory, would otherwise enrich over the network from inside the suite.
    """
    if request.node.get_closest_marker("uses_extension_enrichment"):
        return
    monkeypatch.setenv("MORNYE_ENRICH_EXTENSIONS", "0")


@pytest.fixture(autouse=True)
def _no_subscription_lookup(request, monkeypatch):
    """Following a link reads its picture and description from Spotify
    (core/subscriptions.describe_async). Tests get no details instead of a
    network call; a test that drives the lookup itself opts out."""
    if request.node.get_closest_marker("uses_subscription_lookup"):
        return

    async def _nothing(url, *, client=None):
        return {"name": "", "image_url": "", "subtitle": ""}

    monkeypatch.setattr("mornye.core.subscriptions.describe_async", _nothing)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "uses_subscription_lookup: test exercises subscriptions.describe_async "
        "(with its own client); the autouse no-op is skipped",
    )
    config.addinivalue_line(
        "markers",
        "uses_system_clipboard: test exercises tui/clipboard.py's command lookup "
        "(faking every command); the autouse switch-off is skipped",
    )
    config.addinivalue_line(
        "markers",
        "uses_extension_enrichment: test exercises enrichment through extensions "
        "(with its own fakes); the autouse switch-off is skipped",
    )
    config.addinivalue_line(
        "markers",
        "uses_registry: test drives ExtensionManager.ensure_download_providers "
        "itself (with its own URL); the autouse no-op is skipped",
    )
    config.addinivalue_line(
        "markers",
        "uses_real_ext_dir: test needs the configured extension directory "
        "rather than a temporary one",
    )
    config.addinivalue_line(
        "markers",
        "uses_real_download_dir: test needs the configured download directory "
        "rather than a temporary one",
    )


@pytest.fixture(autouse=True)
def _no_system_clipboard(request, monkeypatch):
    """Keeps the TUI's copy keys off the developer's real clipboard.

    Ctrl+Y and Ctrl+O run pbcopy / xclip / wl-copy / clip when one is found
    (tui/clipboard.py). A test pressing them would otherwise replace whatever
    the person running the suite had copied. Tests of that route fake
    `native_copy` themselves; one that tests the command lookup itself opts
    out with `@pytest.mark.uses_system_clipboard`.
    """
    if request.node.get_closest_marker("uses_system_clipboard"):
        return
    from mornye.tui import clipboard

    monkeypatch.setattr(clipboard, "_native_command", lambda: None)


@pytest.fixture(autouse=True)
def _no_pypi_version_lookup(monkeypatch):
    """The TUI banner asks PyPI for the latest version; never from a test."""
    from mornye.tui import branding

    monkeypatch.setattr(branding, "FETCH_PUBLISHED", False)
    monkeypatch.setattr(branding, "_PUBLISHED_VERSION", "")


@pytest.fixture(autouse=True)
def _isolated_staged_queue(monkeypatch, tmp_path_factory):
    """The Queue page's to-do list lives in the cache dir; never the real one."""
    from mornye.core import staged_queue

    path = tmp_path_factory.mktemp("staged") / "staged-queue.json"
    monkeypatch.setattr(staged_queue, "_file", lambda: path)


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch, tmp_path_factory):
    """Points core/db.py at a throwaway file for every test.

    Without this the suite would read and write ~/.mornye/mornye.db —
    the developer's real queue, download log and subscriptions — for the same
    reasons _isolated_extension_dir exists.
    """
    from mornye.core import db

    db_file = tmp_path_factory.mktemp("db") / "mornye.db"
    monkeypatch.setenv(db.DB_PATH_ENV, str(db_file))
    db.reset_for_tests()
    yield
    db.reset_for_tests()


@pytest.fixture(autouse=True)
def _capable_terminal(monkeypatch):
    """Pins the terminal capabilities the TUI reads, instead of inheriting.

    `branding.plain_terminal()` answers from NO_COLOR / TERM /
    MORNYE_PLAIN_TUI, so every test that asserts how the TUI *looks* was
    really asserting something about the terminal that happened to run it:
    green under a developer's xterm, red under `NO_COLOR=1` and red on the
    Windows runner, which sets no TERM at all. Same class of leak as the
    fixtures above — the suite's result depended on the machine.

    Pinned to the fancy form because that is what those tests describe. The
    handful that want the ASCII fallback set their own variable with
    monkeypatch and still win: this only fills in a baseline.
    """
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("MORNYE_PLAIN_TUI", raising=False)


@pytest.fixture(autouse=True)
def _no_catalogue_probe(monkeypatch):
    """A list import asks whether the catalogue can be reached when a search
    comes back empty (core/csv_source.py): never from a test. A test of the
    offline case passes its own `online`."""

    async def reachable() -> bool:
        return True

    monkeypatch.setattr("mornye.core.csv_source._catalogue_reachable", reachable)


@pytest.fixture(autouse=True)
def _no_share_auto_mount(monkeypatch):
    """A share that is not mounted is mounted by Mornye (core/share_mount.py),
    which runs osascript or gio and reads the saved network destinations:
    never from a test. tests/test_share_mount.py calls the real function
    through the reference it took at import time."""
    monkeypatch.setattr("mornye.core.share_mount.auto_mount", lambda *a, **k: False)
