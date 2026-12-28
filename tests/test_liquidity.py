"""Volume by price and stop areas. Run: python3 -m pytest tests/test_liquidity.py -q"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import liquidity as lq  # noqa: E402
from tests.test_pam import synth  # noqa: E402
from tests.test_pam_api import binance, webapp  # noqa: E402,F401


def test_profile_keeps_all_volume_and_finds_the_busy_price():
    c = [[0, 100, 110, 90, 100, 1000.0]] + [[i, 105, 106, 104, 105, 500.0] for i in range(1, 9)]
    p = lq.volume_profile(c, bins=20)
    assert sum(p["volumes"]) == pytest.approx(5000) and p["total"] == pytest.approx(5000)
    assert 104 <= p["poc"] <= 106
    assert p["value_low"] <= p["poc"] <= p["value_high"] and p["value_high"] - p["value_low"] < 10


def test_profile_edge_cases():
    assert lq.volume_profile([]) is None
    assert lq.volume_profile([[0, 1, 1, 1, 1, 5.0]]) is None              # no range
    assert lq.volume_profile([[0, 1, 2, 1, 1, 0.0]]) is None              # nothing traded
    p = lq.volume_profile([[0, 1, 2, 1, 2, 7.0], [1, 2, 2, 2, 2, 3.0]])   # a flat candle at the very top
    assert sum(p["volumes"]) == pytest.approx(10)


@pytest.mark.parametrize("seed", range(6))
def test_stop_areas_are_untouched(seed):
    df = synth(seed, bars=700)
    px = df["close"].iloc[-1]
    areas = lq.stop_areas(df)
    for a in areas:
        assert (a["price"] > px) == (a["side"] == "above")
        hit = df.index[(df["high"] == a["price"]) | (df["low"] == a["price"])]
        assert len(hit)
        later = df.loc[hit[-1]:].iloc[1:]
        assert not (later["high"] > a["price"]).any() if a["side"] == "above" else not (later["low"] < a["price"]).any()
    for side in ("above", "below"):
        d = [abs(a["distance_pct"]) for a in areas if a["side"] == side]
        assert d == sorted(d) and len(d) <= lq.PER_SIDE


def test_route(binance):  # noqa: F811
    webapp._liq_cache.clear()
    binance["rows"] = [r[:7] + ["2500.0"] + r[8:] for r in binance["rows"]]
    c = webapp.app.test_client()
    d = c.get("/api/pam/BTCUSDT/liquidity").get_json()
    assert d["status"] == "ok" and len(d["profile"]["volumes"]) == 48
    assert d["profile"]["total"] == pytest.approx(2500 * 999)            # the open candle is left out
    n = len(binance["calls"])
    c.get("/api/pam/BTCUSDT/liquidity")
    assert len(binance["calls"]) == n                                    # cached
    assert c.get("/api/pam/BTCUSDT/liquidity?market=x").get_json()["status"] == "error"
    webapp._liq_cache.clear()
    binance["exc"] = RuntimeError("down")
    assert c.get("/api/pam/ETHUSDT/liquidity").get_json()["status"] == "error" and not webapp._liq_cache
