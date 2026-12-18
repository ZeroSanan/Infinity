"""
Infinity — paper trading engine (pure functions, no I/O).

You choose side, entry (market or limit), stop and target. This module:
  * validates and sizes the trade with the Risk Management rules
    (fixed $ risk, $100 margin, leverage rounded down, max 10x);
  * replays 1-minute candles to decide fills and exits, conservatively;
  * computes the result in R and in dollars after fees;
  * summarises closed trades (win rate, expectancy, drawdown, groups).

Conventions
  side      "LONG" or "SHORT";   s = +1 for LONG, -1 for SHORT
  candles   [[open_time_ms, open, high, low, close], ...] CLOSED 1m candles, oldest first
  R         s * (exit - entry) / |entry - initial stop|   (the initial stop is the risk unit,
            even if the stop is moved later)

Conservative fill rules (no tick data inside a minute)
  1. Stop and target both inside one candle -> the STOP counts (flag `ambiguous`).
  2. A candle that opens beyond the stop or target fills at the open (gap).
  3. A limit order fills when price trades at or through the limit; if the candle
     opens beyond it, the fill is at the open (better price). In the fill candle
     the stop can trigger, the target cannot (we cannot know it came after the fill).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

LONG, SHORT = "LONG", "SHORT"


@dataclass
class PaperRules:
    margin_usd: float = 100.0     # Risk Management §2
    max_leverage: int = 10
    stop_min_pct: float = 2.0     # warnings only: practice trades are allowed to break rules
    stop_max_pct: float = 5.0
    min_rr: float = 3.0
    fee_rate: float = 0.0005      # per side (0.05% taker) -> ~0.1% round trip
    risk_tolerance: float = 0.9   # warn when actual risk < 90% of the risk you chose


def _sign(side: str) -> int:
    if side not in (LONG, SHORT):
        raise ValueError("side must be LONG or SHORT")
    return 1 if side == LONG else -1


# ----------------------------------------------------------------------------
# validation and sizing
# ----------------------------------------------------------------------------
def validate(side: str, entry: float, stop: float, tp: float) -> list[str]:
    """Hard errors (the order is refused). Rule breaks are warnings, see size()."""
    err = []
    try:
        s = _sign(side)
    except ValueError as e:
        return [str(e)]
    for name, v in (("entry", entry), ("stop", stop), ("target", tp)):
        if v is None or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            err.append(f"{name} must be a positive number")
    if err:
        return err
    if s * (entry - stop) <= 0:
        err.append("stop must be below entry for a buy" if s > 0 else "stop must be above entry for a sell")
    if s * (tp - entry) <= 0:
        err.append("target must be above entry for a buy" if s > 0 else "target must be below entry for a sell")
    return err


def size(side: str, entry: float, stop: float, tp: float, risk_usd: float,
         rules: PaperRules | None = None) -> dict:
    """Position size, leverage and the trade's numbers, per Risk Management §2."""
    rules = rules or PaperRules()
    s = _sign(side)
    stop_pct = abs(entry - stop) / entry * 100
    tp_pct = abs(tp - entry) / entry * 100
    rr = tp_pct / stop_pct
    wanted = risk_usd / (stop_pct / 100)                 # notional that risks exactly risk_usd
    need_lev = wanted / rules.margin_usd
    if need_lev >= 1:
        leverage = min(int(math.floor(need_lev)), rules.max_leverage)   # round DOWN, cap
        position = leverage * rules.margin_usd
    else:                                                # very wide stop: less than full margin
        leverage, position = 1, wanted
    actual_risk = position * stop_pct / 100
    fees = position * rules.fee_rate * 2                 # approx; exact fee uses the exit price
    warnings = []
    if not (rules.stop_min_pct <= stop_pct <= rules.stop_max_pct):
        warnings.append(f"stop {stop_pct:.2f}% is outside {rules.stop_min_pct:g}–{rules.stop_max_pct:g}%")
    if rr < rules.min_rr:
        warnings.append(f"reward {rr:.2f}R is below {rules.min_rr:g}R")
    if need_lev > rules.max_leverage:
        warnings.append(f"needs {need_lev:.1f}x; capped at {rules.max_leverage}x")
    if actual_risk < rules.risk_tolerance * risk_usd:
        warnings.append(f"actual risk ${actual_risk:.2f} (leverage rounded down)")
    return dict(side=side, entry=entry, stop=stop, tp=tp, stop_pct=stop_pct, tp_pct=tp_pct, rr=rr,
                risk_target=risk_usd, position_usd=position, leverage=leverage, actual_risk=actual_risk,
                fees_est=fees, pnl_at_tp=position * tp_pct / 100 - fees,
                pnl_at_stop=-actual_risk - fees, warnings=warnings, rules_ok=not warnings)


