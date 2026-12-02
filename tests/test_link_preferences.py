"""Mornye Link: profile and settings sync with the phone app
(core/connect/link_preferences.py, link_sound_sync_protocol.dart)."""

from __future__ import annotations

import base64
import hashlib
import struct
import zlib

import pytest

from mornye.core.connect import link_preferences as lp
from mornye.core.connect.model import CommandError


def png(side: int = 4, shade: int = 0) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + bytes([shade, 0, 0]) * side for _ in range(side))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def prefs(tmp_path):
    sent: list = []
    pages: list = []
    clock = {"now": 1_000}
    p = lp.LinkPreferences(
        tmp_path,
        send=lambda device, message: sent.append((device, message)),
        connected=lambda: ["phone-1"],
        notify_pages=pages.append,
        clock=lambda: clock["now"],
    )
    p.sent, p.pages, p.clock = sent, pages, clock
    return p


def item(kind, key, ms, origin="phone", data=None, deleted=False):
    out = {
        "kind": kind,
        "key": key,
        "updatedMs": ms,
        "origin": origin,
        "deleted": deleted,
    }
    if data is not None:
        out["data"] = data
    return out


def test_both_groups_are_off_until_turned_on(prefs):
    status = prefs.status()
    assert status["syncProfile"] is False and status["syncSettings"] is False
    for op in ("preferences/profile", "preferences/app"):
        with pytest.raises(CommandError) as exc:
            prefs.op(op, "POST", {"items": []})
        assert exc.value.code == "not_found"


def test_sound_preferences_retain_and_forward_settings_and_tombstones(prefs):
    reply = prefs.op(
        "preferences",
        "POST",
        {
            "device": "phone",
            "items": [
                item(
                    "setting",
                    "autoMixEffect",
                    5_000,
                    data={"value": "custom"},
                ),
                item(
                    "songLyricOffset",
                    " song | artist ",
                    6_000,
                    data={"offsetMs": 120},
                ),
                item("eqPreset", "Studio", 7_000, data={"settings": {"bands": [1, 2]}}),
                item("songLyricOffset", "old song|artist", 8_000, deleted=True),
            ],
        },
    )
    assert reply["device"] == prefs.sound.device
    assert len(reply["items"]) == 4
    offset = next(i for i in reply["items"] if i["kind"] == "songLyricOffset")
    assert offset["key"] == "song | artist"
    assert prefs.sent == [("phone-1", {"type": "preferences.changed"})]


def test_sound_preferences_use_lww_and_keep_state_after_restart(prefs, tmp_path):
    first = prefs.op(
        "preferences",
        "POST",
        {
            "device": "phone-a",
            "items": [item("setting", "autoMixDuration", 10, "phone-a", {"value": 12})],
        },
    )
    prefs.op(
        "preferences",
        "POST",
        {
            "device": "phone-z",
            "items": [item("setting", "autoMixDuration", 10, "phone-z", {"value": 20})],
        },
    )
    again = lp.LinkPreferences(tmp_path)
    held = again.op("preferences", "POST", {"items": [], "device": "other"})
    assert held["device"] == first["device"]
    assert held["items"][0]["data"] == {"value": 20}


def test_a_phone_name_is_applied_and_returned(prefs):
    prefs.set_enabled("profile", True)
    reply = prefs.op(
        "preferences/profile",
        "POST",
        {
            "device": "phone",
            "items": [item("profile", "name", 5_000, data={"value": " Ann "})],
        },
    )
    assert reply["device"] == prefs.device
    assert [i["data"] for i in reply["items"] if i["key"] == "name"] == [
        {"value": "Ann"}
    ]
    assert prefs.status()["profile"]["name"] == "Ann"
    assert prefs.pages == ["profile"]
    assert (
        "phone-1",
        {"type": "preferences.changed", "scope": "profile"},
    ) in prefs.sent


def test_last_writer_wins_and_ties_go_to_the_greater_origin(prefs):
    prefs.set_enabled("app", True)
    prefs.clock["now"] = 9_000
    prefs.set_app_setting("autoplay", True)
    older = item("appSetting", "autoplay", 8_000, data={"value": False})
    prefs.op("preferences/app", "POST", {"items": [older]})
    assert prefs.status()["settings"]["autoplay"] is True
    mine = next(i for i in prefs.exchange("app", {"items": []})["items"])
    tie = item(
        "appSetting",
        "autoplay",
        mine["updatedMs"],
        origin="~" + prefs.device,
        data={"value": False},
    )
    prefs.op("preferences/app", "POST", {"items": [tie]})
    assert prefs.status()["settings"]["autoplay"] is False


