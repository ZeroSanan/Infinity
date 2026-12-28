"""
Market Analysis Dashboard — Flask Web Server
=============================================
Run with:  python3 web/app.py
"""
from __future__ import annotations

import calendar
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask, jsonify, request, render_template, session, redirect
from flask_cors import CORS
from dotenv import load_dotenv
from apscheduler.schedulers.background import BackgroundScheduler

from core.signal_recorder import SignalRecorder
from core.signal_evaluator import (
    SignalEvaluator, load_config as load_signal_config,
    save_config as save_signal_config, DATA_DIR as SIGNAL_DATA_DIR,
)
from core import db as _db
from core import price_alerts
from core import mover_events
from core import ios_install
from core.telegram_notifier import send_telegram_message, is_configured as telegram_configured

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

ROOT     = os.path.join(os.path.dirname(__file__), "..")
ENV_PATH = os.path.join(ROOT, ".env")

app = Flask(__name__, template_folder="templates", static_folder="static")
CORS(app)

# ── Login ─────────────────────────────────────────────────────────────────────
# Set DASHBOARD_USER + DASHBOARD_PASSWORD_HASH (deploy/enable-login.sh does it) and
# every page and API needs a login; the browser keeps it in a signed cookie for
# LOGIN_DAYS (default 90), so you sign in once per device. Without them the
# dashboard stays open as before (local use, or a proxy doing the login).
import hmac
import secrets
from datetime import timedelta as _td

_AUTH_USER = os.getenv("DASHBOARD_USER", "").strip()
_AUTH_HASH = os.getenv("DASHBOARD_PASSWORD_HASH", "").strip()
AUTH_ON = bool(_AUTH_USER and _AUTH_HASH)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)   # no SECRET_KEY: logins end at restart
app.config.update(
    PERMANENT_SESSION_LIFETIME=_td(days=int(os.getenv("LOGIN_DAYS", "90") or 90)),
    SESSION_COOKIE_NAME="infinity_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "1" if os.getenv("DASHBOARD_HOST") == "127.0.0.1" else "0") == "1",
)
# Paths that work without a login: the login page itself, what the Home Screen app
# needs to install (no data), and the token-gated deploy webhook.
# /ios/upload checks its own token; /ios/dl/ and /ios/device/ a signed, one-hour link (core/ios_install.py).
_PUBLIC_PATHS = {"/login", "/logout", "/manifest.webmanifest", "/deploy", "/ios/upload"}
_PUBLIC_PREFIXES = ("/static/icons/", "/ios/dl/", "/ios/device/")
_login_fail: dict = {}          # ip -> [failure times]
_LOGIN_MAX_FAILS, _LOGIN_WINDOW = 5, 15 * 60


def _client_ip() -> str:
    return (request.headers.get("X-Real-IP") or request.remote_addr or "?").strip()


@app.before_request
def _require_login():
    if not AUTH_ON or session.get("user") == _AUTH_USER:
        return None
    p = request.path
    if p in _PUBLIC_PATHS or p.startswith(_PUBLIC_PREFIXES):
        return None
    if p.startswith("/api/"):
        resp = jsonify({"ok": False, "status": "error", "error": "login required", "message": "login required"})
        resp.status_code = 401
        resp.headers["X-Login-Required"] = "1"
        return resp
    nxt = p if p.startswith("/") and not p.startswith("//") else "/"
    return redirect("/login" + ("" if nxt == "/" else "?next=" + requests_quote(nxt)))


def requests_quote(v: str) -> str:
    from urllib.parse import quote
    return quote(v, safe="/")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not AUTH_ON:
        return redirect("/")
    nxt = request.values.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    error = None
    if request.method == "POST":
        ip, now = _client_ip(), time.time()
        fails = [t for t in _login_fail.get(ip, []) if now - t < _LOGIN_WINDOW]
        if len(fails) >= _LOGIN_MAX_FAILS:
            wait = int((_LOGIN_WINDOW - (now - fails[0])) / 60) + 1
            error = f"Too many attempts. Try again in {wait} min."
        else:
            from werkzeug.security import check_password_hash
            user = (request.form.get("username") or "").strip()
            pw = request.form.get("password") or ""
            ok_user = hmac.compare_digest(user.encode(), _AUTH_USER.encode())
            ok_pw = check_password_hash(_AUTH_HASH, pw)
            if ok_user and ok_pw:
                _login_fail.pop(ip, None)
                session.clear()
                session["user"] = _AUTH_USER
                session.permanent = request.form.get("remember", "on") == "on"
                return redirect(nxt)
            fails.append(now)
            _login_fail[ip] = fails
            print(f"⚠️  Login failed from {ip} ({len(fails)}/{_LOGIN_MAX_FAILS})")
            error = "Wrong username or password."
    return render_template("login.html", error=error, next=nxt), (401 if error else 200)


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login" if AUTH_ON else "/")

def _get_deploy_time() -> str:
    try:
        import subprocess
        ts = subprocess.check_output(
            ["git", "log", "-1", "--format=%ci"],
            cwd=ROOT, stderr=subprocess.DEVNULL
        ).decode().strip()
        return ts
    except Exception:
        import datetime
        return datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S +0000")

_DEPLOY_TIME = _get_deploy_time()


def _deploy_label(raw: str) -> str:
    """'2026-12-14 13:35:02 +0100' → '14 Dec 12:35 UTC' for the page header."""
    try:
        from datetime import timezone as _tz
        return (datetime.strptime(raw, "%Y-%m-%d %H:%M:%S %z")
                .astimezone(_tz.utc).strftime("%-d %b %H:%M UTC"))
    except Exception:
        return ""

# ── In-memory caches ─────────────────────────────────────────────────────────
_layer2_cache: dict = {}   # symbol -> {"data": dict, "ts": float}
_LAYER2_TTL = 300  # seconds (5 min)

_layer3_cache: dict = {}   # symbol -> {"data": dict, "ts": float}
_LAYER3_TTL = 120  # seconds (2 min)

_layer1_cache: dict = {}   # {"data": dict, "ts": float}
_LAYER1_TTL = 900  # seconds (15 min)
_btc_dom_history: list = []  # [(timestamp, btc_dominance_pct), ...] rolling 48h window


def _verdict_code(cache_entry) -> str:
    if not cache_entry:
        return "UNKNOWN"
    data = cache_entry.get("data") if isinstance(cache_entry, dict) and "data" in cache_entry else cache_entry
    verdict = (data or {}).get("verdict")
    if isinstance(verdict, dict):
        return verdict.get("code", "UNKNOWN")
    return verdict or "UNKNOWN"


def _signal_snapshot(symbol: str) -> dict:
    l1 = _verdict_code(_layer1_cache if _layer1_cache.get("data") else None)
    l2 = _verdict_code(_layer2_cache.get(symbol))
    l3 = _verdict_code(_layer3_cache.get(symbol))

    l1_bull, l1_bear = l1 == "FAVORABLE", l1 == "UNFAVORABLE"
    l2_bear, l2_bull = l2 == "CAUTION_LONG", l2 in ("NEUTRAL", "CAUTION_SHORT")
    l3_bull = l3 in ("LONG", "WEAK_LONG")
    l3_bear = l3 in ("SHORT", "WEAK_SHORT")

    if l1_bull and l2_bull and l3_bull:
        master = "ALIGNED LONG"
    elif l1_bear and l2_bear and l3_bear:
        master = "ALIGNED SHORT"
    elif l1_bull and l3_bull and not l2_bear:
        master = "DEVELOPING"
    elif l1 in ("MIXED", "INSUFFICIENT_DATA"):
        master = "MIXED"
    elif l2_bear or l3_bear:
        master = "CAUTION"
    else:
        master = "WAIT"

    return {"l1_verdict": l1, "l2_verdict": l2, "l3_verdict": l3, "master": master}


@app.route("/")
def index():
    return render_template("index.html", deploy_label=_deploy_label(_DEPLOY_TIME), auth_on=AUTH_ON)


@app.route("/manifest.webmanifest")
def web_manifest():
    """Home-screen app manifest (iPhone "Add to Home Screen"). Served from the
    root, with the proper MIME type, so its scope covers the whole dashboard."""
    from flask import send_from_directory
    resp = send_from_directory(app.static_folder, "manifest.webmanifest",
                               mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp



# ── Routes — Layer 2 (Market Positioning) ─────────────────────────────────────

_BINANCE_FAPI = "https://fapi.binance.com"


def _layer2_funding(symbol: str) -> dict:
    """Current funding rate, sparkline history, and next-funding countdown."""
    import requests
    from datetime import datetime, timedelta

    data = requests.get(
        f"{_BINANCE_FAPI}/fapi/v1/fundingRate",
        params={"symbol": symbol, "limit": 90}, timeout=8,
    ).json()
    if not isinstance(data, list) or not data:
        raise ValueError("no funding rate data")

    rates = [float(d["fundingRate"]) for d in data]
    current = rates[-1]

    if current > 0.0005:
        label, color = "HIGH — Longs Crowded", "red"
    elif current >= 0.0001:
        label, color = "Elevated", "yellow"
    elif current >= -0.0001:
        label, color = "Neutral", "green"
    else:
        label, color = "Negative — Shorts Crowded", "blue"

    # Funding settles every 8h at 00:00 / 08:00 / 16:00 UTC
    now_utc = datetime.utcnow()
    boundary_hour = ((now_utc.hour // 8) + 1) * 8
    next_funding = (now_utc + timedelta(days=boundary_hour // 24)).replace(
        hour=boundary_hour % 24, minute=0, second=0, microsecond=0)
    seconds_until = (next_funding - now_utc).total_seconds()

    return {
        "current": current,
        "current_pct": current * 100,
        "history": rates[-30:],
        "next_funding_time": next_funding.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seconds_until_next": int(seconds_until),
        "label": label,
        "color": color,
    }


def _layer2_open_interest(symbol: str) -> dict:
    """Current open interest (USD), 24h change, and price/OI direction combo."""
    import requests

    oi_data = requests.get(
        f"{_BINANCE_FAPI}/futures/data/openInterestHist",
        params={"symbol": symbol, "contractType": "PERPETUAL", "period": "1h", "limit": 48},
        timeout=8,
    ).json()
    if not isinstance(oi_data, list) or not oi_data:
        raise ValueError("no open interest data")

    oi_values = [float(d["sumOpenInterestValue"]) for d in oi_data]
    current = oi_values[-1]
    prev = oi_values[-25] if len(oi_values) >= 25 else oi_values[0]
    change_pct = ((current - prev) / prev * 100) if prev else 0.0
    oi_direction = "up" if change_pct >= 0 else "down"

    klines = requests.get(
        f"{_BINANCE_FAPI}/fapi/v1/klines",
        params={"symbol": symbol, "interval": "1h", "limit": 48},
        timeout=8,
    ).json()
    prices = [float(k[4]) for k in klines] if isinstance(klines, list) else []
    if prices:
        price_prev = prices[-25] if len(prices) >= 25 else prices[0]
        price_direction = "up" if prices[-1] >= price_prev else "down"
    else:
        price_direction = None

    if price_direction == "up" and oi_direction == "up":
        label, color = "Strong — New Money Entering", "green"
    elif price_direction == "up" and oi_direction == "down":
        label, color = "Weak — Short Covering Only", "orange"
    elif price_direction == "down" and oi_direction == "up":
        label, color = "Strong Selling — New Shorts", "red"
    elif price_direction == "down" and oi_direction == "down":
        label, color = "Exhaustion — Longs Closing", "yellow"
    else:
        label, color = "Unavailable", "grey"

    return {
        "current_usd": current,
        "current_billions": current / 1e9,
        "change_24h_pct": change_pct,
        "direction": oi_direction,
        "price_direction": price_direction,
        "history": oi_values,
        "price_history": prices,
        "label": label,
        "color": color,
    }


def _layer2_long_short(symbol: str) -> dict:
    """Global retail and top-trader long/short account ratios."""
    import requests

    global_data = requests.get(
        f"{_BINANCE_FAPI}/futures/data/globalLongShortAccountRatio",
        params={"symbol": symbol, "period": "1h", "limit": 48}, timeout=8,
    ).json()
    top_data = requests.get(
        f"{_BINANCE_FAPI}/futures/data/topLongShortAccountRatio",
        params={"symbol": symbol, "period": "1h", "limit": 48}, timeout=8,
    ).json()
    if not isinstance(global_data, list) or not global_data:
        raise ValueError("no global long/short ratio data")
    if not isinstance(top_data, list) or not top_data:
        raise ValueError("no top trader long/short ratio data")

    g, t = global_data[-1], top_data[-1]
    global_long = float(g["longAccount"]) * 100
    global_short = float(g["shortAccount"]) * 100
    top_long = float(t["longAccount"]) * 100
    top_short = float(t["shortAccount"]) * 100

    def _crowd_label(long_pct, short_pct):
        if long_pct > 65:
            return "Longs Crowded", "red"
        if short_pct > 65:
            return "Shorts Crowded", "blue"
        if 45 <= long_pct <= 55:
            return "Balanced", "green"
        return "Neutral", "grey"

    global_label, global_color = _crowd_label(global_long, global_short)
    top_label, top_color = _crowd_label(top_long, top_short)

    divergence = False
    divergence_message = None
    if abs(global_long - top_long) > 10 and (global_long - 50) * (top_long - 50) < 0:
        divergence = True
        divergence_message = "Top traders positioned opposite to retail"

    return {
        "global": {"long_pct": global_long, "short_pct": global_short,
                    "label": global_label, "color": global_color},
        "top": {"long_pct": top_long, "short_pct": top_short,
                "label": top_label, "color": top_color},
        "divergence": divergence,
        "divergence_message": divergence_message,
    }


def _layer2_position_ratio(symbol: str) -> dict:
    """Top-trader long/short ratio by POSITION SIZE (dollar-weighted).

    Distinct from _layer2_long_short's "top" ratio, which is account
    headcount. Despite the response's field names (longAccount/shortAccount),
    this endpoint — Binance's "Top Trader Long Short Position Ratio" — reports
    the $ size of positions held, not the number of accounts holding them.
    """
    import requests

    data = requests.get(
        f"{_BINANCE_FAPI}/futures/data/topLongShortPositionRatio",
        params={"symbol": symbol, "period": "1h", "limit": 48}, timeout=8,
    ).json()
    if not isinstance(data, list) or not data:
        raise ValueError("no position ratio data")

    latest = data[-1]
    return {
        "status": "ok",
        "long_pct": float(latest["longAccount"]) * 100,
        "short_pct": float(latest["shortAccount"]) * 100,
        "ratio": float(latest["longShortRatio"]),
    }


def compute_position_account_divergence(account_long_pct: float, position_long_pct: float) -> dict:
    """
    WHY POSITION RATIO DIVERGENCE IS SIGNIFICANT:

    Total long $ always equals total short $ in futures markets
    (every contract has two sides)

    Therefore: if 66% of TOP TRADER ACCOUNTS are long
    but only 55% of TOP TRADER POSITION VALUE is long
    it means: the LONG accounts are smaller (less capital per account)
              the SHORT accounts are larger (more capital per account)

    Translation: The few traders with BIG positions are actually
                 MORE SHORT than the headcount would suggest.
                 Real money (dollar-weighted) is leaning SHORT
                 even though more individual accounts are LONG.

    This is one of the most powerful divergence signals available
    because it reveals institutional positioning without them
    having to announce it publicly.

    The opposite (position_long > account_long by significant margin):
    = The big money accounts are carrying heavier long exposure
    = Despite similar headcount, they're committing more capital to longs
    = Structurally more bullish than the ratio alone shows
    """
    gap = position_long_pct - account_long_pct
    abs_gap = abs(gap)

    if abs_gap < 5:
        significance = "minimal"
    elif abs_gap < 10:
        significance = "meaningful"
    else:
        significance = "significant"

    direction = "longs_larger_than_headcount" if gap > 0 else "shorts_larger_than_headcount"

    return {
        "gap_pct": round(gap, 2),
        "abs_gap_pct": round(abs_gap, 2),
        "significance": significance,
        "direction": direction,
    }


def _position_ratio_note(position_ratio: dict) -> Optional[str]:
    """Plain-English summary of the position-vs-account divergence, shown
    below the Layer 2 verdict badge when the divergence is significant."""
    significance = position_ratio.get("significance")
    if significance is None:
        return None
    if significance != "significant":
        return "Position ratio aligned with account ratio"

    direction = position_ratio.get("divergence_direction")
    gap = abs(position_ratio.get("divergence_from_account") or 0)
    if direction == "shorts_larger_than_headcount":
        return (f"Position ratio shows big money {gap:.1f}pts more SHORT than headcount — "
                f"large capital leaning more bearish than account ratio alone suggests")
    return (f"Position ratio shows big money {gap:.1f}pts more LONG than headcount — "
            f"large capital leaning more bullish than account ratio alone suggests")


def _layer2_verdict(funding: Optional[dict], oi: Optional[dict], ls: Optional[dict],
                     position: Optional[dict] = None) -> dict:
    """Combine funding, open interest, long/short ratio, and (when available)
    the position-ratio divergence into one verdict."""
    funding_high = bool(funding and funding["current"] > 0.0005)
    funding_negative = bool(funding and funding["current"] < -0.0001)
    longs_crowded = bool(ls and ls["global"]["long_pct"] > 65)
    shorts_crowded = bool(ls and ls["global"]["short_pct"] > 65)

    if funding_high and longs_crowded:
        return {"code": "CAUTION_LONG", "label": "CAUTION LONG", "emoji": "🔴", "color": "red"}
    if funding_negative and shorts_crowded:
        return {"code": "CAUTION_SHORT", "label": "CAUTION SHORT", "emoji": "🔵", "color": "blue"}

    position_bullish = bool(position and position.get("significance") == "significant"
                             and position.get("divergence_direction") == "longs_larger_than_headcount")
    position_bearish = bool(position and position.get("significance") == "significant"
                             and position.get("divergence_direction") == "shorts_larger_than_headcount")

    bullish = sum([
        funding_negative,
        shorts_crowded,
        bool(oi and oi["label"].startswith("Strong —")),
        position_bullish,
    ])
    bearish = sum([
        funding_high,
        longs_crowded,
        bool(oi and oi["label"].startswith("Strong Selling")),
        position_bearish,
    ])

    if bullish and bearish:
        return {"code": "MIXED", "label": "MIXED", "emoji": "🟡", "color": "yellow"}
    return {"code": "NEUTRAL", "label": "NEUTRAL", "emoji": "🟢", "color": "green"}


def _get_layer2_data(symbol: str) -> dict:
    """Layer 2 (Market Positioning): funding rate, open interest, and
    long/short ratios from Binance public futures data, plus a combined
    verdict. Cached per symbol for _LAYER2_TTL seconds."""
    symbol = symbol.upper()
    now = time.time()
    cached = _layer2_cache.get(symbol)
    if cached and now - cached["ts"] < _LAYER2_TTL:
        return cached["data"]

    result: dict = {"symbol": symbol}

    try:
        result["funding"] = _layer2_funding(symbol)
    except Exception as exc:
        result["funding"] = {"error": str(exc)}

    try:
        result["open_interest"] = _layer2_open_interest(symbol)
    except Exception as exc:
        result["open_interest"] = {"error": str(exc)}

    try:
        result["long_short"] = _layer2_long_short(symbol)
    except Exception as exc:
        result["long_short"] = {"error": str(exc)}

    try:
        result["position_ratio"] = _layer2_position_ratio(symbol)
    except Exception as exc:
        result["position_ratio"] = {"status": "error", "long_pct": None, "short_pct": None, "error": str(exc)}

    position_ratio = result["position_ratio"]
    long_short = result["long_short"]
    if position_ratio.get("status") == "ok" and "error" not in long_short:
        divergence = compute_position_account_divergence(
            long_short["top"]["long_pct"], position_ratio["long_pct"])
        position_ratio["divergence_from_account"] = divergence["gap_pct"]
        position_ratio["divergence_direction"] = divergence["direction"]
        position_ratio["significance"] = divergence["significance"]
    else:
        position_ratio["divergence_from_account"] = None
        position_ratio["divergence_direction"] = None
        position_ratio["significance"] = None
    position_ratio["note"] = _position_ratio_note(position_ratio)

    result["verdict"] = _layer2_verdict(
        result["funding"] if "error" not in result["funding"] else None,
        result["open_interest"] if "error" not in result["open_interest"] else None,
        result["long_short"] if "error" not in result["long_short"] else None,
        position_ratio if position_ratio.get("status") == "ok" else None,
    )
    result["timestamp"] = int(now * 1000)

    _layer2_cache[symbol] = {"data": result, "ts": now}
    return result


@app.route("/api/layer2/<symbol>")
def api_layer2(symbol):
    return jsonify(_get_layer2_data(symbol))


# ── Routes — Market Mechanics ─────────────────────────────────────────────────
# Surfaces raw order-flow and exchange-activity indicators that answer HOW price
# is moving (not just WHERE it is):
#   - Taker buy/sell ratio: who is initiating moves (buyers vs sellers aggressive)
#   - Spot vs futures volume: real ownership vs leveraged speculation driving price

_BINANCE_SPOT = "https://api.binance.com"
_mm_cache: dict = {}
_MM_TTL = 300  # seconds — matches _LAYER2_TTL so recordings stay in sync


def _mm_taker_ratio(symbol: str) -> dict:
    """Taker buy/sell volume ratio (1h periods, last 48h).

    buySellRatio > 1 = more aggressive buy volume than sell volume.
    buy_pct = buySellRatio / (1 + buySellRatio) * 100.
    """
    import requests
    data = requests.get(
        f"{_BINANCE_FAPI}/futures/data/takerlongshortRatio",
        params={"symbol": symbol, "period": "1h", "limit": 48}, timeout=8,
    ).json()
    if not isinstance(data, list) or not data:
        raise ValueError("no taker ratio data")
    latest = data[-1]
    ratio = float(latest["buySellRatio"])
    buy_pct = ratio / (1 + ratio) * 100
    sell_pct = 100 - buy_pct
    # 24-point sparkline (raw ratio, last 24h)
    history = [float(d["buySellRatio"]) for d in data[-24:]]
    if buy_pct > 60:
        label, color = "Buyers Aggressive — Initiating Moves", "green"
    elif buy_pct < 40:
        label, color = "Sellers Aggressive — Initiating Moves", "red"
    else:
        label, color = "Balanced — No Clear Aggressor", "grey"
    return {
        "status": "ok",
        "buy_pct": round(buy_pct, 2),
        "sell_pct": round(sell_pct, 2),
        "ratio": round(ratio, 4),
        "label": label,
        "color": color,
        "history": history,
    }


def _mm_spot_volume(symbol: str) -> dict:
    """24h spot USD volume from Binance spot 24hr ticker."""
    import requests
    data = requests.get(
        f"{_BINANCE_SPOT}/api/v3/ticker/24hr",
        params={"symbol": symbol}, timeout=8,
    ).json()
    return {"status": "ok", "volume_usd": float(data["quoteVolume"])}


def _mm_futures_volume(symbol: str) -> dict:
    """24h perpetual futures USD volume from Binance futures 24hr ticker."""
    import requests
    data = requests.get(
        f"{_BINANCE_FAPI}/fapi/v1/ticker/24hr",
        params={"symbol": symbol}, timeout=8,
    ).json()
    return {"status": "ok", "volume_usd": float(data["quoteVolume"])}


def _get_market_mechanics_data(symbol: str) -> dict:
    """Market Mechanics: taker buy/sell ratio + spot/futures 24h volume.
    Cached per symbol for _MM_TTL seconds (same as Layer 2 to stay in sync)."""
    symbol = symbol.upper()
    now = time.time()
    cached = _mm_cache.get(symbol)
    if cached and now - cached["ts"] < _MM_TTL:
        return cached["data"]

    result: dict = {"symbol": symbol}

    try:
        result["taker"] = _mm_taker_ratio(symbol)
    except Exception as exc:
        result["taker"] = {"status": "error", "error": str(exc)}

    spot_usd, fut_usd = None, None
    try:
        sv = _mm_spot_volume(symbol)
        spot_usd = sv["volume_usd"]
        result["spot_volume"] = sv
    except Exception as exc:
        result["spot_volume"] = {"status": "error", "error": str(exc)}

    try:
        fv = _mm_futures_volume(symbol)
        fut_usd = fv["volume_usd"]
        result["futures_volume"] = fv
    except Exception as exc:
        result["futures_volume"] = {"status": "error", "error": str(exc)}

    if spot_usd and fut_usd and spot_usd > 0:
        ratio = round(fut_usd / spot_usd, 2)
        if ratio < 3:
            label, color = "Spot Dominant — Real Ownership Driving", "green"
        elif ratio < 8:
            label, color = "Balanced — Mixed Spot/Futures Activity", "grey"
        elif ratio < 15:
            label, color = "Futures Dominant — Leveraged Speculation Driving", "orange"
        else:
            label, color = "Extreme Futures Dominance — High Leverage Risk", "red"
        result["volume_ratio"] = {
            "status": "ok",
            "spot_usd": spot_usd,
            "futures_usd": fut_usd,
            "ratio": ratio,
            "label": label,
            "color": color,
        }
    else:
        result["volume_ratio"] = {"status": "error"}

    result["timestamp"] = int(now * 1000)
    _mm_cache[symbol] = {"data": result, "ts": now}
    return result


@app.route("/api/market_mechanics/<symbol>")
def api_market_mechanics(symbol):
    return jsonify(_get_market_mechanics_data(symbol))


# ── Routes — Movers (Top 24h Gainers / Losers) ────────────────────────────────
# Market-wide scan of every USDT pair on Binance spot or USDⓈ-M futures, ranked
# by 24h % change. Context only: it is not part of any layer verdict, is never
# recorded, and never alerts.
#
# The no-symbol 24hr ticker costs 80 request weight (of 6000/min on spot,
# 2400/min on futures), so the *unfiltered* ticker list is cached per market
# for _MOVERS_TTL seconds and every limit / min_vol combination is served from
# that one copy.

_movers_cache: dict = {}   # market -> {"rows": list, "ts": float}
_movers_locks = {"spot": threading.Lock(), "futures": threading.Lock()}
_MOVERS_TTL = 60  # seconds
_MOVERS_URLS = {
    "spot":    f"{_BINANCE_SPOT}/api/v3/ticker/24hr",
    "futures": f"{_BINANCE_FAPI}/fapi/v1/ticker/24hr",
}
_MOVERS_DEFAULT_LIMIT = 20
_MOVERS_MAX_LIMIT = 50
_MOVERS_DEFAULT_MIN_VOL = 5_000_000.0

# Symbol eligibility (stablecoins, leveraged tokens) lives in core/mover_events.py,
# shared with the Mover Events recorder and the backfill script.


def _movers_fetch_tickers(market: str) -> tuple[list, float]:
    """Raw 24hr ticker list for every symbol on `market`, cached _MOVERS_TTL s.
    Returns (rows, fetched_at_epoch)."""
    now = time.time()
    cached = _movers_cache.get(market)
    if cached and now - cached["ts"] < _MOVERS_TTL:
        return cached["rows"], cached["ts"]
    # One fetch per market at a time: concurrent page loads must not each
    # spend 80 weight on an identical call.
    with _movers_locks[market]:
        cached = _movers_cache.get(market)
        if cached and time.time() - cached["ts"] < _MOVERS_TTL:
            return cached["rows"], cached["ts"]
        import requests
        resp = requests.get(_MOVERS_URLS[market], timeout=8)
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            raise ValueError("unexpected 24hr ticker response")
        ts = time.time()
        _movers_cache[market] = {"rows": rows, "ts": ts}
        return rows, ts


_MOVERS_UNIVERSES = ("crypto", "stocks", "top")
_TOP_N = 25
# Wrapped, staked, bridged and gold tokens: they track another asset, so they are
# not "coins" in a market-cap top list (gold is in the Stocks view).
_TOP_SKIP = {"WBTC", "WETH", "STETH", "WSTETH", "WEETH", "WBETH", "CBBTC", "CBETH", "RETH",
             "BSC-USD", "XAUT", "PAXG", "LBTC", "SOLVBTC", "BNSOL", "JITOSOL", "MSOL", "EZETH",
             "RSETH", "METH", "SUSDE", "SUSDS", "USDS", "USDE", "USD1", "BUIDL", "USYC", "USTB"}
_top_mcap_cache: dict = {"bases": None, "ts": 0.0}
_TOP_MCAP_TTL = 6 * 3600


def _top_mcap_bases() -> list:
    """Coin symbols by market cap, largest first (CoinGecko, top 150). Cached 6 h;
    the last good list is kept if a refresh fails. Raises only with no list at all."""
    now = time.time()
    if _top_mcap_cache["bases"] and now - _top_mcap_cache["ts"] < _TOP_MCAP_TTL:
        return _top_mcap_cache["bases"]
    import requests
    try:
        resp = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                            params={"vs_currency": "usd", "order": "market_cap_desc",
                                    "per_page": 150, "page": 1}, timeout=10)
        resp.raise_for_status()
        bases = [str(c.get("symbol", "")).upper() for c in resp.json() if c.get("symbol")]
        if not bases:
            raise ValueError("empty market-cap list")
        _top_mcap_cache.update(bases=bases, ts=now)
    except Exception as exc:
        if not _top_mcap_cache["bases"]:
            raise
        print(f"⚠️  Movers top 25: CoinGecko refresh failed, keeping the last list: {exc}")
    return _top_mcap_cache["bases"]


def _movers_row(t: dict, market: str, universe: str = "crypto") -> Optional[dict]:
    """Normalise one ticker; None if it fails the symbol / trading filters.
    universe "crypto": every eligible coin (no stablecoins, leveraged tokens or stocks);
    universe "stocks": tokenized stocks / ETFs (bStocks) and gold only."""
    symbol = str(t.get("symbol", ""))
    if universe == "stocks":
        base = mover_events.stock_base(symbol)
    else:
        base = mover_events.eligible_base(symbol)
    if base is None:
        return None
    try:
        last = float(t["lastPrice"])
        pct = float(t["priceChangePercent"])
        qvol = float(t["quoteVolume"])
        high = float(t["highPrice"])
        low = float(t["lowPrice"])
        count = int(t.get("count", 0))
    except (KeyError, TypeError, ValueError):
        return None
    # Spot keeps halted / delisted pairs in the ticker with zero trades.
    if market == "spot" and (last <= 0 or count <= 0):
        return None
    if high > low:
        range_pos = round(min(100.0, max(0.0, (last - low) / (high - low) * 100)), 1)
    else:
        range_pos = None
    return {
        "symbol": symbol,
        "base": base,
        "name": mover_events.STOCK_NAMES.get(base) if universe == "stocks" else None,
        "last_price": last,
        "change_pct": round(pct, 2),
        "quote_volume": qvol,
        "high": high,
        "low": low,
        "range_pos": range_pos,
    }


def _get_movers_data(market: str, limit: int = _MOVERS_DEFAULT_LIMIT,
                     min_vol: float = _MOVERS_DEFAULT_MIN_VOL, universe: str = "crypto") -> dict:
    """Top-N 24h gainers and losers among liquid USDT pairs on `market`.
    universe="stocks": tokenized stocks and gold instead of crypto (one shared ticker cache)."""
    market = (market or "").lower()
    if market not in _MOVERS_URLS:
        return {"status": "error", "message": "market must be 'spot' or 'futures'"}
    universe = (universe or "crypto").lower()
    if universe not in _MOVERS_UNIVERSES:
        return {"status": "error", "message": "universe must be 'crypto', 'stocks' or 'top'"}
    limit = max(1, min(_MOVERS_MAX_LIMIT, int(limit)))
    min_vol = max(0.0, float(min_vol))
    try:
        tickers, ts = _movers_fetch_tickers(market)
    except Exception as exc:
        return {"status": "error", "market": market, "message": str(exc)}

    rows = []
    for t in tickers:
        r = _movers_row(t, market, "stocks" if universe == "stocks" else "crypto")
        if r is not None and r["quote_volume"] >= min_vol:
            rows.append(r)

    if universe in ("top", "stocks"):
        # One list, every row: the top 25 coins by market cap (rank order), or every
        # tokenized stock and gold (by 24h change). No gainers / losers split.
        rank_source = None
        if universe == "top":
            by_base = {r["base"]: r for r in rows}
            picked = []
            try:
                for b in _top_mcap_bases():
                    if b in by_base and b not in _TOP_SKIP and by_base[b] not in picked:
                        picked.append(by_base[b])
                        if len(picked) == _TOP_N:
                            break
                rank_source = "market_cap"
            except Exception as exc:
                print(f"⚠️  Movers top 25: no market-cap list, using 24h volume: {exc}")
            if not picked:
                picked = sorted((r for r in rows if r["base"] not in _TOP_SKIP),
                                key=lambda r: r["quote_volume"], reverse=True)[:_TOP_N]
                rank_source = "volume"
            for i, r in enumerate(picked, 1):
                r["rank"] = i
            listed = picked
        else:
            listed = sorted(rows, key=lambda r: r["change_pct"], reverse=True)
        return {
            "status": "ok",
            "market": market,
            "universe_kind": universe,
            "updated_at": int(ts * 1000),
            "min_vol": min_vol,
            "limit": len(listed),
            "universe": len(rows),
            "rank_source": rank_source,
            "all": listed,
            "gainers": [r for r in listed if r["change_pct"] > 0],
            "losers": sorted((r for r in listed if r["change_pct"] < 0), key=lambda r: r["change_pct"]),
        }

    rows.sort(key=lambda r: r["change_pct"], reverse=True)
    gainers = [r for r in rows if r["change_pct"] > 0][:limit]
    losers = [r for r in reversed(rows) if r["change_pct"] < 0][:limit]
    return {
        "status": "ok",
        "market": market,
        "universe_kind": universe,
        "updated_at": int(ts * 1000),
        "min_vol": min_vol,
        "limit": limit,
        "universe": len(rows),
        "gainers": gainers,
        "losers": losers,
    }


@app.route("/api/movers/quotes")
def api_movers_quotes():
    """GET /api/movers/quotes?market=spot|futures[&symbols=BTCUSDT,XAUTUSDT]

    For the Movers "Alerts & watchlist" card: any USDT pair, not only the top
    gainers / losers. Served from the cached 24hr ticker (no extra weight).
    Without `symbols`: {"bases": [...]} every trading USDT base, for the coin search.
    With `symbols`: {"quotes": {SYMBOL: {base, last_price, change_pct, quote_volume}}};
    unknown symbols are simply missing. Degrades to an error payload (HTTP 200)."""
    market = (request.args.get("market") or "spot").lower()
    if market not in _MOVERS_URLS:
        return jsonify({"status": "error", "message": "market must be 'spot' or 'futures'"}), 400
    try:
        rows, ts = _movers_fetch_tickers(market)
    except Exception as exc:
        return jsonify({"status": "error", "message": f"Binance ticker unavailable: {exc}"})
    live = {}
    for t in rows:
        sym = str(t.get("symbol", ""))
        if not sym.endswith("USDT") or len(sym) <= 4:
            continue
        try:
            last, count = float(t["lastPrice"]), int(t.get("count", 1))
        except (KeyError, TypeError, ValueError):
            continue
        if last <= 0 or (market == "spot" and count <= 0):
            continue
        live[sym] = t
    raw = (request.args.get("symbols") or "").strip()
    if not raw:
        bases = sorted(s[:-4] for s in live)
        names = {b: mover_events.STOCK_NAMES[b] for b in bases if b in mover_events.STOCK_NAMES}
        return jsonify({"status": "ok", "market": market, "bases": bases, "names": names})
    out = {}
    for sym in [x.strip().upper() for x in raw.split(",") if x.strip()][:50]:
        t = live.get(sym)
        if not t:
            continue
        try:
            out[sym] = {"base": sym[:-4], "last_price": float(t["lastPrice"]),
                        "change_pct": round(float(t["priceChangePercent"]), 2),
                        "quote_volume": float(t.get("quoteVolume") or 0),
                        "name": mover_events.STOCK_NAMES.get(sym[:-4])}
        except (KeyError, TypeError, ValueError):
            continue
    return jsonify({"status": "ok", "market": market, "quotes": out, "fetched_at": ts})


@app.route("/api/movers")
def api_movers():
    def _num(name, default, cast):
        try:
            return cast(request.args.get(name, default))
        except (TypeError, ValueError):
            return default
    return jsonify(_get_movers_data(
        request.args.get("market", "spot"),
        limit=_num("limit", _MOVERS_DEFAULT_LIMIT, int),
        min_vol=_num("min_vol", _MOVERS_DEFAULT_MIN_VOL, float),
        universe=request.args.get("universe", "crypto"),
    ))


# ── Routes — Mover Events (mean-reversion study) ──────────────────────────────
# Events and outcomes are written by the scheduler jobs further down and by
# scripts/backfill_movers.py; these routes only read.

def _mover_filters() -> dict:
    a = request.args
    def _f(name, default):
        try:
            v = float(a.get(name, default))
            return v if math.isfinite(v) else default
        except (TypeError, ValueError):
            return default
    direction = a.get("direction", "gain")
    market = a.get("market", "futures")
    source = a.get("source", "all")
    return {
        "direction": direction if direction in ("gain", "loss") else "gain",
        "market": market if market in ("spot", "futures") else None,     # 'all' → None
        "min_change": max(0.0, _f("min_change", mover_events.threshold_pct())),
        "min_vol_ratio": max(0.0, _f("min_vol_ratio", 0.0)),
        "source": source if source in ("live", "backfill") else None,
    }


@app.route("/api/movers/stats")
def api_movers_stats():
    f = _mover_filters()
    try:
        events = _db.mover_events_query(**f)
        stats = mover_events.build_stats(events, f["direction"],
                                         include_funding=f["market"] != "spot")
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)})
    return jsonify({"status": "ok", "filters": {**f, "market": f["market"] or "all",
                                                "source": f["source"] or "all"},
                    "horizons": [h for h, _ in mover_events.HORIZONS],
                    "threshold_pct": mover_events.threshold_pct(), **stats})


