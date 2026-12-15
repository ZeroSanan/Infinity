# Price Action Model (PAM)

**Purpose:** turn `Market Structure.md` and the chart steps of `Trading Playbook.md` (Steps 1, 2, 3, 6) into formulas, so the system can find buy and sell setups with no human judgement on the chart.
**Code:** `core/price_action.py` (reference implementation; pure functions, no I/O).
**Input:** 4H OHLC candles. The Daily series is built from them.
**Output:** each candidate setup as `SIGNAL` or `REJECTED`, with entry, stop, TP, R, a 0–100 quality score and the exact rules that failed.

PAM replaces the discretionary chart reading only. Playbook Step 4 (heatmap, long/short, Layer 1) and Step 7 (risk gate) stay as they are and run on top of a PAM signal.

---

## 0. Notation

| Symbol | Meaning |
|---|---|
| `t` | bar index (4H unless marked `D` for Daily) |
| `O_t, H_t, L_t, C_t` | open, high, low, close |
| `ATR_t` | Wilder ATR(14) on that timeframe |
| `ε` | equality tolerance = `0.10 × ATR` |

All thresholds are in **ATR units or %**, so one parameter set works across BTC, ETH, SOL, ZEC, XAUT.

**Short rules = long rules on the mirrored series** (`O,H,L,C → −O,−L,−H,−C`). LONG and SHORT can never drift apart; this is tested.

---

## 1. Swing points (Swing structure)

ATR zigzag, threshold `m` (default `m = 2.0` on both Daily and 4H):

```
A running high Ĥ becomes a SWING HIGH at the first bar t where
        Ĥ − L_t ≥ m × ATR_t
A running low L̂ becomes a SWING LOW at the first bar t where
        H_t − L̂ ≥ m × ATR_t
Swing highs and lows strictly alternate.
```

Each swing carries two indices: `idx` (the bar of the extreme) and `confirmed` (the bar that proved it). **A swing is usable only from `confirmed` onward.** This is what makes the model non-repainting.

**Labels** (each swing vs the previous swing of the same kind, difference `Δ`):

```
|Δ| ≤ ε → EQH / EQL   (equal highs/lows = resting liquidity)
Δ > 0  → HH / HL
Δ < 0  → LH / LL
```

## 2. Internal structure (4H)

Fractal pivots with half-width `k = 2`:

```
internal high at i ⟺ H_i > max(H_{i−k..i−1})  and  H_i ≥ max(H_{i+1..i+k})   (known at i+k)
internal low  at i ⟺ L_i < min(L_{i−k..i−1})  and  L_i ≤ min(L_{i+1..i+k})
```

Internal pivots are **never** used for bias (Market Structure §4). They are used only for the entry trigger.

## 3. Breaks, sweeps and trend state

Let `SH` be the latest confirmed swing high not yet broken, `SL` the same for lows.

```
Break up      ⟺ C_t > SH                 (mode "close", default)
                 min(O_t, C_t) > SH      (mode "full_body", stricter)
Sweep high    ⟺ H_t > SH  and no break up   (wick only = liquidity grab, not BOS)
```

Mirror for breaks down and low sweeps. A broken level is consumed; the next break needs a newly confirmed swing.

**State machine** (state ∈ BULL, BULL_PENDING, RANGE, BEAR_PENDING, BEAR):

| Current state | Break up | Break down |
|---|---|---|
| BULL | BOS_UP → BULL | CHOCH_DN → BEAR_PENDING |
| BULL_PENDING | BOS_UP → **BULL** (HL held, new HH = confirmed) | failed reversal → BEAR |
| RANGE | CHOCH_UP → BULL_PENDING | CHOCH_DN → BEAR_PENDING |
| BEAR_PENDING | failed reversal → BULL | BOS_DN → **BEAR** |
| BEAR | CHOCH_UP → BULL_PENDING | BOS_DN → BEAR |

The PENDING step encodes the validation rule: a CHoCH is not a trend until a higher low holds and a new higher high closes. A trend persists until an opposite break; a pullback inside the impulse is a correction, not a range. An optional range timeout exists (`range_bars`, off by default).

**Bias** = Daily state. Only **BULL** allows longs and only **BEAR** allows shorts (Playbook Step 1: range or unconfirmed CHoCH → no trade).

