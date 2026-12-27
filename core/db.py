"""
Database module — SQLite backend for Infinity Market Signals Dashboard
======================================================================
Single shared database: data/infinity.db

Tables:
  layer1_manual          — Layer 1 manual input fields (global, not per-coin)
  liquidation_clusters   — AI analysis liq cluster entries (per-coin)
  liq24h_manual          — Market Mechanics 24h liquidations (per-coin)
  exchange_flow_manual   — Market Mechanics exchange net flow (per-coin)
  whale_orders           — Market Mechanics whale order watchlist (per-coin)
  checklist_state        — Pre-Trade Checklist direction + TP state (per-coin) — UNUSED by the UI since 2026-12-14
  position_ratio_manual  — Position Ratio manual fallback (per-coin)
  signal_history         — Layer 1/2/3 periodic snapshots (replaces signal_history.json)
  signal_state           — Tiered signal evaluation state (replaces signal_state.json)
  signal_config          — Signal system configuration (replaces signal_config.json)
  price_alerts           — Price Alerts: per-coin target price + band, one-shot
  mover_events           — Big 24h gainers/losers (live + backfill), for mean-reversion study
  mover_outcomes         — What price did 1h/4h/24h/3d/7d after each mover event
  mover_backfill_progress — Symbols the one-off backfill script has finished (resume marker)

Thread safety: SQLite WAL mode + new connection per operation (no shared state).
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
DB_PATH  = os.path.join(DATA_DIR, "infinity.db")

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS layer1_manual (
    field_key   TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS liquidation_clusters (
    symbol        TEXT PRIMARY KEY,
    cluster_below REAL,
    cluster_above REAL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS liq24h_manual (
    symbol     TEXT PRIMARY KEY,
    longs      REAL,
    shorts     REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exchange_flow_manual (
    symbol     TEXT PRIMARY KEY,
    direction  TEXT,
    size       TEXT,
    notes      TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS whale_orders (
    id         TEXT PRIMARY KEY,
    symbol     TEXT NOT NULL,
    price      REAL NOT NULL,
    size_str   TEXT,
    direction  TEXT,
    status     TEXT DEFAULT 'pending',
    notes      TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checklist_state (
    symbol     TEXT PRIMARY KEY,
    direction  TEXT,
    tp_pct     REAL,
    entry_price REAL,
    stop_loss  REAL,
    position_size REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS position_ratio_manual (
    symbol     TEXT PRIMARY KEY,
    long_pct   REAL,
    short_pct  REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signal_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol        TEXT,
    layer         INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    recorded_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signal_history_sym_layer ON signal_history (symbol, layer, recorded_at);

CREATE TABLE IF NOT EXISTS signal_state (
    symbol              TEXT PRIMARY KEY,
    tier                TEXT NOT NULL,
    direction           TEXT,
    criteria_confirmed  INTEGER,
    criteria_detail_json TEXT,
    long_confirmed      INTEGER,
    short_confirmed     INTEGER,
    master_summary      TEXT,
    entered_tier_at     TEXT,
    last_evaluated_at   TEXT,
    last_notified_tier  TEXT
);

CREATE TABLE IF NOT EXISTS signal_config (
    config_key  TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drawings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol      TEXT NOT NULL,              -- e.g. BTCUSDT
    market      TEXT NOT NULL DEFAULT 'spot',
    kind        TEXT NOT NULL,              -- zone | level | trend | note
    p1          REAL NOT NULL,
    p2          REAL,                       -- zone: other edge; trend: second point
    t1          INTEGER NOT NULL,           -- epoch ms (4H candle open) of the first point
    t2          INTEGER,                    -- trend: second point
    dir         TEXT,                       -- note: up | down | NULL
    text        TEXT,
    price_at    REAL,                       -- last close when drawn
    status      TEXT NOT NULL DEFAULT 'open',   -- open | right | wrong
    created_ms  INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    reviewed_at TEXT,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drawings_symbol ON drawings(symbol, market);

CREATE TABLE IF NOT EXISTS manual_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    at_utc      TEXT NOT NULL,              -- ISO-8601 UTC, e.g. 2027-01-27T19:00:00Z
    time_known  INTEGER NOT NULL DEFAULT 1, -- 0: only the day is known
    coin        TEXT,                       -- optional base, e.g. SPCXB
    impact      TEXT NOT NULL DEFAULT 'medium',
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_alerts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    coin                 TEXT NOT NULL,
    target_price         REAL NOT NULL,
    alert_pct            REAL NOT NULL,
    status               TEXT NOT NULL DEFAULT 'active',
    note                 TEXT,
    notify_on_touch      INTEGER NOT NULL DEFAULT 0,
    approach_notified_at TEXT,
    touched_notified_at  TEXT,
    last_price           REAL,
    created_at           TEXT NOT NULL,
    triggered_at         TEXT,
    expires_at           TEXT,
    updated_at           TEXT NOT NULL,
    market               TEXT NOT NULL DEFAULT 'spot'   -- 'spot' | 'futures': where the price is read
);
CREATE INDEX IF NOT EXISTS idx_price_alerts_status ON price_alerts (status, coin);

CREATE TABLE IF NOT EXISTS mover_events (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol             TEXT NOT NULL,
    market             TEXT NOT NULL,              -- 'spot' | 'futures'
    detected_at        INTEGER NOT NULL,           -- UTC epoch ms
    direction          TEXT NOT NULL,              -- 'gain' | 'loss'
    change_24h_pct     REAL NOT NULL,
    price_at_detection REAL NOT NULL,
    quote_volume_24h   REAL NOT NULL,
    vol_ratio_7d       REAL,                       -- 24h quote vol / avg daily quote vol of the prior 7 days
    funding_rate       REAL,                       -- futures only; raw fraction (0.0001 = 0.01%)
    oi_change_24h_pct  REAL,                       -- futures only
    source             TEXT NOT NULL,              -- 'live' | 'backfill'
    UNIQUE (symbol, market, detected_at)
);
CREATE INDEX IF NOT EXISTS idx_mover_events_cooldown ON mover_events (symbol, market, direction, detected_at);
CREATE INDEX IF NOT EXISTS idx_mover_events_time ON mover_events (detected_at);

CREATE TABLE IF NOT EXISTS mover_outcomes (
    event_id          INTEGER NOT NULL REFERENCES mover_events(id) ON DELETE CASCADE,
    horizon           TEXT NOT NULL,               -- '1h' | '4h' | '24h' | '3d' | '7d'
    price_at_horizon  REAL,                        -- NULL = no data (see note); never retried
    return_pct        REAL,
    max_up_pct        REAL,
    max_down_pct      REAL,
    note              TEXT,
    filled_at         INTEGER NOT NULL,            -- UTC epoch ms
    PRIMARY KEY (event_id, horizon)
);

CREATE TABLE IF NOT EXISTS mover_backfill_progress (
    symbol      TEXT NOT NULL,
    market      TEXT NOT NULL,
    events      INTEGER NOT NULL,
    finished_at INTEGER NOT NULL,
    PRIMARY KEY (symbol, market)
);

-- Price Action Model SIGNALs already handled by the Telegram job (one row each).
CREATE TABLE IF NOT EXISTS bos_alerts (           -- structure breaks already handled (one message each)
    symbol   TEXT NOT NULL,
    tf       TEXT NOT NULL,                        -- '4H' | '1D'
    bar_time INTEGER NOT NULL,                     -- open of the breaking candle, UTC epoch ms
    type     TEXT NOT NULL,                        -- 'BOS_UP' | 'BOS_DN'
    sent_at  INTEGER NOT NULL,
    PRIMARY KEY (symbol, tf, bar_time, type)
);

CREATE TABLE IF NOT EXISTS pam_signals (
    symbol     TEXT NOT NULL,                      -- e.g. 'BTCUSDT'
    bar_time   TEXT NOT NULL,                      -- trigger 4H bar open, ISO-8601 UTC
    side       TEXT NOT NULL,                      -- 'LONG' | 'SHORT'
    grade      TEXT NOT NULL,                      -- 'A' | 'B' | 'C' (tier(score))
    score      REAL,
    entry      REAL NOT NULL,
    stop       REAL NOT NULL,
    tp         REAL NOT NULL,
    stop_pct   REAL NOT NULL,
    r          REAL NOT NULL,
    tp_source  TEXT,
    sent_at    INTEGER NOT NULL,                   -- UTC epoch ms (when handled)
    sent       INTEGER NOT NULL DEFAULT 1,         -- 0 = recorded while Telegram alerts were off
    setup      TEXT DEFAULT 'pullback',            -- 'pullback' | 'sweep' (4H) | 'ltf' (15m confirmation)
    order_type TEXT DEFAULT 'market',              -- 'market' | 'limit'
    PRIMARY KEY (symbol, bar_time, side)
);

-- Paper trading (core/paper.py): practice trades on live prices, no exchange.
CREATE TABLE IF NOT EXISTS paper_trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL,
    symbol         TEXT NOT NULL,                  -- e.g. 'BTCUSDT'
    market         TEXT NOT NULL,                  -- 'spot' | 'futures'
    side           TEXT NOT NULL,                  -- 'LONG' | 'SHORT'
    order_type     TEXT NOT NULL,                  -- 'market' | 'limit'
    status         TEXT NOT NULL,                  -- 'pending' | 'open' | 'closed' | 'cancelled' | 'expired'
    limit_price    REAL,
    entry          REAL,                           -- fill price (NULL while pending)
    stop           REAL NOT NULL,                  -- current stop (may be edited)
    initial_stop   REAL NOT NULL,
    tp             REAL NOT NULL,
    risk_usd       REAL NOT NULL,                  -- risk chosen on the ticket
    position_usd   REAL NOT NULL,
    leverage       INTEGER NOT NULL,
    risk_per_unit  REAL,                           -- |fill - stop at fill|: the R unit
    created_ms     INTEGER NOT NULL,               -- UTC epoch ms
    filled_ms      INTEGER,
    closed_ms      INTEGER,
    expires_ms     INTEGER,
    last_ms        INTEGER NOT NULL,               -- open time of the last 1m candle replayed
    exit_price     REAL,
    exit_reason    TEXT,                           -- 'tp' | 'sl' | 'manual'
    r_multiple     REAL,
    pnl_usd        REAL,
    fees_usd       REAL,
    mae_r          REAL,
    mfe_r          REAL,
    ambiguous      INTEGER NOT NULL DEFAULT 0,     -- stop and target in one candle (stop counted)
    rules_ok       INTEGER NOT NULL DEFAULT 1,     -- no sizing or risk-gate warning at placement
    warnings_json  TEXT NOT NULL DEFAULT '[]',
    snapshot_json  TEXT NOT NULL DEFAULT '{}',     -- the system's view at placement
    note           TEXT
);
CREATE INDEX IF NOT EXISTS idx_paper_trades_status ON paper_trades (status, market, symbol);
CREATE INDEX IF NOT EXISTS idx_paper_trades_run ON paper_trades (run_id, closed_ms);

CREATE TABLE IF NOT EXISTS paper_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id   INTEGER NOT NULL REFERENCES paper_trades(id) ON DELETE CASCADE,
    at         INTEGER NOT NULL,                   -- UTC epoch ms (candle open time for fill / close / expire)
    type       TEXT NOT NULL,                      -- 'placed' | 'fill' | 'close' | 'expire' | 'cancel' | 'edit'
    data_json  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_paper_events_trade ON paper_events (trade_id, id);

CREATE TABLE IF NOT EXISTS paper_config (
    config_key  TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL
);
"""

