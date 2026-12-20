"""Zone-to-zone trades (spec §14): buy a fresh 4H demand zone, sell at the nearest
level above, in any Daily trend; the reward ratio decides. Simulated data only.
Run:  python3 -m pytest tests/test_pam_zone_trades.py -q
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.price_action import PAMConfig, chart_data, mirror, zone_trades  # noqa: E402
from tests.test_pam import synth  # noqa: E402

CFG = PAMConfig()


@pytest.fixture(scope="module")
def cases():
    out = []
    for seed in range(4):
        df = synth(seed)
        for t in range(400, len(df), 37):
            out.append((df.iloc[:t + 1], zone_trades(df.iloc[:t + 1], CFG)))
    return out


def test_statuses_seen_and_counter_trend_allowed(cases):
    seen = {(z[k]["status"], z[k]["trend"]) for _, z in cases for k in ("zlong", "zshort")}
    sts = {s for s, _ in seen}
    assert {"AT_ZONE", "WAITING"} <= sts
    assert any(s == "AT_ZONE" and tr == "counter-trend" for s, tr in seen)


def test_at_zone_passes_risk_rules(cases):
    n = 0
    for _, z in cases:
        for k, sg in (("zlong", 1), ("zshort", -1)):
            x = z[k]
            if x["status"] == "NONE":
                assert x["entry"] is None
                continue
            assert sg * (x["entry"] - x["stop"]) > 0
            if x["tp"] is not None:
                assert sg * (x["tp"] - x["entry"]) > 0
            assert x["stop_pct"] >= CFG.stop_min_pct - 1e-9            # floored at 2 %
            assert x["viable"] == (x["stop_pct"] <= CFG.stop_max_pct and x["R"] is not None and x["R"] >= CFG.min_rr)
            if x["status"] == "AT_ZONE":
                n += 1
                assert x["viable"]
                lo, hi = x["area"]["lo"], x["area"]["hi"]
                assert lo <= x["entry"] <= hi + 1e-9                 # buy / sell inside the zone
            if x["status"] == "NO_TRADE":
                assert x["reason"]
    assert n > 0


def test_short_is_long_on_mirror(cases):
    for df, z in cases[::5]:
        m = zone_trades(mirror(df), CFG)
        a, b = z["zshort"], m["zlong"]
        assert a["status"] == b["status"] and a["order"] == b["order"]
        for k in ("entry", "stop", "tp"):
            if a[k] is None:
                assert b[k] is None
            else:
                assert a[k] == pytest.approx(-b[k])
        assert (a["R"] is None) == (b["R"] is None) and (a["R"] is None or a["R"] == pytest.approx(b["R"]))


def test_best_side(cases):
    for _, z in cases:
        if z["best"] is None:
            assert z["zlong"]["status"] == z["zshort"]["status"] == "NONE"
        else:
            assert z[z["best"]]["status"] != "NONE"


def test_in_chart_data():
    cd = chart_data(synth(1), CFG)
    assert set(cd["zone_trades"]) == {"zlong", "zshort", "best"}
    assert chart_data(synth(1), PAMConfig(zone_trades=False))["zone_trades"] is None


def test_scenarios_no_discount_band_by_default():
    from core.price_action import scenarios
    for seed in range(3):
        sc = scenarios(synth(seed), CFG)
        for k in ("bull", "bear"):
            a = sc[k].get("area")
            assert not a or "discount" not in a["source"] and "premium" not in a["source"]