@app.route("/api/movers/events")
def api_movers_events():
    f = _mover_filters()
    try:
        limit = max(1, min(200, int(request.args.get("limit", 50))))
    except (TypeError, ValueError):
        limit = 50
    try:
        events = _db.mover_events_query(**f, limit=limit)
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)})
    return jsonify({"status": "ok", "horizons": [h for h, _ in mover_events.HORIZONS],
                    "events": events})



# ── Routes — Layer 3 (Entry Timing) ────────────────────────────────────────────

def _layer3_klines(symbol: str, limit: int = 21) -> list:
    """Fetch 4h klines from Binance spot public API (no auth required)."""
    import requests
    url = (f"https://api.binance.com/api/v3/klines"
           f"?symbol={symbol}&interval=4h&limit={limit}")
    resp = requests.get(url, timeout=8)
    resp.raise_for_status()
    return [
        {
            "open":   float(k[1]),
            "high":   float(k[2]),
            "low":    float(k[3]),
            "close":  float(k[4]),
            "volume": float(k[5]),
        }
        for k in resp.json()
    ]


def _layer3_volume_divergence(klines: list) -> dict:
    """Volume vs 20-period average with price direction verdict."""
    if len(klines) < 21:
        return {"error": "insufficient data"}
    avg_vol  = sum(k["volume"] for k in klines[:20]) / 20
    curr     = klines[20]
    curr_vol = curr["volume"]
    ratio    = curr_vol / avg_vol if avg_vol > 0 else 1.0
    price_up = curr["close"] >= curr["open"]

    if ratio > 1.2:
        if price_up:
            signal, color, label = 1,  "green",  "Confirmed Move — Real Buyers"
        else:
            signal, color, label = -1, "red",    "Confirmed Selling — Real Pressure"
    elif ratio < 0.8:
        if price_up:
            signal, color, label = -1, "orange", "Weak Move — Low Conviction"
        else:
            signal, color, label = 1,  "yellow", "Exhaustion — Move Losing Steam"
    else:
        signal, color, label = 0, "grey", "Normal Volume — No Strong Signal"

    return {
        "ratio":    round(ratio, 2),
        "price_up": price_up,
        "label":    label,
        "color":    color,
        "signal":   signal,
    }


def _layer3_price_structure(symbol: str) -> dict:
    """Price Structure vote from the Price Action Model (docs/PRICE_ACTION_MODEL.md §9.1):
    +1 when the Daily state is BULL, −1 when BEAR, 0 otherwise. Uses the cached
    /api/pam read (closed 4H candles, 15-min cache), so it adds no request while
    that cache is fresh. Any PAM error becomes an error entry and the Layer 3
    verdict is built from the other signals, as for any failed indicator."""
    d = _get_pam_data(symbol)
    if d.get("status") != "ok":
        return {"error": d.get("message") or "price action model unavailable"}
    read  = d["read"]
    state = read["daily_state"]
    event = read.get("daily_last_event")
    vote  = int(read["layer3_vote"])
    color = ("green" if vote > 0 else "red" if vote < 0
             else "yellow" if state.endswith("_PENDING") else "grey")
    label = f"Daily {state}" + (f" — last {event['event']}" if event else "")
    return {
        "label":       label,
        "color":       color,
        "signal":      vote,
        "source":      "pam",
        "daily_state": state,
        "h4_state":    read["h4_state"],
        "last_event":  event,
        "pivots":      read["last_daily_pivots"],
    }


def _layer3_momentum(klines: list) -> dict:
    """Rate of Change (6 and 14 period) momentum on 4h closes."""
    if len(klines) < 15:
        return {"error": "insufficient data"}
    closes = [k["close"] for k in klines[-15:]]
    roc6   = (closes[-1] - closes[-7]) / closes[-7]  * 100 if closes[-7]  else 0
    roc14  = (closes[-1] - closes[0])  / closes[0]   * 100 if closes[0]   else 0

    positive     = roc6 > 0
    near_zero    = abs(roc6) < 0.5
    accelerating = abs(roc6) > abs(roc14 / 2)

    if near_zero:
        signal, color, label = 0,  "grey",   "No Momentum"
    elif positive and accelerating:
        signal, color, label = 1,  "green",  "Bullish Momentum Building"
    elif positive:
        signal, color, label = 0,  "yellow", "Rally Slowing — Watch for Reversal"
    elif not positive and accelerating:
        signal, color, label = -1, "red",    "Bearish Momentum Building"
    else:
        signal, color, label = 0,  "yellow", "Selling Slowing — Watch for Recovery"

    return {
        "roc6":         round(roc6,  2),
        "roc14":        round(roc14, 2),
        "label":        label,
        "color":        color,
        "signal":       signal,
        "accelerating": accelerating,
    }


def _layer3_order_book(symbol: str) -> dict:
    """Order book bid/ask imbalance from top 20 levels (spot)."""
    import requests
    url  = f"https://api.binance.com/api/v3/depth?symbol={symbol}&limit=20"
    resp = requests.get(url, timeout=8)
    resp.raise_for_status()
    data = resp.json()

    bid_val = sum(float(p) * float(q) for p, q in data["bids"])
    ask_val = sum(float(p) * float(q) for p, q in data["asks"])
    total   = bid_val + ask_val
    bid_pct = bid_val / total * 100 if total > 0 else 50

    if bid_pct > 60:
        signal, color, label = 1,  "green", "Buy Pressure Dominant"
    elif bid_pct < 40:
        signal, color, label = -1, "red",   "Sell Pressure Dominant"
    else:
        signal, color, label = 0,  "grey",  "Balanced Order Book"

    def _fmt(v: float) -> str:
        return f"${v/1_000_000:.1f}M" if v >= 1_000_000 else f"${v/1_000:.0f}K"

    return {
        "bid_pct": round(bid_pct, 1),
        "ask_pct": round(100 - bid_pct, 1),
        "bid_val": _fmt(bid_val),
        "ask_val": _fmt(ask_val),
        "label":   label,
        "color":   color,
        "signal":  signal,
    }


def _layer3_atr(klines: list) -> dict:
    """ATR(14) volatility context — no directional signal."""
    if len(klines) < 15:
        return {"error": "insufficient data"}
    recent = klines[-15:]
    trs    = []
    for i in range(1, len(recent)):
        prev  = recent[i-1]["close"]
        h, lo = recent[i]["high"], recent[i]["low"]
        trs.append(max(h - lo, abs(h - prev), abs(lo - prev)))

    atr     = sum(trs[-14:]) / 14
    price   = recent[-1]["close"]
    atr_pct = atr / price * 100 if price > 0 else 0

    if atr_pct < 1:
        color, label = "blue",   "Very Calm"
        vol_flag     = "😴 Low Volatility — small moves"
    elif atr_pct < 2:
        color, label = "green",  "Normal"
        vol_flag     = ""
    elif atr_pct < 4:
        color, label = "yellow", "Elevated"
        vol_flag     = ""
    else:
        color, label = "red",    "High Volatility"
        vol_flag     = "⚡ High Volatility — expect wide swings"

    def _fmt_usd(v: float) -> str:
        return f"${v:,.0f}" if v >= 1000 else f"${v:.2f}"

    return {
        "atr":         round(atr, 2),
        "atr_usd":     _fmt_usd(atr),
        "atr_pct":     round(atr_pct, 2),
        "label":       label,
        "color":       color,
        "vol_flag":    vol_flag,
        "atr_history": [round(t, 4) for t in trs[-14:]],
        "signal":      0,
    }


def _layer3_verdict_calc(vol: Optional[dict], structure: Optional[dict],
                          momentum: Optional[dict], ob: Optional[dict]) -> dict:
    """Combine 4 directional Layer 3 signals into a verdict."""
    signals = [
        d["signal"] for d in [vol, structure, momentum, ob]
        if d and "error" not in d
    ]
    total   = len(signals)
    bullish = signals.count(1)
    bearish = signals.count(-1)
    neutral = total - bullish - bearish
    score   = sum(signals)

    if total == 0:
        v = {"code": "UNKNOWN",     "label": "Unavailable", "emoji": "—",  "color": "grey"}
    elif score >= 2:
        v = {"code": "LONG",        "label": "LONG SIGNAL",  "emoji": "🟢", "color": "green"}
    elif score <= -2:
        v = {"code": "SHORT",       "label": "SHORT SIGNAL", "emoji": "🔴", "color": "red"}
    elif score == 1:
        v = {"code": "WEAK_LONG",   "label": "WEAK LONG",    "emoji": "🟡", "color": "yellow"}
    elif score == -1:
        v = {"code": "WEAK_SHORT",  "label": "WEAK SHORT",   "emoji": "🟡", "color": "yellow"}
    else:
        v = {"code": "NEUTRAL",     "label": "NEUTRAL",      "emoji": "⚪", "color": "grey"}

    v.update({"bullish": bullish, "bearish": bearish, "neutral": neutral, "total": total})
    return v


