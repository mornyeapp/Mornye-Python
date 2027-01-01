"""Flacora extensions: package install, manifest checks, and a real run."""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import sys
import zipfile

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mornye.core.models import TrackMetadata
from mornye.extensions import flacora

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="the fake extension is a shell script"
)

SCRIPT = """#!/bin/sh
# args: <url> --output <dir> --quality <value> --cover-size <value>
url="$1"; out="$3"; quality="$5"; cover="$7"
echo '@flacora {"event":"stage","text":"Downloading"}'
printf '0123456789' > "$out/Song.flac"
echo '@flacora {"event":"progress","value":0.5}'
if [ "$url" = "https://tidal.com/browse/track/404" ]; then
  echo "Error: Track not found"
  exit 3
fi
# Moved into place: a file emptied first could be measured at 0 bytes.
printf 'fLaC%s-%s' "$quality" "$cover" > "$out/Song.part"
mv "$out/Song.part" "$out/Song.flac"
echo "@flacora {\\"event\\":\\"saved\\",\\"path\\":\\"$out/Song.flac\\"}"
echo "env=$FLACORA_EVENTS data=$MY_DATA" >&2
"""


def manifest(**overrides):
    plat = flacora.platform_key()
    base = {
        "id": "fake-tidal",
        "name": "Fake Tidal",
        "version": "1.0.0",
        "package_format": 3,
        "services": ["Tidal"],
        "hosts": ["tidal.com"],
        "executable": {plat: "bin/fake"},
        "args": ["{url}", "--output", "{output}"],
        "env": {"MY_DATA": "{data}"},
        "options": [
            {
                "key": "quality",
                "label": "Quality",
                "default": "cd",
                "choices": [
                    {"value": "cd", "label": "CD", "audio_quality": "cd"},
                    {"value": "hires", "label": "Hi-Res", "audio_quality": "hires"},
                    {
                        "value": "hires-lower",
                        "label": "Hi-Res or lower",
                        "audio_quality": "hires",
                        "allow_lower_quality": True,
                    },
                ],
                "args": ["--quality", "{value}"],
            },
            {
                "key": "cover-size",
                "label": "Cover Art Size",
                "default": "1400",
                "choices": [
                    {"value": "500", "label": "500 px"},
                    {"value": "1400", "label": "1400 px"},
                ],
                "args": ["--cover-size", "{value}"],
            },
        ],
    }
    base.update(overrides)
    return base


def build_zip(man: dict, script: str = SCRIPT) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("extension.json", json.dumps(man))
        info = zipfile.ZipInfo("bin/fake")
        info.external_attr = (0o100755) << 16
        zf.writestr(info, script)
    return buf.getvalue()


def encrypt(plain: bytes) -> bytes:
    nonce = b"\x01" * 12
    return (
        b"FEXT\x01"
        + nonce
        + AESGCM(b"Flacora extension package key v1").encrypt(nonce, plain, b"FEXT\x01")
    )


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    # Never download CloakBrowser, nor find the machine's own copy.
    monkeypatch.setenv("MORNYE_CLOAKBROWSER_AUTO_INSTALL", "0")
    monkeypatch.delenv("CLOAKBROWSER_EXECUTABLE", raising=False)
    from mornye.extensions import cloakbrowser

    monkeypatch.setattr(cloakbrowser, "_flacora_app_homes", lambda: [])
    return tmp_path / "data"


def meta() -> TrackMetadata:
    return TrackMetadata(
        id="spotify_x",
        title="Song",
        artists="Artist",
        album="Album",
        album_artist="Artist",
        external_url="https://tidal.com/browse/track/1",
    )


def test_encrypted_package_installs_and_lists(tmp_path):
    pkg = tmp_path / "fake.fext"
    pkg.write_bytes(encrypt(build_zip(manifest())))
    installed = flacora.install_package(pkg)
    assert installed.manifest.service_name == "ext:flacora-fake-tidal"
    assert flacora.status_problem(installed) is None
    assert os.access(installed.executable(), os.X_OK)
    assert [i.manifest.id for i in flacora.load_installed()] == ["fake-tidal"]
    assert flacora.remove("fake-tidal")
    assert flacora.load_installed() == []


def test_damaged_and_unsafe_packages_are_refused(tmp_path):
    damaged = bytearray(encrypt(build_zip(manifest())))
    damaged[-1] ^= 1
    (tmp_path / "bad.fext").write_bytes(bytes(damaged))
    with pytest.raises(flacora.FlacoraError, match="decrypt"):
        flacora.install_package(tmp_path / "bad.fext")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("extension.json", json.dumps(manifest()))
        zf.writestr("../escape", "x")
    (tmp_path / "evil.zip").write_bytes(buf.getvalue())
    with pytest.raises(flacora.FlacoraError, match="unsafe path"):
        flacora.install_package(tmp_path / "evil.zip")
    assert not (tmp_path / "data" / "flacora" / "escape").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "Bad Id"}, "Invalid extension id"),
        ({"hosts": []}, "no hosts"),
        ({"args": ["--output", "{output}"]}, "never pass"),
        ({"executable": {"macos-arm64": "../x"}}, "inside the extension"),
        ({"env": {"PATH": "/tmp"}}, "cannot override"),
        ({"hosts": ["evil..com"]}, "invalid host"),
    ],
)
def test_manifest_rules_match_flacora(change, message):
    with pytest.raises(flacora.FlacoraError, match=message):
        flacora.parse_manifest(json.dumps(manifest(**change)))


