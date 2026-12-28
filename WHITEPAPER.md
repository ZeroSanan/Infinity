# Infinity — Market Signals Dashboard
## Technical White Paper

**Version:** 2.0 · **Status:** Living document · **Scope:** Full strategy and technical specification of the system as implemented.

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [Design Philosophy](#2-design-philosophy)
3. [System Architecture](#3-system-architecture)
4. [The Signal Model — Strategy](#4-the-signal-model--strategy)
   - [4.1 Layer 1 — Macro Environment](#41-layer-1--macro-environment)
   - [4.2 Layer 2 — Market Positioning](#42-layer-2--market-positioning)
   - [4.3 Market Mechanics](#43-market-mechanics)
   - [4.4 Layer 3 — Entry Timing](#44-layer-3--entry-timing)
   - [4.5 The Master Summary Bar](#45-the-master-summary-bar)
   - [4.6 Price Action Model (PAM)](#46-price-action-model-pam)
5. [The Tiered Signal System](#5-the-tiered-signal-system)
6. [The Pre-Trade Checklist & Take-Profit Methodology](#6-the-pre-trade-checklist--take-profit-methodology)
7. [The AI Analysis Layer](#7-the-ai-analysis-layer)
8. [Data Layer](#8-data-layer)
9. [Scheduling, Caching & Refresh Cadence](#9-scheduling-caching--refresh-cadence)
10. [HTTP API Surface](#10-http-api-surface)
11. [Telegram Alerting](#11-telegram-alerting)
12. [Automatic support / resistance levels](#12-automatic-support--resistance-levels)
13. [Price Alerts (Movers)](#13-price-alerts-movers)
   - [13A. Movers — Top 24h Gainers / Losers](#13a-movers--top-24h-gainers--losers)
   - [13B. Mover Events — Mean-Reversion Recorder](#13b-mover-events--mean-reversion-recorder)
   - [13C. Paper Trading](#13c-paper-trading)
14. [Deployment & Operations](#14-deployment--operations)
15. [Security Considerations](#15-security-considerations)
16. [Limitations, Known Gaps & Honest Context](#16-limitations-known-gaps--honest-context)
17. [Roadmap](#17-roadmap)
18. [Appendix A — Formula Reference](#appendix-a--formula-reference)
19. [Appendix B — Threshold Reference](#appendix-b--threshold-reference)
20. [Appendix C — Glossary](#appendix-c--glossary)

---

## 1. Executive Summary

**Infinity** is a cryptocurrency market-analysis dashboard. It aggregates live data from Binance public spot and futures APIs, macro-economic feeds (FRED, Twelve Data, CoinGecko, alternative.me), and a Claude-powered narrative generator, and distils them into structured, three-layer signal reads for five assets: **BTC, ETH, SOL, ZEC, and XAUT** (Tether Gold).

The system **does not execute trades, manage positions, hold exchange credentials with trading permissions, or connect to any private account endpoint.** Every Binance call is a public, unauthenticated market-data call. Its purpose is to help a trader answer four questions before placing an order somewhere else:

| # | Question | Answered by |
|---|----------|-------------|
| 1 | Is the macro backdrop favourable for risk assets right now? | **Layer 1 — Macro Environment** |
| 2 | Is this coin's futures market crowded, and on which side? | **Layer 2 — Market Positioning** |
| 3 | *How* is price moving — real ownership or leverage? | **Market Mechanics** |
| 4 | Does the immediate price action favour entering long or short? | **Layer 3 — Entry Timing** |

On top of those reads sit these synthesis products:

- A **Master Summary Bar** that collapses the three layers into one of six alignment states.
- A **Tiered Signal System** that scores six independent criteria symmetrically for LONG and SHORT and classifies the result as `NONE` / `DEVELOPING` / `STRONG`, pushing **Telegram alerts** on state changes.
- ~~A **Pre-Trade Checklist**~~ — removed from the UI on 2026-12-14; its backend is kept but unused (§6).
- An **AI Analysis Panel**, at the bottom of the Signals tab, that generates an on-demand narrative from the full dashboard state in one of two voices.
- A **Price Action Model (PAM)** (§4.6) that reads Daily and 4H market structure by rule — swings, breaks, sweeps, supply/demand zones — supplies Layer 3's structure vote, shows a Price Action card per coin, sends a Telegram alert for each 4H setup (pullback or sweep reversal) that passes its gates, and confirms entries on 15m candles when price reaches a 4H entry area.

**Deployment:** a single Flask application (`web/app.py`, ~3,200 lines) running under systemd on a VPS, serving a two-tab single-page UI (**🚀 Movers**, §13A — the opening tab — and **📈 Signals**, the Market Signals dashboard) on port 5050 — under a small header showing "Infinity", the last deploy time and a ↻ refresh button — with an embedded APScheduler background scheduler and a SQLite (WAL) persistence layer.

---

## 2. Design Philosophy

| Principle | What it means in this codebase |
|-----------|-------------------------------|
| **Signal before execution** | No order is ever placed by this system. There is no trading client, no signed request, no position state. The analysis informs a decision the user executes elsewhere. |
| **Three independent layers, no gating** | Macro, positioning, and timing answer different questions from different data sources. None is a prerequisite for another; they are read together, and their *disagreement* is treated as information, not noise. |
| **Quantitative where possible, manual where not** | Anything computable from a live API is computed automatically. Indicators with no free live source (CME FedWatch, BTC Rainbow Chart, Non-Farm Payrolls, Global M2, liquidation clusters, exchange net flow, whale orders) are manual-entry cards with staleness warnings and a one-click link to the source. |
| **Degrade, never fail** | Every external fetch is individually wrapped. A dead API produces one error card, not a dead dashboard. Verdicts are computed from whatever returned successfully, with an explicit `INSUFFICIENT_DATA` floor. |
| **Transparency over confidence** | No single "buy/sell" number is presented. Every layer shows the individual signals that produced its verdict; the Tiered Signal card shows which of the six criteria fired and which did not; the checklist shows how many checks are green, not just go/no-go. |
| **Contrarian on crowding, confirmatory on flow** | Crowd positioning (funding, retail long/short, Fear & Greed) is read *against* the crowd. Order flow (taker aggression, volume confirmation, order-book imbalance) is read *with* the flow. These are deliberately different treatments of different data types. |
| **Advisory only** | Nothing in the system constitutes financial advice. Every AI response is required by its system prompt to end with an explicit disclaimer. |

---

## 3. System Architecture

### 3.1 Repository layout

```
Infinity/
├── core/
│   ├── __init__.py
│   ├── db.py                   # SQLite persistence layer — 15 tables, all DB access
│   ├── signal_recorder.py      # Periodic Layer 1/2/3 snapshot writer + reader
│   ├── signal_evaluator.py     # Six-criteria tier evaluation + state machine
│   ├── price_alerts.py         # Price alerts set from the Movers chart (§13)
│   ├── mover_events.py         # Mover Events recorder + outcome filler (§13B)
│   ├── price_action.py         # Price Action Model — pure functions, no I/O (§4.6)
│   └── telegram_notifier.py    # Telegram Bot API sender (shared by every alert producer)
├── web/
│   ├── app.py                  # Flask app: all routes, all fetchers, all scoring, scheduler
│   ├── templates/
│   │   └── index.html          # The entire dashboard SPA (markup + CSS + JS, self-contained)
│   └── static/
│       ├── manifest.webmanifest  # iPhone home-screen app (§14.2a)
│       └── icons/
├── docs/
│   └── PRICE_ACTION_MODEL.md   # Full PAM specification
├── scripts/
│   └── backfill_movers.py      # One-off Mover Events backfill (§13B.4)
├── tests/                      # pytest (PAM) + script-style suites; Binance always mocked
├── data/                       # Auto-created; infinity.db (git-ignored)
├── deploy/
│   └── setup-vps.sh            # One-time VPS provisioning (clone, venv, systemd unit)
├── .github/workflows/deploy.yml
├── .env.example                # Environment variable template
├── requirements.txt
├── README.md · CLAUDE.md
└── WHITEPAPER.md               # This document
```

### 3.2 Process model

One Python process does everything:

```
┌──────────────────────────────────────────────────────────────┐
│  systemd unit: infinity-web                                  │
│  └─ python web/app.py                                        │
│     ├─ Flask (werkzeug dev server), 0.0.0.0:5050             │
│     │  └─ threaded request handling → API routes             │
│     ├─ APScheduler BackgroundScheduler (UTC)                 │
│     │  ├─ record_l1      — every 6 hours                     │
│     │  ├─ record_l2      — every 1 hour ──► evaluate + notify │
│     │  ├─ record_l3      — cron, 00:00 UTC daily             │
│     │  ├─ check_levels   — every 60 s (price alerts)         │
│     │  ├─ mover_detect   — every 15 min                      │
│     │  ├─ mover_outcomes — every 30 min                      │
│     │  ├─ pam_signals    — cron, 2 min after each 4H close   │
│     │  └─ pam_ltf        — cron, 1 min after each 15m close  │
│     ├─ In-memory TTL caches (L1/L2/L3/Mechanics/Movers/PAM)  │
│     └─ SQLite WAL (data/infinity.db), connection-per-op      │
└──────────────────────────────────────────────────────────────┘
```

There is no worker queue, no Redis, no external state. Concurrency safety comes from three choices: SQLite in **WAL** mode, a **fresh connection per operation** (`core/db.py::_conn`, a context manager that commits on success and rolls back on exception), and caches that are plain dicts written under the GIL with last-write-wins semantics — acceptable because every cached value is an idempotent snapshot of external data.

### 3.3 Data flow

```
 External APIs                    Flask process                      Client
──────────────                 ──────────────────                 ──────────
Binance FAPI  ──┐                                             ┌─ 📈 Signals tab
Binance Spot  ──┤   ┌──► _get_layer2_data()  ──► cache 5m ──┐  │   ├─ Layer cards (4)
CoinGecko     ──┤   │    _get_market_mech..() ──► cache 5m ──┤  │   ├─ Master Summary Bar
alternative.me ─┼──►│    _get_layer3_data()  ──► cache 2m ──┼─►│   ├─ Tiered Signal card
FRED          ──┤   │    _get_layer1_data()  ──► cache 15m ─┤  │   ├─ Price Action card
Twelve Data   ──┤   │    _get_pam_data()     ──► cache 15m*─┘  │   ├─ Signal History tables
                    │                                          │   └─ AI Analysis panel (bottom)
                    │           │                              └─ 🚀 Movers tab (§13A, §13B)
                    │           ▼                                  ├─ Live gainers / losers
                    │    SignalRecorder ──► signal_history         └─ History (mover events)
                    │           │
                    │           ▼
                    │    SignalEvaluator ──► signal_state ──► Telegram
                    │
                    │    pam_signals job ──► pam_signals  ──► Telegram
                    │
Anthropic API ◄─────┘    /api/ai/analysis
```

\* The PAM cache also expires as soon as the next 4H candle closes (§9.1). `_get_pam_data()` feeds both the Layer 3 structure vote and the Price Action card.

### 3.4 Dependencies

| Package | Version | Role |
|---------|---------|------|
| `flask` | 3.0.3 | HTTP server and templating |
| `flask-cors` | 4.0.1 | CORS (currently wide open — see §15) |
| `requests` | 2.31.0 | All outbound HTTP, 8 s timeout on market data, 10 s on Telegram |
| `python-dotenv` | 1.0.0 | `.env` loading |
| `anthropic` | ≥0.25.0 | Claude API client for the AI Analysis panel |
| `APScheduler` | ≥3.10.0 | Background recording/evaluation jobs |
| `pandas` | ≥2.0 | Price Action Model (candle frames, Daily resampling) |
| `numpy` | ≥1.24 | Price Action Model (array maths) |

SQLite is used via the Python standard library. `pandas` and `numpy` are imported lazily by the PAM route only: if they are missing, `/api/pam` and the Layer 3 structure vote return an error entry and everything else runs normally. The frontend has **zero build step and zero runtime dependencies** — `index.html` is a self-contained SPA with inline CSS and JavaScript, including hand-rolled SVG sparklines and a hand-rolled Markdown renderer for AI output.

---

## 4. The Signal Model — Strategy

The four analytical panels below are the heart of the system. Each produces (a) per-indicator labels with a colour and a trinary signal in `{-1, 0, +1}`, and (b) a combined verdict code.

### 4.1 Layer 1 — Macro Environment

**Question: is the broad environment favourable for risk assets?**

Layer 1 is **global, not per-coin** — one macro read applies to every asset on the dashboard. Seven indicators are fetched **concurrently** through a `ThreadPoolExecutor` (one worker per fetcher) so total latency is bounded by the slowest feed rather than their sum, then cached for 15 minutes.

| Indicator | Source | Signal logic | Rationale |
|-----------|--------|--------------|-----------|
| **Fear & Greed Index** | alternative.me (30-day history) | ≤24 Extreme Fear → **+1**; 25–44 Fear → **+1**; 45–55 Neutral → 0; 56–74 Greed → **−1**; ≥75 Extreme Greed → **−1** | **Contrarian.** Crowd emotion is a fade signal: maximum fear marks capitulation lows, maximum greed marks distribution tops. |
| **BTC Dominance** | CoinGecko `/global` | 24 h change > +0.5 pts → "BTC Season" **−1**; < −0.5 pts → "Altcoin Season" **+1**; else 0 | Rising dominance means capital rotating *out* of the risk curve into BTC — a defensive posture. Falling dominance means risk appetite is expanding. |
| **DXY (US Dollar Index)** | Twelve Data, 1-day bars | 7-day change > +0.5 % → **−1** (headwind); < −0.5 % → **+1** (tailwind); else 0 | Crypto is priced in dollars and competes with dollars. Dollar strength drains global liquidity. |
| **Fed Funds Rate** | FRED `FEDFUNDS` (3 obs) | Current > value 3 months ago → Rising Cycle **−1**; current < → Cutting Cycle **+1**; equal → Holding 0 | Policy direction matters more than level. Cutting cycles historically precede risk-asset expansion. Card also surfaces the next FOMC date. |
| **US 10-Year Treasury Yield** | FRED `DGS10` (8 obs) | 7-day change < 0 **and** level < 4.0 % → **+1**; 7-day change > 0 **and** level > 4.5 % → **−1**; else 0 | The risk-free rate crypto competes with for capital. Note the signal requires *both* level and direction to agree, so a falling-but-still-high yield scores neutral. |
| **CPI (YoY)** | FRED `CPIAUCSL` (13 obs) | YoY falling **and** < 3 % → **+1**; YoY > 4 % **or** rising → **−1**; else 0 | Inflation is the input to Fed policy. The card also states the distance from the Fed's 2 % target explicitly. |
| **VIX** | Twelve Data, 1-day bars | < 15 Calm → **+1**; 15–25 Normal → 0; 25–30 Elevated Fear → 0; 30–40 High Fear → **−1**; > 40 Crisis → **−1** | Traditional-market fear gauge. Crypto has no independent volatility regime during equity stress — correlation goes to 1 in a crisis. |

**Server-side verdict** (`_layer1_verdict`):

```
signals = [each indicator with status == "ok"]
if len(signals) < 3          → INSUFFICIENT_DATA  ⚪
elif bullish_count >= 4      → FAVORABLE          🟢
elif bearish_count >= 4      → UNFAVORABLE        🔴
else                         → MIXED              🟡
```

#### Manual Layer 1 cards

Four macro inputs have no free live feed and are **always manual**; five live indicators additionally accept a manual value used as a **fallback when the live fetch is unavailable** (no API key, rate limit, or error).

| Card | Type | Signal logic |
|------|------|--------------|
| **CME FedWatch** (always manual) | Two probabilities | Cut probability > 60 % → **+1**; hike probability > 40 % → **−1**; else 0 |
| **Jobs Report / NFP** (always manual) | Number + direction toggle | Unemployment rising → **+1** (Fed cuts sooner); falling → **−1** (Fed stays hawkish); flat → 0 |
| **BTC Rainbow Chart** (always manual) | 9-band select | "Fire Sale" / "Buy" / "Accumulate" → **+1**; "Still Cheap" / "HODL" → 0; "Bubble" / "FOMO" / "Sell" / "Maximum Bubble" → **−1** |
| **Global M2 Growth** (always manual) | YoY % | > 5 % → **+1** (expanding liquidity); < 0 % → **−1** (contracting); else 0 |
| **DXY** (fallback) | Level | > 105 → **−1**; < 100 → **+1**; else 0 |
| **Fed Funds** (fallback) | Level + cycle toggle | Cutting → **+1**; rising → **−1**; holding → 0 |
| **10Y Yield** (fallback) | Level | < 3.5 % → **+1**; > 4.5 % → **−1**; else 0 |
| **CPI** (fallback) | YoY % | < 2.5 % → **+1**; > 4 % → **−1**; else 0 |
| **VIX** (fallback) | Level | < 15 → **+1**; > 30 → **−1**; > 25 → 0 (Elevated); else 0 |

Each manual card renders an **age badge** (`l1StalenessHTML`) so a value entered three weeks ago is visibly stale rather than silently authoritative, and links directly to its source (TradingView, FRED, CME, Blockchain Center, etc.).

> **Important asymmetry.** The browser recomputes the Layer 1 verdict across the *combined* live + manual set (up to 11 indicators) using a **≥6 bullish / ≥6 bearish** threshold, while the server computes it from live indicators only (max 7) using **≥4 / ≥4**. The badge you see in the browser and the verdict the background evaluator uses for Telegram alerts can therefore differ. See §16.1.

### 4.2 Layer 2 — Market Positioning

**Question: is this coin's futures market crowded, and on which side?**

All four indicators come from Binance USD-M futures public endpoints, per symbol, cached 5 minutes.

#### 4.2.1 Funding Rate

Endpoint: `/fapi/v1/fundingRate` (90 records; last 30 rendered as a sparkline).

| Current rate (8 h) | Label | Colour |
|--------------------|-------|--------|
| > 0.05 % | **HIGH — Longs Crowded** | red |
| 0.01 % – 0.05 % | Elevated | yellow |
| −0.01 % – 0.01 % | Neutral | green |
| < −0.01 % | **Negative — Shorts Crowded** | blue |

Funding is the periodic payment between perpetual longs and shorts that tethers the perp to spot. Persistently positive funding means longs are paying to hold — crowded, and structurally fragile because the position has a carrying cost. Negative funding means shorts are paying, which is the fuel for a squeeze. The card also computes a live **countdown to the next funding settlement** (00:00 / 08:00 / 16:00 UTC), because crowded positioning tends to resolve around settlement.

#### 4.2.2 Open Interest

Endpoint: `/futures/data/openInterestHist` (1 h period, 48 points, `sumOpenInterestValue`), cross-referenced with 1 h klines. 24-hour change is measured against the bar 25 positions back.

OI alone is directionless; OI **combined with price direction** is one of the most informative reads in derivatives:

| Price | OI | Label | Interpretation |
|-------|----|-------|----------------|
| Up | Up | **Strong — New Money Entering** 🟢 | New longs are funding the advance. Genuine trend. |
| Up | Down | **Weak — Short Covering Only** 🟠 | Rally is shorts closing, not buyers arriving. No new demand behind it. |
| Down | Up | **Strong Selling — New Shorts** 🔴 | New short positions are being opened into weakness. Genuine downtrend. |
| Down | Down | **Exhaustion — Longs Closing** 🟡 | Decline is longs capitulating, not new sellers. Selling pressure is finite. |

The card renders an **overlay chart** of the OI and price series so the relationship is visible, not just labelled.

#### 4.2.3 Long/Short Account Ratios

Two endpoints, 1 h period, 48 points:
- `/futures/data/globalLongShortAccountRatio` — **all accounts** (retail-dominated by headcount)
- `/futures/data/topLongShortAccountRatio` — **top accounts by margin balance**

Crowding label (applied to both): long % > 65 → "Longs Crowded" (red); short % > 65 → "Shorts Crowded" (blue); 45–55 → "Balanced" (green); otherwise "Neutral".

**Divergence detection** fires when top traders are positioned *opposite* to retail:

```
divergence  ⟺  |global_long_pct − top_long_pct| > 10 pts
               AND (global_long_pct − 50) × (top_long_pct − 50) < 0
```

The second condition is the strict part: the two cohorts must be on **opposite sides of 50 %**, not merely far apart. Retail 58 % long and top traders 70 % long is a 12-point gap but is *not* a divergence — both are long.

#### 4.2.4 Position Ratio Divergence — the dollar-weighted read

Endpoint: `/futures/data/topLongShortPositionRatio`. Despite the response field names (`longAccount` / `shortAccount`), this endpoint reports the **dollar size of positions held**, not the number of accounts holding them. Comparing it against the *account* ratio from §4.2.3 is the single most structurally interesting signal in Layer 2, and the reasoning is documented at length in `compute_position_account_divergence`:

> Total long notional always equals total short notional in a futures market — every contract has two sides. So if **66 %** of top-trader *accounts* are long but only **55 %** of top-trader *position value* is long, the arithmetic forces a conclusion: the long accounts are individually **smaller**, and the short accounts are individually **larger**. The traders carrying the biggest positions are more short than the headcount suggests. Dollar-weighted money is leaning short while account-weighted sentiment reads long.
>
> This reveals institutional positioning without anyone having to announce it.

```
gap = position_long_pct − account_long_pct

|gap| < 5 pts    → "minimal"      (no signal)
|gap| < 10 pts   → "meaningful"   (noted, not scored)
|gap| ≥ 10 pts   → "significant"  (scored in the verdict and in the Tiered Signal System)

gap > 0 → longs_larger_than_headcount   (structurally bullish)
gap < 0 → shorts_larger_than_headcount  (structurally bearish)
```

When the divergence is significant, the dashboard renders a plain-English note beneath the verdict badge, e.g. *"Position ratio shows big money 12.4 pts more SHORT than headcount — large capital leaning more bearish than account ratio alone suggests."*

#### 4.2.5 Layer 2 verdict

Two **override conditions** are checked first — these are the textbook crowded-trade setups and short-circuit the scoring:

```
funding > 0.05 % AND global_long > 65 %   → CAUTION_LONG   🔴
funding < −0.01 % AND global_short > 65 % → CAUTION_SHORT  🔵
```

Otherwise four bullish and four bearish conditions are tallied:

| Bullish | Bearish |
|---------|---------|
| Funding negative | Funding high |
| Shorts crowded | Longs crowded |
| OI label starts "Strong —" (new money entering) | OI label starts "Strong Selling" (new shorts) |
| Significant position divergence, longs larger | Significant position divergence, shorts larger |

If both tallies are non-zero → `MIXED` 🟡. Otherwise → `NEUTRAL` 🟢.

> Note the deliberate semantics: in this system `CAUTION_LONG` is the *bearish* Layer 2 state (it warns against being long), and `NEUTRAL` / `CAUTION_SHORT` are treated as bullish-permissive by the Master Summary Bar. Layer 2 is a **risk filter**, not a direction generator — its job is to say "this side is crowded", not "go this way".

### 4.3 Market Mechanics

**Question: *how* is price moving — who is initiating, and with what kind of money?**

Cached 5 minutes, deliberately matched to the Layer 2 TTL so that recorded snapshots of both stay in sync.

#### 4.3.1 Taker Buy/Sell Ratio

Endpoint: `/futures/data/takerlongshortRatio` (1 h, 48 points; 24-point sparkline).

```
buy_pct = buySellRatio / (1 + buySellRatio) × 100
```

Taker volume is volume from orders that **crossed the spread** — traders who wanted in *now* and paid for immediacy. It separates aggression from passive resting liquidity.

| buy_pct | Label |
|---------|-------|
| > 60 % | **Buyers Aggressive — Initiating Moves** 🟢 |
| 40–60 % | Balanced — No Clear Aggressor |
| < 40 % | **Sellers Aggressive — Initiating Moves** 🔴 |

#### 4.3.2 Spot vs Futures Volume

24-hour quote volume from Binance spot `/api/v3/ticker/24hr` and futures `/fapi/v1/ticker/24hr`.

```
ratio = futures_24h_usd / spot_24h_usd
```

| Ratio | Label | Meaning |
|-------|-------|---------|
| < 3 | **Spot Dominant — Real Ownership Driving** 🟢 | People are buying the asset, not renting exposure. Durable moves. |
| 3–8 | Balanced — Mixed Spot/Futures Activity | Normal market. |
| 8–15 | **Futures Dominant — Leveraged Speculation Driving** 🟠 | The move is leverage. Reverses violently. |
| ≥ 15 | **Extreme Futures Dominance — High Leverage Risk** 🔴 | Cascade conditions. |

#### 4.3.3 Manual mechanics inputs

Three additional per-coin manual panels persist to SQLite and feed the AI analysis context:

- **24 h Liquidations** (`liq24h_manual`) — long vs short liquidation totals.
- **Exchange Net Flow** (`exchange_flow_manual`) — direction (inflow/outflow), size, free-text notes. Coins leaving exchanges is supply leaving the sell side.
- **Whale Order Watchlist** (`whale_orders`) — a tracked list of large resting orders with price, size, direction, status (`pending` / filled / pulled) and notes, so a wall that gets *pulled* rather than filled is recorded as the information it is.

### 4.4 Layer 3 — Entry Timing

**Question: does the immediate price action favour entering right now?**

Source: Binance **spot** 4-hour klines, 21 candles (`/api/v3/klines`) plus spot order-book depth; the structure vote reads the Price Action Model (§4.6), which uses its own 1,000 closed 4H candles. Cached 2 minutes — the fastest-refreshing layer, because timing decays fastest.

Four indicators produce directional signals; a fifth (ATR) is deliberately non-directional and provides volatility context only.

#### 4.4.1 Volume Divergence

Current candle volume vs the 20-period average, combined with candle direction:

| Volume ratio | Candle | Signal | Label |
|--------------|--------|--------|-------|
| > 1.2× | Up | **+1** | Confirmed Move — Real Buyers |
| > 1.2× | Down | **−1** | Confirmed Selling — Real Pressure |
| < 0.8× | Up | **−1** | Weak Move — Low Conviction |
| < 0.8× | Down | **+1** | Exhaustion — Move Losing Steam |
| 0.8–1.2× | — | 0 | Normal Volume — No Strong Signal |

The two diagonal cases carry the insight: a **rally on thin volume is bearish**, and a **decline on thin volume is bullish**. Volume is the confirmation, not the direction.

#### 4.4.2 Price Structure (Daily, from PAM)

The vote is the **Daily trend state** from the Price Action Model (§4.6), `current_read()["layer3_vote"]`:

| Daily state | Signal | Label (example) |
|-------------|--------|-----------------|
| BULL | **+1** | Daily BULL — last BOS_UP |
| BEAR | **−1** | Daily BEAR — last BOS_DN |
| BULL_PENDING / BEAR_PENDING | 0 | Daily BULL_PENDING — last CHOCH_UP |
| RANGE | 0 | Daily RANGE |

The label names the state and the last break (BOS = break of structure, continuing the trend; CHOCH = change of character, the first break against it). PENDING states vote 0 on purpose: a CHOCH is not a trend until a higher low holds and a new high closes, which is Playbook Step 1's "no trade on an unconfirmed reversal".

Only closed candles are used and a Daily candle counts once its last 4H bar (20:00 UTC) has closed, so the vote never changes in hindsight. The panel also draws the last four Daily swings (HH/HL/LH/LL) and shows the 4H state for context; the 4H state does not vote.

If the model is unavailable (Binance error, missing pandas) the vote becomes an error entry and the Layer 3 verdict is built from the remaining signals, exactly as for any other failed indicator.

This replaced a 10-candle counter of consecutive higher lows / lower highs on the 4H chart, which reacted to noise and had no notion of a trend persisting through a pullback.

#### 4.4.3 Momentum (Rate of Change)

On 4 h closes: `ROC6` spans 6 periods (24 h), `ROC14` spans 14 periods (56 h).

```
accelerating  ⟺  |ROC6| > |ROC14 / 2|
```

That is: is the *recent* rate of change outpacing the longer-run average rate? If short-term momentum is more than half the long-term move, the move is speeding up.

| Condition | Signal | Label |
|-----------|--------|-------|
| \|ROC6\| < 0.5 % | 0 | No Momentum |
| Positive + accelerating | **+1** | Bullish Momentum Building |
| Positive, not accelerating | 0 | Rally Slowing — Watch for Reversal |
| Negative + accelerating | **−1** | Bearish Momentum Building |
| Negative, not accelerating | 0 | Selling Slowing — Watch for Recovery |

Decelerating moves score **neutral, never directional** — a slowing rally is not a buy signal, and a slowing sell-off is not a short signal.

#### 4.4.4 Order Book Imbalance

Spot depth, top 20 levels each side, weighted by **notional** (`price × quantity`), not raw quantity:

| Bid share of total notional | Signal | Label |
|------------------------------|--------|-------|
| > 60 % | **+1** | Buy Pressure Dominant |
| 40–60 % | 0 | Balanced Order Book |
| < 40 % | **−1** | Sell Pressure Dominant |

This is the **weakest and most manipulable** signal in the system — spoofed walls appear and vanish — which is precisely why it is one vote of four rather than a standalone trigger. See §16.4.

#### 4.4.5 ATR(14) — Volatility Context

Mean True Range over the 14 most recent 4 h intervals (computed from the last 15 candles, so the newest, still-forming candle is included), expressed as a percentage of current price. **Signal is hard-coded to 0** — ATR never votes on direction. Its job is to calibrate distance: how much room a stop needs, and how far a target is in "normal moves".

| ATR % | Label | Flag shown |
|-------|-------|------------|
| < 1 % | Very Calm | 😴 Low Volatility — small moves |
| 1–2 % | Normal | — |
| 2–4 % | Elevated | — |
| ≥ 4 % | High Volatility | ⚡ High Volatility — expect wide swings |

ATR is the unit of measurement for the entire take-profit methodology in §6 — it converts "is this target realistic?" from an opinion into an arithmetic question.

#### 4.4.6 Layer 3 verdict

The four directional signals are summed into a score in `[−4, +4]`:

| Score | Verdict |
|-------|---------|
| ≥ +2 | **LONG SIGNAL** 🟢 |
| +1 | WEAK LONG 🟡 |
| 0 | NEUTRAL ⚪ |
| −1 | WEAK SHORT 🟡 |
| ≤ −2 | **SHORT SIGNAL** 🔴 |
| no data | UNKNOWN |

The verdict object also carries the raw `bullish` / `bearish` / `neutral` / `total` counts, so the UI can show *2 of 4 signals bullish* rather than only the headline.

### 4.5 The Master Summary Bar

The Master Summary collapses the three layer verdicts into a single alignment state. It is computed **identically in two places** — `_signal_snapshot()` in `web/app.py` (server, feeds the Tiered Signal System) and `updateMasterSummary()` in `index.html` (browser, feeds the display and the checklist).

```
l1_bull = L1 == FAVORABLE
l1_bear = L1 == UNFAVORABLE
l2_bear = L2 == CAUTION_LONG
l2_bull = L2 in (NEUTRAL, CAUTION_SHORT)
l3_bull = L3 in (LONG, WEAK_LONG)
l3_bear = L3 in (SHORT, WEAK_SHORT)

l1_bull and l2_bull and l3_bull        → 🟢 ALIGNED LONG   — All layers bullish
l1_bear and l2_bear and l3_bear        → 🔴 ALIGNED SHORT  — All layers bearish
l1_bull and l3_bull and not l2_bear    → 🟡 DEVELOPING     — Missing L2 confirmation
L1 in (MIXED, INSUFFICIENT_DATA)       → 🟡 MIXED          — Macro not fully clear
l2_bear or l3_bear                     → 🟠 CAUTION        — Check individual layers
otherwise                              → ⚪ WAIT           — Layers not aligned
```

Evaluation order matters: the two full-alignment cases are tested first, then `DEVELOPING`, then macro ambiguity, then the caution catch-all. `ALIGNED SHORT` requires all three layers bearish and is therefore rare by construction — which is intentional, since the system's bias is that shorting into an unfavourable macro backdrop still requires positioning and timing confirmation.

### 4.6 Price Action Model (PAM)

**Spec:** [`docs/PRICE_ACTION_MODEL.md`](docs/PRICE_ACTION_MODEL.md) — the source of truth; this section summarises it. **Code:** `core/price_action.py` (pure functions, no I/O). **Fetcher / route:** `_get_pam_data()` · `GET /api/pam/<symbol>` · 15m confirmation: `_pam_ltf()` · `GET /api/pam/<symbol>/ltf`.

> **2026-12 upgrade** (from the eight market-structure slide decks in the project): zones need displacement and an imbalance right at the origin, a touched (mitigated) zone is no longer an entry location, a second 4H setup type — the **sweep reversal** — sits beside the pullback trigger, unbroken **equal highs / lows** are targets, and a **15m confirmation entry** runs whenever price is at a 4H entry area. Details below and in spec §5, §6.1 and §13.

PAM turns the chart-reading steps of the trading playbook (Step 1 bias, Step 2 location, Step 3 trigger, Step 6 stop and target) into formulas, so setups are found without judgement on the chart. Playbook Step 4 (heatmap, long/short, Layer 1) and Step 7 (risk gate) stay manual and run on top of a PAM signal.

**Data.** Binance 4H klines, `limit=1000` (≈ 166 days): spot for the five tracked coins; spot or futures for Movers (§13A.5). The last kline is dropped while its close time is in the future: the no-repaint guarantee holds only for closed candles. Daily candles are resampled from the 4H series (UTC days). The coin's **own S/R** is passed in: its active price-alert targets (§13) plus its strong automatic levels from memory (§12); a coin the `sr_levels` job does not cover gets only its alert targets. Cached per market + symbol for 15 min, and never past the next 4H close. A coin with fewer than 60 closed 4H candles (a new listing) returns `{"status": "insufficient_history", "candles": n}` instead of an error; that answer is cached too, so Movers does not refetch it every minute.

**Structure.**
- *Swings:* an ATR zigzag (reversal ≥ 2 × ATR(14)) on Daily and 4H. Each swing is labelled against the previous one of its kind: HH / HL / LH / LL, or EQH / EQL within 0.1 × ATR (resting liquidity). A swing is usable only from the bar that confirmed it.
- *Breaks:* a close beyond the last unbroken swing. A wick beyond it without a close is a *sweep* (liquidity grab), not a break.
- *State:* BULL, BULL_PENDING, RANGE, BEAR_PENDING, BEAR. A break with the trend is a BOS; the first break against it is a CHOCH and moves the state to PENDING; the next break the new way confirms the new trend. A trend persists until an opposite break.
- *Zones:* a demand (supply) zone is created only by a BOS. Its **impulse candle** is the first candle after the swing with a body ≥ **0.8 × ATR** (displacement) that leaves an **open gap** ≥ 0.1 × ATR between the wicks of the candles before and after it; the zone is **that one 4H origin candle** — the last opposite candle before the impulse — from its wick (far edge) to its body (near edge): for demand its low to its body top, for supply its body bottom to its high (since 2026-12-19; before, it spanned the whole base). No such candle → no zone. **Daily zones are context only**: drawn and used as targets, never an entry location. It is touched (mitigated) when price returns into it and dies on a body close through it; *fresh* means no touch before the current pullback, and **only fresh zones count as an entry location**.

**Setup gates** (LONG shown; SHORT is the same rules on the mirrored series, which is tested):

| Gate | Rule |
|------|------|
| G1 Bias | Daily state = BULL |
| G2 Trigger | first 4H close back above the pullback's last lower high (internal fractal pivots) |
| G3 Location | pullback low inside a live, **fresh** 4H demand zone, or in the Daily discount band (0.50–0.886 retracement), or within 0.5 × ATR of your saved level |
| G4 Stop | stop = pullback low − 0.5 × ATR(4H); a stop tighter than 2 % is widened to 2 %; the distance must be **≤ 5 %** |
| G5 Reward | target = the **nearest** opposing level (Daily leg high, unbroken swing high, supply zone, your level, unbroken **equal highs** = resting liquidity) − 0.1 × ATR, else a measured move; R must be **≥ 3** |

Entry is the trigger close (`setup = "pullback"`, market order).

**Sweep reversal** (`setup = "sweep"`, spec §6.1): a 4H wick below the last unbroken 4H swing low that closes back above it; within 6 bars, without a lower low, a displacement candle (body ≥ 0.8 × ATR) leaving an open gap; and a close above the last 4H internal high before the sweep. Entry is a **limit order at the gap's near edge** (market if price already closed below it), stop under the sweep low − 0.5 × ATR, same targets and the same G1, G4 and G5 gates. When both setup types fire on the same bar and side, the pullback row is kept. A setup is a **SIGNAL** only when all five gates pass; otherwise it is **REJECTED** with the failed gates (e.g. `daily_bias=BULL_PENDING;stop_pct=6.10`). A 0–100 quality score (location, trigger-candle strength, liquidity sweep, reward, Daily trend efficiency) gives grade **A ≥ 70 · B 50–69 · C < 50**. The grade ranks signals; it never changes risk.

**Outputs.** `current_read()` → Daily and 4H state, last break of each, last four Daily swings, nearest live zones (4H and 1D) with touch counts, Layer 3 vote. `detect()` → every setup with type (`pullback` / `sweep`), order (`market` / `limit`), status, entry, stop, TP, stop %, R, TP source, score and failed gates. `ltf_confirm()` → the 15m confirmation per side (below). `/api/pam/<symbol>` returns the read plus the last 10 setups, each with its grade.

**Scenarios — "what could happen next?"** (spec §11). `scenarios()` looks at the last closed 4H bar and returns a `bull` and a `bear` scenario plus `lead`. Each side has one status:

| Status | Meaning |
|--------|---------|
| **ACTIVE** | A SIGNAL fired on one of the last 2 closed 4H bars (has a `score`) |
| **ARMED** | Daily is in that direction and price is **at** an entry area (touched in the last 6 bars and still within 1.5 × ATR_4H of it): a 4H close past `trigger` (the latest internal 4H high of the **current pullback**, for bull) is the signal. ARMED with a trigger always passes the stop and R gates; with no trigger yet, the pullback has not formed one |
| **NO_TRADE** | Price is at the area, but the projected trade fails stop 2–5 % or R ≥ 3; `reason` says which, e.g. `stop 130.7% (needs 2–5%)` |
| **WAITING** | Daily is in that direction but price is away from every entry area; `distance_pct` is how far the nearest area is. Entry and stop are **estimates** (area top, area bottom − 0.5 × ATR) |
| **BLOCKED** | Daily is not in that direction. `flip_level` is the Daily close that would change that: the latest unbroken Daily swing high (bull) or low (bear) |

Entry areas are live fresh 4H zones and your levels (the Daily discount band was dropped from scenarios on 2026-12-20: it is often 10–25 % wide and produced 20 %+ stops; it still counts for gate G3). Each scenario carries the area with its source, the trigger or estimated entry, stop and stop %, target and its source, R, and `viable` (stop 2–5 % and R ≥ 3 — the SIGNAL gates). `lead` is the side with the most advanced status (ACTIVE > ARMED > WAITING, viable first); never a NO_TRADE or BLOCKED side, so none when neither qualifies. Targets exit 0.1 × ATR before the opposing level, but never on the wrong side of the entry: if the haircut would cross it, the target is the level itself (R ≈ 0, so the trade fails) — the same rule in `detect()`. The bear side runs on the mirrored series, so it is the bull logic exactly (tested). `chart_data(bars=120)` adds what a chart needs: the last 120 candles, 4H and 1D swings with labels, BOS / CHoCH events with the broken level, the 2 nearest live zones per timeframe and kind, and the automatic `sr_levels`.

**Automatic support and resistance** (spec §12). `sr_levels(df4)` finds the strongest levels around the last closed 4H price from the candles it is given (no look-ahead):

1. *Touches:* every Daily swing (weight 2) and 4H swing (weight 1) from the zigzag is a touch at its price; its *reaction* is the move to the next opposite swing, in Daily ATR, capped at 3.
2. *Levels:* peaks of a Gaussian density over the touch prices (bandwidth 0.35 × Daily ATR), strongest first; each takes the unused touches within one bandwidth. Price = weighted mean of its touches; `low` / `high` = the touch range.
3. *Breaks:* Daily closes that cross the level after its first touch (ignoring closes within 0.1 × ATR). One cross after the last touch = *flipped*; two or more = spent, dropped.
4. *Score 0–100:* touches 35 + reaction 25 + recency 20 (60-day decay) + role flip 10 + clean 10.
5. *Selection:* within ±20 % of price, score ≥ 30, the 3 best per side. **Strong** = score ≥ 60.

Only **strong** levels reach the setup logic (location, targets, scenarios); weaker ones are drawn on charts only. `chart_data()` returns all selected levels as `sr_levels` (price, role, score, strong, touches, last touch, status, distance %). The levels are point-in-time: the server refreshes them from the latest candles (§12), so a historic backtest must recompute them at each bar.

**Zone-to-zone trades** (spec §14, added 2026-12-20). Buy a fresh 4H demand zone (limit at its top), stop under it (2–5 %), sell at the **nearest** level above (supply zone, unbroken swing high, equal highs, your level), R ≥ 3 — in **any** Daily trend, labelled *with trend* / *counter-trend* / *no clear trend*; the mirror for selling supply. Statuses `AT_ZONE`, `NO_TRADE`, `WAITING`, `NONE`. Shown on Movers (a *Zone* button, *Zone buy / sell* cards and a list chip; Paper buy / sell fills in its numbers). No Telegram, not a SIGNAL.

**15m confirmation entry** (spec §13). When a 4H side is **ARMED** or **NO_TRADE** — price at a fresh entry area — `ltf_confirm()` drops to closed 15m candles: it waits for a 15m tap of the area, then for 15m to break structure in the trend direction (CHOCH / BOS on 15m swings of 2 × ATR_15m). Then entry = a limit at the top of the new 15m demand zone (else the shift candle's close), stop = the new 15m low − 0.5 × ATR_15m, **never tighter than 2 %** (widened to 2 % so Risk Management sizing holds), target = the same nearest 4H / 1D opposing level, gates stop ≤ 5 % and R ≥ 3. Statuses: `OFF`, `WAITING_TAP`, `WAITING_SHIFT` (with the 15m `shift_level` to close beyond), `CONFIRMED`, `NO_TRADE` (with `reason`), `FAILED` (a 15m close through the area first). 15m candles are fetched only for a coin with a side at an area (cache 5 min, never past the next 15m close).

**Where it is used.**
1. **Layer 3 structure vote** (§4.4.2).
2. **Price Action card** on the Signals tab, per coin: Daily and 4H state with the last break, the last four Daily swings, the nearest live zones with touches, the latest setup with its type, status and failed gates in plain English, and a **15m confirmation** block for any side at an entry area.
3. **Telegram** — one message per new SIGNAL, 2 min after each 4H close, and one per new 15m confirmation, 1 min after each 15m close (§11.3).
4. **Movers** — setup chips for every listed coin and a detail panel with a chart, the two scenarios and the Mover Events history (§13A.5). Uses `scenarios()` and `chart_data()`; never alerts.
5. **Charts** — automatic levels are drawn on the Movers and Signals charts and listed as the nearest S/R (§12). They are not alerted.

The Tiered Signal System (§5) still uses its six criteria; PAM is not one of them yet (Roadmap §17).

**Validation status.** Mechanics are tested (`tests/test_pam.py`; the 2026-12 rules in `tests/test_pam_upgrade.py` and `tests/test_pam_upgrade_api.py` — zones carry displacement and the origin gap, zone creation never looks ahead, zone signals use fresh zones only, sweep rows sit inside the gates with the stop beyond the swept level, one row per bar and side, 15m CONFIRMED trades pass the gates, do not repaint when later 15m candles arrive, mirror exactly, and never have a stop tighter than 2 %): no repaint at three cut points, LONG/SHORT symmetry, every signal inside the gates, losses never worse than −1R; for scenarios, bear = bull on the mirrored series, ACTIVE ⟺ a real SIGNAL on the last 2 bars, BLOCKED ⟹ Daily not in that direction, stops and targets on the correct side; for automatic S/R, a 100–120 range yields strong levels at both ends, roles and scores mirror on the inverted series, and bounds, counts and the ±20 % window hold. That is on **simulated** prices only. There is **no evidence of edge yet**: the structural settings (swing size, discount band, imbalance size) are starting values until a real-data backtest. Expect few signals — the 2–5 % stop and 3R-to-the-nearest-level rules are strict by design.

---

## 5. The Tiered Signal System

The four panels above describe the market. The **Tiered Signal System** decides when that description is worth waking someone up for. It runs server-side, unattended, once per hour, for all five symbols, and is the only part of the system that reaches out to the user rather than waiting to be looked at.

**Module:** `core/signal_evaluator.py`. **State:** `signal_state` table. **Config:** `signal_config` table.

### 5.1 The six criteria

Each criterion is evaluated **twice and symmetrically** — once assuming LONG, once assuming SHORT — producing two independent scores out of 6.

| # | Criterion | LONG confirms when | SHORT confirms when |
|---|-----------|--------------------|---------------------|
| 1 | **Master Summary** | `ALIGNED LONG`, or `DEVELOPING` with L3 in (LONG, WEAK_LONG) | `ALIGNED SHORT`, or `CAUTION` with L3 in (SHORT, WEAK_SHORT) |
| 2 | **L2 Crowding** (contrarian) | Global **short** % > 65 | Global **long** % > 65 |
| 3 | **Position Ratio Divergence** | Significance `significant` **and** `longs_larger_than_headcount` | Significance `significant` **and** `shorts_larger_than_headcount` |
| 4 | **OI Trend** | Last *N* consecutive Layer 2 snapshots all labelled "Strong — New Money Entering" | Last *N* all labelled "Exhaustion — Longs Closing" or "Exhaustion — Low Conviction" |
| 5 | **Market Mechanics** | Taker buy % > 55 **OR** volume label contains "Spot Dominant" | Taker sell % > 55 **OR** volume label contains "Futures Dominant" |
| 6 | **Liquidation Proximity** | Cluster **above** price within threshold % | Cluster **below** price within threshold % |

Notes on the design:

- **Criterion 2 is deliberately contrarian.** Crowded shorts confirm a *long*. This is the same logic as the funding read: crowding is fuel, not direction.
- **Criterion 4 is the only one with memory.** It reads the last *N* Layer 2 snapshots back out of `signal_history` (default N = 2, i.e. two consecutive hourly cycles) and requires **all** of them to carry a matching OI label. A single hour of favourable OI does not count; the trend must persist. This is the mechanism that prevents one noisy reading from tipping a tier.
- **Criterion 5 uses OR, not AND.** Either aggression (taker) or capital type (spot/futures) confirming is enough — they are alternative views of the same question.
- **Criterion 6 depends on manual data.** Liquidation clusters have no free API; the trader enters them per coin. Distance is measured against the current price from the Layer 3 cache:
  ```
  distance_pct = |cluster − current_price| / current_price × 100
  confirms     ⟺ distance_pct ≤ liq_proximity_pct    (default 3 %, UI-settable up to 50 %)
  ```

### 5.2 Direction selection and tier classification

```python
if long_count >= short_count and long_count >= 3:   direction = LONG
elif short_count > long_count and short_count >= 3: direction = SHORT
else:                                               # neither side reaches 3
    direction = LONG if long_count >= short_count else SHORT
    confirmed = max(long_count, short_count)
```

Ties resolve to LONG. The final tier then applies a veto:

```
contradicted ⟺ (direction == SHORT and master == "ALIGNED LONG")
            or (direction == LONG  and master == "ALIGNED SHORT")

confirmed >= 5 and not contradicted   → STRONG      🔴
confirmed >= 3                        → DEVELOPING  🟡
otherwise                             → NONE        (direction forced to NONE)
```

The contradiction veto is narrow by design: it only blocks promotion to `STRONG` when the Master Summary is in **full** opposing alignment. A `CAUTION` or `MIXED` master does not veto — those states already mean "unclear", and blocking on them would make `STRONG` unreachable in exactly the choppy conditions where a 5-of-6 confluence is most informative.

### 5.3 Notification state machine

State per symbol lives in `signal_state`: current `tier`, `direction`, both counts, the full `criteria_detail` map, `entered_tier_at` (reset only when the tier actually changes, so "in STRONG since 14:00" is meaningful), `last_evaluated_at`, and `last_notified_tier`.

```python
should_notify = (
    new_tier == "STRONG"
    or (new_tier == "DEVELOPING" and prev_notified_tier != "DEVELOPING")
)
```

- **`DEVELOPING` fires once** on entry and stays quiet while it persists.
- **`STRONG` fires on every hourly evaluation** for as long as it holds. This is intentional for a 5-of-6 confluence but means a sustained STRONG state produces an hourly message — see §16.3.
- If `telegram_enabled` is false, the state is still marked notified so the queue does not back up and then flood when alerts are re-enabled.

### 5.4 Configuration

Stored in `signal_config`, editable from the dashboard (`/api/signal_config`), allow-listed server-side:

| Key | Default | Effect |
|-----|---------|--------|
| `liq_proximity_pct` | 3.0 | Criterion 6 distance threshold (UI range up to 50 %) |
| `oi_consecutive_cycles` | 2 | Criterion 4 required consecutive matching snapshots |
| `telegram_enabled` | true | Master switch for outbound alerts |
| `tp_achievability_in_msg` | true | Whether alerts include the TP achievability block |

---

## 6. The Pre-Trade Checklist & Take-Profit Methodology

> **Removed from the UI on 2026-12-14.** The Checklist tab, its JavaScript and CSS are gone; this section documents what it did. The backend is **kept but unused**, so the data is preserved and the change is reversible: the `/api/checklist*` routes, `checklist_state` and its helpers in `core/db.py` remain, each marked `# UNUSED: Checklist tab removed from UI 2026-12-14`.
>
> One consequence: `_load_tp_state()` still feeds the Telegram tier message's TP-achievability block (§11.2). With nothing writing to `checklist_state` any more, alerts keep using the **last TP each coin saved** before the removal. Turning off `tp_achievability_in_msg` in the signal config removes that block.

The Checklist tab converts a market read into a written plan. Its central idea is that a take-profit target should be **derived from market structure, then separately tested against the trader's own intention** — and the two answers compared rather than blended.

### 6.1 Direction and entry

Direction (long/short) is selected per coin and persisted in `checklist_state`. Every calculation below mirrors symmetrically: for a short, "above" becomes "below", targets sit under the entry, and the stop sits above it.

Entry price defaults to the live Layer 3 price and can be overridden manually.

### 6.2 Scenario 1 — What the market is offering

Three target levels are derived from ATR and liquidation-cluster geometry. In the plain-English AI voice these are explained through a **fish-market analogy** — the small fish always in stock, the medium fish probably in stock today, the big fish only on a good day.

| Level | Derivation (long side) | Meaning |
|-------|------------------------|---------|
| **Minimum** | `entry × (1 + ATR%)` — 1× ATR | One normal candle's range. Nearly always reachable. |
| **Target** | Nearest cluster above `× 0.995`, or `entry × (1 + 2.5 × ATR%)` if no cluster entered | The realistic objective. Liquidation clusters are where forced liquidity sits, so price is *magnetically* drawn toward them; the 0.5 % haircut books profit just in front of the crowd. |
| **Stretch** | Second cluster above `× 0.995`, or `entry × (1 + 4 × ATR%)` | Strong-trend objective. Possible, not expected. |

When no cluster is entered, the card explicitly says so and prompts the user to add one for a more accurate target — the ATR-derived fallback is labelled as an estimate rather than presented as equivalent.

### 6.3 Scenario 2 — Is *your* target achievable?

The trader types the percentage they *want*. Three independent checks run:

| Check | Green | Yellow | Red |
|-------|-------|--------|-----|
| **Cluster** | Target sits within the nearest cluster distance — there is a liquidity pool to fuel the move | No cluster at that level | — |
| **ATR multiple** | ≤ 2× ATR — comfortably achievable | 2–4× — possible, needs a strong move | > 4× — very unlikely without a major catalyst |
| **Momentum** | Layer 3 verdict supports the direction | Layer 3 NEUTRAL | Layer 3 opposes the direction |

| Greens | Verdict |
|--------|---------|
| 3 | ✅ **Achievable** — cluster, volatility and momentum all support this target |
| 2 | 🟡 **Possible but not ideal** |
| 1 | ⚠️ **A stretch** — consider the Market Target instead |
| 0 | ❌ **Unlikely** — the market is offering *X %*; consider accepting that instead |

The zero-green message names the Scenario 1 Target explicitly. The system's opinion is not "no" — it is "here is the number the data supports".

### 6.4 Agreement analysis

The two scenarios are then compared, which is the step that makes the design worth having:

```
diff = desired_pct − |scenario1_target_pct|

|diff| ≤ 0.5 pts          → ✅ ALIGNED — your target matches what the market is offering
diff < −0.5               → 🟡 CONSERVATIVE — safe, but possibly leaving profit on the table
diff > 0.5, greens ≥ 2    → 🟡 AMBITIOUS BUT SUPPORTED — above average, but the data backs it
diff > 0.5, greens < 2    → 🟠 TARGET LIKELY TOO HIGH — consider scaling back expectations
```

Note the symmetry: the system flags a target that is too **conservative** as readily as one that is too greedy. Under-targeting is treated as an error, not as prudence.

### 6.5 Confirmed TP, stop, size, and risk/reward

The trader commits to one number — from Scenario 1 (one click per level), from Scenario 2, or typed manually. The source is recorded (`Market Target (Scenario 1)`, `Your 4.20% Target (Scenario 2)`, or `Manual entry`) and travels with the plan into the AI context and the database.

```
risk %   = (entry − stop) / entry × 100          (long; inverted for short)
reward % = (tp − entry)   / entry × 100          (long; inverted for short)
R:R      = 1 : reward / risk
```

With position size entered, risk and reward are also shown in **dollars**, which is the number that actually governs behaviour under stress.

### 6.6 The five checks

A progress bar tracks five gates:

1. **Signal alignment acknowledged** — an explicit checkbox. When the Master Summary reads `WAIT`, the label changes to a warning and the row highlights: *"⚠️ All layers show WAIT — no alignment detected. I understand this is a low-confidence setup and choose to proceed anyway."* The system never blocks the trade; it makes proceeding a deliberate, recorded act.
2. **Entry price set** (> 0)
3. **Take profit set** — and on the correct side of entry for the chosen direction
4. **Stop loss set** — and on the correct side of entry
5. **Position size set** (> 0)

Checks 3 and 4 are validated for *direction coherence*, not merely for presence: a "take profit" below entry on a long is rejected as an input error.

*(Historical.)* The plan was debounced (600 ms) and synced to the server via `/api/checklist/tp-plan`, so the background evaluator can read the trader's confirmed TP when composing Telegram alerts — this is how §11's achievability block knows what target to test.

---

## 7. The AI Analysis Layer

**Route:** `POST /api/ai/analysis` · **Model:** `claude-sonnet-4-6` · **Max tokens:** 1300

**Location:** the collapsible **🤖 AI MARKET ANALYSIS** panel at the bottom of the Signals tab. Generate is always available. It used to be locked until the five checklist items were complete; that gate went with the Checklist tab.

The route serialises the full dashboard state into a structured plain-text brief: current price, master verdict, every Layer 1 indicator with value and label, Layer 2 positioning with liquidation clusters, Layer 3 with every indicator (the structure line is the PAM Daily state) and ATR volatility, and — when present — a take-profit plan. Since the Checklist's removal the browser no longer sends `pre_trade_plan`, so the brief carries no TP plan and the TP addendum (§7.2) does not fire; the route still accepts both if a future UI sends them.

### 7.1 Two voices

| Style | Section headers |
|-------|-----------------|
| **Professional** | `WHAT THE MARKET IS DOING` → `THE KEY TENSION` → `PROFESSIONAL ASSESSMENT` → `SUGGESTION` (LONG / SHORT / WAIT) |
| **Plain English** | `WHAT'S HAPPENING RIGHT NOW` → `WHAT'S PULLING IN DIFFERENT DIRECTIONS` → `WHAT AN EXPERIENCED TRADER WOULD THINK` → `IS YOUR PLAN GOOD?` (BUY / SELL / WAIT) |

Both prompts impose the same discipline: reference the specific numbers in front of you; no vague statements; state conviction level explicitly; and if the verdict is WAIT, name exactly what must change and which signal to watch. Both are required to end with the identical disclaimer line:

> ⚠️ This is analytical context to support your own decision — not financial advice. You make the final call.

**"The Key Tension" is the structurally important section.** The system is built so layers can disagree, and the prompt forces the model to surface the disagreement rather than average it away.

Both prompts ask, for a LONG / SHORT call, how much room the stop needs, using the ATR data provided.

### 7.2 Conditional addendum

One addendum is appended to the system prompt only when its data is present:

- **TP addendum** — adds a fifth section, `PLAN VALIDATION`, comparing the trader's confirmed TP against the market's target: aligned within 0.5 % (confirm they are reading the market correctly), higher (greed or momentum-justified stretch — reference the ATR multiple and L3 verdict), or lower (appropriately conservative or leaving profit behind). In the plain voice, the same analysis is rendered through the fish-market analogy with an explicit availability verdict.

### 7.3 Client-side rendering

Responses are parsed by a hand-rolled Markdown renderer (`aiMd` / `renderAiResponse`) that maps the known `## HEADERS` into styled sections. All content is HTML-escaped before insertion.

---

## 8. Data Layer

**Engine:** SQLite, WAL journal mode · **File:** `data/infinity.db` (git-ignored) · **Module:** `core/db.py` (single point of DB access)

### 8.1 Schema

| Table | Key | Purpose |
|-------|-----|---------|
| `layer1_manual` | `field_key` | Layer 1 manual cards (global). Values stored as JSON blobs. |
| `liquidation_clusters` | `symbol` | Cluster above / below price, per coin. Feeds criterion 6 and the TP methodology. |
| `liq24h_manual` | `symbol` | 24 h long/short liquidation totals. |
| `exchange_flow_manual` | `symbol` | Net flow direction, size, notes. |
| `whale_orders` | `id` | Whale order watchlist — price, size, direction, status, notes. |
| `checklist_state` | `symbol` | Direction, TP %, entry, stop, position size. |
| `position_ratio_manual` | `symbol` | Manual fallback for the position ratio. |
| `signal_history` | auto id | Layer 1/2/3 periodic snapshots, indexed `(symbol, layer, recorded_at)`. |
| `signal_state` | `symbol` | Tier, direction, both counts, criteria detail JSON, timestamps, last notified tier. |
| `signal_config` | `config_key` | Signal system configuration, JSON values, merged over defaults on read. |
| `price_alerts` | auto id | Price Alerts: coin, market (spot/futures), target price, band, status and per-stage send receipts. One row per target, several per coin allowed (§13.2). |
| `mover_events` | auto id, unique `(symbol, market, detected_at)` | Big 24h gainers/losers, live and backfilled (§13B). Timestamps are epoch ms. |
| `mover_outcomes` | `(event_id, horizon)` | Price, return, max up/down 1h → 7d after each mover event (§13B). |
| `mover_backfill_progress` | `(symbol, market)` | Symbols the backfill script has finished — its resume marker. |
| `pam_signals` | `(symbol, bar_time, side)` | PAM SIGNALs handled by the Telegram jobs (§11.3): grade, score, entry, stop, TP, stop %, R, TP source, `sent_at` (epoch ms), `sent` (0 = recorded while Telegram alerts were off), `setup` (`pullback` / `sweep` / `ltf`) and `order_type` (`market` / `limit`). For a 15m confirmation `bar_time` is the 15m shift candle and `grade` is `-`. The two newer columns are added to an existing database at start-up (`_add_missing_columns`). |
| `paper_trades` | `id` | Paper trades: order, sizing, status, fill and exit, R, P&L, warnings and the system snapshot at placement (§13C.7). |
| `paper_events` | `id` | Placed / fill / close / expire / cancel / edit history per paper trade. |
| `paper_config` | `config_key` | Paper settings: starting equity, current run, Telegram, limit expiry. |
| `drawings` | `id` | Your chart drawings (zone, level, trend, note) per coin and market, with the price when drawn and your right / wrong mark (§13A.8). |
| `manual_events` | `id` | Events you add to the Upcoming events list: title, time (UTC), coin, impact, note (§13A.7). |

Every table except the mover, paper and `pam_signals` tables carries `updated_at` in ISO-8601 UTC (`%Y-%m-%dT%H:%M:%SZ`). Timestamps are the basis of every staleness badge in the UI.

### 8.2 Concurrency and safety

- **WAL mode** allows the scheduler thread to write while request threads read.
- **Connection per operation** via the `_conn()` context manager — commit on success, rollback on exception, close in `finally`. No shared connection, no cross-thread cursor.
- **Idempotent writes** — every write is an `INSERT … ON CONFLICT DO UPDATE` upsert (or `INSERT OR IGNORE` for whale orders), so a retried or duplicated call cannot corrupt state.
- **Config reads merge over defaults**, so a new config key ships with a working default without a migration.
- **JSON decode failures are swallowed per row**, not per query — one malformed snapshot cannot take out a whole history read.

### 8.3 Migration from flat files

Earlier versions persisted to flat JSON (`signal_history.json`, `signal_state.json`, `signal_config.json`, `checklist_tp.json`). `_migrate_flat_files_to_db()` runs once at boot, before the recorder and evaluator are constructed: each file, if present and not already migrated, is read into its table and then renamed, so the migration is self-disarming and safe to run on every start.

### 8.4 Retention

`signal_history` is pruned to **90 days** (`SignalRecorder.RETENTION_DAYS`), executed as part of the Layer 1 recording job — cleanup rides the lowest-frequency job rather than running on its own timer.

---

## 9. Scheduling, Caching & Refresh Cadence

### 9.1 Cache TTLs

| Layer | TTL | Rationale |
|-------|-----|-----------|
| Layer 1 | 900 s (15 min) | Macro moves in days. FRED is daily/monthly data. |
| Layer 2 | 300 s (5 min) | Binance refreshes funding/OI/long-short hourly; 5 min is already oversampling. |
| Market Mechanics | 300 s (5 min) | **Deliberately matched to Layer 2** so recorded snapshots pair correctly. |
| Layer 3 | 120 s (2 min) | Entry timing decays fastest; order book is near-real-time. |
| Movers | 60 s, per market | The all-symbols 24hr ticker costs 80 request weight; one cached copy serves every `limit` / `min_vol` combination (§13A). |
| PAM | 900 s (15 min), per market + symbol, **and** never past the next 4H close | Only closed 4H candles are used, so data changes once per close; expiring at the close lets the Layer 3 vote and the 00:02 alert job see the new candle at once. Each computed result (full read, Movers chip, Movers chart, `/api/sr`) is reused until the candles or the coin's saved levels change. New listings are cached as `insufficient_history`. Stale entries are pruned once the cache holds 300 coins. |

Caches are per-symbol dicts of `{"data": …, "ts": …}` checked against `time.time()` on every read (PAM keeps its candles and results under `(market, symbol)`). Errors are never cached.

### 9.2 Background jobs

| Job | Schedule | Work |
|-----|----------|------|
| `record_l1` | Every 6 h | Snapshot Layer 1 → `signal_history`; prune records older than 90 days |
| `record_l2` | Every 1 h | Per symbol: snapshot Layer 2 + Mechanics + Master Summary → then **evaluate tier and notify** |
| `record_l3` | Cron, 00:00 UTC | Per symbol: snapshot Layer 3 — one daily structural datapoint |
| `mover_detect` | Every 15 min | Record new ≥ threshold 24h movers on spot + futures (§13B.2) |
| `mover_outcomes` | Every 30 min | Fill due 1h/4h/24h/3d/7d outcomes, ≤ 100 per run (§13B.3) |
| `check_levels` | Every 60 s | Price alerts (§13): one batched price call per market in use (spot / futures), 1m windows for wick detection, then the check. Nothing active → no requests |
| `pam_signals` | Cron, 00:02 / 04:02 / … UTC (2 min after each 4H close) | For the five coins: run PAM and send each new SIGNAL to Telegram once (§11.3) |
| `bos_alerts` | Cron, 00:04 / 04:04 / … UTC (4 min after each 4H close) | One Telegram message per new break of structure (BOS, not CHoCH) on closed 4H and Daily candles, for the five coins and every coin with an active price alert that trades on spot. Sent breaks are kept in the `bos_alerts` table; one older than 6 h is never sent |
| `pam_ltf` | Cron, minute 1 / 16 / 31 / 46 (1 min after each 15m close) | For the five coins: 15m confirmation of any side at a 4H entry area; send each new CONFIRMED entry once (§11.3) |
| `sr_levels` | Cron, 00:03 / 04:03 / … UTC (3 min after each 4H close) | Recompute automatic S/R (in memory) for the five dashboard coins and every coin with an active price alert (§12) |
| `sr_levels_boot` | Once, 90 s after start | The same refresh, so levels exist before the first 4H close |
| `paper` | Every minute at :05 s | Replay new closed 1m candles for pending and open paper trades: fills, exits, expiries, Telegram (§13C.5) |

The recording cadence is matched to the **information rate of the underlying data**, not to what the API would tolerate. Layer 3 records once daily because an order-book snapshot from six hours ago is noise in a history table — it is useful live and worthless historically.

Tier evaluation is **piggybacked on the Layer 2 job** rather than run on its own timer, which guarantees the evaluator always sees the freshest positioning data and that criterion 4's consecutive-cycle counting aligns exactly with the snapshot cadence it reads.

### 9.3 Client refresh

| What | Interval |
|------|----------|
| Layer 2 | 5 min |
| Layer 1 | 15 min |
| Layer 3 and the Price Action card | 2 min |
| Signal History | 5 min |
| Signal State | 5 min |
| Layer 1 "last updated" label | 1 min |
| Movers | 60 s, only while the Movers tab (Live view) is shown and the browser tab is visible |
| Movers setup chips | Once per coin per 4H candle: a chip is kept until 2 min after the next 4H close; failed coins retry after 5 min. Each 60 s refresh only asks for coins it has not got yet (§13A.5) |
| Paper tab | 30 s, only while the Paper tab is shown |
| Return / focus | When the page becomes visible or the window gains focus, the active tab refreshes at once if its data is older than 60 s. The ↻ button in the header forces it. |

Client intervals mirror server TTLs so a poll generally lands on fresh data rather than re-serving a cached response.

---

## 10. HTTP API Surface

### Pages
| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | The dashboard SPA |
| `/manifest.webmanifest` | GET | Web app manifest for the iPhone home-screen app (§14.2a) |

### Live signals
| Route | Method | Description |
|-------|--------|-------------|
| `/api/layer1` | GET | Macro environment (global), 7 indicators + verdict |
| `/api/layer2/<symbol>` | GET | Positioning: funding, OI, long/short, position ratio + verdict |
| `/api/layer3/<symbol>` | GET | Timing: volume, structure (PAM Daily state), momentum, order book, ATR + verdict + price |
| `/api/pam/<symbol>` | GET | Price Action Model: `current_read()` + last 10 setups (signals and rejections) with grades; the coin's saved levels are passed in. `symbol` may omit `USDT`. Errors return `{"status": "error", "message"}` with HTTP 200 (§4.6) |
| `/api/sr/<symbol>` | GET | Automatic S/R: `{status, symbol, market, candles, …, sr_levels}`; `?market=spot\|futures`. Shares the PAM cache; new listings return `insufficient_history` (§4.6) |
| `/api/pam/<symbol>/ltf` | GET | 4H scenario status per side and the 15m confirmation (`ltf.bull` / `ltf.bear`, `null` when that side is not at an entry area; 15m candles fetched only then) |
| `/api/pam/signals` | GET | PAM SIGNALs handled by the Telegram job, newest first (≤ 50); `?symbol=` filters |
| `/api/market_mechanics/<symbol>` | GET | Taker ratio, spot/futures volume ratio |
| `/api/movers` | GET | Top 24h gainers / losers on Binance; `?market=spot\|futures&limit=20&min_vol=5000000&universe=crypto\|stocks` (§13A) |
| `/api/movers/stats` | GET | Mover-event outcome stats per horizon and bucket (§13B.5) |
| `/api/movers/events` | GET | Latest mover events with their outcomes; same filters + `limit` (≤ 200) |
| `/api/movers/pam` | GET | PAM setup chips: `?market=spot\|futures&symbols=AAAUSDT,BBBUSDT` (≤ 50) → `{symbol: {status, daily_state, bull, bear, lead}}`. 400 on a bad market, no symbols or > 50 (§13A.5) |
| `/api/movers/pam/<symbol>` | GET | Movers detail panel: `chart_data()` for 120 4H bars, the coin's `manual_levels` (its active alert targets) and a Mover Events `history` block; `?market=spot\|futures&change_pct=…` (§13A.5) |
| `/api/pam/<symbol>/liquidity` | GET | Where the money sits, chart context only (`core/liquidity.py`): volume by price over 20 days of closed 1h candles (each candle's volume spread evenly over its range, so an estimate) with the busiest price and the 70 % value area, and likely stop areas: 4H / Daily swing highs above and lows below price that nothing has traded through since. `?market=`; cached 15 min. Feeds no layer, setup, score or alert |

### History, state and configuration
| Route | Method | Description |
|-------|--------|-------------|
| `/api/signal_history/<symbol>` | GET | `?days=N` (clamped 1–21), all three layers |
| `/api/signal_state` | GET | Current tier state for all symbols |
| `/api/signal_state/evaluate` | POST | Force immediate evaluation of all symbols |
| `/api/signal_config` | GET / POST | Read / update allow-listed config keys |

### Checklist — UNUSED since 2026-12-14 (kept, see §6)
| Route | Method | Description |
|-------|--------|-------------|
| `/api/checklist/<symbol>` | GET / POST | Per-coin checklist state |
| `/api/checklist` | GET | All coins |
| `/api/checklist/tp` | GET / POST | Saved TP state per coin |
| `/api/checklist/tp-plan` | POST | Full pre-trade plan; extracts and persists confirmed TP % |

### Manual data
| Route | Method | Description |
|-------|--------|-------------|
| `/api/manual/layer1` | GET / POST | Layer 1 manual fields (global) |
| `/api/manual/liquidation-clusters[/<symbol>]` | GET / POST | Clusters above/below price |
| `/api/manual/liq24h[/<symbol>]` | GET / POST | 24 h liquidation totals |
| `/api/manual/exchange-flow[/<symbol>]` | GET / POST | Exchange net flow |
| `/api/manual/whale-orders[/<symbol>[/<id>]]` | GET / POST / PUT / DELETE | Whale order watchlist |
| `/api/manual/position-ratio[/<symbol>]` | GET / POST | Position ratio manual fallback |

### Price alerts
| Route | Method | Description |
|-------|--------|-------------|
| `/api/price-alerts` | GET | All alerts; `?status=` filters (§13.6) |
| `/api/telegram/test` | POST | Send a test Telegram message |
| `/api/movers/quotes` | GET | Price and 24h % for any pair, or every base for the coin search (§13.6) |
| `/api/price-alerts` | POST | Create a target-price alert |
| `/api/price-alerts/<id>` | PUT / DELETE | Edit (re-arms on a new target) / remove |

### Paper trading
| Route | Method | Description |
|-------|--------|-------------|
| `/api/paper/preview` | POST | Size an order and list its warnings without placing it |
| `/api/paper/orders` | POST | Place a market or limit paper order (201) |
| `/api/paper/trades` | GET | Trades; `?status=`, `?run=<id>\|current\|all` (default all), `?symbol=`, `?live=1` adds live R / P&L to open trades |
| `/api/paper/trades/<id>` | GET | One trade with its events |
| `/api/paper/trades/<id>/close` | POST | Close an open trade at the current price (after replaying candles) |
| `/api/paper/trades/<id>/cancel` | POST | Cancel a pending order |
| `/api/paper/trades/<id>/edit` | POST | Change stop / target (§13C.5) |
| `/api/paper/stats` | GET | Run statistics and groups; `?run=` |
| `/api/paper/config` | GET / POST | Telegram, limit expiry, starting equity |
| `/api/paper/reset` | POST | Start a new run |
| `/api/paper/export.csv` | GET | All trades of a run as CSV; `?run=` |

Errors return `{"ok": false, "error"}` with 400 (bad order), 404, 409 (wrong status) or 502 (no price from Binance).

### AI, settings and operations
| Route | Method | Description |
|-------|--------|-------------|
| `/api/ai/analysis` | POST | Generate narrative analysis via Claude |
| `/api/settings` | GET / POST | Read masked / set Anthropic API key (persists to `.env`, applies live) |
| `/deploy` | POST | Deploy webhook — requires matching `X-Deploy-Token` header |

---

## 11. Telegram Alerting

Alerts are sent to every chat ID in `TELEGRAM_CHAT_ID` (comma-separated list supported), Markdown-formatted, 10 s timeout, with per-chat failure isolation — one bad chat ID does not suppress the others.

### 11.1 Message anatomy

```
🔴 *BTC — STRONG SHORT SIGNAL*

*Criteria confirmed:*
  ✅ Master Summary
  ✅ L2 Crowd Positioning
  ✅ Position Ratio Divergence
  ✅ OI Trend
  ❌ Market Mechanics
  ✅ Liquidation Proximity

*TP Achievability* (saved target: -3.5%)
  L3 supports direction: ✅
  ATR multiple: 1.8× ✅
  Within cluster: ✅
  *Rating: ACHIEVABLE*

_📉 Open dashboard to review full breakdown_
```

All six criteria are always listed — the ones that **did not** fire are as informative as the ones that did, and hiding them would turn a 5-of-6 and a 6-of-6 into the same message.

### 11.2 TP achievability in alerts

When the trader has a saved TP for that coin, the alert runs `_tp_achievability_check()` — the server-side mirror of the Scenario 2 logic from §6.3 — against live Layer 3 and cluster data:

| Greens | Rating |
|--------|--------|
| 3 | ACHIEVABLE |
| 2 | POSSIBLE BUT NOT IDEAL |
| 1 | A STRETCH |
| 0 | UNLIKELY |

When the rating is "a stretch" or "unlikely" and cluster data exists, the message appends a **cluster-based realistic target** — it does not just reject the plan, it proposes the number the data supports. If no TP is saved for the coin, the block is simply left out (§16.8).

### 11.3 Price Action (PAM) signals

The `pam_signals` job (§9.2) runs 2 minutes after every 4H close. For each of the five coins it reads `/api/pam` data and sends **one message per new SIGNAL**:

```
🟢 *PAM SIGNAL — BTC LONG*  (Grade A, score 72)
4H close 2026-12-14 08:00 UTC

Entry: $90,000
Stop: $88,000  (−2.22%)
TP: $99,000  (nearest level)
R: 4.5

Thesis checks: ✓ zone (fresh) · ✗ discount · ✗ your S/R level · ✓ liquidity sweep

Before entering:
• Playbook Step 4 — liquidation heatmap, long/short ratio, Layer 1
• Playbook Step 7 — risk gate
```

- **"New"** means not already in `pam_signals` (key: symbol + trigger bar time + side) and the trigger bar closed within the last **12 hours**. The age limit stops a first run after a deploy from sending every older signal still in view.
- A **failed send is not recorded**, so the next run retries it while it is still under 12 hours old.
- The **"Telegram notifications enabled"** switch (Signal Status ⚙ Config) applies. While it is off, a signal is recorded with `sent = 0`, so it is not sent late when the switch is turned back on.
- **Thesis checks** are the location and quality checks that did not decide the signal but describe it; a ✗ is information, not a failed gate.
- Each coin is isolated: one failing fetch does not stop the others.
- The second line names the setup: *Pullback trigger* or *Liquidity sweep reversal*. A sweep entry reads `Entry: $… (limit at the imbalance, valid 24h)`.

**15m confirmations.** The `pam_ltf` job (§9.2) runs 1 minute after every 15m close and sends one message per new `CONFIRMED` 15m entry (spec §13):

```
🟢 *PAM 15m CONFIRMATION — BTC LONG*
4H area tapped, 15m broke structure · 2026-12-18 14:15 UTC

Entry: $90,000  (limit at the new 15m zone)
Stop: $88,200  (−2.00%)  widened to the 2% minimum
TP: $97,000  (daily swing high)
R: 3.9
```

Key: symbol + 15m shift candle time + side, stored with `setup = 'ltf'`. Only confirmations from the last **2 hours** are sent; failed sends are retried and the Telegram switch applies, as for 4H signals.

---

## 12. Automatic support / resistance levels

> **Changed 2026-12-19.** The Resistance / Support **Level Alerts** feature
> (`core/level_watcher.py`, `data/resistance_levels.json`, the `/api/levels*`
> routes and the Signals-tab panel) was **removed**. Alerts are now set by hand
> from the Movers chart (§13). Only the automatic levels survive, as chart
> lines and PAM input.

Automatic levels are found by `sr_levels()` (§4.6) from a coin's own spot 4H and Daily history, so every coin has S/R before anyone marks it. They are drawn on the Movers and Signals charts (solid = strong) and listed under the chart as the nearest levels above and below price.

**Refresh.** The `sr_levels` job runs 3 minutes after each 4H close (00:03, 04:03, … UTC) and once 90 s after start. It covers the five dashboard coins **and every coin with an active price alert** (§13). Results are kept **in memory** only (`_sr_mem`); nothing is written to disk. A coin with too little history (fewer than 60 closed 4H candles) or no spot pair is skipped with a log line and keeps its previous levels.

**Your levels.** A coin's *your levels* are the target prices of its **active** price alerts (spot and futures alike). PAM's S/R input (§4.6) is your levels plus the coin's strong automatic levels, where an automatic level within **0.5 %** of one of yours is dropped (yours win). An alert that fires or is deleted stops being a level. The charts draw your alerts as orange **🔔 Alert** lines, so they are not drawn a second time as "your level".

Automatic levels are never alerted on their own.

---

## 13. Price Alerts (Movers)

**Purpose: tell the user on Telegram when a coin reaches a price they picked on its chart.**

A standing request — *"tell me when XAUT reaches 4,500"* — placed deliberately, answered once, then done. The user watches the chart and decides; the system only reports arrival. There is no automatic alerting on structural levels any more (§12).

**Modules:** `core/price_alerts.py` (validation, decision, message formatting), `core/telegram_notifier.py` (delivery).
**Storage:** the `price_alerts` table in `data/infinity.db` (§8.1).

### 13.1 Design

| | |
|---|---|
| Where targets come from | one row per price the user picked, any Binance USDT pair, **spot or USD-M futures** |
| Confirmation | **none** — fires on the first check that qualifies |
| Label | plain *reached* / *below target* / *above target*, never support or resistance |
| After firing | one-shot: `status='triggered'`, stops being watched and stops being a level |
| Per coin | several alerts allowed, each independent |

**There is no two-check confirmation, and that is the point.** The user chose this exact number on purpose, so a minute of deliberate delay subtracts value.

### 13.2 Storage

| Column | Meaning |
|---|---|
| `coin` | Upper-case base, e.g. `XAUT`, `SPCXB`. |
| `market` | `spot` (default) or `futures`: which Binance price is checked. Added 2026-12-19 by the start-up column migration. |
| `target_price` | The price the user picked. Positive, finite. |
| `alert_pct` | Band around the target. The Movers form sends 0.1 (the minimum: "reaches") unless an early warning is asked for. |
| `status` | `active` → `triggered` (fired) or `cancelled` (expired). |
| `note` | Optional free text, echoed into the message. Max 280 chars. |
| `notify_on_touch` | True when an early warning was asked for: one message entering the band, a second when price reaches the target. |
| `approach_notified_at` / `touched_notified_at` | Per-stage send receipts. |
| `last_price` | Price at the previous check: the crossing fallback and the UI distance. |
| `created_at` / `triggered_at` / `expires_at` / `updated_at` | ISO-8601 UTC. |

### 13.3 Check logic

`check_price_alerts(price_map, window_map)` is handed prices and 1m windows the scheduler already fetched, keyed by `price_key(coin, market)`: `XAUTUSDT` for spot, `F:BTCUSDT` for futures, so a futures alert never reads the spot price. **It makes no HTTP calls.**

For each active alert, with `gap_pct = |price − target| / target × 100`:

1. **Expiry first.** A passed `expires_at` cancels the alert silently.
2. **Stage 1** fires when `gap_pct <= alert_pct` or the target was touched. If the target was already touched and no early warning was asked for, the message is the *reached* one; otherwise the *approach* one. Without an early warning the alert is then `triggered`; with one it stays active for stage 2.
3. **Stage 2 (early-warning alerts only)** fires when price reaches the target, then `triggered`.

**Touch detection**, in order: the target lies inside the `[low, high]` of the 1-minute candle window (catches a wick that pierced the target and came back); the price equals the target; or the target lies between `last_price` and the price (crossed between checks).

**Failed delivery is not recorded**: the row is left untouched and the next tick retries. Each alert runs in its own `try/except`.

### 13.4 Scheduling

The `check_levels` job runs every 60 s:

```
_check_levels_job()
├── keys    = active (coin, market) pairs        nothing active → return, no requests
├── prices  = one batched spot ticker call + one futures ticker call (only markets in use)
├── windows = 1m klines per active pair (spot /api/v3/klines, futures /fapi/v1/klines)
└── check_price_alerts(prices, windows)
```

### 13.5 Message format

Plain text, no Markdown emphasis. A futures alert names the market: `BTC (futures)`.

```
✅ XAUT reached 4,500
Current: 4,503.2
Note: gold retest
```

The early-warning message:

```
🔔 BTC (futures) price alert
Target: 100,000
Current: 99,100 (0.90% away, below target)
```

### 13.6 API surface

| Route | Method | Description |
|---|---|---|
| `/api/price-alerts` | GET | All alerts, newest first (`?status=` filters). Each row carries `market`, `gap_pct` and `side`. |
| `/api/price-alerts` | POST | `{coin, market?, target_price, alert_pct?, note?, notify_on_touch?, expires_at?}`. `market` is `spot` (default) or `futures`. |
| `/api/price-alerts/<id>` | PUT | Edit `target_price`, `alert_pct`, `note`, `notify_on_touch`. |
| `/api/price-alerts/<id>` | DELETE | Delete. 404 if unknown. |
| `/api/telegram/test` | POST | Send a test Telegram message (replaces `/api/levels/test-telegram`). |
| `/api/movers/quotes` | GET | `?market=` alone: every trading USDT base (coin search). With `&symbols=A,B`: last price, 24h % and stock name for any pair. From the cached 24hr ticker; degrades to an error payload. |

**Validation** returns HTTP 400 with a message the UI shows verbatim. **Symbol verification**: POST confirms the pair trades on the chosen market (spot `/api/v3/ticker/price`, futures `/fapi/v1/ticker/price`). A Binance 400 rejects the alert; any other failure saves it with a "could not verify" warning, so an outage cannot reject a valid coin. Editing the target or band of a triggered alert re-arms it.

### 13.7 UI (Movers tab)

**🔔 Alerts & watchlist** card above the gainers / losers:

- A **type-to-search** box for **any** coin or tokenized stock: as you type, a dropdown lists matching Binance USDT pairs from both markets (by ticker, by company name for stocks, and `gold` → XAUT / PAXG), the typed part highlighted, each with **Spot** / **Futures** buttons for the markets it trades on. Tapping a row opens spot when it trades there, else futures; arrows + Enter work too. The pick is added to the watchlist (kept in the browser, `localStorage`) and its chart opens. `/api/movers/quotes?market=` without `symbols` returns `bases` and stock `names` for the list.
- One row per coin with an active alert or on the watchlist: name, market, price, 24h %, and its alerts as orange chips with the distance from price and ✕ to delete. Tapping a row opens the same chart panel as a gainer / loser row.
- **Fired & deleted** history, collapsed. **✈ Test Telegram** button.

**🔔 Alert** button next to Paper buy / sell on every Movers chart panel. It opens a form under the chart (and closes the paper ticket; the two are exclusive): **tap the chart** at your price or type it; the distance from the last 4H close is shown; optional **early warning** within *x* % (0.2–20); optional note; **Save alert**. The price being set is drawn as a dashed orange line, saved alerts as solid orange **🔔 Alert** lines. The list refreshes every 60 s.

The Signals-tab Level Alerts and Price Alerts panels were removed.

### 13.8 Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `PRICE_ALERT_DEFAULT_PCT` | No | Band for an alert created through the API without `alert_pct`. Default 1.0. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | For alerts | Shared with every other alert producer (§11). Unset → sends no-op with a warning. |

---

## 13A. Movers — Top 24h Gainers / Losers

The **Movers** tab is a market-wide scan: which liquid USDT pairs on Binance moved most in the last 24 hours. It is context only — it feeds no layer verdict, is never written to `signal_history`, has no scheduler job, and never alerts. Each listed coin also gets a Price Action read — setup chips and a chart panel (§13A.5).

### 13A.1 Data flow

```
Binance Spot  /api/v3/ticker/24hr   ──┐   (no symbol param → every pair, 80 weight)
Binance FAPI  /fapi/v1/ticker/24hr  ──┤
                                      ▼
                    _movers_fetch_tickers(market)  ── raw list cached 60 s per market
                                      │                (lock: one in-flight fetch per market)
                                      ▼
                    _get_movers_data(market, limit, min_vol)
                      filter → sort by priceChangePercent → top N each side
                                      │
                                      ▼
                    GET /api/movers ──► Movers tab (polls every 60 s while visible)
```

The raw ticker list, not the filtered result, is what is cached, so switching the volume threshold or limit never spends another 80 weight. Spot and futures are cached independently.

### 13A.2 Filters

Applied in order to each ticker:

1. Symbol ends in `USDT`; the base asset is the symbol minus that suffix.
2. Base is not a stablecoin or fiat (`USDC`, `FDUSD`, `TUSD`, `DAI`, `USDP`, `BUSD`, `USDE`, `EUR`, … — `_MOVERS_STABLE_BASES`).
3. Base is not a tokenized stock or ETF — Binance's **bStocks**, the ticker plus `B` (SOXS → `SOXSB`, `TSLAB`, `NVDAB`, …). Binance exposes no flag for these, so `TOKENIZED_EQUITY_BASES` in `core/mover_events.py` lists the known ones; add new listings without a code change via `MOVERS_EXCLUDE_BASES=XYZB,ABCB` in `.env`. The same filter applies to Mover Events.
4. Base is not a leveraged token: ends in `UP` / `DOWN` / `BULL` / `BEAR` **after a root of at least 3 characters** (`BTCUP`, `ETHDOWN`). The length rule keeps `JUP` in; `SYRUP` is an explicit exception.
5. **Spot only:** `count > 0` and `lastPrice > 0` — spot keeps halted pairs in the ticker with zero trades.
6. `quoteVolume ≥ min_vol` (default $5 M).

Survivors are sorted by `priceChangePercent`. Gainers are the top `limit` with a positive change (descending); losers the bottom `limit` with a negative change (ascending). A flat 0.00 % pair is in neither list.

**Top 25 view** (`universe=top`, the *Crypto | Top 25 | Stocks* switch). The 25 most valuable coins by market cap, in rank order, as one list (no gainers / losers split, no volume floor), on spot or futures. The ranking comes from CoinGecko `/api/v3/coins/markets` (top 150, cached 6 h; the last good list is kept if a refresh fails), matched to the Binance USDT pairs that pass the crypto filters; wrapped, staked and bridged tokens and gold (`_TOP_SKIP`: WBTC, stETH, XAUT, PAXG, …) are skipped. With no CoinGecko list at all it falls back to the 25 coins with the highest 24h volume and says so (`rank_source: "volume"`). Rows carry `rank`.

**Stocks view** (`universe=stocks`). Since 2026-12-20 it also shows **one list of every** tokenized stock and gold, sorted by 24h %, flat ones included. Steps 2–4 are replaced by the opposite filter: only tokenized stocks / ETFs (`TOKENIZED_EQUITY_BASES`, which now includes **SPCXB** = SpaceX, listed 2026-06-12, and **ANTB** = Anthropic, listed 2026-11-19) and gold (**XAUT**, `GOLD_BASES`). The browser asks for spot with `min_vol=0` (bStocks trade on spot only and the list is short), hides the market and volume chips, and shows each row by its company name (`STOCK_NAMES`, e.g. "SpaceX SPCXB"). Newly listed bStocks can be added without a code change with `MOVERS_STOCK_BASES=XYZB,ABCB` in `.env`: they then show in this view and stay out of the crypto lists and Mover Events. Gold also stays in the crypto lists. Setup chips and the detail panel work as for coins (a listing needs 60 closed 4H candles). The view uses the same cached 24hr ticker call, so it costs no extra request weight.

### 13A.3 API

`GET /api/movers?market=spot|futures&limit=20&min_vol=5000000&universe=crypto|stocks`

| Param | Default | Notes |
|-------|---------|-------|
| `market` | `spot` | Anything else → error payload |
| `universe` | `crypto` | `top` = top 25 by market cap; `stocks` = every tokenized stock and gold (rows carry `name`, e.g. "SpaceX"). Both add `all` (the one list) and `rank_source`; anything else → error payload. The response echoes it as `universe_kind` |
| `limit` | 20 | Clamped to 1–50; unparseable → default |
| `min_vol` | 5 000 000 | USD quote volume; unparseable → default |

```json
{ "status": "ok", "market": "spot", "updated_at": 1765700000000,
  "min_vol": 5000000, "limit": 20, "universe": 312,
  "gainers": [ { "symbol": "SOLUSDT", "base": "SOL", "last_price": 142.37,
                 "change_pct": 25.15, "quote_volume": 2.1e9,
                 "high": 145.0, "low": 110.2, "range_pos": 92.4 } ],
  "losers":  [ … ] }
```

`updated_at` is when Binance was last fetched (epoch ms), so the "last updated" label shows data age, not request time. `range_pos` is where `last_price` sits in the 24 h low→high range, 0–100, or `null` when high = low. `universe` is the number of pairs that passed every filter. On failure the route returns HTTP 200 with `{ "status": "error", "message": … }`, like every other live fetcher.

### 13A.4 Client behaviour

- **One compact sticky row:** `[Live | History]` on the left; on the right, **Spot ▾** and **≥ $5M ▾** chips (native selects, so iOS shows its picker), the muted "Updated Xs ago" label and an **ⓘ** button. The explanatory text lives behind ⓘ. The market and volume chips only show in Live.
- Each market + volume combination's last good payload is kept client-side, so switching back is instant while a fresh fetch runs.
- **Desktop** shows Top Gainers and Top Losers side by side with #, Coin, Price, 24h %, Volume, the 24h range bar and **Setup** (§13A.5). On wide screens only the two tables grow past the page width (up to 1440 px, centred); the header and bars keep the page width. A table that is still wider than its card (long names, TRACKED badges and big prices all add width) first tightens its spacing, then drops the range bar, then Volume, then # — measured after each render and on resize — so Setup always fits without sideways scrolling. **≤ 860 px** shows one table at a time behind a `[Gainers | Losers]` toggle. **≤ 600 px** reduces each row to Coin (volume and the lead setup chip underneath), Price and the 24h % as a coloured pill, with rows at least 48 px tall.
- Coins Infinity tracks (BTC, ETH, SOL, ZEC, XAUT) get a **TRACKED** badge and a tinted row. A row tap (or Enter) opens the Price Action panel under the row; **📈 TradingView** and **Binance ↗** are buttons inside it.
- The selected view, market, volume, Gainers/Losers side, **Setups only** and History filters are saved in `localStorage` (`infinity.movers.v1`) inside try/catch, so private mode or a full quota only loses the memory, not the tab.
- First load shows a skeleton. A failed refresh with earlier data for the same market + threshold keeps that data and tags it **STALE**; with no earlier data it shows an error card with Retry.
- The 60 s timer runs only while Live is shown and the browser tab is visible. Returning to the page or focusing the window refreshes immediately when the data is older than 60 s (§9.3).

### 13A.5 Price Action "possibilities" (setup chips and detail panel)

Every listed mover gets the PAM scenarios (§4.6): what a long or a short would need from here. It is decision support only — no Telegram alerts, nothing recorded.

**Data.** The coin's own 4H klines from the selected market (`/api/v3/klines` for spot, `/fapi/v1/klines` for futures), through the shared PAM cache (§9.1). Every coin also gets its active price-alert targets as S/R, plus its strong automatic levels when the `sr_levels` job covers it (§12).

**Setup chips.** After each table renders, the page asks `/api/movers/pam` once for the coins it has no fresh chip for (both tables together, ≤ 50). The server computes them 4 at a time; one coin failing never fails the others. Each row then shows two chips, bull and bear:

| Chip | When |
|------|------|
| **Bull signal** / **Bear signal** — solid | ACTIVE |
| **Bull armed** / **Bear armed** — tinted | ARMED |
| **Bull 6.1% away** — amber | WAITING (`distance_pct`) |
| **Bear: no trade** — gray, dashed | NO_TRADE: at the area, but the trade fails stop 2–5 % or R ≥ 3; hover for `reason` |
| **Bull blocked** — gray | BLOCKED |
| **New listing** — gray | fewer than 60 closed 4H candles |
| — | the read failed (hover for the message) |

A skeleton shows while loading. On phones only the lead side's chip is shown; with no lead, a NO_TRADE side's chip, else **No setup**. A chip is kept until 2 min after the next 4H close (the 60 s movers refresh never refetches it); a failed coin is retried after 5 min.

**Setups only** (a chip next to the Gainers/Losers toggle) hides rows where neither side is ACTIVE or ARMED (NO_TRADE does not count). If that empties a table, the table says so and offers **Show all**.

`GET /api/movers/pam?market=futures&symbols=AAAUSDT,BBBUSDT`

```json
{ "AAAUSDT": { "status": "ok", "daily_state": "BULL", "lead": "bull",
               "bull": { "status": "ARMED", "distance_pct": null, "R": 3.9, "viable": true, "reason": "" },
               "bear": { "status": "NO_TRADE", "distance_pct": null, "R": 0.0, "viable": false,
                         "reason": "stop 130.7% (needs 2–5%)" } },
  "BBBUSDT": { "status": "insufficient_history", "daily_state": null, "bull": null,
               "bear": null, "lead": null, "message": "new listing: only 30 closed 4H candles (needs 60)" } }
```

Symbols are de-duplicated (case-insensitive). A bad `market`, an empty `symbols` or more than 50 symbols returns HTTP 400; per-coin problems are returned inside the map with HTTP 200.

**Detail panel.** A row tap or Enter opens the panel in the page flow under the row (no overlay); opening another row closes the first; Enter on the row or Esc closes it. It survives the 60 s refresh and closes when the market changes. It calls `/api/movers/pam/<symbol>?market=…&change_pct=…` once per coin, market and move-size bucket, and shows:

- **Header:** Daily and 4H state, the close time of the last closed 4H candle, a **Bull / Bear** toggle (starts on `lead`), **📈 TradingView** (§13A.6) and **Binance ↗**.
- **Chart popup:** the ⤢ button on the chart (or a tap on the chart) opens the same chart larger in a popup — full screen on phones — with the Bull / Bear toggle, legend, both scenario cards, TradingView and Binance. ✕, Esc or a tap outside closes it, and the toggle stays in step with the panel.
- **Chart:** a hand-drawn SVG (no chart library) of the last 120 4H candles: 4H / 1D demand (green) and supply (red) zones, swing labels HH / HL / LH / LL (1D bolder), BOS / CHoCH as a dotted line at the broken level from the broken swing to the break bar, and the selected side's entry / trigger (dashed blue), stop (red), target (green) or flip level (amber), with prices tagged on the right axis. A NO_TRADE side's trigger, stop and target are drawn at 40 % opacity and labelled "(fails)". Levels off the chart are shown as ▲ / ▼ tags; a stop more than a quarter of the candle range beyond the candles never stretches the axis and is always an edge tag. Labels that would overlap are skipped.
- **Support and resistance on the chart:** each automatic level as a faint band (its touch range) with a line — solid when strong, dashed when weak — drawn behind the candles, green for support and red for resistance, tagged on the right axis with its score (e.g. "R 87"). Your price alerts are orange **🔔 Alert** lines (§13.7); any other level of yours is a gray dash-dot line tagged "your level". The price range stretches to include the nearest level of each kind on each side. A tag that would sit on a scenario tag is skipped.
- **Nearest levels** under the chart: the 3 closest above and below price, with distance % and a tag ("R 87 · strong", "your level"). The legend adds Support, Resistance and Your level.
- **Zone trades:** a *Zone* button next to Bull / Bear and *Zone buy* / *Zone sell* cards under the scenarios (zone, buy / sell price, stop, target, R, *counter-trend* tag); selecting one draws it on the chart, and Paper buy / sell then fills in its limit, stop and target. The panel opens on a zone trade that is `AT_ZONE` when neither side is ACTIVE or ARMED. Movers rows show a *Zone buy 3.4R* / *Zone sell* chip, and **Setups only** counts an AT_ZONE zone trade as a setup.
- **Two scenario cards:** status chip and a one-line note; area (low–high and source), trigger or entry (marked **estimate** for WAITING), stop with %, target with source, and R with "passes" or the failed rule (e.g. "stop 6.1% (needs 2–5%)"). BLOCKED shows the flip level and its distance from price. ACTIVE adds the grade. NO_TRADE shows a **No trade** chip and a **Why:** line from `reason`, with the trade's numbers in secondary text; a WAITING side that would fail gets the same line, marked *estimate*. The panel opens on `lead`, or on a NO_TRADE side when there is no lead.
- **History strip** from Mover Events (§13B): earlier moves in the same direction, market and size bucket (25–40 %, 40–60 %, 60 %+), e.g. *"After +25–40% days (futures, n = 312): 24h later price was lower 58% of the time, median −4.1%"*, with 4h and 3d in small text and **small sample** under 10 events. Moves under 25 % have no bucket: Mover Events only records moves of 25 % or more.

New listings and failed reads show a message in the panel (with **Retry** for failures) instead of the chart.

`GET /api/movers/pam/<symbol>?market=spot|futures&change_pct=36.4`

```json
{ "status": "ok", "symbol": "AAAUSDT", "market": "futures", "candles": 999,
  "last_candle_close": "2026-12-14T20:00:00+00:00", "levels": [], "manual_levels": [],
  "updated_at": 1765700000000,
  "chart": { "candles": [[t_ms, o, h, l, c], …], "pivots": [{ "t", "price", "label", "tf" }, …],
             "events": [{ "t", "type", "level", "tf" }, …], "zones": [{ "tf", "kind", "lo", "hi", "t", "touches" }, …],
             "levels": [], "sr_levels": [{ "price", "role", "score", "strong", "touches", "low", "high", "distance_pct", … }, …],
             "daily_state": "BULL", "h4_state": "BEAR_PENDING",
             "scenarios": { "bull": { … }, "bear": { … }, "lead": "bull" } },
  "history": { "direction": "gain", "market": "futures", "bucket": "25–40%", "events": 312,
               "small_sample": false,
               "horizons": { "4h":  { "n", "reversed_pct", "median", "p25", "p75", "small_sample" },
                             "24h": { … }, "3d": { … } } } }
```

`history` is `null` without `change_pct`. `reversed_pct` is the share of events where price moved against the original move (lower after a gain, higher after a loss). Failures come back as `{"status": "error", "message"}` with HTTP 200, like every other live fetcher.

### 13A.6 TradingView chart

A **📈 TradingView** button on every Movers chart panel (and on the Signals Price Action card and each paper trade, §13C.8) opens the coin in a full TradingView chart inside the dashboard, so there is no need to leave for Binance. It is TradingView's free **Advanced Chart widget** (`s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js`), loaded only when the popup opens: full candles, indicators and drawing tools on Binance data, symbol `BINANCE:XXXUSDT` for spot and `BINANCE:XXXUSDT.P` for the perpetual. Timeframe buttons 15m / 1h / 4H / 1D / 1W (default 4H, the last choice is remembered in `localStorage`); light or dark follows the page. Full screen on phones; ✕, Esc or a tap outside closes it.

Limits: the widget is TradingView's own chart, so Infinity's zones, levels, scenarios and alert lines are **not** drawn on it (they stay on the Infinity chart), drawings are not saved after closing, and the chart needs the browser to reach tradingview.com. A coin TradingView does not list under `BINANCE:` shows TradingView's "invalid symbol" message; the symbol search in the chart can switch it.

---

### 13A.7 Upcoming events

A collapsible **📅 Upcoming events** card at the top of the Movers tab lists what is scheduled in the next 45 days, grouped by day, in the viewer's time zone (with UTC underneath), with a dot for impact (red high, orange medium, grey low), a countdown and the source. The header shows the next high-impact event. **It is a list only:** it changes no signal, scenario, alert or paper ticket; the trader decides (Risk Management §10 stays a manual rule).

| Source | What | How |
|---|---|---|
| Federal Reserve | FOMC rate decisions, 14:00 ET | `core/events.py::FOMC_DECISIONS` — the revised 2027 schedule of 12 Nov 2026 (26–27 Oct 2027 is a strategy meeting with no decision; the last meeting is 16–17 Nov). Update the list when the Fed publishes the next year |
| FRED release calendar | US CPI, jobs report (NFP), PCE, GDP, 08:30 ET | `fred/release/dates` with `include_release_dates_with_no_data=true` (future dates), release ids 10, 50, 54, 53; needs `FRED_API_KEY` |
| Finnhub | Earnings of the companies behind the tokenized stocks (Tesla, Nvidia, Apple, …; ETFs and private companies have none) | `calendar/earnings` for the next 30 days, filtered by `EARNINGS_TICKERS`; optional `FINNHUB_API_KEY` |
| You | Anything else: an FDA decision, a token unlock, a listing | **+ Add your own event** (title, date, optional local time, coin, impact); stored in `manual_events`, ✕ deletes |

`GET /api/events?days=45` returns `{events: [{kind, title, impact, at (UTC), time_known, detail, coin, source, url, in_hours}], sources: {fomc, fred, earnings, manual: {status, message}}}`. Each source is cached 6 h and fails on its own (a failing source keeps its last list and is retried after 10 min; the card says which source is missing). `POST /api/events {title, date, time?, coin?, impact?, note?}` (date and time in UTC; the page converts from local time), `DELETE /api/events/<id>`.

### 13A.8 Drawings and Journal

Your own analysis on the Movers chart, kept and reviewed. The chart leaves **space ahead** after the last candle (none / 2 / 5 / 10 days of 4H bars, default 5, chosen under the chart and remembered per device), marked by a dotted line, so zones, levels, notes and trend lines can be drawn into the coming days. **✏️ Draw** (chart panel) opens the large chart with tools: **Zone** (two taps: its two edges; drawn from that candle to the right edge), **Level** (one tap), **Trend** (two taps on different candles; drawn between them and extended dashed to the latest candle), **Note ↑ / Note ↓ / Note** (one tap, then a text; the arrow is your expected direction). Each drawing asks for an optional label ("4H demand", "liq cluster"). The tool stays selected for the next drawing; Cancel or Esc stops. Drawings are teal on every chart of that coin and market (a ✓ / ✗ in the label once marked; wrong ones faded) and listed under the chart as **Your drawings**, with ✓ right, ✗ wrong and 🗑.

**Movers → Journal** lists every drawing of the last 7 / 30 / 90 days (filter All / Open / Right / Wrong), newest first and grouped by day, with what price did since it was drawn, from the closed 4H candles of that coin (PAM cache): high, low and now against the price when drawn, whether price **reached** the zone, level or trend line, and for a note with a direction whether price **went your way**. The header counts open / right / wrong and the % right. Tapping the coin opens its chart.

Table `drawings` (symbol, market, kind, p1, p2, t1, t2 (4H candle open, ms), dir, text, price_at, status `open|right|wrong`, created / reviewed times). Routes: `GET /api/drawings?symbol=&market=`, `GET /api/drawings/journal?status=&days=`, `POST /api/drawings`, `PUT /api/drawings/<id>` (`status`, `text`), `DELETE /api/drawings/<id>`. The TradingView popup (§13A.6) adds **Open in my TradingView ↗** (tradingview.com or the app, signed in), where TradingView itself keeps any drawings made there.

## 13B. Mover Events — Mean-Reversion Recorder

The Movers tab shows *today's* big movers. This feature remembers them, then records what price did 1h, 4h, 24h, 3d and 7d later, so "big pumps fade" can be measured rather than assumed. Logic lives in `core/mover_events.py`; it touches no signal layer, the checklist, or Telegram.

### 13B.1 Data model

`mover_events` — one row per detected move: `symbol`, `market` (`spot`/`futures`), `detected_at` (UTC ms), `direction` (`gain`/`loss`), `change_24h_pct`, `price_at_detection`, `quote_volume_24h`, `vol_ratio_7d`, futures-only `funding_rate` (raw fraction, 0.0001 = 0.01 %) and `oi_change_24h_pct`, and `source` (`live`/`backfill`). Unique on `(symbol, market, detected_at)`.

`mover_outcomes` — one row per `(event_id, horizon)`: `price_at_horizon`, `return_pct` (from `price_at_detection`), `max_up_pct` / `max_down_pct` (highest high / lowest low in the window), `note`, `filled_at`. A row with NULL prices and a `note` means "no data, never retry". A *missing* row means pending.

**vol_ratio_7d** = 24h quote volume ÷ average daily quote volume of the 7 days *before* that 24h window. The baseline excludes the move, so a 10× spike reads 10×. Needs ≥ 3 days of baseline, else NULL.

**oi_change_24h_pct** is measured in contracts (`sumOpenInterest`), not USD — after a 30 % move the USD value of OI rises by itself, which would hide whether positions were opened or closed.

### 13B.2 Live detection (`mover_detect`, every 15 min)

1. Read both markets' 24hr tickers through the Movers 60 s cache (§13A) — no extra 80-weight call when the tab is open.
2. Apply the `/api/movers` filters (USDT, no stablecoins / leveraged tokens, spot must be trading, quote volume ≥ `MOVER_MIN_VOL`, default $5 M).
3. Keep `|priceChangePercent| ≥ MOVER_THRESHOLD_PCT` (default 25).
4. **Cooldown:** skip if an event for the same symbol + market + direction exists within ±24 h (any source). One pump is one event, not 96.
5. Enrich — 1h klines for the volume baseline; futures also `/fapi/v1/premiumIndex` (funding) and `/futures/data/openInterestHist` (period 1h, limit 25). Each enrichment degrades to NULL on error; the event is still stored.

### 13B.3 Outcome filling (`mover_outcomes`, every 30 min)

```
for each event with < 5 outcome rows, oldest first (stop at 100 fills):
    due = horizons whose window has closed (+60 s grace) and have no row
    one 1h-kline request: anchor → anchor + largest due horizon
    compute every due horizon from that one response
```

- **Anchor** = first hour boundary at or after `detected_at`. Backfill events are detected on an hourly close, so anchor = detection. A live event at 12:47 is anchored at 13:00: its 24h price is the close of the candle ending 13:00 next day, and max up/down covers 13:00 → horizon. The anchor is never *before* detection, so pre-detection highs cannot leak into "what happened next"; the cost is up to 59 minutes of unobserved range on live events.
- **Self-healing:** klines are fetched by time range, so a missed run or a day of downtime is simply caught up.
- **Errors:** timeouts / 5xx store nothing (retried next run). HTTP 400 (unknown symbol), or a window with no candle at the horizon, stores NULL rows with a note — delisted coins are not retried forever. A 418/429 ends the run.

### 13B.4 Historical backfill — `scripts/backfill_movers.py`

One-off, run by hand on the VPS. For every *currently listed* eligible USDT pair it pulls 12 months (+ 8 days of baseline) of 1h klines, computes the rolling 24h change at every hourly close (`close / open-24h-ago − 1`, Binance's own definition), applies the same threshold, volume floor and cooldown (in-series and against existing DB events), and fills outcomes from the same candles. Futures events get the last *settled* funding rate at or before detection from `/fapi/v1/fundingRate`; OI is NULL (Binance keeps only 30 days). Horizons that haven't elapsed are left for the live filler.

It is resumable (`mover_backfill_progress`), logs per-symbol progress, retries transient errors, sleeps through rate limits, and ends with a **survivorship-bias warning**: delisted coins are missing, and they are disproportionately the ones that kept falling. Backfill stats therefore flatter losers and "gains hold"; weight live events more as they accumulate.

### 13B.5 Stats

`GET /api/movers/stats?direction=gain|loss&market=futures|spot|all&min_change=25&min_vol_ratio=0&source=all|live|backfill`

Per horizon over outcomes with a non-NULL return: `n`, `reversed_pct` (return opposite to the move — negative for a gainer, positive for a loser), `median`, `mean`, `p25`, `p75` (linear interpolation), `avg_max_up`, `avg_max_down`. The same per-horizon block is computed for each bucket:

| Bucket set | Buckets |
|---|---|
| Move size (\|change\|) | 25–40 %, 40–60 %, 60 %+ (and <25 % only if the threshold was lowered) |
| `vol_ratio_7d` | <3×, 3–10×, 10×+, unknown |
| Funding (futures / all only) | negative < −0.01 %, neutral, positive ≥ +0.01 % — the Layer 2 funding band — and unknown |

`GET /api/movers/events` takes the same filters plus `limit` and returns the newest events with an `outcomes` map; an absent horizon is pending.

### 13B.6 UI

Movers tab → **History** (the `[Live | History]` switch in the sticky row): filter chips (direction, market, min move, min vol ratio, source), the per-horizon stats table, the three bucket tables at a selectable horizon, and the latest 50 events with each horizon's return (… = pending, *n/a* = no data, hover for max ↑/↓). The live Movers 60 s refresh pauses while History is open.

## 13C. Paper Trading

Practice trades with live prices and no money. You choose the side, the entry (market or limit), the stop and the target; the dashboard sizes the trade with the Risk Management rules, follows it on 1-minute candles, and keeps the result in R and in dollars. It places no orders on Binance: it reads public prices and candles only, like the rest of the system. Rules live in `core/paper.py` (pure functions, no I/O); storage, the job and the routes are in `core/db.py` and the "Paper trading" section of `web/app.py`.

### 13C.1 Sizing (Risk Management)

`size()` takes the risk you choose ($20, $10 or a custom amount up to $1,000) and the stop distance:

```
stop %      = |entry − stop| / entry × 100
wanted      = risk / (stop % / 100)          notional that risks exactly `risk`
leverage    = floor(wanted / $100), capped at 10x
position    = leverage × $100 margin         (below 1x: position = wanted, leverage 1)
actual risk = position × stop % / 100
```

Rounding leverage **down** means the actual risk is never above the chosen risk. The rules are **warnings, not refusals** — a practice trade is allowed to break them, and is then marked as such (`rules_ok = 0`):

- stop distance outside 2–5 %;
- reward-to-risk below 3;
- actual risk below 90 % of the chosen risk (a tight stop hit the 10x cap, or a wide stop rounded down a lot).

Hard errors refuse the order (HTTP 400): a missing or non-positive price, or a stop or target on the wrong side of the entry or of the current price. A limit on the wrong side of the current price is not an error: it would fill at once, so it becomes a market order.

### 13C.2 Risk gates (warnings)

At placement the ticket also checks the account, from the current run's trades (§13C.6). Each breach is a warning, and makes the trade `rules_ok = 0`:

| Gate | Warns when |
|------|-----------|
| Positions | More than 2 open positions and pending orders after this one |
| Open risk | Open + pending risk above $40 after this one |
| Majors | More than one of BTC / ETH / SOL, or a second trade in the same major |
| Daily loss | Closed P&L today (UTC) at or below −$40 |
| Weekly loss | Closed P&L this week (from Monday 00:00 UTC) at or below −$100 |
| Losing streak | The last 3 closed trades all lost money (P&L ≤ $0) |
| ZEC | Chosen risk on ZEC above $10 |

### 13C.3 Fill and exit rules

Binance gives no ticks inside a minute, so the engine replays **closed 1-minute candles** and resolves every doubt against you:

1. **Stop and target in one candle → the stop counts**, and the trade is flagged `ambiguous`.
2. **A candle that opens beyond the stop or target fills at the open** (a gap), not at the level.
3. **A limit fills when price trades at or through it.** If the candle opened beyond the limit, the fill is at the open (the better price). In the fill candle the stop can trigger but the target cannot — the target may have been touched before the fill. A stop in the fill candle is also flagged `ambiguous`.

A market order fills at the current price (futures or spot ticker, whichever market the coin was opened from), and the minute it was placed in is skipped, so the candle that was already in progress cannot fill or close it.

**R** is measured against the **initial** stop: `R = s × (exit − entry) / |entry − initial stop|`, with s = +1 long, −1 short. The unit (`risk_per_unit`) is set at the fill and does not change when you move the stop later, so moving a stop to break-even and being stopped there is 0 R, not a loss of one unit.

**Dollars**: `pnl = qty × s × (exit − entry) − fees`, with `qty = position / entry` and a fee of 0.05 % on each side (entry notional and exit notional). MFE and MAE (best and worst excursion, in R) are tracked candle by candle.

### 13C.4 Snapshot at placement

Each trade stores what the system said when you placed it (`snapshot_json`), so results can later be grouped by it: the PAM scenario status for that side (§4.6), Daily and 4H structure, the lead timeframe, the scenario's viability, R and reason, and the nearest strong support and resistance. For the five dashboard coins it also stores the layer verdicts and the Tiered Signal tier and direction. A snapshot that cannot be computed is stored empty; the order still goes through.

### 13C.5 Tracking job and edits

`paper` runs every minute at :05 s (§9.2). It groups pending and open trades by market and symbol, fetches the closed 1m candles after each trade's `last_ms` (1,000 per request, up to 60 requests ≈ 41 days, so a restart or downtime is caught up rather than skipped) and runs `step()`. Each fill, close and expiry is stored as an event and, if Telegram is on, sent as plain text:

```
🧪 PAPER BTC LONG filled at $97,250 (stop $95,300, target $103,100)
🧪 PAPER BTC LONG closed at TP: +3.0R (+$58.40)
```

One coin failing (a delisting, a timeout) is logged and skipped; the others are still updated. Limit orders expire after `limit_expiry_hours` (default 48 h): the first candle at or after the expiry time marks them `expired`.

- **Close now** replays the candles up to the last closed minute first — if the stop or target was already hit, that result stands — then closes at the current price (`manual`).
- **Cancel** applies to pending orders only.
- **Edit** changes stop and target. An open trade keeps its initial stop and R unit (§13C.3). A pending order is re-sized from the new stop, and its initial stop moves with it, since nothing has been risked yet. Every change is an `edit` event with the old and new values.

### 13C.6 Runs and statistics

A **run** is a numbered practice period. *Reset run* starts the next number; old trades are kept, and trades still open keep being tracked under their own run. `stats()` over a run's closed trades gives: trades, wins, win rate, total and average R, average win and loss in R, total P&L, profit factor, ending equity from the starting equity (default $1,000), maximum drawdown in dollars and percent, average MFE and MAE, the number of ambiguous exits, and the equity curve. The same block is computed per group: by PAM scenario status at placement, by coin, by side, and by rules kept vs broken. The UI marks any figure from fewer than 20 trades as a small sample.

### 13C.7 Tables

| Table | Holds |
|-------|-------|
| `paper_trades` | One row per order: run, symbol, market, side, order type, status (`pending` / `open` / `closed` / `cancelled` / `expired`), limit, entry, stop, initial stop, target, chosen risk, position, leverage, R unit, created / filled / closed / expiry times and `last_ms` (UTC ms), exit price and reason (`tp` / `sl` / `manual`), R, P&L, fees, MAE / MFE, `ambiguous`, `rules_ok`, warnings, snapshot, note |
| `paper_events` | The trade's history: `placed`, `fill`, `close`, `expire`, `cancel`, `edit`, each with its time and data |
| `paper_config` | `start_equity` (1000), `run_id` (1), `telegram` (on), `limit_expiry_hours` (48) |

### 13C.8 UI

- **Order ticket.** *Paper long* / *Paper short* buttons on a Movers coin (panel and popup) and on the Signals Price Action card. The ticket shows the sizing, the warnings and what the system says about that side; the chart shows the draft entry, stop and target in purple, and a tap on the chart sets the selected price. Open and pending paper trades are drawn on the same charts, with a marker on the fill candle.
- **🧪 Paper tab.** Open and pending trades with live R and P&L, **📈 Chart** (the coin's TradingView chart, §13A.6, with the trade's side, entry, stop, target and live R listed above it), edit / close / cancel; closed trades have a 📈 button too; results for the selected run (tiles, equity curve, the grouped tables); the run's history; the Telegram switch, *Export CSV* and *Reset run*. It refreshes every 30 s while shown.

### 13C.9 Known limits

- **1-minute resolution.** Nothing inside a minute is known. When the stop and the target are both in one candle, the stop counts (rule 1), so results lean slightly pessimistic; the `ambiguous` count shows how often it happened.
- **No funding costs.** Futures funding is not charged or paid, so a position held across many funding times can look better or worse than it would have been.
- **No slippage beyond gaps.** Stops and targets fill exactly at their price unless the candle opened through them. Thin coins and fast moves would fill worse in reality.
- **Fees at 0.05 % per side**, a taker rate, on entry and exit notional — no maker rebates, no VIP tiers, no BNB discount.
- **No liquidation.** With at most 10x and a stop of at most a few percent this matters only for stops further away than the liquidation price.
- **Candles come from the market the trade was opened on** (spot or futures); prices on the other market can differ slightly.

---

## 14. Deployment & Operations

### 14.1 Provisioning

`deploy/setup-vps.sh` is a one-time script: clone to `~/infinity`, create a venv, install requirements, copy `.env.example` → `.env` (and stop to tell the operator to fill in keys), then install and enable a systemd unit:

```ini
[Service]
Type=simple
WorkingDirectory=$DEPLOY_PATH
EnvironmentFile=$DEPLOY_PATH/.env
ExecStart=$DEPLOY_PATH/venv/bin/python web/app.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal
```

`Restart=always` with a 10-second back-off means a crash — including an unhandled exception in a scheduler job — self-heals without intervention, and all output goes to the journal (`journalctl -u infinity-web -f`).

### 14.2 Deployment

Two paths, both meant to land on `git pull && pip install -r requirements.txt && systemctl restart infinity-web` (the webhook runs exactly this; check that the VPS cron script also runs `pip install`, or new packages such as `pandas` for PAM will be missing until it is run by hand):

1. **Cron pull** — the VPS polls and auto-deploys within ~60 seconds of a push to `master` (this is what the GitHub Actions workflow documents rather than performs).
2. **Webhook** — `POST /deploy` with a matching `X-Deploy-Token` header spawns the same sequence on a daemon thread and returns immediately.

The dashboard displays the deploy time, read from `git log -1 --format=%ci` at process start, so the running version is visible in the UI.

### 14.2a iPhone home-screen app

The dashboard installs on an iPhone as a home-screen app — no App Store, no Xcode, no 7-day re-signing. In Safari, open the dashboard URL → Share → **Add to Home Screen**. It launches full-screen with its own icon and name ("Infinity"), and every deploy reaches it automatically.

- `web/static/manifest.webmanifest` (served at `/manifest.webmanifest` with `application/manifest+json`) plus Apple `<meta>` tags in `index.html`; icons in `web/static/icons/`.
- In app mode there is no reload button or pull-to-refresh, and iOS freezes the page between launches. Returning to the app after more than 30 minutes away therefore reloads it, which also picks up new deploys. Live data keeps refreshing on its normal timers while the app is open.
- No service worker: the app needs the server, so offline it shows Safari's connection error. Caching the page would only risk serving a stale build after a deploy.
- It is the same unauthenticated dashboard (§15): anyone with the URL can open it.

### 14.2b Native iPhone and iPad app

`ios/` holds a SwiftUI app and a price-alerts widget that read the same `/api/*` routes with the dashboard login (`POST /login`, then the `infinity_session` cookie, kept in a keychain group shared with the widget). GitHub builds it on a hosted Mac (`.github/workflows/ios.yml`). A signed Ad Hoc build is uploaded to `POST /ios/upload` (token `IOS_UPLOAD_TOKEN`) and installed from the `/ios` page, whose links expire after one hour (`core/ios_install.py`). Setup: `ios/README.md`.

### 14.3 Environment variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `ANTHROPIC_API_KEY` | For AI panel | Claude API. Settable from the UI; written to `.env` and applied to the live process without a restart. |
| `FRED_API_KEY` | Recommended | Fed Funds, 10Y yield, CPI. Free. Without it those three cards fall back to manual entry. |
| `TWELVE_DATA_API_KEY` | Recommended | DXY and VIX. Free tier. Without it, or when the plan does not include the symbol, both fall back to manual entry. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | For alerts | Alert delivery for the Tiered Signal System (§5), price alerts (§13), PAM signals and 15m confirmations (§11.3). Chat ID accepts a comma-separated list. |
| `BOS_ALERT_TIMEFRAMES` | No | Timeframes that send a BOS message: `4H,1D` (default), one of them, or `off`. |
| `PRICE_ALERT_DEFAULT_PCT` | No | Default band around a price-alert target. Default 1.0. |
| `FINNHUB_API_KEY` | No | Earnings dates in the Upcoming events list (§13A.7). Without it, earnings are left out. |
| `MOVER_THRESHOLD_PCT` | No | Minimum \|24h change\| for a mover event, live and backfill. Default 25. |
| `MOVER_MIN_VOL` | No | Minimum 24h quote volume (USD) for a mover event. Default 5000000. |
| `MOVERS_EXCLUDE_BASES` | No | Extra base assets to drop from Movers and Mover Events, e.g. newly listed bStocks: `ABCB,XYZB`. |
| `MOVERS_STOCK_BASES` | No | Newly listed tokenized stocks to show in the Movers *Stocks* view (and keep out of the crypto lists), e.g. `ABCB,XYZB` (§13A.2). |
| `DASHBOARD_PORT` | No | Default 5050 |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD_HASH` / `SECRET_KEY` | For the login | Built-in sign-in (§15); set by `deploy/enable-login.sh`. `LOGIN_DAYS` (default 90) sets how long a device stays signed in |
| `DASHBOARD_HOST` | No | Address the app listens on. Default `0.0.0.0`; `127.0.0.1` behind the HTTPS proxy (§15) |
| `IOS_UPLOAD_TOKEN` | For the iPhone app | Lets the GitHub build upload the signed app (§14.2b) |
| `DEPLOY_TOKEN` | For webhook | Shared secret for `POST /deploy` |

No Binance key exists or is needed: every Binance call is public and unauthenticated.

Missing-key handling is graceful throughout: a fetcher with no key returns `{"status": "no_key"}`, which renders the manual card with a "check now" link instead of an error. Twelve Data plan restrictions (HTTP 400/403/404) are specifically mapped to `no_key` rather than surfaced as failures, because "your free plan does not include this symbol" and "you have no key" call for the same user action.

---

## 15. Security Considerations

| Area | Current state |
|------|---------------|
| **Exchange credentials** | No trading API is used. No signed request is ever made. Compromise of this host cannot move funds. |
| **API keys at rest** | Stored in `.env` (git-ignored, `EnvironmentFile` for systemd). The settings endpoint returns only a **masked** key (first 6 + dots + last 4). |
| **Deploy webhook** | Token-gated via `X-Deploy-Token`; rejects with 401 when `DEPLOY_TOKEN` is unset, so an unconfigured deployment fails closed. |
| **CORS** | `CORS(app)` is applied with default settings — **all origins allowed**. Acceptable only because the dashboard is expected to sit behind a private network, VPN, or reverse-proxy auth. |
| **Authentication** | **Built-in sign-in page** (since 2026-12-22) when `DASHBOARD_USER` and `DASHBOARD_PASSWORD_HASH` are set (`deploy/enable-login.sh` writes them; the password is stored only as a werkzeug scrypt hash). Every page and `/api/*` route then needs a login, except `/login`, `/logout`, the web-app manifest, the icons and the token-gated `/deploy`. The login is a signed `infinity_session` cookie (HttpOnly, SameSite=Lax, Secure behind HTTPS) kept for `LOGIN_DAYS` (default 90) per device, signed with `SECRET_KEY`; 5 failed attempts per IP lock the form for 15 minutes; an API call without a login answers 401 with `X-Login-Required` and the page goes to `/login`. Changing the password (run the script again) also changes `SECRET_KEY`, which signs out every device. Without those variables the dashboard is open, as before. |
| **SQL injection** | All queries are parameterised; no string interpolation of user input into SQL. |
| **XSS** | AI output and all user-entered manual values are HTML-escaped (`esc` / `aiEsc`) before insertion. |
| **Outbound** | Only to documented public APIs, Anthropic, and Telegram. All calls carry explicit timeouts (8 s market data, 10 s Telegram) so a hung upstream cannot exhaust request threads. |

**Deployment recommendation:** terminate TLS and enforce authentication at a reverse proxy, bind the Flask process to `127.0.0.1`, and never expose port 5050 directly. `deploy/setup-domain.sh <domain>` does this in one step: it checks the domain's A record points at the server, installs **Caddy** (automatic HTTPS), asks for a username and password (stored as a bcrypt hash in `/etc/caddy/Caddyfile`), protects every route with basic auth except the web-app manifest, the icons and the token-gated `/deploy`, sets `DASHBOARD_HOST=127.0.0.1` in `.env` and closes port 5050 in `ufw` when it is active. It stops without changes if another program already holds port 80 or 443. On a server where **nginx** already serves the domain (the production VPS: AlmaLinux, nginx, an existing Let's Encrypt certificate), use `deploy/setup-nginx.sh <domain>` instead: it backs up `/etc/nginx`, removes only that domain's old server blocks, writes `conf.d/<domain>.conf` (http → https, the existing certificate, basic auth from `/etc/nginx/infinity.htpasswd`, proxy to 127.0.0.1:5050), restores the backup if `nginx -t` fails, enables SELinux `httpd_can_network_connect`, sets `DASHBOARD_HOST=127.0.0.1` and closes 5050 in firewalld.

---

## 16. Limitations, Known Gaps & Honest Context

This section is deliberately specific. Every item below is verifiable in the current source.

### 16.1 The Layer 1 verdict is computed two different ways

The browser (`recalcL1Verdict`) scores the combined live + manual indicator set (up to 11) with a **≥6 bullish / ≥6 bearish** threshold. The server (`_layer1_verdict`) scores live indicators only (max 7) with **≥4 / ≥4**, and never sees manual entries at all. Consequences:

- The badge in the browser and the verdict stored in `signal_history` can disagree.
- **Manual Layer 1 cards do not influence Telegram alerts**, because the Tiered Signal System reads the server-side Master Summary, which is built from the server-side Layer 1 verdict.

This is a real divergence, not a rounding difference. Unifying the two is the highest-value correctness fix available.

### 16.2 The AI Analysis panel — fixed

**Resolved.** Recorded here because the failure mode is instructive.

`collectAiPayload()` in `index.html` read five variables left over from a removed visualizer panel. None was declared anywhere in the file, so reading them threw a `ReferenceError`, which `generateAiAnalysis()`'s `try/catch` rendered as "⚠️ ANALYSIS FAILED". The request was never sent, and the server route and both prompt sets were correct the whole time — which is why the failure looked like an API problem rather than a client-side one.

The fix removed the block rather than declaring the variables: nothing assigned them, so the code was unreachable and existed only to throw. The panel's server-side support (its payload key and prompt addendum) has since been removed as well.

The general lesson for this codebase: `index.html` is a 6,000-line self-contained script with no build step, no linter and no module boundaries, so a removed panel can leave live references behind and nothing will complain until a user clicks the button. A `node --check` pass catches syntax errors but not undeclared-identifier reads.

### 16.3 `STRONG` alerts repeat hourly

`should_notify` returns true for **every** evaluation while the tier is `STRONG`, not only on entry. A confluence that persists for eight hours produces eight identical messages. `DEVELOPING` is correctly edge-triggered. Whether this is a feature or a nuisance depends on the operator; there is currently no cooldown to tune it.

### 16.4 Signal-quality caveats by indicator

- **Order-book imbalance** (Layer 3) reads only the top 20 levels of the **spot** book and is the most easily spoofed input in the system. It is one vote of four precisely for this reason.
- **BTC Dominance 24 h change** is computed from an **in-memory rolling window**, not a historical API. It is empty at boot, so the change reads 0 and the signal reads Neutral until the process has been running for roughly 24 hours. A restart resets it.
- **Volume divergence** evaluates a **partially formed** current 4 h candle against 20 completed ones, so early in a candle the ratio is structurally understated.
- **Layer 3 uses spot klines and the spot order book** while Layer 2 uses futures data. For XAUT in particular, futures liquidity differs materially from spot.
- **The PAM structure vote and alerts are untested on real prices.** The model is mechanically verified on simulated data only; its structural settings are starting values (§4.6). With 1,000 4H candles the Daily chart has about 166 bars, so early in a new trend there may be few confirmed Daily swings.
- **CPI and Fed Funds are monthly series.** A "live" macro card can legitimately be weeks old — this is a property of the data, not a bug, but it means Layer 1 cannot be timely by construction.

### 16.5 Manual inputs have no validation beyond type

Liquidation clusters, FedWatch probabilities, M2 growth and the rest are accepted as entered. A cluster typed with a misplaced decimal point silently corrupts criterion 6, the Scenario 1 Target, and the Scenario 2 cluster check simultaneously. Staleness is surfaced; plausibility is not checked.

### 16.6 Orphaned and stale artefacts

The leftovers of the predecessor trading bot (an unserved template, two unreferenced static files, its spec, its README and its unused exchange-key variables) were deleted, and `README.md` and `CLAUDE.md` were rewritten to describe this system. What remains on purpose:

| Artefact | Status |
|----------|--------|
| Checklist backend (`/api/checklist*`, `checklist_state`, TP helpers) | **Unused** since the Checklist tab was removed from the UI (2026-12-14). Kept, marked `UNUSED` in the code (§6). |

### 16.7 Infrastructure

- **Flask's development server** (`app.run`) is the production server. It is single-process and not hardened for public exposure. A WSGI server (gunicorn/uWSGI) behind nginx is the correct production setup — though note that the in-memory caches, the BTC-dominance rolling window, and the APScheduler jobs all assume **one process**, so moving to multi-worker gunicorn requires moving the scheduler out of the app process first.
- **Tests exist but CI does not run them.** `tests/` holds a pytest suite for PAM (including scenarios and chart data), its routes (`/api/pam`, `/api/movers/pam`), the Layer 3 vote and the alert job (`python3 -m pytest tests`), Movers price alerts, futures checking and alerts as PAM levels (`tests/test_movers_alerts.py`), the paper trading engine and its routes and job (`tests/test_paper.py`, `tests/test_paper_api.py`), plus script-style suites for price alerts, Movers and Mover Events. Binance is always mocked. The older scoring functions (`_layer2_verdict`, `_layer1_verdict`, `_evaluate_direction`, `compute_position_account_divergence`) are pure but still uncovered.
- **Single point of failure.** One VPS, one process, one SQLite file. `data/` is git-ignored, so **the database is not backed up by the deploy mechanism.**

### 16.8 STRONG alerts pointed to a removed tab — fixed

**Resolved.** When a `STRONG` signal fired with no TP saved, the Telegram message ended with "💡 Open Checklist tab to set a TP target" — a tab removed from the UI. The hint was dropped: with no UI to set a target, the message now just omits the TP block for that coin.

### 16.9 All persistent state is in the database

**Resolved 2026-12-19.** `data/resistance_levels.json`, the one flat-file exception, went away with the Level Alerts feature (§12). Every piece of persistent state now lives in `data/infinity.db`. An old `resistance_levels.json` left on a server is ignored and can be deleted.

### 16.10 What this system is not

It does not execute trades, manage open risk on an exchange, or backtest. Paper trading (§13C) sizes and tracks practice trades only; it never places an order and its P&L is simulated. It has no model of your portfolio. Every number it produces is an input to a human decision made somewhere else, and its own AI output is required to say so on every response.

---

## 17. Roadmap

Ordered by value-to-effort as the code stands:

| Priority | Item | Notes |
|----------|------|-------|
| **P0** | Unify the two Layer 1 verdict calculations (§16.1) | Makes alerts and display agree; lets manual macro reach the evaluator |
| **P0** | Database backup | `data/infinity.db` is currently unprotected |
| **P1** | Authentication + bind to localhost behind a proxy (§15) | The single largest exposure |
| **P1** | Tests for the remaining pure scoring functions, and run all tests in CI | PAM and the alert features are covered; Layers 1/2 and the tier evaluator are not (§16.7) |
| **P1** | Alert cooldown / re-notify interval for `STRONG` (§16.3) | Make repetition configurable |
| **P1** | Real-data PAM backtest | Run `detect()` on 2–3 years of real 4H data for all five coins; only then tune swing size, discount band and imbalance size — on one coin, checked on the others (§4.6) |
| **P1** | Measure the 2026-12 upgrade | Run the real-data backtest with the old rules (`imbalance_mode="impulse"`, `disp_min=0`, `require_fresh=False`, `sweep_setups=False`, `liquidity_targets=False`) and the new ones, and compare 15m vs 4H entries in paper trading, one change at a time |
| **P2** | Outcome tracking for PAM signals | For each row in `pam_signals`, record whether the stop or the TP was hit first and the result in R, reported by grade (A/B/C). The table already stores entry, stop, TP and R, so only the follow-up job and a stats view are needed |
| **P2** | 15m entries in the paper ticket | Prefill the ticket from a CONFIRMED 15m entry (limit, stop, target) and store the 15m status in the trade snapshot, so the Paper tab can group by it |
| **P2** | Tier criterion 7, "PAM setup" | Confirms LONG/SHORT when a PAM SIGNAL fired in that direction within the last 2 bars (spec §9.2). Deliberately not wired yet: the tier stays at six criteria until PAM has real-data evidence |
| **P2** | Signal outcome tracking for the Tiered Signal System | Record what price did after each `STRONG` signal — the prerequisite for ever knowing whether the six criteria work |
| **P2** | Movers setup outcomes | Record each mover's scenario status when first seen and what followed, so the chips can be judged like Mover Events. Telegram alerts for mover setups only after that |
| **P2** | Longer candle history for PAM | Keep 4H candles in SQLite beyond the 1,000 Binance returns, for backtests and a longer Daily structure |
| **P2** | Backtesting over `signal_history` | 90 days of snapshots already accumulate |
| **P3** | Liquidation cluster API integration | Removes the largest manual dependency (criterion 6, Scenario 1 Target, Scenario 2 cluster check) |
| **P3** | WSGI server + scheduler extraction | Prerequisite for horizontal scaling |
| **P3** | Per-coin threshold tuning | Every threshold is currently global; ZEC and XAUT do not behave like BTC |

---

## Appendix A — Formula Reference

**Taker buy percentage**
```
buy_pct = buySellRatio / (1 + buySellRatio) × 100
```

**Spot/futures volume ratio**
```
ratio = futures_24h_quote_volume / spot_24h_quote_volume
```

**Position/account divergence**
```
gap = position_long_pct − account_long_pct
significance = minimal (|gap| < 5) | meaningful (< 10) | significant (≥ 10)
```

**Top-trader vs retail divergence**
```
divergence ⟺ |global_long − top_long| > 10  AND  (global_long − 50)(top_long − 50) < 0
```

**Rate of Change (4 h closes)**
```
ROC6  = (close[-1] − close[-7]) / close[-7] × 100
ROC14 = (close[-1] − close[-15]) / close[-15] × 100
accelerating ⟺ |ROC6| > |ROC14 / 2|
```

**ATR(14) on 4 h candles**
```
TR      = max(high − low, |high − prev_close|, |low − prev_close|)
ATR     = mean(last 14 TR)
ATR %   = ATR / current_price × 100
```

**Order-book imbalance (top 20 levels, notional-weighted)**
```
bid_pct = Σ(bid_price × bid_qty) / [Σ(bid_price × bid_qty) + Σ(ask_price × ask_qty)] × 100
```

**Layer 3 composite score**
```
score = signal(volume) + signal(structure) + signal(momentum) + signal(order_book)     ∈ [−4, +4]
signal(structure) = +1 if PAM Daily state = BULL, −1 if BEAR, else 0
```

**Take-profit levels (long; invert for short)**
```
minimum = entry × (1 + ATR%/100)
target  = cluster_above × 0.995         or   entry × (1 + 2.5 × ATR%/100)
stretch = cluster2_above × 0.995        or   entry × (1 + 4.0 × ATR%/100)
```

**Risk / reward (long; invert for short)**
```
risk %   = (entry − stop) / entry × 100
reward % = (tp − entry) / entry × 100
R:R      = 1 : (reward % / risk %)
```

**Liquidation proximity**
```
distance_pct = |cluster − current_price| / current_price × 100
confirms ⟺ distance_pct ≤ liq_proximity_pct
```

**ATR multiple (target realism)**
```
atr_multiple = |target %| / ATR %
≤ 2 green   |   2–4 yellow   |   > 4 red
```

---

## Appendix B — Threshold Reference

| Domain | Threshold | Value |
|--------|-----------|-------|
| Funding | Crowded long / crowded short | > 0.05 % / < −0.01 % |
| Long/short | Crowding | > 65 % either side |
| Long/short | Balanced band | 45–55 % |
| Long/short | Divergence gap | > 10 pts **and** opposite sides of 50 |
| Position ratio | Significant divergence | ≥ 10 pts |
| Taker | Aggression (display) | > 60 % / < 40 % |
| Taker | Aggression (criterion 5) | > 55 % |
| Volume ratio | Spot dominant / futures dominant / extreme | < 3 / 8–15 / ≥ 15 |
| Volume divergence | High / low volume | > 1.2× / < 0.8× average |
| Price structure | Vote | PAM Daily state: BULL +1 / BEAR −1 / other 0 |
| PAM | Swing size (Daily and 4H) | reversal ≥ 2.0 × ATR(14) |
| PAM | Equal highs / lows | within 0.10 × ATR |
| PAM | Zone imbalance minimum | 0.10 × ATR, at the impulse candle after the origin |
| PAM | Zone displacement (impulse body) | ≥ 0.8 × ATR |
| PAM | Zone shape | one 4H origin candle, wick to body; 1D zones context only |
| PAM | Sweep reversal window | 6 bars after the sweep |
| PAM | 15m swing size / stop buffer | 2.0 / 0.5 × ATR(15m) |
| PAM | 15m stop floor / tap window | 2 % / 24 h |
| PAM | Discount band / golden band | 0.50–0.886 / 0.618–0.786 retracement |
| PAM | S/R level touch / stop buffer / TP haircut | 0.5 / 0.5 / 0.1 × ATR(4H) |
| PAM | Stop distance (gate G4) | 2–5 % (tighter stops widened to 2 %) |
| PAM | Reward (gate G5) | R ≥ 3 |
| PAM | Grades | A ≥ 70 · B 50–69 · C < 50 |
| PAM | Telegram alert maximum age | 12 h after the trigger bar closed (4H) · 2 h after the shift candle (15m) |
| Momentum | Dead zone | \|ROC6\| < 0.5 % |
| Order book | Imbalance | > 60 % / < 40 % bid share |
| ATR | Volatility bands | < 1 % / 1–2 % / 2–4 % / ≥ 4 % |
| Layer 1 | Minimum indicators for a verdict | 3 |
| Layer 1 | Server verdict threshold | ≥ 4 bullish or bearish |
| Layer 1 | Client verdict threshold | ≥ 6 bullish or bearish |
| Layer 3 | Verdict threshold | \|score\| ≥ 2 |
| Tiers | STRONG / DEVELOPING | ≥ 5 criteria / ≥ 3 criteria |
| Tiers | OI consecutive cycles | 2 (configurable) |
| Tiers | Liquidation proximity | 3 % (configurable to 50 %) |
| TP | ATR multiple bands | ≤ 2 / ≤ 4 / > 4 |
| TP | Cluster haircut | 0.5 % |
| TP | Scenario agreement tolerance | 0.5 pts |
| History | Retention | 90 days |
| History | API query cap | 21 days |

---

## Appendix C — Glossary

**ATR (Average True Range)** — mean of the true ranges of the last 14 candles; the system's unit of "one normal move".

**Cluster (liquidation)** — a price level where a large volume of leveraged positions would be force-closed. Acts as a magnet: forced liquidity attracts price.

**Funding rate** — periodic payment between perpetual futures longs and shorts that keeps the perp tethered to spot. Positive means longs pay shorts.

**Open interest (OI)** — total notional value of open futures contracts. Rising OI means new positions; falling OI means positions closing.

**Taker volume** — volume from orders that crossed the spread and executed immediately. A proxy for aggression and urgency.

**Position ratio vs account ratio** — dollar-weighted positioning versus headcount-weighted positioning. Their divergence exposes whether large or small accounts hold each side.

**Tier** — the Tiered Signal System's classification of current confluence: `NONE`, `DEVELOPING` (3–4 of 6 criteria), or `STRONG` (5–6 of 6, un-contradicted).

**BOS (break of structure)** — a candle close beyond the last unbroken swing in the direction of the trend; the trend continues.

**CHOCH (change of character)** — the first close beyond a swing *against* the trend. It moves the PAM state to PENDING; the new trend is confirmed only by the next break the same way.

**Swing (HH / HL / LH / LL / EQH / EQL)** — a confirmed turning point of at least 2 × ATR, labelled against the previous one of its kind: higher high, higher low, lower high, lower low, or equal high / low (resting liquidity).

**Sweep** — a wick beyond a swing that does not close beyond it: a liquidity grab, not a break.

**Demand / supply zone** — the price area where an impulse that broke structure began. Price often reacts on the first return (a *fresh* zone); a body close through it kills the zone.

**PAM (Price Action Model)** — the rule-based market-structure model in `core/price_action.py` (§4.6).

**R (R-multiple)** — reward measured in units of risk: (target − entry) / (entry − stop) for a long.

**Master Summary** — the six-state collapse of the three layer verdicts: `ALIGNED LONG`, `ALIGNED SHORT`, `DEVELOPING`, `MIXED`, `CAUTION`, `WAIT`.

**Scenario 1 / Scenario 2** — the two independent take-profit derivations: what the market structurally offers, and whether the trader's own target survives three checks. Their comparison is the agreement analysis.

---

## Disclaimer

Infinity is an analysis and decision-support tool. It does not execute trades, hold funds, or provide financial advice. Every verdict, tier, alert and AI narrative it produces is analytical context for a decision made by a human being who bears the full risk of that decision. Cryptocurrency trading involves substantial risk of loss. Past signal behaviour does not predict future results.