def test_bad_items_are_dropped(prefs):
    prefs.set_enabled("app", True)
    reply = prefs.op(
        "preferences/app",
        "POST",
        {
            "device": "phone",
            "items": [
                item("appSetting", "skipBackSeconds", 5, data={"value": 7}),
                item("appSetting", "volume", 5, data={"value": 1}),
                item("appSetting", "locale", 5, data={"value": "../etc"}),
                item("profile", "name", 5, data={"value": "Wrong group"}),
                item("appSetting", "skipForwardSeconds", 5, data={"value": 30}),
                {"kind": "appSetting", "key": "autoplay", "updatedMs": -1},
            ],
        },
    )
    assert [(i["key"], i["data"]["value"]) for i in reply["items"]] == [
        ("skipForwardSeconds", 30)
    ]
    with pytest.raises(CommandError):
        prefs.op("preferences/app", "POST", {"items": "nope"})
    with pytest.raises(CommandError):
        prefs.op("preferences/app", "GET", {"items": []})


def test_a_newer_picture_without_its_bytes_is_asked_again(prefs):
    prefs.set_enabled("profile", True)
    picture = png()
    digest = hashlib.sha256(picture).hexdigest()
    photo = item(
        "profile", "photo", 5_000, data={"sha256": digest, "size": len(picture)}
    )
    first = prefs.op("preferences/profile", "POST", {"items": [photo]})
    assert first["resend"] is True
    assert not any(i["key"] == "photo" for i in first["items"])
    second = prefs.op(
        "preferences/profile",
        "POST",
        {
            "items": [photo],
            "photo": {"sha256": digest, "png": base64.b64encode(picture).decode()},
        },
    )
    assert "resend" not in second
    assert prefs.photo_bytes() == picture


def test_a_picture_with_the_wrong_hash_is_not_taken(prefs):
    prefs.set_enabled("profile", True)
    picture = png()
    photo = item(
        "profile", "photo", 5_000, data={"sha256": "0" * 64, "size": len(picture)}
    )
    reply = prefs.op(
        "preferences/profile",
        "POST",
        {
            "items": [photo],
            "photo": {"sha256": "0" * 64, "png": base64.b64encode(picture).decode()},
        },
    )
    assert reply["resend"] is True and prefs.photo_bytes() is None


def test_this_computers_picture_goes_to_a_phone_without_it(prefs):
    prefs.set_enabled("profile", True)
    picture = png(shade=200)
    prefs.set_profile(name="Bo", photo_png=picture)
    reply = prefs.op("preferences/profile", "POST", {"items": []})
    assert base64.b64decode(reply["photo"]["png"]) == picture
    digest = hashlib.sha256(picture).hexdigest()
    same = item("profile", "photo", 1, data={"sha256": digest, "size": len(picture)})
    assert "photo" not in prefs.op("preferences/profile", "POST", {"items": [same]})


def test_removing_the_picture_here_is_a_tombstone(prefs):
    prefs.set_enabled("profile", True)
    prefs.set_profile(photo_png=png())
    prefs.clock["now"] = 2_000
    prefs.set_profile(remove_photo=True)
    held = {i["key"]: i for i in prefs.exchange("profile", {"items": []})["items"]}
    assert held["photo"]["deleted"] is True
    assert held["photo"]["origin"] == prefs.device


def test_a_local_edit_stamps_after_the_version_it_replaces(prefs):
    prefs.set_enabled("profile", True)
    prefs.op(
        "preferences/profile",
        "POST",
        {"items": [item("profile", "name", 50_000, data={"value": "Phone"})]},
    )
    prefs.clock["now"] = 10  # this computer's clock is behind
    prefs.set_profile(name="Desk")
    name = next(
        i
        for i in prefs.exchange("profile", {"items": []})["items"]
        if i["key"] == "name"
    )
    assert name["updatedMs"] == 50_001 and name["data"] == {"value": "Desk"}


def test_the_state_survives_a_restart(prefs, tmp_path):
    prefs.set_enabled("app", True)
    prefs.set_app_setting("lyricsTranslationLanguage", "it")
    again = lp.LinkPreferences(tmp_path)
    assert again.device == prefs.device
    assert again.status()["syncSettings"] is True
    assert again.status()["settings"] == {"lyricsTranslationLanguage": "it"}


def test_profile_png_limits():
    assert lp.is_profile_png(png())
    assert not lp.is_profile_png(png(side=2000))
    assert not lp.is_profile_png(b"GIF89a" + b"\x00" * 40)


def test_the_bridge_routes_the_ops(tmp_path):
    from mornye.core.connect.link_bridge import LinkConnect

    bridge = LinkConnect(
        lambda d, m: None, list, received_dir=lambda: tmp_path, catalog=lambda: None
    )
    bridge.preferences = lp.LinkPreferences(tmp_path)
    bridge.preferences.set_enabled("app", True)
    reply = bridge.op("preferences/app", "POST", {"items": []}, "phone")
    assert reply["device"] == bridge.preferences.device