def test_fill_in_is_single_pass():
    values = {"url": "https://tidal.com/x?{output}", "output": "/o"}
    assert flacora.fill_in("{url}", values) == "https://tidal.com/x?{output}"
    assert flacora.fill_in("--q={value}", values, "hires") == "--q=hires"


def test_host_matching():
    assert flacora.host_matches(["tidal.com"], "listen.tidal.com")
    assert not flacora.host_matches(["tidal.com"], "eviltidal.com")
    assert flacora.url_host("https://user:pw@tidal.com/") == ""


def test_provider_runs_the_extension(tmp_path):
    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    flacora.save_option_pick("fake-tidal", "cover-size", "500")

    provider = flacora.FlacoraExtensionProvider("ext:flacora-fake-tidal")
    seen: list[tuple[int, int]] = []
    provider._progress_cb = lambda done, total: seen.append((done, total))
    out = tmp_path / "out"
    result = asyncio.run(provider.download_track_async(meta(), str(out)))

    assert result.success, result.error
    assert result.provider == "ext:flacora-fake-tidal"
    assert result.source == "https://tidal.com/browse/track/1"
    final = out / "Song - Artist.flac"
    assert result.file_path == str(final.resolve())
    # No quality asked: the manifest's default quality, the saved cover size.
    assert final.read_bytes() == b"fLaCcd-500"
    # A bare fraction reaches the bar as the bytes in the staging folder
    # and the size they imply, not as "500 of 1000 bytes".
    assert (10, 20) in seen
    # The staging folder is gone.
    assert [p.name for p in out.iterdir()] == ["Song - Artist.flac"]


def test_provider_reports_the_extension_error(tmp_path):
    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    provider = flacora.FlacoraExtensionProvider("fake-tidal")
    track = meta().model_copy(
        update={"external_url": "https://tidal.com/browse/track/404"}
    )
    result = asyncio.run(provider.download_track_async(track, str(tmp_path / "out")))
    assert not result.success
    assert result.error == "exit code 3: Track not found"


def test_factory_builds_flacora_providers(tmp_path):
    from types import SimpleNamespace

    from mornye.application.provider_factory import build_providers_for_name

    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    opts = SimpleNamespace(ext_dir=None, timeout_s=None)
    providers = build_providers_for_name("ext:flacora-fake-tidal", opts)
    assert [p.name for p in providers] == ["ext:flacora-fake-tidal"]
    assert build_providers_for_name("ext:flacora-missing", opts) == []


def test_cli_install_and_list(tmp_path, monkeypatch, capsys):
    from mornye import launcher

    pkg = tmp_path / "fake.fext"
    pkg.write_bytes(encrypt(build_zip(manifest())))
    monkeypatch.setattr(sys, "argv", ["mornye", "--flacora-install", str(pkg)])
    with pytest.raises(SystemExit) as exit_info:
        launcher._cli_flacora()
    assert exit_info.value.code == 0
    assert "a source of Tidal" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["mornye", "--flacora-list"])
    with pytest.raises(SystemExit):
        launcher._cli_flacora()
    out = capsys.readouterr().out
    assert "a source of Tidal" in out and "cover-size = 1400" in out
    assert "quality: follows the download quality setting" in out


def test_cli_installs_several_packages_and_skips_a_bad_one(
    tmp_path, monkeypatch, capsys
):
    from mornye import launcher

    first = tmp_path / "fake.fext"
    first.write_bytes(encrypt(build_zip(manifest())))
    second = tmp_path / "other.zip"
    second.write_bytes(build_zip(manifest(id="other-tidal", name="Other Tidal")))
    bad = tmp_path / "bad.fext"
    bad.write_bytes(b"nope")
    monkeypatch.setattr(
        sys, "argv", ["mornye", "--flacora-install", str(first), str(bad), str(second)]
    )
    with pytest.raises(SystemExit) as exit_info:
        launcher._cli_flacora()
    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert "Installed Fake Tidal" in captured.out
    assert "Installed Other Tidal" in captured.out
    assert "Not installed:" in captured.err and "bad.fext" in captured.err
    assert {i.manifest.id for i in flacora.load_installed()} == {
        "fake-tidal",
        "other-tidal",
    }


# ---------------------------------------------------------------------------
# Resolvers, lookups, GUI API
# ---------------------------------------------------------------------------

SPOTIFY_ID = "4uLU6hMCjMI75M1A2tKUQC"

RESOLVER = """#!/bin/sh
echo '@flacora {"event":"links","links":{"Tidal":"https://tidal.com/browse/track/1","Bad":"http://insecure.example/x"}}'
"""

LYRICS = """#!/bin/sh
file="$1"
printf '[00:01.00]hello' > "${file%.flac}.lrc"
echo "Saved ${file%.flac}.lrc (15 bytes)"
"""

TAGGER = """#!/bin/sh
printf 'TAGGED:%s' "$3" >> "$1"
echo "@flacora {\\"event\\":\\"saved\\",\\"path\\":\\"$1\\"}"
"""