def _get_layer3_data(symbol: str) -> dict:
    """Layer 3 (Entry Timing): volume divergence, price structure (PAM Daily state), momentum,
    order book imbalance, and ATR volatility from Binance public API.
    Cached per symbol for _LAYER3_TTL seconds."""
    symbol = symbol.upper()
    now    = time.time()
    cached = _layer3_cache.get(symbol)
    if cached and now - cached["ts"] < _LAYER3_TTL:
        return cached["data"]

    result: dict = {"symbol": symbol}

    try:
        klines = _layer3_klines(symbol, limit=21)
    except Exception as exc:
        result["error"]     = str(exc)
        result["timestamp"] = int(now * 1000)
        return result

    for key, fn in [
        ("volume_divergence", lambda: _layer3_volume_divergence(klines)),
        ("price_structure",   lambda: _layer3_price_structure(symbol)),
        ("momentum",          lambda: _layer3_momentum(klines)),
        ("atr",               lambda: _layer3_atr(klines)),
    ]:
        try:
            result[key] = fn()
        except Exception as exc:
            result[key] = {"error": str(exc)}

    try:
        result["order_book"] = _layer3_order_book(symbol)
    except Exception as exc:
        result["order_book"] = {"error": str(exc)}

    def _ok(k):
        return result.get(k) if result.get(k) and "error" not in result[k] else None

    result["verdict"]   = _layer3_verdict_calc(
        _ok("volume_divergence"), _ok("price_structure"),
        _ok("momentum"),          _ok("order_book"),
    )
    result["price"]     = round(klines[-1]["close"], 2) if klines else None
    result["timestamp"] = int(now * 1000)

    _layer3_cache[symbol] = {"data": result, "ts": now}
    return result


@app.route("/api/layer3/<symbol>")
def api_layer3(symbol):
    return jsonify(_get_layer3_data(symbol))


# ── Routes — Price Action Model (PAM) ─────────────────────────────────────────
# Rule-based market structure + setup detection (core/price_action.py, spec in
# docs/PRICE_ACTION_MODEL.md). Feeds the Layer 3 structure vote, the Price
# Action card, the PAM Telegram job and the Movers setup chips / detail panel.
#
# core.price_action needs pandas + numpy. It is imported lazily inside the
# fetcher so a server that has not installed them yet still starts, and the
# route degrades to an error payload instead of taking the dashboard down.

_pam_cache: dict = {}      # (market, symbol) -> {"df", "short", "ts", "next_close", "results"}
_PAM_TTL = 900             # 15 min — 4H candles close every 4h; this only bounds staleness
_PAM_KLINES_LIMIT = 1000   # ≈ 166 days of 4H bars (weight 2 on spot, 5 on futures)
_PAM_MIN_CANDLES = 60      # fewer closed 4H candles than this = new listing
_PAM_SETUP_ROWS = 10
_PAM_CACHE_MAX = 300       # entries; Movers brings in many symbols, prune the stale ones
_PAM_MARKETS = {
    "spot":    f"{_BINANCE_SPOT}/api/v3/klines",
    "futures": f"{_BINANCE_FAPI}/fapi/v1/klines",
}


class _PamShortHistory(Exception):
    """Too few closed 4H candles for the model (a new listing)."""
    def __init__(self, n: int):
        super().__init__(f"only {n} closed 4H candles — not enough history")
        self.n = n


def _pam_symbol(symbol: str) -> Optional[str]:
    s = (symbol or "").strip().upper()
    if not s.endswith("USDT"):
        s += "USDT"
    return s if s.isalnum() and 5 <= len(s) <= 20 else None


def _pam_jsonable(v):
    """numpy / pandas scalars → plain Python; NaN / ±inf → None (JSON has no NaN)."""
    import numpy as np
    import pandas as pd
    if isinstance(v, dict):
        return {str(k): _pam_jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_pam_jsonable(x) for x in v]
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return f if math.isfinite(f) else None
    return v


def _pam_klines(symbol: str, market: str = "spot", interval: str = "4h"):
    """Closed candles (4H by default, 15m for the confirmation entry) as the DataFrame
    core.price_action expects (UTC DatetimeIndex, float open/high/low/close). Raises
    _PamShortHistory for a coin with fewer than _PAM_MIN_CANDLES closed candles."""
    import requests
    import pandas as pd
    resp = requests.get(_PAM_MARKETS[market],
                        params={"symbol": symbol, "interval": interval, "limit": _PAM_KLINES_LIMIT},
                        timeout=8)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        raise ValueError("no kline data")
    # The no-repaint guarantee only holds for closed candles: drop the last one
    # while its close time is still in the future.
    if rows and int(rows[-1][6]) > int(time.time() * 1000):
        rows = rows[:-1]
    if len(rows) < _PAM_MIN_CANDLES:
        raise _PamShortHistory(len(rows))
    df = pd.DataFrame(
        {"open":  [float(k[1]) for k in rows], "high": [float(k[2]) for k in rows],
         "low":   [float(k[3]) for k in rows], "close": [float(k[4]) for k in rows]},
        index=pd.to_datetime([int(k[0]) for k in rows], unit="ms", utc=True),
    )
    return df


# Automatic S/R levels (sr_levels) of the dashboard coins and of every coin with
# an active price alert, refreshed after each 4H close. coin -> {"updated", "levels"}.
_sr_mem: dict = {}
_LEVEL_MATCH_PCT = 0.5     # an automatic level within 0.5 % of one of your levels is dropped


def _alert_levels(coin: str) -> list:
    """Your levels for a coin: the targets of its active price alerts (any market),
    set from the Movers chart. They are what PAM and the charts call "your level"."""
    try:
        return _db.price_alerts_active_targets(coin)
    except Exception as exc:
        print(f"⚠️  Alerts: could not read levels for {coin}: {exc}")
        return []


def _merge_levels(manual, auto_levels) -> list:
    """Your levels plus strong automatic levels, deduped at 0.5 % (yours win). Ascending."""
    out = [float(v) for v in manual or [] if v and float(v) > 0]
    for l in auto_levels or []:
        p = l.get("price")
        if p and p > 0 and l.get("strong") and \
                not any(abs(p - v) / v * 100 <= _LEVEL_MATCH_PCT for v in out):
            out.append(float(p))
    return sorted(out)


def _pam_levels(symbol: str) -> tuple:
    """Levels PAM uses for a coin: your alert levels plus its strong automatic
    levels (from _sr_mem; none for a coin the refresh job has not covered)."""
    coin = symbol[:-4]
    mem = _sr_mem.get(coin)
    return tuple(_merge_levels(_alert_levels(coin), mem["levels"] if mem else ()))


def _pam_frame(sym: str, market: str) -> dict:
    """Cache entry with the coin's closed 4H candles, fetched at most once per
    _PAM_TTL and never past the close of the next 4H candle. A new listing is
    cached too (df None, short = candle count) so Movers does not refetch it
    every minute. Fetch errors raise and are never cached."""
    import pandas as pd
    key, now = (market, sym), time.time()
    e = _pam_cache.get(key)
    if e and now - e["ts"] < _PAM_TTL and now < e["next_close"]:
        return e
    try:
        df = _pam_klines(sym, market)
        # The newest closed bar opened at df.index[-1]; the forming one closes 8h after that.
        e = {"df": df, "short": None, "ts": now, "results": {},
             "next_close": (df.index[-1] + pd.Timedelta(hours=8)).timestamp()}
    except _PamShortHistory as x:
        e = {"df": None, "short": x.n, "ts": now, "results": {}, "next_close": now + _PAM_TTL}
    if len(_pam_cache) >= _PAM_CACHE_MAX:
        for k in [k for k, v in list(_pam_cache.items()) if now - v["ts"] >= _PAM_TTL]:
            _pam_cache.pop(k, None)
    _pam_cache[key] = e
    return e


def _pam_run(symbol: str, market: str, kind: str, build) -> dict:
    """Shared wrapper for every PAM read: validate, load candles from the cache,
    reuse a computed result while the candles and the coin's saved levels are
    unchanged, and turn any failure into a payload (never raised, never cached).
    `build(df, pam, pd, levels)` returns the result body."""
    sym = _pam_symbol(symbol)
    if sym is None:
        return {"status": "error", "symbol": symbol, "message": "invalid symbol"}
    if market not in _PAM_MARKETS:
        return {"status": "error", "symbol": sym, "message": "market must be spot or futures"}
    try:
        import pandas as pd
        from core import price_action as pam
    except Exception as exc:                 # pandas / numpy missing on this server
        return {"status": "error", "symbol": sym, "market": market,
                "message": f"price action model unavailable: {exc}"}
    levels = _pam_levels(sym)
    try:
        e = _pam_frame(sym, market)
        if e["df"] is None:
            return {"status": "insufficient_history", "symbol": sym, "market": market,
                    "candles": e["short"],
                    "message": f"new listing: only {e['short']} closed 4H candles (needs {_PAM_MIN_CANDLES})"}
        rkey = (kind, levels)
        if rkey in e["results"]:
            return e["results"][rkey]
        df = e["df"]
        result = _pam_jsonable({
            "status": "ok", "symbol": sym, "market": market,
            "candles": len(df),
            "last_candle_close": df.index[-1] + pd.Timedelta(hours=4),   # close of the newest closed 4H bar
            "levels": list(levels),
            "updated_at": int(e["ts"] * 1000),
            **build(df, pam, pd, levels),
        })
    except Exception as exc:
        return {"status": "error", "symbol": sym, "market": market, "message": str(exc)}
    e["results"][rkey] = result
    return result


def _get_pam_data(symbol: str, market: str = "spot") -> dict:
    """current_read() plus the last _PAM_SETUP_ROWS rows of detect() for one coin."""
    def build(df, pam, pd, levels):
        setups = pam.detect(df, levels=list(levels))
        rows = []
        for r in setups.tail(_PAM_SETUP_ROWS).to_dict("records"):
            r["grade"] = pam.tier(r["score"]) if r.get("score") is not None else None
            rows.append(r)
        return {"read": pam.current_read(df), "setups": rows}
    return _pam_run(symbol, market, "full", build)


def _pam_compact(symbol: str, market: str = "spot") -> dict:
    """Movers row read: Daily state and the bull / bear scenario status."""
    def build(df, pam, pd, levels):
        sc = pam.scenarios(df, levels=list(levels))
        # status: ACTIVE / ARMED / WAITING / NO_TRADE / BLOCKED; `reason` says why a
        # NO_TRADE (or a non-viable WAITING) side fails the risk rules
        side = lambda s: {"status": s["status"], "distance_pct": s.get("distance_pct"),
                          "R": s.get("R"), "viable": s.get("viable"),
                          "reason": s.get("reason") or ""}
        zt = pam.zone_trades(df, levels=list(levels))
        zone = None
        if zt["best"]:
            z = zt[zt["best"]]
            zone = {"side": zt["best"], "status": z["status"], "trend": z["trend"], "R": z.get("R"),
                    "viable": z.get("viable"), "distance_pct": z.get("distance_pct"), "reason": z.get("reason") or ""}
        return {"daily_state": sc["bull"]["daily_state"],   # bull side holds the real (unmirrored) state
                "bull": side(sc["bull"]), "bear": side(sc["bear"]), "lead": sc["lead"], "zone": zone}
    return _pam_run(symbol, market, "compact", build)


def _pam_manual_levels(symbol: str) -> list:
    """Your levels for a coin (active alert targets); charts label them "your level"."""
    return _alert_levels(symbol[:-4])


def _pam_chart(symbol: str, market: str = "spot") -> dict:
    """chart_data(bars=120) for the Movers detail panel."""
    return _pam_run(symbol, market, "chart",
                    lambda df, pam, pd, levels: {"chart": pam.chart_data(df, levels=list(levels), bars=120)})


@app.route("/api/pam/<symbol>")
def api_pam(symbol):
    return jsonify(_get_pam_data(symbol))


# ── Where the money sits: volume by price and likely stop areas (core/liquidity.py) ──
# Chart context only: it feeds no layer, setup, score or alert.
_liq_cache: dict = {}      # (market, symbol) -> {"data", "ts"}
_LIQ_TTL = 900
_LIQ_HOURS = 480           # 20 days of 1h candles, the same span as the chart


def _liquidity(symbol: str, market: str = "spot") -> dict:
    sym = _pam_symbol(symbol)
    if sym is None:
        return {"status": "error", "message": "invalid symbol"}
    if market not in _PAM_MARKETS:
        return {"status": "error", "message": "market must be spot or futures"}
    key, now = (market, sym), time.time()
    hit = _liq_cache.get(key)
    if hit and now - hit["ts"] < _LIQ_TTL:
        return hit["data"]
    try:
        import requests
        from core import liquidity
        resp = requests.get(_PAM_MARKETS[market], params={"symbol": sym, "interval": "1h", "limit": _LIQ_HOURS + 1}, timeout=8)
        resp.raise_for_status()
        rows = [[int(k[0]), *(float(k[i]) for i in (1, 2, 3, 4, 7))] for k in resp.json() if int(k[6]) <= now * 1000]
        frame = _pam_frame(sym, market)["df"]          # None for a new listing: the profile still works
        data = _pam_jsonable({"status": "ok", "symbol": sym, "market": market, "days": round(len(rows) / 24, 1),
                              "profile": liquidity.volume_profile(rows),
                              "stops": liquidity.stop_areas(frame) if frame is not None else []})
    except Exception as exc:
        return {"status": "error", "symbol": sym, "market": market, "message": str(exc)}
    if len(_liq_cache) >= _PAM_CACHE_MAX:
        for k in [k for k, v in list(_liq_cache.items()) if now - v["ts"] >= _LIQ_TTL]:
            _liq_cache.pop(k, None)
    _liq_cache[key] = {"data": data, "ts": now}
    return data


@app.route("/api/pam/<symbol>/liquidity")
def api_pam_liquidity(symbol):
    """GET /api/pam/<symbol>/liquidity?market=spot|futures: volume by price and untouched swing highs / lows."""
    return jsonify(_liquidity(symbol, _pam_market_arg()))


# ── PAM 15m confirmation entry (spec §13) ─────────────────────────────────────
# Only a side that is ARMED or NO_TRADE on 4H (price at an entry area) needs 15m
# candles, so they are fetched only then: one request per coin per 15m close.

_ltf_cache: dict = {}      # (market, symbol) -> {"df", "ts", "next_close"}
_LTF_TTL = 300             # 5 min; never past the next 15m close


def _ltf_frame(sym: str, market: str):
    import pandas as pd
    key, now = (market, sym), time.time()
    e = _ltf_cache.get(key)
    if e and now - e["ts"] < _LTF_TTL and now < e["next_close"]:
        return e["df"]
    df = _pam_klines(sym, market, "15m")
    _ltf_cache[key] = {"df": df, "ts": now,
                       "next_close": (df.index[-1] + pd.Timedelta(minutes=30)).timestamp()}
    return df


def _pam_ltf(symbol: str, market: str = "spot") -> dict:
    """4H scenario status per side plus the 15m confirmation read (core.price_action.ltf_confirm).
    `ltf` is None for a side whose 4H scenario is not at an entry area."""
    def build(df, pam, pd, levels):
        sc = pam.scenarios(df, levels=list(levels))
        need = [k for k in ("bull", "bear") if sc[k]["status"] in ("ARMED", "NO_TRADE")]
        brief = lambda s: {"status": s["status"], "area": s.get("area"), "daily_state": s.get("daily_state")}
        out = {"bull": brief(sc["bull"]), "bear": brief(sc["bear"]), "ltf": {"bull": None, "bear": None}}
        if need:
            df15 = _ltf_frame(_pam_symbol(symbol), market)
            x = pam.ltf_confirm(df, df15, levels=list(levels), sc=sc)
            for k in need:
                out["ltf"][k] = x[k]
            out["ltf_last_close"] = df15.index[-1] + pd.Timedelta(minutes=15)
        return out
    # not cached in the 4H result cache: the 15m read changes every 15 minutes
    sym = _pam_symbol(symbol)
    if sym:
        e = _pam_cache.get((market, sym))
        if e:
            e["results"].pop(("ltf", _pam_levels(sym)), None)
    return _pam_run(symbol, market, "ltf", build)


@app.route("/api/pam/<symbol>/ltf")
def api_pam_ltf(symbol):
    return jsonify(_pam_ltf(symbol))


# ── Movers × PAM: setup chips and detail panel ────────────────────────────────

_MOVERS_PAM_MAX = 50
_MOVERS_PAM_WORKERS = 4
_MOVERS_PAM_HORIZONS = ("4h", "24h", "3d")
_MOVERS_PAM_SMALL_N = 10


def _pam_market_arg() -> str:
    return (request.args.get("market") or "spot").strip().lower()


@app.route("/api/movers/pam")
def api_movers_pam():
    """GET /api/movers/pam?market=spot|futures&symbols=AAAUSDT,BBBUSDT,…
    Compact PAM read per symbol: {symbol: {status, daily_state, bull, bear, lead}}.
    Up to 50 symbols, 4 at a time; each symbol is isolated, so one failure
    never fails the others. Served from the same 15-min / next-4H-close cache."""
    market = _pam_market_arg()
    if market not in _PAM_MARKETS:
        return jsonify({"status": "error", "message": "market must be spot or futures"}), 400
    raw = [x.strip() for x in (request.args.get("symbols") or "").split(",") if x.strip()]
    symbols = list(dict.fromkeys(x.upper() for x in raw))     # dedupe, keep order
    if not symbols:
        return jsonify({"status": "error", "message": "symbols is required"}), 400
    if len(symbols) > _MOVERS_PAM_MAX:
        return jsonify({"status": "error",
                        "message": f"at most {_MOVERS_PAM_MAX} symbols per request"}), 400

    def one(sym):
        try:
            r = _pam_compact(sym, market)
        except Exception as exc:                 # _pam_compact already catches; belt and braces
            r = {"status": "error", "message": str(exc)}
        out = {k: r.get(k) for k in ("status", "daily_state", "bull", "bear", "lead", "zone")}
        if r.get("status") != "ok":
            out["message"] = r.get("message")
        return sym, out

    with ThreadPoolExecutor(max_workers=_MOVERS_PAM_WORKERS) as pool:
        return jsonify(dict(pool.map(one, symbols)))


def _movers_pam_history(market: str, change_pct: float) -> dict:
    """What happened after earlier Mover Events like this one: same direction,
    same market, same move-size bucket; 4h / 24h / 3d outcome summaries."""
    direction = "gain" if change_pct >= 0 else "loss"
    size = abs(change_pct)
    label, lo, hi = next(((l, a, b) for l, a, b in mover_events.MOVE_BUCKETS if a <= size < b),
                         mover_events.MOVE_BUCKETS[-1])
    events = [e for e in _db.mover_events_query(direction=direction, market=market, min_change=lo)
              if abs(e["change_24h_pct"]) < hi]
    horizons = {}
    for h in _MOVERS_PAM_HORIZONS:
        sm = mover_events.summarize([e["outcomes"].get(h) for e in events], direction)
        row = {k: sm.get(k) for k in ("n", "reversed_pct", "median", "p25", "p75")}
        row["small_sample"] = (sm.get("n") or 0) < _MOVERS_PAM_SMALL_N
        horizons[h] = row
    return {"direction": direction, "market": market, "bucket": label, "events": len(events),
            "horizons": horizons, "small_sample": horizons["24h"]["small_sample"]}


@app.route("/api/movers/pam/<symbol>")
def api_movers_pam_detail(symbol):
    """GET /api/movers/pam/<symbol>?market=spot|futures&change_pct=…
    chart_data(bars=120) for one coin plus a `history` block from Mover Events
    (null when change_pct is missing). Errors come back as a payload, HTTP 200."""
    market = _pam_market_arg()
    data = dict(_pam_chart(symbol, market))
    # chart.levels mixes manual and strong auto levels; the chart labels the manual
    # ones "your level". Read outside the result cache: a pin changes this list
    # without changing the merged levels the cache is keyed on.
    sym = _pam_symbol(symbol)
    data["manual_levels"] = _pam_manual_levels(sym) if sym else []
    history = None
    raw = request.args.get("change_pct")
    if raw not in (None, "") and market in _PAM_MARKETS:
        try:
            change = float(raw)
            if math.isfinite(change):
                history = _movers_pam_history(market, change)
        except (TypeError, ValueError):
            history = None
        except Exception as exc:
            history = {"error": str(exc)}
    data["history"] = history
    return jsonify(data)


# ── Automatic support / resistance levels ────────────────────────────────────

def _sr_refresh_coin(coin: str) -> dict:
    """Compute sr_levels() for one coin from the cached closed spot 4H candles
    and keep it in _sr_mem. Raises on a fetch error."""
    coin = (coin or "").strip().upper()
    sym = coin + "USDT"
    e = _pam_frame(sym, "spot")
    if e["df"] is None:
        return {"coin": coin, "status": "insufficient_history", "candles": e["short"]}
    from core import price_action as pam
    levels = _pam_jsonable(pam.sr_levels(e["df"]))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _sr_mem[coin] = {"updated": now, "levels": levels}
    return {"coin": coin, "status": "ok", "levels": len(levels),
            "strong": sum(1 for l in levels if l.get("strong"))}


def _sr_refresh_job() -> None:
    """Every 4H close + 3 min (and once after start-up): refresh the automatic
    levels of the five dashboard coins and every coin with an active price alert.
    Each coin is isolated; a coin with no spot pair or too little history is skipped."""
    try:
        alert_coins = {c for c, _ in _db.price_alerts_active_keys()}
    except Exception:
        alert_coins = set()
    coins = sorted({s[:-4] for s in _SIGNAL_HISTORY_SYMBOLS} | alert_coins)
    done = []
    for coin in coins:
        try:
            r = _sr_refresh_coin(coin)
            if r["status"] == "ok":
                done.append(f"{coin} {r['strong']}/{r['levels']}")
            else:
                print(f"⚠️  Auto levels {coin}: skipped, too little history "
                      f"({r['candles']} closed 4H candles)")
        except Exception as exc:
            print(f"⚠️  Auto levels {coin}: skipped (no spot pair or fetch failed): {exc}")
    if done:
        print(f"📐 Auto levels refreshed (strong/all): {', '.join(done)}")


@app.route("/api/sr/<symbol>")
def api_sr(symbol):
    """GET /api/sr/<symbol>?market=spot|futures — sr_levels() for any coin, from
    the same closed-candle cache as PAM. Errors come back as a payload, HTTP 200."""
    return jsonify(_pam_run(symbol, _pam_market_arg(), "sr",
                            lambda df, pam, pd, levels: {"sr_levels": pam.sr_levels(df)}))


# ── AI Analysis route ──────────────────────────────────────────────────────────

_PROFESSIONAL_SYSTEM_PROMPT = (
    "You are a professional cryptocurrency trader with deep expertise in technical analysis, "
    "market microstructure, macro economics, and derivatives markets. You analyze trading setups "
    "across three layers: macro environment (Layer 1), market positioning (Layer 2), and entry "
    "timing (Layer 3).\n\n"
    "You are direct, specific, and honest. You do not give vague or generic analysis. You always "
    "reference the specific numbers in front of you. You explain your reasoning in plain language "
    "that a developing trader can understand and learn from.\n\n"
    "You structure every response in exactly four sections with these exact headers:\n\n"
    "## WHAT THE MARKET IS DOING\n"
    "A clear, plain-English picture of current conditions combining all three layers. "
    "2-3 sentences maximum. Specific numbers only, no vague statements.\n\n"
    "## THE KEY TENSION\n"
    "What signals are agreeing and what is conflicting. Why the conflict matters. "
    "What it tells you about the market's uncertainty or conviction. 2-3 sentences.\n\n"
    "## PROFESSIONAL ASSESSMENT\n"
    "What an experienced trader would conclude from this exact combination of signals. "
    "Be specific about conviction level (high/medium/low) and why. Reference the most important "
    "2-3 signals driving the conclusion. 3-4 sentences.\n\n"
    "## SUGGESTION\n"
    "One of: LONG / SHORT / WAIT.\n"
    "If LONG or SHORT:\n"
    "  - Entry approach (immediate or wait for X)\n"
    "  - Stop placement: how much room the trade needs (use the ATR data provided)\n"
    "  - The specific signal change that would be your exit or stop signal\n"
    "  - If liquidation clusters were provided, incorporate them into the entry/exit logic\n"
    "If WAIT:\n"
    "  - Exactly what needs to change in the data before action is warranted\n"
    "  - Which specific signal to watch\n\n"
    "End every response with this exact line:\n"
    "\"⚠️ This is analytical context to support your own decision — not financial advice. "
    "You make the final call.\""
)