# ----------------------------------------------------------------------------
# candle replay
# ----------------------------------------------------------------------------
def _close(trade: dict, exit_price: float, reason: str, t_ms: int, rules: PaperRules, ambiguous=False):
    s = _sign(trade["side"])
    entry = trade["entry"]
    qty = trade["position_usd"] / entry
    gross = qty * s * (exit_price - entry)
    fees = trade["position_usd"] * rules.fee_rate + qty * exit_price * rules.fee_rate
    trade.update(status="closed", exit_price=exit_price, exit_reason=reason, closed_ms=t_ms,
                 r_multiple=s * (exit_price - entry) / trade["risk_per_unit"],
                 fees_usd=fees, pnl_usd=gross - fees,
                 ambiguous=bool(trade.get("ambiguous") or ambiguous))
    return dict(type="close", t=t_ms, price=exit_price, reason=reason)


def _fill(trade: dict, price: float, t_ms: int):
    trade.update(status="open", entry=price, filled_ms=t_ms,
                 risk_per_unit=abs(price - trade["stop"]), mae_r=0.0, mfe_r=0.0)
    return dict(type="fill", t=t_ms, price=price)


def _excursion(trade: dict, hi: float, lo: float):
    s, e, u = _sign(trade["side"]), trade["entry"], trade["risk_per_unit"]
    best, worst = (hi, lo) if s > 0 else (lo, hi)
    trade["mfe_r"] = max(trade.get("mfe_r", 0.0), s * (best - e) / u)
    trade["mae_r"] = min(trade.get("mae_r", 0.0), s * (worst - e) / u)


def step(trade: dict, candles: list, now_ms: int | None = None, rules: PaperRules | None = None) -> list:
    """Advance a pending/open trade through closed 1m candles newer than trade['last_ms'].
    Mutates `trade` and returns the events (fill / close / expire)."""
    rules = rules or PaperRules()
    s = _sign(trade["side"])
    ev = []
    for t, o, h, l, c in candles:
        if t <= trade.get("last_ms", -1):
            continue
        trade["last_ms"] = t
        if trade["status"] == "pending":
            exp = trade.get("expires_ms")
            if exp is not None and t >= exp:
                trade["status"] = "expired"
                ev.append(dict(type="expire", t=t))
                break
            lim = trade["limit_price"]
            touched = (l <= lim) if s > 0 else (h >= lim)
            if not touched:
                continue
            gap = (o <= lim) if s > 0 else (o >= lim)
            ev.append(_fill(trade, o if gap else lim, t))
            # same candle: stop may trigger, target may not
            adverse = l if s > 0 else h
            if s * (adverse - trade["stop"]) <= 0:
                trade["ambiguous"] = True
                ev.append(_close(trade, trade["stop"], "sl", t, rules))
                break
            _excursion(trade, *(((min(h, trade["tp"]), l) if s > 0 else (h, max(l, trade["tp"])))))
            continue
        if trade["status"] != "open":
            break
        stop, tp = trade["stop"], trade["tp"]
        if s * (o - stop) <= 0:                                  # gapped through the stop
            _excursion(trade, o, o)
            ev.append(_close(trade, o, "sl", t, rules)); break
        if s * (o - tp) >= 0:                                    # gapped through the target
            _excursion(trade, o, o)
            ev.append(_close(trade, o, "tp", t, rules)); break
        hit_sl = (l <= stop) if s > 0 else (h >= stop)
        hit_tp = (h >= tp) if s > 0 else (l <= tp)
        if hit_sl:
            _excursion(trade, *((min(h, tp), stop) if s > 0 else (stop, max(l, tp))))
            ev.append(_close(trade, stop, "sl", t, rules, ambiguous=hit_tp)); break
        if hit_tp:
            _excursion(trade, *((tp, l) if s > 0 else (h, tp)))
            ev.append(_close(trade, tp, "tp", t, rules)); break
        _excursion(trade, h, l)
    return ev


