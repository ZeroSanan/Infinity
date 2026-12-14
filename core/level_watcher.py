"""
Resistance / Support Level Watcher
===================================
Watches a per-coin list of price levels and fires a Telegram alert when the
live price *approaches* one of them.

Storage: data/resistance_levels.json

  {
    "BTC": {
      "levels": [123238.74, 119805.78],
      "alert_pct": 3.0,
      "last_price": 76424.01,
      "last_checked": "2026-10-14T08:00:00Z",
      "level_state": {
        "76321.68": {
          "state": "cooling",
          "pending_since": null,
          "notified_at": "2026-10-13T08:20:00Z",
          "direction": "resistance"
        }
      },
      "auto": {
        "enabled": true,
        "updated": "2026-12-14T16:03:00Z",
        "levels": [{"price": 76321.68, "role": "support", "score": 78.2, "strong": true,
                    "touches": 9, "touches_1d": 3, "touches_4h": 6,
                    "last_touch": "2026-12-10T08:00:00+00:00", "status": "intact",
                    "low": 75980.0, "high": 76650.0}],
        "hidden": [81234.5]
      }
    }
  }

`alert_pct` is per coin; coins that omit it fall back to DEFAULT_ALERT_PCT
(env LEVEL_ALERT_DEFAULT_PCT, default 3.0).

The watched-coin list is whatever is present in the JSON file — this feature
is deliberately NOT tied to the five-coin MS_SYMBOLS set the Layer 1/2/3
dashboard uses, so it can scale to ~20 coins independently.


Direction is decided once, at pending time
------------------------------------------
The label is fixed by GEOMETRY the moment a level goes `pending` — a level
above the price is RESISTANCE, a level below it is SUPPORT — and stored in
`level_state`. The confirming check reuses that stored label verbatim and
never recomputes it.

This is deliberate. An earlier version re-derived the label at send time from
(price vs last_price), so a price that crossed the level between the pending
check and the confirming check flipped the label: a level approached as
resistance, popped through, then ticking down, read as "falling toward a level
below" and sent SUPPORT. The stored label cannot flip.

A crossing is not an approach, so it is not reported as one. Before sending,
the confirming check verifies price is still on the side it was on at pending
time — using the interval's high/low, not just the last price, so a wick
through the level counts. If it crossed, a distinct "broke through" message is
sent instead and the level moves to `notified` (then `cooling`). Silence would
be the worst outcome: the level that just broke is the one that matters most.


Noise control
-------------
Five independent rules gate every approach alert.

1. DIRECTION + MINIMUM MOVE — price must have moved *toward* the level by at
   least MIN_MOVE_PCT since the previous check. A smaller move counts as no
   direction at all, so tick-to-tick jitter cannot qualify a level.

2. CONFIRMATION — a level must qualify on two consecutive checks before it
   fires (`armed -> pending -> notified`). If a pending level's gap widens
   beyond `alert_pct`, pending is dropped and confirmation starts over.

3. CROSS VALIDATION — see above. An approach that became a break is reported
   as a break.

4. NEAREST ONLY — at most one message per coin per check. A break outranks an
   approach; among equals the closest wins. The rest keep their state and can
   fire on a later check.

5. HYSTERESIS RE-ARM — after firing, a level cannot fire again until price has
   moved at least `REARM_DISTANCE_MULTIPLIER x alert_pct` away from it and
   then re-entered the band.


Per-level state machine
-----------------------
    armed ──(in band, approaching)──> pending ──(confirmed again)──> notified
      ^                                  │                              │
      │                                  │ (gap > alert_pct)            │ (next check)
      │                                  v                              v
      └────────(gap >= 2 x alert_pct)── armed <───────────────────── cooling

`armed` is the implicit default: a level with no stored state is armed.
A pending level that crossed also lands in `notified` — via the break message.


Price source
------------
The caller injects every live reading, and must source them all from the SAME
endpoint (web/app.py uses Binance's spot ticker exclusively, batched). Mixing
sources — the dashboard's Layer 3 cache holds a rounded 4h-kline close up to
120 s old — makes the price/last_price comparison meaningless on its own.

This module never imports web.app (app.py imports core.*, so the reverse would
be circular). See the `price_fn` and `window_fn` arguments on check_levels() —
the same dependency-injection shape SignalEvaluator uses for its recorder.

Automatic levels
----------------
`auto.levels` holds the coin's automatic support / resistance levels
(core.price_action.sr_levels), refreshed by web/app.py after every 4H close.
Prices are STICKY: a refreshed level within AUTO_MATCH_PCT (0.5 %) of a stored
one keeps the stored price, so its `level_state` key does not change every
4 hours (a new key would re-arm and re-alert). Hidden prices work the same way:
a level within 0.5 % of a hidden price stays hidden.

When `auto.enabled`, check_levels() also watches the coin's STRONG, not-hidden
auto levels with the same state machine, band and break logic, except one
within 0.5 % of a manual level (the manual level wins). Their alerts name the
source: "🔴 BTC approaching RESISTANCE (auto · score 78 · 9 touches)".

Side-effect scope: this file, and outbound Telegram messages. It does not
touch Layer 1/2/3 state, the SQLite database, or any verdict logic.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from core.telegram_notifier import send_telegram_message

DATA_DIR    = os.path.join(os.path.dirname(__file__), "..", "data")
LEVELS_PATH = os.path.join(DATA_DIR, "resistance_levels.json")

# Fallback when a coin has no alert_pct of its own.
DEFAULT_ALERT_PCT = float(os.getenv("LEVEL_ALERT_DEFAULT_PCT", "3.0"))

# After firing, a level must get this many times `alert_pct` away before it can
# arm again. 2.0 with a 3% band means price must travel 6% from the level.
REARM_DISTANCE_MULTIPLIER = 2.0

# Minimum move toward a level, as a % of the previous check's price, for the
# move to count as a direction at all. Anything smaller is jitter.
MIN_MOVE_PCT = float(os.getenv("LEVEL_MIN_MOVE_PCT", "0.1"))

# Accepted range for alert_pct on write (mirrors the UI input bounds).
MIN_ALERT_PCT = 0.1
MAX_ALERT_PCT = 20.0

# Per-level states. `armed` is also the default for a level with no entry.
STATE_ARMED    = "armed"
STATE_PENDING  = "pending"
STATE_NOTIFIED = "notified"
STATE_COOLING  = "cooling"

# Automatic levels: two prices within this % are the same level (sticky prices,
# hidden matching, and the manual-wins dedup).
AUTO_MATCH_PCT = 0.5

# Directional labels.
DIR_RESISTANCE = "resistance"
DIR_SUPPORT    = "support"

# Guards the read-modify-write cycle on the JSON file: the APScheduler job
# thread and Flask request threads both mutate it.
_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def level_key(level: float) -> str:
    """Stable string key for a level ('76321.68', '4000'). Floats cannot be
    JSON object keys, and str(float) round-trips inconsistently, so levels
    are normalised to a trimmed fixed-point form."""
    return f"{float(level):.8f}".rstrip("0").rstrip(".") or "0"


def symbol_for(coin: str) -> str:
    """'BTC' -> 'BTCUSDT'. Already-suffixed input is passed through."""
    coin = (coin or "").strip().upper()
    return coin if coin.endswith("USDT") else coin + "USDT"


def _blank_state() -> dict:
    return {"state": STATE_ARMED, "pending_since": None,
            "notified_at": None, "direction": None}


def _num(value) -> Optional[float]:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n and n not in (float("inf"), float("-inf")) else None


def _log_transition(coin: str, key: str, old: str, new: str, price: float,
                     prev_price: Optional[float], direction: Optional[str],
                     gap_pct: float, note: str = "") -> None:
    """One line per state transition, so any wrong alert can be traced back to
    the exact prices and gap that produced it."""
    prev = f"{prev_price:,.8g}" if prev_price else "—"
    print(f"🔎 Level watcher: {coin} level={key} {old}->{new} "
          f"price={price:,.8g} last_price={prev} "
          f"direction={direction or '—'} gap={gap_pct:.2f}%"
          + (f" ({note})" if note else ""))


# ── Persistence ───────────────────────────────────────────────────────────────


def _blank_auto(enabled: bool = True) -> dict:
    return {"enabled": enabled, "updated": None, "levels": [], "hidden": []}


def _migrate_auto(cfg: dict) -> dict:
    """Give an entry written before automatic levels existed an `auto` block,
    and repair a malformed one rather than failing the check."""
    a = cfg.get("auto")
    if not isinstance(a, dict):
        cfg["auto"] = _blank_auto()
        return cfg
    a["enabled"] = bool(a.get("enabled", True))
    a.setdefault("updated", None)
    a["levels"] = [l for l in (a.get("levels") or [])
                   if isinstance(l, dict) and (_num(l.get("price")) or 0) > 0]
    a["hidden"] = [h for h in (_num(x) for x in (a.get("hidden") or [])) if h and h > 0]
    return cfg


def _migrate_entry(cfg: dict) -> dict:
    """Upgrade an older coin entry: v1's flat `notified` map becomes the state
    machine, and an entry without `auto` gets one (enabled, empty until the
    next refresh).

    A level that v1 had already alerted on becomes `cooling` rather than
    `armed`, so upgrading cannot produce a burst of repeat alerts for levels
    price happens to be sitting near at deploy time.
    """
    _migrate_auto(cfg)
    if "notified" not in cfg:
        return cfg

    legacy = cfg.pop("notified") or {}
    state  = cfg.get("level_state") or {}
    for key, old in legacy.items():
        if key in state:
            continue
        state[key] = {
            "state":         STATE_COOLING,
            "pending_since": None,
            "notified_at":   (old or {}).get("last_notified"),
            "direction":     None,
        }
    cfg["level_state"] = state
    return cfg


def _read_file() -> dict:
    """Load the levels file. A missing file is an empty watch list; a corrupt
    one is treated the same way rather than crashing the scheduler job."""
    try:
        with open(LEVELS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as exc:
        print(f"⚠️  Level watcher: could not read {LEVELS_PATH} — {exc}")
        return {}

    return {coin: _migrate_entry(cfg) for coin, cfg in data.items()
            if isinstance(cfg, dict)}


def _write_file(data: dict) -> None:
    """Atomic write — temp file in the same directory, then os.replace, so a
    crash mid-write cannot leave a truncated levels file behind."""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = LEVELS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, LEVELS_PATH)


# ── Read API ──────────────────────────────────────────────────────────────────


def get_all() -> dict:
    """Every watched coin with its levels, alert_pct and level_count."""
    with _LOCK:
        data = _read_file()
    return {
        coin: {
            "levels":       cfg.get("levels") or [],
            "alert_pct":    cfg.get("alert_pct") or DEFAULT_ALERT_PCT,
            "level_count":  len(cfg.get("levels") or []),
            "auto_enabled": cfg["auto"]["enabled"],
            "auto_watched": sum(1 for _, m in watch_list(cfg) if m),
            "auto":         auto_view(cfg),
        }
        for coin, cfg in data.items()
    }


def get_coin(coin: str) -> dict:
    """One coin's settings, with empty defaults when it is not yet watched."""
    coin = (coin or "").strip().upper()
    with _LOCK:
        cfg = _read_file().get(coin) or {}
    return {
        "coin":      coin,
        "levels":    cfg.get("levels") or [],
        "alert_pct": cfg.get("alert_pct") or DEFAULT_ALERT_PCT,
        "watched":   bool(cfg),
        "auto":      auto_view(cfg) if cfg else None,
    }