_DEFAULT_CONFIG = {
    "liq_proximity_pct":       3.0,
    "oi_consecutive_cycles":   2,
    "telegram_enabled":        True,
    "tp_achievability_in_msg": True,
}


# ── Connection ────────────────────────────────────────────────────────────────


@contextmanager
def _conn():
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db() -> None:
    """Create all tables and indexes if they don't exist. Safe to call repeatedly."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with _conn() as c:
        c.executescript(SCHEMA)
        _add_missing_columns(c)


# Columns added after a table first shipped: CREATE TABLE IF NOT EXISTS does not add
# them to an existing database, so they are added here (idempotent).
_ADDED_COLUMNS = {
    "pam_signals": (("setup", "TEXT DEFAULT 'pullback'"), ("order_type", "TEXT DEFAULT 'market'")),
    "price_alerts": (("market", "TEXT NOT NULL DEFAULT 'spot'"),),
}


def _add_missing_columns(c) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cutoff(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── Layer 1 manual ────────────────────────────────────────────────────────────


def l1_get_all() -> dict:
    """Return all Layer 1 manual fields as {field_key: value_dict}."""
    with _conn() as c:
        rows = c.execute("SELECT field_key, value_json FROM layer1_manual").fetchall()
    result = {}
    for row in rows:
        try:
            result[row["field_key"]] = json.loads(row["value_json"])
        except (json.JSONDecodeError, TypeError):
            pass
    return result


def l1_upsert(field_key: str, value_dict: dict) -> None:
    """Upsert one Layer 1 manual field. value_dict is stored as JSON."""
    with _conn() as c:
        c.execute(
            "INSERT INTO layer1_manual (field_key, value_json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(field_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (field_key, json.dumps(value_dict), _now()),
        )


def l1_upsert_raw(field_key: str, value_json_str: str) -> None:
    """Upsert with a pre-serialized JSON string (used during flat-file migration)."""
    with _conn() as c:
        c.execute(
            "INSERT INTO layer1_manual (field_key, value_json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(field_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (field_key, value_json_str, _now()),
        )


# ── Liquidation clusters ──────────────────────────────────────────────────────


def liq_clusters_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT cluster_below, cluster_above, updated_at FROM liquidation_clusters WHERE symbol=?",
            (symbol,),
        ).fetchone()
    if not row:
        return {"cluster_below": None, "cluster_above": None, "updated_at": None}
    return dict(row)


def liq_clusters_upsert(symbol: str, cluster_below: Optional[float],
                          cluster_above: Optional[float]) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO liquidation_clusters (symbol, cluster_below, cluster_above, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET cluster_below=excluded.cluster_below, "
            "cluster_above=excluded.cluster_above, updated_at=excluded.updated_at",
            (symbol, cluster_below, cluster_above, _now()),
        )


def liq_clusters_get_all() -> dict:
    """Return all liq clusters as {symbol: {cluster_below, cluster_above, updated_at}}."""
    with _conn() as c:
        rows = c.execute(
            "SELECT symbol, cluster_below, cluster_above, updated_at FROM liquidation_clusters"
        ).fetchall()
    return {row["symbol"]: dict(row) for row in rows}


# ── 24h Liquidations ──────────────────────────────────────────────────────────


def liq24h_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT longs, shorts, updated_at FROM liq24h_manual WHERE symbol=?", (symbol,)
        ).fetchone()
    if not row:
        return {"longs": None, "shorts": None, "updated_at": None}
    return dict(row)


def liq24h_upsert(symbol: str, longs: Optional[float], shorts: Optional[float]) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO liq24h_manual (symbol, longs, shorts, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET longs=excluded.longs, shorts=excluded.shorts, updated_at=excluded.updated_at",
            (symbol, longs, shorts, _now()),
        )


def liq24h_get_all() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT symbol, longs, shorts, updated_at FROM liq24h_manual").fetchall()
    return {row["symbol"]: dict(row) for row in rows}


# ── Exchange net flow ─────────────────────────────────────────────────────────


def ef_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT direction, size, notes, updated_at FROM exchange_flow_manual WHERE symbol=?",
            (symbol,),
        ).fetchone()
    if not row:
        return {"direction": None, "size": None, "notes": None, "updated_at": None}
    return dict(row)


def ef_upsert(symbol: str, direction: Optional[str],
               size: Optional[str], notes: Optional[str]) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO exchange_flow_manual (symbol, direction, size, notes, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET direction=excluded.direction, size=excluded.size, "
            "notes=excluded.notes, updated_at=excluded.updated_at",
            (symbol, direction, size, notes, _now()),
        )


def ef_get_all() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT symbol, direction, size, notes, updated_at FROM exchange_flow_manual").fetchall()
    return {row["symbol"]: dict(row) for row in rows}


# ── Whale orders ──────────────────────────────────────────────────────────────


def whale_get(symbol: str) -> list:
    with _conn() as c:
        rows = c.execute(
            "SELECT id, symbol, price, size_str, direction, status, notes, created_at, updated_at "
            "FROM whale_orders WHERE symbol=? ORDER BY created_at ASC",
            (symbol,),
        ).fetchall()
    return [dict(r) for r in rows]


def whale_get_all() -> dict:
    """Return all whale orders grouped by symbol."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, symbol, price, size_str, direction, status, notes, created_at, updated_at "
            "FROM whale_orders ORDER BY symbol, created_at ASC"
        ).fetchall()
    result: dict = {}
    for row in rows:
        sym = row["symbol"]
        result.setdefault(sym, []).append(dict(row))
    return result


