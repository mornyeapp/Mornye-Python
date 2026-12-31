"""The equalizer's level: the combined response of all its filters stays
at or under 0 dB (core/native_player.py)."""

from __future__ import annotations

import cmath
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mornye.core import native_player as np_mod
from mornye.core.native_player import PlayerOptions, filter_chain, peak_db


def _response_db(biquad: tuple, freq: float, rate: int) -> float:
    """The RBJ cookbook, written again here so that the test does not check
    the production formulas against themselves."""
    kind, f0, gain, width, unit = biquad
    a_ = 10 ** (gain / 40)
    w0 = 2 * math.pi * f0 / rate
    if unit == "o":
        alpha = math.sin(w0) * math.sinh(
            math.log(2) / 2 * width * w0 / math.sin(w0),
        )
    else:
        alpha = math.sin(w0) / (2 * width)
    cos = math.cos(w0)
    if kind == "equalizer":
        b = (1 + alpha * a_, -2 * cos, 1 - alpha * a_)
        a = (1 + alpha / a_, -2 * cos, 1 - alpha / a_)
    else:
        s = 1 if kind == "lowshelf" else -1
        root = 2 * math.sqrt(a_) * alpha
        up, down = a_ + 1, a_ - 1
        b = (
            a_ * (up - s * down * cos + root),
            s * 2 * a_ * (down - s * up * cos),
            a_ * (up - s * down * cos - root),
        )
        a = (
            up + s * down * cos + root,
            -s * 2 * (down + s * up * cos),
            up + s * down * cos - root,
        )
    z = cmath.exp(-2j * math.pi * freq / rate)
    h = (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
    return 20 * math.log10(abs(h))


def _biquads(graph: str) -> tuple[float, list[tuple]]:
    """(level, filters) of an emitted graph, read back from its text."""
    level, biquads = 0.0, []
    for part in graph.split(","):
        if part.startswith("volume="):
            level = float(part.removeprefix("volume=").split("dB")[0])
            continue
        m = re.fullmatch(r"(\w+)=f=([\d.]+):t=(\w):w=([\d.]+):g=(-?[\d.]+)", part)
        assert m, part
        biquads.append((m[1], float(m[2]), float(m[5]), float(m[4]), m[3]))
    return level, biquads


def chain_peak_db(chain: list[str], rate: int = 48000) -> float:
    """The highest point of an emitted chain; above half the rate ffmpeg
    bypasses a filter."""
    level, biquads = _biquads(chain[0].removeprefix("lavfi=[").removesuffix("]"))
    active = [b for b in biquads if b[1] < rate / 2]
    top = rate / 2 * 0.999
    freqs = [top ** (i / 2999) for i in range(3000)] + [b[1] for b in active]
    return max(level + sum(_response_db(b, f, rate) for b in active) for f in freqs)


#: What ffmpeg 8 measured (a steady sine through the graph, after a
#: volume=0dB:precision=double): (graph, frequency, rate, gain in dB).
FFMPEG = [
    ("equalizer=f=20:t=q:w=20:g=6", 20, 192000, 6.0),
    ("equalizer=f=31:t=q:w=6:g=12", 31, 96000, 12.0),
    (
        "equalizer=f=31:t=o:w=1:g=6,equalizer=f=62:t=o:w=1:g=5,"
        "equalizer=f=125:t=o:w=1:g=3,equalizer=f=250:t=o:w=1:g=1",
        44,
        48000,
        5.739,
    ),
    (
        "lowshelf=f=105:t=q:w=0.7:g=6.5,highshelf=f=10000:t=q:w=0.7:g=-2",
        40,
        44100,
        6.336,
    ),
    (
        "equalizer=f=4000:t=o:w=1:g=8,equalizer=f=8000:t=o:w=1:g=6,"
        "equalizer=f=16000:t=o:w=1:g=-12",
        5500,
        22050,
        7.947,
    ),
]


@pytest.mark.parametrize("graph, freq, rate, measured", FFMPEG)
def test_the_response_is_what_ffmpeg_measured(graph, freq, rate, measured):
    _, biquads = _biquads(graph)
    active = [b for b in biquads if b[1] < rate / 2]
    assert sum(_response_db(b, freq, rate) for b in active) == pytest.approx(
        measured, abs=0.01
    )
    kinds = {"equalizer": "peak"}
    mine = tuple((kinds.get(k, k), f, g, w, u) for k, f, g, w, u in biquads)
    assert peak_db(mine) >= measured - 0.01


def graphic(*gains: float) -> PlayerOptions:
    return PlayerOptions(eq_enabled=True, eq_gains=[*gains, *[0] * (10 - len(gains))])


@pytest.mark.parametrize(
    "gains", [(6, 5, 3, 1), (0, 0, 0, 0, 6, 6, 6), (12,) * 10, (-3, 6, -3)]
)
def test_graphic_never_goes_over_full_scale(gains):
    chain = filter_chain(graphic(*gains))
    for rate in (8000, 22050, 44100, 48000):
        assert chain_peak_db(chain, rate) <= 0.01
    assert max(chain_peak_db(chain, r) for r in (44100, 48000)) > -1


def test_a_cut_above_half_the_rate_is_not_counted_on():
    chain = filter_chain(graphic(0, 0, 0, 0, 0, 0, 0, 8, 6, -12))
    for rate in (22050, 24000, 32000, 44100):
        assert chain_peak_db(chain, rate) <= 0.01


def test_a_band_at_half_the_rate_is_sent_just_above_it():
    """ffmpeg gives only NaN exactly there, and bypasses above."""
    chain = filter_chain(graphic(0, 0, 0, 0, 0, 0, 0, 0, 6, 6))[0]
    assert "f=8000.001:" in chain and "f=16000.001:" in chain


@pytest.mark.parametrize("freq", [20, 31])
@pytest.mark.parametrize("q", [6, 12, 20])
def test_narrow_low_filters_keep_their_gain_at_every_rate(freq, q, monkeypatch):
    for rate in np_mod.RESPONSE_RATES:
        monkeypatch.setattr(np_mod, "RESPONSE_RATES", (rate,))
        peak_db.cache_clear()
        assert peak_db((("peak", freq, 6, q, "q"),)) == pytest.approx(6, abs=0.001)
    peak_db.cache_clear()


def parametric(preamp: float, *filters: tuple) -> PlayerOptions:
    return PlayerOptions(
        eq_enabled=True,
        eq_mode="parametric",
        eq_preamp=preamp,
        eq_filters=[
            {"type": t, "freq": f, "gain": g, "q": q, "enabled": True}
            for t, f, g, q in filters
        ],
    )


def test_parametric_is_lowered_only_when_it_would_clip():
    boosts = (("peak", 1000, 6, 1), ("peak", 1300, 6, 1), ("lowshelf", 100, 4, 0.7))
    chain = filter_chain(parametric(-3, *boosts))
    assert chain_peak_db(chain) <= 0.01
    assert not chain[0].startswith("lavfi=[volume=-3dB")
    enough = filter_chain(parametric(-20, *boosts))
    assert enough[0].startswith("lavfi=[volume=-20dB:")
    assert filter_chain(parametric(6)) == []  # nothing to raise past full scale
    assert filter_chain(parametric(-6)) == ["lavfi=[volume=-6dB:precision=double]"]


def test_flat_is_no_filter_at_all():
    assert filter_chain(graphic()) == []
    assert filter_chain(parametric(0)) == []


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_page_measures_the_same_peak_as_python():
    chains = [
        [("peak", 20, 6, 20, "q")],
        [("peak", 31, 6, 6, "q"), ("lowshelf", 105, 6.5, 0.7, "q")],
        [("peak", f, g, 1, "o") for f, g in ((4000, 8), (8000, 6), (16000, -12))],
        [("highshelf", 10000, -5, 0.7, "q"), ("peak", 15999, 9, 3, "q")],
    ]
    page = [
        [
            {
                "type": k,
                "f": f,
                "gain": g,
                "width": w,
                "unit": {"o": "octave"}.get(u, u),
            }
            for k, f, g, w, u in chain
        ]
        for chain in chains
    ]
    script = Path(np_mod.__file__).parents[1] / "frontend" / "js" / "equalizer.js"
    code = (
        "const vm=require('vm'),fs=require('fs');"
        "const c=vm.createContext({$:()=>null,window:{}});"
        "vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);"
        "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(c.eqPeakDb)))"
    )
    out = subprocess.run(
        ["node", "-e", code, str(script), json.dumps(page)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    mine = [math.ceil((peak_db(tuple(c)) - 1e-6) * 100) / 100 for c in chains]
    assert json.loads(out.stdout) == pytest.approx(mine, abs=0.011)