## 4. Impulse leg and retracement

On each up break: `A` = the swing low the move started from, `B` = running highest high since. The leg resets on a down break.

```
retracement  r_t = (B − P) / (B − A)        P = pullback low
discount     ⟺ 0.50 ≤ r ≤ 0.886
golden band  ⟺ 0.618 ≤ r ≤ 0.786            (score bonus)
```

`r < 1` is the formal definition of a correction (it stays inside the impulse).

## 5. Supply and demand zones

Created only on a break of structure (Market Structure §5). For a demand zone at an up break at bar `t` from origin swing low `s`:

```
origin candle j = last bearish candle (C < O) in [s − 3, s]   (else j = s)
zone            = [ min(L_j..L_s) , max(O_j, C_j) ]
imbalance       = max over i in (s, t) of ( L_{i+1} − H_{i−1} )
valid           ⟺ imbalance ≥ 0.10 × ATR_t        (no imbalance → no zone)
```

Lifecycle: **touch** when `L ≤ top`; **dead** when `C < bottom` (a body close through it). **Fresh** = no touch before the current pullback. Supply zones mirror this.

---

## 6. Setup rules (LONG; SHORT = mirror)

Evaluated on 4H bar `t`, using Daily data up to the **last closed Daily candle** only.

| Gate | Playbook step | Formula |
|---|---|---|
| **G1 Bias** | 1 | Daily state = BULL |
| **G2 Trigger** | 3 | Last internal high `I` is a lower high (`I < previous internal high`) and `C_{t−1} ≤ I < C_t`: the first close above the pullback's last LH. Each LH is evaluated once. |
| **G3 Location** | 2 | Pullback low `P = min(L)` since `I` satisfies **any** of: inside a live demand zone (4H or Daily), Daily discount `0.50 ≤ r ≤ 0.886`, or within `0.5 × ATR` of a saved S/R level with `C_t` above it |
| **G4 Stop** | 6 | `SL = P − 0.5 × ATR_4H`; `stop% = (E − SL)/E` must be **2–5%** |
| **G5 Reward** | 6 | `R = (TP − E)/(E − SL) ≥ 3` |

**Entry** `E = C_t` (the trigger close; a limit on the retest is fine in practice).

**Take profit**: the **nearest** opposing level above `E` among: the Daily leg high `B`, unbroken Daily swing highs, live supply zones (4H and Daily, bottom edge), and your saved S/R levels; then `TP = level − 0.1 × ATR_4H` if that is still above `E`, else `TP = level` (R ≈ 0, so the setup fails G5: an opposing level sits right in front of it). If none exists (price discovery), use the measured move `TP = P + (B − A)`.

Because the **nearest** level sets TP, "an opposing level before 3R → skip" is enforced automatically.

A setup is a **SIGNAL** only if G1–G5 all pass. Otherwise it is logged as REJECTED with the failing gates, e.g. `daily_bias=BULL_PENDING;stop_pct=6.10`.

## 7. Quality score (0–100, grading only)

Gates decide whether a signal exists; the score ranks signals.

| Component | Max | Formula |
|---|---|---|
| Location | 30 | zone 20 (+10 if fresh) · else S/R level 15 · else discount 10; +5 in golden band; cap 30 |
| Displacement | 20 | `clip((C_t − O_t)/ATR, 0, 1.5) / 1.5 × 20`: a strong trigger candle |
| Sweep | 15 | 15 if a 4H swing low was swept (wick only) during the pullback |
| Reward | 20 | `min(R, 6)/6 × 20` |
| Trend | 15 | Daily efficiency ratio over 20 days, `ER = (C_d − C_{d−20}) / Σ|ΔC|`, `max(ER,0) × 15` |

Grade: **A ≥ 70 · B 50–69 · C < 50.** The grade does **not** change risk; risk stays set by Playbook Step 5.

---

## 8. Parameters

