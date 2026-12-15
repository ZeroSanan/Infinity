# Task: fix bad scenario setups (MIRA/USDT case) and show "no trade"

Bug report: on MIRA/USDT the Bear card said **"Bear armed"** with trigger
$0.02460, stop $0.05675 (130.7%), target $0.02488 and reward −0.0R. Three engine
bugs caused it:

1. A wick spike touched an old 4H supply zone, and the scenario kept treating price
   as "in the area" even after it fell 30% away from it.
2. The trigger was an old 4H internal low from **before** the rally, so the stop
   had to sit above the spike.
3. The target haircut (0.1 × ATR) pushed a target that sat right next to the entry
   to the wrong side of it, giving −0.0R.

The fixed engine is uploaded. Work in two phases: **commit after each, run all
tests, and show me a short summary.** Check against the current code.

---

## Phase 1: Engine

1. Replace `core/price_action.py` with `price_action.py` from the repo root, and
   `tests/test_pam.py` with `test_pam.py`. Delete the root copies.
   What changed:
   - "At the area" now also requires price within **1.5 × ATR_4H** of the area
     (`PAMConfig.area_near_atr`).
   - The trigger must be an internal swing formed **during the current pullback**
     (after the last confirmed 4H swing), never an older one.
   - The target haircut can never cross the entry (`_tp_from`), in `scenarios()`
     **and** `detect()`.
   - New status **`NO_TRADE`**: price is at the area, but the trade fails stop 2–5%
     or R ≥ 3. A new field **`reason`** says why, e.g. `"stop 130.7% (needs 2–5%)"`.
     `ARMED` with a trigger now always means a valid trade.
   - `SCEN_ORDER` includes NO_TRADE; `lead` is never a NO_TRADE side.
2. Run `pytest tests/ -q`. All must pass, including the new regression tests
   `test_spike_scenarios_never_show_bad_trades` and `test_detect_targets_on_correct_side`.
3. In `docs/PRICE_ACTION_MODEL.md`, update the Scenarios section: the ARMED,
   NO_TRADE and WAITING rows, the trigger rule, and the haircut rule (see the
   project spec text below).

## Phase 2: UI and API

1. **Chips** (Movers setup cell and phone chip): add `NO_TRADE`, gray, e.g.
   "Bear: no trade", with `reason` as the tooltip (`title`). It does not count as a
   setup for the "Setups only" filter.
2. **Scenario card**: for `NO_TRADE`, show a status chip "No trade", the note, and a
   line **"Why: stop 130.7% (needs 2–5%)"** from `reason`. Still list area, trigger,
   stop, target and R, but in secondary text color. For `WAITING` with
   `viable: false`, add the same "Why" line, labelled "estimate".
3. **Chart lines** for a NO_TRADE side: draw trigger, stop and target at about 40%
   opacity with the labels suffixed " (fails)". If the stop is far outside the
   visible candles, don't stretch the y-axis to it: draw an arrow at the top or
   bottom edge with the price label instead (this applies to every side).
4. Make sure every place that switches on `status` (UI and API, including the
   compact `/api/movers/pam` read and any Telegram text) handles `NO_TRADE`. grep
   for `'ARMED'` and `"ARMED"`.
5. Add API tests for a NO_TRADE side in the compact read.

### Project spec text for the docs (Scenarios section)

| Status | Rule |
|---|---|
| **ARMED** | Daily BULL; price is **at** an entry area: lowest low of the last 6 bars ≤ area top, and area bottom − 0.5 × ATR ≤ close ≤ area top + 1.5 × ATR; the trade passes stop 2–5 % and R ≥ 3 (or no trigger has formed yet) |
| **NO_TRADE** | price is at the area, but the projected trade fails stop or R; `reason` says which |
| **WAITING** | Daily BULL, price is away from every entry area; entry and stop are estimates; `viable` and `reason` are still computed |

- Trigger = the latest 4H internal high **formed during the current pullback**
  (after the last confirmed 4H swing high) and above price. An older internal high
  is never used.
- Target haircut never crosses entry: `TP = level − 0.1 × ATR` if that is still
  beyond entry, else `TP = level` (R ≈ 0, so the trade fails, because an opposing
  level sits right in front of it). Same rule in `detect()`.
