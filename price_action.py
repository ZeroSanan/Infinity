"""
Infinity — Price Action Model (PAM)
====================================

A fully rule-based, numeric implementation of `Market Structure.md` and the
chart steps (1, 2, 3, 6) of `Trading Playbook.md`.

Input : 4H OHLC DataFrame (DatetimeIndex UTC, columns open/high/low/close).
        The Daily series is built from it internally.
Output: one row per evaluated setup (SIGNAL or REJECTED with reasons).

Design rules
* No look-ahead: a swing point is used only from the bar that confirms it;
  Daily information reaches a 4H bar only after the Daily candle has closed.
* Symmetry: shorts are found by running the long logic on the mirrored
  series (price -> -price), so LONG and SHORT rules can never drift apart.
* Every threshold is in ATR units or percent, so it carries across coins.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import numpy as np
import pandas as pd

BULL, BULL_P, RANGE, BEAR_P, BEAR = 2, 1, 0, -1, -2
STATE_NAME = {2: "BULL", 1: "BULL_PENDING", 0: "RANGE", -1: "BEAR_PENDING", -2: "BEAR"}


@dataclass
class PAMConfig:
    atr_n: int = 14
    swing_mult_htf: float = 2.0     # Daily swing = reversal >= 2.0 x ATR_D
    swing_mult_ltf: float = 2.0     # 4H swing    = reversal >= 2.0 x ATR_4H
    internal_k: int = 2             # 4H internal fractal half-width (bars)
    eq_tol: float = 0.10            # equal highs/lows tolerance, x ATR
    break_mode: str = "close"       # "close" or "full_body"
    range_bars_htf: int | None = None  # optional: no break for N Daily bars AND boxed -> RANGE
    range_bars_ltf: int | None = None  # (off by default: a trend holds until an opposite break)
    fvg_min: float = 0.10           # min imbalance size, x ATR
    origin_lookback: int = 3        # bars searched for the zone origin candle
    disc_lo: float = 0.50           # discount band (retracement of Daily leg)
    disc_hi: float = 0.886
    level_tol: float = 0.5          # user S/R level touch tolerance, x ATR_4H
    stop_buf: float = 0.5           # stop buffer, x ATR_4H
    stop_min_pct: float = 2.0
    stop_max_pct: float = 5.0
    min_rr: float = 3.0
    tp_haircut: float = 0.1         # exit this many ATR_4H before the target
    area_near_atr: float = 1.5      # scenarios: price counts as 'at the area' up to 1.5 ATR_4H beyond it


# ----------------------------------------------------------------------------
# primitives
# ----------------------------------------------------------------------------
def wilder_atr(h, l, c, n):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    a = np.empty_like(tr)
    a[0] = tr[0]
    for i in range(1, len(tr)):
        a[i] = a[i - 1] + (tr[i] - a[i - 1]) / min(i + 1, n)
    return a


@dataclass
class Pivot:
    idx: int          # bar of the extreme
    price: float
    kind: str         # 'H' or 'L'
    confirmed: int    # first bar at whose close the pivot is known
    label: str = ""   # HH / LH / EQH / HL / LL / EQL


def zigzag(h, l, a, mult):
    """ATR zigzag: an extreme becomes a swing once price reverses >= mult*ATR."""
    piv, n = [], len(h)
    d, hi, hi_i, lo, lo_i = 0, h[0], 0, l[0], 0
    for t in range(1, n):
        if d >= 0 and h[t] > hi:
            hi, hi_i = h[t], t
        if d <= 0 and l[t] < lo:
            lo, lo_i = l[t], t
        thr = mult * a[t]
        if d >= 0 and hi_i < t and hi - l[t] >= thr:
            piv.append(Pivot(hi_i, hi, "H", t))
            seg = l[hi_i + 1:t + 1]
            lo_i = hi_i + 1 + int(np.argmin(seg)); lo = l[lo_i]; d = -1
        elif d <= 0 and lo_i < t and h[t] - lo >= thr:
            piv.append(Pivot(lo_i, lo, "L", t))
            seg = h[lo_i + 1:t + 1]
            hi_i = lo_i + 1 + int(np.argmax(seg)); hi = h[hi_i]; d = 1
    return piv


def label_pivots(piv, a, tol):
    last = {"H": None, "L": None}
    for p in piv:
        prev = last[p.kind]
        if prev is None:
            p.label = "H" if p.kind == "H" else "L"
        else:
            diff = p.price - prev.price
            if abs(diff) <= tol * a[p.confirmed]:
                p.label = "EQ" + p.kind
            elif p.kind == "H":
                p.label = "HH" if diff > 0 else "LH"
            else:
                p.label = "HL" if diff > 0 else "LL"
        last[p.kind] = p
    return piv


def fractals(h, l, k):
    out = []
    for i in range(k, len(h) - k):
        if h[i] > h[i - k:i].max() and h[i] >= h[i + 1:i + k + 1].max():
            out.append(Pivot(i, h[i], "H", i + k))
        if l[i] < l[i - k:i].min() and l[i] <= l[i + 1:i + k + 1].min():
            out.append(Pivot(i, l[i], "L", i + k))
    return sorted(out, key=lambda p: (p.confirmed, p.idx))


# ----------------------------------------------------------------------------
# structure engine
# ----------------------------------------------------------------------------
@dataclass
class Zone:
    kind: str          # 'demand' or 'supply'
    created: int       # bar of the BOS that created it
    origin: int
    bottom: float
    top: float
    fvg: float         # largest imbalance in the impulse, price units
    dead: int | None = None
    touches: list = field(default_factory=list)

    def alive(self, i):
        return self.created <= i and (self.dead is None or self.dead > i)


@dataclass
class Structure:
    pivots: list
    state: np.ndarray
    event: np.ndarray
    event_level: np.ndarray   # price of the swing that was broken / swept
    legA: np.ndarray   # origin low of current bullish impulse
    legB: np.ndarray   # highest high since that impulse broke structure
    zones: list
    atr: np.ndarray


def structure(df, cfg: PAMConfig, mult, range_bars) -> Structure:
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = len(c)
    a = wilder_atr(h, l, c, cfg.atr_n)
    piv = label_pivots(zigzag(h, l, a, mult), a, cfg.eq_tol)
    by_conf = defaultdict(list)
    for p in piv:
        by_conf[p.confirmed].append(p)

    state = np.zeros(n, int); event = np.full(n, "", dtype=object); ev_lvl = np.full(n, np.nan)
    legA = np.full(n, np.nan); legB = np.full(n, np.nan)
    zones: list[Zone] = []
    sh = sl = last_hp = last_lp = None
    st, last_break, A, B = RANGE, -10**9, np.nan, np.nan

    def brk_up(t, lvl):
        return (c[t] > lvl) if cfg.break_mode == "close" else (min(o[t], c[t]) > lvl)

    def brk_dn(t, lvl):
        return (c[t] < lvl) if cfg.break_mode == "close" else (max(o[t], c[t]) < lvl)

    def fvg_up(s, t):
        g = [l[i + 1] - h[i - 1] for i in range(max(s + 1, 1), t)]
        return max(g) if g else 0.0

    def fvg_dn(s, t):
        g = [l[i - 1] - h[i + 1] for i in range(max(s + 1, 1), t)]
        return max(g) if g else 0.0

    for t in range(n):
        # zone lifecycle uses information up to bar t
        for z in zones:
            if z.dead is None and z.created < t:
                if z.kind == "demand":
                    if c[t] < z.bottom: z.dead = t
                    elif l[t] <= z.top: z.touches.append(t)
                else:
                    if c[t] > z.top: z.dead = t
                    elif h[t] >= z.bottom: z.touches.append(t)

        for p in by_conf[t]:
            if p.kind == "H": sh = last_hp = p
            else: sl = last_lp = p

        up = sh is not None and brk_up(t, sh.price)
        dn = sl is not None and brk_dn(t, sl.price)
        if up and dn:                       # outside bar: trust the close direction
            up, dn = c[t] >= o[t], c[t] < o[t]

        if up:
            if st in (BULL, BULL_P, BEAR_P):   # continuation, confirmation, or failed bear reversal
                st = BULL; event[t] = "BOS_UP"
            else:                              # from BEAR or RANGE
                st = BULL_P; event[t] = "CHOCH_UP"
            org = last_lp if (last_lp is not None and last_lp.idx < t) else None
            s = org.idx if org else sh.idx + int(np.argmin(l[sh.idx:t + 1]))
            A, B = l[s], h[t]
            j = next((j for j in range(s, max(s - cfg.origin_lookback - 1, -1), -1) if c[j] < o[j]), s)
            g = fvg_up(s, t)
            bot, top = l[min(j, s):s + 1].min(), max(o[j], c[j])
            if g >= cfg.fvg_min * a[t] and top > bot:
                zones.append(Zone("demand", t, j, bot, top, g))
            ev_lvl[t] = sh.price
            sh, last_break = None, t
        elif dn:
            if st in (BEAR, BEAR_P): st = BEAR; event[t] = "BOS_DN"
            elif st == BULL_P: st = BEAR; event[t] = "BOS_DN"
            else: st = BEAR_P; event[t] = "CHOCH_DN"
            org = last_hp if (last_hp is not None and last_hp.idx < t) else None
            s = org.idx if org else sl.idx + int(np.argmax(h[sl.idx:t + 1]))
            j = next((j for j in range(s, max(s - cfg.origin_lookback - 1, -1), -1) if c[j] > o[j]), s)
            g = fvg_dn(s, t)
            bot, top = min(o[j], c[j]), h[min(j, s):s + 1].max()
            if g >= cfg.fvg_min * a[t] and top > bot:
                zones.append(Zone("supply", t, j, bot, top, g))
            A = B = np.nan
            ev_lvl[t] = sl.price
            sl, last_break = None, t
        else:
            if sh is not None and h[t] > sh.price: event[t] = "SWEEP_HIGH"; ev_lvl[t] = sh.price
            elif sl is not None and l[t] < sl.price: event[t] = "SWEEP_LOW"; ev_lvl[t] = sl.price

        if not np.isnan(B): B = max(B, h[t])
        # Consolidation (Market Structure §1): no break for N bars AND price trapped
        # between the latest confirmed swing low and swing high.
        boxed = (last_hp is not None and last_lp is not None and
                 last_lp.price <= c[t] <= last_hp.price)
        if range_bars and t - last_break > range_bars and boxed and st != RANGE:
            st, A, B = RANGE, np.nan, np.nan
        state[t], legA[t], legB[t] = st, A, B

    return Structure(piv, state, event, ev_lvl, legA, legB, zones, a)


# ----------------------------------------------------------------------------
# setup detection
# ----------------------------------------------------------------------------
def to_daily(df4):
    d = df4.resample("1D", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    return d


def mirror(df):
    m = pd.DataFrame(index=df.index)
    m["open"], m["high"], m["low"], m["close"] = -df["open"], -df["low"], -df["high"], -df["close"]
    return m


def _unbroken_highs(piv, c, upto, above):
    out = []
    for p in piv:
        if p.kind == "H" and p.confirmed <= upto and p.price > above:
            seg = c[p.idx + 1:upto + 1]
            if seg.size == 0 or seg.max() <= p.price:
                out.append(p.price)
    return out


def _detect_long(df4, cfg: PAMConfig, levels=()):
    o, h, l, c = (df4[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = len(c)
    E4 = structure(df4, cfg, cfg.swing_mult_ltf, cfg.range_bars_ltf)
    dD = to_daily(df4)
    ED = structure(dD, cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    cD = dD["close"].to_numpy(float)
    # last COMPLETED daily bar for every 4H bar
    day_idx = np.searchsorted(dD.index.values, df4.index.floor("D").values, side="left") - 1
    a = E4.atr

    fr_by_conf = defaultdict(list)
    for p in fractals(h, l, cfg.internal_k):
        fr_by_conf[p.confirmed].append(p)

    rows, ifh, prev_ifh, used = [], None, None, set()
    for t in range(1, n):
        for p in fr_by_conf[t]:
            if p.kind == "H": prev_ifh, ifh = ifh, p
        di = day_idx[t]
        if di < 1 or ifh is None or prev_ifh is None or ifh.idx in used:
            continue
        # Step 3 trigger: first 4H close above the pullback's last Lower High
        if not (ifh.price < prev_ifh.price and c[t] > ifh.price and c[t - 1] <= ifh.price):
            continue
        used.add(ifh.idx)
        reasons, comp = [], {}

        # Step 1 bias
        bias = ED.state[di]
        if bias != BULL: reasons.append(f"daily_bias={STATE_NAME[bias]}")

        # Step 2 location
        pl_i = ifh.idx + int(np.argmin(l[ifh.idx:t + 1])); PL = l[pl_i]
        A, B = ED.legA[di], ED.legB[di]
        r = (B - PL) / (B - A) if (np.isfinite(A) and np.isfinite(B) and B > A) else np.nan
        discount = bool(np.isfinite(r) and cfg.disc_lo <= r <= cfg.disc_hi)
        z4 = [z for z in E4.zones if z.kind == "demand" and z.created <= pl_i and z.alive(t) and PL <= z.top]
        zD = [z for z in ED.zones if z.kind == "demand" and z.alive(di) and PL <= z.top]
        zones = z4 + zD
        # fresh = first visit: no touch before this pullback began
        fresh = any(all(x >= ifh.idx for x in z.touches) for z in z4) or \
            any(all(x >= di for x in z.touches) for z in zD)
        lvl = [v for v in levels if PL <= v + cfg.level_tol * a[t] and c[t] > v]
        if not (zones or discount or lvl): reasons.append("no_location")

        # Step 6 levels
        E = c[t]; SL = PL - cfg.stop_buf * a[t]; risk = E - SL
        stop_pct = risk / abs(E) * 100
        if not (cfg.stop_min_pct <= stop_pct <= cfg.stop_max_pct):
            reasons.append(f"stop_pct={stop_pct:.2f}")
        tg = []
        if np.isfinite(B) and B > E: tg.append(B)
        tg += _unbroken_highs(ED.pivots, cD, di, E)
        tg += [z.bottom for z in E4.zones if z.kind == "supply" and z.alive(t) and z.bottom > E]
        tg += [z.bottom for z in ED.zones if z.kind == "supply" and z.alive(di) and z.bottom > E]
        tg += [v for v in levels if v > E]
        if tg:
            TP, tp_src = _tp_from(min(tg), E, cfg.tp_haircut * a[t]), "nearest_level"
        elif np.isfinite(A) and np.isfinite(B):
            TP, tp_src = PL + (B - A), "measured_move"
        else:
            TP, tp_src = np.nan, "none"
        R = (TP - E) / risk if risk > 0 and np.isfinite(TP) else np.nan
        if not (np.isfinite(R) and R >= cfg.min_rr): reasons.append(f"R={R:.2f}")

        # quality score 0..100 (grading only; gates decide the signal)
        loc = 0.0
        if zones: loc = 20 + (10 if fresh else 0)
        elif lvl: loc = 15
        elif discount: loc = 10
        if np.isfinite(r) and 0.618 <= r <= 0.786: loc += 5
        comp["location"] = min(loc, 30)
        comp["displacement"] = float(np.clip((c[t] - o[t]) / a[t], 0, 1.5) / 1.5 * 20)
        comp["sweep"] = 15.0 if any(E4.event[i] == "SWEEP_LOW" for i in range(ifh.idx, t + 1)) else 0.0
        comp["reward"] = float(min(R, 6) / 6 * 20) if np.isfinite(R) and R > 0 else 0.0
        if di >= 20:
            dc = np.abs(np.diff(cD[di - 20:di + 1])).sum()
            er = (cD[di] - cD[di - 20]) / dc if dc > 0 else 0
        else:
            er = 0
        comp["trend"] = float(max(er, 0) * 15)
        score = sum(comp.values())

        rows.append(dict(time=df4.index[t], bar=t, status="SIGNAL" if not reasons else "REJECTED",
                         entry=E, stop=SL, tp=TP, tp_source=tp_src, stop_pct=stop_pct, R=R,
                         score=round(score, 1), retrace=r, in_zone=bool(zones), fresh_zone=bool(fresh),
                         at_level=bool(lvl), discount=discount, sweep=comp["sweep"] > 0,
                         reasons=";".join(reasons), **{f"q_{k}": round(v, 1) for k, v in comp.items()}))
    return rows


def detect(df4: pd.DataFrame, cfg: PAMConfig | None = None, levels=()) -> pd.DataFrame:
    """All LONG and SHORT setups in a 4H series, signals and rejections."""
    cfg = cfg or PAMConfig()
    longs = _detect_long(df4, cfg, levels)
    for r in longs: r["side"] = "LONG"
    shorts = _detect_long(mirror(df4), cfg, [-v for v in levels])
    for r in shorts:
        r["side"] = "SHORT"
        for k in ("entry", "stop", "tp"): r[k] = -r[k]
    out = pd.DataFrame(longs + shorts)
    if out.empty: return out
    cols = ["time", "side", "status", "score", "entry", "stop", "tp", "stop_pct", "R", "tp_source", "reasons"]
    return out[cols + [c for c in out.columns if c not in cols]].sort_values(["bar", "side"]).reset_index(drop=True)


def tier(score: float) -> str:
    return "A" if score >= 70 else "B" if score >= 50 else "C"


def current_read(df4: pd.DataFrame, cfg: PAMConfig | None = None) -> dict:
    """Dashboard snapshot: Daily/4H state, last events, nearest live zones, Layer-3 vote."""
    cfg = cfg or PAMConfig()
    E4 = structure(df4, cfg, cfg.swing_mult_ltf, cfg.range_bars_ltf)
    dD = to_daily(df4)
    if (df4.index[-1] + pd.Timedelta(hours=4)).normalize() == df4.index[-1].normalize():
        dD = dD.iloc[:-1]                              # last Daily still forming: drop it
    # else the newest 4H bar is the 20:00 bar, so its Daily is complete: keep it
    ED = structure(dD, cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    price, t = float(df4["close"].iloc[-1]), len(df4) - 1
    live = lambda S, i: sorted([z for z in S.zones if z.alive(i)], key=lambda z: abs((z.top + z.bottom) / 2 - price))
    d_state = int(ED.state[-1])

    def last_event(S, index):
        """Most recent BOS/CHOCH (sweeps are not breaks) and the bar it happened on."""
        for i in range(len(S.event) - 1, -1, -1):
            if S.event[i] in ("BOS_UP", "BOS_DN", "CHOCH_UP", "CHOCH_DN"):
                return dict(event=S.event[i], time=index[i].isoformat())
        return None

    return dict(
        price=price,
        daily_state=STATE_NAME[d_state], h4_state=STATE_NAME[int(E4.state[-1])],
        layer3_vote=1 if d_state == BULL else -1 if d_state == BEAR else 0,
        last_daily_pivots=[(p.label, round(p.price, 2)) for p in ED.pivots[-4:]],
        nearest_zones=[dict(tf=tf, kind=z.kind, bottom=round(z.bottom, 2), top=round(z.top, 2), touches=len(z.touches))
                       for tf, S, i in (("4H", E4, t), ("1D", ED, len(dD) - 1)) for z in live(S, i)[:2]],
        daily_last_event=last_event(ED, dD.index), h4_last_event=last_event(E4, df4.index),
    )


# ----------------------------------------------------------------------------
# scenarios: what COULD happen next, for both sides (Movers "possibilities")
# ----------------------------------------------------------------------------
# Status ladder, per side (LONG shown; SHORT = mirror):
#   ACTIVE   a SIGNAL fired on one of the last 2 closed 4H bars
#   ARMED    Daily BULL, price is at an entry area (touched in the last 6 bars and still within
#            1.5 ATR_4H of it), the trigger belongs to the current pullback, and the trade
#            passes stop 2-5% and R >= 3 (or no trigger has formed yet)
#   NO_TRADE price is at the area, but the trade fails stop or R (see `reason`)
#   WAITING  Daily BULL, price is away from every entry area, waiting for a pullback
#   BLOCKED  Daily is not BULL; `flip_level` is the Daily close that would change that
# Every price below is computed from closed candles only.

SCEN_ORDER = {"ACTIVE": 0, "ARMED": 1, "WAITING": 2, "NO_TRADE": 3, "BLOCKED": 4}


def _daily_complete(df4):
    dD = to_daily(df4)
    if (df4.index[-1] + pd.Timedelta(hours=4)).normalize() == df4.index[-1].normalize():
        dD = dD.iloc[:-1]                      # last Daily still forming
    return dD


def _tp_from(level, E, haircut):
    """Exit in front of the level, but never on the wrong side of the entry."""
    tp = level - haircut
    return tp if tp > E else level


def _long_targets(E, A, B, ED, E4, di, t, cD, a_t, levels):
    tg = []
    if np.isfinite(B) and B > E: tg.append((B, "daily leg high"))
    tg += [(p, "daily swing high") for p in _unbroken_highs(ED.pivots, cD, di, E)]
    tg += [(z.bottom, "4H supply") for z in E4.zones if z.kind == "supply" and z.alive(t) and z.bottom > E]
    tg += [(z.bottom, "1D supply") for z in ED.zones if z.kind == "supply" and z.alive(di) and z.bottom > E]
    tg += [(v, "your level") for v in levels if v > E]
    return tg


def _scenario_long(df4, cfg, levels, setups_side):
    o, h, l, c = (df4[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    t = len(c) - 1
    E4 = structure(df4, cfg, cfg.swing_mult_ltf, cfg.range_bars_ltf)
    dD = _daily_complete(df4)
    ED = structure(dD, cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    cD, di, a = dD["close"].to_numpy(float), len(dD) - 1, E4.atr[t]
    price, bias = c[t], int(ED.state[di])
    A, B = ED.legA[di], ED.legB[di]
    out = dict(status="BLOCKED", daily_state=STATE_NAME[bias], price=price, area=None, trigger=None,
               entry=None, stop=None, tp=None, tp_source=None, stop_pct=None, R=None, viable=None,
               distance_pct=None, flip_level=None, note="", reason="")

    # ACTIVE: a real SIGNAL on one of the last 2 closed bars
    recent = [r for r in setups_side if r["status"] == "SIGNAL" and r["bar"] >= t - 1]
    if recent:
        r = recent[-1]
        out.update(status="ACTIVE", entry=r["entry"], stop=r["stop"], tp=r["tp"], tp_source=r["tp_source"],
                   stop_pct=r["stop_pct"], R=r["R"], viable=True, score=r["score"], note="signal fired")
        return out

    if bias != BULL:
        highs = [p for p in ED.pivots if p.kind == "H" and p.confirmed <= di
                 and (cD[p.idx + 1:di + 1].size == 0 or cD[p.idx + 1:di + 1].max() <= p.price)]
        flip = highs[-1].price if highs else None
        out["flip_level"] = flip
        if bias == BULL_P:
            out["note"] = "Daily turned up but is unconfirmed: needs a higher low, then a Daily close above the flip level"
        else:
            out["note"] = ("a Daily close above the flip level would start a bullish change of character"
                           if flip else "no Daily swing high to break yet")
        return out

    # entry areas below / around price
    areas = []
    for z in E4.zones:
        if z.kind == "demand" and z.alive(t) and z.bottom <= price:
            areas.append((z.bottom, z.top, "4H demand" + (" (fresh)" if not z.touches else "")))
    for z in ED.zones:
        if z.kind == "demand" and z.alive(di) and z.bottom <= price:
            areas.append((z.bottom, z.top, "1D demand" + (" (fresh)" if not z.touches else "")))
    if np.isfinite(A) and np.isfinite(B) and B > A:
        lo, hi = B - cfg.disc_hi * (B - A), B - cfg.disc_lo * (B - A)
        if lo <= price: areas.append((lo, hi, "discount 50–88.6%"))
    areas += [(v - cfg.level_tol * a, v + cfg.level_tol * a, "your level") for v in levels if v - cfg.level_tol * a <= price]
    if not areas:
        out.update(status="WAITING", note="trend agrees but there is no entry area below price")
        return out
    recent_low = l[max(0, t - 5):t + 1].min()
    near = cfg.area_near_atr * a

    def at_area(x):        # touched in the last 6 bars AND price still close to it
        return recent_low <= x[1] and x[0] - cfg.stop_buf * a <= price <= x[1] + near

    # prefer a zone / level price is at; else the highest area (the first one price meets)
    touching = [x for x in areas if x[2] != "discount 50–88.6%" and at_area(x)]
    lo, hi, src = max(touching or areas, key=lambda x: x[1])
    out["area"] = dict(lo=lo, hi=hi, source=src)

    if at_area((lo, hi, src)):
        # the trigger must belong to the CURRENT pullback: an internal high formed after
        # the last confirmed 4H swing high (where the pullback started), above price
        sw = [p for p in E4.pivots if p.kind == "H" and p.confirmed <= t]
        start = sw[-1].idx if sw else max(0, t - 30)
        fr = [p for p in fractals(h, l, cfg.internal_k)
              if p.kind == "H" and p.confirmed <= t and p.idx >= start and p.price > price]
        if not fr:
            out.update(status="ARMED", note="at the area; waiting for a 4H internal swing to form as the trigger")
            return out
        trig = fr[-1]
        E, SL = trig.price, l[trig.idx:t + 1].min() - cfg.stop_buf * a
        out.update(status="ARMED", trigger=E, note="4H close beyond the trigger = signal")
    else:
        E, SL = hi, lo - cfg.stop_buf * a
        out.update(status="WAITING", distance_pct=(price - hi) / abs(price) * 100,
                   note="needs a pullback into the area, then a 4H trigger (levels are estimates)")
    tg = _long_targets(E, A, B, ED, E4, di, t, cD, a, levels)
    if tg:
        p, s_ = min(tg, key=lambda x: x[0]); TP, TPs = _tp_from(p, E, cfg.tp_haircut * a), s_
    elif np.isfinite(A) and np.isfinite(B):
        TP, TPs = SL + cfg.stop_buf * a + (B - A), "measured move"
    else:
        TP, TPs = np.nan, None
    risk = E - SL
    R = (TP - E) / risk if risk > 0 and np.isfinite(TP) else np.nan
    sp = risk / abs(E) * 100
    why = []
    if not (cfg.stop_min_pct <= sp <= cfg.stop_max_pct):
        why.append(f"stop {sp:.1f}% (needs {cfg.stop_min_pct:g}–{cfg.stop_max_pct:g}%)")
    if not (np.isfinite(R) and R >= cfg.min_rr):
        why.append(f"reward {R:.1f}R (needs {cfg.min_rr:g}R)" if np.isfinite(R) else "no target")
    out.update(entry=E, stop=SL, tp=TP if np.isfinite(TP) else None, tp_source=TPs, stop_pct=sp,
               R=R if np.isfinite(R) else None, viable=not why, reason="; ".join(why))
    if out["status"] == "ARMED" and why:
        # at the area, but the trade breaks the risk rules: never show it as armed
        out.update(status="NO_TRADE", note="at the area, but the trade fails the risk rules")
    return out


def _flip_scenario(s):
    neg = lambda v: None if v is None else -v
    s = dict(s)
    for k in ("price", "trigger", "entry", "stop", "tp", "flip_level"):
        s[k] = neg(s.get(k))
    if s.get("area"):
        a = s["area"]; s["area"] = dict(lo=-a["hi"], hi=-a["lo"], source=a["source"].replace("demand", "supply"))
    s["daily_state"] = {"BULL": "BEAR", "BEAR": "BULL", "BULL_PENDING": "BEAR_PENDING",
                        "BEAR_PENDING": "BULL_PENDING"}.get(s["daily_state"], s["daily_state"])
    s["note"] = (s.get("note") or "").replace("bullish", "bearish").replace("close above the flip", "close below the flip") \
        .replace("higher low", "lower high").replace("swing high", "swing low").replace("turned up", "turned down") \
        .replace("below price", "above price").replace("above trigger", "below trigger") \
        .replace("pullback", "rally").replace("internal high above", "internal low below")
    return s


def scenarios(df4: pd.DataFrame, cfg: PAMConfig | None = None, levels=(), setups: pd.DataFrame | None = None) -> dict:
    """Bull and bear possibilities at the last closed 4H bar.
    Pass `setups` (output of detect) to avoid computing it twice."""
    cfg = cfg or PAMConfig()
    if setups is None: setups = detect(df4, cfg, levels)
    rows = setups.to_dict("records") if len(setups) else []
    bull = _scenario_long(df4, cfg, list(levels), [r for r in rows if r["side"] == "LONG"])
    bear_rows = []
    for r in rows:
        if r["side"] == "SHORT":
            r = dict(r); r.update(entry=-r["entry"], stop=-r["stop"], tp=-r["tp"]); bear_rows.append(r)
    bear = _flip_scenario(_scenario_long(mirror(df4), cfg, [-v for v in levels], bear_rows))
    best = min((("bull", bull), ("bear", bear)), key=lambda x: (SCEN_ORDER[x[1]["status"]], not x[1].get("viable")))
    return dict(bull=bull, bear=bear, lead=best[0] if best[1]["status"] not in ("BLOCKED", "NO_TRADE") else None)


def chart_data(df4: pd.DataFrame, cfg: PAMConfig | None = None, levels=(), bars: int = 120,
               sr: list | None = None) -> dict:
    """Everything a chart needs, already in price space and clipped to the last `bars` candles.
    `sr` = output of sr_levels(); computed here when not given."""
    cfg = cfg or PAMConfig()
    E4 = structure(df4, cfg, cfg.swing_mult_ltf, cfg.range_bars_ltf)
    dD = _daily_complete(df4)
    ED = structure(dD, cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    n = len(df4); w0 = max(0, n - bars); ts = lambda i: int(df4.index[i].timestamp() * 1000)
    tD = lambda i: int(dD.index[i].timestamp() * 1000)
    t0 = ts(w0)
    candles = [[ts(i), *map(float, df4.iloc[i][["open", "high", "low", "close"]])] for i in range(w0, n)]
    piv4 = [dict(t=ts(p.idx), price=p.price, label=p.label, tf="4H") for p in E4.pivots if p.idx >= w0]
    pivD = [dict(t=tD(p.idx), price=p.price, label=p.label, tf="1D") for p in ED.pivots if tD(p.idx) >= t0]
    ev = [dict(t=ts(i), type=E4.event[i], level=float(E4.event_level[i]), tf="4H")
          for i in range(w0, n) if E4.event[i] in ("BOS_UP", "BOS_DN", "CHOCH_UP", "CHOCH_DN")]
    ev += [dict(t=tD(i), type=ED.event[i], level=float(ED.event_level[i]), tf="1D")
           for i in range(len(dD)) if tD(i) >= t0 and ED.event[i] in ("BOS_UP", "BOS_DN", "CHOCH_UP", "CHOCH_DN")]
    zones = [dict(tf="4H", kind=z.kind, lo=z.bottom, hi=z.top, t=ts(max(z.origin, w0)), touches=len(z.touches))
             for z in E4.zones if z.alive(n - 1)]
    zones += [dict(tf="1D", kind=z.kind, lo=z.bottom, hi=z.top, t=max(tD(z.origin), t0), touches=len(z.touches))
              for z in ED.zones if z.alive(len(dD) - 1)]
    # keep it readable: per timeframe and kind, the 2 live zones nearest to price,
    # and only zones within the visible price range +-10%
    px = float(df4["close"].iloc[-1])
    lo_v, hi_v = min(c[3] for c in candles) * 0.9, max(c[2] for c in candles) * 1.1
    kept = []
    for tf in ("4H", "1D"):
        for kind in ("demand", "supply"):
            zs = [z for z in zones if z["tf"] == tf and z["kind"] == kind and z["hi"] >= lo_v and z["lo"] <= hi_v]
            kept += sorted(zs, key=lambda z: abs((z["lo"] + z["hi"]) / 2 - px))[:2]
    zones = kept
    setups = detect(df4, cfg, levels)
    return dict(candles=candles, pivots=piv4 + pivD, events=ev, zones=zones, levels=list(levels),
                daily_state=STATE_NAME[int(ED.state[-1])], h4_state=STATE_NAME[int(E4.state[-1])],
                scenarios=scenarios(df4, cfg, levels, setups),
                sr_levels=sr if sr is not None else sr_levels(df4, cfg))


# ----------------------------------------------------------------------------
# automatic support / resistance levels
# ----------------------------------------------------------------------------
# A level is a cluster of swing points (Daily and 4H) at about the same price.
# Every swing in the cluster is one "touch". The level is scored 0..100 from how
# often, how hard and how recently price reacted there, and whether it has
# switched role (support <-> resistance). Daily closes through the level count as
# breaks: one break = flipped role, two or more breaks after the last touch =
# level is spent and dropped.
#
# Point-in-time: sr_levels(df) uses only the candles in df. For a backtest,
# compute it from the data available at each bar, never from the full history.

@dataclass
class SRConfig:
    cluster_tol: float = 0.35     # level width (KDE bandwidth), x ATR_D
    window_pct: float = 20.0      # only levels within +-20% of price
    per_side: int = 3             # strongest N above and N below
    min_score: float = 30.0       # weaker levels are not returned
    strong_score: float = 60.0    # >= this: used by PAM for location and targets
    recency_days: float = 60.0    # recency decay constant
    w_1d: float = 2.0             # weight of a Daily swing
    w_4h: float = 1.0             # weight of a 4H swing
    max_reaction: float = 3.0     # reaction cap, x current ATR_D
    touch_cap: float = 10.0       # weighted touches for the full 35 points
    noise: float = 0.1            # Daily closes within +-0.1 ATR_D are not a cross


def _touches(S, frame, tf, w, cap, atr_ref):
    h, l = frame["high"].to_numpy(float), frame["low"].to_numpy(float)
    out, piv = [], S.pivots
    for k, p in enumerate(piv):
        if k + 1 < len(piv):
            react = abs(p.price - piv[k + 1].price)
        else:                                            # last swing: move away so far
            seg = l[p.idx + 1:] if p.kind == "H" else h[p.idx + 1:]
            react = abs(p.price - (seg.min() if p.kind == "H" else seg.max())) if seg.size else 0.0
        out.append(dict(price=p.price, kind=p.kind, tf=tf, w=w, time=frame.index[p.idx],
                        react=min(react / atr_ref, cap)))
    return out


def sr_levels(df4: pd.DataFrame, cfg: PAMConfig | None = None, sr: SRConfig | None = None) -> list:
    """Strongest support and resistance levels around the last closed 4H price."""
    cfg, sr = cfg or PAMConfig(), sr or SRConfig()
    dD = _daily_complete(df4)
    if len(dD) < 20:
        return []
    ED = structure(dD, cfg, cfg.swing_mult_htf, cfg.range_bars_htf)
    E4 = structure(df4, cfg, cfg.swing_mult_ltf, cfg.range_bars_ltf)
    price, atrD = float(df4["close"].iloc[-1]), float(ED.atr[-1])
    now = df4.index[-1] + pd.Timedelta(hours=4)
    cD, tD = dD["close"].to_numpy(float), dD.index

    tch = _touches(ED, dD, "1D", sr.w_1d, sr.max_reaction, atrD) + \
        _touches(E4, df4, "4H", sr.w_4h, sr.max_reaction, atrD)
    if not tch:
        return []
    # kernel density of swing prices; each local peak is a candidate level
    bw = sr.cluster_tol * atrD
    P = np.array([x["price"] for x in tch]); Wt = np.array([x["w"] for x in tch])
    step = bw / 5                                        # grid anchored at 0 -> mirror-symmetric
    grid = np.arange(np.floor((P.min() - bw) / step), np.ceil((P.max() + bw) / step) + 1) * step
    dens = (Wt[None, :] * np.exp(-0.5 * ((grid[:, None] - P[None, :]) / bw) ** 2)).sum(1)
    peaks = [i for i in range(1, len(grid) - 1) if dens[i] >= dens[i - 1] and dens[i] > dens[i + 1]]
    peaks.sort(key=lambda i: -dens[i])
    taken, clusters = np.zeros(len(tch), bool), []
    for i in peaks:                                     # strongest peak first, members +-1 bandwidth
        m = (~taken) & (np.abs(P - grid[i]) <= bw)
        if not m.any():
            continue
        taken |= m
        items = [tch[k] for k in np.flatnonzero(m)]
        W = sum(x["w"] for x in items)
        clusters.append(dict(mean=sum(x["w"] * x["price"] for x in items) / W, items=items))

    levels = []
    for cl in clusters:
        lv, it = cl["mean"], sorted(cl["items"], key=lambda i: i["time"])
        if abs(lv - price) / abs(price) * 100 > sr.window_pct:
            continue
        W = sum(i["w"] for i in it)
        react = sum(i["w"] * i["react"] for i in it) / W
        first, last = it[0]["time"], it[-1]["time"]
        age = max((now - last).total_seconds() / 86400, 0.0)
        flips = sum(1 for a, b in zip(it, it[1:]) if a["kind"] != b["kind"])
        # Daily closes crossing the level (noise band ignored), from the first touch on
        side, cross_all, cross_after = 0, 0, 0
        for d, cv in zip(tD, cD):
            if d < first.normalize():
                continue
            diff = cv - lv
            if abs(diff) <= sr.noise * atrD:
                continue
            s = 1 if diff > 0 else -1
            if side and s != side:
                cross_all += 1
                if d > last: cross_after += 1
            side = s
        if cross_after >= 2:
            continue                                     # spent
        comp = dict(touches=min(W, sr.touch_cap) / sr.touch_cap * 35,
                    reaction=float(min(react, sr.max_reaction) / sr.max_reaction * 25),
                    recency=20 * float(np.exp(-age / sr.recency_days)),
                    flip=10.0 if flips else 0.0,
                    clean=max(0.0, 10 - 5 * max(0, cross_all - flips)))
        score = round(min(sum(comp.values()), 100.0), 1)
        if score < sr.min_score:
            continue
        levels.append(dict(price=lv, role="support" if lv < price else "resistance", score=score,
                           strong=score >= sr.strong_score,
                           status="flipped" if cross_after == 1 else "intact",
                           touches=len(it), touches_1d=sum(i["tf"] == "1D" for i in it),
                           touches_4h=sum(i["tf"] == "4H" for i in it),
                           last_touch=last.isoformat(), reaction_atr=round(react, 2), flips=flips,
                           crosses=cross_all, distance_pct=round((lv - price) / abs(price) * 100, 2),
                           low=min(i["price"] for i in it), high=max(i["price"] for i in it),
                           parts={k: round(v, 1) for k, v in comp.items()}))
    pick = lambda role: sorted(sorted((x for x in levels if x["role"] == role),
                                      key=lambda x: -x["score"])[:sr.per_side], key=lambda x: -x["price"])
    return pick("resistance") + pick("support")


def strong_level_prices(levels: list) -> list:
    """Prices of the strong levels: pass these with your manual levels into detect/scenarios."""
    return [x["price"] for x in levels if x.get("strong")]
