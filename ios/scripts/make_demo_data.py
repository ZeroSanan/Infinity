"""Regenerate Infinity/Demo/demo-*.json: made-up prices run through the real server
code, so the shapes always match the API. Used by Debug builds only (launch with -demo).
    python3 ios/scripts/make_demo_data.py"""
import json, os, sys, tempfile
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "ios", "Infinity", "Demo")
sys.path.insert(0, ROOT)
import numpy as np, pandas as pd
from core import db
db.DB_PATH = os.path.join(tempfile.mkdtemp(), "demo.db")
if hasattr(db, "init_db"): db.init_db()
from web import app as w
w.AUTH_ON = False

COINS = {"BTC": 71240, "ETH": 2480, "SOL": 148, "ZEC": 412, "XAUT": 4310, "LINK": 17.2, "AVAX": 24.6,
         "SUI": 2.31, "NEAR": 3.42, "PEPE": 0.00001184, "ARB": 0.482, "INJ": 14.9, "TIA": 3.05, "DOGE": 0.183}
MOVE = dict(zip(COINS, [1.8, -2.4, 4.1, 21.6, 0.7, 12.3, -8.9, 17.4, 9.2, -14.7, -11.2, 6.5, -19.3, -5.1]))

def klines(symbol, market="spot", interval="4h"):
    base = symbol[:-4]; end = COINS.get(base, 10)
    r = np.random.default_rng(sum(map(ord, base)) + 5); n = 600
    c = np.exp(np.cumsum(r.normal(0.0002, .011, n))); c = c / c[-1] * end
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + r.random(n) * .006); l = np.minimum(o, c) * (1 - r.random(n) * .006)
    idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("4h") - pd.Timedelta(hours=4), periods=n, freq="4h")
    return pd.DataFrame(dict(open=o, high=h, low=l, close=c), index=idx)

w._pam_klines = klines
import time
def tickers(market):
    rows = []
    for i, (b, p) in enumerate(COINS.items()):
        lo = p * (1 - abs(MOVE[b]) / 110); hi = p * (1 + (3 + i % 4) / 200)
        rows.append(dict(symbol=b + "USDT", lastPrice=p, priceChangePercent=MOVE[b], quoteVolume=2.1e9 / (i + 1),
                         highPrice=hi, lowPrice=lo, count=9))
    return rows, time.time()
w._movers_fetch_tickers = tickers

for coin, target, note in [("BTC", 72000, "Range high"), ("ETH", 2350, None), ("ZEC", 430, "Breakout retest"), ("SOL", 139.5, None)]:
    a = db.price_alerts_insert(coin, target, 1.0, note, False, None, "spot")
    db.price_alerts_update(a["id"], last_price=COINS[coin])
a = db.price_alerts_insert("LINK", 17, 1.0, None, True, None, "futures")
db.price_alerts_update(a["id"], last_price=17.05, status="triggered", triggered_at=pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"))

c = w.app.test_client()
syms = ",".join(b + "USDT" for b in COINS)
for name, url in {"movers": "/api/movers?min_vol=0", "pam": f"/api/movers/pam?symbols={syms}",
                  "coin": "/api/movers/pam/BTCUSDT?change_pct=1.8", "alerts": "/api/price-alerts",
                  "quotes": f"/api/movers/quotes?symbols={syms}", "bases": "/api/movers/quotes"}.items():
    r = c.get(url); assert r.status_code == 200, (name, r.data[:200])
    json.dump(r.get_json(), open(os.path.join(OUT, f"demo-{name}.json"), "w"))
    print(name, len(r.data))
now = pd.Timestamp.now(tz="UTC").floor("4h")
sig = [dict(symbol=s, bar_time=(now - pd.Timedelta(hours=h)).isoformat(), side=d, grade=g, score=70, entry=e, stop=st, tp=tp,
            stop_pct=2.4, r=r, tp_source="nearest_level", sent_at=0, sent=1, setup=k, order_type="limit")
       for s, h, d, g, e, st, tp, r, k in [("ZECUSDT", 8, "LONG", "A", 398, 388, 432, 3.4, "pullback"),
                                            ("ETHUSDT", 32, "SHORT", "B", 2560, 2622, 2350, 3.39, "sweep")]]
json.dump(sig, open(os.path.join(OUT, "demo-signals.json"), "w"))
