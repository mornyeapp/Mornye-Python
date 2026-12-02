"""The system's audio output, for "Playing on" in the player.

The name of the device the computer plays sound on and what kind it is:
Bluetooth headphones, an AirPlay speaker, a USB DAC, a TV over HDMI, or the
computer's own speakers. Read straight from the system (CoreAudio on macOS,
the Core Audio endpoint API on Windows, PulseAudio/PipeWire's ``pactl`` on
Linux), without any extra package. Every reader returns ``None`` when the
system does not say, so the player simply shows nothing.
"""

from __future__ import annotations

import ctypes
import logging
import re
import shutil
import subprocess
import sys
from typing import TypedDict

logger = logging.getLogger(__name__)


class AudioOutput(TypedDict):
    name: str
    #: "builtin", "bluetooth", "airplay", "usb", "hdmi", "virtual" or "other".
    kind: str


#: Kinds that are the computer itself; the player names only the others.
LOCAL_KINDS = frozenset({"builtin"})


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


#: CoreAudio's kAudioDevicePropertyTransportType values.
_MAC_TRANSPORT = {
    _fourcc("bltn"): "builtin",
    _fourcc("blue"): "bluetooth",
    _fourcc("blea"): "bluetooth",
    _fourcc("airp"): "airplay",
    _fourcc("usb "): "usb",
    _fourcc("hdmi"): "hdmi",
    _fourcc("dprt"): "hdmi",
    _fourcc("thun"): "other",
    _fourcc("virt"): "virtual",
    _fourcc("aggr"): "virtual",
    _fourcc("grup"): "virtual",
}


def _mac_output() -> AudioOutput | None:
    class Address(ctypes.Structure):
        _fields_ = [
            ("selector", ctypes.c_uint32),
            ("scope", ctypes.c_uint32),
            ("element", ctypes.c_uint32),
        ]

    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    cf = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    get = ca.AudioObjectGetPropertyData
    get.restype = ctypes.c_int32
    get.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(Address),
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    glob = _fourcc("glob")

    def read(obj: int, selector: str, value) -> bool:
        size = ctypes.c_uint32(ctypes.sizeof(value))
        addr = Address(_fourcc(selector), glob, 0)
        return (
            get(
                obj,
                ctypes.byref(addr),
                0,
                None,
                ctypes.byref(size),
                ctypes.byref(value),
            )
            == 0
        )

    device = ctypes.c_uint32(0)
    # kAudioObjectSystemObject's default output device.
    if not read(1, "dOut", device) or not device.value:
        return None
    ref = ctypes.c_void_p(0)
    if not read(device.value, "lnam", ref) or not ref.value:
        return None
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    try:
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        buf = ctypes.create_string_buffer(512)
        if not cf.CFStringGetCString(ref, buf, len(buf), 0x08000100):  # UTF-8
            return None
        name = buf.value.decode("utf-8", "replace").strip()
    finally:
        cf.CFRelease(ref)
    transport = ctypes.c_uint32(0)
    kind = (
        _MAC_TRANSPORT.get(transport.value, "other")
        if read(device.value, "tran", transport)
        else "other"
    )
    return {"name": name, "kind": kind} if name else None


def parse_pactl_sinks(default_sink: str, listing: str) -> AudioOutput | None:
    """The default sink's description and kind out of ``pactl list sinks``."""
    for block in re.split(r"\n(?=Sink #)", listing):
        name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
        if not name or name.group(1).strip() != default_sink:
            continue
        desc = re.search(r"^\s*Description:\s*(.+)$", block, re.M)
        bus = re.search(r'device\.bus\s*=\s*"([^"]*)"', block)
        form = re.search(r'device\.form_factor\s*=\s*"([^"]*)"', block)
        label = (desc.group(1) if desc else default_sink).strip()
        lowered = f"{default_sink} {label}".lower()
        bus_name = (bus.group(1) if bus else "").lower()
        if bus_name == "bluetooth" or default_sink.startswith("bluez"):
            kind = "bluetooth"
        elif default_sink.startswith("raop") or "airplay" in lowered:
            kind = "airplay"
        elif "hdmi" in lowered or "displayport" in lowered:
            kind = "hdmi"
        elif bus_name == "usb":
            kind = "usb"
        elif "null" in default_sink or "virtual" in lowered:
            kind = "virtual"
        elif bus_name == "pci" or (form and form.group(1) == "internal"):
            kind = "builtin"
        else:
            kind = "other"
        return {"name": label, "kind": kind}
    return None


def _linux_output() -> AudioOutput | None:
    pactl = shutil.which("pactl")
    if not pactl:
        return None

    def run(*args: str) -> str:
        return subprocess.run(
            [pactl, *args], capture_output=True, text=True, timeout=3, check=False
        ).stdout

    default = run("get-default-sink").strip()
    if not default:
        m = re.search(r"^Default Sink:\s*(.+)$", run("info"), re.M)
        default = m.group(1).strip() if m else ""
    if not default:
        return None
    return parse_pactl_sinks(default, run("list", "sinks"))


