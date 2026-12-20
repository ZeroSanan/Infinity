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

Created only on a break of structure (Market Structure §5). Since the 2026-12 upgrade the rules follow the *Supply and Demand Zones* and *Market Efficiency and Imbalance* slides: the imbalance must sit **at the impulse that left the origin**, the impulse candle must show **displacement**, and a zone is good for its **first visit only**. For a demand zone at an up break at bar `t` from origin swing low `s`:

```
impulse candle k = first k in (s, t] with
                   C_k > O_k  and  C_k − O_k ≥ disp_min × ATR_k          (displacement, default 0.8)
                   and  L_{k+1} − H_{k−1} ≥ fvg_min × ATR_k               (open gap around k, default 0.10)
origin candle j  = last bearish candle (C < O) before k, at most 3 bars before min(s, k−1)
zone             = [ L_j , max(O_j, C_j) ]          one candle: wick (far edge) .. body top (near edge)
                   (zone_mode="base", the 2026-12-18 rule: [ min(L_j .. L_{k−1}) , max(O_j, C_j) ])
imbalance        = [ H_{k−1} , L_{k+1} ]                                   (stored as gap_lo / gap_hi)
no such k        → no zone
```

The gap of the break candle itself (`k = t`) is only known after the next candle closes, so that zone is created one bar later. The old rule (largest gap anywhere in the impulse, no displacement check) is still available as `imbalance_mode="impulse"`, `disp_min=0`.

**One candle, 4H** (2026-12-19). The zone is the origin candle alone — for demand its low to its body top, for supply its body bottom to its high — not the whole base before the impulse, so zones are tighter (median width 1.90 % → 1.28 % on the simulated data) and stops beyond them closer. **Daily zones are context only** (`htf_zone_location = False`): they are drawn and still serve as targets, but are no longer an entry location (G3) or a scenario entry area.

Lifecycle: **touch** (= mitigation) when `L ≤ top`; **dead** when `C < bottom` (a body close through it). **Fresh** = no touch before the current pullback started. With `require_fresh` (default on) a zone that was already touched is **not a location** for G3 or for the scenario entry areas: its orders are used up (Common Mistakes, trap 5). Supply zones mirror all of this.

---

## 6. Setup rules (LONG; SHORT = mirror)

Evaluated on 4H bar `t`, using Daily data up to the **last closed Daily candle** only.

| Gate | Playbook step | Formula |
|---|---|---|
| **G1 Bias** | 1 | Daily state = BULL |
| **G2 Trigger** | 3 | Last internal high `I` is a lower high (`I < previous internal high`) and `C_{t−1} ≤ I < C_t`: the first close above the pullback's last LH. Each LH is evaluated once. |
| **G3 Location** | 2 | Pullback low `P = min(L)` since `I` satisfies **any** of: inside a live, **fresh** demand zone (4H or Daily), Daily discount `0.50 ≤ r ≤ 0.886`, or within `0.5 × ATR` of a saved S/R level with `C_t` above it |
| **G4 Stop** | 6 | `SL = P − 0.5 × ATR_4H`; a stop tighter than 2 % is widened to 2 % (`stop_widened`); `stop% = (E − SL)/E` must then be **≤ 5%** |
| **G5 Reward** | 6 | `R = (TP − E)/(E − SL) ≥ 3` |

**Entry** `E = C_t` (the trigger close; a limit on the retest is fine in practice).

**Take profit**: the **nearest** opposing level above `E` among: the Daily leg high `B`, unbroken Daily swing highs, live supply zones (4H and Daily, bottom edge), your saved S/R levels, and **unbroken equal highs** (EQH, 4H and Daily — resting buy-side liquidity, at the higher of the two highs); then `TP = level − 0.1 × ATR_4H` if that is still above `E`, else `TP = level` (R ≈ 0, so the setup fails G5: an opposing level sits right in front of it). If none exists (price discovery), use the measured move `TP = P + (B − A)`.

Because the **nearest** level sets TP, "an opposing level before 3R → skip" is enforced automatically.

A setup is a **SIGNAL** only if G1–G5 all pass. Otherwise it is logged as REJECTED with the failing gates, e.g. `daily_bias=BULL_PENDING;stop_pct=6.10`. Rows carry `setup="pullback"` and `order="market"`.

### 6.1 Sweep-reversal setup (`setup="sweep"`)

From the *Liquidity and Sweeps* slides: a stop hunt below a swing low, then institutions displace price up. LONG shown; SHORT = mirror.