def install(tmp_path, man: dict, script: str):
    pkg = tmp_path / f"{man['id']}.zip"
    pkg.write_bytes(build_zip(man, script))
    return flacora.install_package(pkg)


def resolver_manifest():
    return manifest(
        id="fake-resolver",
        name="Fake Resolver",
        kind="resolver",
        hosts=["open.spotify.com"],
        args=["{url}"],
        env={},
        options=[],
    )


def lyrics_manifest():
    return manifest(
        id="fake-lyrics",
        name="Fake Lyrics",
        kind="lyrics",
        hosts=[],
        args=["{file}"],
        env={},
        options=[],
    )


def tagger_manifest():
    return manifest(
        id="fake-tagger",
        name="Fake Tagger",
        kind="metadata",
        writes_tags=True,
        hosts=["tidal.com"],
        args=["{file}", "--url", "{url}"],
        env={},
        options=[],
    )


def test_catalog_rules_match_flacora():
    with pytest.raises(flacora.FlacoraError, match="Tag writers"):
        flacora.parse_manifest(json.dumps(manifest(writes_tags=True)))
    with pytest.raises(flacora.FlacoraError, match="Catalog extensions"):
        flacora.parse_manifest(json.dumps(manifest(catalog=True)))
    parsed = flacora.parse_manifest(json.dumps(tagger_manifest()))
    assert parsed.writes_tags and parsed.is_lookup


def test_resolver_supplies_the_link_when_mornye_has_none(tmp_path, monkeypatch):
    from mornye.core.link_resolver import LinkResolver

    async def no_links(self, url):
        return {}

    monkeypatch.setattr(LinkResolver, "_get_resolve_links_by_url_async", no_links)
    monkeypatch.setattr(flacora, "_LINK_CACHE", {})
    install(tmp_path, manifest(), SCRIPT)
    install(tmp_path, resolver_manifest(), RESOLVER)

    links = asyncio.run(
        flacora.resolver_links(f"https://open.spotify.com/track/{SPOTIFY_ID}")
    )
    assert links == {"Tidal": "https://tidal.com/browse/track/1"}

    provider = flacora.FlacoraExtensionProvider("fake-tidal")
    track = meta().model_copy(update={"id": SPOTIFY_ID, "external_url": ""})
    result = asyncio.run(provider.download_track_async(track, str(tmp_path / "out")))
    assert result.success, result.error
    assert result.source == "https://tidal.com/browse/track/1"


def empty_flac(path):
    """A FLAC with a STREAMINFO block and no audio: enough for mutagen."""
    # min/max block size, sample rate, channels - 1, bits per sample - 1
    bits = (4096 << 256) | (4096 << 240) | (44100 << 172) | (1 << 169) | (15 << 164)
    info = bits.to_bytes(34, "big")
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + info)
    return path


TAG_LYRICS = """#!/bin/sh
# Answers with the title it finds in the file's tags, as real ones search.
file="$1"
title=$(LC_ALL=C grep -a -o 'TITLE=[A-Za-z ]*' "$file" | head -1 | cut -d= -f2)
printf '[00:01.00]%s' "$title" > "${file%.flac}.lrc"
echo "@flacora {\\"event\\":\\"saved\\",\\"path\\":\\"${file%.flac}.lrc\\"}"
"""


def test_a_lyrics_extension_answers_from_a_tagged_copy(tmp_path):
    install(tmp_path, lyrics_manifest(), TAG_LYRICS)
    song = empty_flac(tmp_path / "Song.flac")
    before = song.read_bytes()

    text = asyncio.run(
        flacora.fetch_lyrics("fake-lyrics", song, {"TITLE": "Hello", "ARTIST": "A"})
    )
    assert text == "[00:01.00]Hello"
    # The download itself is untouched and gets no stray .lrc.
    assert song.read_bytes() == before
    assert not song.with_suffix(".lrc").exists()
    # Only lyrics extensions answer, and only for a FLAC.
    install(tmp_path, tagger_manifest(), TAGGER)
    assert asyncio.run(flacora.fetch_lyrics("fake-tagger", song, {})) == ""
    assert (
        asyncio.run(flacora.fetch_lyrics("fake-lyrics", tmp_path / "x.mp3", {})) == ""
    )


def test_the_lyrics_pipeline_ranks_a_flacora_provider(tmp_path, monkeypatch):
    from mornye.core import lyrics

    monkeypatch.setattr(
        lyrics, "get_cached_response", lambda *a, **k: None, raising=False
    )
    install(tmp_path, lyrics_manifest(), TAG_LYRICS)
    song = empty_flac(tmp_path / "Song.flac")

    async def fetch():
        return await lyrics.fetch_lyrics_async(
            "Hello",
            "Artist",
            "Album",
            0,
            "",
            "",
            providers=["flacora:fake-lyrics"],
            file_path=str(song),
        )

    text, provider = asyncio.run(fetch())
    assert provider == "flacora:fake-lyrics"
    assert "[00:01.00]Hello" in text

    # Without the file (asked before the download) it has nothing to say.
    async def without_file():
        return await lyrics.fetch_lyrics_async(
            "Other", "Artist", "Album", 0, "", "", providers=["flacora:fake-lyrics"]
        )

    assert asyncio.run(without_file()) == ("", "")