def watched_coins() -> list[str]:
    """Coin list the scheduler job iterates — driven purely by file content."""
    with _LOCK:
        return sorted(_read_file().keys())


# ── Write API ─────────────────────────────────────────────────────────────────


def validate(levels, alert_pct) -> tuple[list[float], float]:
    """Validate a POST body. Raises ValueError with a user-facing message."""
    if not isinstance(levels, list):
        raise ValueError("levels must be a list of positive numbers")

    clean: list[float] = []
    for raw in levels:
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            raise ValueError(f"invalid level: {raw!r}")
        val = _num(raw)
        if val is None:
            raise ValueError(f"invalid level: {raw!r}")
        if val <= 0:
            raise ValueError(f"levels must be positive numbers, got {raw!r}")
        clean.append(val)

    if alert_pct is None:
        pct = DEFAULT_ALERT_PCT
    else:
        pct = _num(alert_pct)
        if pct is None:
            raise ValueError("alert_pct must be a number")
        if not (MIN_ALERT_PCT <= pct <= MAX_ALERT_PCT):
            raise ValueError(f"alert_pct must be between {MIN_ALERT_PCT} and {MAX_ALERT_PCT}")

    # De-duplicate (a repeated level would alert twice) and sort descending.
    clean = sorted({level_key(v): v for v in clean}.values(), reverse=True)
    return clean, pct