#: PKEY_AudioEndpoint_FormFactor values (EndpointFormFactor).
_WIN_FORM_FACTOR = {1: "builtin", 3: "other", 5: "hdmi", 8: "other"}


def windows_kind(name: str, form_factor: int) -> str:
    """The kind of a Windows endpoint from its friendly name and form factor."""
    lowered = name.lower()
    if any(k in lowered for k in ("bluetooth", "airpods", "hands-free", "headset (")):
        return "bluetooth"
    if "usb" in lowered:
        return "usb"
    if "hdmi" in lowered or "displayport" in lowered:
        return "hdmi"
    return _WIN_FORM_FACTOR.get(form_factor, "other")


def _windows_output() -> AudioOutput | None:  # pragma: no cover - Windows only
    """The default render endpoint's friendly name, through IMMDeviceEnumerator.

    Plain ctypes COM: CoCreateInstance(MMDeviceEnumerator), then
    GetDefaultAudioEndpoint(eRender, eMultimedia) -> OpenPropertyStore ->
    GetValue(PKEY_Device_FriendlyName) and PKEY_AudioEndpoint_FormFactor.
    """
    if sys.platform != "win32":  # also tells type checkers the COM names exist
        return None
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    def guid(text: str) -> GUID:
        g = GUID()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(text).bytes_le, 16)
        return g

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wintypes.WORD),
            ("r1", wintypes.WORD),
            ("r2", wintypes.WORD),
            ("r3", wintypes.WORD),
            ("value", ctypes.c_void_p),
            ("extra", ctypes.c_void_p),
        ]

    ole32 = ctypes.OleDLL("ole32")
    ole32.CoInitialize(None)
    held: list[ctypes.c_void_p] = []

    def method(obj: ctypes.c_void_p, index: int, *argtypes):
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
        return lambda *args: proto(vtable[index])(obj, *args)

    try:
        enumerator = ctypes.c_void_p()
        ole32.CoCreateInstance(
            ctypes.byref(guid("BCDE0395-E52F-467C-8E3D-C4579291692E")),
            None,
            1 | 4,  # CLSCTX_INPROC_SERVER | CLSCTX_LOCAL_SERVER
            ctypes.byref(guid("A95664D2-9614-4F35-A746-DE8DB63617E6")),
            ctypes.byref(enumerator),
        )
        held.append(enumerator)
        device = ctypes.c_void_p()
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint (slot 4): eRender, eMultimedia.
        method(enumerator, 4, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(
            0, 1, ctypes.byref(device)
        )
        held.append(device)
        store = ctypes.c_void_p()
        # IMMDevice::OpenPropertyStore (slot 4), STGM_READ.
        method(device, 4, wintypes.DWORD, ctypes.c_void_p)(0, ctypes.byref(store))
        held.append(store)
        get_value = method(store, 5, ctypes.c_void_p, ctypes.c_void_p)

        def read(fmtid: str, pid: int) -> PROPVARIANT:
            key = PROPERTYKEY(guid(fmtid), pid)
            var = PROPVARIANT()
            get_value(ctypes.byref(key), ctypes.byref(var))
            return var

        var = read("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)  # FriendlyName
        name = ctypes.wstring_at(var.value) if var.vt == 31 and var.value else ""
        ole32.PropVariantClear(ctypes.byref(var))
        form = read("1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E", 0)  # FormFactor
        factor = (form.value or 0) & 0xFFFFFFFF if form.vt == 19 else -1
        name = name.strip()
        return {"name": name, "kind": windows_kind(name, factor)} if name else None
    finally:
        for obj in reversed(held):
            if obj.value:
                method(obj, 2)()  # IUnknown::Release
        ole32.CoUninitialize()


def system_output() -> AudioOutput | None:
    """The system's default output device, or None when it cannot be read."""
    try:
        if sys.platform == "darwin":
            return _mac_output()
        if sys.platform == "win32":
            return _windows_output()
        return _linux_output()
    except Exception as e:  # a missing library, an odd system: say nothing
        logger.debug("[audio_output] could not read the output device: %s", e)
        return None


def describe_output(
    output: AudioOutput | None, engine_device: str = "", devices=()
) -> AudioOutput | None:
    """The output the player names: the native engine's chosen device when
    one is picked (by its description in ``devices``), else the system's."""
    device = str(engine_device or "").strip()
    if device and device != "auto":
        for d in devices or ():
            if d.get("name") != device:
                continue
            label = str(d.get("description") or device).strip()
            lowered = label.lower()
            if "bluetooth" in lowered or "airpods" in lowered:
                kind = "bluetooth"
            elif "airplay" in lowered:
                kind = "airplay"
            elif "hdmi" in lowered or "displayport" in lowered:
                kind = "hdmi"
            elif "usb" in lowered:
                kind = "usb"
            else:
                kind = "other"
            return {"name": label, "kind": kind}
    return output