def test_metadata_extensions_run_in_order_and_on_their_hosts(tmp_path):
    install(tmp_path, tagger_manifest(), TAGGER)
    install(tmp_path, lyrics_manifest(), LYRICS)
    song = tmp_path / "lib" / "Song.flac"
    song.parent.mkdir()
    song.write_bytes(b"fLaC")

    ids = flacora.lookup_ids(["deezer", "flacora:fake-tagger", "flacora:fake-lyrics"])
    assert ids == ["fake-tagger", "fake-lyrics"]

    # A lyrics extension is not a metadata one; a Tidal tag writer skips Spotify.
    spotify = "https://open.spotify.com/track/x"
    assert asyncio.run(flacora.run_metadata(ids, song, spotify)) == []
    assert song.read_bytes() == b"fLaC"

    report = asyncio.run(
        flacora.run_metadata(ids, song, "https://tidal.com/browse/track/1")
    )
    assert report == ["Fake Tagger: Song.flac"]
    assert song.read_bytes() == b"fLaCTAGGED:https://tidal.com/browse/track/1"


def test_the_tagger_runs_the_picked_metadata_extensions(tmp_path, monkeypatch):
    from mornye.core import tagger

    install(tmp_path, tagger_manifest(), TAGGER)
    song = tmp_path / "Song.flac"
    song.write_bytes(b"fLaC")
    source = "https://tidal.com/browse/track/1"

    asyncio.run(tagger._run_flacora_metadata(song, meta(), ["deezer"], source))
    assert song.read_bytes() == b"fLaC"
    asyncio.run(
        tagger._run_flacora_metadata(song, meta(), ["flacora:fake-tagger"], source)
    )
    assert song.read_bytes().endswith(source.encode())


def test_lyrics_and_metadata_extensions_join_the_provider_lists(tmp_path):
    from mornye.api_mixins.extension_health import ExtensionHealthMixin

    install(tmp_path, lyrics_manifest(), LYRICS)
    install(tmp_path, tagger_manifest(), TAGGER)
    install(tmp_path, manifest(), SCRIPT)

    api = ExtensionHealthMixin()
    lyric_rows = [
        r
        for r in api.get_lyrics_extensions()["extensions"]
        if r["id"].startswith("flacora:")
    ]
    assert lyric_rows == [
        {
            "id": "flacora:fake-lyrics",
            "name": "fake-lyrics",
            "label": "Fake Lyrics (Flacora)",
        }
    ]
    assert api.get_metadata_extensions()["extensions"] == [
        {
            "id": "flacora:fake-tagger",
            "name": "fake-tagger",
            "label": "Fake Tagger (Flacora)",
        }
    ]


def test_the_extension_check_includes_flacora_extensions(tmp_path, monkeypatch):
    status_script = """#!/bin/sh
if [ "$1" = "--status" ]; then
  echo '@flacora {"event":"services","services":["Tidal"]}'
  exit 0
fi
"""
    install(
        tmp_path,
        manifest(services=["Tidal", "Qobuz"], status=["--status"]),
        status_script,
    )
    install(
        tmp_path,
        lyrics_manifest() | {"status_url": "https://lyrics.example/health"},
        LYRICS,
    )

    async def answer(manifest, url):
        return {
            "id": "status",
            "label": "Status endpoint",
            "url": url,
            "ok": True,
            "required": True,
            "latency": 5,
            "detail": "HTTP 200",
        }

    monkeypatch.setattr(flacora, "_probe_endpoint", answer)

    listed = asyncio.run(flacora.check_health(probe=False))
    assert [r["name"] for r in listed] == ["flacora-fake-lyrics", "flacora-fake-tidal"]
    assert all(r["ok"] is None for r in listed)

    rows = {r["name"]: r for r in asyncio.run(flacora.check_health())}
    tidal = rows["flacora-fake-tidal"]
    assert tidal["display_name"] == "Fake Tidal (Flacora)"
    assert [(c["label"], c["ok"]) for c in tidal["checks"]] == [
        ("Tidal", True),
        ("Qobuz", False),
    ]
    assert tidal["ok"] is True
    assert (
        rows["flacora-fake-lyrics"]["checks"][0]["url"]
        == "https://lyrics.example/health"
    )

    only = asyncio.run(flacora.check_health(["flacora-fake-lyrics"]))
    assert [r["name"] for r in only] == ["flacora-fake-lyrics"]


@pytest.mark.parametrize(
    "check, status, body, expected",
    [
        (None, 200, None, True),
        (None, 503, None, False),
        ({"type": "health"}, 200, {"status": "degraded"}, True),
        ({"type": "health"}, 200, {"status": "unhealthy"}, False),
        ({"type": "health"}, 200, {"nope": 1}, None),
        (
            {"type": "nonempty_array", "field": "items"},
            200,
            {"items": [{"id": "1"}]},
            True,
        ),
        ({"type": "nonempty_array", "field": "items"}, 200, {"items": []}, None),
    ],
)
def test_status_endpoints_are_read_as_flacora_reads_them(check, status, body, expected):
    m = flacora.parse_manifest(
        json.dumps(manifest(status_response=check) if check else manifest())
    )
    assert flacora._endpoint_verdict(m, status, body)[0] is expected