| Key | Default | Meaning |
|---|---|---|
| `swing_mult_htf` / `_ltf` | 2.0 / 2.0 | swing size, × ATR |
| `internal_k` | 2 | fractal half-width |
| `eq_tol` | 0.10 | equal highs/lows, × ATR |
| `break_mode` | close | `close` or `full_body` |
| `fvg_min` | 0.10 | min imbalance, × ATR |
| `disc_lo` / `disc_hi` | 0.50 / 0.886 | discount band |
| `level_tol` | 0.5 | S/R touch, × ATR_4H |
| `stop_buf` | 0.5 | stop buffer, × ATR_4H |
| `stop_min_pct` / `stop_max_pct` | 2 / 5 | from Risk Management §3 |
| `min_rr` | 3.0 | from Risk Management §4 |
| `tp_haircut` | 0.1 | exit before the level, × ATR_4H; never crosses the entry |
| `area_near_atr` | 1.5 | scenarios: price counts as *at* an area up to this × ATR_4H beyond its far edge |
| `range_bars_htf` / `_ltf` | off | optional range timeout |

The levels from Risk Management (2–5% stop, 3R) are taken as given. The structural ones (`swing_mult`, discount band, `fvg_min`) are starting values and need a real-data backtest before they are trusted.

---

## 9. Where it plugs into Infinity

1. **Layer 3 vote:** replace the 10-candle higher-lows counter (Whitepaper §4.4.2) with `current_read()["layer3_vote"]`: +1 Daily BULL, −1 Daily BEAR, 0 otherwise.
2. **Tier criterion 7, "PAM setup":** confirms LONG/SHORT when a PAM SIGNAL fired in that direction within the last 2 bars.
3. **Telegram:** on a new SIGNAL, send side, entry, stop, TP, R, grade and failed thesis checks. Then run Playbook Step 4 and Step 7 by hand as today.
4. **Level Alerts:** pass the saved levels into `detect(df, levels=[...])`, so your own S/R counts for location and targets.
5. **Data:** `GET /api/v3/klines?interval=4h&limit=1000` per coin (≈ 166 days); keep a longer cache in SQLite for backtests. **Drop the last, still-forming candle before calling `detect()`**: the no-repaint guarantee holds only for closed candles.

## 10. Validation status

Done (on simulated 4H data; this workspace cannot reach Binance):

- **No repaint:** results on truncated data match the full run bar for bar (3 cut points). PASS.
- **Symmetry:** shorts on the series = longs on the mirrored series. PASS.
- **Runtime:** ~0.1 s for 6,570 4H bars (3 years).
- **Frequency:** about 1 signal per coin per year on simulated data. The 2–5% stop and 3R-to-nearest-level rules are the main filters. Expect few signals; that is your playbook's strictness, not a bug.

Not done: **any evidence of edge.** Simulated prices have no structure to exploit, so their win rate means nothing. Next step: run `detect()` on 2–3 years of real 4H data for all five coins and record R per signal by grade, as in Roadmap P2 "signal outcome tracking". Only then adjust `swing_mult`, the discount band and `fvg_min`, on one coin and checked on the others.

## 11. Scenarios (what could happen next)

`scenarios()` answers "what could happen next?" for both sides at the last closed
4H bar. LONG is shown; SHORT is the same logic on the mirrored series.

| Status | Rule |
|---|---|
| **ACTIVE** | a SIGNAL fired on one of the last 2 closed 4H bars |
| **ARMED** | Daily BULL; price is **at** an entry area: lowest low of the last 6 bars ≤ area top, and area bottom − 0.5 × ATR ≤ close ≤ area top + 1.5 × ATR; the trade passes stop 2–5 % and R ≥ 3 (or no trigger has formed yet) |
| **NO_TRADE** | price is at the area, but the projected trade fails stop or R; `reason` says which, e.g. `stop 130.7% (needs 2–5%)` |
| **WAITING** | Daily BULL, price is away from every entry area; entry and stop are estimates; `distance_pct = (price − area top) / price`; `viable` and `reason` are still computed |
| **BLOCKED** | Daily is not BULL. `flip_level` = latest Daily swing high not yet broken by a close: a Daily close above it is the bullish CHoCH (or the confirmation when the Daily is BULL_PENDING) |

**Entry areas** (at or below price): live 4H and 1D demand zones, the Daily
discount band `[B − 0.886(B − A), B − 0.5(B − A)]`, and saved levels ± 0.5 × ATR.
A zone or level that price is at (the ARMED test above) wins; otherwise the highest area (the first
one price will meet).

