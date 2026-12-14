"""Tests: no-repaint, long/short symmetry, outcome sanity on simulated data."""
import sys, time
import numpy as np, pandas as pd
sys.path.insert(0, "/home/claude")
from price_action import detect, current_read, mirror, PAMConfig


def synth(seed, bars=6570, sub=24):
    """Regime-switching path, 10-min steps aggregated to 4H OHLC."""
    rng = np.random.default_rng(seed)
    steps = bars * sub
    regime = np.repeat(rng.choice([-1, 0, 1], size=bars // 120 + 1, p=[.3, .3, .4]), 120 * sub)[:steps]
    vol = 0.0025 * np.exp(np.repeat(rng.normal(0, .35, bars // 60 + 1), 60 * sub)[:steps])
    r = rng.normal(regime * 0.00012, vol)
    p = 30000 * np.exp(np.cumsum(r))
    m = p.reshape(bars, sub)
    idx = pd.date_range("2023-01-01", periods=bars, freq="4h", tz="UTC")
    o = np.r_[30000, m[:-1, -1]]
    return pd.DataFrame({"open": o, "high": np.maximum(m.max(1), o), "low": np.minimum(m.min(1), o),
                         "close": m[:, -1]}, index=idx)


def outcome(df, s, horizon=90):
    h, l, c = df.high.values, df.low.values, df.close.values
    b, E, SL, TP = s.bar, s.entry, s.stop, s.tp
    risk = abs(E - SL)
    for i in range(b + 1, min(b + 1 + horizon, len(df))):
        if s.side == "LONG":
            if l[i] <= SL: return -1.0          # stop checked first on the same bar (conservative)
            if h[i] >= TP: return (TP - E) / risk
        else:
            if h[i] >= SL: return -1.0
            if l[i] <= TP: return (E - TP) / risk
    last = c[min(b + horizon, len(df) - 1)]
    return ((last - E) if s.side == "LONG" else (E - last)) / risk


df = synth(7)
t0 = time.time(); full = detect(df); dt = time.time() - t0
print(f"bars={len(df)}  candidates={len(full)}  runtime={dt:.1f}s")

# 1. no-repaint: truncating the data must not change any earlier row
for cut in (2000, 3500, 5000):
    part = detect(df.iloc[:cut])
    a = full[full.bar < cut - 1][["bar", "side", "status", "entry", "stop", "tp"]].reset_index(drop=True)
    b = part[part.bar < cut - 1][["bar", "side", "status", "entry", "stop", "tp"]].reset_index(drop=True)
    same = a.round(6).equals(b.round(6))
    print(f"repaint test cut={cut}: {'PASS' if same else 'FAIL'} ({len(a)} rows)")
    assert same

# 2. symmetry: shorts on df == longs on mirrored df
m = detect(mirror(df))
s1 = full[full.side == "SHORT"][["bar", "status"]].reset_index(drop=True)
s2 = m[m.side == "LONG"][["bar", "status"]].reset_index(drop=True)
print("symmetry test:", "PASS" if s1.equals(s2) else "FAIL")
assert s1.equals(s2)

# 3. outcome sanity across seeds (simulated data: shows mechanics, NOT edge)
allr = []
for seed in range(1, 9):
    d = synth(seed); sig = detect(d); sig = sig[sig.status == "SIGNAL"]
    allr += [outcome(d, s) for s in sig.itertuples()]
allr = np.array(allr)
print(f"simulated signals={len(allr)}  win%={np.mean(allr > 0) * 100:.1f}  avgR={allr.mean():.2f}")

print("\nrejection reasons (seed 7):")
rej = full[full.status == "REJECTED"].reasons.str.split(";").explode().str.split("=").str[0]
print(rej.value_counts().to_string())
print("\nsample signals:")
print(full[full.status == "SIGNAL"][["time", "side", "score", "entry", "stop", "tp", "stop_pct", "R", "tp_source"]]
      .head(6).round(2).to_string(index=False))
print("\ncurrent_read:", current_read(df))
