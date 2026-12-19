"""One-candle 4H zones (2026-12-19), daily zones as context only, and the 2% stop floor.
Run:  python3 -m pytest tests/test_pam_zones_candle.py -q
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.price_action import PAMConfig, _floor_stop, detect, scenarios, structure  # noqa: E402
from tests.test_pam import synth  # noqa: E402

CFG = PAMConfig()


@pytest.fixture(scope="module")
def df():
    return synth(7)


def test_zone_is_the_origin_candle(df):
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    zs = structure(df, CFG, 2.0, None).zones
    assert len(zs) > 20
    for z in zs:
        j = z.origin
        if z.kind == "demand":
            assert c[j] < o[j]                                    # last bearish candle
            assert z.bottom == l[j] and z.top == max(o[j], c[j])  # wick .. body top
        else:
            assert c[j] > o[j]
            assert z.top == h[j] and z.bottom == min(o[j], c[j])  # body bottom .. wick


def test_candle_zones_are_narrower_than_base_zones(df):
    a = structure(df, CFG, 2.0, None).zones
    b = structure(df, PAMConfig(zone_mode="base"), 2.0, None).zones
    w = lambda zs: np.median([z.top - z.bottom for z in zs])
    assert w(a) < w(b)


def test_daily_zones_not_an_entry_area():
    for seed in (1, 2, 7):
        d = synth(seed)
        for cut in (2000, 4000, len(d)):
            sc = scenarios(d.iloc[:cut])
            for k in ("bull", "bear"):
                a = sc[k].get("area")
                assert not (a and a["source"].startswith("1D"))


def test_daily_zone_location_can_be_switched_back_on():
    sc = [scenarios(synth(s).iloc[:cut], PAMConfig(htf_zone_location=True))
          for s in (1, 2, 7) for cut in (2000, 3000, 4000, 5000)]
    assert all("bull" in x for x in sc)                          # runs; 1D areas allowed again


def test_stop_floor():
    widened = PAMConfig()
    assert _floor_stop(100.0, 99.0, widened) == (98.0, True)     # 1 % → 2 %
    assert _floor_stop(100.0, 97.0, widened) == (97.0, False)    # 3 % kept
    assert _floor_stop(100.0, 99.0, PAMConfig(stop_floor=False)) == (99.0, False)


def test_no_signal_below_two_percent_and_widened_flag():
    seen = False
    for seed in range(1, 6):
        out = detect(synth(seed))
        assert (out.stop_pct >= CFG.stop_min_pct - 1e-9).all()
        w = out[out.stop_widened]
        assert np.allclose(w.stop_pct, CFG.stop_min_pct)
        seen |= len(w) > 0
    assert seen
