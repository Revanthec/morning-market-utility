#!/usr/bin/env python3
"""
Morning Market Direction Utility
================================
Run it every morning to understand the market direction from:
  * Macro & index snapshot (SPY, QQQ, DIA, IWM, VIX, 10Y yield, Dollar, BTC, ETH)
  * Major index-mover breadth: full day, opening hour (8:30-9:30 AM CT) and post-9:30 AM CT
  * Multi-timeframe technical strength (30-minute, 4-hour, daily)
  * News headline tone + Stocktwits retail sentiment
  * A transparent 0-100 Market Direction Score and verdict

If today's regular session has no intraday bars yet (pre-market, weekend, holiday),
the most recent completed session is analysed and clearly labelled.

Data: Yahoo Finance via yfinance (free, no API key), Google News / Yahoo RSS, Stocktwits public API.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import logging
import math
import os
import re
import sys
import time
import warnings
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

warnings.filterwarnings("ignore")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

try:
    import numpy as np
    import pandas as pd
except ImportError as exc:  # pragma: no cover
    sys.exit(f"Missing dependency ({exc.name}). Run: pip install -r requirements.txt")

try:
    import yfinance as yf
except ImportError:  # pragma: no cover
    sys.exit("Missing dependency 'yfinance'. Run: pip install -r requirements.txt")

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    HAVE_RICH = True
except ImportError:
    HAVE_RICH = False

try:
    from mcp_router import MCPRouter, load_dotenv, BUILTIN as MCP_BUILTIN
    from ai_router import AIRouter
except ImportError as exc:  # pragma: no cover
    sys.exit(f"Missing module ({exc}). Keep mcp_router.py and ai_router.py next to morning_brief.py.")

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
MARKET_TZ = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

# Regular US session in New York minutes-of-day
RTH_OPEN = 9 * 60 + 30        # 09:30 ET = 08:30 CT
OPEN_HOUR_END = 10 * 60 + 30  # 10:30 ET = 09:30 CT
RTH_CLOSE = 16 * 60           # 16:00 ET = 15:00 CT

MACRO_DEFAULT = [
    {"symbol": "SPY", "name": "S&P 500 ETF"},
    {"symbol": "QQQ", "name": "Nasdaq-100 ETF"},
    {"symbol": "DIA", "name": "Dow Jones ETF"},
    {"symbol": "IWM", "name": "Russell 2000 ETF"},
    {"symbol": "^VIX", "name": "VIX Volatility"},
    {"symbol": "^TNX", "name": "US 10Y Yield"},
    {"symbol": "DX-Y.NYB", "name": "US Dollar Index"},
    {"symbol": "BTC-USD", "name": "Bitcoin"},
    {"symbol": "ETH-USD", "name": "Ethereum"},
]


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def is_num(x) -> bool:
    try:
        return x is not None and not isinstance(x, (str, bool)) and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def fnum(x):
    return float(x) if is_num(x) else None


def pct(a, b):
    """Percent change from b to a."""
    a, b = fnum(a), fnum(b)
    if a is None or b is None or b == 0:
        return None
    return (a / b - 1.0) * 100.0


def fmt_pct(x, digits=2, signed=True):
    if not is_num(x):
        return "n/a"
    if signed and digits == 2 and x != 0 and abs(x) < 0.005:
        digits = 3  # avoid showing a tiny move as -0.00%
    return f"{x:+.{digits}f}%" if signed else f"{x:.{digits}f}%"


def fmt_px(x, digits=2):
    if not is_num(x):
        return "n/a"
    x = float(x)
    if abs(x) >= 10000:
        return f"{x:,.0f}"
    return f"{x:,.{digits}f}"


def clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def tz_abbrev(dt: datetime) -> str:
    return dt.tzname() or ""


def fmt_clock(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0") + " " + tz_abbrev(dt)


def minutes_of_day(idx: pd.DatetimeIndex) -> np.ndarray:
    return np.asarray(idx.hour * 60 + idx.minute)


# --------------------------------------------------------------------------- #
# Watchlist
# --------------------------------------------------------------------------- #
def load_watchlist() -> dict:
    if WATCHLIST_FILE.exists():
        try:
            with open(WATCHLIST_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("presets"), dict):
                return data
            print(f"[warn] {WATCHLIST_FILE.name} has an unexpected format; using built-in defaults.")
        except Exception as exc:
            print(f"[warn] Could not read {WATCHLIST_FILE.name}: {exc}; using built-in defaults.")
    return {
        "default_preset": "mag7",
        "presets": {"mag7": [{"symbol": s, "name": s, "weight": 1.0} for s in
                             ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "TSLA"]]},
        "custom_tickers": [],
        "sentiment_tickers": ["SPY", "QQQ", "NVDA", "AAPL", "TSLA"],
        "macro": MACRO_DEFAULT,
    }


def normalise_entries(entries) -> list:
    out, seen = [], set()
    for e in entries or []:
        if isinstance(e, str):
            e = {"symbol": e}
        if not isinstance(e, dict):
            continue
        sym = str(e.get("symbol", "")).strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        w = fnum(e.get("weight"))
        out.append({"symbol": sym, "name": e.get("name") or sym, "weight": w if w and w > 0 else 1.0})
    return out


def resolve_universe(cfg: dict, preset, tickers):
    presets = cfg.get("presets", {})
    if tickers:
        syms = [s.strip().upper() for s in re.split(r"[,\s]+", tickers) if s.strip()]
        known = {}
        for lst in presets.values():
            for e in normalise_entries(lst):
                known.setdefault(e["symbol"], e)
        entries = [dict(known.get(s, {"symbol": s, "name": s, "weight": 1.0})) for s in dict.fromkeys(syms)]
        label = "custom tickers"
    else:
        name = preset or cfg.get("default_preset") or "top50"
        if name not in presets:
            avail = ", ".join(presets.keys())
            sys.exit(f"Unknown preset '{name}'. Available presets: {avail}")
        entries = normalise_entries(presets[name])
        label = name
    if not entries:
        sys.exit("The selected watchlist is empty.")
    custom = [s.strip().upper() for s in cfg.get("custom_tickers", []) if isinstance(s, str) and s.strip()]
    index_syms = {e["symbol"] for e in entries}
    extras = [{"symbol": s, "name": s, "weight": 0.0} for s in dict.fromkeys(custom) if s not in index_syms]
    return entries, extras, label


# --------------------------------------------------------------------------- #
# Data download
# --------------------------------------------------------------------------- #
def download(symbols, period, interval, prepost=False) -> dict:
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        return {}
    raw = None
    for attempt in range(3):
        try:
            raw = yf.download(symbols, period=period, interval=interval, prepost=prepost,
                              auto_adjust=False, progress=False, group_by="ticker",
                              threads=True, timeout=20)
            if raw is not None and not raw.empty:
                break
        except Exception:
            raw = None
        time.sleep(1.5 * (attempt + 1))
    out = {}
    if raw is None or raw.empty:
        return out
    for s in symbols:
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                if s in raw.columns.get_level_values(0):
                    df = raw[s].copy()
                elif s in raw.columns.get_level_values(1):
                    df = raw.xs(s, axis=1, level=1).copy()
                else:
                    continue
            else:
                df = raw.copy()
            if "Close" in df.columns:
                df = df.dropna(subset=["Close"])
            else:
                continue
            if not df.empty:
                out[s] = df
        except Exception:
            continue
    return out


def to_market_tz(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize(MARKET_TZ)
    else:
        idx = idx.tz_convert(MARKET_TZ)
    df.index = idx
    return df.sort_index()


def regular_session(df: pd.DataFrame) -> pd.DataFrame:
    df = to_market_tz(df)
    m = minutes_of_day(df.index)
    return df[(m >= RTH_OPEN) & (m < RTH_CLOSE)]


# --------------------------------------------------------------------------- #
# Session selection
# --------------------------------------------------------------------------- #
def pick_session(spy5: pd.DataFrame, now_utc: datetime) -> dict:
    reg = regular_session(spy5)
    if reg.empty:
        raise RuntimeError("No regular-session intraday data returned for SPY. Check your internet connection.")
    dates = sorted(set(reg.index.date))
    session_date = dates[-1]
    day = reg[reg.index.date == session_date]
    now_et = now_utc.astimezone(MARKET_TZ)
    today_et = now_et.date()
    last_start = day.index[-1]
    last_end = last_start + timedelta(minutes=5)
    last_min_end = last_end.hour * 60 + last_end.minute
    now_min = now_et.hour * 60 + now_et.minute

    early_close = False
    if session_date == today_et:
        in_progress = now_min < RTH_CLOSE and last_min_end < RTH_CLOSE
        # Early-close day (e.g. day after Thanksgiving / Christmas Eve): trading stops 13:00 ET
        if in_progress and last_min_end <= 13 * 60 + 5 and now_min >= 13 * 60 + 10 \
                and (now_et - last_end.to_pydatetime()).total_seconds() > 25 * 60:
            in_progress = False
            early_close = True
    else:
        in_progress = False
        early_close = last_min_end <= 13 * 60 + 5
    return {
        "date": session_date,
        "day": day,
        "last_start": last_start,
        "last_end": last_end,
        "in_progress": in_progress,
        "fallback": session_date != today_et,
        "early_close": early_close,
        "today_et": today_et,
    }


# --------------------------------------------------------------------------- #
# Indicators
# --------------------------------------------------------------------------- #
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    delta = s.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - 100.0 / (1.0 + rs)
    out = out.where(~(avg_loss == 0.0), 100.0)
    out = out.where(~((avg_loss == 0.0) & (avg_gain == 0.0)), 50.0)
    return out


def resample_4h(df1h: pd.DataFrame) -> pd.DataFrame:
    """Regular-session 1h bars -> 4h candles: 09:30-13:30 ET and 13:30-16:00 ET."""
    reg = regular_session(df1h)
    if reg.empty:
        return reg
    m = minutes_of_day(reg.index)
    bucket = np.where(m < 13 * 60 + 30, 0, 1)
    tmp = reg.assign(_d=reg.index.date, _b=bucket)
    g = tmp.groupby(["_d", "_b"], sort=True)
    out = pd.DataFrame({
        "Open": g["Open"].first(),
        "High": g["High"].max(),
        "Low": g["Low"].min(),
        "Close": g["Close"].last(),
    })
    out.index = [pd.Timestamp(d) + pd.Timedelta(minutes=RTH_OPEN if b == 0 else 13 * 60 + 30)
                 for d, b in out.index]
    return out.sort_index().dropna(subset=["Close"])


def tech_state(close: pd.Series, ma: pd.Series, r: pd.Series) -> dict:
    empty = {"close": None, "ma": None, "rsi": None, "above": None, "bull": None, "dist_pct": None, "score": None}
    if len(close) == 0:
        return empty
    c, m, rv = fnum(close.iloc[-1]), fnum(ma.iloc[-1]), fnum(r.iloc[-1])
    if c is None or m is None or m == 0:
        return empty
    above = bool(c > m)
    bull = bool(above and rv is not None and rv > 50)
    dist = (c / m - 1.0) * 100.0
    score = 50.0 + (12.0 if above else -12.0) + (clamp((rv - 50.0) * 1.2, -25, 25) if rv is not None else 0.0) \
        + clamp(dist * 3.0, -13, 13)
    return {"close": c, "ma": m, "rsi": rv, "above": above, "bull": bull,
            "dist_pct": dist, "score": clamp(score)}


# --------------------------------------------------------------------------- #
# Breadth helpers
# --------------------------------------------------------------------------- #
def breadth_counts(items) -> dict:
    vals = [(s, v, w) for s, v, w in items if is_num(v)]
    adv = [x for x in vals if x[1] > 0]
    dec = [x for x in vals if x[1] < 0]
    unc = [x for x in vals if x[1] == 0]
    n = len(vals)
    tw = sum(w for _, _, w in vals)
    adv_w = sum(w for _, _, w in adv)
    dec_w = sum(w for _, _, w in dec)
    return {
        "counted": n,
        "advancing": len(adv),
        "declining": len(dec),
        "unchanged": len(unc),
        "advancing_pct": (len(adv) / n * 100.0) if n else None,
        "declining_pct": (len(dec) / n * 100.0) if n else None,
        "advancing_weight_pct": (adv_w / tw * 100.0) if tw else None,
        "declining_weight_pct": (dec_w / tw * 100.0) if tw else None,
        "net_weight_pct": ((adv_w - dec_w) / tw * 100.0) if tw else None,
        "ad_ratio": (len(adv) / len(dec)) if dec else None,
    }


# --------------------------------------------------------------------------- #
# Macro snapshot
# --------------------------------------------------------------------------- #
def macro_regime(sym: str, price, chg, chg_abs) -> str:
    if not is_num(price):
        return "n/a"
    if sym == "^VIX":
        if price < 15:
            lvl = "Low volatility (risk-on)"
        elif price < 20:
            lvl = "Normal volatility"
        elif price < 25:
            lvl = "Elevated volatility (caution)"
        elif price < 30:
            lvl = "High fear"
        else:
            lvl = "Extreme fear / stress"
        if is_num(chg):
            lvl += ", rising" if chg > 1 else (", falling" if chg < -1 else ", steady")
        return lvl
    if sym == "^TNX":
        if not is_num(chg_abs):
            return "n/a"
        bp = chg_abs * 100.0  # ^TNX is quoted in percent (e.g. 4.25 = 4.25%)
        if bp > 3:
            return f"Yields rising ({bp:+.0f} bp, headwind)"
        if bp < -3:
            return f"Yields falling ({bp:+.0f} bp, tailwind)"
        return f"Yields steady ({bp:+.0f} bp)"
    if sym == "DX-Y.NYB":
        if not is_num(chg):
            return "n/a"
        return "Dollar firming (headwind)" if chg > 0.2 else ("Dollar softening (tailwind)" if chg < -0.2 else "Dollar steady")
    if not is_num(chg):
        return "n/a"
    crypto = sym in ("BTC-USD", "ETH-USD")
    big = 1.5 if crypto else 0.75
    small = 0.5 if crypto else 0.15
    if chg >= big:
        return "Strong up"
    if chg >= small:
        return "Up"
    if chg <= -big:
        return "Strong down"
    if chg <= -small:
        return "Down"
    return "Flat"


def _asof_str(asof, tz) -> str:
    if asof is None:
        return "n/a"
    try:
        ts = pd.Timestamp(asof)
        if ts.tzinfo is not None:
            t = ts.tz_convert(tz)
            return t.strftime("%b %d ") + fmt_clock(t.to_pydatetime())
        return ts.strftime("%b %d")
    except Exception:
        return str(asof)


def build_macro(cfg, session, daily, intra_ext, tz) -> list:
    macros = cfg.get("macro") or MACRO_DEFAULT
    rows = []
    sd = session["date"]
    for m in macros:
        sym, name = m["symbol"], m.get("name", m["symbol"])
        price = prev = asof = None
        basis = ""
        d = daily.get(sym)
        if sym.endswith("-USD"):
            # Crypto trades 24/7: latest price vs the price 24h earlier
            ix = intra_ext.get(sym)
            if ix is not None and not ix.empty:
                c = ix["Close"].dropna()
                if len(c):
                    price = float(c.iloc[-1])
                    t_last = c.index[-1]
                    asof = t_last
                    ref = c[c.index <= t_last - pd.Timedelta(hours=24)]
                    if len(ref):
                        prev = float(ref.iloc[-1])
                    basis = "latest vs 24h ago"
            if price is None and d is not None:
                c = d["Close"].dropna()
                if len(c) >= 2:
                    price, prev = float(c.iloc[-1]), float(c.iloc[-2])
                    asof = c.index[-1]
                    basis = "daily close"
        else:
            if d is not None and not d.empty:
                c = d["Close"].dropna()
                c = c[[ts.date() <= sd for ts in c.index]]
                if len(c) >= 1:
                    if c.index[-1].date() == sd:
                        price = float(c.iloc[-1])
                        prev = float(c.iloc[-2]) if len(c) >= 2 else None
                        basis = "session close"
                        asof = c.index[-1]
                    else:
                        prev = float(c.iloc[-1])
            if price is None:
                ix = intra_ext.get(sym)
                if ix is not None and not ix.empty:
                    rr = regular_session(ix)
                    day = rr[rr.index.date == sd]
                    if not day.empty:
                        price = float(day["Close"].iloc[-1])
                        asof = day.index[-1]
                        basis = "session last bar"
                        if prev is None:
                            before = rr[rr.index.date < sd]
                            if not before.empty:
                                prev = float(before["Close"].iloc[-1])
            if session["in_progress"] and price is not None:
                ix = intra_ext.get(sym)
                if ix is not None and not ix.empty:
                    rr = regular_session(ix)
                    day = rr[rr.index.date == sd]
                    if not day.empty:
                        price = float(day["Close"].iloc[-1])
                        asof = day.index[-1]
                basis = "live"
        chg = pct(price, prev)
        chg_abs = (price - prev) if is_num(price) and is_num(prev) else None
        rows.append({
            "symbol": sym, "name": name, "price": fnum(price), "prev": fnum(prev),
            "change_pct": chg, "change_abs": chg_abs, "basis": basis or "n/a",
            "as_of": _asof_str(asof, tz),
            "regime": macro_regime(sym, price, chg, chg_abs),
        })
    return rows


# --------------------------------------------------------------------------- #
# Per-stock analysis
# --------------------------------------------------------------------------- #
def previous_closes(symbols, session, daily, intra) -> dict:
    sd = session["date"]
    out = {}
    for s in symbols:
        val = None
        d = daily.get(s)
        if d is not None and not d.empty and "Close" in d:
            c = d["Close"].dropna()
            c = c[[ts.date() < sd for ts in c.index]]
            if len(c):
                val = float(c.iloc[-1])
        if val is None and s in intra:
            reg = regular_session(intra[s])
            reg = reg[reg.index.date < sd]
            if not reg.empty:
                val = float(reg["Close"].iloc[-1])
        out[s] = val
    return out


def analyse_stocks(entries, extras, session, prev_closes, intra, bars30, bars60, daily) -> list:
    sd = session["date"]
    rows = []
    extra_syms = {e["symbol"] for e in extras}
    for e in entries + extras:
        sym = e["symbol"]
        row = {"symbol": sym, "name": e["name"], "weight": e["weight"], "custom": sym in extra_syms}
        df = intra.get(sym)
        day = pd.DataFrame()
        if df is not None and not df.empty:
            reg = regular_session(df)
            day = reg[reg.index.date == sd]
        prev = prev_closes.get(sym)
        row["prev_close"] = prev
        if day.empty:
            row["data"] = False
            rows.append(row)
            continue
        row["data"] = True
        m = minutes_of_day(day.index)
        op = day[m < OPEN_HOUR_END]
        post = day[m >= OPEN_HOUR_END]
        sess_open = fnum(day["Open"].iloc[0])
        last = fnum(day["Close"].iloc[-1])
        if not is_num(prev):
            prev = sess_open
            row["prev_close"] = prev
            row["prev_close_fallback"] = True
        p_open_end = fnum(op["Close"].iloc[-1]) if not op.empty else None
        row.update({
            "open": sess_open,
            "high": fnum(day["High"].max()),
            "low": fnum(day["Low"].min()),
            "last": last,
            "price_at_930ct": p_open_end,
            "day_pct": pct(last, prev),
            "gap_pct": pct(sess_open, prev),
            "opening_hour_pct": pct(p_open_end, sess_open),
            "opening_hour_vs_prev_pct": pct(p_open_end, prev),
            "post_930_pct": pct(last, p_open_end) if not post.empty else None,
            "bars": int(len(day)),
        })
        # Flip relative to previous close: colour at end of opening hour vs colour now
        flip = ""
        a, b = row["opening_hour_vs_prev_pct"], row["day_pct"]
        if not post.empty and is_num(a) and is_num(b):
            if a > 0 and b < 0:
                flip = "Green→Red"
            elif a < 0 and b > 0:
                flip = "Red→Green"
        row["flip"] = flip

        # 30-minute technicals (regular session bars up to the analysed session)
        t30 = {"bull": None, "score": None}
        b30 = bars30.get(sym)
        if b30 is not None and not b30.empty:
            rr = regular_session(b30)
            rr = rr[rr.index <= session["last_start"]]
            c = rr["Close"].dropna()
            if len(c) >= 21:
                t30 = tech_state(c, ema(c, 20), rsi(c, 14))
        row["m30"] = t30

        # 4-hour technicals from 1-hour bars
        t4 = {"bull": None, "score": None}
        b60 = bars60.get(sym)
        if b60 is not None and not b60.empty:
            bb = to_market_tz(b60)
            bb = bb[bb.index <= session["last_start"]]
            c4 = resample_4h(bb)["Close"].dropna() if not bb.empty else pd.Series(dtype=float)
            if len(c4) >= 21:
                t4 = tech_state(c4, ema(c4, 20), rsi(c4, 14))
        row["h4"] = t4

        # Daily trend
        dd = {"above20": None, "above50": None, "sma20": None, "sma50": None, "close": None}
        d = daily.get(sym)
        if d is not None and not d.empty:
            c = d["Close"].dropna()
            c = c[[ts.date() <= sd for ts in c.index]]
            if len(c) and c.index[-1].date() != sd and is_num(last):
                c = pd.concat([c, pd.Series([last], index=[pd.Timestamp(sd)])])
            elif len(c) and c.index[-1].date() == sd and session["in_progress"] and is_num(last):
                c = c.copy()
                c.iloc[-1] = last
            if len(c) >= 20:
                s20 = c.rolling(20).mean()
                dd["sma20"] = fnum(s20.iloc[-1])
                dd["close"] = fnum(c.iloc[-1])
                dd["above20"] = bool(c.iloc[-1] > s20.iloc[-1])
            if len(c) >= 50:
                s50 = c.rolling(50).mean()
                dd["sma50"] = fnum(s50.iloc[-1])
                dd["above50"] = bool(c.iloc[-1] > s50.iloc[-1])
        row["daily"] = dd
        rows.append(row)
    return rows


# --------------------------------------------------------------------------- #
# News
# --------------------------------------------------------------------------- #
BULL_WORDS = [
    "surge", "surges", "surged", "soar", "soars", "soared", "jump", "jumps", "jumped", "rally", "rallies",
    "rallied", "gain", "gains", "gained", "rise", "rises", "rising", "rose", "climb", "climbs", "climbed",
    "record high", "all-time high", "beat", "beats", "upgrade", "upgraded", "bull", "bullish", "optimistic",
    "optimism", "rebound", "rebounds", "boost", "boosts", "boosted", "higher", "advance", "advances",
    "outperform", "strong", "growth", "breakout", "recover", "recovers", "recovery", "upbeat", "rate cut",
    "dovish", "upside", "optimism", "tops estimates", "buy",
]
BEAR_WORDS = [
    "fall", "falls", "falling", "fell", "drop", "drops", "dropped", "plunge", "plunges", "plunged", "slump",
    "slumps", "sink", "sinks", "tumble", "tumbles", "tumbled", "slide", "slides", "decline", "declines",
    "selloff", "sell-off", "sell off", "loss", "losses", "miss", "misses", "downgrade", "downgraded", "bear",
    "bearish", "fear", "fears", "recession", "crash", "warning", "warns", "weak", "weaker", "lower",
    "lawsuit", "probe", "tariff", "tariffs", "hawkish", "rate hike", "layoffs", "default", "risks",
    "concerns", "pressure", "downside", "sell-off", "rout", "slumps",
]


def score_headline(title: str):
    t = " " + title.lower() + " "
    b = sum(1 for w in set(BULL_WORDS) if re.search(r"(?<![a-z])" + re.escape(w), t))
    s = sum(1 for w in set(BEAR_WORDS) if re.search(r"(?<![a-z])" + re.escape(w), t))
    if b > s:
        return 1, "Bullish"
    if s > b:
        return -1, "Bearish"
    return 0, "Neutral"


def _parse_yf_news(items) -> list:
    out = []
    for it in items or []:
        try:
            if not isinstance(it, dict):
                continue
            c = it.get("content", it)
            if not isinstance(c, dict):
                c = it
            title = c.get("title") or it.get("title")
            if not title:
                continue
            link = ""
            for k in ("canonicalUrl", "clickThroughUrl"):
                v = c.get(k)
                if isinstance(v, dict) and v.get("url"):
                    link = v["url"]
                    break
            link = link or it.get("link", "") or ""
            prov = c.get("provider")
            source = prov.get("displayName") if isinstance(prov, dict) else (it.get("publisher") or "Yahoo Finance")
            pub = c.get("pubDate") or c.get("displayTime")
            if not pub and it.get("providerPublishTime"):
                pub = datetime.fromtimestamp(it["providerPublishTime"], tz=timezone.utc).isoformat()
            out.append({"title": str(title).strip(), "link": link, "source": source or "Yahoo Finance", "published": pub})
        except Exception:
            continue
    return out


def _parse_rss(text: str, default_source: str) -> list:
    out = []
    try:
        root = ET.fromstring(text)
    except Exception:
        return out
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        src = item.findtext("source") or default_source
        if src and title.endswith(" - " + src):
            title = title[: -len(" - " + src)]
        out.append({"title": title, "link": (item.findtext("link") or "").strip(), "source": src,
                    "published": item.findtext("pubDate")})
    return out


def fetch_news(movers, tz, limit=25) -> dict:
    items = []
    sources_ok, sources_failed = [], []

    def yf_news(sym):
        try:
            return sym, _parse_yf_news(yf.Ticker(sym).news)
        except Exception:
            return sym, []

    syms = list(dict.fromkeys(["SPY", "QQQ", "^GSPC"] + list(movers)[:4]))
    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for sym, got in ex.map(yf_news, syms):
                if got:
                    sources_ok.append(f"Yahoo Finance ({sym})")
                items.extend(got)
    except Exception:
        sources_failed.append("Yahoo Finance news")

    if requests is not None:
        feeds = [
            ("https://news.google.com/rss/search?q=stock+market+when:2d&hl=en-US&gl=US&ceid=US:en", "Google News"),
            ("https://news.google.com/rss/search?q=S%26P+500+OR+Nasdaq+when:2d&hl=en-US&gl=US&ceid=US:en", "Google News"),
            ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=SPY,QQQ&region=US&lang=en-US", "Yahoo Finance RSS"),
        ]
        for url, src in feeds:
            try:
                rr = requests.get(url, headers=UA, timeout=8)
                if rr.ok:
                    got = _parse_rss(rr.text, src)
                    if got:
                        sources_ok.append(src)
                    items.extend(got)
                else:
                    sources_failed.append(f"{src} (HTTP {rr.status_code})")
            except Exception:
                sources_failed.append(src)

    seen, dedup = set(), []
    for it in items:
        key = re.sub(r"[^a-z0-9]", "", it["title"].lower())[:80]
        if not key or key in seen:
            continue
        seen.add(key)
        pub_dt = None
        p = it.get("published")
        if p:
            try:
                pub_dt = datetime.fromisoformat(str(p).replace("Z", "+00:00"))
            except Exception:
                try:
                    pub_dt = parsedate_to_datetime(p)
                except Exception:
                    pub_dt = None
        if pub_dt is not None and pub_dt.tzinfo is None:
            pub_dt = pub_dt.replace(tzinfo=timezone.utc)
        it["_dt"] = pub_dt
        if pub_dt:
            loc = pub_dt.astimezone(tz)
            it["published_local"] = loc.strftime("%b %d, ") + fmt_clock(loc)
        else:
            it["published_local"] = ""
        sc, lab = score_headline(it["title"])
        it["tone_score"], it["tone"] = sc, lab
        dedup.append(it)
    dedup.sort(key=lambda x: x["_dt"] or datetime(1970, 1, 1, tzinfo=timezone.utc), reverse=True)
    dedup = dedup[:limit]
    for it in dedup:
        it.pop("_dt", None)
        it.pop("published", None)
    bull = sum(1 for i in dedup if i["tone_score"] > 0)
    bear = sum(1 for i in dedup if i["tone_score"] < 0)
    neu = len(dedup) - bull - bear
    tone = ((bull - bear) / len(dedup)) if dedup else None
    return {
        "available": bool(dedup),
        "headlines": dedup,
        "count": len(dedup),
        "bullish": bull, "bearish": bear, "neutral": neu,
        "tone": tone,
        "tone_label": ("n/a" if tone is None else "Bullish" if tone > 0.15 else "Bearish" if tone < -0.15 else "Mixed / Neutral"),
        "sources_ok": sorted(set(sources_ok)),
        "sources_failed": sorted(set(sources_failed)),
    }


# --------------------------------------------------------------------------- #
# Stocktwits retail sentiment
# --------------------------------------------------------------------------- #
def fetch_stocktwits(symbols) -> dict:
    results = []
    if requests is None:
        return {"available": False, "symbols": [], "note": "requests not installed", "bullish": 0, "bearish": 0}

    def one(sym):
        url = f"https://api.stocktwits.com/api/2/streams/symbol/{sym}.json"
        try:
            rr = requests.get(url, headers=UA, timeout=6)
            if rr.status_code != 200:
                return {"symbol": sym, "ok": False, "error": f"HTTP {rr.status_code}"}
            j = rr.json()
            msgs = j.get("messages", []) or []
            bull = bear = 0
            samples = []
            for msg in msgs:
                s = ((msg.get("entities") or {}).get("sentiment") or {})
                basic = s.get("basic") if isinstance(s, dict) else None
                if basic == "Bullish":
                    bull += 1
                elif basic == "Bearish":
                    bear += 1
                if basic and len(samples) < 2:
                    samples.append({"tone": basic, "text": re.sub(r"\s+", " ", msg.get("body", ""))[:160]})
            tagged = bull + bear
            info = j.get("symbol", {}) or {}
            return {
                "symbol": sym, "ok": True, "messages": len(msgs), "bullish": bull, "bearish": bear,
                "tagged": tagged, "untagged": len(msgs) - tagged,
                "bullish_pct": (bull / tagged * 100.0) if tagged else None,
                "watchers": info.get("watchlist_count"),
                "samples": samples,
                "url": f"https://stocktwits.com/symbol/{sym}",
            }
        except Exception as exc:
            return {"symbol": sym, "ok": False, "error": type(exc).__name__}

    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(one, symbols))
    except Exception:
        results = []
    ok = [x for x in results if x.get("ok")]
    bull = sum(x["bullish"] for x in ok)
    bear = sum(x["bearish"] for x in ok)
    tagged = bull + bear
    return {
        "available": bool(ok) and tagged > 0,
        "symbols": results,
        "fetched": len(ok),
        "requested": len(symbols),
        "bullish": bull, "bearish": bear, "tagged": tagged,
        "bullish_pct": (bull / tagged * 100.0) if tagged else None,
        "note": "" if ok else "Stocktwits unavailable (blocked, rate-limited or offline)",
    }


# --------------------------------------------------------------------------- #
# Direction score
# --------------------------------------------------------------------------- #
def build_score(macro, full, opening, post, tech, news, retail) -> dict:
    comps = []

    def add(name, weight, score, detail):
        comps.append({"component": name, "weight": weight,
                      "score": None if score is None else round(clamp(score), 1), "detail": detail})

    idx = [m["change_pct"] for m in macro if m["symbol"] in ("SPY", "QQQ", "DIA", "IWM") and is_num(m["change_pct"])]
    if idx:
        avg = sum(idx) / len(idx)
        add("Index momentum (SPY/QQQ/DIA/IWM)", 15, 50 + avg / 1.5 * 50, f"avg change {fmt_pct(avg)}")
    else:
        add("Index momentum (SPY/QQQ/DIA/IWM)", 15, None, "unavailable")

    vix = next((m for m in macro if m["symbol"] == "^VIX"), None)
    if vix and is_num(vix["price"]):
        v = vix["price"]
        base = 80 if v < 15 else 65 if v < 20 else 40 if v < 25 else 25 if v < 30 else 10
        adj = 0
        if is_num(vix["change_pct"]):
            adj = -10 if vix["change_pct"] > 5 else 5 if vix["change_pct"] < -5 else 0
        add("VIX regime", 10, base + adj, f"VIX {v:.2f} ({fmt_pct(vix['change_pct'])}), {vix['regime']}")
    else:
        add("VIX regime", 10, None, "unavailable")

    if full.get("counted"):
        a, w = full["advancing_pct"], full.get("advancing_weight_pct")
        s = a if w is None else 0.5 * a + 0.5 * w
        add("Full-day breadth", 20, s,
            f"{full['advancing']} adv / {full['declining']} dec, weight-adj adv {fmt_pct(w, 1, False)}")
    else:
        add("Full-day breadth", 20, None, "unavailable")

    parts, labels = [], []
    if opening.get("counted"):
        parts.append(opening["advancing_pct"])
        labels.append(f"opening hr {opening['advancing']}/{opening['counted']} adv")
    if post.get("counted"):
        parts.append(post["advancing_pct"])
        labels.append(f"post-window {post['advancing']}/{post['counted']} adv")
    add("Intraday windows (opening hour + post)", 10, (sum(parts) / len(parts)) if parts else None,
        ", ".join(labels) or "unavailable")

    for key, name, wt in (("m30", "30-minute strength", 15), ("h4", "4-hour strength", 15)):
        t = tech[key]
        add(name, wt, t["bull_pct"], f"{t['bull']} of {t['counted']} bullish ({fmt_pct(t['bull_pct'], 0, False)})"
            if t["counted"] else "unavailable")

    d = tech["daily"]
    if d["counted20"] or d["counted50"]:
        vals = [x for x in (d["above20_pct"], d["above50_pct"]) if is_num(x)]
        add("Daily trend (above 20/50-day SMA)", 5, sum(vals) / len(vals),
            f"{d['above20']}/{d['counted20']} > 20-SMA, {d['above50']}/{d['counted50']} > 50-SMA")
    else:
        add("Daily trend (above 20/50-day SMA)", 5, None, "unavailable")

    if news.get("available") and is_num(news.get("tone")):
        add("News headline tone", 5, 50 + news["tone"] * 50,
            f"{news['bullish']} bullish / {news['bearish']} bearish / {news['neutral']} neutral headlines")
    else:
        add("News headline tone", 5, None, "skipped" if news.get("skipped") else "unavailable")

    if retail.get("available") and is_num(retail.get("bullish_pct")):
        add("Retail sentiment (Stocktwits)", 5, retail["bullish_pct"],
            f"{retail['bullish']} bullish vs {retail['bearish']} bearish tagged posts "
            f"({fmt_pct(retail['bullish_pct'], 0, False)} bullish)")
    else:
        add("Retail sentiment (Stocktwits)", 5, None, "skipped" if retail.get("skipped") else "unavailable")

    avail = [c for c in comps if c["score"] is not None]
    wsum = sum(c["weight"] for c in avail)
    total = sum(c["weight"] * c["score"] for c in avail) / wsum if wsum else 50.0
    for c in comps:
        c["contribution"] = round(c["weight"] * c["score"] / wsum, 2) if (c["score"] is not None and wsum) else None
        c["effective_weight_pct"] = round(c["weight"] / wsum * 100, 1) if (c["score"] is not None and wsum) else 0.0
    total = round(total, 1)
    if total >= 75:
        verdict = "Strong Bullish"
    elif total >= 60:
        verdict = "Bullish"
    elif total > 40:
        verdict = "Neutral / Choppy"
    elif total > 25:
        verdict = "Bearish"
    else:
        verdict = "Strong Bearish"
    return {
        "score": total, "verdict": verdict, "components": comps,
        "missing": [c["component"] for c in comps if c["score"] is None],
        "scale": "0-25 Strong Bearish | 25-40 Bearish | 40-60 Neutral / Choppy | 60-75 Bullish | 75-100 Strong Bullish",
        "method": "Weighted average of component scores (each 0-100). Weights of unavailable components are redistributed proportionally.",
    }


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def run_analysis(args, tz, mcp: "MCPRouter | None" = None) -> dict:
    cfg = load_watchlist()
    if mcp is None:
        mcp = MCPRouter(Path(args.outdir), probe=not args.no_mcp)
        mcp.check()
    entries, extras, uni_label = resolve_universe(cfg, args.preset, args.tickers)
    index_syms = [e["symbol"] for e in entries]
    all_syms = index_syms + [e["symbol"] for e in extras]
    macro_syms = [m["symbol"] for m in (cfg.get("macro") or MACRO_DEFAULT)]
    now_utc = datetime.now(timezone.utc)

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_intra = ex.submit(download, list(dict.fromkeys(all_syms + ["SPY"])), "10d", "5m", False)
        f_ext = ex.submit(download, macro_syms, "5d", "5m", True)
        f_30 = ex.submit(download, all_syms, "60d", "30m", False)
        f_60 = ex.submit(download, all_syms, "60d", "1h", False)
        f_day = ex.submit(download, list(dict.fromkeys(all_syms + macro_syms)), "1y", "1d", False)
        intra, intra_ext, bars30, bars60, daily = (f.result() for f in (f_intra, f_ext, f_30, f_60, f_day))

    if "SPY" not in intra:
        raise RuntimeError("Could not download intraday data for SPY from Yahoo Finance. "
                           "Check your internet connection and try again.")
    session = pick_session(intra["SPY"], now_utc)

    prev = previous_closes(all_syms, session, daily, intra)
    stocks = analyse_stocks(entries, extras, session, prev, intra, bars30, bars60, daily)
    idx_rows = [r for r in stocks if not r["custom"] and r.get("data")]
    missing = [r["symbol"] for r in stocks if not r.get("data")]

    full = breadth_counts([(r["symbol"], r.get("day_pct"), r["weight"]) for r in idx_rows])
    opening = breadth_counts([(r["symbol"], r.get("opening_hour_pct"), r["weight"]) for r in idx_rows])
    post_rows = [r for r in idx_rows if is_num(r.get("post_930_pct"))]
    post = breadth_counts([(r["symbol"], r.get("post_930_pct"), r["weight"]) for r in post_rows])
    post["started"] = bool(post_rows)

    def decl_list(key, rows):
        dd = [r for r in rows if is_num(r.get(key)) and r[key] < 0]
        dd.sort(key=lambda r: r[key])
        return [{"symbol": r["symbol"], "name": r["name"], "pct": r[key], "weight": r["weight"]} for r in dd]

    def adv_list(key, rows):
        aa = [r for r in rows if is_num(r.get(key)) and r[key] > 0]
        aa.sort(key=lambda r: -r[key])
        return [{"symbol": r["symbol"], "name": r["name"], "pct": r[key], "weight": r["weight"]} for r in aa]

    opening["decliners"] = decl_list("opening_hour_pct", idx_rows)
    opening["advancers"] = adv_list("opening_hour_pct", idx_rows)
    post["decliners"] = decl_list("post_930_pct", post_rows)
    full["decliners"] = decl_list("day_pct", idx_rows)
    full["advancers"] = adv_list("day_pct", idx_rows)
    post["green_to_red"] = [{"symbol": r["symbol"], "at_930ct_pct": r["opening_hour_vs_prev_pct"], "day_pct": r["day_pct"]}
                            for r in post_rows if r.get("flip") == "Green→Red"]
    post["red_to_green"] = [{"symbol": r["symbol"], "at_930ct_pct": r["opening_hour_vs_prev_pct"], "day_pct": r["day_pct"]}
                            for r in post_rows if r.get("flip") == "Red→Green"]

    def tech_summary(key):
        vals = [r for r in idx_rows if r.get(key, {}).get("bull") is not None]
        bull = [r for r in vals if r[key]["bull"]]
        ranked = sorted(vals, key=lambda r: r[key]["score"], reverse=True)

        def pack(r):
            return {"symbol": r["symbol"], "rsi": r[key]["rsi"], "dist_pct": r[key].get("dist_pct"), "bull": r[key]["bull"]}
        return {
            "counted": len(vals), "bull": len(bull), "not_bull": len(vals) - len(bull),
            "bull_pct": (len(bull) / len(vals) * 100.0) if vals else None,
            "above_ema": sum(1 for r in vals if r[key].get("above")),
            "rsi_above_50": sum(1 for r in vals if is_num(r[key].get("rsi")) and r[key]["rsi"] > 50),
            "bull_list": [r["symbol"] for r in bull],
            "strongest": [pack(r) for r in ranked[:5]],
            "weakest": [pack(r) for r in ranked[::-1][:5]],
        }

    d20 = [r for r in idx_rows if r.get("daily", {}).get("above20") is not None]
    d50 = [r for r in idx_rows if r.get("daily", {}).get("above50") is not None]
    tech = {
        "m30": tech_summary("m30"),
        "h4": tech_summary("h4"),
        "daily": {
            "counted20": len(d20), "above20": sum(1 for r in d20 if r["daily"]["above20"]),
            "counted50": len(d50), "above50": sum(1 for r in d50 if r["daily"]["above50"]),
        },
    }
    tech["daily"]["above20_pct"] = tech["daily"]["above20"] / len(d20) * 100 if d20 else None
    tech["daily"]["above50_pct"] = tech["daily"]["above50"] / len(d50) * 100 if d50 else None

    macro = build_macro(cfg, session, daily, intra_ext, tz)

    movers = [x["symbol"] for x in (full["advancers"][:2] + full["decliners"][:2])]
    if args.no_sentiment:
        news = {"available": False, "headlines": [], "count": 0, "bullish": 0, "bearish": 0, "neutral": 0,
                "tone": None, "tone_label": "skipped", "sources_ok": [], "sources_failed": [], "skipped": True}
        retail = {"available": False, "symbols": [], "note": "skipped (--no-sentiment)", "bullish": 0, "bearish": 0,
                  "skipped": True}
        mcp.record_builtin("news", "skipped (--no-sentiment)", detail="skipped by --no-sentiment")
        mcp.record_builtin("sentiment", "skipped (--no-sentiment)", detail="skipped by --no-sentiment")
    else:
        sent = [s.upper() for s in cfg.get("sentiment_tickers", ["SPY", "QQQ", "NVDA", "AAPL", "TSLA"])
                if isinstance(s, str)]
        sent += [e["symbol"] for e in extras]
        sent = list(dict.fromkeys(sent))
        with ThreadPoolExecutor(max_workers=2) as ex:
            fn = ex.submit(fetch_news, movers, tz)
            fs = ex.submit(fetch_stocktwits, sent)
            news, retail = fn.result(), fs.result()
        # MCP routing for news: use MCP headlines only if a mapped tool returned usable data
        try:
            payload, srv, notes = mcp.fetch("news", {"query": "stock market today"})
        except Exception as exc:
            payload, srv, notes = None, None, [f"MCP news routing error: {type(exc).__name__}"]
        if payload and payload.get("items"):
            extra = []
            for it in payload["items"][:25]:
                sc_, lab = score_headline(it["title"])
                extra.append({"title": it["title"], "link": it.get("link", ""), "source": it.get("source") or srv,
                              "published_local": "", "tone_score": sc_, "tone": lab})
            merged, seen_t = [], set()
            for it in extra + news.get("headlines", []):
                k = re.sub(r"[^a-z0-9]", "", it["title"].lower())[:80]
                if k and k not in seen_t:
                    seen_t.add(k)
                    merged.append(it)
            news["headlines"] = merged[:25]
            news["count"] = len(news["headlines"])
            news["bullish"] = sum(1 for i in news["headlines"] if i["tone_score"] > 0)
            news["bearish"] = sum(1 for i in news["headlines"] if i["tone_score"] < 0)
            news["neutral"] = news["count"] - news["bullish"] - news["bearish"]
            news["available"] = news["count"] > 0
            t_ = ((news["bullish"] - news["bearish"]) / news["count"]) if news["count"] else None
            news["tone"] = t_
            news["tone_label"] = ("n/a" if t_ is None else "Bullish" if t_ > 0.15 else "Bearish" if t_ < -0.15
                                  else "Mixed / Neutral")
            mcp.record_mcp("news", srv, notes + ["MCP headlines merged with built-in headlines"])
        else:
            mcp.record_builtin("news", MCP_BUILTIN["news"] if news.get("available") else "unavailable", notes)
        try:
            payload, srv, notes = mcp.fetch("sentiment", {"symbols": sent})
        except Exception as exc:
            payload, srv, notes = None, None, [f"MCP sentiment routing error: {type(exc).__name__}"]
        if payload and payload.get("symbols"):
            rows = payload["symbols"]
            bull = sum(x["bullish"] for x in rows)
            bear = sum(x["bearish"] for x in rows)
            tagged = bull + bear
            retail = {"available": tagged > 0, "symbols": rows, "fetched": len(rows), "requested": len(rows),
                      "bullish": bull, "bearish": bear, "tagged": tagged,
                      "bullish_pct": (bull / tagged * 100.0) if tagged else None, "note": ""}
            mcp.record_mcp("sentiment", srv, notes)
        else:
            mcp.record_builtin("sentiment", MCP_BUILTIN["sentiment"] if retail.get("available")
                               else "unavailable (Stocktwits blocked/offline)", notes)

    try:
        payload, srv, notes = mcp.fetch("technicals", {"symbols": ["SPY", "QQQ", "DIA", "IWM"] + list(all_syms)})
    except Exception as exc:
        payload, srv, notes = None, None, [f"MCP technicals routing error: {type(exc).__name__}"]
    if payload and payload.get("quotes"):
        mcp.chart_quotes = {"server": srv, "quotes": payload["quotes"]}
        mcp.record_mcp("technicals", srv, notes + [
            "MCP quotes: " + ", ".join("%s %s (%s)" % (k, fmt_px(v.get("price")), fmt_pct(v.get("change_pct")))
                                      for k, v in payload["quotes"].items()),
            "breadth windows & indicators still computed from Yahoo intraday bars"])
    else:
        mcp.record_builtin("technicals", MCP_BUILTIN["technicals"], notes)

    score = build_score(macro, full, opening, post, tech, news, retail)

    sd = session["date"]
    tz_open = datetime(sd.year, sd.month, sd.day, 9, 30, tzinfo=MARKET_TZ).astimezone(tz)
    tz_oh_end = datetime(sd.year, sd.month, sd.day, 10, 30, tzinfo=MARKET_TZ).astimezone(tz)
    last_end_local = session["last_end"].tz_convert(tz)
    open_lbl = fmt_clock(tz_open)
    oh_end_lbl = fmt_clock(tz_oh_end)
    asof_lbl = fmt_clock(last_end_local.to_pydatetime())
    status = "in progress" if session["in_progress"] else "completed"
    today = session["today_et"]
    if session["fallback"]:
        if today.weekday() >= 5:
            why = "weekend"
        elif (today - sd).days > 1 or today.weekday() < 5:
            why = "market holiday, or today's session has not started yet"
        else:
            why = "today's session has not started yet"
        session_note = (f"Today ({today.strftime('%a %b %d, %Y')}) has no regular-session bars yet "
                        f"({why}); showing the most recent {status} session.")
    elif session["in_progress"]:
        session_note = "Today's session is in progress; figures are live as of the latest bar."
    else:
        session_note = "Today's session is completed."
    if session["early_close"]:
        session_note += " Early-close session."
    last_end_min = session["last_end"].hour * 60 + session["last_end"].minute
    opening_partial = session["in_progress"] and last_end_min <= OPEN_HOUR_END

    now_local = datetime.now(tz)
    labels = {
        "session_date": sd.isoformat(),
        "session_date_long": sd.strftime("%A, %b %d, %Y"),
        "session_status": status,
        "session_note": session_note,
        "fallback_to_previous_session": session["fallback"],
        "as_of": asof_lbl,
        "opening_window": f"{open_lbl} – {oh_end_lbl}" + (" (partial, still forming)" if opening_partial else ""),
        "post_window": (f"{oh_end_lbl} – {asof_lbl}" if post["started"] else f"{oh_end_lbl} – not started yet"),
        "tz": str(tz),
        "generated": now_local.strftime("%a %b %d, %Y ") + fmt_clock(now_local),
    }

    return {
        "utility": "Morning Market Direction Utility", "version": VERSION,
        "universe": {"label": uni_label, "index_movers": index_syms,
                     "custom_tickers": [e["symbol"] for e in extras], "missing_data": missing,
                     "analysed": len(idx_rows)},
        "labels": labels,
        "score": score,
        "macro": macro,
        "breadth": {"full_day": full, "opening_hour": opening, "post_930": post},
        "technicals": tech,
        "news": news,
        "retail_sentiment": retail,
        "stocks": stocks,
        "sources": {**mcp.summary(), "mcp_chart_quotes": getattr(mcp, "chart_quotes", None)},
    }


# --------------------------------------------------------------------------- #
# Terminal output
# --------------------------------------------------------------------------- #
def color_for(x):
    if not is_num(x):
        return ""
    return "green" if x > 0 else ("red" if x < 0 else "")


def verdict_color(v):
    return {"Strong Bullish": "bold green", "Bullish": "green", "Neutral / Choppy": "yellow",
            "Bearish": "red", "Strong Bearish": "bold red"}.get(v, "white")


def _yn(x):
    return "-" if x is None else ("Yes" if x else "No")


def print_rich(res: dict):
    con = Console()
    L = res["labels"]
    sc = res["score"]
    uni = res["universe"]
    head = Text()
    head.append("MORNING MARKET DIRECTION  ", style="bold cyan")
    head.append(f"Session: {L['session_date_long']} ({L['session_status']}, as of {L['as_of']})\n", style="bold")
    head.append(L["session_note"] + "\n", style="dim")
    head.append(f"Universe: {uni['label']} ({uni['analysed']} index movers analysed)")
    if uni["custom_tickers"]:
        head.append(f" + custom: {', '.join(uni['custom_tickers'])}", style="dim")
    if uni["missing_data"]:
        head.append(f" | no data: {', '.join(uni['missing_data'])}", style="yellow")
    head.append(f"\nGenerated: {L['generated']} | times in {L['tz']}", style="dim")
    con.print(Panel(head, box=box.ROUNDED))

    vc = verdict_color(sc["verdict"])
    v = Text()
    v.append(f"{sc['score']:.1f} / 100   ", style="bold")
    v.append(sc["verdict"], style=vc)
    v.append(f"\n{sc['scale']}", style="dim")
    con.print(Panel(v, title="Market Direction Score", border_style=vc.split()[-1]))

    t = Table(title="Score Breakdown", box=box.SIMPLE_HEAVY)
    t.add_column("Component")
    t.add_column("Weight", justify="right")
    t.add_column("Score", justify="right")
    t.add_column("Detail", style="dim")
    for c in sc["components"]:
        s = c["score"]
        st = "dim" if s is None else ("green" if s >= 60 else "red" if s <= 40 else "yellow")
        t.add_row(c["component"], f"{c['weight']}%", Text("n/a" if s is None else f"{s:.1f}", style=st), c["detail"])
    con.print(t)

    t = Table(title="Macro & Index Snapshot", box=box.SIMPLE_HEAVY)
    for col, j in (("Symbol", "left"), ("Name", "left"), ("Price", "right"), ("Change", "right"), ("Regime", "left"),
                   ("As of", "left")):
        t.add_column(col, justify=j)
    for m in res["macro"]:
        c = m["change_pct"]
        st = color_for(-c if (m["symbol"] == "^VIX" and is_num(c)) else c)
        t.add_row(m["symbol"], m["name"], fmt_px(m["price"], 3 if m["symbol"] in ("^TNX", "DX-Y.NYB") else 2),
                  Text(fmt_pct(c), style=st), m["regime"], f"{m['as_of']} ({m['basis']})")
    con.print(t)

    b = res["breadth"]
    t = Table(title="Market Breadth (index movers)", box=box.SIMPLE_HEAVY)
    t.add_column("Window")
    for col in ("Advancing", "Declining", "Unchanged", "Adv %", "Dec %", "Weight-adj Adv %"):
        t.add_column(col, justify="right")
    for name, key in ((f"Full day (prev close -> {L['as_of']})", "full_day"),
                      (f"Opening hour {L['opening_window']}", "opening_hour"),
                      (f"Post {L['post_window']}", "post_930")):
        x = b[key]
        if key == "post_930" and not x.get("started"):
            t.add_row(name, "-", "-", "-", "-", "-", "-")
            continue
        t.add_row(name, Text(str(x["advancing"]), style="green"), Text(str(x["declining"]), style="red"),
                  str(x["unchanged"]), fmt_pct(x["advancing_pct"], 0, False), fmt_pct(x["declining_pct"], 0, False),
                  fmt_pct(x["advancing_weight_pct"], 0, False))
    con.print(t)

    def lst(items, n=20):
        s = ", ".join(f"{i['symbol']} {fmt_pct(i['pct'])}" for i in items[:n])
        if len(items) > n:
            s += f", ... (+{len(items) - n} more)"
        return s or "none"

    oh_end = L["opening_window"].split("–")[-1].replace("(partial, still forming)", "").strip()
    con.print(Text.assemble((f"Declining in opening hour ({L['opening_window']}): ", "bold"),
                            (lst(b["opening_hour"]["decliners"]), "red")))
    if b["post_930"].get("started"):
        con.print(Text.assemble((f"Declining after {oh_end} ({L['post_window']}): ", "bold"),
                                (lst(b["post_930"]["decliners"]), "red")))
        g2r = ", ".join(f"{i['symbol']} ({fmt_pct(i['at_930ct_pct'])} -> {fmt_pct(i['day_pct'])})"
                        for i in b["post_930"]["green_to_red"]) or "none"
        r2g = ", ".join(f"{i['symbol']} ({fmt_pct(i['at_930ct_pct'])} -> {fmt_pct(i['day_pct'])})"
                        for i in b["post_930"]["red_to_green"]) or "none"
        con.print(Text.assemble((f"Flipped Green->Red after {oh_end}: ", "bold"), (g2r, "red")))
        con.print(Text.assemble((f"Flipped Red->Green after {oh_end}: ", "bold"), (r2g, "green")))

    tc = res["technicals"]
    t = Table(title='Multi-Timeframe Technical Strength ("doing well")', box=box.SIMPLE_HEAVY)
    t.add_column("Timeframe")
    t.add_column("Bullish", justify="right")
    t.add_column("%", justify="right")
    t.add_column("Strongest", style="green")
    t.add_column("Weakest", style="red")
    for name, key in (("30-minute (close > EMA20 & RSI14 > 50)", "m30"), ("4-hour (close > EMA20 & RSI14 > 50)", "h4")):
        x = tc[key]
        t.add_row(name, f"{x['bull']} / {x['counted']}", fmt_pct(x["bull_pct"], 0, False),
                  ", ".join(i["symbol"] for i in x["strongest"]), ", ".join(i["symbol"] for i in x["weakest"]))
    d = tc["daily"]
    t.add_row("Daily above 20-day SMA", f"{d['above20']} / {d['counted20']}", fmt_pct(d["above20_pct"], 0, False), "", "")
    t.add_row("Daily above 50-day SMA", f"{d['above50']} / {d['counted50']}", fmt_pct(d["above50_pct"], 0, False), "", "")
    con.print(t)

    n = res["news"]
    if n.get("skipped"):
        con.print("[dim]News & sentiment skipped (--no-sentiment).[/dim]")
    else:
        t = Table(title=f"News Headlines - tone: {n['tone_label']} ({n['bullish']} bull / {n['bearish']} bear / "
                        f"{n['neutral']} neutral)", box=box.SIMPLE_HEAVY)
        t.add_column("Tone")
        t.add_column("Headline", overflow="fold")
        t.add_column("Source", style="dim")
        t.add_column("Published", style="dim")
        for hd in n["headlines"][:10]:
            st = "green" if hd["tone_score"] > 0 else "red" if hd["tone_score"] < 0 else "dim"
            title = Text(hd["title"], style=st)
            if hd.get("link"):
                title.stylize(f"link {hd['link']}")
            t.add_row(hd["tone"], title, hd["source"], hd["published_local"])
        if not n["headlines"]:
            t.add_row("-", "No headlines fetched (offline or sources unavailable)", "", "")
        con.print(t)

        rr = res["retail_sentiment"]
        sub = (f" - {fmt_pct(rr['bullish_pct'], 0, False)} bullish of tagged posts" if rr.get("available")
               else f" - {rr.get('note') or 'no tagged posts'}")
        t = Table(title="Retail Sentiment (Stocktwits)" + sub, box=box.SIMPLE_HEAVY)
        for col in ("Symbol", "Msgs", "Bullish", "Bearish", "Untagged", "Bull %"):
            t.add_column(col, justify="right" if col != "Symbol" else "left")
        for s in rr.get("symbols", []):
            if s.get("ok"):
                t.add_row(s["symbol"], str(s["messages"]), Text(str(s["bullish"]), style="green"),
                          Text(str(s["bearish"]), style="red"), str(s["untagged"]), fmt_pct(s["bullish_pct"], 0, False))
            else:
                t.add_row(s["symbol"], "-", "-", "-", "-", f"n/a ({s.get('error', '')})")
        con.print(t)

    t = Table(title="Index Movers", box=box.SIMPLE)
    cols = [("Symbol", "left"), ("Wt%", "right"), ("Last", "right"), ("Day %", "right"), ("Open hr %", "right"),
            ("Post %", "right"), ("Flip", "left"), ("30m RSI", "right"), ("30m", "center"), ("4H RSI", "right"),
            ("4H", "center"), (">20D", "center"), (">50D", "center")]
    for c, j in cols:
        t.add_column(c, justify=j)
    for rr in res["stocks"]:
        tag = "*" if rr["custom"] else ""
        if not rr.get("data"):
            t.add_row(rr["symbol"] + tag, *(["n/a"] * 12), style="dim")
            continue
        m30, h4, dd = rr["m30"], rr["h4"], rr["daily"]
        t.add_row(
            rr["symbol"] + tag,
            "-" if rr["custom"] else f"{rr['weight']:.1f}",
            fmt_px(rr["last"]),
            Text(fmt_pct(rr["day_pct"]), style=color_for(rr["day_pct"])),
            Text(fmt_pct(rr["opening_hour_pct"]), style=color_for(rr["opening_hour_pct"])),
            Text(fmt_pct(rr["post_930_pct"]), style=color_for(rr["post_930_pct"])),
            Text(rr.get("flip", "").replace("→", "->"), style="red" if rr.get("flip") == "Green→Red" else "green"),
            fmt_px(m30.get("rsi"), 1), Text(_yn(m30.get("bull")), style="green" if m30.get("bull") else "red"),
            fmt_px(h4.get("rsi"), 1), Text(_yn(h4.get("bull")), style="green" if h4.get("bull") else "red"),
            _yn(dd.get("above20")), _yn(dd.get("above50")),
        )
    con.print(t)
    if uni["custom_tickers"]:
        con.print("[dim]* custom ticker: tracked but not counted in index breadth.[/dim]")


def print_plain(res: dict):
    L, sc, b, tc = res["labels"], res["score"], res["breadth"], res["technicals"]
    line = "=" * 78
    print(line)
    print(f"MORNING MARKET DIRECTION | Session: {L['session_date_long']} ({L['session_status']}, as of {L['as_of']})")
    print(L["session_note"])
    print(f"Universe: {res['universe']['label']} ({res['universe']['analysed']} index movers) | Generated {L['generated']}")
    print(line)
    print(f"DIRECTION SCORE: {sc['score']:.1f}/100  ->  {sc['verdict']}")
    for c in sc["components"]:
        sv = "n/a" if c["score"] is None else format(c["score"], ".1f")
        print(f"  {c['component']:<42} w={c['weight']:>2}%  score={sv:>5}  {c['detail']}")
    print("\nMACRO & INDICES")
    for m in res["macro"]:
        print(f"  {m['symbol']:<10} {fmt_px(m['price']):>12} {fmt_pct(m['change_pct']):>8}  {m['regime']}")
    print("\nBREADTH")
    for name, key in (("Full day", "full_day"), (f"Opening {L['opening_window']}", "opening_hour"),
                      (f"Post {L['post_window']}", "post_930")):
        x = b[key]
        print(f"  {name:<40} adv {x['advancing']:>3}  dec {x['declining']:>3}  unch {x['unchanged']:>2}  "
              f"adv% {fmt_pct(x['advancing_pct'], 0, False)}  wt-adv% {fmt_pct(x['advancing_weight_pct'], 0, False)}")
    print("  Opening-hour decliners: " + (", ".join(f"{i['symbol']} {fmt_pct(i['pct'])}" for i in b["opening_hour"]["decliners"]) or "none"))
    print("  Post-window decliners:  " + (", ".join(f"{i['symbol']} {fmt_pct(i['pct'])}" for i in b["post_930"]["decliners"]) or "none"))
    print("  Green->Red: " + (", ".join(i["symbol"] for i in b["post_930"]["green_to_red"]) or "none")
          + " | Red->Green: " + (", ".join(i["symbol"] for i in b["post_930"]["red_to_green"]) or "none"))
    print("\nTECHNICALS")
    print(f"  30m bullish: {tc['m30']['bull']}/{tc['m30']['counted']}   4H bullish: {tc['h4']['bull']}/{tc['h4']['counted']}   "
          f">20D SMA: {tc['daily']['above20']}/{tc['daily']['counted20']}   >50D SMA: {tc['daily']['above50']}/{tc['daily']['counted50']}")
    n = res["news"]
    if not n.get("skipped"):
        print(f"\nNEWS tone: {n['tone_label']}")
        for hd in n["headlines"][:8]:
            print(f"  [{hd['tone']:<7}] {hd['title']}  {hd.get('link', '')}")
        rr = res["retail_sentiment"]
        print("\nSTOCKTWITS: " + (f"{fmt_pct(rr['bullish_pct'], 0, False)} bullish ({rr['bullish']} bull / {rr['bearish']} bear tagged)"
                                  if rr.get("available") else (rr.get("note") or "no tagged posts")))
    print("\nSTOCKS")
    print(f"  {'Sym':<7}{'Last':>10}{'Day%':>9}{'OpenHr%':>9}{'Post%':>9}  Flip")
    for rr in res["stocks"]:
        if rr.get("data"):
            print(f"  {rr['symbol']:<7}{fmt_px(rr['last']):>10}{fmt_pct(rr['day_pct']):>9}{fmt_pct(rr['opening_hour_pct']):>9}"
                  f"{fmt_pct(rr['post_930_pct']):>9}  {rr.get('flip', '')}")


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
def json_safe(o):
    if isinstance(o, dict):
        return {str(k): json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not math.isfinite(float(o)) else round(float(o), 4)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.isoformat()
    return o


def export_csv(res, path: Path):
    cols = ["symbol", "name", "custom", "weight", "prev_close", "open", "high", "low", "price_at_930ct", "last",
            "gap_pct", "day_pct", "opening_hour_pct", "opening_hour_vs_prev_pct", "post_930_pct", "flip",
            "m30_close", "m30_ema20", "m30_rsi14", "m30_bullish", "h4_close", "h4_ema20", "h4_rsi14", "h4_bullish",
            "daily_sma20", "daily_sma50", "above_sma20", "above_sma50"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["session_date"] + cols)
        for r in res["stocks"]:
            m30, h4, d = r.get("m30") or {}, r.get("h4") or {}, r.get("daily") or {}
            vals = {k: r.get(k) for k in cols}
            vals.update({
                "m30_close": m30.get("close"), "m30_ema20": m30.get("ma"), "m30_rsi14": m30.get("rsi"),
                "m30_bullish": m30.get("bull"),
                "h4_close": h4.get("close"), "h4_ema20": h4.get("ma"), "h4_rsi14": h4.get("rsi"),
                "h4_bullish": h4.get("bull"),
                "daily_sma20": d.get("sma20"), "daily_sma50": d.get("sma50"),
                "above_sma20": d.get("above20"), "above_sma50": d.get("above50"),
            })
            out = [res["labels"]["session_date"]]
            for c in cols:
                v = json_safe(vals.get(c))
                out.append("" if v is None else v)
            w.writerow(out)


def export_json(res, path: Path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(json_safe(res), fh, indent=2, ensure_ascii=False, allow_nan=False)


# --------------------------------------------------------------------------- #
# HTML dashboard
# --------------------------------------------------------------------------- #
def h(x) -> str:
    return html.escape("" if x is None else str(x))


def cls(x) -> str:
    if not is_num(x):
        return "muted"
    return "up" if x > 0 else ("down" if x < 0 else "muted")


def _sources_rows_html(src: dict) -> str:
    rows = ""
    for s in src.get("servers", []):
        st = s.get("status", "")
        stcls = "up" if st in ("ok", "available", "ready") else ("muted" if st == "disabled" else "down")
        limit = s.get("daily_limit")
        usage = f"{s.get('used_today', 0)} / {limit if limit is not None else '∞'}"
        rem = s.get("remaining")
        rows += (f"<tr><td><b>{h(s.get('name'))}</b></td><td class='{stcls}'>{h(st)}</td>"
                 f"<td class='num'>{h(usage)}</td><td class='num'>{'∞' if rem is None else h(rem)}</td>"
                 f"<td class='muted'>{h(', '.join(s.get('capabilities', [])))}</td>"
                 f"<td class='muted'>{h(s.get('detail', ''))}</td></tr>")
    if not rows:
        rows = "<tr><td colspan='6' class='muted'>No MCP servers configured — using built-in free providers.</td></tr>"
    return rows


def export_html(res, path: Path):
    L, sc, b, tc = res["labels"], res["score"], res["breadth"], res["technicals"]
    vclass = {"Strong Bullish": "up", "Bullish": "up", "Neutral / Choppy": "flat",
              "Bearish": "down", "Strong Bearish": "down"}.get(sc["verdict"], "flat")

    comp_rows = ""
    for c in sc["components"]:
        s = c["score"]
        width = 0 if s is None else s
        barcls = "muted" if s is None else ("up" if s >= 60 else "down" if s <= 40 else "flat")
        comp_rows += (f"<tr><td>{h(c['component'])}</td><td class='num'>{c['weight']}%</td>"
                      f"<td class='num'>{'n/a' if s is None else f'{s:.1f}'}</td>"
                      f"<td><div class='bar'><div class='fill {barcls}' style='width:{width:.0f}%'></div></div></td>"
                      f"<td class='muted'>{h(c['detail'])}</td></tr>")

    macro_rows = ""
    for m in res["macro"]:
        c = m["change_pct"]
        cc = cls(-c if (m["symbol"] == "^VIX" and is_num(c)) else c)
        macro_rows += (f"<tr><td><b>{h(m['symbol'])}</b></td><td>{h(m['name'])}</td>"
                       f"<td class='num'>{fmt_px(m['price'], 3 if m['symbol'] in ('^TNX', 'DX-Y.NYB') else 2)}</td>"
                       f"<td class='num {cc}'>{fmt_pct(c)}</td><td>{h(m['regime'])}</td>"
                       f"<td class='muted'>{h(m['as_of'])} · {h(m['basis'])}</td></tr>")

    def breadth_card(title, sub, x, started=True):
        if not started:
            return f"<div class='card'><h3>{h(title)}</h3><div class='muted'>{h(sub)}</div><p class='muted'>Not started yet.</p></div>"
        adv, dec = x["advancing"], x["declining"]
        tot = max(1, adv + dec + x["unchanged"])
        return f"""<div class='card'><h3>{h(title)}</h3><div class='muted small'>{h(sub)}</div>
        <div class='ad'><span class='up big'>{adv}</span><span class='muted'> advancing</span>
        <span class='down big' style='margin-left:14px'>{dec}</span><span class='muted'> declining</span>
        <span class='muted' style='margin-left:14px'>{x['unchanged']} unchanged</span></div>
        <div class='stack'><div class='up-bg' style='width:{adv / tot * 100:.1f}%'></div><div class='flat-bg' style='width:{x["unchanged"] / tot * 100:.1f}%'></div><div class='down-bg' style='width:{dec / tot * 100:.1f}%'></div></div>
        <div class='small'>Advancing {fmt_pct(x['advancing_pct'], 0, False)} · Declining {fmt_pct(x['declining_pct'], 0, False)}</div>
        <div class='small'>Weight-adjusted: <b class='up'>{fmt_pct(x['advancing_weight_pct'], 0, False)}</b> of index weight advancing,
        <b class='down'>{fmt_pct(x['declining_weight_pct'], 0, False)}</b> declining (net {fmt_pct(x['net_weight_pct'], 0)})</div></div>"""

    def chips(items, kind="down"):
        if not items:
            return "<span class='muted'>none</span>"
        return "".join(f"<span class='chip {kind}'>{h(i['symbol'])} <small>{fmt_pct(i['pct'])}</small></span>" for i in items)

    oh, po, fd = b["opening_hour"], b["post_930"], b["full_day"]
    g2r = "".join(f"<span class='chip down'>{h(i['symbol'])} <small>{fmt_pct(i['at_930ct_pct'])} → {fmt_pct(i['day_pct'])}</small></span>"
                  for i in po["green_to_red"]) or "<span class='muted'>none</span>"
    r2g = "".join(f"<span class='chip up'>{h(i['symbol'])} <small>{fmt_pct(i['at_930ct_pct'])} → {fmt_pct(i['day_pct'])}</small></span>"
                  for i in po["red_to_green"]) or "<span class='muted'>none</span>"

    def tech_block(name, x, rule):
        strong = "".join(f"<tr><td>{h(i['symbol'])}</td><td class='num'>{fmt_px(i['rsi'], 1)}</td>"
                         f"<td class='num {cls(i['dist_pct'])}'>{fmt_pct(i['dist_pct'])}</td></tr>" for i in x["strongest"])
        weak = "".join(f"<tr><td>{h(i['symbol'])}</td><td class='num'>{fmt_px(i['rsi'], 1)}</td>"
                       f"<td class='num {cls(i['dist_pct'])}'>{fmt_pct(i['dist_pct'])}</td></tr>" for i in x["weakest"])
        pctv = x["bull_pct"] or 0
        return f"""<div class='card'><h3>{h(name)}</h3><div class='muted small'>{h(rule)}</div>
        <div class='ad'><span class='big {("up" if pctv >= 60 else "down" if pctv <= 40 else "flat")}'>{x['bull']}</span>
        <span class='muted'> of {x['counted']} doing well ({fmt_pct(x['bull_pct'], 0, False)})</span></div>
        <div class='stack'><div class='up-bg' style='width:{pctv:.1f}%'></div><div class='down-bg' style='width:{100 - pctv:.1f}%'></div></div>
        <div class='small muted'>{x['above_ema']} above EMA20 · {x['rsi_above_50']} with RSI &gt; 50</div>
        <div class='grid2'><div><h4 class='up'>Strongest</h4><table><tr><th>Sym</th><th>RSI</th><th>vs EMA20</th></tr>{strong}</table></div>
        <div><h4 class='down'>Weakest</h4><table><tr><th>Sym</th><th>RSI</th><th>vs EMA20</th></tr>{weak}</table></div></div></div>"""

    d = tc["daily"]
    news = res["news"]
    if news.get("skipped"):
        news_html = "<p class='muted'>News &amp; sentiment skipped (--no-sentiment).</p>"
    elif not news.get("available"):
        news_html = "<p class='muted'>No headlines could be fetched (offline or sources unavailable).</p>"
    else:
        lis = ""
        for it in news["headlines"]:
            tcls = "up" if it["tone_score"] > 0 else "down" if it["tone_score"] < 0 else "muted"
            title = h(it["title"])
            if it.get("link"):
                title = f"<a href='{h(it['link'])}' target='_blank' rel='noopener'>{title}</a>"
            lis += (f"<li><span class='tag {tcls}'>{h(it['tone'])}</span> {title}"
                    f"<div class='muted small'>{h(it['source'])}{' · ' + h(it['published_local']) if it['published_local'] else ''}</div></li>")
        news_html = (f"<p>Headline tone: <b>{h(news['tone_label'])}</b> — <span class='up'>{news['bullish']} bullish</span>, "
                     f"<span class='down'>{news['bearish']} bearish</span>, <span class='muted'>{news['neutral']} neutral</span> "
                     f"<span class='muted small'>(sources: {h(', '.join(news['sources_ok']) or 'n/a')})</span></p><ul class='news'>{lis}</ul>")

    r = res["retail_sentiment"]
    if r.get("skipped"):
        retail_html = "<p class='muted'>Skipped (--no-sentiment).</p>"
    else:
        rows = ""
        for s in r.get("symbols", []):
            if s.get("ok"):
                bp = s["bullish_pct"]
                rows += (f"<tr><td><a href='{h(s['url'])}' target='_blank' rel='noopener'><b>${h(s['symbol'])}</b></a></td>"
                         f"<td class='num'>{s['messages']}</td><td class='num up'>{s['bullish']}</td><td class='num down'>{s['bearish']}</td>"
                         f"<td class='num muted'>{s['untagged']}</td><td class='num'>{fmt_pct(bp, 0, False)}</td>"
                         f"<td><div class='stack'><div class='up-bg' style='width:{(bp or 0):.0f}%'></div><div class='down-bg' style='width:{100 - (bp or 0):.0f}%'></div></div></td></tr>")
                for smp in s.get("samples", [])[:1]:
                    rows += f"<tr class='sample'><td></td><td colspan='6' class='muted small'>“{h(smp['text'])}” <i>({h(smp['tone'])})</i></td></tr>"
            else:
                rows += f"<tr><td><b>${h(s['symbol'])}</b></td><td colspan='6' class='muted'>unavailable ({h(s.get('error', ''))})</td></tr>"
        summary = (f"<p>Overall: <b>{fmt_pct(r['bullish_pct'], 0, False)}</b> of tagged posts bullish "
                   f"(<span class='up'>{r['bullish']} bullish</span> vs <span class='down'>{r['bearish']} bearish</span>).</p>"
                   if r.get("available") else f"<p class='muted'>{h(r.get('note') or 'Stocktwits sentiment unavailable.')}</p>")
        retail_html = summary + ("<table><tr><th>Symbol</th><th>Msgs</th><th>Bull</th><th>Bear</th><th>Untagged</th><th>Bull %</th><th>Split</th></tr>"
                                 + rows + "</table>" if rows else "")

    srows = ""
    for s in res["stocks"]:
        sym = h(s["symbol"]) + (" <span class='muted small'>custom</span>" if s["custom"] else "")
        if not s.get("data"):
            srows += f"<tr><td>{sym}</td>" + "<td class='muted'>n/a</td>" * 13 + "</tr>"
            continue
        m30, h4, dd = s["m30"], s["h4"], s["daily"]

        def yn(x):
            return "<span class='muted'>-</span>" if x is None else ("<span class='up'>Yes</span>" if x else "<span class='down'>No</span>")

        def dv(x):
            return "" if not is_num(x) else f"{float(x):.4f}"
        flip = s.get("flip", "")
        fcls = "down" if flip == "Green→Red" else "up" if flip == "Red→Green" else ""
        srows += (
            f"<tr><td data-v='{h(s['symbol'])}'>{sym}</td>"
            f"<td class='num' data-v='{dv(s['weight'])}'>{'-' if s['custom'] else f'{s["weight"]:.2f}'}</td>"
            f"<td class='num' data-v='{dv(s['last'])}'>{fmt_px(s['last'])}</td>"
            f"<td class='num {cls(s['day_pct'])}' data-v='{dv(s['day_pct'])}'>{fmt_pct(s['day_pct'])}</td>"
            f"<td class='num {cls(s['opening_hour_pct'])}' data-v='{dv(s['opening_hour_pct'])}'>{fmt_pct(s['opening_hour_pct'])}</td>"
            f"<td class='num {cls(s['post_930_pct'])}' data-v='{dv(s['post_930_pct'])}'>{fmt_pct(s['post_930_pct'])}</td>"
            f"<td class='{fcls}'>{h(flip)}</td>"
            f"<td class='num' data-v='{dv(m30.get('rsi'))}'>{fmt_px(m30.get('rsi'), 1)}</td><td>{yn(m30.get('bull'))}</td>"
            f"<td class='num' data-v='{dv(h4.get('rsi'))}'>{fmt_px(h4.get('rsi'), 1)}</td><td>{yn(h4.get('bull'))}</td>"
            f"<td>{yn(dd.get('above20'))}</td><td>{yn(dd.get('above50'))}</td>"
            f"<td class='muted'>{h(s['name'])}</td></tr>")

    src = res.get("sources") or {"servers": [], "routing": {}, "plan": {}}
    route_html = ""
    cat_names = {"technicals": "Breadth / Technicals", "news": "News", "sentiment": "Retail sentiment"}
    for cat, label in cat_names.items():
        rt = (src.get("routing") or {}).get(cat) or {}
        route_html += (f"<tr><td>{h(label)}</td><td><b>{h(rt.get('used', 'n/a'))}</b></td>"
                       f"<td class='muted'>{h(rt.get('detail', ''))}</td></tr>")
    ai = res.get("ai_briefing") or {}
    ai_who = "Built-in rule-based briefing" if ai.get("provider", "local") == "local" else \
        f"{ai.get('provider')} ({ai.get('model')})"
    ai_html = (f"<div class='muted small'>Written by: <b>{h(ai_who)}</b></div>"
               f"<pre style='white-space:pre-wrap;font:inherit;margin:8px 0'>{h(ai.get('text', ''))}</pre>"
               + (f"<div class='muted small'>{h(ai.get('note'))}</div>" if ai.get("note") else ""))
    ai_rows = ""
    for a in ai.get("providers", []):
        st = a.get("status", "")
        stcls = "up" if st == "ready" else ("muted" if st in ("disabled", "no_key") else "down")
        lim = a.get("daily_limit")
        ai_rows += (f"<tr><td><b>{h(a.get('name'))}</b></td><td>{h(a.get('model'))}</td><td class='{stcls}'>{h(st)}</td>"
                    f"<td class='num'>{a.get('used_today', 0)} / {'∞' if lim is None else h(lim)}</td>"
                    f"<td class='num'>{'∞' if a.get('remaining') is None else h(a.get('remaining'))}</td>"
                    f"<td class='muted'>{h(a.get('detail'))}</td></tr>")
    if not ai_rows:
        ai_rows = "<tr><td colspan='6' class='muted'>No AI providers configured.</td></tr>"

    sources_html = (f"<table><tr><th>Category</th><th>Source used</th><th>Notes</th></tr>{route_html}</table>"
                    f"<h4>Configured MCP servers</h4><table><tr><th>Server</th><th>Status</th><th class='num'>Used / daily limit</th>"
                    f"<th class='num'>Remaining</th><th>Capabilities</th><th>Detail</th></tr>{_sources_rows_html(src)}</table>"
                    f"<h4>AI providers</h4><table><tr><th>Provider</th><th>Model</th><th>Status</th>"
                    f"<th class='num'>Used / daily limit</th><th class='num'>Remaining</th><th>Detail</th></tr>{ai_rows}</table>"
                    f"<p class='muted small'>Usage day: {h(src.get('usage_date', ''))} ({h(src.get('usage_tz', 'America/Chicago'))}). "
                    f"Daily counters reset automatically at midnight.</p>")

    gauge = sc["score"]
    uni = res["universe"]
    missing_note = f" · no data: {h(', '.join(uni['missing_data']))}" if uni["missing_data"] else ""
    custom_note = (" + custom " + h(", ".join(uni["custom_tickers"]))) if uni["custom_tickers"] else ""
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Morning Market Briefing — {h(L['session_date'])}</title>
<style>
:root{{--bg:#0b0f17;--panel:#121826;--panel2:#182033;--line:#243049;--txt:#e6ebf5;--muted:#8b97ad;--up:#22c55e;--down:#ef4444;--flat:#f59e0b;--accent:#38bdf8}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
header{{padding:22px 28px;border-bottom:1px solid var(--line);background:linear-gradient(90deg,#0f172a,#111c33)}}
h1{{margin:0;font-size:22px}} h2{{font-size:17px;margin:26px 0 10px}} h3{{margin:0 0 4px;font-size:15px}} h4{{margin:10px 0 4px;font-size:13px}}
.muted{{color:var(--muted)}} .small{{font-size:12px}} .up{{color:var(--up)}} .down{{color:var(--down)}} .flat{{color:var(--flat)}}
main{{padding:10px 28px 40px;max-width:1400px;margin:auto}}
nav{{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0 4px;position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:5}}
nav button{{background:var(--panel);color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:7px 14px;cursor:pointer;font-size:13px}}
nav button.active{{border-color:var(--accent);color:var(--accent)}}
section{{display:none}} section.active{{display:block}}
.card{{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;margin:10px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}} .grid2{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
.hero{{display:flex;gap:24px;align-items:center;flex-wrap:wrap}}
.score{{font-size:54px;font-weight:700;line-height:1}} .verdict{{font-size:26px;font-weight:700}}
.gauge{{flex:1;min-width:260px;height:14px;border-radius:7px;background:linear-gradient(90deg,#ef4444,#f59e0b 50%,#22c55e);position:relative}}
.gauge .needle{{position:absolute;top:-5px;width:4px;height:24px;background:#fff;border-radius:2px;left:{gauge:.1f}%}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left}}
th{{color:var(--muted);font-weight:600;cursor:pointer;user-select:none;white-space:nowrap}} td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
tr:hover td{{background:var(--panel2)}} .bar{{background:#1f2a40;border-radius:4px;height:8px;width:140px}} .fill{{height:8px;border-radius:4px}}
.fill.up{{background:var(--up)}} .fill.down{{background:var(--down)}} .fill.flat{{background:var(--flat)}} .fill.muted{{background:#334155}}
.big{{font-size:26px;font-weight:700}} .ad{{margin:8px 0}}
.stack{{display:flex;height:8px;border-radius:4px;overflow:hidden;background:#1f2a40;margin:6px 0;min-width:90px}}
.up-bg{{background:var(--up)}} .down-bg{{background:var(--down)}} .flat-bg{{background:#64748b}}
.chip{{display:inline-block;padding:3px 8px;margin:3px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);font-weight:600}}
.chip.down{{border-color:#7f1d1d}} .chip.up{{border-color:#14532d}} .chip small{{font-weight:400;color:var(--muted)}}
ul.news{{list-style:none;padding:0}} ul.news li{{padding:8px 0;border-bottom:1px solid var(--line)}}
a{{color:#7dd3fc;text-decoration:none}} a:hover{{text-decoration:underline}}
.tag{{display:inline-block;font-size:11px;padding:1px 7px;border-radius:6px;border:1px solid var(--line);margin-right:6px}}
.note{{background:#1c2333;border-left:3px solid var(--accent);padding:8px 12px;border-radius:6px;margin-top:8px}}
input#filter{{background:var(--panel);border:1px solid var(--line);color:var(--txt);padding:6px 10px;border-radius:8px;margin-bottom:8px;width:240px}}
footer{{color:var(--muted);font-size:12px;padding:20px 28px;border-top:1px solid var(--line)}}
</style></head><body>
<header>
<h1>Morning Market Briefing <span class='muted' style='font-weight:400'>· Morning Market Direction Utility</span></h1>
<div>Session analysed: <b>{h(L['session_date_long'])}</b> ({h(L['session_status'])}, as of {h(L['as_of'])}) · Times in {h(L['tz'])}</div>
<div class='note'>{h(L['session_note'])}</div>
<div class='muted small' style='margin-top:6px'>Universe: {h(uni['label'])} — {uni['analysed']} index movers analysed{custom_note}{missing_note} · Generated {h(L['generated'])}</div>
</header>
<main>
<nav>
<button data-t='verdict' class='active'>Verdict</button><button data-t='windows'>Time Windows</button>
<button data-t='tech'>30m / 4H Technicals</button><button data-t='news'>News</button>
<button data-t='retail'>Retail Sentiment</button><button data-t='sources'>AI Brief &amp; Sources</button><button data-t='stocks'>All Stocks</button>
</nav>

<section id='verdict' class='active'>
<div class='card hero'><div><div class='muted small'>MARKET DIRECTION SCORE</div><div class='score {vclass}'>{sc['score']:.1f}<span class='muted' style='font-size:20px'> / 100</span></div></div>
<div class='verdict {vclass}'>{h(sc['verdict'])}</div><div class='gauge'><div class='needle'></div></div></div>
<div class='grid'>
{breadth_card("Full-day breadth", f"Previous close → {L['as_of']}", fd)}
{breadth_card("Opening hour", L['opening_window'], oh)}
{breadth_card("After opening hour", L['post_window'], po, po.get('started'))}
</div>
<h2>Score breakdown</h2>
<div class='card'><table><tr><th>Component</th><th class='num'>Weight</th><th class='num'>Score (0-100)</th><th>Level</th><th>Detail</th></tr>{comp_rows}</table>
<p class='muted small'>{h(sc['method'])}<br>Scale: {h(sc['scale'])}</p></div>
<h2>Macro &amp; index snapshot</h2>
<div class='card'><table><tr><th>Symbol</th><th>Name</th><th class='num'>Price</th><th class='num'>Change</th><th>Regime</th><th>As of</th></tr>{macro_rows}</table></div>
</section>

<section id='windows'>
<div class='grid'>
{breadth_card("Full day", f"Previous close → {L['as_of']}", fd)}
{breadth_card("Opening hour", L['opening_window'] + " · change from session open", oh)}
{breadth_card("Post opening hour", L['post_window'] + " · change from price at end of opening hour", po, po.get('started'))}
</div>
<div class='card'><h3>Declining during the opening hour ({h(L['opening_window'])}) — {len(oh['decliners'])} stocks</h3><div>{chips(oh['decliners'])}</div></div>
<div class='card'><h3>Declining after the opening hour ({h(L['post_window'])}) — {len(po['decliners'])} stocks</h3><div>{chips(po['decliners'])}</div></div>
<div class='grid'>
<div class='card'><h3 class='down'>Flipped Green → Red after the opening hour — {len(po['green_to_red'])}</h3><div class='muted small'>Up vs previous close at the end of the opening hour, down vs previous close now. (% at end of opening hour → % now)</div><div>{g2r}</div></div>
<div class='card'><h3 class='up'>Flipped Red → Green after the opening hour — {len(po['red_to_green'])}</h3><div class='muted small'>Down vs previous close at the end of the opening hour, up vs previous close now.</div><div>{r2g}</div></div>
</div>
<div class='card'><h3>Full-day decliners — {len(fd['decliners'])}</h3><div>{chips(fd['decliners'])}</div>
<h3 style='margin-top:12px'>Full-day advancers — {len(fd['advancers'])}</h3><div>{chips(fd['advancers'], kind='up')}</div></div>
</section>

<section id='tech'>
<div class='grid'>
{tech_block("30-minute chart", tc['m30'], "Doing well = close above 20-period EMA and RSI(14) > 50")}
{tech_block("4-hour chart", tc['h4'], "4-hour regular-session candles (09:30–13:30 & 13:30–16:00 ET) built from 1-hour bars; close above 20-period EMA and RSI(14) > 50")}
</div>
<div class='card'><h3>Daily trend</h3>
<div class='grid2'><div><div class='ad'><span class='big'>{d['above20']}</span> <span class='muted'>of {d['counted20']} above 20-day SMA ({fmt_pct(d['above20_pct'], 0, False)})</span></div>
<div class='stack'><div class='up-bg' style='width:{(d['above20_pct'] or 0):.1f}%'></div><div class='down-bg' style='width:{100 - (d['above20_pct'] or 0):.1f}%'></div></div></div>
<div><div class='ad'><span class='big'>{d['above50']}</span> <span class='muted'>of {d['counted50']} above 50-day SMA ({fmt_pct(d['above50_pct'], 0, False)})</span></div>
<div class='stack'><div class='up-bg' style='width:{(d['above50_pct'] or 0):.1f}%'></div><div class='down-bg' style='width:{100 - (d['above50_pct'] or 0):.1f}%'></div></div></div></div></div>
</section>

<section id='news'><div class='card'><h3>Market &amp; top-mover headlines</h3>{news_html}</div></section>
<section id='retail'><div class='card'><h3>Retail sentiment — Stocktwits</h3>{retail_html}</div></section>
<section id='sources'><div class='card'><h3>AI Morning Briefing</h3>{ai_html}</div><div class='card'><h3>Data Sources &amp; MCP / AI Usage</h3>{sources_html}</div></section>

<section id='stocks'><div class='card'><h3>All stocks</h3><div class='muted small'>Click a column header to sort. Opening-hour % = session open → end of opening hour. Post % = end of opening hour → latest.</div>
<input id='filter' placeholder='Filter symbol or name…' oninput='filt()'>
<table id='stocksTbl'><thead><tr><th>Symbol</th><th class='num'>Weight %</th><th class='num'>Last</th><th class='num'>Day %</th><th class='num'>Opening hr %</th><th class='num'>Post %</th><th>Flip</th><th class='num'>30m RSI</th><th>30m bull</th><th class='num'>4H RSI</th><th>4H bull</th><th>&gt;20D SMA</th><th>&gt;50D SMA</th><th>Name</th></tr></thead>
<tbody>{srows}</tbody></table></div></section>
</main>
<footer>Data from Yahoo Finance (may be delayed), Google News / Yahoo RSS, Stocktwits public streams and any configured MCP servers. Index weights are approximate. For information only — not investment advice.</footer>
<script>
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{{
 document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));
 document.querySelectorAll('main section').forEach(x=>x.classList.remove('active'));
 b.classList.add('active'); document.getElementById(b.dataset.t).classList.add('active');}});
document.querySelectorAll('#stocksTbl th').forEach((th,i)=>{{let asc=true;th.onclick=()=>{{
 const tb=th.closest('table').querySelector('tbody');const rows=[...tb.rows];
 rows.sort((a,b)=>{{const ca=a.cells[i],cb=b.cells[i];
  const va=ca.dataset.v!==undefined?ca.dataset.v:ca.textContent.trim();
  const vb=cb.dataset.v!==undefined?cb.dataset.v:cb.textContent.trim();
  const na=parseFloat(va),nb=parseFloat(vb);
  if(va!==''&&vb!==''&&!isNaN(na)&&!isNaN(nb))return asc?na-nb:nb-na;
  if(va==='')return 1; if(vb==='')return -1;
  return asc?va.localeCompare(vb):vb.localeCompare(va);}});
 asc=!asc;rows.forEach(r=>tb.appendChild(r));}};}});
function filt(){{const q=document.getElementById('filter').value.toLowerCase();
 document.querySelectorAll('#stocksTbl tbody tr').forEach(r=>{{r.style.display=r.textContent.toLowerCase().includes(q)?'':'none';}});}}
</script></body></html>"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(doc)


# --------------------------------------------------------------------------- #
# Sources / AI panels
# --------------------------------------------------------------------------- #
def _lim(x):
    return "unlimited" if x is None else str(x)


def _rem(x):
    return "unlimited" if x is None else str(x)


def print_sources_and_ai(res: dict, plain: bool = False):
    src = res.get("sources") or {}
    ai = res.get("ai_briefing") or {}
    cat_names = {"technicals": "Breadth / Technicals", "news": "News", "sentiment": "Retail sentiment"}
    if HAVE_RICH and not plain:
        con = Console()
        who = "built-in rule-based" if ai.get("provider", "local") == "local" else f"{ai.get('provider')} ({ai.get('model')})"
        body = Text(ai.get("text", ""))
        if ai.get("note"):
            body.append("\n\n" + ai["note"], style="dim")
        con.print(Panel(body, title=f"AI Morning Briefing - {who}", border_style="cyan"))
        t = Table(title=f"Data Sources & MCP Usage (usage day {src.get('usage_date', '')}, resets midnight CT)",
                  box=box.SIMPLE_HEAVY)
        for c in ("MCP Server", "Status", "Used / Limit", "Remaining", "Capabilities", "Detail"):
            t.add_column(c)
        for x in src.get("servers", []):
            st = x.get("status", "")
            stl = "green" if st == "ok" else ("dim" if st in ("disabled", "not_probed") else "red")
            t.add_row(x.get("name", ""), Text(st, style=stl), f"{x.get('used_today', 0)} / {_lim(x.get('daily_limit'))}",
                      _rem(x.get("remaining")), ", ".join(x.get("capabilities", [])), x.get("detail", ""))
        if not src.get("servers"):
            t.add_row("-", "none configured", "", "", "", "using built-in free providers")
        con.print(t)
        t = Table(title="Active Data Routing", box=box.SIMPLE_HEAVY)
        t.add_column("Category")
        t.add_column("Source used")
        t.add_column("Notes", style="dim")
        for cat, label in cat_names.items():
            rt = (src.get("routing") or {}).get(cat) or {}
            t.add_row(label, rt.get("used", "n/a"), rt.get("detail", ""))
        con.print(t)
        t = Table(title="AI Providers", box=box.SIMPLE_HEAVY)
        for c in ("Provider", "Model", "Status", "Used / Limit", "Remaining", "Detail"):
            t.add_column(c)
        for a in ai.get("providers", []):
            st = a.get("status", "")
            stl = "green" if st == "ready" else ("dim" if st in ("disabled", "no_key") else "red")
            t.add_row(a["name"], str(a.get("model")), Text(st, style=stl),
                      f"{a.get('used_today', 0)} / {_lim(a.get('daily_limit'))}", _rem(a.get("remaining")),
                      a.get("detail", ""))
        con.print(t)
        return
    print("\nAI MORNING BRIEFING (" + ("built-in rule-based" if ai.get("provider", "local") == "local"
                                        else str(ai.get("provider"))) + ")")
    print(ai.get("text", ""))
    if ai.get("note"):
        print("  " + ai["note"])
    print("\nDATA SOURCES & MCP USAGE")
    for x in src.get("servers", []):
        print(f"  {x.get('name', ''):<14} {x.get('status', ''):<16} used {x.get('used_today', 0)} / {_lim(x.get('daily_limit'))}"
              f"  remaining {_rem(x.get('remaining'))}  {x.get('detail', '')}")
    for cat, label in cat_names.items():
        rt = (src.get("routing") or {}).get(cat) or {}
        print(f"  {label:<22} -> {rt.get('used', 'n/a')}  ({rt.get('detail', '')})")
    print("AI PROVIDERS")
    for a in ai.get("providers", []):
        print(f"  {a['name']:<12} {a.get('status', ''):<16} used {a.get('used_today', 0)} / {_lim(a.get('daily_limit'))}"
              f"  {a.get('detail', '')}")


def check_providers(args) -> int:
    outdir = Path(args.outdir)
    mcp = MCPRouter(outdir, probe=not args.no_mcp)
    mcp.check()
    ai = AIRouter(outdir)
    src = mcp.summary()
    ais = ai.statuses()
    if HAVE_RICH and not args.plain:
        con = Console()
        t = Table(title=f"MCP Servers (usage day {src['usage_date']}, America/Chicago)", box=box.SIMPLE_HEAVY)
        for c in ("Server", "Enabled", "Status", "Priority", "Daily limit", "Used today", "Remaining", "Capabilities", "Detail"):
            t.add_column(c)
        for x in src["servers"]:
            t.add_row(x["name"], "yes" if x.get("enabled") else "no", x.get("status", ""), str(x.get("priority", "")),
                      _lim(x.get("daily_limit")), str(x.get("used_today", 0)), _rem(x.get("remaining")),
                      ", ".join(x.get("capabilities", [])), x.get("detail", ""))
        if not src["servers"]:
            t.add_row("-", "", "none configured", "", "", "", "", "", "")
        con.print(t)
        con.print("[bold]Active routing plan[/bold] (in fallback order):")
        for cat, chain in (src.get("plan") or {}).items():
            con.print(f"  {cat:<11}: " + "  ->  ".join(chain))
        t = Table(title="AI Providers", box=box.SIMPLE_HEAVY)
        for c in ("Provider", "Enabled", "Status", "Priority", "Model", "Key env var", "Daily limit", "Used today", "Remaining", "Detail"):
            t.add_column(c)
        for a in ais:
            t.add_row(a["name"], "yes" if a["enabled"] else "no", a["status"], str(a["priority"]), str(a["model"]),
                      a["api_key_env"], _lim(a["daily_limit"]), str(a["used_today"]), _rem(a["remaining"]), a["detail"])
        ready = [a["name"] for a in sorted(ais, key=lambda a: a["priority"]) if a["status"] == "ready"]
        con.print("AI briefing will use: " + (" -> ".join(ready + ["built-in rule-based briefing"])))
        con.print(t)
    else:
        print(f"MCP SERVERS (usage day {src['usage_date']}, America/Chicago)")
        for x in src["servers"]:
            print(f"  {x['name']:<14} enabled={x.get('enabled')} status={x.get('status')} limit={_lim(x.get('daily_limit'))} "
                  f"used={x.get('used_today', 0)} remaining={_rem(x.get('remaining'))} {x.get('detail', '')}")
        for cat, chain in (src.get("plan") or {}).items():
            print(f"  route {cat}: " + " -> ".join(chain))
        print("AI PROVIDERS")
        for a in ais:
            print(f"  {a['name']:<12} enabled={a['enabled']} status={a['status']} model={a['model']} "
                  f"limit={_lim(a['daily_limit'])} used={a['used_today']} remaining={_rem(a['remaining'])} {a['detail']}")
    return 0



# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="morning_brief.py",
        description="Morning Market Direction Utility - breadth, time windows, multi-timeframe technicals, "
                    "news, retail sentiment, MCP/AI provider routing.")
    p.add_argument("--preset", help="Watchlist preset from watchlist.json (top50, nasdaq25, dow30, mag7). Default: default_preset.")
    p.add_argument("--tickers", help="Comma-separated custom tickers, e.g. AAPL,NVDA,MSFT (overrides --preset).")
    p.add_argument("--tz", default="America/Chicago", help="Timezone for time windows and labels (default America/Chicago).")
    p.add_argument("--open", action="store_true", help="Open the HTML dashboard in the default browser.")
    p.add_argument("--no-browser", action="store_true", help="Do not open the browser (overrides --open).")
    p.add_argument("--no-sentiment", action="store_true", help="Skip news and Stocktwits sentiment fetching.")
    p.add_argument("--watch", type=float, metavar="MINUTES", help="Live mode: refresh every MINUTES minutes (Ctrl+C to stop).")
    p.add_argument("--plain", action="store_true", help="Plain-text output (no rich formatting).")
    p.add_argument("--outdir", default=str(REPORTS_DIR), help="Folder for reports (default ./reports).")
    p.add_argument("--check-mcp", action="store_true", help="Show MCP server status, usage and routing plan, then exit.")
    p.add_argument("--check-providers", action="store_true", help="Show MCP server AND AI provider status/quota, then exit.")
    p.add_argument("--no-mcp", action="store_true", help="Do not probe MCP servers (use built-in providers only).")
    p.add_argument("--no-ai", action="store_true", help="Skip AI providers (same as --ai none).")
    p.add_argument("--ai", default="auto", metavar="PROVIDER",
                   help="AI briefing provider: auto (default), none, perplexity, claude, gemini, grok, openai.")
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return p.parse_args(argv)


def open_in_browser(path: Path):
    try:
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            print(f"No graphical display detected; open the dashboard manually: {path}")
            return
        webbrowser.open(path.resolve().as_uri())
    except Exception as exc:
        print(f"Could not open browser ({exc}). Open manually: {path}")


def run_once(args, tz, open_browser: bool) -> int:
    t0 = time.time()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    mcp = MCPRouter(outdir, probe=not args.no_mcp)
    mcp.check()
    res = run_analysis(args, tz, mcp)
    try:
        res["ai_briefing"] = AIRouter(outdir).brief(res, args.ai)
    except Exception as exc:
        res["ai_briefing"] = {"provider": "local", "text": "", "note": f"AI briefing unavailable: {type(exc).__name__}",
                              "providers": [], "attempts": []}
    stamp = res["labels"]["session_date"]
    html_path = outdir / f"{stamp}_morning_brief.html"
    csv_path = outdir / f"{stamp}_stocks.csv"
    json_path = outdir / f"{stamp}_summary.json"
    export_csv(res, csv_path)
    export_json(res, json_path)
    export_html(res, html_path)

    plain = args.plain or not HAVE_RICH
    if not plain:
        print_rich(res)
    else:
        print_plain(res)
    print_sources_and_ai(res, plain=plain)
    print(f"\nReports saved:\n  HTML : {html_path}\n  CSV  : {csv_path}\n  JSON : {json_path}")
    print(f"Done in {time.time() - t0:.1f}s")
    if open_browser:
        open_in_browser(html_path)
    return 0


def main(argv=None) -> int:
    args = parse_args(argv)
    load_dotenv()
    if getattr(args, "no_ai", False):
        args.ai = "none"
    try:
        tz = ZoneInfo(args.tz)
    except (ZoneInfoNotFoundError, ValueError):
        print(f"Unknown timezone '{args.tz}', falling back to America/Chicago.")
        tz = ZoneInfo("America/Chicago")

    if args.check_mcp or args.check_providers:
        try:
            return check_providers(args)
        except Exception as exc:
            print(f"[error] Provider check failed: {exc}")
            return 1

    want_open = args.open and not args.no_browser
    if args.watch and args.watch > 0:
        n = 0
        try:
            while True:
                n += 1
                if n > 1 and HAVE_RICH and not args.plain:
                    Console().clear()
                elif n > 1:
                    print("\n" * 2)
                try:
                    run_once(args, tz, want_open and n == 1)
                except Exception as exc:
                    print(f"[error] Refresh failed: {exc}. Retrying at next interval.")
                nxt = datetime.now(tz) + timedelta(minutes=args.watch)
                print(f"\nWatch mode: next refresh at {fmt_clock(nxt)} (every {args.watch:g} min). Press Ctrl+C to stop.")
                time.sleep(args.watch * 60)
        except KeyboardInterrupt:
            print("\nWatch mode stopped.")
            return 0
    try:
        return run_once(args, tz, want_open)
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130
    except Exception as exc:
        print(f"\n[error] Could not build the morning brief: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