def set_coin(coin: str, levels: list, alert_pct=None) -> dict:
    """Replace a coin's level list and alert_pct.

    Per-level state for levels that survive the edit is preserved, so adding
    one level to a list does not re-arm (and re-alert) the others. `last_price`
    is kept too, so an edit does not cost the next check its direction read.
    """
    coin = (coin or "").strip().upper()
    if not coin:
        raise ValueError("coin is required")

    clean, pct = validate(levels, alert_pct)

    with _LOCK:
        data = _read_file()
        cfg  = data.get(coin) or {}
        prev_state = cfg.get("level_state") or {}
        new = {
            "levels":       clean,
            "alert_pct":    pct,
            "last_price":   cfg.get("last_price"),
            "last_checked": cfg.get("last_checked"),
            "auto":         cfg.get("auto") or _blank_auto(),
        }
        keep = {level_key(v) for v, _ in watch_list(new)}
        new["level_state"] = {k: v for k, v in prev_state.items() if k in keep}
        data[coin] = new
        _write_file(data)

    return {"coin": coin, "levels": clean, "alert_pct": pct, "level_count": len(clean)}


def delete_coin(coin: str) -> bool:
    """Drop a coin from the watch list. False if it was not being watched."""
    coin = (coin or "").strip().upper()
    with _LOCK:
        data = _read_file()
        if coin not in data:
            return False
        del data[coin]
        _write_file(data)
    return True