def whale_insert(symbol: str, order_id: str, price: float, size_str: Optional[str],
                  direction: Optional[str], notes: Optional[str]) -> None:
    now = _now()
    with _conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO whale_orders "
            "(id, symbol, price, size_str, direction, status, notes, created_at, updated_at) "
            "VALUES (?,?,?,?,?,'pending',?,?,?)",
            (order_id, symbol, price, size_str, direction, notes, now, now),
        )


def whale_update_status(order_id: str, status: str) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE whale_orders SET status=?, updated_at=? WHERE id=?",
            (status, _now(), order_id),
        )


def whale_delete(order_id: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM whale_orders WHERE id=?", (order_id,))


# ── Checklist state ───────────────────────────────────────────────────────────
# UNUSED: Checklist tab removed from UI 2026-12-14 — table and helpers kept
# (data preserved, reversible). checklist_get_all() is still read by
# web/app.py::_load_tp_state() for the Tiered Signal Telegram message.


def checklist_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT direction, tp_pct, entry_price, stop_loss, position_size, updated_at "
            "FROM checklist_state WHERE symbol=?",
            (symbol,),
        ).fetchone()
    if not row:
        return {"direction": "long", "tp_pct": None, "entry_price": None,
                "stop_loss": None, "position_size": None, "updated_at": None}
    return dict(row)