| Step | Rule |
|---|---|
| **S1 Sweep** | 4H bar `s` wicks below the last unbroken 4H swing low and closes back above it (the `SWEEP_LOW` event of §3) |
| **S2 Displacement** | within `sweep_window` (6) bars, without a lower low: a bullish candle `k > s` with body ≥ `disp_min × ATR` and an open gap `L_{k+1} − H_{k−1} ≥ fvg_min × ATR` |
| **S3 Break** | a close above the last 4H internal high formed before the sweep |
| Signal bar | the first closed bar `t` where S1–S3 have all happened; one per sweep |
| Entry | **limit** at the gap's near edge `L_{k+1}`; if `C_t` is already below it, `C_t` (market) |
| Stop | lowest low `s..t` − 0.5 × ATR_4H |
| Gates | G1 bias, G4 stop 2–5 %, G5 R ≥ 3 with the same targets. The sweep is the location (G3) |

A sweep row is dropped when a pullback row exists on the same bar and side, so there is one row per bar and side. Score: location 15 (+10 fresh zone, +5 discount, cap 30), displacement from candle `k`, sweep 15, reward and trend as below.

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
| `imbalance_mode` | origin | `origin` (gap at the impulse after the origin, §5) or `impulse` (old: largest gap anywhere) |
| `disp_min` | 0.8 | impulse candle body, × ATR; 0 = off |
| `require_fresh` | on | a touched (mitigated) zone is not a location |
| `sweep_setups` / `sweep_window` | on / 6 | sweep-reversal setups (§6.1) |
| `liquidity_targets` | on | unbroken equal highs / lows are targets |
| `ltf_swing_mult` | 2.0 | 15m swing size, × ATR_15m (§13) |
| `ltf_stop_buf` | 0.5 | 15m stop buffer, × ATR_15m |
| `ltf_tap_hours` | 24 | how far back the 15m tap of the area may be |
| `zone_mode` | candle | `candle` (origin candle only, §5) or `base` (origin through the candle before the impulse) |
| `htf_zone_location` | off | 1D zones as an entry location (off = context and targets only) |
| `stop_floor` | on | widen a stop tighter than `stop_min_pct` to it (4H setups, scenarios, 15m) |
| `scenario_discount_area` | off | the Daily 50–88.6 % band as a scenario entry area (§11) |
| `zone_trades` | on | zone-to-zone trades (§14) |

The levels from Risk Management (2–5% stop, 3R) are taken as given. The structural ones (`swing_mult`, discount band, `fvg_min`) are starting values and need a real-data backtest before they are trusted.

---

## 9. Where it plugs into Infinity

1. **Layer 3 vote:** replace the 10-candle higher-lows counter (Whitepaper §4.4.2) with `current_read()["layer3_vote"]`: +1 Daily BULL, −1 Daily BEAR, 0 otherwise.
2. **Tier criterion 7, "PAM setup":** confirms LONG/SHORT when a PAM SIGNAL fired in that direction within the last 2 bars.
3. **Telegram:** on a new SIGNAL, send side, entry, stop, TP, R, grade and failed thesis checks. Then run Playbook Step 4 and Step 7 by hand as today.
4. **Your levels:** pass the coin's active price-alert targets (set on the Movers chart) plus its strong automatic levels into `detect(df, levels=[...])`, so your own S/R counts for location and targets.
5. **Data:** `GET /api/v3/klines?interval=4h&limit=1000` per coin (≈ 166 days); keep a longer cache in SQLite for backtests. **Drop the last, still-forming candle before calling `detect()`**: the no-repaint guarantee holds only for closed candles.

## 10. Validation status

Done (on simulated 4H data; this workspace cannot reach Binance):

- **No repaint:** results on truncated data match the full run bar for bar (3 cut points). PASS.
- **Symmetry:** shorts on the series = longs on the mirrored series. PASS.
- **Runtime:** ~0.1 s for 6,570 4H bars (3 years).
- **Frequency:** about 1 signal per coin per year on simulated data. The 2–5% stop and 3R-to-nearest-level rules are the main filters. Expect few signals; that is your playbook's strictness, not a bug.

After the 2026-12 upgrade (same simulated data, 8 seeds × 3 years): pullback SIGNALs 22 → 13 (fresh zones only), plus 3 sweep-reversal SIGNALs out of 104 sweep candidates (most fail R ≥ 3 or the Daily bias). The 15m confirmation turns many 4H `NO_TRADE` situations (stop too wide) into 2–3 % trades. All existing tests still pass; the new rules have their own (`tests/test_pam_upgrade*.py`).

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

**Entry areas** (at or below price): live fresh 4H demand zones and your levels ± 0.5 × ATR.
Since 2026-12-20 the Daily discount band `[B − 0.886(B − A), B − 0.5(B − A)]` is **not** a
scenario area (`scenario_discount_area = False`): it is often 10–25 % wide, so a plan built on it
had a stop of 20 % or more. It still counts for gate G3 of a 4H signal.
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

---

## 13. 15m confirmation entry

