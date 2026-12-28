"""
Where the money sits: context for the chart, never a signal
===========================================================
Pure functions, no I/O.

- volume_profile(): traded dollars by price from closed 1h candles. Binance gives one
  total per candle, not a price split, so each candle's volume is spread evenly over
  its high-low range. That makes the profile an estimate.
- stop_areas(): swing highs above price and swing lows below it that no later candle
  has traded through. Stops tend to gather just beyond them. Real stop orders are not
  public; this marks the likely places only.
"""
from __future__ import annotations

import pandas as pd

from core import price_action as pam

VALUE_AREA = 0.70       # share of volume inside the value area
MERGE_PCT = 0.35        # swings closer than this (in %) are one area
WINDOW_PCT = 20.0       # areas further from price are left out
PER_SIDE = 4


def volume_profile(candles: list, bins: int = 48) -> dict | None:
    """candles: closed [t, o, h, l, c, quote_volume]. None when nothing traded."""
    rows = [(c[3], c[2], c[5]) for c in candles if c[5] > 0 and c[2] >= c[3] > 0]
    if not rows:
        return None
    lo, hi = min(r[0] for r in rows), max(r[1] for r in rows)
    if hi <= lo:
        return None
    step = (hi - lo) / bins
    vol = [0.0] * bins
    for l, h, q in rows:
        a = min(bins - 1, int((l - lo) / step))
        b = min(bins - 1, int((h - lo) / step))
        if a == b:
            vol[a] += q
            continue
        for i in range(a, b + 1):
            part = min(h, lo + (i + 1) * step) - max(l, lo + i * step)
            vol[i] += q * max(0.0, part) / (h - l)
    total = sum(vol)
    poc = max(range(bins), key=vol.__getitem__)
    a = b = poc                                    # grow from the busiest price, larger side first
    inside = vol[poc]
    while inside < VALUE_AREA * total and (a > 0 or b < bins - 1):
        down = vol[a - 1] if a > 0 else -1.0
        up = vol[b + 1] if b < bins - 1 else -1.0
        if up >= down:
            b += 1
            inside += up
        else:
            a -= 1
            inside += down
    return {"low": lo, "step": step, "volumes": vol, "total": total,
            "poc": lo + (poc + 0.5) * step, "value_low": lo + a * step, "value_high": lo + (b + 1) * step}


def stop_areas(df4: pd.DataFrame, cfg: pam.PAMConfig | None = None) -> list:
    """[{side: above|below, price, lo, hi, swings, daily, distance_pct}], nearest first per side.
    `df4` = closed 4H candles. `price` is the edge price has to pass: the highest high / lowest low."""
    cfg = cfg or pam.PAMConfig()
    px = float(df4["close"].iloc[-1])
    highs, lows = df4["high"].to_numpy(), df4["low"].to_numpy()
    after = lambda ts, bars: df4.index.searchsorted(ts) + bars       # first 4H bar after the swing's candle
    found = {"H": [], "L": []}
    dD = pam._daily_complete(df4)
    for df, daily, mult, rng, width in ((df4, False, cfg.swing_mult_ltf, cfg.range_bars_ltf, 1),
                                        (dD, True, cfg.swing_mult_htf, cfg.range_bars_htf, 6)):
        for p in pam.structure(df, cfg, mult, rng).pivots:
            k = after(df.index[p.idx], width)
            taken = (highs[k:] > p.price).any() if p.kind == "H" else (lows[k:] < p.price).any()
            beyond = p.price > px if p.kind == "H" else p.price < px
            if beyond and not taken and abs(p.price - px) / px * 100 <= WINDOW_PCT:
                found[p.kind].append((float(p.price), daily))
    out = []
    for kind, side in (("H", "above"), ("L", "below")):
        groups = []
        for price, daily in sorted(set(found[kind]), reverse=kind == "L"):      # nearest to price first
            if groups and abs(price - groups[-1][0][0]) / price * 100 <= MERGE_PCT:
                groups[-1].append((price, daily))
            else:
                groups.append([(price, daily)])
        for g in groups[:PER_SIDE]:
            ps = [p for p, _ in g]
            edge = max(ps) if kind == "H" else min(ps)
            out.append({"side": side, "price": edge, "lo": min(ps), "hi": max(ps), "swings": len(set(ps)),
                        "daily": any(d for _, d in g), "distance_pct": (edge - px) / px * 100})
    return out