def checklist_get_all() -> dict:
    with _conn() as c:
        rows = c.execute(
            "SELECT symbol, direction, tp_pct, entry_price, stop_loss, position_size, updated_at "
            "FROM checklist_state"
        ).fetchall()
    return {row["symbol"]: dict(row) for row in rows}


def checklist_upsert(symbol: str, **kwargs) -> None:
    """Upsert checklist state. Only provided kwargs are written."""
    existing = checklist_get(symbol)
    for k, v in kwargs.items():
        if k in ("direction", "tp_pct", "entry_price", "stop_loss", "position_size"):
            existing[k] = v
    with _conn() as c:
        c.execute(
            "INSERT INTO checklist_state "
            "(symbol, direction, tp_pct, entry_price, stop_loss, position_size, updated_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET direction=excluded.direction, tp_pct=excluded.tp_pct, "
            "entry_price=excluded.entry_price, stop_loss=excluded.stop_loss, "
            "position_size=excluded.position_size, updated_at=excluded.updated_at",
            (symbol, existing.get("direction"), existing.get("tp_pct"), existing.get("entry_price"),
             existing.get("stop_loss"), existing.get("position_size"), _now()),
        )


# ── Position ratio manual ─────────────────────────────────────────────────────


def position_ratio_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT long_pct, short_pct, updated_at FROM position_ratio_manual WHERE symbol=?",
            (symbol,),
        ).fetchone()
    if not row:
        return {"long_pct": None, "short_pct": None, "updated_at": None}
    return dict(row)


def position_ratio_get_all() -> dict:
    with _conn() as c:
        rows = c.execute(
            "SELECT symbol, long_pct, short_pct, updated_at FROM position_ratio_manual"
        ).fetchall()
    return {row["symbol"]: dict(row) for row in rows}


def position_ratio_upsert(symbol: str, long_pct: Optional[float],
                            short_pct: Optional[float]) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO position_ratio_manual (symbol, long_pct, short_pct, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET long_pct=excluded.long_pct, short_pct=excluded.short_pct, updated_at=excluded.updated_at",
            (symbol, long_pct, short_pct, _now()),
        )


# ── Signal history ────────────────────────────────────────────────────────────


def signal_history_insert(symbol: Optional[str], layer: int, snapshot: dict) -> None:
    recorded_at = snapshot.get("ts") or _now()
    with _conn() as c:
        c.execute(
            "INSERT INTO signal_history (symbol, layer, snapshot_json, recorded_at) VALUES (?,?,?,?)",
            (symbol, layer, json.dumps(snapshot), recorded_at),
        )


def signal_history_get(symbol: Optional[str], layer: int, days: float) -> list:
    cutoff = _cutoff(days)
    with _conn() as c:
        if symbol is None:
            rows = c.execute(
                "SELECT snapshot_json FROM signal_history WHERE layer=? AND recorded_at>=? ORDER BY recorded_at ASC",
                (layer, cutoff),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT snapshot_json FROM signal_history WHERE symbol=? AND layer=? AND recorded_at>=? ORDER BY recorded_at ASC",
                (symbol, layer, cutoff),
            ).fetchall()
    result = []
    for row in rows:
        try:
            result.append(json.loads(row[0]))
        except (json.JSONDecodeError, TypeError):
            pass
    return result


def signal_history_cleanup(retention_days: int = 90) -> None:
    cutoff = _cutoff(retention_days)
    with _conn() as c:
        c.execute("DELETE FROM signal_history WHERE recorded_at < ?", (cutoff,))


def signal_history_recent_layer2(symbol: str, n: int) -> list:
    """Return the last n Layer 2 snapshots for a symbol (newest last)."""
    with _conn() as c:
        rows = c.execute(
            "SELECT snapshot_json FROM signal_history WHERE symbol=? AND layer=2 "
            "ORDER BY recorded_at DESC LIMIT ?",
            (symbol, n),
        ).fetchall()
    result = []
    for row in reversed(rows):
        try:
            result.append(json.loads(row[0]))
        except (json.JSONDecodeError, TypeError):
            pass
    return result


# ── Signal state ──────────────────────────────────────────────────────────────