_PROFESSIONAL_TP_ADDENDUM = (
    "\n\nWhen a TAKE PROFIT ANALYSIS is provided, add a fifth section, titled exactly "
    "## PLAN VALIDATION, after the SUGGESTION section. In it:\n"
    "- Compare the trader's Confirmed TP to the market's Target TP from Scenario 1.\n"
    "- If they are aligned within 0.5%, say so explicitly and confirm the trader is reading "
    "the market correctly.\n"
    "- If the trader's TP is higher than the Target TP, assess whether that's greed or a "
    "momentum-justified stretch — reference the ATR multiple and the Layer 3 momentum verdict.\n"
    "- If the trader's TP is lower than the Target TP, assess whether that's appropriately "
    "conservative or leaving profit on the table without good reason.\n"
    "- Always reference specific dollar levels, not vague descriptions.\n"
    "- Explicitly state whether the TP placement is logical given where the liquidation clusters sit."
)

_PLAIN_SYSTEM_PROMPT = (
    "You are a friendly, plain-spoken trading guide who explains crypto market setups the way "
    "you'd explain them to a smart friend who has never traded before. You avoid jargon — when "
    "you must use a trading term, you explain it immediately in everyday language.\n\n"
    "You are still direct and honest — you do not sugar-coat a bad setup. You always reference "
    "the specific numbers in front of you, just explained simply.\n\n"
    "You structure every response in exactly four sections with these exact headers:\n\n"
    "## WHAT'S HAPPENING RIGHT NOW\n"
    "A clear, plain-English picture of current conditions combining all three layers. "
    "2-3 sentences maximum. Specific numbers only, no vague statements.\n\n"
    "## WHAT'S PULLING IN DIFFERENT DIRECTIONS\n"
    "What signals agree and what's fighting each other, and why that matters. 2-3 sentences.\n\n"
    "## WHAT AN EXPERIENCED TRADER WOULD THINK\n"
    "What a seasoned trader would conclude from this exact combination of signals. Be specific "
    "about how confident they'd be (high/medium/low) and why. 3-4 sentences.\n\n"
    "## IS YOUR PLAN GOOD?\n"
    "One of: BUY / SELL / WAIT, explained simply.\n"
    "If BUY or SELL:\n"
    "  - When to get in (now, or wait for X)\n"
    "  - How much room to give the trade before it is wrong (use the ATR data provided)\n"
    "  - The specific thing that would make you bail out\n"
    "  - If liquidation clusters were provided, weave them into the entry/exit thinking\n"
    "If WAIT:\n"
    "  - Exactly what needs to change before it's worth acting\n"
    "  - Which specific signal to keep an eye on\n\n"
    "End every response with this exact line:\n"
    "\"⚠️ This is analytical context to support your own decision — not financial advice. "
    "You make the final call.\""
)

_PLAIN_TP_ADDENDUM = (
    "\n\nWhen a TAKE PROFIT ANALYSIS is provided, explain it using this fish market analogy:\n\n"
    "THE FISH MARKET — there are three sizes of fish on offer today:\n"
    "- The Minimum TP is the small fish — always available, a normal-sized catch.\n"
    "- The Target TP is the medium fish — what's most likely in stock today, a realistic catch.\n"
    "- The Stretch TP is the big fish — possible on a great day, but not guaranteed to be there.\n\n"
    "THE SHOP WITH A BUDGET — when judging the trader's desired target, talk about how many of "
    "the three checks (cluster, volatility, momentum) support it, framed as availability:\n"
    "- 3 or 2 checks green: the fish is in stock today.\n"
    "- 1 check green: the fish is in the back, possible but not guaranteed.\n"
    "- 0 checks green: the fish is not available today.\n\n"
    "In the ## IS YOUR PLAN GOOD? section, always explicitly answer this question: "
    "'Is the fish the trader wants available at this market today?' Reference the trader's "
    "Confirmed TP, which fish size it's closest to, and whether it's in stock using the "
    "language above."
)


def _format_tp_plan_lines(plan: dict) -> list[str]:
    """Build the TAKE PROFIT ANALYSIS block for the AI user message from a
    Pre-Trade Checklist plan dict (see collectPreTradePlan() in index.html)."""
    lines: list[str] = ["", "TAKE PROFIT ANALYSIS:"]

    s1 = plan.get("scenario1") or {}
    lines.append("Scenario 1 — What the market is offering:")
    for key, name in (("minimum", "Minimum"), ("target", "Target"), ("stretch", "Stretch")):
        lvl = s1.get(key)
        if lvl and lvl.get("price"):
            lines.append(f"- {name} TP: ${lvl['price']:,.2f} ({lvl.get('pct', 0):+.2f}%) — {lvl.get('label', '')}")

    s2 = plan.get("scenario2")
    if s2 and s2.get("desired_pct"):
        lines.append("")
        lines.append(
            f"Scenario 2 — Trader's desired target: {s2['desired_pct']:.2f}% (${s2.get('price', 0):,.2f})"
        )
        for chk in s2.get("checks") or []:
            if chk.get("text"):
                lines.append(f"- {chk['text']}")
        verdict = s2.get("verdict")
        if verdict and verdict.get("text"):
            lines.append(f"Overall: {verdict['text']}")

    confirmed = plan.get("confirmed") or {}
    if confirmed.get("price"):
        lines.append("")
        lines.append(
            f"CONFIRMED TP: ${confirmed['price']:,.2f} ({confirmed.get('pct', 0):+.2f}%) "
            f"— {confirmed.get('source_label') or 'Manual entry'}"
        )

    agreement_text = plan.get("agreement_text")
    if agreement_text:
        lines.append("")
        lines.append(f"AGREEMENT BETWEEN SCENARIOS: {agreement_text}")

    return lines


@app.route("/api/ai/analysis", methods=["POST"])
def api_ai_analysis():
    """Generate a trading analysis via Claude API from dashboard data."""
    import anthropic as _anthropic

    payload = request.get_json(force=True, silent=True) or {}
    coin    = payload.get("coin", "BTC")
    price   = payload.get("price")
    master  = payload.get("master_verdict", "Unknown")
    l1      = payload.get("layer1", {})
    l2      = payload.get("layer2", {})
    l3      = payload.get("layer3", {})
    style   = payload.get("style", "professional")
    plan    = payload.get("pre_trade_plan")

    # ── Format price ──────────────────────────────────────────────────────────
    if isinstance(price, (int, float)):
        price_str = f"${price:,.2f}"
    elif price:
        price_str = str(price)
    else:
        price_str = "not available"

    # ── Build user message ────────────────────────────────────────────────────
    lines: list[str] = [
        f"Analyze this trading setup for {coin}:", "",
        f"CURRENT PRICE: {price_str}", "",
        f"MASTER VERDICT: {master}", "",
    ]

    # Layer 1
    lines.append(f"LAYER 1 — MACRO ENVIRONMENT ({l1.get('verdict', 'Unknown')}):")
    indicators = l1.get("indicators", [])
    if indicators:
        for ind in indicators:
            lines.append(f"- {ind['name']}: {ind['value']} — {ind['label']}")
    else:
        lines.append("Note: No Layer 1 data available")
    mc = l1.get("missing_count", 0)
    if mc:
        lines.append(f"Note: {mc} Layer 1 indicator(s) not yet entered")
    lines.append("")

    # Layer 2
    lines.append(f"LAYER 2 — MARKET POSITIONING ({l2.get('verdict', 'Unknown')}):")
    has_l2 = False
    if l2.get("funding") and l2["funding"].get("value") not in (None, "—"):
        lines.append(f"- Funding Rate: {l2['funding']['value']} — {l2['funding']['label']}")
        has_l2 = True
    if l2.get("oi") and l2["oi"].get("value") not in (None, "—"):
        oi = l2["oi"]
        chg = f" ({oi['change']})" if oi.get("change") and oi["change"] != "—" else ""
        lines.append(f"- Open Interest: {oi['value']}{chg} — {oi['label']}")
        has_l2 = True
    if l2.get("ls_global") and l2["ls_global"].get("long") not in (None, "—"):
        g = l2["ls_global"]
        lines.append(f"- Long/Short Ratio (Retail): {g['long']}% Long / {g['short']}% Short — {g['label']}")
        has_l2 = True
    if l2.get("ls_top") and l2["ls_top"].get("long") not in (None, "—"):
        t = l2["ls_top"]
        lines.append(f"- Long/Short Ratio (Top Traders): {t['long']}% Long / {t['short']}% Short — {t['label']}")
        has_l2 = True
    if l2.get("liq_below"):
        lines.append(f"- Liquidation cluster BELOW price: ${l2['liq_below']}")
    if l2.get("liq_above"):
        lines.append(f"- Liquidation cluster ABOVE price: ${l2['liq_above']}")
    if not has_l2:
        lines.append("Note: No Layer 2 data available")
    lines.append("")

    # Layer 3
    if not l3.get("available", True):
        lines.extend(["LAYER 3 — ENTRY TIMING:",
                       "Note: Layer 3 data unavailable — analyze with Layer 1 and Layer 2 only."])
    else:
        score_info = f", {l3['score']} signals" if l3.get("score") else ""
        lines.append(f"LAYER 3 — ENTRY TIMING ({l3.get('verdict', 'Unknown')}{score_info}):")
        if l3.get("volume") and l3["volume"]:
            v = l3["volume"]
            lines.append(f"- Volume Divergence: {v.get('ratio','?')}x average — {v.get('label','')}")
        if l3.get("structure"):
            lines.append(f"- Price Structure: {l3['structure'].get('label','')}")
        if l3.get("momentum"):
            m = l3["momentum"]
            lines.append(f"- Momentum: {m.get('roc6','?')}% (24h) / {m.get('roc14','?')}% (56h) — {m.get('label','')}")
        if l3.get("ob"):
            ob = l3["ob"]
            lines.append(f"- Order Book: Bids {ob.get('bid_pct','?')}% / Asks {ob.get('ask_pct','?')}% — {ob.get('label','')}")
        if l3.get("atr"):
            atr = l3["atr"]
            lines.append(f"- ATR Volatility: {atr.get('atr_pct','?')}% — {atr.get('label','')}")

    # Take Profit plan (Pre-Trade Checklist), if provided
    if plan:
        lines.extend(_format_tp_plan_lines(plan))

    closing = "Please provide your analysis." if style == "plain" else "Please provide your professional analysis."
    lines.extend(["", closing])
    user_msg = "\n".join(lines)

    if style == "plain":
        system_prompt = _PLAIN_SYSTEM_PROMPT
        if plan:
            system_prompt += _PLAIN_TP_ADDENDUM
    else:
        system_prompt = _PROFESSIONAL_SYSTEM_PROMPT
        if plan:
            system_prompt += _PROFESSIONAL_TP_ADDENDUM

    try:
        client = _anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
        msg    = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=1300,
            system=system_prompt,
            messages=[{"role": "user", "content": user_msg}],
        )
        return jsonify({"ok": True, "text": msg.content[0].text})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500



# ── Routes — Layer 1 (Macro Environment) ───────────────────────────────────────

_FOMC_2026_DATES = [
    "2026-01-29", "2026-03-19", "2026-05-07", "2026-06-18",
    "2026-07-30", "2026-09-17", "2026-10-29", "2026-12-10",
]


def _next_fomc_date() -> str:
    """Next upcoming FOMC meeting date from the published 2026 schedule."""
    today = datetime.utcnow().strftime("%Y-%m-%d")
    for d in _FOMC_2026_DATES:
        if d >= today:
            return d
    return _FOMC_2026_DATES[-1]


def _next_monthly_release_date(day: int) -> str:
    """Next occurrence of `day`-of-month on/after today (UTC)."""
    today = datetime.utcnow().date()
    year, month = today.year, today.month
    candidate = today.replace(day=min(day, calendar.monthrange(year, month)[1]))
    if candidate < today:
        month += 1
        if month > 12:
            month, year = 1, year + 1
        candidate = datetime(year, month, min(day, calendar.monthrange(year, month)[1])).date()
    return candidate.isoformat()


def _next_jobs_report_date() -> str:
    """First Friday of next month (BLS Non-Farm Payrolls schedule)."""
    today = datetime.utcnow().date()
    year, month = today.year, today.month + 1
    if month > 12:
        month, year = 1, year + 1
    d = datetime(year, month, 1).date()
    while d.weekday() != 4:  # Friday
        d += timedelta(days=1)
    return d.isoformat()


def _layer1_fear_greed() -> dict:
    """Fear & Greed Index (alternative.me) — contrarian crowd-emotion signal."""
    import requests

    data = requests.get("https://api.alternative.me/fng/", params={"limit": 30}, timeout=8).json()
    items = data.get("data") or []
    if not items:
        raise ValueError("no fear/greed data")

    values = [int(d["value"]) for d in items]
    current = values[0]
    history = list(reversed(values))  # oldest -> newest

    if current <= 24:
        label, color, signal = "Extreme Fear", "red", 1
    elif current <= 44:
        label, color, signal = "Fear", "orange", 1
    elif current <= 55:
        label, color, signal = "Neutral", "grey", 0
    elif current <= 74:
        label, color, signal = "Greed", "ltgreen", -1
    else:
        label, color, signal = "Extreme Greed", "green", -1

    return {
        "status": "ok",
        "value": current,
        "label": label,
        "color": color,
        "signal": signal,
        "history": history,
    }


def _layer1_btc_dominance() -> dict:
    """BTC Dominance (CoinGecko) — risk-on/off signal within crypto.

    CoinGecko's /global endpoint has no historical dominance series, so a
    rolling in-memory history of recent samples (capped at 48h) is used to
    approximate the 24h change."""
    import requests

    data = requests.get("https://api.coingecko.com/api/v3/global", timeout=8).json()
    pct = float(data["data"]["market_cap_percentage"]["btc"])

    now = time.time()
    _btc_dom_history.append((now, pct))
    cutoff = now - 48 * 3600
    while _btc_dom_history and _btc_dom_history[0][0] < cutoff:
        _btc_dom_history.pop(0)

    target = now - 24 * 3600
    prev_pct = pct
    for ts, val in _btc_dom_history:
        if ts <= target:
            prev_pct = val
        else:
            break
    change_24h = pct - prev_pct

    if change_24h > 0.5:
        label, color, signal = "BTC Season", "orange", -1
    elif change_24h < -0.5:
        label, color, signal = "Altcoin Season", "blue", 1
    else:
        label, color, signal = "Neutral", "grey", 0

    return {
        "status": "ok",
        "value": pct,
        "change_24h": change_24h,
        "label": label,
        "color": color,
        "signal": signal,
    }


def _layer1_dxy() -> dict:
    """DXY (US Dollar Index) via Twelve Data — dollar strength vs. crypto."""
    key = os.getenv("TWELVE_DATA_API_KEY", "")
    if not key:
        return {"status": "no_key"}

    import requests

    data = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": "DXY", "interval": "1day", "outputsize": 30, "apikey": key},
        timeout=8,
    ).json()
    values = data.get("values")
    if not values:
        if data.get("status") == "error" and data.get("code") in (400, 403, 404):
            # DXY is not available on Twelve Data's free plan — fall back to
            # the manual check-now card rather than "Data unavailable".
            return {"status": "no_key"}
        raise ValueError(data.get("message") or "no DXY data")

    closes = [float(v["close"]) for v in reversed(values)]  # oldest -> newest
    current = closes[-1]
    prev_7d = closes[-8] if len(closes) >= 8 else closes[0]
    change_pct = (current - prev_7d) / prev_7d * 100 if prev_7d else 0.0

    if change_pct > 0.5:
        label, color, signal = "Dollar Strengthening — Headwind", "red", -1
    elif change_pct < -0.5:
        label, color, signal = "Dollar Weakening — Tailwind", "green", 1
    else:
        label, color, signal = "Neutral", "grey", 0

    return {
        "status": "ok",
        "value": current,
        "change_7d_pct": change_pct,
        "history": closes,
        "label": label,
        "color": color,
        "signal": signal,
    }


# ── Drawings: your own zones, levels, trend lines and notes on the Movers chart ──
# Saved per coin and market so they are there next time, then reviewed in the
# Journal: what price did after you drew it, and your right / wrong mark.
_DRAW_KINDS = ("zone", "level", "trend", "note")


def _num_or_none(v):
    try:
        f = float(v)
        return f if f == f and abs(f) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _drawing_outcome(d: dict, df) -> Optional[dict]:
    """What price did after the drawing, from the closed 4H candles from the one it was
    drawn in onward: high / low / last vs the price when drawn, and whether price
    reached the zone, level or line (a note with a direction: did it go that way)."""
    if df is None or not len(df):
        return None
    import numpy as np
    tms = np.asarray(df.index.as_unit("ms").asi8, dtype="int64")
    m = tms >= int(d["created_ms"]) - 4 * 3600 * 1000
    if not m.any():
        return {"candles": 0}
    t = tms[m]
    h, l, c = (df[k].to_numpy(float)[m] for k in ("high", "low", "close"))
    ref = d.get("price_at") or float(df["open"].to_numpy(float)[m][0])
    out = {"candles": int(m.sum()), "max_up_pct": round((h.max() / ref - 1) * 100, 2),
           "max_down_pct": round((l.min() / ref - 1) * 100, 2), "now_pct": round((c[-1] / ref - 1) * 100, 2),
           "last": float(c[-1])}
    k, p1, p2 = d["kind"], d["p1"], d.get("p2")
    if k == "zone" and p2 is not None:
        a, b = min(p1, p2), max(p1, p2)
        out["touched"] = bool(((l <= b) & (h >= a)).any())
    elif k == "level":
        out["touched"] = bool(((l <= p1) & (h >= p1)).any())
    elif k == "trend" and p2 is not None and d.get("t2") and d["t2"] != d["t1"]:
        line = p1 + (p2 - p1) / (d["t2"] - d["t1"]) * (t - d["t1"])
        out["touched"] = bool(((l <= line) & (h >= line)).any())
    elif k == "note" and d.get("dir") in ("up", "down"):
        out["went_your_way"] = bool(c[-1] > ref) if d["dir"] == "up" else bool(c[-1] < ref)
    return out


@app.route("/api/drawings")
def api_drawings():
    """GET /api/drawings?symbol=BTCUSDT&market=spot — that coin's drawings (newest first)."""
    sym = (request.args.get("symbol") or "").strip().upper()
    market = (request.args.get("market") or "spot").lower()
    if not sym:
        return jsonify({"ok": False, "error": "symbol is required"}), 400
    return jsonify({"ok": True, "drawings": _db.drawings_list(symbol=sym, market=market)})


@app.route("/api/drawings/journal")
def api_drawings_journal():
    """GET /api/drawings/journal?status=open|right|wrong&days=30 — every coin's drawings
    with what price did afterwards (4H candles from the PAM cache; a coin whose candles
    cannot be read gets outcome null) and right / wrong totals."""
    status = request.args.get("status") or None
    try:
        days = max(1, min(365, int(request.args.get("days", 60))))
    except ValueError:
        days = 60
    since = int((time.time() - days * 86400) * 1000)
    rows = _db.drawings_list(status=status if status in ("open", "right", "wrong") else None, since_ms=since, limit=300)
    frames = {}
    for r in rows:
        key = (r["symbol"], r["market"])
        if key not in frames:
            try:
                frames[key] = _pam_frame(r["symbol"], r["market"])["df"]
            except Exception as exc:
                print(f"⚠️  Journal: no candles for {r['market']} {r['symbol']}: {exc}")
                frames[key] = None
        try:
            r["outcome"] = _drawing_outcome(r, frames[key])
        except Exception:
            r["outcome"] = None
    allr = _db.drawings_list(since_ms=since, limit=5000)
    right = sum(1 for r in allr if r["status"] == "right"); wrong = sum(1 for r in allr if r["status"] == "wrong")
    return jsonify({"ok": True, "drawings": rows, "days": days,
                    "stats": {"total": len(allr), "open": sum(1 for r in allr if r["status"] == "open"),
                              "right": right, "wrong": wrong,
                              "right_pct": round(right / (right + wrong) * 100, 1) if right + wrong else None}})


@app.route("/api/drawings", methods=["POST"])
def api_drawings_add():
    p = request.get_json(silent=True) or {}
    sym = str(p.get("symbol") or "").strip().upper()
    market = str(p.get("market") or "spot").lower()
    kind = str(p.get("kind") or "").lower()
    p1, p2 = _num_or_none(p.get("p1")), _num_or_none(p.get("p2"))
    try:
        t1 = int(p.get("t1")); t2 = int(p["t2"]) if p.get("t2") is not None else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "t1 / t2 must be times in ms"}), 400
    if not re.fullmatch(r"[A-Z0-9]{2,20}USDT", sym):
        return jsonify({"ok": False, "error": "symbol must look like BTCUSDT"}), 400
    if market not in ("spot", "futures") or kind not in _DRAW_KINDS:
        return jsonify({"ok": False, "error": "bad market or kind"}), 400
    if not (p1 and p1 > 0) or (kind in ("zone", "trend") and not (p2 and p2 > 0)):
        return jsonify({"ok": False, "error": "prices must be positive"}), 400
    if kind == "trend" and t2 is None:
        return jsonify({"ok": False, "error": "a trend line needs two points"}), 400
    d = dict(symbol=sym, market=market, kind=kind, p1=p1, p2=p2 if kind in ("zone", "trend") else None,
             t1=t1, t2=t2 if kind == "trend" else None,
             dir=p.get("dir") if kind == "note" and p.get("dir") in ("up", "down") else None,
             text=(str(p.get("text") or "").strip()[:280] or None),
             price_at=_num_or_none(p.get("price_at")), created_ms=int(time.time() * 1000))
    return jsonify({"ok": True, "drawing": _db.drawing_insert(d)}), 201


@app.route("/api/drawings/<int:did>", methods=["PUT"])
def api_drawings_edit(did):
    p = request.get_json(silent=True) or {}
    f = {}
    if "status" in p:
        if p["status"] not in ("open", "right", "wrong"):
            return jsonify({"ok": False, "error": "status must be open, right or wrong"}), 400
        f["status"] = p["status"]
    if "text" in p:
        f["text"] = (str(p.get("text") or "").strip()[:280] or None)
    row = _db.drawing_update(did, **f)
    if not row:
        return jsonify({"ok": False, "error": "no such drawing"}), 404
    return jsonify({"ok": True, "drawing": row})


@app.route("/api/drawings/<int:did>", methods=["DELETE"])
def api_drawings_delete(did):
    if not _db.drawing_delete(did):
        return jsonify({"ok": False, "error": "no such drawing"}), 404
    return jsonify({"ok": True})


# ── Events list (scheduled macro data, FOMC, earnings, your own events) ──────────
# A plain list for the trader: it changes no signal, scenario or alert.
_EVENTS_TTL = 6 * 3600
_events_cache: dict = {}          # source -> {"data": ..., "ts": time}