def close_now(trade: dict, price: float, t_ms: int, rules: PaperRules | None = None) -> dict:
    """Manual close at the current price."""
    rules = rules or PaperRules()
    if trade["status"] != "open":
        raise ValueError("only an open trade can be closed")
    return _close(trade, price, "manual", t_ms, rules)


def new_trade(side, order_type, entry, stop, tp, risk_usd, now_ms, current_price,
              limit_expiry_hours=48, rules: PaperRules | None = None) -> dict:
    """Build a trade dict. Market orders fill at `current_price`. A limit order on the
    wrong side of the current price (it would fill immediately) becomes a market order."""
    rules = rules or PaperRules()
    s = _sign(side)
    ref = current_price if order_type == "market" else entry
    errs = validate(side, ref, stop, tp)
    if errs:
        raise ValueError("; ".join(errs))
    sz = size(side, ref, stop, tp, risk_usd, rules)
    trade = dict(side=side, order_type=order_type, stop=stop, tp=tp, initial_stop=stop,
                 risk_usd=risk_usd, position_usd=sz["position_usd"], leverage=sz["leverage"],
                 warnings=sz["warnings"], rules_ok=sz["rules_ok"], created_ms=now_ms,
                 last_ms=now_ms, ambiguous=False)        # the minute of the click is skipped
    if order_type == "limit" and s * (current_price - entry) > 0:
        trade.update(status="pending", limit_price=entry,
                     expires_ms=now_ms + int(limit_expiry_hours * 3_600_000))
    else:
        trade["order_type"] = "market"
        _fill(trade, current_price, now_ms)
    return trade


# ----------------------------------------------------------------------------
# statistics
# ----------------------------------------------------------------------------
def stats(closed: list, start_equity: float = 1000.0, group_key=None) -> dict:
    """Summary of closed trades (sorted by close time). `group_key(trade) -> str` adds per-group rows."""
    tr = sorted([t for t in closed if t.get("status") == "closed"], key=lambda t: t["closed_ms"])
    out = _summary(tr, start_equity)
    if group_key:
        groups = {}
        for t in tr:
            groups.setdefault(group_key(t), []).append(t)
        out["groups"] = {k: _summary(v, start_equity, curve=False) for k, v in sorted(groups.items())}
    return out


def _summary(tr, start_equity, curve=True):
    n = len(tr)
    if n == 0:
        return dict(n=0)
    R = [t["r_multiple"] for t in tr]
    P = [t["pnl_usd"] for t in tr]
    wins = [p for p in P if p > 0]
    losses = [p for p in P if p <= 0]
    eq, peak, mdd, mdd_pct, pts = start_equity, start_equity, 0.0, 0.0, []
    for t in tr:
        eq += t["pnl_usd"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
        mdd_pct = max(mdd_pct, (peak - eq) / peak * 100 if peak > 0 else 0)
        pts.append([t["closed_ms"], round(eq, 2)])
    res = dict(n=n, wins=len(wins), losses=len(losses), win_rate=len(wins) / n * 100,
               total_r=sum(R), avg_r=sum(R) / n, avg_win_r=_mean([r for r in R if r > 0]),
               avg_loss_r=_mean([r for r in R if r <= 0]),
               total_pnl=sum(P), profit_factor=(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
               equity=eq, max_drawdown_usd=mdd, max_drawdown_pct=mdd_pct,
               avg_mfe_r=_mean([t.get("mfe_r", 0) for t in tr]), avg_mae_r=_mean([t.get("mae_r", 0) for t in tr]),
               ambiguous=sum(1 for t in tr if t.get("ambiguous")))
    if curve:
        res["curve"] = [[tr[0].get("filled_ms", tr[0]["closed_ms"]), start_equity]] + pts
    return res


def _mean(v):
    return sum(v) / len(v) if v else None
