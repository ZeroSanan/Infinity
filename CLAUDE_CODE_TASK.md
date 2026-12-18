# Task: live paper trading ("test the system")

Goal: on any coin chart I tap **Buy** or **Sell**, set my own entry, stop and
target, and the server tracks the trade on live prices until the stop or target
is hit. No real money, no exchange keys. Results are stored and summarised, so I
can see whether I won or lost, and whether trades that agreed with the system did
better than trades that didn't.

The engine is done: `paper.py` (pure functions) and `test_paper.py` are uploaded to
the repo root. **Read the module docstring first**: it defines the fill rules.

Work in the phases below. **Commit after each phase, run all tests, and show me a
short summary before starting the next phase.** Check against the current code.

---

## Phase 1: Engine

1. Move `paper.py` to `core/paper.py` and `test_paper.py` to `tests/test_paper.py`.
   Run `pytest tests/ -q`: everything passes (21 new tests).
2. Don't change the engine's rules. If something must change, stop and ask me.

## Phase 2: Database, tracking job and API

1. **Tables** (in `core/db.py`, same style as the others):
   - `paper_trades`: id, run_id, symbol, market (`spot` | `futures`), side, order_type,
     status (`pending` | `open` | `closed` | `cancelled` | `expired`), limit_price, entry,
     stop, initial_stop, tp, risk_usd, position_usd, leverage, risk_per_unit,
     created_ms, filled_ms, closed_ms, expires_ms, last_ms, exit_price, exit_reason
     (`tp` | `sl` | `manual`), r_multiple, pnl_usd, fees_usd, mae_r, mfe_r, ambiguous,
     rules_ok, warnings_json, snapshot_json, note.
   - `paper_events`: id, trade_id, at, type (`placed` | `fill` | `close` | `expire` |
     `cancel` | `edit`), data_json.
   - `paper_config`: start_equity (1000), current run_id, telegram (on),
     limit_expiry_hours (48).
2. **Placing an order**, `POST /api/paper/orders`
   `{symbol, market, side, order_type, entry?, stop, tp, risk_usd, note?}`:
   - Current price from the Binance ticker of that market (spot `/api/v3/ticker/price`,
     futures `/fapi/v1/ticker/price`).
   - Build with `paper.new_trade(...)`. A ValueError means HTTP 400 with the message.
     Stop and target must also be on the correct side of the **current** price.
   - **Snapshot at entry** (`snapshot_json`). This is what makes it a test of the
     system: Daily and 4H state, the PAM scenario of the clicked side (status,
     viable, reason, R, area), `lead`, the nearest strong S/R above and below with
     distance %. For the five dashboard coins, also the Layer 1/2/3 verdicts and the
     tier. Use the existing caches and add no new Binance calls beyond those.
     Store `scenario_status` at the top level of the snapshot.
   - **Risk gate warnings** (stored, shown, never blocking; it's practice): the
     `paper.size` warnings, plus from `Risk Management.md`: open positions > 2,
     open risk > $40, more than one of BTC/ETH/SOL open, circuit breakers (daily
     −$40, weekly −$100, 3 losses in a row) based on this run's paper results,
     ZEC risk above $10.
   - `POST /api/paper/preview` with the same body returns `paper.size(...)` plus
     the warnings, without saving. The ticket uses it for its live numbers.
3. **Tracking job** `_paper_job`, every minute at second 5, isolated per symbol:
   - Group pending and open trades by (market, symbol). Fetch 1-minute klines
     (spot `/api/v3/klines`, futures `/fapi/v1/klines`) from `min(last_ms) + 1`.
     Use only **closed** candles (open time + 60 s ≤ now), and paginate if more than
     1,000 are missing (server was down).
   - Run `paper.step(trade, candles)` and save the trade and each event. A failure
     for one symbol must not stop the others.
4. **Other endpoints**
   - `GET /api/paper/trades?status=&run=`, and `GET /api/paper/trades/<id>` with its events.
   - `POST /api/paper/trades/<id>/close`: manual close at the current ticker price.
   - `POST /api/paper/trades/<id>/cancel`: pending orders only.
   - `POST /api/paper/trades/<id>/edit` `{stop?, tp?}`: open or pending trades.
     Validate against the current price, log an `edit` event, and keep
     `initial_stop` and `risk_per_unit` (R stays measured against the original risk).
   - `GET /api/paper/stats?run=`: `paper.stats(closed, start_equity,
     group_key=snapshot.scenario_status)`, plus groups by symbol, side and
     `rules_ok`, and the open trades' live P&L (R and $) at the current price.
   - `POST /api/paper/reset`: start a new run (old trades are kept, not deleted).
   - `GET /api/paper/export.csv?run=`.
5. **Telegram** (if `paper_config.telegram`): one plain-text message on fill and on
   close, e.g. `🧪 PAPER BTC LONG closed at TP: +3.0R (+$58.40)`.
6. Tests in `tests/test_paper_api.py` (Binance mocked): place market and limit
   orders, a 400 on a wrong-side stop, the job filling and closing with paginated
   klines, one symbol failing, edit keeping the initial risk, cancel, reset, stats
   groups and CSV.

## Phase 3: Order ticket on the charts

1. On the Movers detail panel **and** the Signals coin view: two buttons,
   **Paper buy** (green) and **Paper sell** (red).
2. The ticket opens in-flow (no `position: fixed`) under the chart:
   - Market or Limit toggle; entry (prefilled with the live price; editable for a limit).
   - Stop and Target inputs. **Tap on the chart to set the focused field** to the
     price at that height. That's the phone-friendly replacement for dragging.
   - Risk: $20, $10 or custom (ZEC defaults to $10).
   - Live numbers from `/api/paper/preview`: stop %, target %, R, position,
     leverage, $ at stop and $ at target, and every warning in amber.
   - The system's view for that side, as a one-line reminder: status chip and
     reason, e.g. "System: Bear blocked: Daily is Bull".
   - Confirm button: "Place paper buy" / "Place paper sell".
3. The chart draws open and pending paper trades for that coin: entry (blue),
   stop (red) and target (green) lines labelled "Paper", plus a filled-entry marker.

## Phase 4: Paper tab

Add a third tab, **🧪 Paper**, next to Movers and Signals:

1. **Open and pending**: coin, side, entry, stop, target, live P&L in R and $,
   distance to stop and target in %, time open, the system status at entry, and
   buttons Close, Edit, and Cancel (pending only). Refresh every 30 s.
2. **Stats** (run selector): equity (start $1,000), total R, win rate, average R,
   profit factor, max drawdown, average MFE and MAE. An equity-curve SVG, hand-rolled
   like the sparklines. Then the key table: **results by system status at entry**
   (ACTIVE / ARMED / WAITING / NO_TRADE / BLOCKED / none), with n, win %, average R
   and total R. Also by coin, by side, and rules-followed vs rules-broken. Show
   "small sample" when n < 20.
3. **History**: closed trades (date, coin, side, entry, exit, reason, R, $,
   ambiguous flag, note), newest first, with CSV export and Reset run (with a confirm).
4. Check light and dark mode and a phone-width screen.

## Phase 5: Docs

Add a Paper trading section to `WHITEPAPER.md` (fill rules from the docstring,
API, job, tables) and the README. Known limits to state plainly: 1-minute
resolution (stop counts first when both hit in one minute), no funding costs, no
slippage beyond gaps, and fees at 0.05% per side.
