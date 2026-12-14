# Task: Price Action "possibilities" for Movers (gainers and losers)

Goal: on the Movers tab, show for every top gainer and loser what the Price
Action Model (PAM) says could happen next, on the bull side and the bear side,
and let me tap a coin to see it on a chart.

Work in the phases below. **Commit after each phase, run all tests, and show me a
short summary before starting the next phase.** Check everything against the
current code, not against `WHITEPAPER.md`.

---

## Phase 1: Engine update (files already uploaded to the repo root)

1. Replace `core/price_action.py` with `price_action.py` from the repo root, and
   `tests/test_pam.py` with `test_pam.py` from the repo root. Delete the root copies.
   The new engine version adds (everything else is unchanged):
   - `Structure.event_level`: the price of the swing each BOS / CHoCH / sweep broke.
   - `scenarios(df4, cfg=None, levels=(), setups=None)` → `{bull, bear, lead}`.
   - `chart_data(df4, cfg=None, levels=(), bars=120)` → candles, pivots, events,
     zones (max 2 per timeframe and kind), states and `scenarios`, ready to draw.
2. Run `pytest tests/ -q`. Everything must pass (29 tests in `test_pam.py`).
3. Append the "Scenarios" section at the bottom of this file to
   `docs/PRICE_ACTION_MODEL.md` as a new section.

## Phase 2: API

1. **Market support in the PAM fetcher.** `_pam_klines` / `_get_pam_data` take a
   `market` argument (`spot` default, or `futures` → `/fapi/v1/klines`, weight 5 at
   limit 1000). Cache key becomes `(market, symbol)`. Keep dropping the forming candle.
   Coins with fewer than 60 closed 4H candles (new listings) return
   `status: "insufficient_history"`, not an error.
2. **`GET /api/movers/pam?market=spot|futures&symbols=AAAUSDT,BBBUSDT,…`**
   (max 50 symbols): compact read per symbol, computed with a
   `ThreadPoolExecutor(max_workers=4)` and the same 15-min / next-4H-close cache:
   ```
   {symbol: {status, daily_state,
             bull: {status, distance_pct, R, viable},
             bear: {status, distance_pct, R, viable},
             lead}}
   ```
   One symbol failing must not fail the others.
3. **`GET /api/movers/pam/<symbol>?market=…&change_pct=…`**: `chart_data(bars=120)`
   for one coin, plus a `history` block from Mover Events: events in the same
   direction (sign of `change_pct`), same market, in the same move-size bucket
   (`mover_events.MOVE_BUCKETS`), summarised with `mover_events.summarize` for the
   `4h`, `24h` and `3d` horizons (n, reversed_pct, median, p25, p75). If n < 10,
   return the numbers but flag `small_sample: true`.
4. Pass a coin's saved Level Alert levels into PAM when it is watched; otherwise none.
5. JSON-safe output: reuse `_pam_jsonable`.
6. Tests in `tests/test_pam_api.py` (Binance mocked, same style as the existing
   tests): batch endpoint with one failing symbol, a new listing with 30 candles,
   futures URL used for `market=futures`, the history bucket choice, the 50-symbol cap.

## Phase 3: Movers UI

1. **Setup column** in both live tables (gainers and losers). After the table
   renders, call `/api/movers/pam` once for the visible symbols and fill two small
   chips per row:
   - ACTIVE: solid green (bull) / red (bear), text "Bull signal" / "Bear signal"
   - ARMED: tinted green / red, "Bull armed" / "Bear armed"
   - WAITING: amber, "Bull 6.1% away" (from `distance_pct`)
   - BLOCKED: gray, "Bull blocked"
   - insufficient history: gray "New listing"
   While loading, show a skeleton. On mobile (narrow), show only the lead
   scenario's chip, or "No setup" if both are BLOCKED.
2. **Filter chip "Setups only"**: show only rows where either side is ACTIVE or ARMED.
   Save it in the existing Movers prefs (`infinity.movers.v1`).