def test_flacora_downloaders_join_the_reliability_list(tmp_path):
    from mornye.api_mixins.extension_health import ExtensionHealthMixin

    install(tmp_path, manifest(), SCRIPT)
    install(tmp_path, lyrics_manifest(), LYRICS)
    index = ExtensionHealthMixin()._installed_extension_index()
    assert index["ext:flacora-fake-tidal"]["version"] == "1.0.0"
    assert "ext:flacora-fake-lyrics" not in index


def test_gui_api_installs_configures_and_removes(tmp_path):
    import base64

    from mornye.api_mixins.flacora import FlacoraMixin

    api = FlacoraMixin()
    data = base64.b64encode(encrypt(build_zip(manifest()))).decode()
    result = api.install_flacora_extension(data, "fake.fext")
    assert result["ok"], result
    row = result["extensions"][0]
    assert row["service"] == "ext:flacora-fake-tidal" and row["problem"] == ""
    # Quality follows Mornye's Download setting: not offered here.
    assert row["follows_quality"] is True
    assert [o["key"] for o in row["options"]] == ["cover-size"]
    assert row["options"][0]["value"] == "1400"

    result = api.set_flacora_option("fake-tidal", "cover-size", "500")
    assert result["extensions"][0]["options"][0]["value"] == "500"
    assert not api.set_flacora_option("fake-tidal", "cover-size", "nope")["ok"]
    refused = api.set_flacora_option("fake-tidal", "quality", "hires")
    assert not refused["ok"] and "download quality" in refused["error"]
    assert not api.install_flacora_extension("not base64!", "x.fext")["ok"]

    assert api.remove_flacora_extension("fake-tidal")["extensions"] == []
    assert not api.remove_flacora_extension("fake-tidal")["ok"]


def test_flacora_downloaders_join_the_services_they_serve(tmp_path):
    from mornye.extensions.catalog import _fold_in_flacora_downloaders

    install(tmp_path, manifest(), SCRIPT)
    install(
        tmp_path,
        manifest(
            id="multi",
            name="Multi",
            services=["Qobuz", "Amazon Music"],
            hosts=["qobuz.com", "music.amazon.com"],
        ),
        SCRIPT,
    )
    install(tmp_path, resolver_manifest(), RESOLVER)
    rows = _fold_in_flacora_downloaders(
        [
            {
                "id": "tidal",
                "label": "Tidal",
                "extensions": ["tidal-web"],
                "primary": "tidal-web",
            }
        ]
    )
    by_id = {r["id"]: r for r in rows}
    # No row of their own: they are sources of Tidal, Qobuz, Amazon.
    assert sorted(by_id) == ["amazon", "qobuz", "tidal"]
    assert by_id["tidal"]["extensions"] == ["tidal-web", "ext:flacora-fake-tidal"]
    assert by_id["tidal"]["primary"] == "tidal-web"
    assert by_id["qobuz"]["extensions"] == ["ext:flacora-multi"]
    assert by_id["amazon"]["extensions"] == ["ext:flacora-multi"]


def test_a_service_tries_its_flacora_downloaders_after_its_own(tmp_path):
    from types import SimpleNamespace

    from mornye.application.provider_factory import build_providers_for_name

    install(tmp_path, manifest(), SCRIPT)
    opts = SimpleNamespace(
        ext_dir=str(tmp_path / "no-mornye-extensions"), timeout_s=None
    )
    providers = build_providers_for_name("tidal", opts)
    assert [(p.name, p.service) for p in providers] == [
        ("ext:flacora-fake-tidal", "tidal")
    ]
    assert build_providers_for_name("qobuz", opts) == []
    # "-web" asks for the JS extension only.
    assert all(
        p.name != "ext:flacora-fake-tidal"
        for p in build_providers_for_name("tidal-web", opts)
    )


def test_under_a_service_its_own_link_comes_first():
    links = {
        "qobuz": "https://open.qobuz.com/track/1",
        "tidal": "https://tidal.com/browse/track/2",
    }
    hosts = ["qobuz.com", "open.qobuz.com", "tidal.com"]
    assert (
        flacora._pick_link(links, hosts, "tidal") == "https://tidal.com/browse/track/2"
    )
    assert flacora._pick_link(links, hosts, "qobuz") == "https://open.qobuz.com/track/1"
    assert flacora._pick_link(links, hosts, "deezer") in links.values()


def test_web_changes_are_admin_only():
    from mornye import webapp

    for name in webapp.FLACORA_ADMIN_METHODS:
        assert name in webapp.ALLOWED_METHODS
    assert "install_flacora_extension" in webapp.FLACORA_ADMIN_METHODS
    assert "get_flacora_extensions" not in webapp.FLACORA_ADMIN_METHODS