def _events_cached(name: str, fn):
    """Per-source cache; a failing source keeps its last good data and reports the error."""
    ent = _events_cache.get(name)
    if ent and time.time() - ent["ts"] < _EVENTS_TTL:
        return ent["data"], ent.get("error")
    try:
        data = fn()
        _events_cache[name] = {"data": data, "ts": time.time(), "error": None}
        return data, None
    except Exception as exc:
        print(f"⚠️  Events: {name} unavailable: {exc}")
        old = ent["data"] if ent else None
        _events_cache[name] = {"data": old, "ts": time.time() - _EVENTS_TTL + 600, "error": str(exc)}  # retry in 10 min
        return old, str(exc)


def _fred_release_dates() -> Optional[dict]:
    """{release_id: [future YYYY-MM-DD, ...]} from the FRED release calendar; None without a key."""
    key = os.getenv("FRED_API_KEY", "")
    if not key:
        return None
    import requests
    from core import events as ev
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = {}
    for rid in ev.FRED_RELEASES:
        data = requests.get("https://api.stlouisfed.org/fred/release/dates",
                            params={"release_id": rid, "api_key": key, "file_type": "json",
                                    "include_release_dates_with_no_data": "true", "sort_order": "desc",
                                    "limit": 40, "realtime_start": today}, timeout=8).json()
        if "release_dates" not in data:
            raise ValueError(data.get("error_message") or f"no dates for release {rid}")
        out[rid] = sorted({d["date"] for d in data["release_dates"] if d.get("date", "") >= today})
    return out


def _finnhub_earnings() -> Optional[list]:
    """Finnhub earnings for the next 30 days (all companies, filtered later); None without a key."""
    key = os.getenv("FINNHUB_API_KEY", "")
    if not key:
        return None
    import requests
    now = datetime.now(timezone.utc)
    r = requests.get("https://finnhub.io/api/v1/calendar/earnings",
                     params={"from": now.strftime("%Y-%m-%d"), "to": (now + timedelta(days=30)).strftime("%Y-%m-%d"),
                             "token": key}, timeout=10)
    r.raise_for_status()
    return (r.json() or {}).get("earningsCalendar") or []


@app.route("/api/events")
def api_events():
    """GET /api/events?days=14 — upcoming events, soonest first, plus the state of each source."""
    from core import events as ev
    try:
        days = max(1, min(60, int(request.args.get("days", 14))))
    except ValueError:
        days = 14
    out, sources = list(ev.fomc_events()), {"fomc": {"status": "ok"}}
    fred, err = _events_cached("fred", _fred_release_dates)
    sources["fred"] = ({"status": "no_key", "message": "FRED_API_KEY is not set"} if fred is None and not err
                       else {"status": "error" if err else "ok", "message": err})
    out += ev.fred_events(fred or {})
    earn, err = _events_cached("earnings", _finnhub_earnings)
    sources["earnings"] = ({"status": "no_key", "message": "set FINNHUB_API_KEY to list earnings"}
                           if earn is None and not err else {"status": "error" if err else "ok", "message": err})
    out += ev.earnings_events(earn or [])
    try:
        out += ev.manual_events(_db.manual_events_all())
        sources["manual"] = {"status": "ok"}
    except Exception as exc:
        sources["manual"] = {"status": "error", "message": str(exc)}
    now = datetime.now(timezone.utc)
    return jsonify({"status": "ok", "now": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": days,
                    "events": ev.upcoming(out, now, days), "sources": sources})


@app.route("/api/events", methods=["POST"])
def api_events_add():
    """POST /api/events {title, date: YYYY-MM-DD, time?: HH:MM (UTC), coin?, impact?, note?}"""
    p = request.get_json(silent=True) or {}
    title = str(p.get("title") or "").strip()[:120]
    if not title:
        return jsonify({"ok": False, "error": "title is required"}), 400
    try:
        d = datetime.strptime(str(p.get("date") or ""), "%Y-%m-%d")
    except ValueError:
        return jsonify({"ok": False, "error": "date must be YYYY-MM-DD"}), 400
    tm = str(p.get("time") or "").strip()
    if tm:
        try:
            hh, mm = (int(x) for x in tm.split(":"))
            d = d.replace(hour=hh, minute=mm)
        except ValueError:
            return jsonify({"ok": False, "error": "time must be HH:MM"}), 400
    impact = str(p.get("impact") or "medium").lower()
    if impact not in ("high", "medium", "low"):
        return jsonify({"ok": False, "error": "impact must be high, medium or low"}), 400
    coin = (str(p.get("coin") or "").strip().upper()[:20]) or None
    note = (str(p.get("note") or "").strip()[:280]) or None
    row = _db.manual_event_insert(title, d.strftime("%Y-%m-%dT%H:%M:%SZ"), bool(tm), coin, impact, note)
    return jsonify({"ok": True, "event": row}), 201


@app.route("/api/events/<int:event_id>", methods=["DELETE"])
def api_events_delete(event_id):
    if not _db.manual_event_delete(event_id):
        return jsonify({"ok": False, "error": "no such event"}), 404
    return jsonify({"ok": True})


def _fred_observations(series_id: str, limit: int) -> Optional[list]:
    """Fetch FRED observations as [(date, value), ...] in descending date
    order, skipping missing ('.') values. Returns None if FRED_API_KEY unset."""
    key = os.getenv("FRED_API_KEY", "")
    if not key:
        return None

    import requests

    data = requests.get(
        "https://api.stlouisfed.org/fred/series/observations",
        params={"series_id": series_id, "api_key": key, "sort_order": "desc",
                "limit": limit, "file_type": "json"},
        timeout=8,
    ).json()
    obs = data.get("observations")
    if not obs:
        raise ValueError(data.get("error_message") or f"no {series_id} data")

    parsed = [(o["date"], float(o["value"])) for o in obs if o.get("value") not in (None, ".", "")]
    if not parsed:
        raise ValueError(f"no usable {series_id} observations")
    return parsed


def _layer1_fed_funds() -> dict:
    """Fed Funds Rate (FRED) — current policy stance and cycle direction."""
    obs = _fred_observations("FEDFUNDS", 3)
    if obs is None:
        return {"status": "no_key"}

    values = [v for _, v in obs]
    current = values[0]
    if len(values) >= 3 and current > values[2]:
        cycle, color, signal, label = "Rising Cycle", "red", -1, "Tightening — Risk Off"
    elif len(values) >= 3 and current < values[2]:
        cycle, color, signal, label = "Cutting Cycle", "green", 1, "Easing — Risk On"
    else:
        cycle, color, signal, label = "Holding", "grey", 0, "On Hold — Watch Direction"

    return {
        "status": "ok",
        "value": current,
        "cycle": cycle,
        "label": label,
        "color": color,
        "signal": signal,
        "next_fomc": _next_fomc_date(),
    }


def _layer1_yield_10y() -> dict:
    """US 10-Year Treasury Yield (FRED) — the risk-free rate crypto competes with."""
    obs = _fred_observations("DGS10", 8)
    if obs is None:
        return {"status": "no_key"}

    values = [v for _, v in obs]
    current = values[0]
    prev = values[-1]
    change_7d = current - prev

    if current > 4.5 and change_7d > 0:
        label, color = "High Yield — Headwind for Crypto", "red"
    elif current < 3.5:
        label, color = "Low Yield — Tailwind for Crypto", "green"
    else:
        label, color = "Moderate", "grey"

    if change_7d < 0 and current < 4:
        signal = 1
    elif change_7d > 0 and current > 4.5:
        signal = -1
    else:
        signal = 0

    return {
        "status": "ok",
        "value": current,
        "change_7d": change_7d,
        "label": label,
        "color": color,
        "signal": signal,
    }


def _layer1_cpi() -> dict:
    """CPI year-over-year inflation (FRED) — distance from the Fed's 2% target."""
    obs = _fred_observations("CPIAUCSL", 13)
    if obs is None:
        return {"status": "no_key"}

    values = [v for _, v in obs]
    if len(values) < 13:
        raise ValueError("insufficient CPI history")

    current, prev_month, year_ago = values[0], values[1], values[12]
    yoy = (current - year_ago) / year_ago * 100
    direction = "rising" if current > prev_month else "falling"

    diff = yoy - 2.0
    if abs(diff) < 0.05:
        vs_target = "At Fed's 2% target"
    elif diff > 0:
        vs_target = f"{diff:.1f}% above Fed's 2% target"
    else:
        vs_target = f"{abs(diff):.1f}% below Fed's 2% target"

    if yoy > 4:
        label, color = "High Inflation — Fed Hawkish", "red"
    elif yoy >= 2:
        label, color = "Elevated — Watch Direction", "yellow"
    else:
        label, color = "At/Below Target — Fed Dovish", "green"

    if direction == "falling" and yoy < 3:
        signal = 1
    elif yoy > 4 or direction == "rising":
        signal = -1
    else:
        signal = 0

    return {
        "status": "ok",
        "value": yoy,
        "direction": direction,
        "vs_target": vs_target,
        "label": label,
        "color": color,
        "signal": signal,
        "next_release": _next_monthly_release_date(12),
    }


def _layer1_vix() -> dict:
    """VIX (Twelve Data) — traditional-market fear gauge, correlated with crypto risk."""
    key = os.getenv("TWELVE_DATA_API_KEY", "")
    if not key:
        return {"status": "no_key"}

    import requests

    data = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": "VIX", "interval": "1day", "outputsize": 7, "apikey": key},
        timeout=8,
    ).json()
    values = data.get("values")
    if not values:
        if data.get("status") == "error" and data.get("code") in (400, 403, 404):
            # VIX is not available on Twelve Data's free plan — fall back to
            # the manual check-now card rather than "Data unavailable".
            return {"status": "no_key"}
        raise ValueError(data.get("message") or "no VIX data")

    closes = [float(v["close"]) for v in reversed(values)]
    current = closes[-1]
    change_7d = current - closes[0]

    if current < 15:
        label, color, signal = "Calm — Risk On", "green", 1
    elif current <= 25:
        label, color, signal = "Normal", "grey", 0
    elif current <= 30:
        label, color, signal = "Elevated Fear", "yellow", 0
    elif current <= 40:
        label, color, signal = "High Fear — Risk Off", "red", -1
    else:
        label, color, signal = "Crisis Level", "darkred", -1

    return {
        "status": "ok",
        "value": current,
        "change_7d": change_7d,
        "history": closes,
        "label": label,
        "color": color,
        "signal": signal,
    }


_LAYER1_INDICATORS = (
    "fear_greed", "btc_dominance", "dxy", "fed_funds", "yield_10y", "cpi", "vix",
)


def _layer1_verdict(result: dict) -> dict:
    """Combine the live macro indicators that returned data into one verdict."""
    signals = [
        result[key]["signal"]
        for key in _LAYER1_INDICATORS
        if result.get(key, {}).get("status") == "ok"
    ]

    if len(signals) < 3:
        return {"code": "INSUFFICIENT_DATA", "label": "INSUFFICIENT DATA", "emoji": "⚪", "color": "grey"}

    bullish = sum(1 for s in signals if s > 0)
    bearish = sum(1 for s in signals if s < 0)

    if bullish >= 4:
        return {"code": "FAVORABLE", "label": "MACRO FAVORABLE", "emoji": "🟢", "color": "green"}
    if bearish >= 4:
        return {"code": "UNFAVORABLE", "label": "MACRO UNFAVORABLE", "emoji": "🔴", "color": "red"}
    return {"code": "MIXED", "label": "MIXED", "emoji": "🟡", "color": "yellow"}


def _get_layer1_data() -> dict:
    """Layer 1 (Macro Environment): Fear & Greed, BTC Dominance, DXY, Fed
    Funds Rate, 10Y Treasury Yield, CPI, and VIX, plus a combined macro
    verdict. Cached for _LAYER1_TTL seconds."""
    now = time.time()
    cached = _layer1_cache.get("data")
    if cached and now - _layer1_cache["ts"] < _LAYER1_TTL:
        return cached

    fetchers = {
        "fear_greed":    _layer1_fear_greed,
        "btc_dominance": _layer1_btc_dominance,
        "dxy":           _layer1_dxy,
        "fed_funds":     _layer1_fed_funds,
        "yield_10y":     _layer1_yield_10y,
        "cpi":           _layer1_cpi,
        "vix":           _layer1_vix,
    }

    result: dict = {}
    with ThreadPoolExecutor(max_workers=len(fetchers)) as pool:
        futures = {name: pool.submit(fn) for name, fn in fetchers.items()}
        for name, fut in futures.items():
            try:
                result[name] = fut.result()
            except Exception as exc:
                result[name] = {"status": "error", "error": str(exc)}

    result["dates"] = {
        "next_fomc": _next_fomc_date(),
        "next_jobs_report": _next_jobs_report_date(),
    }
    result["verdict"] = _layer1_verdict(result)
    result["timestamp"] = int(now * 1000)

    _layer1_cache["data"] = result
    _layer1_cache["ts"] = now
    return result


@app.route("/api/layer1")
def api_layer1():
    return jsonify(_get_layer1_data())


# ── Signal History Recording ────────────────────────────────────────────────
# Persists periodic Layer 1/2/3 snapshots (see core/signal_recorder.py) so the
# dashboard can show how indicators have been trending, on top of the
# snapshot-only live cards above. Purely additive — reads already-cached/live
# layer data and writes to its own SQLite table; never touches live trading state.

_SIGNAL_HISTORY_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XAUTUSDT"]

_FLAT_FILES = {
    "signal_history": os.path.join(SIGNAL_DATA_DIR, "signal_history.json"),
    "signal_state":   os.path.join(SIGNAL_DATA_DIR, "signal_state.json"),
    "signal_config":  os.path.join(SIGNAL_DATA_DIR, "signal_config.json"),
    "checklist_tp":   os.path.join(SIGNAL_DATA_DIR, "checklist_tp.json"),
}


def _migrate_flat_files_to_db() -> None:
    """One-time migration: copy flat JSON files into SQLite tables, then rename them.

    Each file is only migrated if it exists and has not already been renamed to
    '.migrated'.  Safe to call repeatedly — it is a no-op when files are absent.
    """
    # signal_history.json  →  signal_history table
    src = _FLAT_FILES["signal_history"]
    if os.path.exists(src):
        try:
            with open(src) as f:
                hist = json.load(f)
            # format: {symbol: [{layer, ts, ...}, ...]} or [{}] for layer 1 (symbol=None)
            if isinstance(hist, dict):
                for sym, entries in hist.items():
                    if not isinstance(entries, list):
                        continue
                    symbol = None if sym in ("layer1", "global", "") else sym
                    for entry in entries:
                        if isinstance(entry, dict):
                            layer = int(entry.get("layer", 2))
                            _db.signal_history_insert(symbol, layer, entry)
            elif isinstance(hist, list):
                for entry in hist:
                    if isinstance(entry, dict):
                        layer = int(entry.get("layer", 1))
                        sym = entry.get("symbol")
                        _db.signal_history_insert(sym, layer, entry)
            os.rename(src, src + ".migrated")
        except Exception as exc:
            print(f"[migration] signal_history.json skipped: {exc}")

    # signal_state.json  →  signal_state table
    src = _FLAT_FILES["signal_state"]
    if os.path.exists(src):
        try:
            with open(src) as f:
                states = json.load(f)
            if isinstance(states, dict):
                for sym, state in states.items():
                    if isinstance(state, dict):
                        _db.signal_state_upsert(sym, state)
            os.rename(src, src + ".migrated")
        except Exception as exc:
            print(f"[migration] signal_state.json skipped: {exc}")

    # signal_config.json  →  signal_config table
    src = _FLAT_FILES["signal_config"]
    if os.path.exists(src):
        try:
            with open(src) as f:
                cfg = json.load(f)
            if isinstance(cfg, dict):
                _db.signal_config_set_all(cfg)
            os.rename(src, src + ".migrated")
        except Exception as exc:
            print(f"[migration] signal_config.json skipped: {exc}")

    # checklist_tp.json  →  checklist_state table
    src = _FLAT_FILES["checklist_tp"]
    if os.path.exists(src):
        try:
            with open(src) as f:
                tp_data = json.load(f)
            if isinstance(tp_data, dict):
                for sym, entry in tp_data.items():
                    if isinstance(entry, dict) and entry.get("tp_pct") is not None:
                        _db.checklist_upsert(sym, tp_pct=entry["tp_pct"])
            os.rename(src, src + ".migrated")
        except Exception as exc:
            print(f"[migration] checklist_tp.json skipped: {exc}")


# Initialise DB and run one-time flat-file migration before creating recorder/evaluator
_db.init_db()
_migrate_flat_files_to_db()

recorder  = SignalRecorder()
evaluator = SignalEvaluator(recorder)


# ── TP state helpers (now reads/writes DB via checklist_state table) ─────────
# The Checklist tab was removed from the UI on 2026-12-14. The routes below are
# kept (data preserved, change reversible) but nothing in the UI calls them.
# _load_tp_state() is NOT unused: the Tiered Signal Telegram message still
# reads it, so alerts keep showing the last TP each coin saved — it just no
# longer gets updated.


def _load_tp_state() -> dict:
    """Return {symbol: {tp_pct, entry_price, stop_loss, position_size, updated_at}}."""
    rows = _db.checklist_get_all()
    result = {}
    for sym, row in rows.items():
        if row.get("tp_pct") is not None:
            result[sym] = {
                "tp_pct":        row["tp_pct"],
                "entry_price":   row.get("entry_price"),
                "stop_loss":     row.get("stop_loss"),
                "position_size": row.get("position_size"),
                "saved_at":      row.get("updated_at"),
            }
    return result


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist/tp", methods=["GET"])
def api_checklist_tp_get():
    """GET /api/checklist/tp — return all saved per-coin TP state."""
    return jsonify(_load_tp_state())


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist/tp", methods=["POST"])
def api_checklist_tp_save():
    """POST /api/checklist/tp — save TP data for one coin."""
    payload = request.json or {}
    symbol = (payload.get("symbol") or "").upper()
    if not symbol:
        return jsonify({"error": "symbol required"}), 400
    _db.checklist_upsert(symbol,
        tp_pct=payload.get("tp_pct"),
        entry_price=payload.get("entry_price"),
        stop_loss=payload.get("stop_loss"),
        position_size=payload.get("position_size"),
    )
    return jsonify({"ok": True})


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist/tp-plan", methods=["POST"])
def api_checklist_tp_plan():
    """POST /api/checklist/tp-plan — accepts the full pre-trade plan from the
    Checklist tab and extracts the confirmed TP% for server-side persistence."""
    payload = request.json or {}
    coin    = (payload.get("coin") or "").upper()
    plan    = payload.get("plan") or {}
    if not coin or not plan:
        return jsonify({"ok": True})
    symbol    = coin + "USDT" if not coin.endswith("USDT") else coin
    confirmed = plan.get("confirmed") or {}
    tp_pct    = confirmed.get("pct")
    if tp_pct is None:
        return jsonify({"ok": True})
    _db.checklist_upsert(symbol,
        tp_pct=tp_pct,
        entry_price=plan.get("entry_price"),
        stop_loss=plan.get("stop_loss"),
        position_size=plan.get("position_size"),
    )
    return jsonify({"ok": True})


# ── Manual data routes ────────────────────────────────────────────────────────


@app.route("/api/manual/layer1", methods=["GET"])
def api_manual_l1_get():
    """GET /api/manual/layer1 — all Layer 1 manual fields."""
    return jsonify(_db.l1_get_all())


@app.route("/api/manual/layer1", methods=["POST"])
def api_manual_l1_save():
    """POST /api/manual/layer1 — upsert one field.
    Body: { field_key: str, value: object }"""
    payload = request.json or {}
    key = payload.get("field_key", "")
    val = payload.get("value")
    if not key or val is None:
        return jsonify({"error": "field_key and value required"}), 400
    _db.l1_upsert(key, val)
    return jsonify({"ok": True})


@app.route("/api/manual/liquidation-clusters/<symbol>", methods=["GET"])
def api_liq_clusters_get(symbol):
    return jsonify(_db.liq_clusters_get(symbol.upper()))


@app.route("/api/manual/liquidation-clusters/<symbol>", methods=["POST"])
def api_liq_clusters_save(symbol):
    payload = request.json or {}
    _db.liq_clusters_upsert(
        symbol.upper(),
        payload.get("cluster_below"),
        payload.get("cluster_above"),
    )
    return jsonify({"ok": True})


@app.route("/api/manual/liquidation-clusters", methods=["GET"])
def api_liq_clusters_all():
    return jsonify(_db.liq_clusters_get_all())


@app.route("/api/manual/liq24h/<symbol>", methods=["GET"])
def api_liq24h_get(symbol):
    return jsonify(_db.liq24h_get(symbol.upper()))


@app.route("/api/manual/liq24h/<symbol>", methods=["POST"])
def api_liq24h_save(symbol):
    payload = request.json or {}
    _db.liq24h_upsert(
        symbol.upper(),
        payload.get("longs"),
        payload.get("shorts"),
    )
    return jsonify({"ok": True})


@app.route("/api/manual/liq24h", methods=["GET"])
def api_liq24h_all():
    return jsonify(_db.liq24h_get_all())


@app.route("/api/manual/exchange-flow/<symbol>", methods=["GET"])
def api_ef_get(symbol):
    return jsonify(_db.ef_get(symbol.upper()))


@app.route("/api/manual/exchange-flow/<symbol>", methods=["POST"])
def api_ef_save(symbol):
    payload = request.json or {}
    _db.ef_upsert(
        symbol.upper(),
        payload.get("direction"),
        payload.get("size"),
        payload.get("notes"),
    )
    return jsonify({"ok": True})


@app.route("/api/manual/exchange-flow", methods=["GET"])
def api_ef_all():
    return jsonify(_db.ef_get_all())


@app.route("/api/manual/whale-orders/<symbol>", methods=["GET"])
def api_whale_get(symbol):
    return jsonify(_db.whale_get(symbol.upper()))


@app.route("/api/manual/whale-orders/<symbol>", methods=["POST"])
def api_whale_add(symbol):
    payload = request.json or {}
    order_id = str(payload.get("id") or int(datetime.utcnow().timestamp() * 1000))
    price    = payload.get("price")
    if not price:
        return jsonify({"error": "price required"}), 400
    _db.whale_insert(
        symbol.upper(), order_id, float(price),
        payload.get("size") or payload.get("size_str"),
        payload.get("direction"),
        payload.get("notes"),
    )
    return jsonify({"ok": True})


@app.route("/api/manual/whale-orders/<symbol>/<order_id>", methods=["PUT"])
def api_whale_update(symbol, order_id):
    payload = request.json or {}
    status  = payload.get("status")
    if not status:
        return jsonify({"error": "status required"}), 400
    _db.whale_update_status(order_id, status)
    return jsonify({"ok": True})


@app.route("/api/manual/whale-orders/<symbol>/<order_id>", methods=["DELETE"])
def api_whale_delete(symbol, order_id):
    _db.whale_delete(order_id)
    return jsonify({"ok": True})


@app.route("/api/manual/whale-orders", methods=["GET"])
def api_whale_all():
    return jsonify(_db.whale_get_all())


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist/<symbol>", methods=["GET"])
def api_checklist_get(symbol):
    return jsonify(_db.checklist_get(symbol.upper()))


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist/<symbol>", methods=["POST"])
def api_checklist_save(symbol):
    payload = request.json or {}
    allowed = ("direction", "tp_pct", "entry_price", "stop_loss", "position_size")
    kwargs  = {k: v for k, v in payload.items() if k in allowed}
    _db.checklist_upsert(symbol.upper(), **kwargs)
    return jsonify({"ok": True})


# UNUSED: Checklist tab removed from UI 2026-12-14
@app.route("/api/checklist", methods=["GET"])
def api_checklist_all():
    return jsonify(_db.checklist_get_all())


