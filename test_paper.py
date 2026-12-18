"""Tests for core/paper.py — sizing, fills, exits, P&L and stats. Pure, no network."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from core.paper import PaperRules, close_now, new_trade, size, stats, step, validate  # noqa: E402

T0 = 1_766_000_000_000
M = 60_000


def c(i, o, h, l, cl):
    return [T0 + i * M, o, h, l, cl]


def mk(side="LONG", typ="market", entry=100.0, stop=96.0, tp=112.0, price=100.0, risk=20):
    return new_trade(side, typ, entry, stop, tp, risk, T0, price)


# ── validation and sizing ────────────────────────────────────────────────────

def test_validate_sides():
    assert validate("LONG", 100, 96, 112) == []
    assert validate("SHORT", 100, 104, 88) == []
    assert "stop must be below entry for a buy" in validate("LONG", 100, 101, 112)
    assert "target must be below entry for a sell" in validate("SHORT", 100, 104, 101)
    assert validate("LONG", 100, -1, 112)
    assert validate("UP", 100, 96, 112)


@pytest.mark.parametrize("stop_pct,lev,pos", [(2, 10, 1000), (3, 6, 600), (4, 5, 500), (5, 4, 400)])
def test_size_matches_risk_management_table(stop_pct, lev, pos):
    s = size("LONG", 100, 100 - stop_pct, 100 + 3 * stop_pct, 20)
    assert s["leverage"] == lev and s["position_usd"] == pytest.approx(pos)
    assert s["actual_risk"] == pytest.approx(pos * stop_pct / 100)
    assert s["rr"] == pytest.approx(3)


def test_size_warnings():
    s = size("LONG", 100, 99, 101, 20)                  # 1% stop, 1R
    assert s["leverage"] == 10                          # capped
    assert any("outside" in w for w in s["warnings"]) and any("below 3" in w for w in s["warnings"])
    assert any("capped" in w for w in s["warnings"]) and not s["rules_ok"]
    w = size("LONG", 100, 50, 300, 20)                  # 50% stop: less than full margin
    assert w["leverage"] == 1 and w["position_usd"] == pytest.approx(40)


# ── market orders ────────────────────────────────────────────────────────────

def test_long_hits_target():
    t = mk()
    ev = step(t, [c(1, 100, 101, 99, 100.5), c(2, 100.5, 112.5, 100, 112)])
    assert ev[-1]["reason"] == "tp" and t["exit_price"] == 112
    assert t["r_multiple"] == pytest.approx(3)
    qty = 500 / 100                                     # 4% stop -> $500 position
    assert t["pnl_usd"] == pytest.approx(qty * 12 - (500 * 0.0005 + qty * 112 * 0.0005))
    assert t["mfe_r"] == pytest.approx(3) and t["mae_r"] == pytest.approx(-0.25)


def test_short_hits_stop():
    t = mk("SHORT", entry=100, stop=104, tp=88)
    step(t, [c(1, 100, 103, 99, 102), c(2, 102, 104.2, 101, 104)])
    assert t["exit_reason"] == "sl" and t["exit_price"] == 104 and t["r_multiple"] == pytest.approx(-1)
    assert t["pnl_usd"] < -20


def test_same_candle_counts_stop_and_flags_ambiguous():
    t = mk()
    step(t, [c(1, 100, 113, 95, 105)])
    assert t["exit_reason"] == "sl" and t["ambiguous"]


def test_gap_through_stop_fills_at_open():
    t = mk()
    step(t, [c(1, 94, 95, 93, 94)])
    assert t["exit_price"] == 94 and t["r_multiple"] == pytest.approx(-1.5)


def test_gap_through_target_fills_at_open():
    t = mk("SHORT", entry=100, stop=104, tp=88)
    step(t, [c(1, 87, 88, 86, 87)])
    assert t["exit_reason"] == "tp" and t["exit_price"] == 87 and t["r_multiple"] == pytest.approx(3.25)


def test_click_minute_and_old_candles_ignored():
    t = mk()
    step(t, [c(-3, 100, 120, 90, 100), c(0, 100, 120, 90, 100)])   # before / during the click
    assert t["status"] == "open"
    step(t, [c(1, 100, 101, 99, 100)])
    step(t, [c(1, 100, 120, 90, 100)])                              # replayed candle: ignored
    assert t["status"] == "open"


# ── limit orders ─────────────────────────────────────────────────────────────

def test_limit_fills_then_target_next_candle():
    t = mk(typ="limit", entry=98, stop=95, tp=107, price=100)
    assert t["status"] == "pending"
    step(t, [c(1, 100, 100.5, 99, 99.5)])
    assert t["status"] == "pending"
    step(t, [c(2, 99.5, 108, 97.5, 99)])                 # fills at 98; TP in fill candle NOT counted
    assert t["status"] == "open" and t["entry"] == 98
    step(t, [c(3, 99, 107.5, 98.5, 107)])
    assert t["exit_reason"] == "tp" and t["r_multiple"] == pytest.approx(3)


def test_limit_fill_candle_can_stop_out():
    t = mk(typ="limit", entry=98, stop=95, tp=107, price=100)
    step(t, [c(1, 100, 100, 94, 96)])
    assert t["exit_reason"] == "sl" and t["ambiguous"]


def test_limit_gap_fills_at_better_open():
    t = mk(typ="limit", entry=98, stop=95, tp=107, price=100)
    step(t, [c(1, 97, 98.5, 96.5, 98)])
    assert t["entry"] == 97 and t["risk_per_unit"] == pytest.approx(2)


def test_limit_on_wrong_side_becomes_market():
    t = mk(typ="limit", entry=101, stop=95, tp=120, price=100)   # buy limit above price
    assert t["status"] == "open" and t["order_type"] == "market" and t["entry"] == 100


def test_limit_expires():
    t = new_trade("LONG", "limit", 98, 95, 107, 20, T0, 100, limit_expiry_hours=1)
    step(t, [c(30, 100, 101, 99, 100), c(61, 100, 101, 97, 100)])
    assert t["status"] == "expired"


def test_short_limit_mirror():
    t = mk("SHORT", typ="limit", entry=102, stop=105, tp=93, price=100)
    step(t, [c(1, 100, 102.5, 99.8, 101)])
    assert t["status"] == "open" and t["entry"] == 102
    step(t, [c(2, 101, 101.5, 92.5, 93)])
    assert t["exit_reason"] == "tp" and t["r_multiple"] == pytest.approx(3)


# ── manual close and stats ───────────────────────────────────────────────────

def test_manual_close():
    t = mk()
    close_now(t, 102, T0 + 5 * M)
    assert t["exit_reason"] == "manual" and t["r_multiple"] == pytest.approx(0.5)
    with pytest.raises(ValueError):
        close_now(t, 103, T0 + 6 * M)


def test_stats():
    trades = []
    for i, (exit_, r) in enumerate([(112, 3), (96, -1), (96, -1), (108, 2)]):
        t = mk(); t["snapshot"] = {"scenario_status": "ARMED" if i % 2 == 0 else "BLOCKED"}
        close_now(t, exit_, T0 + (i + 1) * M)
        trades.append(t)
    s = stats(trades, 1000, group_key=lambda t: t["snapshot"]["scenario_status"])
    assert s["n"] == 4 and s["wins"] == 2 and s["win_rate"] == 50
    assert s["total_r"] == pytest.approx(3) and s["avg_r"] == pytest.approx(0.75)
    assert s["equity"] == pytest.approx(1000 + sum(t["pnl_usd"] for t in trades))
    assert s["max_drawdown_usd"] > 0 and len(s["curve"]) == 5
    assert s["groups"]["ARMED"]["n"] == 2 and s["groups"]["ARMED"]["total_r"] == pytest.approx(3 - 1)
    assert stats([], 1000) == {"n": 0}


def test_random_walk_has_no_edge():
    """Sanity: 3R trades on a driftless random walk should average about 0R before fees."""
    import random
    random.seed(1)
    Rs = []
    for k in range(1500):
        t = mk(entry=100, stop=99, tp=103, price=100)
        p, i = 100.0, 1
        while t["status"] == "open" and i < 20000:
            o = p; p *= math.exp(random.gauss(0, 0.0015))
            hi, lo = max(o, p) * 1.0003, min(o, p) * 0.9997
            step(t, [c(i, o, hi, lo, p)]); i += 1
        if t["status"] == "closed":
            Rs.append(t["r_multiple"])
    avg = sum(Rs) / len(Rs)
    assert -0.25 < avg < 0.2, avg
