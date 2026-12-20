"""Upcoming market events: a plain list for the dashboard (decision support only).

Nothing here changes a signal, a scenario or an alert: the trader reads the list
and decides. Pure functions, no I/O: web/app.py fetches the sources and passes
the raw data in.

Sources
- FOMC: the Federal Reserve's published meeting schedule (FOMC_DECISIONS below;
  update it when the Fed publishes the next year). Statement at 14:00 ET.
- US data releases: FRED release calendar (`fred/release/dates` with
  include_release_dates_with_no_data=true gives future dates). 08:30 ET.
- Earnings: Finnhub `calendar/earnings` (optional, FINNHUB_API_KEY), filtered
  to the companies behind the tokenized stocks on Binance.
- Your own events (an FDA date, a token unlock, ...): the `manual_events` table.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# Policy decision days (the second day of each meeting). Revised schedule of
# 12 Nov 2026: the 26-27 Oct 2027 meeting is a strategy discussion with no
# decision, and the December meeting moved to 16-17 Nov.
FOMC_DECISIONS = [
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28",
    "2027-09-15", "2027-11-17", "2028-01-26",
]
FOMC_NO_DECISION = ["2027-10-27"]
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"

# FRED release id -> (title, impact). All are published at 08:30 ET.
FRED_RELEASES = {
    10: ("US CPI (inflation)", "high"),
    50: ("US jobs report (NFP)", "high"),
    54: ("US PCE inflation (Personal Income and Outlays)", "high"),
    53: ("US GDP", "medium"),
}

# Tokenized stock base on Binance -> exchange ticker with earnings (ETFs and
# leveraged products have none; private companies are not on the calendar).
EARNINGS_TICKERS = {
    "TSLAB": "TSLA", "NVDAB": "NVDA", "MUB": "MU", "SNDKB": "SNDK", "CRCLB": "CRCL", "AAPLB": "AAPL",
    "AMZNB": "AMZN", "MSFTB": "MSFT", "GOOGLB": "GOOGL", "GOOGB": "GOOGL", "METAB": "META",
    "NFLXB": "NFLX", "AMDB": "AMD", "AVGOB": "AVGO", "TSMB": "TSM", "INTCB": "INTC", "COINB": "COIN",
    "MSTRB": "MSTR", "HOODB": "HOOD", "PLTRB": "PLTR", "ORCLB": "ORCL", "UBERB": "UBER",
    "SHOPB": "SHOP", "BABAB": "BABA",
}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _et(day: str, hh: int, mm: int) -> datetime:
    d = date.fromisoformat(day)
    return datetime.combine(d, time(hh, mm), tzinfo=ET)


def fomc_events() -> list:
    out = []
    for d in FOMC_DECISIONS:
        out.append(dict(kind="macro", title="FOMC rate decision", impact="high", at=_iso(_et(d, 14, 0)),
                        time_known=True, detail="Statement 14:00 ET, press conference 14:30 ET",
                        source="Federal Reserve", url=FOMC_URL))
    for d in FOMC_NO_DECISION:
        out.append(dict(kind="macro", title="FOMC meeting (strategy review, no rate decision)", impact="low",
                        at=_iso(_et(d, 14, 0)), time_known=False, detail="No policy decision at this meeting",
                        source="Federal Reserve", url=FOMC_URL))
    return out


def fred_events(release_dates: dict) -> list:
    """release_dates: {release_id: ["YYYY-MM-DD", ...]} as returned by FRED."""
    out = []
    for rid, days in (release_dates or {}).items():
        title, impact = FRED_RELEASES.get(int(rid), (f"FRED release {rid}", "medium"))
        for d in days or []:
            try:
                at = _et(d, 8, 30)
            except ValueError:
                continue
            out.append(dict(kind="macro", title=title, impact=impact, at=_iso(at), time_known=True,
                            detail="08:30 ET", source="FRED release calendar",
                            url=f"https://fred.stlouisfed.org/releases/calendar?rid={int(rid)}"))
    return out


def earnings_events(rows: list) -> list:
    """rows: Finnhub earningsCalendar entries {symbol, date, hour ('bmo'|'amc'|'dmh'|''), epsEstimate}."""
    names = {}
    try:
        from core.mover_events import STOCK_NAMES
        names = STOCK_NAMES
    except Exception:
        pass
    by_ticker = {}
    for base, tk in EARNINGS_TICKERS.items():
        by_ticker.setdefault(tk, base)
    out = []
    for r in rows or []:
        tk = str(r.get("symbol") or "").upper()
        base = by_ticker.get(tk)
        if not base or not r.get("date"):
            continue
        hour = str(r.get("hour") or "").lower()
        when = {"bmo": "before the US open", "amc": "after the US close", "dmh": "during US hours"}.get(hour, "time not announced")
        hh, mm = {"bmo": (8, 0), "amc": (16, 5), "dmh": (12, 0)}.get(hour, (0, 0))
        try:
            at = _et(r["date"], hh, mm)
        except ValueError:
            continue
        name = names.get(base) or tk
        out.append(dict(kind="earnings", title=f"{name} earnings", impact="medium", at=_iso(at),
                        time_known=hour in ("bmo", "amc", "dmh"), detail=when, coin=base,
                        source="Finnhub earnings calendar", url=f"https://finnhub.io/"))
    return out


def manual_events(rows: list) -> list:
    out = []
    for r in rows or []:
        out.append(dict(kind="manual", id=r["id"], title=r["title"], impact=r.get("impact") or "medium",
                        at=r["at_utc"], time_known=bool(r.get("time_known", 1)), detail=r.get("note") or "",
                        coin=r.get("coin") or None, source="added by you", url=None))
    return out


def upcoming(events: list, now: datetime, days: int = 14, past_hours: int = 6) -> list:
    """Events from `past_hours` ago to `days` ahead, soonest first, de-duplicated."""
    lo, hi = now - timedelta(hours=past_hours), now + timedelta(days=days)
    seen, out = set(), []
    for e in events:
        try:
            at = datetime.strptime(e["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if not (lo <= at <= hi):
            continue
        key = (e.get("title"), e["at"])
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(e, in_hours=round((at - now).total_seconds() / 3600, 1)))
    out.sort(key=lambda e: e["at"])
    return out
