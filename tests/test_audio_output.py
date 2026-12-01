""" "Playing on": the system's audio output (core/audio_output.py)."""

from __future__ import annotations

import sys

import pytest

from mornye.core import audio_output as ao
from mornye.webapp import ALLOWED_METHODS

PACTL = """Sink #47
\tState: RUNNING
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tProperties:
\t\tdevice.bus = "pci"
\t\tdevice.form_factor = "internal"

Sink #52
\tState: IDLE
\tName: bluez_output.AC_80_0A_11_22_33.1
\tDescription: WH-1000XM4
\tProperties:
\t\tdevice.bus = "bluetooth"
\t\tdevice.form_factor = "headphone"

Sink #60
\tName: alsa_output.pci-0000_01_00.1.hdmi-stereo
\tDescription: TU106 HDMI / DisplayPort 1 Output
\tProperties:
\t\tdevice.bus = "pci"
"""


@pytest.mark.parametrize(
    ("sink", "name", "kind"),
    [
        ("bluez_output.AC_80_0A_11_22_33.1", "WH-1000XM4", "bluetooth"),
        (
            "alsa_output.pci-0000_00_1f.3.analog-stereo",
            "Built-in Audio Analog Stereo",
            "builtin",
        ),
        (
            "alsa_output.pci-0000_01_00.1.hdmi-stereo",
            "TU106 HDMI / DisplayPort 1 Output",
            "hdmi",
        ),
    ],
)
def test_the_default_pulseaudio_sink_is_named(sink, name, kind):
    assert ao.parse_pactl_sinks(sink, PACTL) == {"name": name, "kind": kind}


def test_an_unknown_sink_is_none():
    assert ao.parse_pactl_sinks("nope", PACTL) is None


@pytest.mark.parametrize(
    ("name", "factor", "kind"),
    [
        ("Speakers (Realtek(R) Audio)", 1, "builtin"),
        ("Headphones (AirPods Pro)", 3, "bluetooth"),
        ("LG TV (NVIDIA High Definition Audio)", 5, "hdmi"),
        ("Speakers (FiiO USB DAC-E10)", 1, "usb"),
        ("Line Out", 0, "other"),
    ],
)
def test_windows_endpoint_kinds(name, factor, kind):
    assert ao.windows_kind(name, factor) == kind


def test_a_device_picked_for_the_native_engine_wins():
    system = {"name": "MacBook Speakers", "kind": "builtin"}
    devices = [
        {"name": "auto", "description": "Autoselect device"},
        {"name": "coreaudio/AirPods", "description": "AirPods Pro"},
    ]
    assert ao.describe_output(system, "coreaudio/AirPods", devices) == {
        "name": "AirPods Pro",
        "kind": "bluetooth",
    }
    assert ao.describe_output(system, "auto", devices) == system
    assert ao.describe_output(system, "gone", devices) == system


def test_a_failing_reader_says_nothing(monkeypatch):
    def boom():
        raise OSError("no audio")

    monkeypatch.setattr(ao, "_mac_output", boom)
    monkeypatch.setattr(ao, "_windows_output", boom)
    monkeypatch.setattr(ao, "_linux_output", boom)
    assert ao.system_output() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="CoreAudio")
def test_coreaudio_names_the_default_output():
    out = ao.system_output()
    assert out is None or (
        out["name"]
        and out["kind"]
        in {"builtin", "bluetooth", "airplay", "usb", "hdmi", "virtual", "other"}
    )


def test_the_output_stays_off_the_web_interface():
    from mornye.app import MornyeAPI

    assert "playback_output" not in ALLOWED_METHODS
    assert MornyeAPI().playback_output()["status"] == "unavailable"
