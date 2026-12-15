"""Tests for core/price_action.py: no-repaint, long/short symmetry, outcome sanity.

Run:  python3 -m pytest tests/test_pam.py -q        (add -s to see the summary prints)

Simulated 4H data only: these tests prove the mechanics (no look-ahead,
symmetric rules, gates respected), NOT that the model has an edge.
"""
import os
import sys
import time

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.price_action import (  # noqa: E402
    BEAR, BULL, STATE_NAME, PAMConfig, current_read, detect, mirror, tier,
)


def synth(seed, bars=6570, sub=24):
    """Regime-switching path, 10-min steps aggregated to 4H OHLC."""
    rng = np.random.default_rng(seed)
    steps = bars * sub
    regime = np.repeat(rng.choice([-1, 0, 1], size=bars // 120 + 1, p=[.3, .3, .4]), 120 * sub)[:steps]
    vol = 0.0025 * np.exp(np.repeat(rng.normal(0, .35, bars // 60 + 1), 60 * sub)[:steps])
    r = rng.normal(regime * 0.00012, vol)
    p = 30000 * np.exp(np.cumsum(r))
    m = p.reshape(bars, sub)
    idx = pd.date_range("2023-01-01", periods=bars, freq="4h", tz="UTC")
    o = np.r_[30000, m[:-1, -1]]
    return pd.DataFrame({"open": o, "high": np.maximum(m.max(1), o), "low": np.minimum(m.min(1), o),
                         "close": m[:, -1]}, index=idx)


def outcome(df, s, horizon=90):
    """R multiple of one signal: stop or TP, whichever is hit first (stop wins a same-bar tie)."""
    h, l, c = df.high.values, df.low.values, df.close.values
    b, E, SL, TP = s.bar, s.entry, s.stop, s.tp
    risk = abs(E - SL)
    for i in range(b + 1, min(b + 1 + horizon, len(df))):
        if s.side == "LONG":
            if l[i] <= SL: return -1.0
            if h[i] >= TP: return (TP - E) / risk
        else:
            if h[i] >= SL: return -1.0
            if l[i] <= TP: return (E - TP) / risk
    last = c[min(b + horizon, len(df) - 1)]
    return ((last - E) if s.side == "LONG" else (E - last)) / risk


KEY = ["bar", "side", "status", "entry", "stop", "tp"]


@pytest.fixture(scope="module")
def df():
    return synth(7)


@pytest.fixture(scope="module")
def full(df):
    t0 = time.time()
    out = detect(df)
    print(f"\nbars={len(df)}  candidates={len(out)}  runtime={time.time() - t0:.2f}s")
    return out


def test_detect_finds_candidates(full):
    assert len(full) > 0
    assert set(full.status) <= {"SIGNAL", "REJECTED"}
    assert set(full.side) <= {"LONG", "SHORT"}
    assert (full.status == "SIGNAL").any(), "seed 7 is expected to produce at least one signal"


@pytest.mark.parametrize("cut", [2000, 3500, 5000])
def test_no_repaint(df, full, cut):
    """Truncating the data must not change any row before the cut."""
    part = detect(df.iloc[:cut])
    a = full[full.bar < cut - 1][KEY].reset_index(drop=True).round(6)
    b = part[part.bar < cut - 1][KEY].reset_index(drop=True).round(6)
    assert len(a) > 0
    pd.testing.assert_frame_equal(a, b)


def test_symmetry(df, full):
    """Shorts on the series == longs on the mirrored series."""
    m = detect(mirror(df))
    s1 = full[full.side == "SHORT"][["bar", "status"]].reset_index(drop=True)
    s2 = m[m.side == "LONG"][["bar", "status"]].reset_index(drop=True)
    assert len(s1) > 0
    pd.testing.assert_frame_equal(s1, s2)


def test_signals_respect_gates(full):
    """Every SIGNAL passes the 2-5% stop gate and R >= 3; stop and TP sit on the right side."""
    cfg = PAMConfig()
    sig = full[full.status == "SIGNAL"]
    assert sig.stop_pct.between(cfg.stop_min_pct, cfg.stop_max_pct).all()
    assert (sig.R >= cfg.min_rr).all()
    longs, shorts = sig[sig.side == "LONG"], sig[sig.side == "SHORT"]
    assert ((longs.stop < longs.entry) & (longs.tp > longs.entry)).all()
    assert ((shorts.stop > shorts.entry) & (shorts.tp < shorts.entry)).all()
    assert (full[full.status == "REJECTED"].reasons.str.len() > 0).all()


def test_outcome_sanity_across_seeds():
    """Mechanics only: a loss is never worse than -1R, a win never better than the planned R."""
    allr, planned = [], []
    for seed in range(1, 9):
        d = synth(seed)
        sig = detect(d)
        sig = sig[sig.status == "SIGNAL"]
        for s in sig.itertuples():
            allr.append(outcome(d, s))
            planned.append(s.R)
    allr, planned = np.array(allr), np.array(planned)
    print(f"\nsimulated signals={len(allr)}  win%={np.mean(allr > 0) * 100:.1f}  avgR={allr.mean():.2f}")
    assert len(allr) > 0
    assert (allr >= -1.0 - 1e-9).all()
    assert (allr <= planned + 1e-6).all()


def test_current_read_shape(df):
    cr = current_read(df)
    assert set(cr) >= {"price", "daily_state", "h4_state", "layer3_vote", "last_daily_pivots", "nearest_zones"}
    assert cr["daily_state"] in STATE_NAME.values() and cr["h4_state"] in STATE_NAME.values()
    expected_vote = {STATE_NAME[BULL]: 1, STATE_NAME[BEAR]: -1}.get(cr["daily_state"], 0)
    assert cr["layer3_vote"] == expected_vote
    assert len(cr["last_daily_pivots"]) <= 4
    for z in cr["nearest_zones"]:
        assert z["tf"] in ("4H", "1D") and z["kind"] in ("demand", "supply") and z["bottom"] < z["top"]


def test_tier_grades():
    assert (tier(70), tier(69.9), tier(50), tier(49.9)) == ("A", "B", "B", "C")


def test_summary_report(full, df):
    """Informational (pytest -s): rejection reasons and sample signals, as the original script printed."""
    rej = full[full.status == "REJECTED"].reasons.str.split(";").explode().str.split("=").str[0]
    print("\nrejection reasons (seed 7):\n" + rej.value_counts().to_string())
    sample = full[full.status == "SIGNAL"][
        ["time", "side", "score", "entry", "stop", "tp", "stop_pct", "R", "tp_source"]].head(6)
    num = sample.select_dtypes("number").columns
    print("\nsample signals:\n" + sample.assign(**sample[num].round(2)).to_string(index=False))
    print("\ncurrent_read:", current_read(df))


@pytest.mark.parametrize("hour_bars", range(6))
def test_current_read_daily_uses_last_closed_day(df, hour_bars):
    """The Daily part of current_read() is the same whether the data ends at the
    20:00 bar (Daily D complete, kept) or 1-5 bars into D+1 (D+1 forming, dropped)."""
    end = 6000 - 6000 % 6                      # first bar of a day (00:00)
    closed = df.iloc[:end]                     # ends with the 20:00 bar of day D
    assert closed.index[-1].hour == 20
    later = df.iloc[:end + hour_bars]          # 0..5 bars of day D+1 on top
    a, b = current_read(closed), current_read(later)
    assert a["daily_state"] == b["daily_state"]
    assert a["last_daily_pivots"] == b["last_daily_pivots"]


def test_current_read_includes_completed_day(df):
    """At the 20:00 close the just-completed Daily D is included (not lagged to D-1)."""
    end = 6000 - 6000 % 6
    from core.price_action import structure, to_daily
    cfg = PAMConfig()
    expect = structure(to_daily(df.iloc[:end]), cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    got = current_read(df.iloc[:end])
    assert got["daily_state"] == STATE_NAME[int(expect.state[-1])]
    assert got["last_daily_pivots"] == [(p.label, round(p.price, 2)) for p in expect.pivots[-4:]]


def test_current_read_last_events(df):
    cr = current_read(df)
    for key in ("daily_last_event", "h4_last_event"):
        ev = cr[key]
        assert ev is None or (ev["event"] in ("BOS_UP", "BOS_DN", "CHOCH_UP", "CHOCH_DN")
                              and pd.Timestamp(ev["time"]) <= df.index[-1])


# ── scenarios() / chart_data(): Movers "possibilities" ───────────────────────

CUTS = list(range(900, 6500, 211))


@pytest.mark.parametrize("cut", CUTS[::3])
def test_scenarios_symmetry(df, cut):
    """Bear scenario on df == bull scenario on the mirrored series, prices negated."""
    from core.price_action import scenarios
    d = df.iloc[:cut]
    a, b = scenarios(d)["bear"], scenarios(mirror(d))["bull"]
    assert a["status"] == b["status"]
    for k in ("entry", "stop", "tp", "trigger", "flip_level"):
        assert (a[k] is None) == (b[k] is None)
        if a[k] is not None:
            assert a[k] == pytest.approx(-b[k], rel=1e-9)


def test_scenarios_status_rules(df):
    from core.price_action import scenarios
    for cut in CUTS:
        d = df.iloc[:cut]
        setups = detect(d)
        sc = scenarios(d, setups=setups)
        last = setups[(setups.status == "SIGNAL") & (setups.bar >= cut - 2)]
        for side, key, sign in (("bull", "LONG", 1), ("bear", "SHORT", -1)):
            s = sc[side]
            fired = (last.side == key).any()
            assert (s["status"] == "ACTIVE") == fired          # ACTIVE ⟺ a real SIGNAL on the last 2 bars
            if s["status"] == "BLOCKED":
                assert s["daily_state"] != ("BULL" if side == "bull" else "BEAR")
                assert s["entry"] is None
            if s["status"] in ("ARMED", "WAITING") and s["entry"] is not None and s["stop"] is not None:
                assert sign * (s["entry"] - s["stop"]) > 0       # stop on the correct side
                if s["tp"] is not None:
                    assert sign * (s["tp"] - s["entry"]) > 0
            if s["viable"]:
                assert 2.0 <= s["stop_pct"] <= 5.0 and s["R"] >= 3.0
            if s["status"] == "ARMED" and s["trigger"] is not None:
                assert s["viable"]                               # never "armed" with a bad trade


def test_chart_data_shape(df):
    import json
    from core.price_action import chart_data
    cd = chart_data(df.iloc[:4000], bars=120)
    assert len(cd["candles"]) == 120
    t0 = cd["candles"][0][0]
    assert all(p["t"] >= t0 for p in cd["pivots"]) and all(e["t"] >= t0 for e in cd["events"])
    assert len([z for z in cd["zones"]]) <= 8 and all(z["lo"] < z["hi"] for z in cd["zones"])
    assert set(cd["scenarios"]) == {"bull", "bear", "lead"}
    assert isinstance(cd["sr_levels"], list)
    json.dumps(cd, default=float)                               # serialisable after numpy → float


# ── sr_levels(): automatic support / resistance ──────────────────────────────

def _range_series(lo=100.0, hi=120.0, cycles=6, bars=1000, seed=0):
    """Price bouncing between two known levels with noise: the levels must be found."""
    rng = np.random.default_rng(seed)
    t = np.linspace(0, cycles * 2 * np.pi, bars * 24)
    mid, amp = (lo + hi) / 2, (hi - lo) / 2
    p = mid + amp * np.clip(1.15 * np.sin(t), -1, 1) + rng.normal(0, 0.25, t.size)
    m = p.reshape(bars, 24)
    o = np.r_[m[0, 0], m[:-1, -1]]
    idx = pd.date_range("2025-01-01", periods=bars, freq="4h", tz="UTC")
    return pd.DataFrame({"open": o, "high": np.maximum(m.max(1), o),
                         "low": np.minimum(m.min(1), o), "close": m[:, -1]}, index=idx)


def test_sr_finds_known_range_levels():
    from core.price_action import sr_levels
    L = sr_levels(_range_series())
    sup = [x for x in L if x["role"] == "support"]
    res = [x for x in L if x["role"] == "resistance"]
    assert any(abs(x["price"] - 100) < 1.5 and x["strong"] for x in sup)
    assert any(abs(x["price"] - 120) < 1.5 and x["strong"] for x in res)


@pytest.mark.parametrize("cut", [2000, 3500, 5000, 6500])
def test_sr_properties(df, cut):
    from core.price_action import sr_levels, SRConfig
    d = df.iloc[cut - 1000:cut]
    price, L, sr = float(d.close.iloc[-1]), sr_levels(df.iloc[cut - 1000:cut]), SRConfig()
    assert sum(x["role"] == "support" for x in L) <= sr.per_side
    assert sum(x["role"] == "resistance" for x in L) <= sr.per_side
    for x in L:
        assert 0 <= x["score"] <= 100 and x["score"] >= sr.min_score
        assert abs(x["price"] - price) / price * 100 <= sr.window_pct
        assert (x["price"] < price) == (x["role"] == "support")
        assert x["strong"] == (x["score"] >= sr.strong_score)
        assert x["low"] <= x["price"] <= x["high"]


@pytest.mark.parametrize("cut", [2500, 4500])
def test_sr_symmetry(df, cut):
    from core.price_action import sr_levels
    d = df.iloc[cut - 1000:cut]
    a = sorted(sr_levels(d), key=lambda x: x["price"])
    b = sorted(sr_levels(mirror(d)), key=lambda x: -x["price"])
    assert len(a) == len(b)
    for x, y in zip(a, b):
        assert x["price"] == pytest.approx(-y["price"], rel=1e-9)
        assert x["score"] == y["score"] and x["role"] != y["role"]


def test_strong_levels_feed_detect(df):
    """Strong auto levels plug into detect() like manual levels (no crash, same columns)."""
    from core.price_action import sr_levels, strong_level_prices
    d = df.iloc[3000:4000]
    lv = strong_level_prices(sr_levels(d))
    out = detect(d, levels=lv)
    assert list(out.columns[:5]) == list(detect(d).columns[:5])


# ── regression: wick spike into old supply (MIRA/USDT, Dec 2026) ─────────────
# A single 4H wick spiked +60% into an old supply zone and price fell back.
# Bugs: bear scenario showed ARMED 30% below the zone, used a trigger from before
# the rally (stop 130%), and put the target on the wrong side of entry (-0.0R).

def _spiked(df, every=400, size=0.6):
    d = df.copy()
    for i in range(300, len(d), every):
        d.iloc[i, d.columns.get_loc("high")] *= 1 + size       # wick only: close unchanged
    return d


def test_spike_scenarios_never_show_bad_trades(df):
    from core.price_action import scenarios, PAMConfig
    cfg, d0 = PAMConfig(), _spiked(df)
    seen = 0
    for spike in range(300, len(d0) - 30, 400):
        for k in (2, 6, 12, 24):                                # bars after each spike
            cut = spike + k
            if cut < 900: continue
            d = d0.iloc[:cut]
            sc = scenarios(d)
            for side, sign in (("bull", 1), ("bear", -1)):
                s = sc[side]
                if s["tp"] is not None and s["entry"] is not None:
                    assert sign * (s["tp"] - s["entry"]) > 0, (cut, side, s)   # target on the right side
                if s["status"] == "ARMED" and s["trigger"] is not None:
                    assert s["viable"], (cut, side, s)                          # armed = tradeable
                    assert cfg.stop_min_pct <= s["stop_pct"] <= cfg.stop_max_pct
                if s["status"] == "NO_TRADE":
                    assert s["reason"]
                seen += 1
    assert seen > 0


def test_detect_targets_on_correct_side(df):
    out = detect(_spiked(df).iloc[:4000])
    for r in out.itertuples():
        if np.isfinite(r.tp):
            assert (r.tp > r.entry) if r.side == "LONG" else (r.tp < r.entry), r