From the *Timeframes and Top Down Analysis* slides ("standard confirmation entry"): once price reaches a 4H entry area, drop to a lower timeframe and wait for it to break structure in the trend direction, then enter on its pullback with a stop under the new low. `ltf_confirm(df4, df15, levels=…, sc=…)` does this for both sides at the last closed 4H bar. LONG shown; SHORT runs on the mirrored series (tested).

Only a side whose 4H scenario (§11) is **ARMED** or **NO_TRADE** — price at a fresh entry area — is evaluated; every other side is `OFF`. Then, on **closed** 15m candles:

| Status | Rule |
|---|---|
| `WAITING_TAP` | no 15m low inside the area (≤ area top) in the last `ltf_tap_hours` |
| `FAILED` | after the tap, a 15m close below area bottom − 0.5 × ATR_4H before any shift: the zone did not hold |
| `WAITING_SHIFT` | tapped, no 15m break up yet. `shift_level` = the last unbroken 15m swing high: a 15m close above it is the confirmation |
| `CONFIRMED` | 15m structure (§1–3 on 15m, swings ≥ 2 × ATR_15m) printed a CHOCH_UP / BOS_UP at or after the tap, and the trade passes the gates below |
| `NO_TRADE` | 15m shifted, but stop > 5 % or R < 3 (`reason`) |

**Trade**

```
entry  = top of the 15m demand zone created by the shift (limit: "pullback into the new LTF zone")
         else the close of the shift candle (market)
stop   = lowest 15m low from tap to shift − 0.5 × ATR_15m
         if that is tighter than 2 %: widened to exactly 2 %  (stop_widened = true)
target = the same nearest opposing 4H / 1D level as §6 (incl. equal highs), measured from the entry
gates  = stop ≤ 5 %, R ≥ 3
```

Widening to 2 % keeps Risk Management §2–3 intact (the stop stays beyond structure, the leverage table and the 10× cap still apply) while letting the much tighter 15m structure through: a 4H setup whose structural stop was 6–8 % often becomes a 2–3 % trade.

**No repaint:** once `CONFIRMED`, later 15m candles do not change entry, stop, target or shift time (tested). The confirmation is computed from candles up to the shift (+1 candle for the zone's gap).

**Where it is used:** `GET /api/pam/<symbol>/ltf` (fetches 15m candles only when a side is at an area), the 15m block of the Price Action card, and the `pam_ltf` job: 1 minute after every 15m close, a new `CONFIRMED` entry for one of the five coins is sent to Telegram once and stored in `pam_signals` with `setup = 'ltf'`.

**Validation:** mechanics only, on simulated 15m data rolled up into 4H — gates, no-repaint, symmetry, stop floor. No evidence of edge yet; compare paper-trading results of 15m entries with 4H entries before trusting it.

---

## 14. Zone-to-zone trades

Added 2026-12-20 at the trader's request: *"buy the demand, sell at the nearest supply"*, even
when the Daily trend is the other way (a bounce off a fresh 4H demand zone in a downtrend). The
Daily bias does **not** gate it; the **reward ratio** does. `zone_trades(df4, cfg, levels)`
returns `zlong`, `zshort` (the mirror, tested) and `best`. LONG shown:

| Step | Rule |
|---|---|
| Zone | the highest live 4H demand zone at or below price that is **fresh** (no touch before the last 6 bars, so the current visit is allowed) |
| Entry | limit at the zone top; if price is already inside the zone, at market |
| Stop | zone bottom − 0.5 × ATR_4H, widened to 2 % if tighter |
| Target | the **nearest** level above the entry: live 4H / 1D supply zone (bottom), unbroken 4H / Daily swing high, 4H / 1D equal highs, your level; − 0.1 × ATR haircut, never behind the entry |
| Gates | stop ≤ 5 %, R ≥ 3 (the Risk Management rules, unchanged) |

Status: `AT_ZONE` (price touched the zone in the last 6 bars and is within 1.5 × ATR of it, and
the trade passes), `NO_TRADE` (at the zone, fails: `reason`), `WAITING` (zone below price,
`distance_pct`; the numbers are the plan), `NONE` (no fresh zone). `trend` labels it **with
trend** (Daily BULL for a long), **counter-trend** (Daily BEAR / BEAR_PENDING for a long) or
**no clear trend**.

It is shown on the Movers chart (a *Zone* button and *Zone buy / Zone sell* cards; Paper buy /
sell then fills in its entry, stop and target) and as a chip in the Movers list. It sends no
Telegram alert and is not a SIGNAL: counter-trend bounces are short-lived, so judge it on the
chart and size it by Risk Management like any trade.

**Validation:** mechanics only (simulated data): AT_ZONE ⟹ stop 2–5 % and R ≥ 3 with the entry
inside the zone, short = long on the mirrored series, counter-trend AT_ZONE cases occur. No
evidence of edge yet.