**Projected trade**

- ARMED: trigger `T` = the latest 4H internal high **formed during the current
  pullback** (after the last confirmed 4H swing high) and above price. An older
  internal high is never used. Entry = `T`, stop = lowest low since that high −
  0.5 × ATR. This is exactly what `detect()` will use if the next close crosses
  `T`. With no such high yet, the side is ARMED with no trigger.
- WAITING (estimate): entry = area top, stop = area bottom − 0.5 × ATR.
- Target: nearest of Daily leg high, unbroken Daily swing highs, live supply
  zones and saved levels above entry. Haircut: `TP = level − 0.1 × ATR` if that
  is still beyond entry, else `TP = level` (R ≈ 0, so the trade fails, because an
  opposing level sits right in front of it). Same rule in `detect()`. With no
  level, the measured move.
- `viable` ⟺ stop 2–5 % and R ≥ 3 (the same gates as a SIGNAL). `reason` lists
  the failed gates (`stop 6.1% (needs 2–5%)`, `reward 1.2R (needs 3R)`, `no
  target`), or is empty. An ARMED side with a trigger that is not viable becomes
  **NO_TRADE**: ARMED with a trigger always means a valid trade.

`lead` = the side with the most advanced status (ACTIVE > ARMED > WAITING),
viable first; never a NO_TRADE or BLOCKED side, so none if neither side qualifies.

`chart_data()` adds what a chart needs: the last N candles, 4H and 1D swings in
the window, BOS / CHoCH events with the broken level, and live zones limited to
the 2 nearest to price per timeframe and kind.

Tests: bear on a series = bull on the mirrored series (prices negated); ACTIVE ⟺ a
real SIGNAL on the last 2 bars; BLOCKED ⟹ Daily not in that direction; stops and
targets on the correct side; viable ⟹ the gates pass; ARMED with a trigger ⟹
viable. Regression (wick spike into an old supply zone, the MIRA/USDT case): after
a +60 % wick, targets stay on the correct side of entry, no side is ARMED with a
failing trade, NO_TRADE always has a `reason`, and `detect()` never puts a target
behind its entry.

## 12. Automatic support and resistance

`sr_levels(df4)` finds the strongest support and resistance levels around the
last closed 4H price. It uses only the candles it is given, so for a backtest it
must be computed from the data available at each bar.

**1. Touches.** Every Daily swing (weight 2) and 4H swing (weight 1) from the
zigzag in §1 is a touch at its price. Its **reaction** is the distance to the next
opposite swing (for the latest swing: the move away so far), in current Daily ATR,
capped at 3.

**2. Levels = density peaks.** With bandwidth `b = 0.35 × ATR_D`:

```
density(x) = Σ wᵢ · exp(−½ ((x − pᵢ) / b)²)
```

on a price grid of step `b/5`. Local maxima are taken strongest first; each takes
the not-yet-used touches within ±`b`. Level price = weighted mean of its touches;
`low` and `high` = the touch range.

**3. Breaks.** From the first touch on, count Daily closes that cross the level
(closes within ±0.1 × ATR_D are ignored). One cross after the last touch =
`flipped` (support became resistance or vice versa). Two or more = the level is
spent and dropped.

**4. Score (0–100).**

| Part | Max | Formula |
|---|---|---|
| Touches | 35 | `min(Σw, 10) / 10 × 35` |
| Reaction | 25 | `min(mean reaction, 3) / 3 × 25` (weighted mean, ATR_D units) |
| Recency | 20 | `20 × exp(−days since last touch / 60)` |
| Role flip | 10 | 10 if the touches include both swing highs and swing lows |
| Clean | 10 | `10 − 5 × max(0, crosses − flips)`, floor 0 |

**5. Selection.** Levels within ±20 % of price and with score ≥ 30. The role is
support if below price, resistance if above. Keep the 3 highest-scoring on each
side. **Strong** = score ≥ 60: only strong levels are used by PAM for location and
targets. Weaker ones are shown on charts only.

**Tests:** a series bouncing between 100 and 120 must produce strong levels at
both. Roles and scores mirror exactly on the inverted series. Bounds, counts and
window are respected.

---

> PAM is decision support. It does not place trades, and nothing in it is financial advice.