# ── Automatic levels ──────────────────────────────────────────────────────────

AUTO_FIELDS = ("role", "score", "strong", "touches", "touches_1d", "touches_4h",
               "last_touch", "status", "low", "high")


def near(a: float, b: float, pct: float = AUTO_MATCH_PCT) -> bool:
    """True when `a` is within `pct` % of `b`."""
    return b > 0 and abs(a - b) / b * 100 <= pct


def _nearest(price: float, candidates, pct: float = AUTO_MATCH_PCT) -> Optional[float]:
    best = None
    for c in candidates:
        if near(price, c, pct) and (best is None or abs(c - price) < abs(best - price)):
            best = c
    return best


def is_hidden(price: float, hidden) -> bool:
    return _nearest(price, hidden or []) is not None


def merge_auto(stored: list, new: list, hidden=()) -> list:
    """Sticky merge of a fresh sr_levels() result into the stored auto levels.

    Each new level (strongest first) takes the price of the closest stored
    level within AUTO_MATCH_PCT; only its score and stats are updated. A new
    level with no stored match but within 0.5 % of a hidden price takes that
    price, so it stays hidden under the same key. Stored levels with no match
    are dropped. Pure: no I/O."""
    old = [l for l in (stored or []) if (_num(l.get("price")) or 0) > 0]
    used: set = set()
    out: dict = {}
    for nl in sorted(new or [], key=lambda l: -(_num(l.get("score")) or 0)):
        p = _num(nl.get("price"))
        if not p or p <= 0:
            continue
        cand = [(abs(float(o["price"]) - p), i) for i, o in enumerate(old)
                if i not in used and near(p, float(o["price"]))]
        if cand:
            i = min(cand)[1]
            used.add(i)
            price = float(old[i]["price"])
        else:
            price = _nearest(p, hidden or []) or p
        key = level_key(price)
        if key in out:                     # two new levels snapped to one price
            continue
        lv = {"price": price}
        lv.update({k: nl.get(k) for k in AUTO_FIELDS})
        out[key] = lv
    return sorted(out.values(), key=lambda l: -l["price"])


def watch_list(cfg: dict) -> list:
    """[(level, meta)] the check watches: every manual level (meta None), plus,
    when auto is enabled, each strong, not-hidden auto level that is not within
    0.5 % of a manual level (meta = the auto level dict)."""
    manual = [v for v in (_num(x) for x in (cfg.get("levels") or [])) if v and v > 0]
    out = [(v, None) for v in manual]
    a = cfg.get("auto") or {}
    if a.get("enabled"):
        hidden = a.get("hidden") or []
        for l in a.get("levels") or []:
            p = _num(l.get("price"))
            if not p or p <= 0 or not l.get("strong") or is_hidden(p, hidden):
                continue
            if _nearest(p, manual) is not None:
                continue
            out.append((p, l))
    return out


