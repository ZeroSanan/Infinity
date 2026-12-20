"""Tests for the 2026-12 PAM upgrade (spec §5, §6.1, §13):

1. 15m confirmation entry     (ltf_confirm)
2. Mitigated zones are skipped (require_fresh)
3. Imbalance tied to the origin candle (imbalance_mode="origin")
4. Sweep-reversal setups and equal-high / equal-low liquidity targets
5. Displacement required for a zone (disp_min)

Simulated data only: these prove the mechanics, not an edge.
Run:  python3 -m pytest tests/test_pam_upgrade.py -q
"""
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.price_action import (  # noqa: E402
    PAMConfig, Pivot, _eq_highs, detect, ltf_confirm, mirror, scenarios, structure,
)
from tests.test_pam import synth  # noqa: E402

CFG = PAMConfig()


# ── helpers ────────────────────────────────────────────────────────────────────
def synth15(seed, days=200):
    """15m candles (2.5-min steps) with regime-switching drift."""
    rng = np.random.default_rng(seed)
    n, sub = days * 96, 6
    reg = np.repeat(rng.choice([-1, 0, 1], size=n // 2000 + 1, p=[.3, .3, .4]), 2000 * sub)[:n * sub]
    vol = 0.0011 * np.exp(np.repeat(rng.normal(0, .35, n // 1000 + 1), 1000 * sub)[:n * sub])
    p = 30000 * np.exp(np.cumsum(rng.normal(reg * 0.00005, vol)))
    m = p.reshape(n, sub)
    o = np.r_[30000, m[:-1, -1]]
    idx = pd.date_range("2024-01-01", periods=n, freq="15min", tz="UTC")
    return pd.DataFrame({"open": o, "high": np.maximum(m.max(1), o), "low": np.minimum(m.min(1), o),
                         "close": m[:, -1]}, index=idx)


def to4h(d):
    return d.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()


def window(d4, d15, cut, extra_h=2):
    """4H candles up to `cut`, and the 15m candles of the last 10 days up to `extra_h` hours
    after that 4H close (the 15m job runs between 4H closes)."""
    df4 = d4.iloc[:cut]
    end = df4.index[-1] + pd.Timedelta(hours=4)
    df15 = d15[(d15.index < end + pd.Timedelta(hours=extra_h)) & (d15.index >= end - pd.Timedelta(days=10))]
    return df4, df15


@pytest.fixture(scope="module")
def ltf_cases():
    """(df4, df15, sc, result) at every 4H cut where a side is at an entry area."""
    d15 = synth15(1)
    d4 = to4h(d15)
    out = []
    for cut in range(400, len(d4), 4):
        df4, df15 = window(d4, d15, cut)
        sc = scenarios(df4)
        if any(sc[k]["status"] in ("ARMED", "NO_TRADE") for k in ("bull", "bear")):
            out.append((cut, df4, df15, sc, ltf_confirm(df4, df15, sc=sc)))
    return d4, d15, out


@pytest.fixture(scope="module")
def df():
    return synth(7)


# ── 3 + 5: zones need displacement and an imbalance right at the origin ─────────
def test_zones_have_origin_imbalance_and_displacement(df):
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    S = structure(df, CFG, CFG.swing_mult_ltf, None)
    assert len(S.zones) > 20
    for z in S.zones:
        k = z.impulse
        assert k is not None and z.origin < k < z.created + 1 and k + 1 <= z.created
        if z.kind == "demand":
            assert c[k] - o[k] >= CFG.disp_min * S.atr[k] - 1e-9            # displacement
            assert l[k + 1] - h[k - 1] >= CFG.fvg_min * S.atr[k] - 1e-9     # open gap at the impulse
            assert z.origin <= k - 1 and z.bottom <= h[k - 1]              # origin base precedes the gap
        else:
            assert o[k] - c[k] >= CFG.disp_min * S.atr[k] - 1e-9
            assert l[k - 1] - h[k + 1] >= CFG.fvg_min * S.atr[k] - 1e-9
            assert z.top >= l[k - 1] and z.origin <= k - 1


def test_displacement_gate_removes_zones(df):
    loose = PAMConfig(disp_min=0.0)
    n_loose = len(structure(df, loose, 2.0, None).zones)
    n_strict = len(structure(df, PAMConfig(disp_min=1.5), 2.0, None).zones)
    assert n_strict < n_loose


def test_zone_creation_never_looks_ahead(df):
    """A zone exists in the truncated series iff it exists (with the same bounds) in the full one."""
    full = structure(df, CFG, 2.0, None).zones
    for cut in (1500, 3000, 4500):
        part = structure(df.iloc[:cut], CFG, 2.0, None).zones
        a = [(z.kind, z.created, round(z.bottom, 6), round(z.top, 6)) for z in full if z.created < cut]
        b = [(z.kind, z.created, round(z.bottom, 6), round(z.top, 6)) for z in part]
        assert a == b


def test_old_imbalance_mode_still_available(df):
    old = PAMConfig(imbalance_mode="impulse", disp_min=0)
    S = structure(df, old, 2.0, None)
    assert S.zones and all(z.impulse is None for z in S.zones)


# ── 2: mitigated zones are not a location ───────────────────────────────────────
def test_zone_signals_use_fresh_zones_only():
    for seed in (1, 2, 7):
        out = detect(synth(seed))
        pb = out[(out.setup == "pullback") & out.in_zone]
        assert pb.fresh_zone.all()


def test_require_fresh_off_allows_mitigated_zones():
    d = synth(2)
    strict = detect(d)
    loose = detect(d, PAMConfig(require_fresh=False))
    assert (loose.in_zone & ~loose.fresh_zone).any()
    assert loose.in_zone.sum() >= strict.in_zone.sum()


def test_scenario_areas_are_fresh(ltf_cases):
    _, _, cases = ltf_cases
    for _, _, _, sc, _ in cases:
        for k in ("bull", "bear"):
            a = sc[k].get("area")
            if a and ("demand" in a["source"] or "supply" in a["source"]):
                assert "(fresh)" in a["source"]


# ── 4: sweep reversal and liquidity targets ─────────────────────────────────────
@pytest.fixture(scope="module")
def sweeps():
    rows = []
    for seed in range(1, 9):
        d = synth(seed)
        out = detect(d)
        rows.append((d, out[out.setup == "sweep"]))
    return rows


def test_sweep_setups_found_and_shaped(sweeps):
    n = sum(len(s) for _, s in sweeps)
    assert n > 20
    assert sum((s.status == "SIGNAL").sum() for _, s in sweeps) >= 1
    for d, s in sweeps:
        c = d.close.to_numpy()
        for r in s.itertuples():
            if r.side == "LONG":
                assert r.stop < r.swept_level and r.entry <= c[r.bar] + 1e-9
            else:
                assert r.stop > r.swept_level and r.entry >= c[r.bar] - 1e-9
            assert r.order in ("limit", "market") and r.sweep


def test_sweep_signals_pass_gates(sweeps):
    for _, s in sweeps:
        sig = s[s.status == "SIGNAL"]
        assert sig.stop_pct.between(CFG.stop_min_pct, CFG.stop_max_pct).all()
        assert (sig.R >= CFG.min_rr).all()


def test_one_row_per_bar_and_side(df):
    out = detect(df)
    assert not out.duplicated(["bar", "side"]).any()


def test_sweeps_off():
    out = detect(synth(3), PAMConfig(sweep_setups=False))
    assert (out.setup == "pullback").all()


def test_equal_highs_are_targets():
    c = np.array([100, 105, 110, 104, 100, 106, 110.05, 103, 101, 102.0])
    piv = [Pivot(2, 110.0, "H", 3, "H"), Pivot(4, 100.0, "L", 5, "L"), Pivot(6, 110.05, "H", 7, "EQH")]
    assert _eq_highs(piv, c, 9, 101) == [110.05]          # unbroken pool at the higher high
    c2 = c.copy(); c2[8] = 111                             # a close above uses it up
    assert _eq_highs(piv, c2, 9, 101) == []
    assert _eq_highs(piv, c, 9, 120) == []                 # below the entry: not a target


# ── 1: 15m confirmation entry ───────────────────────────────────────────────────
def test_ltf_statuses(ltf_cases):
    _, _, cases = ltf_cases
    seen = set()
    assert len(cases) >= 8      # scenarios use zones / your levels only since 2026-12-20 (no discount band)
    for _, _, _, sc, x in cases:
        for k in ("bull", "bear"):
            st = x[k]["status"]
            seen.add(st)
            if sc[k]["status"] not in ("ARMED", "NO_TRADE"):
                assert st == "OFF"
    assert "CONFIRMED" in seen and "WAITING_SHIFT" in seen


def test_ltf_confirmed_passes_gates(ltf_cases):
    _, _, cases = ltf_cases
    n = 0
    for _, _, _, _, x in cases:
        for k, sgn in (("bull", 1), ("bear", -1)):
            l = x[k]
            if l["status"] != "CONFIRMED":
                continue
            n += 1
            assert CFG.stop_min_pct - 1e-9 <= l["stop_pct"] <= CFG.stop_max_pct
            assert l["R"] >= CFG.min_rr
            assert sgn * (l["entry"] - l["stop"]) > 0 and sgn * (l["tp"] - l["entry"]) > 0
            assert l["shift_time"] is not None and l["tap_time"] <= l["shift_time"]
    assert n > 0


def test_ltf_no_repaint(ltf_cases):
    """Once confirmed, later 15m candles do not change the trade."""
    d4, d15, cases = ltf_cases
    checked = 0
    for cut, df4, df15, sc, x in cases:
        for k in ("bull", "bear"):
            if x[k]["status"] != "CONFIRMED":
                continue
            _, more = window(d4, d15, cut, extra_h=3.75)
            y = ltf_confirm(df4, more, sc=sc)[k]
            assert y["status"] == "CONFIRMED"
            for f in ("entry", "stop", "tp", "shift_time"):
                assert y[f] == x[k][f], f
            checked += 1
    assert checked > 0


def test_ltf_symmetry(ltf_cases):
    _, _, cases = ltf_cases
    for _, df4, df15, _, x in cases[:15]:
        m = ltf_confirm(mirror(df4), mirror(df15))
        for a, b in (("bull", "bear"), ("bear", "bull")):
            assert m[a]["status"] == x[b]["status"]
            for f in ("entry", "stop", "tp"):
                if x[b][f] is None:
                    assert m[a][f] is None
                else:
                    assert m[a][f] == pytest.approx(-x[b][f])


def test_ltf_stop_never_tighter_than_minimum(ltf_cases):
    _, _, cases = ltf_cases
    for _, _, _, _, x in cases:
        for k in ("bull", "bear"):
            if x[k]["stop_pct"] is not None:
                assert x[k]["stop_pct"] >= CFG.stop_min_pct - 1e-9
