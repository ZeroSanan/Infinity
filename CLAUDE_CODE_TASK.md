# Task: automatic support and resistance levels

Goal: Infinity detects support and resistance levels by itself, scores them,
shows them on the charts, feeds the strong ones into PAM, and can watch them in
Level Alerts next to my manual levels.

Work in the phases below. **Commit after each phase, run all tests, and show me a
short summary before starting the next phase.** Check everything against the
current code, not against `WHITEPAPER.md`.

---

## Phase 1: Engine (files already uploaded to the repo root)

1. Replace `core/price_action.py` with `price_action.py` from the repo root, and
   `tests/test_pam.py` with `test_pam.py`. Delete the root copies. New in the engine
   (everything else is unchanged):
   - `SRConfig`, `sr_levels(df4, cfg=None, sr=None)`, `strong_level_prices(levels)`
   - `chart_data(..., sr=None)` now also returns `sr_levels`.
2. Run `pytest tests/ -q`. All must pass.
3. Append the "Automatic support and resistance" section at the bottom of this file
   to `docs/PRICE_ACTION_MODEL.md`.

## Phase 2: Server

1. **Auto levels per coin.** For the five dashboard coins **and** every coin in Level
   Alerts, compute `sr_levels()` from the cached closed 4H candles (`_pam_frame`,
   spot; skip coins with no spot pair or too little history, and log it). Refresh
   in a scheduler job at every 4H close + 3 min (00:03, 04:03, … UTC), isolated per coin.
2. **Sticky prices.** Auto levels move slightly between refreshes. When a new level
   is within 0.5 % of a stored auto level, keep the stored price (update score and
   stats only). Otherwise Level Alert state keys change every 4 hours and old
   levels re-alert.
3. **Storage** (in the Level Alerts file, next to `levels`):
   ```
   "auto": {"enabled": true, "updated": "...", "levels": [ {price, role, score, strong,
            touches, touches_1d, touches_4h, last_touch, status, low, high} ],
            "hidden": [prices]}
   ```
   Old entries without `auto` must keep working (migrate on read, like `_migrate_entry`).
   Hidden: a new auto level within 0.5 % of a hidden price stays hidden.
4. **Watching.** `check_levels` also watches the coin's **strong**, not-hidden auto
   levels when `auto.enabled`, with the same state machine, alert band and break
   logic as manual levels. Skip an auto level within 0.5 % of a manual one (the
   manual one wins). The alert text adds the source, e.g.
   `🔴 BTC approaching RESISTANCE (auto · score 78 · 9 touches)`.
5. **PAM.** `_pam_levels(symbol)` returns manual levels + strong, not-hidden auto
   levels, deduped at 0.5 %. These feed `detect`, `scenarios` and `chart_data`.
   Remember: auto levels are computed from *today's* data, so they only apply to
   the latest candles. The alert job already only sends fresh signals, which is correct.
6. **API**
   - `GET /api/levels/<coin>` also returns `auto`.
   - `POST /api/levels/<coin>/auto` with `{"enabled": bool}`.
   - `POST /api/levels/<coin>/auto/pin` with `{"price": x}`: copy the level into
     the manual levels.
   - `POST /api/levels/<coin>/auto/hide` with `{"price": x}`, and `/unhide`.
   - `GET /api/sr/<symbol>?market=spot|futures`: `sr_levels()` for any coin (used by
     the Movers chart); same cache as PAM.
7. Tests: sticky matching, hide and unhide, pin, migration of old entries, an
   auto-level alert using the same state machine, the dedup against manual levels,
   `_pam_levels` merging, and a coin with too little history.

## Phase 3: UI

1. **Level Alerts panel**, per coin: an "Auto levels" toggle and a list under the
   manual levels: price, role (support / resistance), score badge (strong ≥ 60
   highlighted), touches (1D / 4H), last touch date, and the buttons **Pin** and **Hide**.
   Hidden levels are in a collapsed "Hidden (n)" row with Unhide.
2. **Charts** (Movers detail chart and any PAM chart): draw `sr_levels` as
   horizontal lines across the chart, resistance red and support green. Strong
   levels are solid 1.5 px, weak ones dashed 1 px. Add a faint band from `low` to
   `high`, and a small right-axis label with the price and score. Manual levels
   are drawn in a neutral color with a "your level" label.
3. A Movers row's detail panel lists the 3 nearest levels above and below with
   their distance in %.
4. Check light and dark mode, and a phone-width screen.

## Phase 4: Docs

Update `WHITEPAPER.md` (Level Alerts, PAM, API, scheduler) and the README.

---

## Automatic support and resistance (spec section for docs/PRICE_ACTION_MODEL.md)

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