def merged_levels(manual, auto_levels, hidden=()) -> list:
    """Levels for PAM: manual levels + strong, not-hidden auto levels, deduped
    at AUTO_MATCH_PCT (a manual level wins). Sorted ascending."""
    out = [v for v in (_num(x) for x in (manual or [])) if v and v > 0]
    for l in auto_levels or []:
        p = _num(l.get("price"))
        if p and p > 0 and l.get("strong") and not is_hidden(p, hidden) and _nearest(p, out) is None:
            out.append(p)
    return sorted(out)


def auto_view(cfg: dict) -> dict:
    """The `auto` block for the API: each level flagged hidden / watched."""
    a = cfg.get("auto") or _blank_auto()
    manual = [v for v in (_num(x) for x in (cfg.get("levels") or [])) if v and v > 0]
    watched = {level_key(v) for v, m in watch_list(cfg) if m}
    levels = []
    for l in a.get("levels") or []:
        p = float(l["price"])
        levels.append({**l, "hidden": is_hidden(p, a.get("hidden")),
                       "near_manual": _nearest(p, manual) is not None,
                       "watched": level_key(p) in watched})
    return {"enabled": bool(a.get("enabled")), "updated": a.get("updated"),
            "levels": levels, "hidden": list(a.get("hidden") or [])}


def coin_pam_levels(coin: str) -> Optional[list]:
    """merged_levels() for a coin in the file, or None when it is not watched."""
    coin = (coin or "").strip().upper()
    with _LOCK:
        cfg = _read_file().get(coin)
    if not cfg:
        return None
    a = cfg["auto"]
    return merged_levels(cfg.get("levels"), a.get("levels"), a.get("hidden"))


def update_auto(coin: str, new_levels: list, updated: Optional[str] = None) -> Optional[dict]:
    """Store a fresh sr_levels() result for a watched coin (sticky prices).
    Returns the stored auto block, or None when the coin is not in the file.
    Level state of auto levels that dropped out is pruned on the next check."""
    coin = (coin or "").strip().upper()
    with _LOCK:
        data = _read_file()
        cfg = data.get(coin)
        if cfg is None:
            return None
        a = cfg["auto"]
        a["levels"] = merge_auto(a.get("levels"), new_levels, a.get("hidden"))
        a["updated"] = updated or _now_iso()
        _write_file(data)
        return dict(a)


def _auto_level_at(cfg: dict, price) -> float:
    """The stored auto level within 0.5 % of `price` (ValueError if none)."""
    p = _num(price)
    if p is None or p <= 0:
        raise ValueError("price must be a positive number")
    hit = _nearest(p, [float(l["price"]) for l in cfg["auto"].get("levels") or []])
    if hit is None:
        raise LookupError(f"no automatic level near {p:,.8g}")
    return hit


def _edit_auto(coin: str, fn) -> dict:
    coin = (coin or "").strip().upper()
    with _LOCK:
        data = _read_file()
        cfg = data.get(coin)
        if cfg is None:
            raise KeyError(f"{coin} is not being watched")
        result = fn(cfg)
        _write_file(data)
    return result


def set_auto_enabled(coin: str, enabled: bool) -> dict:
    """Switch watching of automatic levels on or off. Creates the coin's entry
    (no manual levels) when it is not in the file yet."""
    coin = (coin or "").strip().upper()
    if not coin:
        raise ValueError("coin is required")
    with _LOCK:
        data = _read_file()
        cfg = data.get(coin)
        if cfg is None:
            cfg = data[coin] = {"levels": [], "alert_pct": DEFAULT_ALERT_PCT,
                                "last_price": None, "last_checked": None,
                                "level_state": {}, "auto": _blank_auto(bool(enabled))}
        cfg["auto"]["enabled"] = bool(enabled)
        keep = {level_key(v) for v, _ in watch_list(cfg)}
        cfg["level_state"] = {k: v for k, v in (cfg.get("level_state") or {}).items() if k in keep}
        _write_file(data)
        return auto_view(cfg)