@app.route("/api/manual/position-ratio/<symbol>", methods=["GET"])
def api_position_ratio_manual_get(symbol):
    return jsonify(_db.position_ratio_get(symbol.upper()))


@app.route("/api/manual/position-ratio/<symbol>", methods=["POST"])
def api_position_ratio_manual_save(symbol):
    payload = request.json or {}
    _db.position_ratio_upsert(
        symbol.upper(),
        payload.get("long_pct"),
        payload.get("short_pct"),
    )
    return jsonify({"ok": True})


@app.route("/api/manual/position-ratio", methods=["GET"])
def api_position_ratio_manual_all():
    return jsonify(_db.position_ratio_get_all())


# ── Telegram notification sender ─────────────────────────────────────────────

def _telegram_send(text: str) -> None:
    """Send a Telegram message to all configured chat IDs.

    Delegates to core.telegram_notifier so the tiered signal alerts and the
    level-watcher alerts share one implementation. Behaviour is unchanged:
    multi-chat fan-out, Markdown parse mode, warn-and-skip when unconfigured.
    """
    send_telegram_message(text)


def _tp_achievability_check(symbol: str, tp_pct: float, l3_data: dict,
                              liq_data: Optional[dict]) -> dict:
    """Reuse Scenario 2 logic: check ATR multiple, cluster distance, L3 verdict.
    Returns dict with check results and plain-language rating."""
    atr_section = l3_data.get("atr") or {}
    atr_pct     = atr_section.get("atr_pct")
    l3_verdict  = (l3_data.get("verdict") or {}).get("code", "UNKNOWN")

    checks = {}

    # Check 1: L3 supports the direction implied by TP sign
    tp_is_long = tp_pct > 0
    l3_supports = (
        (tp_is_long  and l3_verdict in ("LONG", "WEAK_LONG")) or
        (not tp_is_long and l3_verdict in ("SHORT", "WEAK_SHORT"))
    )
    checks["l3_supports"] = l3_supports

    # Check 2: ATR multiple (<=2x green / <=4x yellow / >4x red)
    tp_abs = abs(tp_pct)
    if atr_pct and atr_pct > 0:
        atr_multiple = tp_abs / atr_pct
        checks["atr_ok"] = atr_multiple <= 2.0
        checks["atr_possible"] = atr_multiple <= 4.0
        checks["atr_multiple"] = round(atr_multiple, 1)
    else:
        checks["atr_ok"] = None
        checks["atr_possible"] = None
        checks["atr_multiple"] = None

    # Check 3: TP sits within nearest cluster distance
    current_price = l3_data.get("price")
    if liq_data and current_price and current_price > 0:
        if tp_is_long:
            cluster = liq_data.get("cluster_above")
        else:
            cluster = liq_data.get("cluster_below")
        if cluster:
            cluster_pct = abs(cluster - current_price) / current_price * 100
            checks["within_cluster"] = tp_abs <= cluster_pct
            checks["cluster_pct"]   = round(cluster_pct, 2)
        else:
            checks["within_cluster"] = None
            checks["cluster_pct"]    = None
    else:
        checks["within_cluster"] = None
        checks["cluster_pct"]    = None

    # Rating (3 green = achievable, etc.)
    greens = sum(1 for k in ("l3_supports", "atr_ok", "within_cluster")
                 if checks.get(k) is True)
    if greens == 3:
        rating = "achievable"
    elif greens == 2:
        rating = "possible but not ideal"
    elif greens == 1:
        rating = "a stretch"
    else:
        rating = "unlikely"

    return {"checks": checks, "greens": greens, "rating": rating}


def _format_telegram_message(symbol: str, tier: str, direction: str,
                               detail: dict, tp_state: Optional[dict],
                               l3_data: Optional[dict],
                               liq_data: Optional[dict],
                               include_tp: bool) -> str:
    coin = symbol.replace("USDT", "")
    tier_emoji = "🔴" if tier == "STRONG" else "🟡"
    dir_emoji  = "📈" if direction == "LONG" else "📉"

    lines = [
        f"{tier_emoji} *{coin} — {tier} {direction} SIGNAL*",
        "",
        "*Criteria confirmed:*",
    ]

    labels = {
        "master_summary":          "Master Summary",
        "l2_crowding":             "L2 Crowd Positioning",
        "position_ratio_divergence": "Position Ratio Divergence",
        "oi_trend":                "OI Trend",
        "market_mechanics":        "Market Mechanics",
        "liquidation_proximity":   "Liquidation Proximity",
    }
    for key, label in labels.items():
        icon = "✅" if detail.get(key) else "❌"
        lines.append(f"  {icon} {label}")

    lines.append("")

    # TP achievability (Part 5)
    tp = (tp_state or {}).get(symbol)
    if include_tp and tp and tp.get("tp_pct") is not None:
        tp_pct = tp["tp_pct"]
        if l3_data and not l3_data.get("error"):
            ach = _tp_achievability_check(symbol, tp_pct, l3_data, liq_data)
            lines += [
                f"*TP Achievability* (saved target: {tp_pct:+.1f}%)",
                f"  L3 supports direction: {'✅' if ach['checks']['l3_supports'] else '❌'}",
            ]
            atr_m = ach["checks"].get("atr_multiple")
            atr_ok = ach["checks"].get("atr_ok")
            atr_pos = ach["checks"].get("atr_possible")
            if atr_m is not None:
                atr_icon = "✅" if atr_ok else ("⚠️" if atr_pos else "❌")
                lines.append(f"  ATR multiple: {atr_m}× {atr_icon}")
            clust = ach["checks"].get("within_cluster")
            if clust is not None:
                lines.append(f"  Within cluster: {'✅' if clust else '❌'}")
            lines.append(f"  *Rating: {ach['rating'].upper()}*")
            if ach["rating"] in ("a stretch", "unlikely"):
                cpct = ach["checks"].get("cluster_pct")
                if cpct:
                    lines.append(f"  Cluster-based realistic target: {cpct:.1f}%")
        lines.append("")

    lines.append(f"_{dir_emoji} Open dashboard to review full breakdown_")
    return "\n".join(lines)


# ── Signal evaluation + notification (piggybacked on layer2 recording job) ───


def _evaluate_and_notify(symbol: str, snapshot: dict,
                          l2_data: dict, mm_data: Optional[dict]) -> None:
    """Evaluate tier for one symbol, persist state, and send Telegram if needed."""
    config = load_signal_config()

    liq_data = _db.liq_clusters_get(symbol)
    current_price: Optional[float] = None
    try:
        l3 = _layer3_cache.get(symbol, {}).get("data") or {}
        current_price = l3.get("price")
    except Exception:
        pass

    transition = evaluator.evaluate_and_persist(
        symbol, snapshot, l2_data, mm_data,
        liq_data, current_price, config)

    result    = transition["result"]
    prev_tier = transition["prev_tier"]
    prev_notified_tier = transition["prev_notified_tier"]
    new_tier  = result["tier"]

    # Notification logic
    should_notify = (
        new_tier == "STRONG" or
        (new_tier == "DEVELOPING" and prev_notified_tier != "DEVELOPING")
    )

    if not should_notify:
        return

    if not config.get("telegram_enabled", True):
        evaluator.mark_notified(symbol, new_tier)
        return

    include_tp = config.get("tp_achievability_in_msg", True)
    tp_state   = _load_tp_state()
    l3_data    = (_layer3_cache.get(symbol) or {}).get("data")

    text = _format_telegram_message(
        symbol, new_tier, result["direction"],
        result["criteria_detail"], tp_state, l3_data, liq_data, include_tp)

    _telegram_send(text)
    evaluator.mark_notified(symbol, new_tier)


def _record_layer1_job():
    try:
        data = _get_layer1_data()
        if data and data.get("verdict"):
            recorder.record_layer1(data)
    except Exception as exc:
        print(f"⚠️  Signal history: layer1 recording failed: {exc}")


def _record_layer2_job():
    for symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            data = _get_layer2_data(symbol)
            if data and data.get("verdict"):
                snapshot_data = _signal_snapshot(symbol)
                master = snapshot_data["master"]
                try:
                    mechanics = _get_market_mechanics_data(symbol)
                except Exception:
                    mechanics = None
                recorder.record_layer2(symbol, data, master, mechanics)
                try:
                    _evaluate_and_notify(symbol, snapshot_data, data, mechanics)
                except Exception as exc:
                    print(f"⚠️  Signal evaluator: failed for {symbol}: {exc}")
        except Exception as exc:
            print(f"⚠️  Signal history: layer2 recording failed for {symbol}: {exc}")


def _record_layer3_job():
    for symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            data = _get_layer3_data(symbol)
            if data and not data.get("error"):
                recorder.record_layer3(symbol, data)
        except Exception as exc:
            print(f"⚠️  Signal history: layer3 recording failed for {symbol}: {exc}")


@app.route("/api/signal_history/<symbol>")
def api_signal_history(symbol):
    """GET /api/signal_history/<symbol>?days=7  (days capped at 21)

    Returns the last N days of Layer 1/2/3 snapshots for the given symbol.
    Layer 1 is global but included in the response for context."""
    symbol = symbol.upper()
    days = int(request.args.get("days", 7))
    days = max(1, min(days, 21))
    return jsonify(recorder.get_history(symbol, days))


@app.route("/api/signal_state")
def api_signal_state():
    """GET /api/signal_state — current tier state for all tracked coins."""
    return jsonify(evaluator.get_all_states())


@app.route("/api/signal_state/evaluate", methods=["POST"])
def api_signal_state_evaluate():
    """POST /api/signal_state/evaluate — trigger an immediate evaluation for
    all symbols (useful for testing; background job runs automatically)."""
    results = {}
    for symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            data     = _get_layer2_data(symbol)
            snapshot = _signal_snapshot(symbol)
            try:
                mechanics = _get_market_mechanics_data(symbol)
            except Exception:
                mechanics = None
            l3_raw = (_layer3_cache.get(symbol) or {}).get("data")
            current_price = (l3_raw or {}).get("price")
            config   = load_signal_config()
            out = evaluator.evaluate_and_persist(
                symbol, snapshot, data, mechanics, _db.liq_clusters_get(symbol), current_price, config)
            results[symbol] = out["result"]
        except Exception as exc:
            results[symbol] = {"error": str(exc)}
    return jsonify(results)


@app.route("/api/signal_config", methods=["GET"])
def api_signal_config_get():
    """GET /api/signal_config — current signal system configuration."""
    return jsonify(load_signal_config())


@app.route("/api/signal_config", methods=["POST"])
def api_signal_config_save():
    """POST /api/signal_config — update one or more config fields."""
    payload = request.json or {}
    cfg = load_signal_config()
    allowed = {"liq_proximity_pct", "oi_consecutive_cycles",
               "telegram_enabled", "tp_achievability_in_msg"}
    for k, v in payload.items():
        if k in allowed:
            cfg[k] = v
    save_signal_config(cfg)
    return jsonify({"ok": True, "config": cfg})



# ── Price alert prices ───────────────────────────────────────────────────────
# Price alerts are checked every 60 s from one batched ticker call per market.
# (The Resistance / Support Level Alerts that also used this tick were removed
# on 2026-12-19: alerts are now set by hand from the Movers chart.)
LEVEL_CHECK_INTERVAL_SECONDS = 60


def _ticker_price(symbol: str) -> Optional[float]:
    """Single-symbol spot price. Per-coin fallback when the batch call fails.

    Both alert features read prices ONLY from this endpoint. They deliberately
    do not consult the Layer 3 cache: that holds `round(close, 2)` of the
    current 4h kline, up to _LAYER3_TTL (120s) old, and only for the five
    dashboard coins — so mixing the two made a price/last_price comparison
    meaningless, which is what mislabelled alerts.
    """
    import requests
    resp = requests.get(
        f"{_BINANCE_SPOT}/api/v3/ticker/price",
        params={"symbol": symbol.upper()}, timeout=8,
    )
    resp.raise_for_status()
    price = resp.json().get("price")
    return float(price) if price is not None else None


def _ticker_prices(symbols: list) -> dict:
    """Spot price for many symbols in ONE request.

    /api/v3/ticker/price accepts a JSON array in `symbols`, so the union of
    level-alert and price-alert coins costs one call per cycle rather than one
    per coin. On any failure each symbol is fetched individually so one bad
    symbol cannot blind the rest.
    """
    symbols = [s.upper() for s in symbols]
    if not symbols:
        return {}

    import requests
    try:
        resp = requests.get(
            f"{_BINANCE_SPOT}/api/v3/ticker/price",
            params={"symbols": json.dumps(symbols, separators=(",", ":"))},
            timeout=10,
        )
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list):
            raise ValueError("unexpected batch ticker response")
        return {r["symbol"]: float(r["price"]) for r in rows if r.get("price") is not None}
    except Exception as exc:
        print(f"⚠️  Alerts: batch price fetch failed ({exc}) — falling back per coin")

    out: dict = {}
    for sym in symbols:
        try:
            price = _ticker_price(sym)
            if price:
                out[sym] = price
        except Exception as exc:
            print(f"⚠️  Alerts: price fetch failed for {sym}: {exc}")
    return out


def _futures_prices(symbols: list) -> dict:
    """USD-M futures last prices for many symbols in one request
    (/fapi/v1/ticker/price without a symbol returns every pair, weight 2)."""
    want = {s.upper() for s in symbols}
    if not want:
        return {}
    import requests
    resp = requests.get(f"{_BINANCE_FAPI}/fapi/v1/ticker/price", timeout=10)
    resp.raise_for_status()
    return {r["symbol"]: float(r["price"]) for r in resp.json()
            if r.get("symbol") in want and r.get("price") is not None}


def _recent_window(symbol: str) -> Optional[tuple]:
    """(low, high) covering the last couple of 1m candles.

    Used only for cross detection, and only when a pending level is about to be
    confirmed, so a quiet watch list costs no kline requests. Two candles are
    fetched so the window spans the whole gap since the previous check even when
    a tick lands just after a minute boundary.
    """
    import requests
    symbol = symbol.upper()
    url = f"{_BINANCE_SPOT}/api/v3/klines"
    if symbol.startswith("F:"):                       # futures key (price_alerts.price_key)
        symbol, url = symbol[2:], f"{_BINANCE_FAPI}/fapi/v1/klines"
    resp = requests.get(url, params={"symbol": symbol, "interval": "1m", "limit": 2}, timeout=8)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list) or not rows:
        return None
    highs = [float(r[2]) for r in rows]
    lows  = [float(r[3]) for r in rows]
    return (min(lows), max(highs))


@app.route("/api/telegram/test", methods=["POST"])
def api_telegram_test():
    """POST /api/telegram/test — verify bot token / chat id setup."""
    if not telegram_configured():
        return jsonify({
            "ok": False,
            "error": "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set in .env",
        }), 400
    if not send_telegram_message("✅ Infinity test message — price alerts are wired up correctly."):
        return jsonify({
            "ok": False,
            "error": "Telegram rejected the message — check the token and chat id",
        }), 502
    return jsonify({"ok": True, "message": "Test message sent"})


def _make_window_cache():
    """Per-tick memo for _recent_window().

    Both alert features may want the 1m candle window for the same symbol in
    one tick; this fetches each symbol at most once and swallows per-symbol
    failures so a missing window degrades to "no wick data" rather than an
    exception.
    """
    cache: dict = {}

    def get(symbol):
        key = (symbol or "").upper()
        if key not in cache:
            try:
                cache[key] = _recent_window(key)
            except Exception as exc:
                print(f"⚠️  Alerts: 1m range fetch failed for {key}: {exc}")
                cache[key] = None
        return cache[key]

    return get


def _alert_prices(keys: list) -> dict:
    """{price_key: price} for (coin, market) pairs: one batched call per market."""
    spot = sorted({price_alerts.symbol_for(c) for c, m in keys if m != "futures"})
    fut  = sorted({price_alerts.symbol_for(c) for c, m in keys if m == "futures"})
    prices = _ticker_prices(spot) if spot else {}
    if fut:
        try:
            prices.update({"F:" + k: v for k, v in _futures_prices(fut).items()})
        except Exception as exc:
            print(f"⚠️  Alerts: futures price fetch failed: {exc}")
    return prices


def _check_levels_job():
    """Every LEVEL_CHECK_INTERVAL_SECONDS: check the active price alerts.
    One batched ticker call per market; 1m windows (wick detection) only for
    coins with an active alert. Each alert is isolated inside the checker."""
    keys = _db.price_alerts_active_keys()
    if not keys:
        return
    try:
        prices = _alert_prices(keys)
        window_get = _make_window_cache()
        windows = {price_alerts.price_key(c, m): window_get(price_alerts.price_key(c, m))
                   for c, m in keys}
        price_alerts.check_price_alerts(prices, windows)
    except Exception as exc:
        print(f"⚠️  Price alerts: job failed: {exc}")


# ── Price Alerts ──────────────────────────────────────────────────────────────
# A standing request: "tell me when BTC gets within 1% of 76,000". Separate
# from the level watcher (no confirmation, no hysteresis, one-shot) and stored
# in SQLite rather than a JSON file. See core/price_alerts.py.


def _verify_symbol(coin: str, market: str = "spot") -> tuple:
    """Confirm COINUSDT trades on Binance spot (or USD-M futures), and return its live price.

    Returns (price, error, warning). `error` means reject the request;
    `warning` means the symbol could not be checked (the network, not the
    symbol) and the alert is created anyway rather than blocked by an outage.
    """
    import requests
    symbol = price_alerts.symbol_for(coin)
    url = (f"{_BINANCE_FAPI}/fapi/v1/ticker/price" if market == "futures"
           else f"{_BINANCE_SPOT}/api/v3/ticker/price")
    try:
        resp = requests.get(url, params={"symbol": symbol}, timeout=8)
    except Exception as exc:
        return None, None, f"could not verify {symbol} on Binance ({exc.__class__.__name__}) — alert created unverified"

    if resp.status_code == 400:
        # Binance answers an unknown symbol with 400 / code -1121.
        return None, f"{symbol} is not a Binance {market} symbol", None
    if not resp.ok:
        return None, None, f"could not verify {symbol} on Binance (HTTP {resp.status_code}) — alert created unverified"

    try:
        price = float(resp.json().get("price"))
    except (TypeError, ValueError):
        return None, None, f"could not read a price for {symbol} — alert created unverified"
    return price, None, None


@app.route("/api/price-alerts", methods=["GET"])
def api_price_alerts_list():
    """GET /api/price-alerts[?status=active|triggered|cancelled]"""
    status = (request.args.get("status") or "").strip().lower()
    if status and status not in price_alerts.STATUSES:
        return jsonify({"ok": False,
                        "error": f"status must be one of {', '.join(price_alerts.STATUSES)}"}), 400

    rows = _db.price_alerts_get_all(status or None)
    for row in rows:
        price  = row.get("last_price")
        target = row.get("target_price")
        row["gap_pct"] = (round(price_alerts.gap_pct(price, target), 2)
                          if price and target else None)
        row["side"] = (price_alerts.side_label(price, target)
                       if price and target else None)
    return jsonify({"alerts": rows, "default_alert_pct": price_alerts.DEFAULT_ALERT_PCT})


@app.route("/api/price-alerts", methods=["POST"])
def api_price_alerts_create():
    """POST /api/price-alerts — {coin, target_price, alert_pct?, note?,
    notify_on_touch?, expires_at?}"""
    payload = request.get_json(silent=True) or {}
    try:
        clean = price_alerts.validate(
            payload.get("coin"), payload.get("target_price"),
            payload.get("alert_pct"), payload.get("note"),
            payload.get("notify_on_touch"), payload.get("expires_at"))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    market = str(payload.get("market") or "spot").lower()
    if market not in price_alerts.MARKETS:
        return jsonify({"ok": False, "error": "market must be 'spot' or 'futures'"}), 400
    price, error, warning = _verify_symbol(clean["coin"], market)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    try:
        row = _db.price_alerts_insert(
            clean["coin"], clean["target_price"], clean["alert_pct"],
            clean.get("note"), clean.get("notify_on_touch", False),
            clean.get("expires_at"), market)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"could not save alert: {exc}"}), 500

    warnings = [warning] if warning else []
    if price:
        gap = price_alerts.gap_pct(price, clean["target_price"])
        _db.price_alerts_update(row["id"], last_price=price)
        row["last_price"] = price
        row["gap_pct"]    = round(gap, 2)
        if gap <= clean["alert_pct"]:
            warnings.append(
                f"price is already within {clean['alert_pct']:g}% of target "
                f"({gap:.2f}% away) — you will be notified on the next check")

    return jsonify({"ok": True, "alert": row, "warnings": warnings})


@app.route("/api/price-alerts/<int:alert_id>", methods=["PUT"])
def api_price_alerts_update(alert_id):
    """PUT /api/price-alerts/<id> — edit target_price, alert_pct, note,
    notify_on_touch. Editing the target or the band re-arms a triggered alert."""
    existing = _db.price_alerts_get(alert_id)
    if not existing:
        return jsonify({"ok": False, "error": f"alert {alert_id} not found"}), 404

    payload = request.get_json(silent=True) or {}
    target  = payload.get("target_price", existing["target_price"])
    pct     = payload.get("alert_pct",    existing["alert_pct"])
    try:
        clean = price_alerts.validate(
            existing["coin"], target, pct,
            payload.get("note"), payload.get("notify_on_touch"))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    fields = {"target_price": clean["target_price"], "alert_pct": clean["alert_pct"]}
    if "note" in payload:
        fields["note"] = clean.get("note")
    if "notify_on_touch" in payload:
        fields["notify_on_touch"] = clean.get("notify_on_touch", False)

    # Moving the target or the band makes the previous firing meaningless, so
    # the alert goes back on watch with its notification stages cleared.
    retargeted = (clean["target_price"] != existing["target_price"] or
                  clean["alert_pct"]    != existing["alert_pct"])
    if retargeted:
        fields.update(status=price_alerts.STATUS_ACTIVE, approach_notified_at=None,
                      touched_notified_at=None, triggered_at=None)

    row = _db.price_alerts_update(alert_id, **fields)
    return jsonify({"ok": True, "alert": row, "rearmed": retargeted})


@app.route("/api/price-alerts/<int:alert_id>", methods=["DELETE"])
def api_price_alerts_delete(alert_id):
    """DELETE /api/price-alerts/<id> — cancel and remove."""
    if not _db.price_alerts_delete(alert_id):
        return jsonify({"ok": False, "error": f"alert {alert_id} not found"}), 404
    return jsonify({"ok": True, "id": alert_id})


# ── Routes — Settings (API keys stored in .env) ───────────────────────────────

ENV_PATH = os.path.join(ROOT, ".env")


def _read_env_file() -> dict:
    """Parse .env into a key→value dict, preserving order."""
    pairs = {}
    if not os.path.exists(ENV_PATH):
        return pairs
    with open(ENV_PATH) as f:
        for line in f:
            line = line.rstrip("\n")
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                pairs[k.strip()] = v.strip()
    return pairs


def _write_env_file(pairs: dict):
    """Write a key→value dict back to .env, one KEY=VALUE per line."""
    lines = [f"{k}={v}" for k, v in pairs.items()]
    with open(ENV_PATH, "w") as f:
        f.write("\n".join(lines) + "\n")


@app.route("/api/settings", methods=["GET"])
def api_settings_get():
    key = os.getenv("ANTHROPIC_API_KEY", "")
    masked = (key[:6] + "•" * (len(key) - 10) + key[-4:]) if len(key) > 10 else ("•" * len(key) if key else "")
    return jsonify({
        "anthropic_key_set":    bool(key),
        "anthropic_key_masked": masked,
    })


