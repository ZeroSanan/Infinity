# Project notes for Claude

Infinity is a read-only crypto market dashboard (Flask, one process). See
`README.md` for the layout and `WHITEPAPER.md` for the design. Where the
whitepaper and the code disagree, the code is right.

## Layout

- `web/app.py`: every fetcher, route and scheduler job.
- `web/templates/index.html`: the whole UI (inline CSS/JS, no build step).
- `core/`: storage (`db.py`) and the logic modules (signal evaluator, level and
  price alerts, Mover Events, Price Action Model, Telegram).

## Conventions

- **Degrade, never fail:** a fetcher catches its own errors and returns an error
  payload (HTTP 200), so one broken source never breaks the dashboard.
- Per-symbol caches are plain dicts `{symbol: {..., "ts": time}}` with a TTL.
- Binance is public market data only. Never add exchange keys or trading calls.
- `core/price_action.py` must stay pure (no I/O) and must not repaint: run
  `python3 -m pytest tests/test_pam.py` after any change to it. Its spec is
  `docs/PRICE_ACTION_MODEL.md`.
- Don't change signal thresholds unless asked.

## Tests

`python3 -m pytest tests -q` runs the pytest suites. The older suites are
scripts: `python3 tests/test_level_watcher.py`, `test_price_alerts.py`,
`test_movers.py`, `test_mover_events.py`. Binance is always mocked.