def hide_auto(coin: str, price) -> dict:
    """Hide the auto level near `price`: not watched, not used by PAM."""
    def fn(cfg):
        p = _auto_level_at(cfg, price)
        a = cfg["auto"]
        if not is_hidden(p, a["hidden"]):
            a["hidden"].append(p)
        return auto_view(cfg)
    return _edit_auto(coin, fn)


def unhide_auto(coin: str, price) -> dict:
    """Remove every hidden price within 0.5 % of `price`."""
    def fn(cfg):
        p = _num(price)
        if p is None or p <= 0:
            raise ValueError("price must be a positive number")
        a = cfg["auto"]
        before = len(a["hidden"])
        a["hidden"] = [h for h in a["hidden"] if not near(p, h)]
        if len(a["hidden"]) == before:
            raise LookupError(f"no hidden level near {p:,.8g}")
        return auto_view(cfg)
    return _edit_auto(coin, fn)


def pin_auto(coin: str, price) -> dict:
    """Copy the auto level near `price` into the manual levels. The price is
    unchanged, so the level keeps its alert state (now as a manual level)."""
    def fn(cfg):
        p = _auto_level_at(cfg, price)
        manual = [float(v) for v in cfg.get("levels") or []]
        if _nearest(p, manual) is None:
            manual.append(p)
        cfg["levels"] = sorted({level_key(v): v for v in manual}.values(), reverse=True)
        return {"coin": (coin or "").strip().upper(), "levels": cfg["levels"],
                "pinned": p, "auto": auto_view(cfg)}
    return _edit_auto(coin, fn)


# ── Pure decision helpers ─────────────────────────────────────────────────────


def direction_at_pending(price: float, level: float,
                          prev_price: Optional[float] = None) -> str:
    """The label, fixed by geometry at the moment a level goes pending.

    Level above the price is resistance; level below it is support. Price
    sitting exactly on the level is the only ambiguous case, and there the
    move that brought it there decides.
    """
    if level > price:
        return DIR_RESISTANCE
    if level < price:
        return DIR_SUPPORT
    if prev_price is not None and prev_price > price:
        return DIR_SUPPORT
    return DIR_RESISTANCE


def moved_toward(price: float, prev_price: Optional[float], level: float,
                  min_move_pct: float = MIN_MOVE_PCT) -> bool:
    """True when price has moved toward `level` by at least `min_move_pct`
    since the previous check.

    Replaces the old sign-only test: any non-zero difference used to count as
    a direction, so tick-to-tick jitter qualified levels.
    """
    if prev_price is None or prev_price <= 0:
        return False
    move_pct = (price - prev_price) / prev_price * 100
    if abs(move_pct) < min_move_pct:
        return False
    if level > price:
        return move_pct > 0
    if level < price:
        return move_pct < 0
    return True  # already at the level


def crossed(level: float, direction: Optional[str], price: float,
             window: Optional[tuple] = None) -> bool:
    """True when price has reached or passed `level` since it went pending.

    `direction` is the stored label: `resistance` means price was below the
    level at pending time, `support` means it was above. `window` is the
    (low, high) of the interval since the last check — a wick that touched the
    level counts even if the last price is back on the original side, which is
    the case the last-price-only test used to miss entirely.
    """
    if direction == DIR_RESISTANCE and price >= level:
        return True
    if direction == DIR_SUPPORT and price <= level:
        return True

    if window:
        low, high = window
        low, high = _num(low), _num(high)
        if low is not None and high is not None and low <= level <= high:
            return True
    return False


# ── Message formatting ────────────────────────────────────────────────────────


def _source_txt(meta: Optional[dict]) -> str:
    """'' for a manual level; 'auto · score 78 · 9 touches' for an auto one."""
    if not meta:
        return ""
    parts = ["auto"]
    sc, t = _num(meta.get("score")), _num(meta.get("touches"))
    if sc is not None:
        parts.append(f"score {sc:.0f}")
    if t is not None:
        parts.append(f"{t:.0f} touch{'es' if t != 1 else ''}")
    return " · ".join(parts)