@pytest.mark.parametrize(
    ("quality", "allow_fallback", "expected"),
    [
        ("HI_RES_LOSSLESS", False, "hires"),
        ("HI_RES_LOSSLESS", True, "hires-lower"),
        ("HI_RES", False, "hires"),
        ("DOLBY_ATMOS", False, "hires"),
        ("LOSSLESS", True, "cd"),
        ("LOSSLESS", False, "cd"),
        ("27", False, "hires"),
    ],
)
def test_quality_follows_mornyes_download_quality(
    tmp_path, quality, allow_fallback, expected
):
    install(tmp_path, manifest(), SCRIPT)
    provider = flacora.FlacoraExtensionProvider("fake-tidal")
    out = tmp_path / "out"
    result = asyncio.run(
        provider.download_track_async(
            meta(), str(out), quality=quality, allow_fallback=allow_fallback
        )
    )
    assert result.success, result.error
    assert (out / "Song - Artist.flac").read_bytes() == f"fLaC{expected}-1400".encode()


def test_best_stands_in_when_there_is_no_exact_quality():
    option = flacora.Option(
        key="q",
        label="Q",
        choices=[flacora.Choice("max", "Max", audio_quality="best")],
        args=[],
    )
    assert option.choice_for("LOSSLESS", True) == "max"
    assert option.choice_for("HI_RES_LOSSLESS", False) == "max"
    plain = flacora.Option(
        key="c", label="C", choices=[flacora.Choice("a", "A")], args=[]
    )
    assert not plain.is_quality and plain.choice_for("LOSSLESS", True) is None


def test_a_saved_quality_pick_is_ignored(tmp_path):
    install(tmp_path, manifest(), SCRIPT)
    # As an older build could have saved it.
    flacora._write_json(
        flacora.option_picks_path(), {"fake-tidal": {"quality": "hires"}}
    )
    provider = flacora.FlacoraExtensionProvider("fake-tidal")
    out = tmp_path / "out"
    asyncio.run(provider.download_track_async(meta(), str(out), quality="LOSSLESS"))
    assert (out / "Song - Artist.flac").read_bytes() == b"fLaCcd-1400"


def test_a_rate_limited_list_check_is_busy_not_down(monkeypatch):
    import httpx

    calls = []

    def reply(request):
        calls.append(request.headers["user-agent"])
        return httpx.Response(503, headers={"Retry-After": "1"})

    real_client = httpx.AsyncClient

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(reply), **kwargs)

    async def no_wait(_s):
        return None

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(flacora.asyncio, "sleep", no_wait)
    m = flacora.parse_manifest(
        json.dumps(manifest(status_response={"type": "nonempty_array", "field": "x"}))
    )
    check = asyncio.run(flacora._probe_endpoint(m, "https://api.example/x"))
    assert check["ok"] is None and "rate limiting" in check["detail"]
    assert len(calls) == 2  # one retry
    assert not calls[0].startswith("python-httpx")
    assert flacora._retry_after_s("30") is None


SLOW = """#!/bin/sh
# Starts a "browser" of its own, then works for a long time.
sleep 300 &
echo $! > "$3/child.pid"
sleep 300
"""


def _gone(pid: int) -> bool:
    import os
    import time

    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_exiting_mornye_kills_running_extensions_and_their_children(tmp_path):
    install(tmp_path, manifest(id="slow", options=[], env={}), SLOW)
    installed = flacora.load_installed()[0]
    out = tmp_path / "out"
    out.mkdir()

    async def run_and_exit():
        task = asyncio.create_task(
            flacora.run_extension(installed, url="https://tidal.com/x", output=str(out))
        )
        for _ in range(100):
            if (out / "child.pid").exists() and flacora._running:
                break
            await asyncio.sleep(0.05)
        (pid,) = flacora._running
        assert flacora._running_path().exists()
        flacora.kill_running()  # what atexit / SIGTERM call
        await task
        return pid

    pid = asyncio.run(run_and_exit())
    child = int((out / "child.pid").read_text())
    assert _gone(pid) and _gone(child)
    assert not flacora._running and not flacora._running_path().exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_a_new_mornye_kills_what_a_dead_one_left_running(tmp_path):
    import os
    import subprocess

    install(tmp_path, manifest(id="slow", options=[], env={}), SLOW)
    exe = str(flacora.load_installed()[0].executable())
    out = tmp_path / "left"
    out.mkdir()
    left = subprocess.Popen(
        [exe, "https://tidal.com/x", "--output", str(out)], start_new_session=True
    )
    stranger = subprocess.Popen(["sleep", "300"], start_new_session=True)
    dead_owner = subprocess.Popen(["true"])
    dead_owner.wait()
    try:
        for _ in range(100):
            if (out / "child.pid").exists():
                break
            import time

            time.sleep(0.05)
        records = flacora._running_dir()
        records.mkdir(parents=True, exist_ok=True)
        entries = [{"pid": left.pid, "exe": exe}, {"pid": stranger.pid, "exe": exe}]
        (records / f"{dead_owner.pid}.json").write_text(json.dumps(entries))
        # A Mornye that is still running keeps its extensions.
        (records / f"{os.getppid()}.json").write_text(json.dumps(entries))

        assert flacora.kill_leftovers() == [left.pid]
        left.wait(5)
        assert _gone(int((out / "child.pid").read_text()))
        assert stranger.poll() is None  # a pid that is not ours is left alone
        assert not (records / f"{dead_owner.pid}.json").exists()
        assert (records / f"{os.getppid()}.json").exists()
    finally:
        stranger.kill()
        left.kill()