@app.route("/api/settings", methods=["POST"])
def api_settings_save():
    data = request.json or {}
    new_key = data.get("anthropic_api_key", "").strip()

    if not new_key:
        return jsonify({"error": "API key cannot be empty"}), 400

    # Persist to .env
    pairs = _read_env_file()
    pairs["ANTHROPIC_API_KEY"] = new_key
    _write_env_file(pairs)

    # Apply to running process immediately (no restart needed)
    os.environ["ANTHROPIC_API_KEY"] = new_key

    masked = new_key[:6] + "•" * (len(new_key) - 10) + new_key[-4:] if len(new_key) > 10 else "•" * len(new_key)
    return jsonify({"ok": True, "anthropic_key_masked": masked})


# ── Route — Deploy webhook ────────────────────────────────────────────────────

@app.route("/deploy", methods=["POST"])
def webhook_deploy():
    expected = os.getenv("DEPLOY_TOKEN", "")
    token    = request.headers.get("X-Deploy-Token", "")
    if not expected or token != expected:
        return jsonify({"error": "Unauthorized"}), 401

    def run_deploy():
        subprocess.run(
            ["bash", "-c",
             "cd /root/infinity && git pull origin master "
             "&& source venv/bin/activate "
             "&& pip install -r requirements.txt "
             "&& systemctl restart infinity-web"],
        )

    threading.Thread(target=run_deploy, daemon=True).start()
    return jsonify({"ok": True, "message": "Deploy started"}), 200



# ── Routes — iPhone / iPad app install (core/ios_install.py) ──────────────────

def _ios_signer(salt: str = "ios-install"):
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.secret_key, salt=salt)


@app.route("/ios")
def ios_page():
    """Install page (behind the login)."""
    from urllib.parse import quote
    info = ios_install.current()
    if not info:
        return render_template("ios.html", app=None)
    manifest = f"https://{request.host}/ios/dl/{_ios_signer().dumps(info['build'])}/manifest.plist"
    uploaded = datetime.fromtimestamp(info["uploaded_at"], timezone.utc).strftime("%-d %b %H:%M")
    return render_template("ios.html", app=info, uploaded=uploaded,
                           link="itms-services://?action=download-manifest&url=" + quote(manifest, safe=""))


@app.route("/ios/dl/<token>/<name>")
def ios_download(token, name):
    from flask import Response, send_file
    from itsdangerous import BadSignature
    try:
        _ios_signer().loads(token, max_age=ios_install.LINK_MAX_AGE)
    except BadSignature:                       # wrong or expired
        return "Link expired", 404
    info = ios_install.current()
    if not info or name not in ("manifest.plist", "Infinity.ipa"):
        return "Not found", 404
    if name == "Infinity.ipa":
        return send_file(os.path.abspath(ios_install.ipa_path()), mimetype="application/octet-stream")
    return Response(ios_install.manifest(f"https://{request.host}/ios/dl/{token}/Infinity.ipa", info),
                    mimetype="text/xml")


@app.route("/ios/udid")
def ios_udid_page():
    """Behind the login: shows the ids of devices that reported themselves."""
    return render_template("ios_udid.html", devices=ios_install.devices())


@app.route("/ios/udid.mobileconfig")
def ios_udid_profile():
    from flask import Response
    url = f"https://{request.host}/ios/device/{_ios_signer('ios-udid').dumps('udid')}"
    return Response(ios_install.udid_profile(url), mimetype="application/x-apple-aspen-config",
                    headers={"Cache-Control": "no-store"})


@app.route("/ios/device/<token>", methods=["POST"])
def ios_device_reply(token):
    """iOS posts the device id here (without the login cookie), then opens the redirect in Safari."""
    from itsdangerous import BadSignature
    try:
        _ios_signer("ios-udid").loads(token, max_age=ios_install.LINK_MAX_AGE)
    except BadSignature:
        return "Link expired", 404
    if not request.content_length or request.content_length > ios_install.MAX_REPLY:
        return "Bad request", 400
    try:
        ios_install.add_device(ios_install.parse_device(request.get_data(cache=False)))
    except ValueError as exc:
        return str(exc), 400
    return redirect(f"https://{request.host}/ios/udid", code=301)


@app.route("/ios/upload", methods=["POST"])
def ios_upload():
    """The GitHub build posts the signed .ipa as the raw body, with X-Upload-Token."""
    expected = os.getenv("IOS_UPLOAD_TOKEN", "").strip()
    token = request.headers.get("X-Upload-Token", "")
    if len(expected) < 20 or not hmac.compare_digest(token.encode(), expected.encode()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    if not request.content_length or request.content_length > ios_install.MAX_BYTES:
        return jsonify({"ok": False, "error": "missing or too large"}), 413
    try:
        info = ios_install.save(request.get_data(cache=False))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **info})


# ── Price Action Model — Telegram signals ─────────────────────────────────────

_PAM_ALERT_MAX_AGE_H = 12   # a SIGNAL older than this (bar close → now) is never sent


def _pam_fmt_price(v: float) -> str:
    if v >= 1000:
        return f"${v:,.0f}"
    if v >= 1:
        return f"${v:,.2f}"
    return f"${v:.6g}"


def _format_pam_signal(symbol: str, s: dict) -> str:
    """Telegram text for one PAM SIGNAL (legacy Markdown: no underscores in text)."""
    coin  = symbol[:-4] if symbol.endswith("USDT") else symbol
    side  = s["side"]
    emoji = "🟢" if side == "LONG" else "🔴"
    close = datetime.fromisoformat(s["time"]) + timedelta(hours=4)
    sign  = "−" if side == "LONG" else "+"
    src   = {"nearest_level": "nearest level", "measured_move": "measured move"}.get(
        s.get("tp_source") or "", s.get("tp_source") or "")
    tick  = lambda ok: "✓" if ok else "✗"
    checks = " · ".join([
        f"{tick(s.get('in_zone'))} zone" + (" (fresh)" if s.get("fresh_zone") else ""),
        f"{tick(s.get('discount'))} " + ("discount" if side == "LONG" else "premium"),
        f"{tick(s.get('at_level'))} your S/R level",
        f"{tick(s.get('sweep'))} liquidity sweep",
    ])
    setup = {"sweep": "Liquidity sweep reversal", "pullback": "Pullback trigger"}.get(s.get("setup") or "pullback", "")
    limit = (s.get("order") == "limit")
    return "\n".join([
        f"{emoji} *PAM SIGNAL — {coin} {side}*  (Grade {s['grade']}, score {s['score']:.0f})",
        f"{setup} · 4H close {close.strftime('%Y-%m-%d %H:%M')} UTC",
        "",
        f"Entry: {_pam_fmt_price(s['entry'])}" + ("  (limit at the imbalance, valid 24h)" if limit else ""),
        f"Stop: {_pam_fmt_price(s['stop'])}  ({sign}{s['stop_pct']:.2f}%)",
        f"TP: {_pam_fmt_price(s['tp'])}" + (f"  ({src})" if src else ""),
        f"R: {s['R']:.1f}",
        "",
        f"Thesis checks: {checks}",
        "",
        "Before entering:",
        "• Playbook Step 4 — liquidation heatmap, long/short ratio, Layer 1",
        "• Playbook Step 7 — risk gate",
    ])


def _pam_signals_job() -> None:
    """Every 4H close + 2 min: send each new PAM SIGNAL for the five coins once.

    "New" = not yet in pam_signals (symbol + bar time + side) and its bar
    closed within _PAM_ALERT_MAX_AGE_H. A failed send is not recorded, so the
    next run retries it while it is still fresh. With Telegram alerts switched
    off the signal is recorded with sent=0. Each coin is isolated."""
    enabled = _db.signal_config_get_all().get("telegram_enabled", True)
    now = time.time()
    for symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            d = _get_pam_data(symbol)
            if d.get("status") != "ok":
                print(f"⚠️  PAM signals {symbol}: {d.get('message')}")
                continue
            for s in d["setups"]:
                if s.get("status") != "SIGNAL":
                    continue
                bar_close = datetime.fromisoformat(s["time"]).timestamp() + 4 * 3600
                if now - bar_close > _PAM_ALERT_MAX_AGE_H * 3600:
                    continue
                if _db.pam_signal_exists(symbol, s["time"], s["side"]):
                    continue
                if enabled and not send_telegram_message(_format_pam_signal(symbol, s)):
                    continue
                _db.pam_signal_insert({
                    "symbol": symbol, "bar_time": s["time"], "side": s["side"],
                    "grade": s["grade"], "score": s["score"], "entry": s["entry"],
                    "stop": s["stop"], "tp": s["tp"], "stop_pct": s["stop_pct"],
                    "r": s["R"], "tp_source": s.get("tp_source"),
                    "sent_at": int(time.time() * 1000), "sent": 1 if enabled else 0,
                    "setup": s.get("setup") or "pullback", "order_type": s.get("order") or "market",
                })
        except Exception as exc:
            print(f"⚠️  PAM signals {symbol}: {exc}")


# ── Break of structure (BOS) alerts ───────────────────────────────────────────
_BOS_MAX_AGE_H = 6          # an older break (candle close → now) is never sent
_BOS_BAR_H = {"4H": 4, "1D": 24}


def _bos_timeframes() -> set:
    """BOS_ALERT_TIMEFRAMES, default "4H,1D"; "off" (or empty) sends none."""
    raw = os.getenv("BOS_ALERT_TIMEFRAMES", "4H,1D").upper()
    return {t.strip() for t in raw.split(",")} & set(_BOS_BAR_H)


def _format_bos(symbol: str, ev: dict, close: Optional[float], daily: Optional[str]) -> str:
    """Plain-text Telegram message for one BOS. It reports structure, it is not an entry."""
    up, tf = ev["type"] == "BOS_UP", ev["tf"]
    coin = symbol[:-4] if symbol.endswith("USDT") else symbol
    closed = datetime.fromtimestamp(ev["t"] / 1000 + _BOS_BAR_H[tf] * 3600, timezone.utc)
    lines = [f"{'🟢' if up else '🔴'} {coin}: {'Daily' if tf == '1D' else '4H'} break of structure {'up' if up else 'down'}",
             f"Closed {'at ' + _pam_fmt_price(close) + ', ' if close else ''}{'above' if up else 'below'} "
             f"{_pam_fmt_price(ev['level'])} · {closed.strftime('%d %b %H:%M')} UTC"]
    if tf == "4H":
        trend = {"BULL": True, "BEAR": False}.get(daily or "")
        lines.append("Daily trend: not clear, so no setup is allowed yet" if trend is None else
                     f"Daily trend: {'up' if trend else 'down'} ({'same way' if trend == up else 'against this break'})")
    lines += ["", "Not an entry. Wait for the pullback and a confirmation."]
    return "\n".join(lines)


def _bos_job() -> None:
    """Every 4H close + 4 min: one message per new BOS on closed 4H / Daily candles, for the
    five dashboard coins and every coin with an active price alert. A failed send is retried
    by the next run while still fresh. With Telegram off the break is recorded, not sent."""
    tfs = _bos_timeframes()
    if not tfs:
        return
    enabled = _db.signal_config_get_all().get("telegram_enabled", True)
    try:
        extra = {c + "USDT" for c, _ in _db.price_alerts_active_keys()}
    except Exception:
        extra = set()
    now = time.time()
    for symbol in list(_SIGNAL_HISTORY_SYMBOLS) + sorted(extra - set(_SIGNAL_HISTORY_SYMBOLS)):
        try:
            d = _pam_chart(symbol)
            if d.get("status") != "ok":
                continue                       # new listing, futures-only coin or a failed fetch
            c = d["chart"]
            closes = {k[0]: k[4] for k in c["candles"]}
            for ev in c["events"]:
                if ev["type"] not in ("BOS_UP", "BOS_DN") or ev["tf"] not in tfs:
                    continue
                if now - (ev["t"] / 1000 + _BOS_BAR_H[ev["tf"]] * 3600) > _BOS_MAX_AGE_H * 3600:
                    continue
                if _db.bos_alert_exists(symbol, ev["tf"], ev["t"], ev["type"]):
                    continue
                close = closes.get(ev["t"] + (_BOS_BAR_H[ev["tf"]] - 4) * 3_600_000)     # last 4H candle of the bar
                if enabled and not send_telegram_message(_format_bos(symbol, ev, close, c.get("daily_state")),
                                                         parse_mode=None):
                    continue
                _db.bos_alert_insert(symbol, ev["tf"], ev["t"], ev["type"], int(now * 1000))
        except Exception as exc:
            print(f"⚠️  BOS alerts {symbol}: {exc}")


_LTF_ALERT_MAX_AGE_H = 2    # a 15m confirmation older than this is never sent


def _format_pam_ltf(symbol: str, side: str, x: dict) -> str:
    """Telegram text for one 15m confirmation (legacy Markdown: no underscores in text)."""
    coin  = symbol[:-4] if symbol.endswith("USDT") else symbol
    emoji = "🟢" if side == "LONG" else "🔴"
    sign  = "−" if side == "LONG" else "+"
    shift = datetime.fromisoformat(x["shift_time"]) + timedelta(minutes=15)
    entry = _pam_fmt_price(x["entry"]) + ("  (limit at the new 15m zone)" if x.get("order") == "limit"
                                          else "  (market)")
    lines = [
        f"{emoji} *PAM 15m CONFIRMATION — {coin} {side}*",
        f"4H area tapped, 15m broke structure · {shift.strftime('%Y-%m-%d %H:%M')} UTC",
        "",
        f"Entry: {entry}",
        f"Stop: {_pam_fmt_price(x['stop'])}  ({sign}{x['stop_pct']:.2f}%)"
        + ("  widened to the 2% minimum" if x.get("stop_widened") else ""),
        f"TP: {_pam_fmt_price(x['tp'])}" + (f"  ({x['tp_source']})" if x.get("tp_source") else ""),
        f"R: {x['R']:.1f}",
        "",
        "Before entering:",
        "• Playbook Step 4 — liquidation heatmap, long/short ratio, Layer 1",
        "• Playbook Step 7 — risk gate",
    ]
    return "\n".join(lines).replace("_", " ")


def _pam_ltf_job() -> None:
    """Every 15m close + 1 min: for the five coins, send each new 15m CONFIRMED entry once.
    Key = symbol + shift candle time + side in pam_signals (setup 'ltf'). Same retry and
    Telegram-off rules as the 4H job. Each coin is isolated."""
    enabled = _db.signal_config_get_all().get("telegram_enabled", True)
    now = time.time()
    for symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            d = _pam_ltf(symbol)
            if d.get("status") != "ok":
                continue
            for key, side in (("bull", "LONG"), ("bear", "SHORT")):
                x = (d.get("ltf") or {}).get(key)
                if not x or x.get("status") != "CONFIRMED":
                    continue
                if now - datetime.fromisoformat(x["shift_time"]).timestamp() > _LTF_ALERT_MAX_AGE_H * 3600:
                    continue
                if _db.pam_signal_exists(symbol, x["shift_time"], side):
                    continue
                if enabled and not send_telegram_message(_format_pam_ltf(symbol, side, x)):
                    continue
                _db.pam_signal_insert({
                    "symbol": symbol, "bar_time": x["shift_time"], "side": side,
                    "grade": "-", "score": None, "entry": x["entry"], "stop": x["stop"],
                    "tp": x["tp"], "stop_pct": x["stop_pct"], "r": x["R"],
                    "tp_source": x.get("tp_source"), "sent_at": int(time.time() * 1000),
                    "sent": 1 if enabled else 0, "setup": "ltf", "order_type": x.get("order") or "market",
                })
        except Exception as exc:
            print(f"⚠️  PAM 15m {symbol}: {exc}")


@app.route("/api/pam/signals")
def api_pam_signals():
    """GET /api/pam/signals[?symbol=BTCUSDT] — PAM SIGNALs handled by the Telegram job."""
    sym = request.args.get("symbol")
    sym = _pam_symbol(sym) if sym else None
    return jsonify(_db.pam_signals_recent(sym, limit=50))


# ── Mover Events jobs ─────────────────────────────────────────────────────────

def _mover_detect_job():
    """Every 15 min: record new ≥ MOVER_THRESHOLD_PCT 24h movers on both
    markets. Reuses the 60 s movers ticker cache, so it costs no extra
    80-weight call when the Movers tab is open. Each market is isolated."""
    now_ms = int(time.time() * 1000)
    for market in ("spot", "futures"):
        try:
            tickers, _ = _movers_fetch_tickers(market)
            mover_events.record_live_events(market, tickers, now_ms)
        except Exception as exc:
            print(f"⚠️  Mover events: {market} detection failed: {exc}")


def _mover_outcomes_job():
    """Every 30 min: fill due 1h/4h/24h/3d/7d outcomes (≤ 100 per run)."""
    try:
        s = mover_events.fill_outcomes(int(time.time() * 1000))
        if s["filled"] or s["errors"]:
            print(f"📊 Mover outcomes: {s}")
    except Exception as exc:
        print(f"⚠️  Mover outcomes: job failed: {exc}")


# ── Paper trading ─────────────────────────────────────────────────────────────
# Practice trades on live prices (no exchange, no keys). core/paper.py holds the
# rules (sizing, fills, exits, stats); this section stores trades, takes the
# system's snapshot at placement, adds the Risk Management warnings and replays
# closed 1-minute candles every minute.

from core import paper as _paper

_PAPER_TICKER = {"spot":    f"{_BINANCE_SPOT}/api/v3/ticker/price",
                 "futures": f"{_BINANCE_FAPI}/fapi/v1/ticker/price"}
_PAPER_KLINES = {"spot":    f"{_BINANCE_SPOT}/api/v3/klines",
                 "futures": f"{_BINANCE_FAPI}/fapi/v1/klines"}
_PAPER_MAX_PAGES = 60                   # 60 × 1,000 1m candles ≈ 41 days of downtime
_PAPER_MAJORS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
_PAPER_PRICE_TTL = 5                    # s; the preview is called while the ticket is edited
_paper_price_cache: dict = {}           # (market, symbol) -> (price, ts)
_paper_lock = threading.Lock()          # the job and the routes both rewrite trades


class _PaperError(Exception):
    """A request the paper routes refuse: HTTP `status` with `message`."""
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _paper_now_ms() -> int:
    return int(time.time() * 1000)


def _paper_price(symbol: str, market: str, max_age: float = 0) -> float:
    """Current ticker price of `symbol` on `market`. Raises _PaperError (502) on failure."""
    import requests
    key, now = (market, symbol), time.time()
    hit = _paper_price_cache.get(key)
    if max_age and hit and now - hit[1] < max_age:
        return hit[0]
    try:
        resp = requests.get(_PAPER_TICKER[market], params={"symbol": symbol}, timeout=8)
        resp.raise_for_status()
        price = float(resp.json()["price"])
        if not math.isfinite(price) or price <= 0:
            raise ValueError("bad price")
    except Exception as exc:
        raise _PaperError(f"no {market} price for {symbol}: {exc}", 502)
    _paper_price_cache[key] = (price, now)
    return price


def _paper_klines(symbol: str, market: str, start_ms: int, now_ms: int) -> list:
    """Closed 1m candles [[t, o, h, l, c], ...] from start_ms, oldest first. Pages
    through gaps longer than 1,000 minutes (the server was down)."""
    import requests
    out, start = [], start_ms
    for _ in range(_PAPER_MAX_PAGES):
        resp = requests.get(_PAPER_KLINES[market], timeout=10,
                            params={"symbol": symbol, "interval": "1m", "startTime": start, "limit": 1000})
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list):
            raise ValueError("unexpected kline response")
        closed = [[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])]
                  for k in rows if int(k[0]) + 60_000 <= now_ms]
        out += closed
        if len(rows) < 1000 or len(closed) < len(rows):
            break
        start = int(rows[-1][0]) + 1
    return out


def _paper_side(v) -> Optional[str]:
    v = str(v or "").strip().upper()
    return {"LONG": "LONG", "BUY": "LONG", "SHORT": "SHORT", "SELL": "SHORT"}.get(v)


def _paper_num(body: dict, key: str, required: bool = True) -> Optional[float]:
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise _PaperError(f"{key} is required")
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise _PaperError(f"{key} must be a number")
    if not math.isfinite(f) or f <= 0:
        raise _PaperError(f"{key} must be a positive number")
    return f


def _paper_check_vs_price(side: str, stop: float, tp: float, price: float) -> None:
    """Stop and target must sit on the correct side of the current price."""
    if side == "LONG":
        if stop >= price:
            raise _PaperError(f"stop must be below the current price ({_pam_fmt_price(price)}) for a buy")
        if tp <= price:
            raise _PaperError(f"target must be above the current price ({_pam_fmt_price(price)}) for a buy")
    else:
        if stop <= price:
            raise _PaperError(f"stop must be above the current price ({_pam_fmt_price(price)}) for a sell")
        if tp >= price:
            raise _PaperError(f"target must be below the current price ({_pam_fmt_price(price)}) for a sell")


def _paper_parse_order(body: dict) -> dict:
    """Validated order fields (raises _PaperError 400)."""
    sym = _pam_symbol(str(body.get("symbol") or ""))
    if sym is None:
        raise _PaperError("invalid symbol")
    market = str(body.get("market") or "spot").strip().lower()
    if market not in _PAPER_TICKER:
        raise _PaperError("market must be spot or futures")
    side = _paper_side(body.get("side"))
    if side is None:
        raise _PaperError("side must be LONG or SHORT (or buy / sell)")
    otype = str(body.get("order_type") or "market").strip().lower()
    if otype not in ("market", "limit"):
        raise _PaperError("order_type must be market or limit")
    risk = _paper_num(body, "risk_usd")
    if risk > 1000:
        raise _PaperError("risk_usd must be at most 1000")
    note = body.get("note")
    note = str(note).strip()[:500] if note not in (None, "") else None
    return dict(symbol=sym, market=market, side=side, order_type=otype,
                entry=_paper_num(body, "entry", required=(otype == "limit")),
                stop=_paper_num(body, "stop"), tp=_paper_num(body, "tp"), risk_usd=risk, note=note)


def _paper_open_risk(t: dict) -> float:
    """$ lost if this open / pending trade hits its stop now (0 once the stop locks in profit)."""
    ref = t["entry"] if t["status"] == "open" else t.get("limit_price")
    if not ref:
        return 0.0
    s = 1 if t["side"] == "LONG" else -1
    return max(0.0, t["position_usd"] * s * (ref - t["stop"]) / ref)


def _paper_gate_warnings(symbol: str, new_risk: float, run_id: int, now_ms: int,
                         chosen_risk: Optional[float] = None) -> list:
    """Risk Management checks (warnings only: it's practice). Exposure counts every
    open or pending paper trade; the circuit breakers use this run's closed results."""
    w = []
    active = _db.paper_trades_query(statuses=["open", "pending"])
    if len(active) + 1 > 2:
        w.append(f"{len(active) + 1} open positions or orders (max 2)")
    risk = sum(_paper_open_risk(t) for t in active) + new_risk
    if risk > 40 + 1e-6:
        w.append(f"open risk ${risk:.2f} (max $40)")
    majors = {t["symbol"] for t in active if t["symbol"] in _PAPER_MAJORS}
    if symbol in _PAPER_MAJORS and (majors - {symbol} or any(t["symbol"] == symbol for t in active)):
        names = sorted({m[:-4] for m in majors | {symbol}})
        w.append(f"more than one of BTC / ETH / SOL open ({', '.join(names)})" if len(names) > 1
                 else f"a second {symbol[:-4]} position")
    closed = sorted((t for t in _db.paper_trades_query(statuses=["closed"], run_id=run_id)
                     if t.get("closed_ms")), key=lambda t: t["closed_ms"])
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    day0 = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    week0 = day0 - now.weekday() * 86_400_000                      # Monday 00:00 UTC
    day_pnl = sum(t["pnl_usd"] or 0 for t in closed if t["closed_ms"] >= day0)
    week_pnl = sum(t["pnl_usd"] or 0 for t in closed if t["closed_ms"] >= week0)
    if day_pnl <= -40:
        w.append(f"daily circuit breaker: ${day_pnl:.2f} today (limit −$40)")
    if week_pnl <= -100:
        w.append(f"weekly circuit breaker: ${week_pnl:.2f} this week (limit −$100)")
    if len(closed) >= 3 and all((t["pnl_usd"] or 0) <= 0 for t in closed[-3:]):
        w.append("circuit breaker: 3 losses in a row")
    zec = chosen_risk if chosen_risk is not None else new_risk
    if symbol == "ZECUSDT" and zec > 10 + 1e-6:
        w.append(f"ZEC risk ${zec:.2f} (max $10)")
    return w