def signal_state_get_all() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT * FROM signal_state").fetchall()
    result = {}
    for row in rows:
        d = dict(row)
        try:
            d["criteria_detail"] = json.loads(d.pop("criteria_detail_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            d["criteria_detail"] = {}
        result[d["symbol"]] = d
    return result


def signal_state_get(symbol: str) -> dict:
    with _conn() as c:
        row = c.execute("SELECT * FROM signal_state WHERE symbol=?", (symbol,)).fetchone()
    if not row:
        return {}
    d = dict(row)
    try:
        d["criteria_detail"] = json.loads(d.pop("criteria_detail_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        d["criteria_detail"] = {}
    return d


def signal_state_upsert(symbol: str, data: dict) -> None:
    criteria_json = json.dumps(data.get("criteria_detail", {}))
    with _conn() as c:
        c.execute(
            "INSERT INTO signal_state "
            "(symbol, tier, direction, criteria_confirmed, criteria_detail_json, "
            "long_confirmed, short_confirmed, master_summary, entered_tier_at, "
            "last_evaluated_at, last_notified_tier) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET tier=excluded.tier, direction=excluded.direction, "
            "criteria_confirmed=excluded.criteria_confirmed, criteria_detail_json=excluded.criteria_detail_json, "
            "long_confirmed=excluded.long_confirmed, short_confirmed=excluded.short_confirmed, "
            "master_summary=excluded.master_summary, entered_tier_at=excluded.entered_tier_at, "
            "last_evaluated_at=excluded.last_evaluated_at, last_notified_tier=excluded.last_notified_tier",
            (symbol, data.get("tier", "NONE"), data.get("direction"),
             data.get("criteria_confirmed"), criteria_json,
             data.get("long_confirmed"), data.get("short_confirmed"),
             data.get("master_summary"), data.get("entered_tier_at"),
             data.get("last_evaluated_at"), data.get("last_notified_tier")),
        )


def signal_state_set_notified(symbol: str, tier: str) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE signal_state SET last_notified_tier=? WHERE symbol=?", (tier, symbol)
        )


# ── Signal config ─────────────────────────────────────────────────────────────


def signal_config_get_all() -> dict:
    with _conn() as c:
        rows = c.execute("SELECT config_key, value_json FROM signal_config").fetchall()
    cfg = dict(_DEFAULT_CONFIG)
    for row in rows:
        try:
            cfg[row["config_key"]] = json.loads(row["value_json"])
        except (json.JSONDecodeError, TypeError):
            pass
    return cfg


def signal_config_set(key: str, value: Any) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO signal_config (config_key, value_json) VALUES (?,?) "
            "ON CONFLICT(config_key) DO UPDATE SET value_json=excluded.value_json",
            (key, json.dumps(value)),
        )


def signal_config_set_all(cfg: dict) -> None:
    for k, v in cfg.items():
        signal_config_set(k, v)


# ── Price alerts ──────────────────────────────────────────────────────────────
# One row per target. Several alerts per coin are allowed, at different prices.
# Rows are one-shot: a successful send moves status to 'triggered' and the
# checker stops looking at them (see core/price_alerts.py).

_PA_COLUMNS = ("id", "coin", "target_price", "alert_pct", "status", "note",
               "notify_on_touch", "approach_notified_at", "touched_notified_at",
               "last_price", "created_at", "triggered_at", "expires_at", "updated_at",
               "market")

# Fields callers may write through price_alerts_update().
_PA_WRITABLE = ("coin", "target_price", "alert_pct", "status", "note",
                "notify_on_touch", "approach_notified_at", "touched_notified_at",
                "last_price", "triggered_at", "expires_at")


def _pa_row(row) -> dict:
    d = dict(row)
    d["notify_on_touch"] = bool(d.get("notify_on_touch"))
    return d


def price_alerts_insert(coin: str, target_price: float, alert_pct: float,
                         note: Optional[str] = None, notify_on_touch: bool = False,
                         expires_at: Optional[str] = None, market: str = "spot") -> dict:
    """Create one alert and return the stored row (including its new id)."""
    now = _now()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO price_alerts "
            "(coin, target_price, alert_pct, status, note, notify_on_touch, "
            "created_at, expires_at, updated_at, market) "
            "VALUES (?,?,?,'active',?,?,?,?,?,?)",
            (coin, target_price, alert_pct, note, 1 if notify_on_touch else 0,
             now, expires_at, now, market or "spot"),
        )
        row = c.execute("SELECT * FROM price_alerts WHERE id=?", (cur.lastrowid,)).fetchone()
    return _pa_row(row)


def price_alerts_get(alert_id: int) -> Optional[dict]:
    with _conn() as c:
        row = c.execute("SELECT * FROM price_alerts WHERE id=?", (alert_id,)).fetchone()
    return _pa_row(row) if row else None


def price_alerts_get_all(status: Optional[str] = None) -> list:
    """All alerts, newest first. `status` filters to one of active/triggered/cancelled."""
    with _conn() as c:
        if status:
            rows = c.execute(
                "SELECT * FROM price_alerts WHERE status=? ORDER BY created_at DESC, id DESC",
                (status,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM price_alerts ORDER BY created_at DESC, id DESC"
            ).fetchall()
    return [_pa_row(r) for r in rows]


def price_alerts_active_coins() -> list:
    """Distinct coins with at least one active alert — drives which symbols the
    scheduler needs a 1m kline window for."""
    with _conn() as c:
        rows = c.execute(
            "SELECT DISTINCT coin FROM price_alerts WHERE status='active' ORDER BY coin"
        ).fetchall()
    return [r["coin"] for r in rows]


def price_alerts_active_keys() -> list:
    """Distinct (coin, market) pairs with at least one active alert."""
    with _conn() as c:
        rows = c.execute(
            "SELECT DISTINCT coin, COALESCE(market, 'spot') AS market FROM price_alerts "
            "WHERE status='active' ORDER BY coin"
        ).fetchall()
    return [(r["coin"], r["market"]) for r in rows]


def price_alerts_active_targets(coin: str) -> list:
    """Target prices of a coin's active alerts (any market): its manual levels."""
    with _conn() as c:
        rows = c.execute(
            "SELECT target_price FROM price_alerts WHERE status='active' AND coin=? "
            "ORDER BY target_price", ((coin or "").upper(),)
        ).fetchall()
    return [float(r["target_price"]) for r in rows]


def price_alerts_update(alert_id: int, **fields) -> Optional[dict]:
    """Patch the given columns on one alert. Unknown keys are ignored.
    Returns the updated row, or None if the id does not exist."""
    sets = {k: v for k, v in fields.items() if k in _PA_WRITABLE}
    if not sets:
        return price_alerts_get(alert_id)
    if "notify_on_touch" in sets:
        sets["notify_on_touch"] = 1 if sets["notify_on_touch"] else 0

    assignments = ", ".join(f"{k}=?" for k in sets)
    with _conn() as c:
        c.execute(
            f"UPDATE price_alerts SET {assignments}, updated_at=? WHERE id=?",
            (*sets.values(), _now(), alert_id),
        )
        row = c.execute("SELECT * FROM price_alerts WHERE id=?", (alert_id,)).fetchone()
    return _pa_row(row) if row else None


def price_alerts_delete(alert_id: int) -> bool:
    """Remove one alert. False if it did not exist."""
    with _conn() as c:
        cur = c.execute("DELETE FROM price_alerts WHERE id=?", (alert_id,))
        return cur.rowcount > 0


# ── Drawings (your chart analysis, kept for review) ──────────────────────────
_DRAW_EDIT = {"status", "text", "p1", "p2", "t1", "t2", "dir"}


def drawings_list(symbol=None, market=None, status=None, since_ms=None, limit=500) -> list:
    q, a = "SELECT * FROM drawings WHERE 1=1", []
    if symbol: q += " AND symbol=?"; a.append(symbol)
    if market: q += " AND market=?"; a.append(market)
    if status: q += " AND status=?"; a.append(status)
    if since_ms: q += " AND created_ms>=?"; a.append(int(since_ms))
    q += " ORDER BY created_ms DESC LIMIT ?"; a.append(int(limit))
    with _conn() as c:
        return [dict(r) for r in c.execute(q, a).fetchall()]


def drawing_get(did: int):
    with _conn() as c:
        r = c.execute("SELECT * FROM drawings WHERE id=?", (did,)).fetchone()
    return dict(r) if r else None


def drawing_insert(d: dict) -> dict:
    now = _now()
    cols = ["symbol", "market", "kind", "p1", "p2", "t1", "t2", "dir", "text", "price_at", "created_ms"]
    with _conn() as c:
        cur = c.execute(
            f"INSERT INTO drawings ({','.join(cols)}, status, created_at, updated_at) "
            f"VALUES ({','.join('?' * len(cols))}, 'open', ?, ?)", [d.get(k) for k in cols] + [now, now])
        did = cur.lastrowid
    return drawing_get(did)


def drawing_update(did: int, **fields):
    f = {k: v for k, v in fields.items() if k in _DRAW_EDIT}
    if not f:
        return drawing_get(did)
    now = _now()
    if "status" in f:
        f["reviewed_at"] = now if f["status"] in ("right", "wrong") else None
    sets = ", ".join(f"{k}=?" for k in f) + ", updated_at=?"
    with _conn() as c:
        n = c.execute(f"UPDATE drawings SET {sets} WHERE id=?", list(f.values()) + [now, did]).rowcount
    return drawing_get(did) if n else None


def drawing_delete(did: int) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM drawings WHERE id=?", (did,)).rowcount > 0


# ── Manual events (the Events list) ──────────────────────────────────────────

def manual_events_all() -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM manual_events ORDER BY at_utc").fetchall()
    return [dict(r) for r in rows]


def manual_event_insert(title: str, at_utc: str, time_known: bool = True, coin=None,
                        impact: str = "medium", note=None) -> dict:
    now = _now()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO manual_events (title, at_utc, time_known, coin, impact, note, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (title, at_utc, 1 if time_known else 0, coin, impact, note, now, now))
        row = c.execute("SELECT * FROM manual_events WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def manual_event_delete(event_id: int) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM manual_events WHERE id=?", (event_id,)).rowcount > 0


# ── Mover events ──────────────────────────────────────────────────────────────

_MOVER_EVENT_COLS = ("symbol", "market", "detected_at", "direction", "change_24h_pct",
                     "price_at_detection", "quote_volume_24h", "vol_ratio_7d",
                     "funding_rate", "oi_change_24h_pct", "source")
_MOVER_OUTCOME_COLS = ("horizon", "price_at_horizon", "return_pct", "max_up_pct",
                       "max_down_pct", "note", "filled_at")


def mover_event_insert(event: dict, outcomes: Optional[list] = None) -> Optional[int]:
    """Insert one event (and optionally its outcome rows) in one transaction.
    Returns the new id, or None if (symbol, market, detected_at) already exists."""
    with _conn() as c:
        cur = c.execute(
            f"INSERT OR IGNORE INTO mover_events ({','.join(_MOVER_EVENT_COLS)}) "
            f"VALUES ({','.join('?' * len(_MOVER_EVENT_COLS))})",
            tuple(event.get(k) for k in _MOVER_EVENT_COLS),
        )
        if cur.rowcount == 0:
            return None
        event_id = cur.lastrowid
        if outcomes:
            _mover_outcomes_write(c, event_id, outcomes)
        return event_id


def _mover_outcomes_write(c, event_id: int, outcomes: list) -> None:
    c.executemany(
        f"INSERT OR IGNORE INTO mover_outcomes (event_id,{','.join(_MOVER_OUTCOME_COLS)}) "
        f"VALUES (?,{','.join('?' * len(_MOVER_OUTCOME_COLS))})",
        [(event_id, *(o.get(k) for k in _MOVER_OUTCOME_COLS)) for o in outcomes],
    )


def mover_outcomes_insert(event_id: int, outcomes: list) -> None:
    with _conn() as c:
        _mover_outcomes_write(c, event_id, outcomes)


def mover_event_near(symbol: str, market: str, direction: str, ts_ms: int, window_ms: int) -> bool:
    """True if an event for symbol+market+direction exists within ±window_ms of ts_ms."""
    with _conn() as c:
        row = c.execute(
            "SELECT 1 FROM mover_events WHERE symbol=? AND market=? AND direction=? "
            "AND detected_at > ? AND detected_at < ? LIMIT 1",
            (symbol, market, direction, ts_ms - window_ms, ts_ms + window_ms),
        ).fetchone()
    return row is not None


def mover_events_incomplete(n_horizons: int) -> list:
    """Events with fewer than n_horizons outcome rows, oldest first, each with
    a `have` set of the horizons already stored."""
    with _conn() as c:
        rows = c.execute(
            "SELECT e.*, (SELECT group_concat(horizon) FROM mover_outcomes o WHERE o.event_id=e.id) AS have "
            "FROM mover_events e "
            "WHERE (SELECT count(*) FROM mover_outcomes o WHERE o.event_id=e.id) < ? "
            "ORDER BY e.detected_at ASC",
            (n_horizons,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["have"] = set(filter(None, (d.get("have") or "").split(",")))
        out.append(d)
    return out


def mover_events_query(direction: Optional[str] = None, market: Optional[str] = None,
                       min_change: float = 0.0, min_vol_ratio: float = 0.0,
                       source: Optional[str] = None, limit: Optional[int] = None) -> list:
    """Events matching the filters, newest first, each with an `outcomes`
    dict {horizon: outcome row}. A horizon absent from the dict is pending."""
    where, args = ["ABS(change_24h_pct) >= ?"], [min_change]
    if direction:
        where.append("direction = ?"); args.append(direction)
    if market:
        where.append("market = ?"); args.append(market)
    if source:
        where.append("source = ?"); args.append(source)
    if min_vol_ratio > 0:
        where.append("vol_ratio_7d >= ?"); args.append(min_vol_ratio)
    sql = f"SELECT * FROM mover_events WHERE {' AND '.join(where)} ORDER BY detected_at DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    with _conn() as c:
        events = [dict(r) for r in c.execute(sql, args).fetchall()]
        by_id = {e["id"]: e for e in events}
        for e in events:
            e["outcomes"] = {}
        ids = list(by_id)
        for i in range(0, len(ids), 900):          # SQLite variable limit
            chunk = ids[i:i + 900]
            for o in c.execute(
                f"SELECT * FROM mover_outcomes WHERE event_id IN ({','.join('?' * len(chunk))})", chunk
            ).fetchall():
                o = dict(o)
                by_id[o.pop("event_id")]["outcomes"][o["horizon"]] = o
    return events


def mover_backfill_done(symbol: str, market: str) -> bool:
    with _conn() as c:
        return c.execute("SELECT 1 FROM mover_backfill_progress WHERE symbol=? AND market=?",
                         (symbol, market)).fetchone() is not None


def mover_backfill_mark(symbol: str, market: str, events: int, ts_ms: int) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO mover_backfill_progress (symbol, market, events, finished_at) VALUES (?,?,?,?) "
            "ON CONFLICT(symbol, market) DO UPDATE SET events=excluded.events, finished_at=excluded.finished_at",
            (symbol, market, events, ts_ms),
        )


def mover_backfill_reset(market: Optional[str] = None) -> None:
    with _conn() as c:
        if market:
            c.execute("DELETE FROM mover_backfill_progress WHERE market=?", (market,))
        else:
            c.execute("DELETE FROM mover_backfill_progress")


# ── Price Action Model signals ────────────────────────────────────────────────

_PAM_SIGNAL_COLS = ("symbol", "bar_time", "side", "grade", "score", "entry", "stop",
                    "tp", "stop_pct", "r", "tp_source", "sent_at", "sent", "setup", "order_type")


def bos_alert_exists(symbol: str, tf: str, bar_time: int, type_: str) -> bool:
    with _conn() as c:
        return c.execute("SELECT 1 FROM bos_alerts WHERE symbol=? AND tf=? AND bar_time=? AND type=?",
                         (symbol, tf, bar_time, type_)).fetchone() is not None


def bos_alert_insert(symbol: str, tf: str, bar_time: int, type_: str, sent_at: int) -> None:
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO bos_alerts VALUES (?,?,?,?,?)", (symbol, tf, bar_time, type_, sent_at))


def pam_signal_exists(symbol: str, bar_time: str, side: str) -> bool:
    with _conn() as c:
        row = c.execute("SELECT 1 FROM pam_signals WHERE symbol=? AND bar_time=? AND side=?",
                        (symbol, bar_time, side)).fetchone()
    return row is not None


def pam_signal_insert(sig: dict) -> bool:
    """Record a sent signal. False if (symbol, bar_time, side) was already recorded."""
    with _conn() as c:
        cur = c.execute(
            f"INSERT OR IGNORE INTO pam_signals ({','.join(_PAM_SIGNAL_COLS)}) "
            f"VALUES ({','.join('?' * len(_PAM_SIGNAL_COLS))})",
            tuple(sig.get(k, {"setup": "pullback", "order_type": "market"}.get(k)) for k in _PAM_SIGNAL_COLS),
        )
        return cur.rowcount == 1


def pam_signals_recent(symbol: Optional[str] = None, limit: int = 50) -> list:
    with _conn() as c:
        if symbol:
            rows = c.execute("SELECT * FROM pam_signals WHERE symbol=? ORDER BY bar_time DESC LIMIT ?",
                             (symbol, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM pam_signals ORDER BY bar_time DESC LIMIT ?",
                             (limit,)).fetchall()
    return [dict(r) for r in rows]


# ── Paper trading ─────────────────────────────────────────────────────────────
# Trades are the dicts core/paper.py works on, plus symbol / market / run_id /
# note / snapshot. Rows come back with `warnings` and `snapshot` decoded and
# `ambiguous` / `rules_ok` as booleans; the *_json columns are not returned.

PAPER_STATUSES = ("pending", "open", "closed", "cancelled", "expired")
PAPER_EVENT_TYPES = ("placed", "fill", "close", "expire", "cancel", "edit")
_PAPER_COLS = ("run_id", "symbol", "market", "side", "order_type", "status", "limit_price",
               "entry", "stop", "initial_stop", "tp", "risk_usd", "position_usd", "leverage",
               "risk_per_unit", "created_ms", "filled_ms", "closed_ms", "expires_ms", "last_ms",
               "exit_price", "exit_reason", "r_multiple", "pnl_usd", "fees_usd", "mae_r", "mfe_r",
               "ambiguous", "rules_ok", "warnings_json", "snapshot_json", "note")
_PAPER_DEFAULTS = {"start_equity": 1000.0, "run_id": 1, "telegram": True, "limit_expiry_hours": 48}


def _paper_row(row) -> dict:
    d = dict(row)
    d["ambiguous"] = bool(d.get("ambiguous"))
    d["rules_ok"] = bool(d.get("rules_ok"))
    for col, key, empty in (("warnings_json", "warnings", []), ("snapshot_json", "snapshot", {})):
        try:
            d[key] = json.loads(d.pop(col) or "null") or empty
        except (json.JSONDecodeError, TypeError):
            d[key] = empty
    return d


def _paper_values(trade: dict) -> dict:
    v = {k: trade.get(k) for k in _PAPER_COLS if k not in ("warnings_json", "snapshot_json")}
    v["ambiguous"] = 1 if trade.get("ambiguous") else 0
    v["rules_ok"] = 1 if trade.get("rules_ok", True) else 0
    v["warnings_json"] = json.dumps(trade.get("warnings") or [])
    v["snapshot_json"] = json.dumps(trade.get("snapshot") or {})
    return v


def paper_trade_insert(trade: dict) -> dict:
    """Store a new trade; returns the stored row with its id."""
    v = _paper_values(trade)
    with _conn() as c:
        cur = c.execute(f"INSERT INTO paper_trades ({', '.join(v)}) VALUES ({', '.join('?' * len(v))})",
                        tuple(v.values()))
        row = c.execute("SELECT * FROM paper_trades WHERE id=?", (cur.lastrowid,)).fetchone()
    return _paper_row(row)


def paper_trade_save(trade: dict) -> None:
    """Write every column of an existing trade (the engine mutates the dict in place)."""
    v = _paper_values(trade)
    with _conn() as c:
        c.execute(f"UPDATE paper_trades SET {', '.join(k + '=?' for k in v)} WHERE id=?",
                  (*v.values(), trade["id"]))


def paper_trade_get(trade_id: int) -> Optional[dict]:
    with _conn() as c:
        row = c.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
    return _paper_row(row) if row else None


def paper_trades_query(statuses: Optional[list] = None, run_id: Optional[int] = None,
                       symbol: Optional[str] = None) -> list:
    """Trades, newest first. `statuses` filters to a list; `run_id` to one run."""
    where, args = [], []
    if statuses:
        where.append(f"status IN ({', '.join('?' * len(statuses))})"); args += list(statuses)
    if run_id is not None:
        where.append("run_id=?"); args.append(run_id)
    if symbol:
        where.append("symbol=?"); args.append(symbol)
    sql = "SELECT * FROM paper_trades" + (" WHERE " + " AND ".join(where) if where else "")
    with _conn() as c:
        rows = c.execute(sql + " ORDER BY created_ms DESC, id DESC", args).fetchall()
    return [_paper_row(r) for r in rows]


def paper_event_insert(trade_id: int, at: int, type_: str, data: Optional[dict] = None) -> None:
    with _conn() as c:
        c.execute("INSERT INTO paper_events (trade_id, at, type, data_json) VALUES (?,?,?,?)",
                  (trade_id, int(at), type_, json.dumps(data or {})))


def paper_events_get(trade_id: int) -> list:
    with _conn() as c:
        rows = c.execute("SELECT * FROM paper_events WHERE trade_id=? ORDER BY id", (trade_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["data"] = json.loads(d.pop("data_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            d["data"] = {}
        out.append(d)
    return out


def paper_config_get() -> dict:
    """start_equity, run_id, telegram, limit_expiry_hours (defaults filled in)."""
    out = dict(_PAPER_DEFAULTS)
    with _conn() as c:
        for r in c.execute("SELECT config_key, value_json FROM paper_config").fetchall():
            try:
                out[r["config_key"]] = json.loads(r["value_json"])
            except (json.JSONDecodeError, TypeError):
                pass
    return out


def paper_config_set(key: str, value: Any) -> None:
    if key not in _PAPER_DEFAULTS:
        raise KeyError(key)
    with _conn() as c:
        c.execute("INSERT INTO paper_config (config_key, value_json) VALUES (?,?) "
                  "ON CONFLICT(config_key) DO UPDATE SET value_json=excluded.value_json",
                  (key, json.dumps(value)))


def paper_runs() -> list:
    """Run ids that have trades, plus the current one, ascending."""
    with _conn() as c:
        ids = {r[0] for r in c.execute("SELECT DISTINCT run_id FROM paper_trades").fetchall()}
    ids.add(int(paper_config_get()["run_id"]))
    return sorted(ids)