def test_the_browser_in_a_group_of_its_own_is_part_of_the_tree():
    table = [
        (100, 1, 100, "extension"),
        (101, 100, 101, "Chromium --user-data-dir=x"),  # its own group
        (102, 101, 101, "Chromium Helper"),
        (200, 1, 200, "something else"),
    ]
    assert flacora._tree_groups(100, table) == {101}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_only_orphaned_browsers_with_our_profile_are_closed(monkeypatch):
    ours = str(flacora.data_path("flacora", "data"))
    table = [
        (300, 1, 300, f"Chromium --user-data-dir={ours}/squigly/cloakbrowser/p"),
        (301, 300, 300, "Chromium Helper"),
        # Still its extension's child: running, not left behind.
        (400, 77, 400, f"Chromium --user-data-dir={ours}/athena/cloakbrowser/p"),
        # The Flacora app's own browser.
        (500, 1, 500, "Chromium --user-data-dir=/Library/Flacora/data/x"),
    ]
    killed = []
    monkeypatch.setattr(flacora, "_process_table", lambda: table)
    monkeypatch.setattr(flacora.os, "killpg", lambda g, s: killed.append(g))
    assert flacora.kill_orphaned_browsers() == [300]
    assert killed == [300]


def test_a_browser_lock_of_another_container_is_removed_first(tmp_path, monkeypatch):
    from mornye.extensions import cloakbrowser

    monkeypatch.setattr(cloakbrowser, "ensure", lambda timeout_s: tmp_path)
    # Fails like Chromium does when it finds the lock of another host.
    script = "#!/bin/sh\n[ ! -L cloakbrowser/old/SingletonLock ] || exit 21\n"
    ext = install(tmp_path, manifest(browser=True), script)
    profiles = flacora.extension_data_dir(ext.manifest.id) / "cloakbrowser"
    locks = {"old": "8cc906649ebc-541", "own": f"{socket.gethostname()}-541"}
    for name, owner in locks.items():
        (profiles / name).mkdir(parents=True)
        (profiles / name / "Cookies").write_text("kept")
        (profiles / name / "SingletonLock").symlink_to(owner)

    def run():
        return asyncio.run(flacora.run_extension(ext, url="https://tidal.com/track/1"))

    # Already running: the lock may be in use under the computer's old name.
    monkeypatch.setitem(flacora._running, 1, str(ext.executable()))
    assert run().error is not None
    monkeypatch.delitem(flacora._running, 1)

    assert run().error is None
    assert not (profiles / "old" / "SingletonLock").is_symlink()
    assert (profiles / "old" / "Cookies").read_text() == "kept"
    # One of this host may be in use: Chromium decides.
    assert (profiles / "own" / "SingletonLock").is_symlink()


WORD_LYRICS = """#!/bin/sh
file="$1"
printf '[00:01.00]<00:01.00>Hello <00:01.50>there<00:02.00>\\n[00:03.00]<00:03.00>Again<00:04.00>' > "${file%.flac}.lrc"
"""


@pytest.mark.parametrize("word_by_word", [True, False])
def test_word_by_word_off_makes_a_flacora_answer_line_synced(tmp_path, word_by_word):
    from mornye.core import lyrics

    install(tmp_path, lyrics_manifest(), WORD_LYRICS)
    song = empty_flac(tmp_path / "Song.flac")

    async def fetch():
        # A title of its own: answers are cached per track and provider.
        return await lyrics.fetch_lyrics_async(
            f"Word by word {word_by_word}",
            "Artist",
            "Album",
            0,
            "",
            "",
            providers=["flacora:fake-lyrics"],
            apple_word_by_word=word_by_word,
            file_path=str(song),
        )

    text, provider = asyncio.run(fetch())
    assert provider == "flacora:fake-lyrics"
    if word_by_word:
        assert "[00:01.00]<00:01.00>Hello <00:01.50>there<00:02.00>" in text
    else:
        assert "[00:01.00]Hello there" in text and "[00:03.00]Again" in text
        assert not lyrics.has_word_timing(text) and "<00:" not in text