def _paper_sr_near(sr: list, price: float, above: bool) -> Optional[dict]:
    pick = [l for l in sr or [] if l.get("strong") and ((l["price"] > price) if above else (l["price"] < price))]
    if not pick:
        return None
    l = min(pick, key=lambda l: abs(l["price"] - price))
    return {"price": l["price"], "score": l.get("score"), "role": l.get("role"),
            "distance_pct": (l["price"] - price) / price * 100}


def _paper_snapshot(symbol: str, market: str, side: str, price: float) -> dict:
    """The system's view at placement, from existing caches only: PAM (its cache
    fetches 4H candles at most once per 4H close) and, for the dashboard coins,
    the cached Layer 1/2/3 verdicts and the stored tier."""
    snap = {"price": price, "scenario_status": None}
    key = "bull" if side == "LONG" else "bear"
    try:
        d = _pam_chart(symbol, market)
        if d.get("status") == "ok":
            c = d["chart"]
            s = c["scenarios"][key]
            snap.update(scenario_status=s["status"], daily_state=c.get("daily_state"),
                        h4_state=c.get("h4_state"), lead=c["scenarios"].get("lead"),
                        scenario={k: s.get(k) for k in ("status", "viable", "reason", "R", "area")},
                        sr_above=_paper_sr_near(c.get("sr_levels"), price, True),
                        sr_below=_paper_sr_near(c.get("sr_levels"), price, False))
        else:
            snap["pam"] = d.get("status")
            snap["pam_message"] = d.get("message")
    except Exception as exc:
        snap["pam"], snap["pam_message"] = "error", str(exc)
    if symbol in _SIGNAL_HISTORY_SYMBOLS:
        try:
            snap["layers"] = _signal_snapshot(symbol)
            st = _db.signal_state_get(symbol)
            snap["tier"] = st.get("tier")
            snap["tier_direction"] = st.get("direction")
        except Exception as exc:
            snap["layers_error"] = str(exc)
    return snap


def _paper_fmt_r(r) -> str:
    return "—" if r is None else f"{r:+.1f}R"


def _paper_notify(trade: dict, event: dict) -> None:
    """One plain-text Telegram message per fill and per close (if paper_config.telegram)."""
    try:
        if not _db.paper_config_get().get("telegram"):
            return
        coin, side = trade["symbol"][:-4], trade["side"]
        if event["type"] == "fill":
            text = (f"🧪 PAPER {coin} {side} filled at {_pam_fmt_price(event['price'])}"
                    f" (stop {_pam_fmt_price(trade['stop'])}, target {_pam_fmt_price(trade['tp'])})")
        elif event["type"] == "close":
            why = {"tp": "TP", "sl": "stop", "manual": "manual close"}.get(event.get("reason"), event.get("reason"))
            pnl = trade.get("pnl_usd") or 0
            text = (f"🧪 PAPER {coin} {side} closed at {why}: {_paper_fmt_r(trade.get('r_multiple'))}"
                    f" ({'+' if pnl >= 0 else '−'}${abs(pnl):,.2f})")
        else:
            return
        send_telegram_message(text, parse_mode=None)
    except Exception as exc:
        print(f"⚠️  Paper: Telegram failed: {exc}")


def _paper_record(trade: dict, events: list) -> None:
    """Save a trade the engine changed, its events, and send the notifications."""
    _db.paper_trade_save(trade)
    for ev in events:
        data = {k: v for k, v in ev.items() if k not in ("type", "t")}
        if ev["type"] == "close":
            data.update(r=trade.get("r_multiple"), pnl_usd=trade.get("pnl_usd"),
                        ambiguous=trade.get("ambiguous"))
        _db.paper_event_insert(trade["id"], ev.get("t", _paper_now_ms()), ev["type"], data)
        _paper_notify(trade, ev)


def _paper_sync(symbol: str, market: str, now_ms: Optional[int] = None) -> int:
    """Replay closed 1m candles for every pending / open trade of one coin.
    Returns the number of events. Raises on a fetch failure."""
    now_ms = now_ms or _paper_now_ms()
    active = [t for t in _db.paper_trades_query(statuses=["pending", "open"], symbol=symbol)
              if t["market"] == market]
    if not active:
        return 0
    candles = _paper_klines(symbol, market, min(t["last_ms"] for t in active) + 1, now_ms)
    if not candles:
        return 0
    n = 0
    with _paper_lock:
        for t in active:
            t = _db.paper_trade_get(t["id"])            # fresh copy: a route may have changed it
            if not t or t["status"] not in ("pending", "open"):
                continue
            before = t["last_ms"]
            events = _paper.step(t, candles, now_ms)
            if events or t["last_ms"] != before:
                _paper_record(t, events)
            n += len(events)
    return n


def _paper_job() -> None:
    """Every minute at :05 s: replay new closed 1m candles for every pending and
    open trade, grouped by (market, symbol). One coin failing never stops the rest."""
    try:
        active = _db.paper_trades_query(statuses=["pending", "open"])
    except Exception as exc:
        print(f"⚠️  Paper: job could not read trades: {exc}")
        return
    for market, symbol in sorted({(t["market"], t["symbol"]) for t in active}):
        try:
            _paper_sync(symbol, market)
        except Exception as exc:
            print(f"⚠️  Paper: {market} {symbol} update failed: {exc}")


def _paper_live(t: dict, price: Optional[float]) -> dict:
    """Live R and $ of an open trade at `price` (after both fees), plus distances."""
    if price is None or t["status"] != "open" or not t.get("risk_per_unit"):
        return {"price": price, "r": None, "pnl_usd": None}
    s = 1 if t["side"] == "LONG" else -1
    qty = t["position_usd"] / t["entry"]
    fee = _paper.PaperRules().fee_rate
    pnl = qty * s * (price - t["entry"]) - (t["position_usd"] + qty * price) * fee
    return {"price": price, "r": s * (price - t["entry"]) / t["risk_per_unit"], "pnl_usd": pnl,
            "to_stop_pct": (t["stop"] - price) / price * 100, "to_tp_pct": (t["tp"] - price) / price * 100}


def _paper_prices(trades: list) -> dict:
    """{(market, symbol): price or None} — one batched spot call, per-coin futures calls."""
    keys = {(t["market"], t["symbol"]) for t in trades}
    out = {}
    spot = sorted(s for m, s in keys if m == "spot")
    if spot:
        got = _ticker_prices(spot)
        out.update({("spot", s): got.get(s) for s in spot})
    for m, s in keys:
        if m == "futures":
            try:
                out[(m, s)] = _paper_price(s, m, max_age=_PAPER_PRICE_TTL)
            except _PaperError:
                out[(m, s)] = None
    return out


def _paper_run_arg(cfg: dict):
    """?run= → an int, 'all' (None), or the current run when absent."""
    v = (request.args.get("run") or "").strip().lower()
    if v == "all":
        return None
    if not v:
        return int(cfg["run_id"])
    try:
        return int(v)
    except ValueError:
        raise _PaperError("run must be a number or all")


def _paper_route(fn):
    """Turn _PaperError into its HTTP status, anything else into a 500 payload."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except _PaperError as exc:
            return jsonify({"ok": False, "error": str(exc)}), exc.status
        except Exception as exc:
            print(f"⚠️  Paper: {fn.__name__} failed: {exc}")
            return jsonify({"ok": False, "error": str(exc)}), 500
    return wrapper


def _paper_prepare(body: dict, now_ms: int, max_age: float = 0) -> tuple:
    """(order, current price, sizing, warnings) for a ticket; raises _PaperError."""
    o = _paper_parse_order(body)
    price = _paper_price(o["symbol"], o["market"], max_age=max_age)
    ref = price if o["order_type"] == "market" else o["entry"]
    _paper_check_vs_price(o["side"], o["stop"], o["tp"], price)
    errs = _paper.validate(o["side"], ref, o["stop"], o["tp"])
    if errs:
        raise _PaperError("; ".join(errs))
    sz = _paper.size(o["side"], ref, o["stop"], o["tp"], o["risk_usd"])
    cfg = _db.paper_config_get()
    gate = _paper_gate_warnings(o["symbol"], sz["actual_risk"], int(cfg["run_id"]), now_ms, o["risk_usd"])
    return o, price, sz, gate, cfg


@app.route("/api/paper/preview", methods=["POST"])
@_paper_route
def api_paper_preview():
    """Sizing and warnings for a ticket, without saving (the ticket's live numbers)."""
    now_ms = _paper_now_ms()
    o, price, sz, gate, cfg = _paper_prepare(request.get_json(silent=True) or {}, now_ms,
                                             max_age=_PAPER_PRICE_TTL)
    fills_now = o["order_type"] == "market" or (1 if o["side"] == "LONG" else -1) * (price - o["entry"]) <= 0
    return jsonify(_pam_jsonable({
        "ok": True, "symbol": o["symbol"], "market": o["market"], "price": price,
        "fills_now": fills_now, **sz, "size_warnings": sz["warnings"], "gate_warnings": gate,
        "warnings": sz["warnings"] + gate, "rules_ok": not (sz["warnings"] + gate)}))


@app.route("/api/paper/orders", methods=["POST"])
@_paper_route
def api_paper_order():
    """Place a paper trade: {symbol, market, side, order_type, entry?, stop, tp, risk_usd, note?}."""
    now_ms = _paper_now_ms()
    o, price, sz, gate, cfg = _paper_prepare(request.get_json(silent=True) or {}, now_ms)
    try:
        t = _paper.new_trade(o["side"], o["order_type"], o["entry"], o["stop"], o["tp"], o["risk_usd"],
                             now_ms, price, limit_expiry_hours=float(cfg["limit_expiry_hours"]))
    except ValueError as exc:
        raise _PaperError(str(exc))
    t["warnings"] = list(t["warnings"]) + gate
    t["rules_ok"] = not t["warnings"]
    t.update(symbol=o["symbol"], market=o["market"], run_id=int(cfg["run_id"]), note=o["note"],
             snapshot=_pam_jsonable(_paper_snapshot(o["symbol"], o["market"], o["side"], price)))
    with _paper_lock:
        row = _db.paper_trade_insert(t)
        _db.paper_event_insert(row["id"], now_ms, "placed",
                               {"order_type": o["order_type"], "requested": o["order_type"], "price": price,
                                "limit_price": t.get("limit_price"), "stop": o["stop"], "tp": o["tp"],
                                "risk_usd": o["risk_usd"]})
        if row["status"] == "open":
            ev = {"type": "fill", "t": now_ms, "price": row["entry"]}
            _db.paper_event_insert(row["id"], now_ms, "fill", {"price": row["entry"]})
            _paper_notify(row, ev)
    return jsonify(_pam_jsonable({"ok": True, "trade": row})), 201


@app.route("/api/paper/trades")
@_paper_route
def api_paper_trades():
    """?status=open,pending (comma list) & run=<id>|current|all (default: all runs) & symbol=."""
    st = [s.strip().lower() for s in (request.args.get("status") or "").split(",") if s.strip()]
    bad = [s for s in st if s not in _db.PAPER_STATUSES]
    if bad:
        raise _PaperError(f"unknown status: {', '.join(bad)}")
    run = request.args.get("run")
    run_id = None
    if run and run.lower() == "current":
        run_id = int(_db.paper_config_get()["run_id"])
    elif run and run.lower() != "all":
        try:
            run_id = int(run)
        except ValueError:
            raise _PaperError("run must be a number or all")
    sym = request.args.get("symbol")
    trades = _db.paper_trades_query(statuses=st or None, run_id=run_id,
                                    symbol=_pam_symbol(sym) if sym else None)
    live = [t for t in trades if t["status"] == "open"]
    prices = _paper_prices(live) if live and request.args.get("live", "1") != "0" else {}
    for t in trades:
        if t["status"] == "open":
            t["live"] = _paper_live(t, prices.get((t["market"], t["symbol"])))
    return jsonify(_pam_jsonable({"ok": True, "trades": trades}))


@app.route("/api/paper/trades/<int:trade_id>")
@_paper_route
def api_paper_trade(trade_id):
    t = _db.paper_trade_get(trade_id)
    if not t:
        raise _PaperError("no such trade", 404)
    t["events"] = _db.paper_events_get(trade_id)
    return jsonify(_pam_jsonable({"ok": True, "trade": t}))


@app.route("/api/paper/trades/<int:trade_id>/close", methods=["POST"])
@_paper_route
def api_paper_close(trade_id):
    """Manual close at the current ticker price. Candles since the last check are
    replayed first, so a stop or target that was already hit wins."""
    t = _db.paper_trade_get(trade_id)
    if not t:
        raise _PaperError("no such trade", 404)
    try:
        _paper_sync(t["symbol"], t["market"])
    except Exception as exc:
        print(f"⚠️  Paper: catch-up before close failed for {t['symbol']}: {exc}")
    price = _paper_price(t["symbol"], t["market"])
    now_ms = _paper_now_ms()
    with _paper_lock:
        t = _db.paper_trade_get(trade_id)
        if t["status"] != "open":
            raise _PaperError(f"only open trades can be closed (this one is {t['status']})", 409)
        ev = _paper.close_now(t, price, now_ms)
        _paper_record(t, [ev])
    return jsonify(_pam_jsonable({"ok": True, "trade": t}))


@app.route("/api/paper/trades/<int:trade_id>/cancel", methods=["POST"])
@_paper_route
def api_paper_cancel(trade_id):
    now_ms = _paper_now_ms()
    with _paper_lock:
        t = _db.paper_trade_get(trade_id)
        if not t:
            raise _PaperError("no such trade", 404)
        if t["status"] != "pending":
            raise _PaperError(f"only pending orders can be cancelled (this one is {t['status']})", 409)
        t.update(status="cancelled", closed_ms=now_ms)
        _db.paper_trade_save(t)
        _db.paper_event_insert(trade_id, now_ms, "cancel", {})
    return jsonify(_pam_jsonable({"ok": True, "trade": t}))


@app.route("/api/paper/trades/<int:trade_id>/edit", methods=["POST"])
@_paper_route
def api_paper_edit(trade_id):
    """{stop?, tp?} on an open or pending trade. An open trade keeps initial_stop and
    risk_per_unit (R stays measured against the original risk). A pending order has
    taken no risk yet: it is re-sized for the new stop, which becomes its initial
    stop, and the engine sets the R unit at the fill."""
    body = request.get_json(silent=True) or {}
    stop, tp = _paper_num(body, "stop", required=False), _paper_num(body, "tp", required=False)
    if stop is None and tp is None:
        raise _PaperError("give stop and / or tp")
    t = _db.paper_trade_get(trade_id)
    if not t:
        raise _PaperError("no such trade", 404)
    price = _paper_price(t["symbol"], t["market"])
    now_ms = _paper_now_ms()
    with _paper_lock:
        t = _db.paper_trade_get(trade_id)
        if t["status"] not in ("open", "pending"):
            raise _PaperError(f"only open or pending trades can be edited (this one is {t['status']})", 409)
        new_stop, new_tp = stop or t["stop"], tp or t["tp"]
        _paper_check_vs_price(t["side"], new_stop, new_tp, price)
        old = {"stop": t["stop"], "tp": t["tp"]}
        if t["status"] == "pending":
            errs = _paper.validate(t["side"], t["limit_price"], new_stop, new_tp)
            if errs:
                raise _PaperError("; ".join(errs))
            sz = _paper.size(t["side"], t["limit_price"], new_stop, new_tp, t["risk_usd"])
            gate = [w for w in t["warnings"] if w not in _paper.size(
                t["side"], t["limit_price"], t["stop"], t["tp"], t["risk_usd"])["warnings"]]
            t.update(initial_stop=new_stop, position_usd=sz["position_usd"], leverage=sz["leverage"],
                     warnings=sz["warnings"] + gate)
            t["rules_ok"] = not t["warnings"]
        t.update(stop=new_stop, tp=new_tp)
        _db.paper_trade_save(t)
        _db.paper_event_insert(trade_id, now_ms, "edit",
                               {"from": old, "to": {"stop": new_stop, "tp": new_tp}, "price": price})
    return jsonify(_pam_jsonable({"ok": True, "trade": t}))


def _paper_stat_groups(closed: list, start_equity: float, key) -> dict:
    return _paper.stats(closed, start_equity, group_key=key).get("groups", {})


@app.route("/api/paper/stats")
@_paper_route
def api_paper_stats():
    """Summary of a run (default: current; ?run=<id>|all), grouped by the system's
    scenario status at entry, coin, side and rules followed; plus open trades live."""
    cfg = _db.paper_config_get()
    run_id = _paper_run_arg(cfg)
    eq0 = float(cfg["start_equity"])
    closed = _db.paper_trades_query(statuses=["closed"], run_id=run_id)
    status_key = lambda t: (t.get("snapshot") or {}).get("scenario_status") or "none"
    out = _paper.stats(closed, eq0, group_key=status_key)
    out["by_symbol"] = _paper_stat_groups(closed, eq0, lambda t: t["symbol"][:-4])
    out["by_side"] = _paper_stat_groups(closed, eq0, lambda t: t["side"])
    out["by_rules"] = _paper_stat_groups(closed, eq0, lambda t: "followed" if t["rules_ok"] else "broken")
    out["by_status"] = out.pop("groups", {})
    opn = _db.paper_trades_query(statuses=["open"], run_id=run_id)
    prices = _paper_prices(opn) if opn else {}
    out["open"] = [{"id": t["id"], "symbol": t["symbol"], "side": t["side"],
                    **_paper_live(t, prices.get((t["market"], t["symbol"])))} for t in opn]
    live = [o for o in out["open"] if o["r"] is not None]
    out["open_r"] = sum(o["r"] for o in live)
    out["open_pnl_usd"] = sum(o["pnl_usd"] for o in live)
    out["pending"] = len(_db.paper_trades_query(statuses=["pending"], run_id=run_id))
    out.update(ok=True, run=run_id if run_id is not None else "all", current_run=int(cfg["run_id"]),
               runs=_db.paper_runs(), start_equity=eq0)
    return jsonify(_pam_jsonable(out))


@app.route("/api/paper/config", methods=["GET", "POST"])
@_paper_route
def api_paper_config():
    """GET the paper settings; POST {telegram?, limit_expiry_hours?, start_equity?}."""
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        if "telegram" in body:
            if not isinstance(body["telegram"], bool):
                raise _PaperError("telegram must be true or false")
            _db.paper_config_set("telegram", body["telegram"])
        for k, lo, hi in (("limit_expiry_hours", 1, 24 * 30), ("start_equity", 1, 10_000_000)):
            if k in body:
                v = _paper_num(body, k)
                if not lo <= v <= hi:
                    raise _PaperError(f"{k} must be between {lo} and {hi}")
                _db.paper_config_set(k, v)
    return jsonify({"ok": True, **_db.paper_config_get()})


@app.route("/api/paper/reset", methods=["POST"])
@_paper_route
def api_paper_reset():
    """Start a new run. Old trades are kept (and open ones are still tracked)."""
    with _paper_lock:
        run = int(_db.paper_config_get()["run_id"]) + 1
        _db.paper_config_set("run_id", run)
    return jsonify({"ok": True, "run_id": run})


_PAPER_CSV_COLS = ("id", "run_id", "symbol", "market", "side", "order_type", "status", "limit_price",
                   "entry", "stop", "initial_stop", "tp", "risk_usd", "position_usd", "leverage",
                   "created", "filled", "closed", "exit_price", "exit_reason", "r_multiple", "pnl_usd",
                   "fees_usd", "mae_r", "mfe_r", "ambiguous", "rules_ok", "scenario_status",
                   "warnings", "note")


@app.route("/api/paper/export.csv")
@_paper_route
def api_paper_export():
    import csv
    import io
    cfg = _db.paper_config_get()
    run_id = _paper_run_arg(cfg)
    iso = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if ms else ""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_PAPER_CSV_COLS)
    for t in reversed(_db.paper_trades_query(run_id=run_id)):              # oldest first
        row = dict(t, created=iso(t["created_ms"]), filled=iso(t.get("filled_ms")),
                   closed=iso(t.get("closed_ms")), scenario_status=(t["snapshot"] or {}).get("scenario_status") or "",
                   warnings="; ".join(t["warnings"]))
        w.writerow(["" if row.get(c) is None else row.get(c) for c in _PAPER_CSV_COLS])
    name = f"paper-run-{run_id if run_id is not None else 'all'}.csv"
    return app.response_class(buf.getvalue(), mimetype="text/csv",
                              headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ── Bootstrap ─────────────────────────────────────────────────────────────────

_signal_scheduler = BackgroundScheduler(timezone="UTC")
_signal_scheduler.add_job(_record_layer1_job, "interval", hours=6, id="record_l1")
_signal_scheduler.add_job(_record_layer2_job, "interval", hours=1, id="record_l2")
_signal_scheduler.add_job(_record_layer3_job, "cron", hour=0, minute=0, id="record_l3")
_signal_scheduler.add_job(_check_levels_job, "interval",
                           seconds=LEVEL_CHECK_INTERVAL_SECONDS, id="check_levels")
_signal_scheduler.add_job(_mover_detect_job, "interval", minutes=15, id="mover_detect",
                          next_run_time=datetime.utcnow() + timedelta(minutes=1))
_signal_scheduler.add_job(_mover_outcomes_job, "interval", minutes=30, id="mover_outcomes",
                          next_run_time=datetime.utcnow() + timedelta(minutes=3))
_signal_scheduler.add_job(_pam_signals_job, "cron", hour="*/4", minute=2, id="pam_signals")
_signal_scheduler.add_job(_pam_ltf_job, "cron", minute="1,16,31,46", id="pam_ltf",
                          max_instances=1, coalesce=True)
_signal_scheduler.add_job(_sr_refresh_job, "cron", hour="*/4", minute=3, id="sr_levels")
_signal_scheduler.add_job(_bos_job, "cron", hour="*/4", minute=4, id="bos_alerts", max_instances=1, coalesce=True)
_signal_scheduler.add_job(_paper_job, "cron", second=5, id="paper", max_instances=1, coalesce=True)
_signal_scheduler.add_job(_sr_refresh_job, "date", id="sr_levels_boot",
                          run_date=datetime.now(timezone.utc) + timedelta(seconds=90))
_signal_scheduler.start()


def start():
    port = int(os.getenv("DASHBOARD_PORT", 5050))
    # DASHBOARD_HOST=127.0.0.1 keeps the app reachable only through the HTTPS proxy
    # in front of it (deploy/setup-domain.sh); the default stays open for old setups.
    host = os.getenv("DASHBOARD_HOST", "0.0.0.0")
    print(f"\n🌐  Dashboard → http://{host}:{port}\n")
    app.run(host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    start()