def format_alert(coin: str, level: float, price: float,
                  gap_pct: float, direction: str, meta: Optional[dict] = None) -> str:
    """Approach alert. Plain text — no Markdown emphasis, so a level like
    1_000.5 or a coin with an underscore cannot break Telegram parsing.
    `meta` is the auto level for an automatic level (None for a manual one)."""
    if direction == DIR_RESISTANCE:
        emoji, label, motion = "🔴", "RESISTANCE", "rising"
    else:
        emoji, label, motion = "🟢", "SUPPORT", "falling"
    src = _source_txt(meta)
    return (
        f"{emoji} {coin} approaching {label}{f' ({src})' if src else ''}\n"
        f"Level: {level:,.8g}\n"
        f"Current: {price:,.8g} ({gap_pct:.2f}% away, {motion})"
    )


def format_break_alert(coin: str, level: float, price: float,
                        direction: str, meta: Optional[dict] = None) -> str:
    """Sent instead of an approach alert when price reached or passed the
    level between the pending check and the confirming one."""
    src = _source_txt(meta)
    return (
        f"🟠 {coin} broke through {level:,.8g} (was {direction}{f' · {src}' if src else ''})\n"
        f"Current: {price:,.8g}"
    )


# ── Main check ────────────────────────────────────────────────────────────────