def test_flacora_checks_show_under_their_providers():
    own = [
        {
            "name": "tidal-web",
            "display_name": "Tidal",
            "service": "tidal",
            "ok": False,
            "checks": [
                {"id": "api", "label": "Zarz API", "ok": False, "required": True}
            ],
        }
    ]

    def theirs(ext_id, name, kind, services, checks):
        return {
            "name": f"flacora-{ext_id}",
            "display_name": f"{name} (Flacora)",
            "kind": kind,
            "services": services,
            "checks": checks,
        }

    endpoint = [
        {"id": "status", "label": "Status endpoint", "ok": True, "detail": "HTTP 200"}
    ]
    flacora_rows = [
        # A status command answers per service.
        theirs(
            "hera",
            "Hera",
            "downloader",
            ["Tidal", "Qobuz"],
            [
                {"id": "Tidal", "label": "Tidal", "ok": False, "detail": "not working"},
                {"id": "Qobuz", "label": "Qobuz", "ok": True, "detail": "working"},
            ],
        ),
        # An endpoint speaks for every service.
        theirs("apollo", "Apollo", "downloader", ["Tidal"], endpoint),
        theirs("musicbrainz", "MusicBrainz", "metadata", ["MusicBrainz"], endpoint),
        theirs("lrclib", "LRCLIB", "lyrics", ["LRCLIB"], endpoint),
    ]
    rows, lyrics = flacora.group_by_provider(own, flacora_rows)

    by_name = {r["display_name"]: r for r in rows}
    assert list(by_name) == ["MusicBrainz", "Qobuz", "Tidal"]
    tidal = by_name["Tidal"]
    assert [(c["label"], c["ok"]) for c in tidal["checks"]] == [
        ("Zarz API", False),
        ("Hera (Flacora)", False),
        ("Apollo (Flacora)", True),
    ]
    assert tidal["ok"] is True  # one of its APIs works
    assert [(c["label"], c["detail"]) for c in by_name["Qobuz"]["checks"]] == [
        ("Hera (Flacora)", "working")
    ]
    assert by_name["MusicBrainz"]["ok"] is True
    assert own[0]["checks"][-1]["label"] == "Zarz API"  # the input is not changed
    assert [(r["display_name"], [c["label"] for c in r["checks"]]) for r in lyrics] == [
        ("LRCLIB", ["LRCLIB (Flacora)"])
    ]
    # Not probed yet: nothing is known.
    unprobed = [
        dict(r, checks=[dict(c, ok=None) for c in r["checks"]]) for r in flacora_rows
    ]
    rows, _ = flacora.group_by_provider([], unprobed)
    assert all(r["ok"] is None for r in rows)


def test_every_lyrics_source_has_an_endpoint_to_show():
    from mornye.core.health_check import _SERVERS, lyrics_endpoints

    endpoints = lyrics_endpoints()
    assert set(endpoints) == set(_SERVERS)
    assert endpoints["lrclib"] == {"label": "lrclib.net", "url": _SERVERS["lrclib"]}


def _tagged_flac(path, **tags):
    """A FLAC with a STREAMINFO block and no audio: enough to tag."""
    import struct

    from mutagen.flac import FLAC

    info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    info += ((44100 << 44) | (1 << 41) | (15 << 36)).to_bytes(8, "big") + b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)
    audio = FLAC(path)
    for name, value in tags.items():
        audio[name] = value
    audio.save()
    return path


_MB_ANSWER = {
    "source": "https://musicbrainz.org/recording/rec-1",
    "recording": {
        "id": "rec-1",
        "artist-credit": [{"name": "Don Toliver", "artist": {"id": "art-1"}}],
        "first-release-date": "2026-12-04",
        "isrcs": ["USAT22608976"],
        "releases": [
            {
                "id": "deluxe",
                "title": "NITROUS",
                "track-count": 18,
                "status": "Official",
                "release-group": {"id": "rg-1", "primary-type": "Album"},
                "media": [{"track": [{"id": "deluxe-track"}]}],
            },
            {
                "id": "standard",
                "title": "NITROUS",
                "track-count": 16,
                "status": "Official",
                "country": "XW",
                "artist-credit": [{"artist": {"id": "art-1"}}],
                "release-group": {"id": "rg-1", "primary-type": "Album"},
                "media": [{"track": [{"id": "standard-track"}]}],
            },
        ],
    },
}


def test_the_musicbrainz_sidecar_becomes_tags_and_is_deleted(tmp_path) -> None:
    """Flacora's MusicBrainz extension does not tag: it saves the answer as
    "<track>.musicbrainz.json" beside the track. Mornye writes the tags the
    file lacks, keeps those it has, and deletes the JSON."""
    from mutagen.flac import FLAC

    flac = _tagged_flac(
        tmp_path / "DONCHELLA.flac",
        album="NITROUS",
        tracktotal="16",
        isrc="KEEP-ME",
    )
    sidecar = tmp_path / "DONCHELLA.musicbrainz.json"
    sidecar.write_text(json.dumps(_MB_ANSWER), encoding="utf-8")

    left = flacora._absorb_sidecars(flac, [sidecar])

    assert not sidecar.exists()
    assert left and "tag(s) from MusicBrainz" in left[0]
    audio = FLAC(flac)
    assert audio["musicbrainz_trackid"] == ["rec-1"]
    assert audio["musicbrainz_artistid"] == ["art-1"]
    # The standard edition: same title and track count, unlike the Deluxe.
    assert audio["musicbrainz_albumid"] == ["standard"]
    assert audio["musicbrainz_releasetrackid"] == ["standard-track"]
    assert audio["musicbrainz_releasegroupid"] == ["rg-1"]
    assert audio["originaldate"] == ["2026-12-04"]
    assert audio["isrc"] == ["KEEP-ME"]  # already there: not overwritten


def test_an_unreadable_sidecar_is_left_and_reported(tmp_path) -> None:
    flac = _tagged_flac(tmp_path / "t.flac")
    sidecar = tmp_path / "t.musicbrainz.json"
    sidecar.write_text("{not json", encoding="utf-8")

    assert flacora._absorb_sidecars(flac, [sidecar]) == ["t.musicbrainz.json"]
    assert sidecar.exists()


def test_other_saved_files_are_reported_as_before(tmp_path) -> None:
    flac = _tagged_flac(tmp_path / "t.flac")
    cover = tmp_path / "cover.jpg"
    assert flacora._absorb_sidecars(flac, [cover]) == ["cover.jpg"]