3. **Row tap opens a detail panel** instead of Binance. Expand it in-flow under the
   row, no `position: fixed`, and close the previous one. Move "Open on Binance"
   into the panel as a button. Keyboard: Enter opens and closes, Esc closes.
   The panel calls `/api/movers/pam/<symbol>` and shows:
   - **Chart** (hand-rolled SVG like the existing sparklines, no new library):
     4H candles (120); zone bands (demand green, supply red, faint), labelled 4H / 1D;
     swing labels (HH/HL/LH/LL; 1D ones bolder); BOS / CHoCH as a dotted line at
     `level` from the broken swing to the break bar, with a short label; the
     scenario lines for the selected side: trigger or entry dashed, stop red, target
     green, with prices on the right axis. A Bull / Bear toggle switches the lines.
     The default is `lead`.
   - **Two scenario cards** (bull and bear): status chip, one-line note, and the
     numbers: area (lo–hi, source), trigger or estimated entry, stop with %, target
     with its source, R with "passes" (viable) or the failed rule. BLOCKED shows the
     flip level and its distance from price. WAITING entries are labelled "estimate".
   - **History strip**: "After +25–40% days (futures, n = 312): 24h later price
     was lower 58% of the time, median −4.1%", plus the 4h and 3d horizons in
     small text. Small sample → add "small sample".
   - Daily and 4H state at the top, and the last closed candle time.
4. Keep the 60 s movers refresh. Do not re-fetch PAM on every refresh: the
   server cache handles it, and the chips refresh when the 4H candle closes.
5. Check that it works and looks right in light and dark mode, and on a phone-width screen.

## Phase 4: Docs

Update `WHITEPAPER.md` (Movers section, API list, PAM section) and the README.
No Telegram alerts for movers in this task.

---

## Scenarios (spec section for docs/PRICE_ACTION_MODEL.md)

`scenarios()` answers "what could happen next?" for both sides at the last closed
4H bar. LONG is shown; SHORT is the same logic on the mirrored series.

| Status | Rule |
|---|---|
| **ACTIVE** | a SIGNAL fired on one of the last 2 closed 4H bars |
| **ARMED** | Daily BULL, and price is in an entry area: the lowest low of the last 6 bars ≤ area top, and close ≥ area bottom − 0.5 × ATR |
| **WAITING** | Daily BULL, price is above every entry area; `distance_pct = (price − area top) / price` |
| **BLOCKED** | Daily is not BULL. `flip_level` = latest Daily swing high not yet broken by a close: a Daily close above it is the bullish CHoCH (or the confirmation when the Daily is BULL_PENDING) |

**Entry areas** (at or below price): live 4H and 1D demand zones, the Daily
discount band `[B − 0.886(B − A), B − 0.5(B − A)]`, and saved levels ± 0.5 × ATR.
A zone or level that price is touching wins; otherwise the highest area (the first
one price will meet).

**Projected trade**

- ARMED: trigger `T` = the latest 4H internal high above price (preferring the
  last one). Entry = `T`, stop = lowest low since that high − 0.5 × ATR. This is
  exactly what `detect()` will use if the next close crosses `T`.
- WAITING (estimate): entry = area top, stop = area bottom − 0.5 × ATR.
- Target: nearest of Daily leg high, unbroken Daily swing highs, live supply
  zones and saved levels above entry, minus 0.1 × ATR (else the measured move).
- `viable` ⟺ stop 2–5 % and R ≥ 3 (the same gates as a SIGNAL).

`lead` = the side with the most advanced status (ACTIVE > ARMED > WAITING),
viable first; none if both are BLOCKED.

`chart_data()` adds what a chart needs: the last N candles, 4H and 1D swings in
the window, BOS / CHoCH events with the broken level, and live zones limited to
the 2 nearest to price per timeframe and kind.

Tests: bear on a series = bull on the mirrored series (prices negated); ACTIVE ⟺ a
real SIGNAL on the last 2 bars; BLOCKED ⟹ Daily not in that direction; stops and
targets on the correct side; viable ⟹ the gates pass.