def check_levels(coin: str, price_fn: Callable[[str], Optional[float]],
                  notify_fn: Optional[Callable[[str], bool]] = None,
                  window_fn: Optional[Callable[[str], Optional[tuple]]] = None) -> dict:
    """Check one coin's levels against its live price and alert as needed.

    `price_fn` and `window_fn` are injected by the caller (web/app.py passes
    readers backed solely by Binance's spot ticker and 1m klines) so this
    module stays free of Flask and of circular imports. `notify_fn` defaults
    to Telegram and exists as a seam for testing.

    `window_fn(symbol)` returns the (low, high) covering the interval since the
    last check, and is called lazily — only when a pending level is about to be
    confirmed — so a quiet watch list costs no kline requests.

    Returns a summary dict; raises only if price_fn raises, which the
    scheduler job catches per coin.
    """
    notify = notify_fn or send_telegram_message
    coin   = (coin or "").strip().upper()
    symbol = symbol_for(coin)

    with _LOCK:
        cfg = _read_file().get(coin) or {}
    watch = watch_list(cfg) if cfg else []
    if not watch:
        return {"coin": coin, "status": "no_levels", "alerts": []}

    alert_pct  = cfg.get("alert_pct") or DEFAULT_ALERT_PCT
    rearm_pct  = alert_pct * REARM_DISTANCE_MULTIPLIER
    prev_price = _num(cfg.get("last_price"))

    price = price_fn(symbol)
    if price is None or price <= 0:
        return {"coin": coin, "status": "no_price", "alerts": []}

    state_map: dict[str, dict] = dict(cfg.get("level_state") or {})
    fired: list[dict] = []

    # window_fn is consulted at most once per check, and only if needed.
    _window: list = []  # [] = not fetched yet, [value] = fetched

    def window():
        if not _window:
            try:
                _window.append(window_fn(symbol) if window_fn else None)
            except Exception as exc:
                print(f"⚠️  Level watcher: {coin} range fetch failed — {exc}")
                _window.append(None)
        return _window[0]

    # ── Pass 1: housekeeping for every level ─────────────────────────────────
    # Runs for all levels, not just the nearest, because a cooling level is by
    # definition far from price and would otherwise never get the chance to
    # re-arm.
    breaks:     list[tuple] = []  # (gap, level, key, stored_direction, meta)
    approaches: list[tuple] = []  # (gap, level, key, meta)

    for level, meta in watch:

        key     = level_key(level)
        gap_pct = abs(price - level) / level * 100
        entry   = dict(state_map.get(key) or _blank_state())
        state   = entry.get("state") or STATE_ARMED

        if state in (STATE_NOTIFIED, STATE_COOLING):
            if gap_pct >= rearm_pct:
                entry.update(state=STATE_ARMED, pending_since=None, direction=None)
                _log_transition(coin, key, state, STATE_ARMED, price, prev_price,
                                None, gap_pct, "cleared re-arm distance")
            elif state == STATE_NOTIFIED:
                entry["state"] = STATE_COOLING
                _log_transition(coin, key, STATE_NOTIFIED, STATE_COOLING, price,
                                prev_price, entry.get("direction"), gap_pct)
            state_map[key] = entry
            continue

        if state == STATE_PENDING:
            stored = entry.get("direction")
            # A pending level that crossed is resolved as a break, whatever the
            # gap now reads — checked before the gap test, because crossing
            # leaves the gap small and would otherwise look like a live approach.
            if stored and crossed(level, stored, price, window()):
                breaks.append((gap_pct, level, key, stored, meta))
                state_map[key] = entry
                continue
            if gap_pct > alert_pct:
                entry.update(state=STATE_ARMED, pending_since=None, direction=None)
                _log_transition(coin, key, STATE_PENDING, STATE_ARMED, price,
                                prev_price, stored, gap_pct, "did not confirm")
                state_map[key] = entry
                continue

        state_map[key] = entry

        if gap_pct <= alert_pct and moved_toward(price, prev_price, level):
            approaches.append((gap_pct, level, key, meta))

    # ── Pass 2: at most one message per coin per check ───────────────────────
    # A break outranks an approach — it is the more urgent news, and the level
    # it concerns was already committed to by a pending state.
    if breaks:
        gap_pct, level, key, stored, meta = min(breaks, key=lambda c: c[0])
        entry = dict(state_map[key])
        if notify(format_break_alert(coin, level, price, stored, meta)):
            entry.update(state=STATE_NOTIFIED, pending_since=None,
                         notified_at=_now_iso(), direction=stored)
            state_map[key] = entry
            fired.append({"level": level, "gap_pct": round(gap_pct, 2),
                          "direction": stored, "event": "break",
                          "source": "auto" if meta else "manual"})
            _log_transition(coin, key, STATE_PENDING, STATE_NOTIFIED, price,
                            prev_price, stored, gap_pct, "broke through")
        else:
            print(f"⚠️  Level watcher: {coin} break alert for level {key} not delivered")

    elif approaches:
        gap_pct, level, key, meta = min(approaches, key=lambda c: c[0])
        entry = dict(state_map[key])
        state = entry.get("state") or STATE_ARMED

        if state == STATE_ARMED:
            # First confirming check. The label is fixed here and never recomputed.
            direction = direction_at_pending(price, level, prev_price)
            entry.update(state=STATE_PENDING, pending_since=_now_iso(),
                         direction=direction)
            state_map[key] = entry
            _log_transition(coin, key, STATE_ARMED, STATE_PENDING, price,
                            prev_price, direction, gap_pct)
        elif not entry.get("direction"):
            # Pre-upgrade entry with no stored label: set it now and take one
            # more check to confirm, rather than guessing at send time.
            direction = direction_at_pending(price, level, prev_price)
            entry["direction"] = direction
            state_map[key] = entry
            _log_transition(coin, key, STATE_PENDING, STATE_PENDING, price,
                            prev_price, direction, gap_pct, "label backfilled")
        else:
            direction = entry["direction"]  # stored at pending time, never recomputed
            if notify(format_alert(coin, level, price, gap_pct, direction, meta)):
                entry.update(state=STATE_NOTIFIED, pending_since=None,
                             notified_at=_now_iso(), direction=direction)
                state_map[key] = entry
                fired.append({"level": level, "gap_pct": round(gap_pct, 2),
                              "direction": direction, "event": "approach",
                              "source": "auto" if meta else "manual"})
                _log_transition(coin, key, STATE_PENDING, STATE_NOTIFIED, price,
                                prev_price, direction, gap_pct, "approach alert")
            else:
                # Delivery failed (or Telegram is unconfigured) — stay pending so
                # the next check retries instead of silently dropping the alert.
                print(f"⚠️  Level watcher: {coin} alert for level {key} not delivered")

    # ── Persist ──────────────────────────────────────────────────────────────
    # Re-read under the lock so a concurrent POST /api/levels/<coin> is not
    # clobbered: only levels that still exist have their state written back.
    with _LOCK:
        data  = _read_file()
        entry = data.get(coin)
        if entry is not None:
            live = {level_key(v) for v, _ in watch_list(entry)}
            entry["level_state"] = {k: v for k, v in state_map.items() if k in live}
            entry["last_price"]   = price
            entry["last_checked"] = _now_iso()
            _write_file(data)

    return {
        "coin":       coin,
        "status":     "ok",
        "price":      price,
        "prev_price": prev_price,
        "alert_pct":  alert_pct,
        "checked":    len(watch),
        "alerts":     fired,
    }
