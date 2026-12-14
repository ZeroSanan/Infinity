# Task: add the Price Action Model (PAM) and remove DCA from Infinity

Read `docs/PRICE_ACTION_MODEL.md` (the spec) and `WHITEPAPER.md` first.
`core/price_action.py` and `tests/test_pam.py` are already in the repo; treat the
spec as the source of truth for their behaviour.

Work in the phases below. **Commit after each phase, run the tests, and show me
a short summary before starting the next phase.** Do not change any signal
threshold that is not named here.

---

## Phase 1: Add PAM with no behaviour change

1. Make `tests/test_pam.py` import from `core.price_action` and run it with
   pytest (convert the prints to asserts where they are checks). Repaint and
   symmetry tests must pass.
2. Add `pandas` and `numpy` to `requirements.txt` if missing.
3. Add a fetcher in `web/app.py`: `_get_pam_data(symbol)`
   - Binance spot `/api/v3/klines`, `interval=4h`, `limit=1000`.
   - **Drop the last kline if its close time is in the future** (still forming).
   - Cache per symbol for 15 min (same dict pattern as the other caches).
   - Wrapped like every other fetcher: an error returns an error card, never
     crashes the dashboard.
4. Add `GET /api/pam/<symbol>` returning `current_read()` plus the last 10 rows of
   `detect()` (signals and rejections). Pass the coin's saved Level Alert levels
   into `detect(levels=...)`.
5. Convert numpy types to plain Python before JSON (`float()`, `int()`).

## Phase 2: Remove DCA everywhere

I no longer use DCA. Remove it from code, UI, prompts and docs:

1. `index.html`: delete every `_dca*` reference, including in `collectAiPayload()`
   (`_dcaLevelsData`, `_dcaSelectedId`, `_dcaModels`, `_dcaSide`,
   `_dcaMultiplier`). This should also fix the broken AI panel (Whitepaper §15.2).
   Confirm the AI panel sends its request without a ReferenceError.
2. ATR card (Layer 3): remove the "DCA step spacing" guidance. Keep ATR % and
   the volatility label (Very Calm / Normal / Elevated / High Volatility).
3. AI analysis route: remove the DCA addendum from the system prompt and the
   "DCA model levels" / "DCA implication" parts of the brief.
4. Delete the leftovers from the old DCA bot: `dynamic_spot_dca_system_spec.md`,
   `web/static/app.js`, `web/static/style.css`, `web/templates/backtest.html`,
   and the unused `BINANCE_API_KEY` / `BINANCE_SECRET_KEY` / `USE_TESTNET` lines in
   `.env.example`. Before deleting each, grep to confirm nothing references it;
   if something does, stop and tell me.
5. Rewrite `README.md` to describe the current dashboard (it still describes the
   DCA bot), and fix `CLAUDE.md`, which references files that don't exist.
6. Finish with `grep -ri dca .` and show me any remaining hits.

## Phase 3: Wire PAM into the signals

1. **Layer 3:** replace the Price Structure indicator (Whitepaper §4.4.2, the
   10-candle higher-lows counter) with PAM: vote `+1` when the Daily state is BULL,
   `−1` when BEAR, `0` otherwise. Label it e.g. "Daily BULL — last BOS_UP".
   Layer 3 stays a sum of 4 votes with the same verdict thresholds.
2. **Dashboard card:** a "Price Action" card per coin showing Daily state, 4H state,
   last 4 Daily swings with labels (HH/HL/LH/LL), nearest live zones (4H and 1D)
   with touch counts, and the latest setup with its status and failed gates.
3. **Telegram:** add a scheduler job every 4 hours, 2 minutes after the 4H close
   (00:02, 04:02, … UTC), that runs `detect()` for the five coins and sends one
   message per **new** SIGNAL (not already sent; store sent signals in a new SQLite
   table `pam_signals` keyed by symbol + bar time + side). Message: coin, side,
   grade (A/B/C from `tier()`), entry, stop, stop %, TP, R, and a reminder to run
   Playbook Step 4 (heatmap, long/short, Layer 1) and the Step 7 risk gate.
4. Leave the Tiered Signal System at 6 criteria for now.

## Phase 4: Documentation

1. Update `WHITEPAPER.md`: add a PAM section (summarise the spec and link to it),
   update §4.4.2, the ATR table, §7, §10 (new route), §9 (new job), §8 (new table),
   §15 and the roadmap. Remove every DCA mention.
2. Add "Outcome tracking for PAM signals" to the roadmap: record whether stop or
   TP was hit first and the result in R, by grade.
