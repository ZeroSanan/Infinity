# Infinity

A crypto market-analysis dashboard. It reads public market data from Binance and
macro feeds, condenses it into three signal layers for **BTC, ETH, SOL, ZEC and
XAUT** (Tether Gold), and sends Telegram alerts.

It **does not trade**. It holds no exchange keys and calls no private endpoint:
every Binance request is public market data. It helps you decide before you
place an order somewhere else.

The full design is in [`WHITEPAPER.md`](WHITEPAPER.md). The Price Action Model
is specified in [`docs/PRICE_ACTION_MODEL.md`](docs/PRICE_ACTION_MODEL.md).

---

## What's on the dashboard

Three tabs, in one self-contained page (`web/templates/index.html`, no build step). The page opens on **🚀 Movers**.

**📈 Signals** (per coin)
- **Layer 1 — Macro Environment:** Fed funds, 10-year yield, CPI, DXY, VIX, fear & greed, and more.
- **Layer 2 — Market Positioning:** funding, open interest, long/short ratios, liquidations.
- **Market Mechanics:** whether a move is driven by spot ownership or by leverage.
- **Layer 3 — Entry Timing:** volume divergence, price structure (the Daily trend from the Price Action Model), momentum, order book, and ATR volatility.
- **Price Action:** a rule-based read of Daily and 4H structure (trend, swings, supply/demand zones) and the latest buy/sell setup, with the gates it passed or failed. New signals go to Telegram.
- **Master Summary Bar:** the three layers in one read.
- **Tiered Signal System:** six criteria scored for LONG and SHORT (`NONE` / `DEVELOPING` / `STRONG`), with Telegram alerts.
- **Price Alerts:** pick a price on any coin's Movers chart (spot or futures, tokenized stocks and gold too); Telegram tells you when price reaches it. Active alert prices double as your S/R levels for the Price Action Model.
  **Automatic levels:** support and resistance found from each coin's price history,
  refreshed every 4H; strong ones can be watched too. Pin one as your own, or hide it.
- Chart, signal history, and **AI Market Analysis** (an on-demand narrative from Claude).

**🚀 Movers**
- Biggest 24h movers on Binance spot and futures.
- **Setup chips** per coin from the Price Action Model: what a long or a short
  would need from here (*signal*, *armed*, *N% away*, *blocked*, or *new listing*).
  A **Setups only** filter keeps the coins with a live or armed setup.
- Tap a coin for a **4H chart** with zones, swings, BOS / CHoCH, support and
  resistance (automatic and your own), the nearest levels, and the entry, stop and target lines, the two scenarios, and what happened after
  earlier moves of the same size (from Mover Events).
- **Mover Events:** a recorder of ≥ 25% moves, with their later outcomes and statistics.

**🧪 Paper**
- **Practice trades with live prices and no money.** *Paper long* / *Paper short* on a
  Movers coin or the Signals Price Action card opens an order ticket: market or limit
  entry, stop and target (tap the chart to set a price), and a risk of $20, $10 or custom.
- Sized with the Risk Management rules ($100 margin, leverage rounded down, max 10x).
  Rule breaks and account limits (2 positions, $40 open risk, one major, −$40 day,
  −$100 week, 3 losses in a row, ZEC ≤ $10) are warnings, and the trade is marked.
- Followed on closed 1-minute candles every minute; fills and exits go to Telegram.
- The Paper tab: open trades with live R and P&L (edit, close, cancel), results per run
  (win rate, R, profit factor, drawdown, equity curve, grouped by what the system said
  when you placed the trade), history, CSV export, and *Reset run*.
- Known limits: 1-minute resolution (when the stop and target are hit in the same
  minute, the stop counts), no funding costs, no slippage beyond gaps, and fees at
  0.05% per side. See WHITEPAPER §13C.

The page can be added to an iPhone home screen and runs like an app
(`web/static/manifest.webmanifest`).

---

## Project structure

```
web/
  app.py                 # Flask app: fetchers, routes, scheduler jobs
  templates/index.html   # the whole UI
  static/                # PWA manifest and icons
core/
  db.py                  # SQLite (WAL) storage
  signal_evaluator.py    # Tiered Signal System
  signal_recorder.py     # layer snapshots for signal history
  price_alerts.py        # Price Alerts
  mover_events.py        # Mover Events recorder
  paper.py               # paper trading engine (sizing, fills, stats)
  price_action.py        # Price Action Model (PAM)
  telegram_notifier.py
scripts/backfill_movers.py
tests/
deploy/setup-vps.sh      # one-time VPS setup (venv + systemd service)
docs/PRICE_ACTION_MODEL.md
```

Data lives in `data/infinity.db` (created on first run).

---

## Running it

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in the keys you want
python web/app.py           # http://localhost:5050
```

All keys in `.env` are optional; each card that needs a missing key shows a
fallback instead of failing:

| Variable | Used for |
|---|---|
| `ANTHROPIC_API_KEY` | AI Market Analysis |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram alerts |
| `FRED_API_KEY` | Layer 1: Fed funds, 10-year yield, CPI |
| `TWELVE_DATA_API_KEY` | Layer 1: DXY, VIX |

See `.env.example` for the rest (alert bands, Movers thresholds, port).

Background jobs run inside the same process (APScheduler, UTC): Layer 2
snapshots and signal evaluation hourly, Layer 1 every 6 hours, Layer 3 daily,
level and price alerts every minute, paper trades every minute, Mover Events
every 15 / 30 minutes, and Price Action signals 2 minutes after every 4H close,
and automatic support and resistance 3 minutes after it.

---

## Tests

```bash
python3 -m pytest tests -q          # Price Action Model, automatic S/R, /api/pam, /api/sr, /api/movers/pam, Layer 3 vote, PAM alerts, paper trading
python3 tests/test_price_alerts.py
python3 tests/test_movers.py
python3 tests/test_mover_events.py
```

No network is needed: Binance is mocked.

---

## Deployment

The VPS runs the app as the systemd service `infinity-web` (set up once with
`deploy/setup-vps.sh`). A push to `master` is pulled by the VPS within about a
minute. After `requirements.txt` changes (pandas and numpy were added for the
Price Action Model), run `pip install -r requirements.txt` in the VPS venv.
