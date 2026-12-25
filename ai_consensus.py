#!/usr/bin/env python3
"""
AI Consensus Analyzer
=====================
Reads market analyses written by different AI systems (Claude, ChatGPT, Perplexity,
Gemini, Antigravity, Grok, ...), compares them, checks the prices and levels they
cite against real market data, and writes one "Best Possible Plan for Today".

Inputs
  * ai_inputs/YYYY-MM-DD/   (today in America/Chicago) - .txt .md .json .csv .html .pdf
    falls back to files dropped directly in ai_inputs/ when the dated folder is missing/empty
  * reports/YYYY-MM-DD_summary.json from morning_brief.py (quantitative baseline)
  * optional --with-live-ai: fresh takes from every ready AI provider in ai_providers.json

Outputs
  * terminal summary
  * reports/YYYY-MM-DD_consensus.json
  * reports/YYYY-MM-DD_consensus.html  (dark dashboard, opened in the browser by default)
"""
from __future__ import annotations

import argparse
import csv
import html
import io
import json
import logging
import math
import os
import re
import statistics
import sys
import time
import warnings
import webbrowser
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

warnings.filterwarnings("ignore")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
INPUTS_DIR = BASE_DIR / "ai_inputs"
WATCHLIST_FILE = BASE_DIR / "watchlist.json"
LOCAL_TZ = "America/Chicago"

SUPPORTED_EXT = {".txt", ".md", ".markdown", ".json", ".csv", ".html", ".htm", ".pdf"}
MAX_FILE_CHARS = 60000
MAX_TICKERS_CHECKED = 15
PRICE_TOLERANCE_PCT = 5.0     # cited "current price" more than 5% off -> flagged
LEVEL_TOLERANCE_PCT = 3.0     # support above / resistance below price by more than 3% -> flagged
STALE_LEVEL_PCT = 15.0        # support far below / resistance far above price by more than 15% -> stale

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    HAVE_RICH = True
except ImportError:
    HAVE_RICH = False

try:
    from mcp_router import MCPRouter, load_dotenv
except ImportError as exc:  # pragma: no cover
    sys.exit("Missing module (%s). Keep mcp_router.py next to ai_consensus.py." % exc)

try:
    from ai_router import AIRouter, AIError, call_provider
except ImportError as exc:  # pragma: no cover
    sys.exit("Missing module (%s). Keep ai_router.py next to ai_consensus.py." % exc)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def is_num(x) -> bool:
    try:
        return x is not None and not isinstance(x, bool) and math.isfinite(float(x))
    except Exception:
        return False


def fnum(x):
    return float(x) if is_num(x) else None


def fmt_px(x) -> str:
    if not is_num(x):
        return "n/a"
    return "%.2f" % float(x) if abs(float(x)) >= 1 else "%.4f" % float(x)


def fmt_pct(x, signed=True) -> str:
    if not is_num(x):
        return "n/a"
    return (("%+.2f%%" if signed else "%.2f%%") % float(x))


def json_safe(o):
    if isinstance(o, dict):
        return {str(k): json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [json_safe(v) for v in o]
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, Path):
        return str(o)
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            return json_safe(o.item())
        except Exception:
            return str(o)
    return o


def h(x) -> str:
    return html.escape("" if x is None else str(x))


def bias_class(b) -> str:
    b = (b or "").lower()
    if "bull" in b:
        return "up"
    if "bear" in b:
        return "down"
    if "mixed" in b or "neutral" in b:
        return "flat"
    return "muted"


def tz_label(dt: datetime) -> str:
    return dt.strftime("%Z") or "CT"


# --------------------------------------------------------------------------- #
# Ticker knowledge
# --------------------------------------------------------------------------- #
NOT_TICKERS = {
    "AI", "US", "USA", "UK", "EU", "ET", "AM", "PM", "CT", "RSI", "EMA", "SMA", "MACD", "CEO", "CFO", "FED",
    "GDP", "CPI", "PCE", "FOMC", "HTML", "JSON", "PDF", "CSV", "API", "MCP", "USD", "CST", "CDT", "EST", "EDT",
    "PST", "PDT", "EPS", "IPO", "ETF", "ETFS", "YTD", "ATH", "ATL", "EOD", "VWAP", "PP", "ATR", "ADX", "OBV",
    "IV", "PE", "PEG", "YOY", "QOQ", "MOM", "FY", "SEC", "NYSE", "OTC", "FX", "BTC", "ETH", "LLM", "GPT",
    "OK", "NA", "THE", "AND", "OR", "FOR", "TO", "OF", "IN", "ON", "AT", "BY", "IS", "IT", "BE", "AS", "IF",
    "SO", "NO", "NOT", "ALL", "ANY", "BUY", "SELL", "HOLD", "LONG", "SHORT", "CALL", "PUT", "PUTS", "TP",
    "SL", "PT", "RR", "EV", "DCA", "NEWS", "HIGH", "LOW", "OPEN", "DAY", "WEEK", "TOP", "KEY", "RISK",
    "PLAN", "NOTE", "BIAS", "UP", "DOWN", "NEW", "OLD", "MAX", "MIN", "AVG", "ECB", "BOJ", "IMF", "OPEC",
    "ISM", "PMI", "NFP", "PPI", "DXY", "SPX", "NDX", "DJI", "RUT", "ES", "NQ", "YM", "WTI", "OIL", "GOLD",
    "VS", "II", "III", "IV", "VI", "PC", "TV", "APP", "URL", "HTTP", "WWW", "COM", "IO", "TXT", "MD", "UTC",
    "GMT", "ROI", "ROE", "FCF", "TTM", "MA", "DMA", "WMA", "BB", "FIB", "GAP", "ER", "AH", "PRE", "POST",
    "TLDR", "FAQ", "DIY", "CNBC", "WSJ", "NYT", "ML", "GPU", "GPUS", "CPU", "SAAS", "CLOUD", "DATA", "TECH",
    "IRA", "DOJ", "FTC", "FDA", "IRS", "RATE", "BOND", "CASH", "YEN", "EURO", "STOP", "LOSS", "ENTRY",
    "EXIT", "ZONE", "TREND", "RANGE", "BULL", "BEAR", "FLAT", "WATCH", "WAIT", "AVOID", "TRIM", "ADD",
    "BEST", "NEXT", "LAST", "TODAY", "HOUR", "MINS", "YES", "NONE", "NULL", "TRUE", "INFO", "TODO", "TBD",
    "VIEW", "BASE", "USD", "UK", "EPS",
}

COMMON_TICKERS = {
    "SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "TQQQ", "SQQQ", "SPXL", "SOXL", "SOXS", "ARKK", "SMH", "SOXX",
    "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC", "GLD", "SLV", "TLT", "HYG",
    "UVXY", "VXX", "IBIT", "BITO", "RSP", "MDY", "EEM", "EFA", "FXI", "KWEB", "GDX", "USO", "UNG",
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA", "AVGO", "BRK-B", "JPM", "LLY",
    "V", "NFLX", "XOM", "MA", "COST", "WMT", "JNJ", "ORCL", "HD", "PG", "ABBV", "PLTR", "BAC", "CVX", "KO",
    "GE", "AMD", "CSCO", "PM", "WFC", "CRM", "IBM", "UNH", "ABT", "MS", "LIN", "MCD", "INTU", "DIS", "AXP",
    "T", "MRK", "NOW", "GS", "ISRG", "UBER", "TXN", "CAT", "MU", "QCOM", "INTC", "AMAT", "LRCX", "KLAC",
    "ADBE", "PANW", "CRWD", "SNOW", "SHOP", "PYPL", "XYZ", "COIN", "MSTR", "HOOD", "SOFI", "RIVN",
    "LCID", "NIO", "BABA", "PDD", "JD", "TSM", "ASML", "ARM", "SMCI", "DELL", "HPE", "ANET", "MRVL", "ON",
    "F", "GM", "BA", "LMT", "RTX", "NOC", "GD", "UPS", "FDX", "NKE", "SBUX", "TGT", "LOW", "TJX", "CMG",
    "PFE", "MRNA", "BMY", "AMGN", "GILD", "CVS", "CI", "TMO", "DHR", "ABNB", "BKNG", "MAR", "DAL", "UAL",
    "C", "SCHW", "BLK", "BX", "KKR", "USB", "PNC", "COF", "AFRM", "UPST", "NU", "RBLX", "U", "SNAP", "PINS",
    "RDDT", "SPOT", "ROKU", "TTD", "NET", "DDOG", "ZS", "OKTA", "MDB", "TEAM", "WDAY", "ADSK", "FTNT",
    "BMNR", "IREN", "CIFR", "RIOT", "MARA", "CLSK", "HUT", "NBIS", "CRWV", "APP", "RKLB", "ASTS", "IONQ",
    "RGTI", "QBTS", "SOUN", "BBAI", "PATH", "TEM", "HIMS", "CELH", "DKNG", "GME", "AMC", "DJT",
    "NEE", "DUK", "SO", "MDLZ", "PEP", "MO", "CL", "EL", "MMM", "HON", "DE", "ETN", "EMR", "ITW",
}
# Single-letter / ambiguous symbols only count when written as $T, $F, $C, $V, $U or as a known cashtag.
AMBIGUOUS = {"V", "T", "F", "C", "U", "MA", "PM", "ON", "SO", "DE", "KO", "GD", "NU", "EL", "CL", "MO", "HD", "PG",
             "BA", "GM", "GE", "GS", "MS", "MU", "JD", "CI", "BX", "AI"}

COMPANY_NAMES = {
    "GOOGLE": "GOOGL", "ALPHABET": "GOOGL", "NVIDIA": "NVDA", "APPLE": "AAPL", "MICROSOFT": "MSFT",
    "AMAZON": "AMZN", "TESLA": "TSLA", "BROADCOM": "AVGO", "NETFLIX": "NFLX", "PALANTIR": "PLTR",
    "BERKSHIRE": "BRK-B", "JPMORGAN": "JPM", "WALMART": "WMT", "COSTCO": "COST", "ORACLE": "ORCL",
    "S&P 500": "SPY", "S&P500": "SPY", "NASDAQ 100": "QQQ", "NASDAQ-100": "QQQ",
    "RUSSELL 2000": "IWM", "DOW JONES": "DIA", "MICRON": "MU",
    "SALESFORCE": "CRM", "ADOBE": "ADBE", "COINBASE": "COIN", "MICROSTRATEGY": "MSTR",
    "INTEL": "INTC", "QUALCOMM": "QCOM", "SHOPIFY": "SHOP", "ROBINHOOD": "HOOD",
    "SUPER MICRO": "SMCI", "SUPERMICRO": "SMCI", "TSMC": "TSM",
}


def load_watchlist_symbols() -> set:
    syms = set()
    try:
        cfg = json.loads(WATCHLIST_FILE.read_text(encoding="utf-8"))
    except Exception:
        return syms

    def walk(o):
        if isinstance(o, dict):
            s = o.get("symbol")
            if isinstance(s, str):
                syms.add(s.upper())
            for k, v in o.items():
                if k.startswith("_"):
                    continue
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for k in ("presets", "custom_tickers", "sentiment_tickers", "macro"):
        if isinstance(cfg, dict) and k in cfg:
            walk(cfg[k])
    return {s for s in syms if not s.startswith("^")}


# --------------------------------------------------------------------------- #
# Input discovery & reading
# --------------------------------------------------------------------------- #
def list_input_files(folder: Path) -> list:
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.name.startswith(".") or p.name.startswith("~"):
            continue
        if p.name.lower() in ("readme.txt", "readme.md"):
            continue
        if p.suffix.lower() in SUPPORTED_EXT:
            out.append(p)
    return out


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(BASE_DIR))
    except ValueError:
        return str(p)


def discover_inputs(args, date_str: str, notes: list) -> tuple:
    if args.input_dir:
        folder = Path(args.input_dir).expanduser()
        if not folder.is_dir():
            notes.append("Input folder not found: %s" % folder)
            return folder, []
        files = list_input_files(folder)
        if not files and (folder / date_str).is_dir():
            sub = folder / date_str
            files = list_input_files(sub)
            if files:
                folder = sub
        return folder, files
    dated = INPUTS_DIR / date_str
    files = list_input_files(dated)
    if files:
        return dated, files
    root_files = list_input_files(INPUTS_DIR)
    if root_files:
        notes.append("No files in %s; using files dropped directly in ai_inputs/." % _rel(dated))
        return INPUTS_DIR, root_files
    return dated, []


class _HTMLText(HTMLParser):
    BLOCK = ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "table", "ul", "ol")

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("td", "th"):
            self.parts.append(" | ")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    p = _HTMLText()
    try:
        p.feed(raw)
        text = "".join(p.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(text)
    return re.sub(r"\n\s*\n+", "\n\n", text)


def _flatten_json(o, prefix="") -> list:
    lines = []
    if isinstance(o, dict):
        for k, v in o.items():
            key = ("%s.%s" % (prefix, k)) if prefix else str(k)
            if isinstance(v, (dict, list)):
                lines.extend(_flatten_json(v, key))
            else:
                lines.append("%s: %s" % (key, v))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            if isinstance(v, (dict, list)):
                lines.extend(_flatten_json(v, "%s[%d]" % (prefix, i) if prefix else "[%d]" % i))
            else:
                lines.append("%s: %s" % (prefix or "item", v))
    else:
        lines.append(str(o))
    return lines


def read_pdf(path: Path) -> tuple:
    """Returns (text or None, note)."""
    errors = []
    for mod in ("pypdf", "PyPDF2"):
        try:
            m = __import__(mod)
            reader = m.PdfReader(str(path))
            return "\n".join((pg.extract_text() or "") for pg in reader.pages), ""
        except ImportError:
            continue
        except Exception as exc:
            errors.append("%s: %s" % (mod, type(exc).__name__))
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(str(path)) as pdf:
            return "\n".join((pg.extract_text() or "") for pg in pdf.pages), ""
    except ImportError:
        pass
    except Exception as exc:
        errors.append("pdfplumber: %s" % type(exc).__name__)
    if errors:
        return None, "could not read PDF %s (%s)" % (path.name, "; ".join(errors))
    return None, ("skipped %s: PDF support needs the optional 'pypdf' package "
                  "(install with: pip install pypdf), or save the analysis as .txt/.md" % path.name)


def read_input_file(path: Path) -> tuple:
    """Returns (text or None, note)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return read_pdf(path)
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return None, "could not read %s (%s)" % (path.name, type(exc).__name__)
    if ext == ".json":
        try:
            raw = "\n".join(_flatten_json(json.loads(raw)))
        except Exception:
            pass  # treat as plain text
    elif ext == ".csv":
        try:
            rows = [r for r in csv.reader(io.StringIO(raw)) if any(c.strip() for c in r)]
            if rows and len(rows) > 1 and not any(_to_float(c) is not None for c in rows[0]):
                header = [c.strip() for c in rows[0]]
                lines = []
                for r in rows[1:]:
                    cells = []
                    for hd, c in zip(header, r):
                        c = c.strip()
                        if not c:
                            continue
                        cells.append(c if not hd or hd.lower() in ("ticker", "symbol", "stock") else "%s %s" % (hd, c))
                    lines.append(". ".join(cells) + ".")
                raw = "\n".join(lines)
            else:
                raw = "\n".join(" | ".join(c.strip() for c in r) for r in rows)
        except Exception:
            pass
    elif ext in (".html", ".htm"):
        raw = html_to_text(raw)
    return raw[:MAX_FILE_CHARS], ""


SOURCE_NAMES = [
    ("antigravity", "Antigravity"), ("agy", "Antigravity"), ("claude", "Claude"), ("anthropic", "Claude"),
    ("perplexity", "Perplexity"), ("pplx", "Perplexity"), ("gemini", "Gemini"), ("chatgpt", "ChatGPT"),
    ("openai", "ChatGPT"), ("gpt", "ChatGPT"), ("grok", "Grok"), ("xai", "Grok"), ("copilot", "Copilot"),
    ("deepseek", "DeepSeek"), ("mistral", "Mistral"), ("llama", "Llama"), ("meta", "Meta AI"),
    ("muse", "Muse"), ("openrouter", "OpenRouter"), ("cerebras", "Cerebras"), ("groq", "Groq"),
]


def source_name_from_filename(path: Path) -> str:
    stem = path.stem
    low = re.sub(r"[^a-z0-9]", "", stem.lower())
    for key, name in SOURCE_NAMES:
        if key in low:
            return name
    pretty = re.sub(r"[_\-]+", " ", stem).strip()
    return pretty[:1].upper() + pretty[1:] if pretty else path.name


def unique_names(sources: list) -> None:
    counts = {}
    for s in sources:
        counts[s["name"]] = counts.get(s["name"], 0) + 1
    for s in sources:
        if counts[s["name"]] > 1:
            s["name"] = "%s (%s)" % (s["name"], Path(s["file"]).stem)


# --------------------------------------------------------------------------- #
# Morning brief summary -> quantitative baseline source
# --------------------------------------------------------------------------- #
def find_summary(date_str: str, outdir: Path) -> Path | None:
    exact = outdir / ("%s_summary.json" % date_str)
    if exact.exists():
        return exact
    cands = sorted(p for p in outdir.glob("*_summary.json")
                   if re.match(r"\d{4}-\d{2}-\d{2}_summary\.json$", p.name) and p.name[:10] <= date_str)
    if not cands:
        cands = sorted(p for p in outdir.glob("*_summary.json")
                       if re.match(r"\d{4}-\d{2}-\d{2}_summary\.json$", p.name))
    return cands[-1] if cands else None


def baseline_from_summary(path: Path) -> dict | None:
    try:
        res = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    L = res.get("labels") or {}
    sc = res.get("score") or {}
    verdict = str(sc.get("verdict") or "")
    lines = ["Morning Market Direction Utility quantitative baseline for the %s session (%s)." % (
        L.get("session_date_long", L.get("session_date", "?")), L.get("session_status", "?"))]
    if verdict:
        lines.append("Overall market bias: %s (Market Direction Score %s/100)." % (verdict, sc.get("score", "n/a")))
    prices = {}
    for m in res.get("macro") or []:
        if isinstance(m, dict) and m.get("symbol"):
            sym = str(m["symbol"]).replace("^", "")
            lines.append("%s %s: price $%s, change %s, regime %s." % (
                sym, m.get("name", ""), fmt_px(m.get("price")), fmt_pct(m.get("change_pct")), m.get("regime", "")))
            if is_num(m.get("price")):
                prices[sym] = float(m["price"])
    b = (res.get("breadth") or {}).get("full_day") or {}
    if b:
        lines.append("Market breadth: %s advancing vs %s declining (weight-adjusted advancing %s)." % (
            b.get("advancing"), b.get("declining"), fmt_pct(b.get("advancing_weight_pct"), False)))
    stocks = [s for s in (res.get("stocks") or []) if isinstance(s, dict) and s.get("symbol")]
    for s in stocks:
        if is_num(s.get("last")):
            prices[s["symbol"]] = float(s["last"])
    movers = sorted([s for s in stocks if is_num(s.get("day_pct"))], key=lambda s: -abs(float(s["day_pct"])))[:10]
    for s in movers:
        d = s.get("daily") or {}
        trend = "above" if d.get("above20") else "below"
        lines.append("$%s %s: last $%s, day %s, daily trend %s its 20-day average." % (
            s["symbol"], s.get("name", ""), fmt_px(s.get("last")), fmt_pct(s.get("day_pct")), trend))
    ai = res.get("ai_briefing") or {}
    if ai.get("text"):
        lines.append("Morning brief summary (%s):" % ai.get("provider", "local"))
        lines.append(str(ai["text"]))
    return {"name": "Morning Brief", "file": path.name, "kind": "baseline", "text": "\n".join(lines),
            "summary_prices": prices, "session_date": L.get("session_date"), "verdict": verdict,
            "score": sc.get("score")}


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #
BULL_PATTERNS = [
    (r"\bbullish\b", 2.0), (r"\bstrong(?:ly)? buy\b", 2.5), (r"\bbuy(?:ing)?\b", 1.2), (r"\bupside\b", 1.2),
    (r"\bbreak(?:s|ing)?[- ]?out\b|\bbreakout\b", 1.5), (r"\brally(?:ing)?\b", 1.2), (r"\buptrend\b", 1.5),
    (r"\bhigher\b", 0.6), (r"\baccumulat(?:e|ion|ing)\b", 1.2), (r"\boutperform\b", 1.2), (r"\blong\b", 0.8),
    (r"\brebound(?:ing)?\b", 0.8), (r"\brecovery\b|\brecovering\b", 0.8), (r"\brisk[- ]on\b", 1.5),
    (r"\bpositive\b", 0.8), (r"\bstrength\b", 0.5), (r"\badvanc(?:e|ing|ers)\b", 0.6),
    (r"\bgains?\b|\bgaining\b", 0.5), (r"\bconstructive\b", 1.0), (r"\boverweight\b", 1.0),
]
BEAR_PATTERNS = [
    (r"\bbearish\b", 2.0), (r"\bstrong(?:ly)? sell\b", 2.5), (r"\bsell\b", 1.2), (r"\bdownside\b", 1.2),
    (r"\bbreak(?:s|ing)?[- ]?down\b|\bbreakdown\b", 1.5), (r"\bsell[- ]?off\b|\bselling\b", 1.2),
    (r"\bdowntrend\b", 1.5), (r"\blower\b", 0.6), (r"\bdistribut(?:e|ion|ing)\b", 1.0),
    (r"\bunderperform\b", 1.2), (r"\bshort\b(?![- ]term)", 0.8), (r"\bpullback\b", 0.5),
    (r"\bcorrection\b|\bcorrective\b", 0.8), (r"\brisk[- ]off\b", 1.5), (r"\bnegative\b", 0.8),
    (r"\bweak(?:ness)?\b", 0.6), (r"\bdeclin(?:e|es|ing|ers)\b", 0.6), (r"\bdrop(?:s|ped|ping)?\b", 0.5),
    (r"\bunderweight\b", 1.0), (r"\bcaution(?:ary)?\b", 0.5),
]
NEUTRAL_PATTERNS = [
    (r"\bneutral\b", 2.0), (r"\bsideways\b", 1.5), (r"\brange[- ]bound\b", 1.5), (r"\bchoppy\b", 1.2),
    (r"\bconsolidat(?:e|ion|ing)\b", 1.0), (r"\bhold\b", 0.6), (r"\bindecisive\b", 1.0), (r"\bflat\b", 0.6),
]
MIXED_PATTERNS = [(r"\bmixed\b", 2.0), (r"\bdiverg(?:e|ent|ence|ing)\b", 1.0), (r"\bconflict(?:ing|ed)\b", 1.0)]

NEGATION = re.compile(r"\b(not|no|isn't|aren't|unlikely|without|hardly|never)\b[^.]{0,15}$")


def _score_patterns(text: str, patterns) -> tuple:
    score, hits = 0.0, []
    for pat, w in patterns:
        for m in re.finditer(pat, text, flags=re.I):
            before = text[max(0, m.start() - 20):m.start()].lower()
            if NEGATION.search(before):
                continue
            score += w
            hits.append(m.group(0).lower())
    return score, hits


EXPLICIT_BIAS = re.compile(
    r"(?:overall|market|bias|outlook|verdict|stance|direction|view|tone)\b[^\n.:]{0,30}?[:\-–]?\s*"
    r"(?:\w+\s+){0,2}?(strongly |slightly |mildly |cautiously |moderately )?"
    r"(bullish|bearish|neutral|mixed|positive|negative)\b", re.I)


def classify_bias(text: str) -> dict:
    bull, bh = _score_patterns(text, BULL_PATTERNS)
    bear, rh = _score_patterns(text, BEAR_PATTERNS)
    neut, nh = _score_patterns(text, NEUTRAL_PATTERNS)
    mixed, mh = _score_patterns(text, MIXED_PATTERNS)
    explicit = None
    m = EXPLICIT_BIAS.search(text)
    if m:
        explicit = {"bullish": "Bullish", "positive": "Bullish", "bearish": "Bearish", "negative": "Bearish",
                    "neutral": "Neutral", "mixed": "Mixed"}[m.group(2).lower()]
    if explicit == "Bullish":
        bull += 3
    elif explicit == "Bearish":
        bear += 3
    elif explicit == "Neutral":
        neut += 3
    elif explicit == "Mixed":
        mixed += 3
    total = bull + bear
    if total == 0 and neut == 0 and mixed == 0:
        bias, conf = "Neutral", 0.2
    elif mixed > 0 and mixed >= max(bull, bear, neut):
        bias, conf = "Mixed", min(1.0, 0.4 + mixed / 10)
    elif bull > 0 and bear > 0 and min(bull, bear) / max(bull, bear) >= 0.6 and (neut + mixed) < min(bull, bear):
        bias, conf = "Mixed", 0.5
    elif neut > max(bull, bear):
        bias, conf = "Neutral", min(1.0, 0.4 + neut / 10)
    elif bull > bear:
        bias, conf = "Bullish", (bull - bear) / max(total, 1)
    elif bear > bull:
        bias, conf = "Bearish", (bear - bull) / max(total, 1)
    else:
        bias, conf = ("Mixed" if total else "Neutral"), 0.4
    if explicit and explicit == bias:
        conf = max(conf, 0.7)
    evidence = []
    for label, hits in (("bullish", bh), ("bearish", rh), ("neutral", nh), ("mixed", mh)):
        uniq = list(dict.fromkeys(hits))[:4]
        if uniq:
            evidence.append("%s: %s" % (label, ", ".join(uniq)))
    if explicit:
        evidence.insert(0, "explicit statement: %s" % explicit)
    return {"bias": bias, "confidence": round(float(min(conf, 1.0)), 2), "explicit": explicit,
            "scores": {"bullish": round(bull, 1), "bearish": round(bear, 1),
                       "neutral": round(neut, 1), "mixed": round(mixed, 1)},
            "evidence": evidence}


TICKER_DOLLAR = re.compile(r"\$([A-Za-z]{1,5}(?:[.\-][A-Za-z])?)\b")
TICKER_BARE = re.compile(r"(?<![A-Za-z0-9$])([A-Z]{1,5}(?:[.\-][A-Z])?)(?![A-Za-z0-9])")
LEVEL_LABEL = re.compile(r"^[SR]\d$")


def _norm(sym: str) -> str:
    return sym.upper().replace(".", "-")


def find_tickers(text: str, known: set) -> dict:
    """Returns {ticker: mention_count}."""
    counts = {}

    def add(sym, n=1):
        sym = _norm(sym)
        counts[sym] = counts.get(sym, 0) + n

    for m in TICKER_DOLLAR.finditer(text):
        sym = _norm(m.group(1))
        if LEVEL_LABEL.match(sym):
            continue
        if sym in NOT_TICKERS and sym not in known:
            continue
        if sym in known or (m.group(1).isupper() and len(sym) >= 2):
            add(sym)
    for m in TICKER_BARE.finditer(text):
        sym = _norm(m.group(1))
        if LEVEL_LABEL.match(sym) or sym not in known:
            continue
        if sym in AMBIGUOUS or len(sym) == 1:
            continue
        add(sym)
    upper = text.upper()
    for name, sym in COMPANY_NAMES.items():
        n = len(re.findall(r"(?<![A-Z])" + re.escape(name) + r"(?![A-Z])", upper))
        if n:
            add(sym, n)
    return counts


NUM_RE = re.compile(r"\$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
SUPPORT_WORDS = re.compile(r"\b(supports?|floor|demand zone|buy zone|swing lows?|lows?|must[- ]hold|"
                           r"downside (?:level|target)s?)\b|\bS[123]\b", re.I)
RESIST_WORDS = re.compile(r"\b(resistances?|ceiling|supply zone|swing highs?|highs?|upside (?:level|target)s?|"
                          r"breakout (?:level|above))\b|\bR[123]\b", re.I)
TARGET_WORDS = re.compile(r"\b(price targets?|targets?|take[- ]profit|objective)\b|\bPT\b", re.I)
PRICE_WORDS = re.compile(r"\b(current(?:ly)?(?: price| trading| level)?|price|trading (?:at|around|near)|"
                         r"trades (?:at|around|near)|last(?: price| close| traded)?|closed?(?: at| price)?|"
                         r"closing|spot|around|near|quote|at)\b", re.I)
NON_PRICE_AFTER = re.compile(r"^\s*(%|percent|bps|x\b|days?\b|d\b|weeks?\b|hours?\b|h\b|min(?:ute)?s?\b|ema\b|sma\b|"
                             r"dma\b|rsi\b|am\b|pm\b|/\d|-day\b|-week\b|-hour\b|-minute\b|-period\b|st\b|nd\b|rd\b|th\b)",
                             re.I)
NON_PRICE_BEFORE = re.compile(r"(rsi|ema|sma|dma|macd|period|day|week|month|hour|minute|volume|score|confidence|"
                              r"probability|weight|vix|yield|rating|rank|p/e|atr|adx)\W{0,4}$", re.I)


def _to_float(s):
    try:
        return float(str(s).replace(",", "").replace("$", "").strip())
    except Exception:
        return None


def _numbers_in(segment: str) -> list:
    out = []
    for m in NUM_RE.finditer(segment):
        raw = m.group(0)
        val = _to_float(m.group(1))
        if val is None or val <= 0:
            continue
        # skip digits that are part of a ticker/word like "S1" or "EMA20"
        if m.start() > 0 and (segment[m.start() - 1].isalpha()):
            continue
        after = segment[m.end():m.end() + 12]
        before = segment[max(0, m.start() - 14):m.start()]
        has_dollar = "$" in raw
        if NON_PRICE_AFTER.search(after):
            continue
        if NON_PRICE_BEFORE.search(before) and not has_dollar:
            continue
        if not has_dollar and "." not in m.group(1):
            if 1900 <= val <= 2100 or val < 5:
                continue
        out.append((val, m.start(), m.end(), has_dollar))
    return out


def split_units(text: str) -> list:
    """Split text into lines, then sentences, keeping order."""
    units = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for p in re.split(r"(?<=[.;!?])\s+(?=[A-Z$*\-•\d(\[])", line):
            p = p.strip()
            if p:
                units.append(p)
    return units


def tickers_in_unit(unit: str, known: set, source_tickers: set) -> list:
    found = []
    for m in TICKER_DOLLAR.finditer(unit):
        sym = _norm(m.group(1))
        if sym in source_tickers:
            found.append((m.start(), sym))
    for m in TICKER_BARE.finditer(unit):
        sym = _norm(m.group(1))
        if sym in source_tickers and sym not in AMBIGUOUS and len(sym) > 1:
            found.append((m.start(), sym))
    up = unit.upper()
    for name, sym in COMPANY_NAMES.items():
        if sym in source_tickers:
            for m in re.finditer(r"(?<![A-Z])" + re.escape(name) + r"(?![A-Z])", up):
                found.append((m.start(), sym))
    found.sort()
    return found


def _empty_levels():
    return {"cited_prices": [], "supports": [], "resistances": [], "targets": []}


def extract_levels(text: str, known: set, source_tickers: set) -> dict:
    """Per ticker: cited prices, supports, resistances, targets."""
    levels = {t: _empty_levels() for t in source_tickers}
    context = None
    only = next(iter(source_tickers)) if len(source_tickers) == 1 else None
    for unit in split_units(text):
        found = tickers_in_unit(unit, known, source_tickers)
        nums = _numbers_in(unit)
        if found and len({t for _, t in found}) == 1:
            context = found[0][1]
        elif found:
            context = None if context not in {t for _, t in found} else context
        if not nums:
            if found:
                context = found[-1][1]
            continue
        kw = []
        for kind, rx in (("supports", SUPPORT_WORDS), ("resistances", RESIST_WORDS), ("targets", TARGET_WORDS),
                         ("cited_prices", PRICE_WORDS)):
            for m in rx.finditer(unit):
                kw.append((m.start(), m.end(), kind))
        kw.sort()
        prev_end = 0
        prev_kind = None
        for val, start, end, has_dollar in nums:
            # keywords in the clause between the previous number and this one
            seg = [k for k in kw if prev_end <= k[1] <= start]
            strong = [k for k in seg if k[2] != "cited_prices"]
            kind = None
            if strong:
                kind = strong[-1][2]
            elif seg:
                kind = seg[-1][2]
            else:
                after = [k for k in kw if end <= k[0] <= end + 25 and k[2] != "cited_prices"]
                if after:
                    kind = after[0][2]
            # range continuation: "$286.70-$287.85" / "$294.30 to $296.70" inherits the previous kind
            if not seg and prev_kind and re.fullmatch(r"\s*(?:-|–|—|to|/)\s*\$?\s*", unit[prev_end:start]):
                kind = prev_kind
            prev_end = end
            prev_kind = kind
            if kind is None:
                continue
            tick = None
            before_t = [t for p_, t in found if p_ < start]
            if before_t:
                tick = before_t[-1]
            elif found:
                tick = found[0][1]
            elif context:
                tick = context
            elif only:
                tick = only
            elif "SPY" in source_tickers and re.search(r"\b(market|s&p|index)\b", unit, re.I):
                tick = "SPY"
            if tick is None:
                continue
            bucket = levels.setdefault(tick, _empty_levels())
            if val not in bucket[kind]:
                bucket[kind].append(val)
        if found:
            context = found[-1][1]
    # de-duplicate: a number classified as a level should not also be a cited price
    for t, b in levels.items():
        lv = set(b["supports"]) | set(b["resistances"]) | set(b["targets"])
        b["cited_prices"] = [x for x in b["cited_prices"] if x not in lv]
    return levels


def ticker_stance(text: str, ticker: str, known: set, source_tickers: set, fallback: str) -> str:
    units = []
    context = None
    for unit in split_units(text):
        found = [t for _, t in tickers_in_unit(unit, known, source_tickers)]
        distinct = set(found)
        if len(distinct) == 1:
            context = found[0]
        if ticker in distinct or (not distinct and context == ticker):
            units.append(unit)
    if not units:
        return fallback
    r = classify_bias("\n".join(units))
    sc = r["scores"]
    if not any(sc.values()):
        return fallback
    return r["bias"]


KEY_WORDS = re.compile(r"\b(support|resistance|target|breakout|breakdown|bullish|bearish|bias|outlook|plan|"
                       r"watch|key|risk|buy|sell|hold|trend|catalyst|upside|downside|stop)\b", re.I)


def key_points(text: str, n: int = 4) -> list:
    cands = []
    for unit in split_units(text):
        clean = re.sub(r"^[\s\-*•#>|]+", "", unit)
        clean = clean.replace("**", "").replace("__", "").replace(chr(96), "").strip()
        if len(clean) < 25 or len(clean.split()) < 5:
            continue
        score = len(KEY_WORDS.findall(clean)) + (1 if "$" in clean else 0)
        if unit.lstrip().startswith(("-", "*", "•")):
            score += 0.5
        cands.append((score, len(cands), clean[:240]))
    cands.sort(key=lambda x: (-x[0], x[1]))
    picked = sorted(cands[:n], key=lambda x: x[1])
    return [c[2] for c in picked]


def analyse_source(src: dict, known: set) -> dict:
    text = src.get("text") or ""
    counts = find_tickers(text, known)
    tickers = sorted(counts, key=lambda t: (-counts[t], t))
    bias = classify_bias(text)
    levels = extract_levels(text, known, set(tickers))
    stances = {t: ticker_stance(text, t, known, set(tickers), bias["bias"]) for t in tickers}
    out = dict(src)
    out.update({
        "chars": len(text),
        "bias": bias["bias"],
        "bias_confidence": bias["confidence"],
        "bias_explicit": bias["explicit"],
        "bias_scores": bias["scores"],
        "bias_evidence": bias["evidence"],
        "tickers": tickers,
        "ticker_mentions": counts,
        "ticker_stances": stances,
        "levels": {t: v for t, v in levels.items() if any(v.values())},
        "key_points": key_points(text),
    })
    return out


# --------------------------------------------------------------------------- #
# Market verification
# --------------------------------------------------------------------------- #
def fetch_market(tickers: list, notes: list, use_mcp: bool = True, outdir: Path = REPORTS_DIR) -> dict:
    market = {}
    if not tickers:
        return market
    try:
        from morning_brief import download, ema
        daily = download(tickers, "1y", "1d")
        for sym, df in daily.items():
            try:
                close = df["Close"].dropna()
                if close.empty:
                    continue
                last = float(close.iloc[-1])
                prev = float(close.iloc[-2]) if len(close) > 1 else None
                hi20 = float(df["High"].dropna().iloc[-20:].max()) if "High" in df else None
                lo20 = float(df["Low"].dropna().iloc[-20:].min()) if "Low" in df else None
                e20 = float(ema(close, 20).iloc[-1]) if len(close) >= 5 else None
                e50 = float(ema(close, 50).iloc[-1]) if len(close) >= 5 else None
                idx = close.index[-1]
                market[sym] = {"price": last, "prev_close": prev,
                               "change_pct": ((last / prev - 1) * 100) if prev else None,
                               "high_20d": hi20, "low_20d": lo20, "ema20": e20, "ema50": e50,
                               "as_of": str(idx.date()) if hasattr(idx, "date") else str(idx),
                               "price_source": "Yahoo Finance (latest daily close)"}
            except Exception:
                continue
        notes.append("Daily history from Yahoo Finance for %d/%d tickers." % (len(market), len(tickers)))
    except (ImportError, SystemExit):
        notes.append("morning_brief.py / pandas / yfinance not importable; daily history unavailable.")
    except Exception as exc:
        notes.append("Yahoo Finance history failed (%s)." % type(exc).__name__)

    if use_mcp:
        try:
            mcp = MCPRouter(outdir, probe=True, lazy=True)
            payload, srv, mnotes = mcp.fetch("technicals", {"symbols": list(tickers)})
            quotes = (payload or {}).get("quotes") or {}
            n = 0
            for sym in tickers:
                q = quotes.get(sym) or quotes.get(sym.replace("-", "."))
                if isinstance(q, dict) and is_num(q.get("price")) and float(q["price"]) > 0:
                    entry = market.setdefault(sym, {})
                    entry["price"] = float(q["price"])
                    if is_num(q.get("change_pct")):
                        entry["change_pct"] = float(q["change_pct"])
                    entry["price_source"] = srv or "MCP"
                    n += 1
            if n:
                notes.append("Latest quotes from %s for %d ticker(s)." % (srv, n))
            else:
                notes.append("No live quotes from configured data providers; using Yahoo Finance prices.")
        except Exception as exc:
            notes.append("Provider quote lookup failed (%s); using Yahoo Finance prices." % type(exc).__name__)
    missing = [t for t in tickers if t not in market or not is_num(market[t].get("price"))]
    if missing:
        notes.append("No market price found for: %s" % ", ".join(missing))
    return market


def verify_sources(sources: list, market: dict) -> list:
    flags = []
    for s in sources:
        s["flags"] = []
        if s.get("kind") == "baseline":
            continue  # the baseline is the utility's own market data
        for tick, lv in (s.get("levels") or {}).items():
            mk = market.get(tick) or {}
            price = fnum(mk.get("price"))
            if price is None or price <= 0:
                continue
            for cp in lv.get("cited_prices", []):
                diff = (cp / price - 1) * 100
                if abs(diff) > PRICE_TOLERANCE_PCT:
                    s["flags"].append({"ticker": tick, "kind": "cited_price", "cited": cp, "actual": price,
                                       "diff_pct": round(diff, 2),
                                       "message": "%s cited price $%s is %s off the actual $%s" % (
                                           tick, fmt_px(cp), fmt_pct(diff), fmt_px(price))})
            for sp in lv.get("supports", []):
                diff = (sp / price - 1) * 100
                if diff < -STALE_LEVEL_PCT:
                    s["flags"].append({"ticker": tick, "kind": "stale_support", "cited": sp, "actual": price,
                                       "diff_pct": round(diff, 2),
                                       "message": "%s support $%s is %s below the actual price $%s (likely stale)" % (
                                           tick, fmt_px(sp), fmt_pct(-diff, False), fmt_px(price))})
                elif diff > LEVEL_TOLERANCE_PCT:
                    s["flags"].append({"ticker": tick, "kind": "support_above_price", "cited": sp, "actual": price,
                                       "diff_pct": round(diff, 2),
                                       "message": "%s support $%s is %s above the actual price $%s" % (
                                           tick, fmt_px(sp), fmt_pct(diff, False), fmt_px(price))})
            for rs in lv.get("resistances", []):
                diff = (rs / price - 1) * 100
                if diff > STALE_LEVEL_PCT:
                    s["flags"].append({"ticker": tick, "kind": "stale_resistance", "cited": rs, "actual": price,
                                       "diff_pct": round(diff, 2),
                                       "message": "%s resistance $%s is %s above the actual price $%s (likely stale)" % (
                                           tick, fmt_px(rs), fmt_pct(diff, False), fmt_px(price))})
                elif diff < -LEVEL_TOLERANCE_PCT:
                    s["flags"].append({"ticker": tick, "kind": "resistance_below_price", "cited": rs, "actual": price,
                                       "diff_pct": round(diff, 2),
                                       "message": "%s resistance $%s is %s below the actual price $%s" % (
                                           tick, fmt_px(rs), fmt_pct(-diff, False), fmt_px(price))})
        for f in s["flags"]:
            flags.append(dict(f, source=s["name"]))
    return flags


def _flagged_values(source: dict, ticker: str, kinds) -> set:
    return {f["cited"] for f in source.get("flags", []) if f["ticker"] == ticker and f["kind"] in kinds}


# --------------------------------------------------------------------------- #
# Live AI sources (--with-live-ai) and AI synthesis
# --------------------------------------------------------------------------- #
def market_context_text(market: dict, baseline: dict | None) -> str:
    lines = []
    if baseline:
        lines.append("Quantitative baseline (morning_brief.py, session %s): verdict %s, score %s." % (
            baseline.get("session_date"), baseline.get("verdict"), baseline.get("score")))
    for sym, m in market.items():
        lines.append("%s: price $%s (%s), 20-day range $%s-$%s, EMA20 $%s, EMA50 $%s" % (
            sym, fmt_px(m.get("price")), fmt_pct(m.get("change_pct")), fmt_px(m.get("low_20d")),
            fmt_px(m.get("high_20d")), fmt_px(m.get("ema20")), fmt_px(m.get("ema50"))))
    return "\n".join(lines)


def _ordered_providers(router, statuses, choice="auto") -> list:
    if router.routing_strategy == "balanced" and choice == "auto":
        def bal(s):
            lim = s.get("daily_limit")
            used = s.get("used_today") or 0
            ratio = (used / float(lim)) if (lim and lim > 0) else (used / 1000.0)
            return (round(ratio, 6), used, s["priority"])
        order = sorted(statuses, key=bal)
    else:
        order = sorted(statuses, key=lambda s: s["priority"])
    if choice not in ("auto", "none"):
        order = [s for s in order if s["name"].lower() == choice.lower()]
    return order


def _count_call(router, name, error=None):
    try:
        from mcp_router import add_used, load_usage, save_usage
        state = load_usage(router.state_path)
        add_used(state, "ai", name, 1, error)
        save_usage(router.state_path, state)
    except Exception:
        pass


def query_live_providers(prompt: str, outdir: Path, notes: list) -> list:
    out = []
    try:
        router = AIRouter(outdir)
    except Exception as exc:
        notes.append("Live AI unavailable (%s)." % type(exc).__name__)
        return out
    ready = [s for s in router.statuses() if s["status"] == "ready"]
    if not ready:
        notes.append("--with-live-ai: no AI provider is ready (add keys to .env).")
        return out
    for s in ready:
        p = next(x for x in router.providers if x["name"] == s["name"])
        key = os.environ.get(p.get("api_key_env", ""), "").strip()
        try:
            text = call_provider(p, key, prompt)
            _count_call(router, s["name"])
            if text and text.strip():
                label = s["name"][:1].upper() + s["name"][1:]
                out.append({"name": "%s (live)" % label, "file": "live:%s" % s["name"], "kind": "live_ai",
                            "model": p.get("model"), "text": text.strip()[:MAX_FILE_CHARS]})
                notes.append("Live AI take added from %s (%s)." % (s["name"], p.get("model")))
            else:
                notes.append("Live AI %s returned an empty response; skipped." % s["name"])
        except AIError as exc:
            _count_call(router, s["name"], exc.detail)
            notes.append("Live AI %s failed: %s" % (s["name"], exc.detail))
        except Exception as exc:
            notes.append("Live AI %s failed: %s" % (s["name"], type(exc).__name__))
    return out


# --------------------------------------------------------------------------- #
# Consensus engine
# --------------------------------------------------------------------------- #
BIASES = ("Bullish", "Bearish", "Neutral", "Mixed")


def _vote(stances) -> tuple:
    sv = {b: 0 for b in BIASES}
    for v in stances:
        sv[v if v in sv else "Neutral"] += 1
    best = max(sv.values()) if stances else 0
    lead = [k for k, v in sv.items() if v == best and v > 0]
    if not lead:
        return "Unknown", sv, lead
    if len(lead) == 1:
        return lead[0], sv, lead
    if "Bullish" in lead and "Bearish" in lead:
        return "Mixed", sv, lead
    return ("Mixed" if "Mixed" in lead else lead[0]), sv, lead


def build_consensus(sources: list, market: dict) -> dict:
    n = len(sources)
    direction, votes, leaders = _vote([s["bias"] for s in sources])
    top = max(votes.values()) if n else 0
    agreement = round(100.0 * top / n, 1) if n else 0.0
    if len(leaders) > 1:
        agreement = round(agreement * 0.75, 1)  # a tie is weaker agreement

    tick_sources = {}
    for s in sources:
        for t in s["tickers"]:
            tick_sources.setdefault(t, []).append(s)
    rows = []
    for t, srcs in tick_sources.items():
        mk = market.get(t) or {}
        stances = {s["name"]: s["ticker_stances"].get(t, s["bias"]) for s in srcs}
        stance, sv, lead = _vote(list(stances.values()))
        best = max(sv.values())
        supports, resistances, targets, cited = [], [], [], []
        per_source_levels = {}
        for s in srcs:
            lv = (s.get("levels") or {}).get(t)
            if not lv:
                continue
            bad_sup = _flagged_values(s, t, {"support_above_price", "stale_support"})
            bad_res = _flagged_values(s, t, {"resistance_below_price", "stale_resistance"})
            bad_px = _flagged_values(s, t, {"cited_price"})
            supports += [x for x in lv.get("supports", []) if x not in bad_sup]
            resistances += [x for x in lv.get("resistances", []) if x not in bad_res]
            targets += lv.get("targets", [])
            cited += [x for x in lv.get("cited_prices", []) if x not in bad_px]
            per_source_levels[s["name"]] = lv
        warns = []
        for s in srcs:
            for f in s.get("flags", []):
                if f["ticker"] == t:
                    warns.append(dict(f, source=s["name"]))
        price = fnum(mk.get("price"))
        near_sup = max([x for x in supports if price is None or x <= price * 1.03], default=None)
        near_res = min([x for x in resistances if price is None or x >= price * 0.97], default=None)
        rows.append({
            "ticker": t, "mentions": len(srcs), "sources": [s["name"] for s in srcs],
            "stances": stances, "stance_votes": sv, "consensus_stance": stance,
            "stance_agreement_pct": round(100.0 * best / len(srcs), 1),
            "price": price, "change_pct": fnum(mk.get("change_pct")), "price_source": mk.get("price_source"),
            "high_20d": fnum(mk.get("high_20d")), "low_20d": fnum(mk.get("low_20d")),
            "ema20": fnum(mk.get("ema20")), "ema50": fnum(mk.get("ema50")), "as_of": mk.get("as_of"),
            "supports": sorted(set(supports)), "resistances": sorted(set(resistances)),
            "targets": sorted(set(targets)), "cited_prices": sorted(set(cited)),
            "support_range": [min(supports), max(supports)] if supports else None,
            "resistance_range": [min(resistances), max(resistances)] if resistances else None,
            "consensus_support": round(statistics.median(supports), 2) if supports else None,
            "consensus_resistance": round(statistics.median(resistances), 2) if resistances else None,
            "nearest_support": near_sup, "nearest_resistance": near_res,
            "levels_by_source": per_source_levels,
            "warnings": warns,
        })
    rows.sort(key=lambda r: (-r["mentions"], r["ticker"]))

    agreements, disagreements = [], []
    if n >= 2:
        if len(leaders) == 1 and top == n:
            agreements.append("All %d sources are %s on overall direction." % (n, direction.lower()))
        elif len(leaders) == 1 and top > n / 2:
            agreements.append("%d of %d sources are %s on overall direction." % (top, n, leaders[0].lower()))
        groups = {}
        for s in sources:
            groups.setdefault(s["bias"], []).append(s["name"])
        if len(groups) > 1:
            disagreements.append("Overall direction differs: " + "; ".join(
                "%s says %s" % (", ".join(v), k.lower()) for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1])))
                + ".")
    for r in rows:
        if r["mentions"] >= 2:
            st = set(r["stances"].values())
            if len(st) == 1:
                who = " and ".join(r["sources"]) if len(r["sources"]) == 2 else "%d sources" % len(r["sources"])
                agreements.append("%s: %s agree it is %s." % (r["ticker"], who, r["consensus_stance"].lower()))
            else:
                disagreements.append("%s: stance differs - %s." % (r["ticker"], ", ".join(
                    "%s %s" % (k, v.lower()) for k, v in r["stances"].items())))
            for label, key in (("support", "supports"), ("resistance", "resistances")):
                vals = r[key]
                if len(vals) >= 2 and r["price"]:
                    spread = (max(vals) - min(vals)) / r["price"] * 100
                    if spread <= 1.5:
                        agreements.append("%s %s levels cluster tightly around $%s-$%s." % (
                            r["ticker"], label, fmt_px(min(vals)), fmt_px(max(vals))))
                    elif spread > 4:
                        disagreements.append("%s %s levels are spread out ($%s-$%s, %.1f%% of price)." % (
                            r["ticker"], label, fmt_px(min(vals)), fmt_px(max(vals)), spread))
        for w in r["warnings"]:
            disagreements.append("%s flagged: %s." % (w.get("source") or "A source", w["message"]))
    shared = [r["ticker"] for r in rows if r["mentions"] >= 2]
    if shared:
        agreements.append("Tickers discussed by more than one source: %s." % ", ".join(shared))
    return {"direction": direction, "votes": votes, "sources_counted": n, "agreement_pct": agreement,
            "tickers": rows, "agreements": list(dict.fromkeys(agreements)),
            "disagreements": list(dict.fromkeys(disagreements))}


def _rng(r):
    if not r:
        return "n/a"
    return "$%s" % fmt_px(r[0]) if abs(r[0] - r[1]) < 0.005 else "$%s-$%s" % (fmt_px(r[0]), fmt_px(r[1]))


def local_plan(consensus: dict, sources: list, market_checked: bool) -> str:
    c = consensus
    lines = ["Consensus direction: %s (agreement %.0f%% across %d source%s; votes %s)." % (
        c["direction"], c["agreement_pct"], c["sources_counted"], "" if c["sources_counted"] == 1 else "s",
        ", ".join("%s %d" % (k, v) for k, v in c["votes"].items() if v) or "none")]
    top = c["tickers"][:6]
    if top:
        lines.append("")
        lines.append("Focus tickers and verified levels:")
        for r in top:
            bits = ["%s - %d source%s, consensus stance %s" % (r["ticker"], r["mentions"],
                                                               "" if r["mentions"] == 1 else "s", r["consensus_stance"])]
            if r["price"] is not None:
                bits.append("price $%s (%s)" % (fmt_px(r["price"]), fmt_pct(r["change_pct"])))
            bits.append("support %s" % _rng(r["support_range"]))
            bits.append("resistance %s" % _rng(r["resistance_range"]))
            if r["warnings"]:
                bits.append("%d price warning%s" % (len(r["warnings"]), "" if len(r["warnings"]) == 1 else "s"))
            lines.append("  - " + "; ".join(bits))
    lines.append("")
    lines.append("Plan:")
    d = c["direction"]
    if d == "Bullish":
        lines.append("  1. Lean long on strength, but only add on a confirmed hold above support or a breakout above resistance.")
    elif d == "Bearish":
        lines.append("  1. Stay defensive; avoid chasing bounces and favour shorts/hedges only after a rejection at resistance.")
    elif d == "Mixed":
        lines.append("  1. Sources disagree - trade smaller and wait for the first hour to confirm direction before committing.")
    else:
        lines.append("  1. No clear directional edge - wait for price to reach a consensus support or resistance before acting.")
    for r in top[:3]:
        if r["price"] is None:
            continue
        sup_ai = r["nearest_support"] is not None
        res_ai = r["nearest_resistance"] is not None
        sup = r["nearest_support"] if sup_ai else r["low_20d"]
        res = r["nearest_resistance"] if res_ai else r["high_20d"]
        tag = "" if sup_ai else " (20-day low)"
        tagr = "" if res_ai else " (20-day high)"
        if r["consensus_stance"] == "Bullish":
            lines.append("  - %s (bullish): look for entries near $%s%s; upside confirmation above $%s%s; "
                         "a close below $%s invalidates." % (r["ticker"], fmt_px(sup), tag, fmt_px(res), tagr, fmt_px(sup)))
        elif r["consensus_stance"] == "Bearish":
            lines.append("  - %s (bearish): watch for rejection near $%s%s; downside opens below $%s%s." % (
                r["ticker"], fmt_px(res), tagr, fmt_px(sup), tag))
        else:
            lines.append("  - %s (%s): range $%s%s - $%s%s; act only on a break of either side." % (
                r["ticker"], r["consensus_stance"].lower(), fmt_px(sup), tag, fmt_px(res), tagr))
    flagged = sorted({w.get("source") for r in c["tickers"] for w in r["warnings"] if w.get("source")})
    if flagged:
        lines.append("  2. Treat levels from %s with caution - cited prices look stale or inconsistent with the market." %
                     ", ".join(flagged))
    if not market_checked:
        lines.append("  Note: market price verification was skipped or unavailable; confirm levels on your chart.")
    lines.append("")
    lines.append("Risk: respect the nearest support as the invalidation level and size positions for the disagreement "
                 "between sources. For information only - not investment advice.")
    return "\n".join(lines)


def ai_plan(consensus: dict, sources: list, baseline: dict | None, outdir: Path, choice: str = "auto") -> dict:
    """Ask AIRouter-managed providers (balanced rotation + fallback) to write the plan."""
    result = {"provider": "local", "model": None, "text": "", "attempts": [], "note": ""}
    try:
        router = AIRouter(outdir)
    except Exception as exc:
        result["note"] = "AI router unavailable (%s)." % type(exc).__name__
        return result
    payload = {
        "consensus_direction": consensus["direction"], "agreement_pct": consensus["agreement_pct"],
        "votes": consensus["votes"],
        "sources": [{"name": s["name"], "kind": s.get("kind"), "bias": s["bias"], "tickers": s["tickers"][:10],
                     "key_points": s["key_points"], "flags": [f["message"] for f in s.get("flags", [])]}
                    for s in sources],
        "tickers": [{k: r[k] for k in ("ticker", "mentions", "stances", "consensus_stance", "price", "change_pct",
                                       "support_range", "resistance_range", "consensus_support",
                                       "consensus_resistance", "high_20d", "low_20d", "ema20", "ema50")}
                    | {"warnings": [w["message"] for w in r["warnings"]]} for r in consensus["tickers"][:12]],
        "agreements": consensus["agreements"][:10], "disagreements": consensus["disagreements"][:10],
        "baseline": ({"session": baseline.get("session_date"), "verdict": baseline.get("verdict"),
                      "score": baseline.get("score")} if baseline else None),
    }
    prompt = (
        "Several AI systems analysed the market for today. Below is a JSON comparison of their views plus VERIFIED "
        "market prices. Write the 'Best Possible Plan for Today' in at most 260 words, plain text, with these labelled "
        "parts:\nConsensus view: (1-2 sentences)\nBest setups: (bullet per top ticker with entry zone, target/resistance, "
        "invalidation/support using ONLY the verified prices and consensus levels given)\nWhere sources disagree: "
        "(1-2 sentences)\nRisk management: (1-2 sentences)\n"
        "Do not invent prices. Ignore levels flagged as stale or inconsistent.\n\n"
        + json.dumps(json_safe(payload), indent=1)
    )
    order = _ordered_providers(router, router.statuses(), choice)
    for s in order:
        if s["status"] != "ready":
            if s["enabled"]:
                result["attempts"].append({"provider": s["name"], "result": s["status"], "detail": s["detail"]})
            continue
        p = next(x for x in router.providers if x["name"] == s["name"])
        key = os.environ.get(p.get("api_key_env", ""), "").strip()
        try:
            text = call_provider(p, key, prompt)
            _count_call(router, s["name"])
            if text and text.strip():
                result.update({"provider": s["name"], "model": p.get("model"), "text": text.strip()})
                result["attempts"].append({"provider": s["name"], "result": "ok", "detail": "plan generated"})
                return result
            result["attempts"].append({"provider": s["name"], "result": "empty", "detail": "empty response"})
        except AIError as exc:
            _count_call(router, s["name"], exc.detail)
            result["attempts"].append({"provider": s["name"], "result": exc.status, "detail": exc.detail})
        except Exception as exc:
            result["attempts"].append({"provider": s["name"], "result": "error", "detail": type(exc).__name__})
    result["note"] = "No AI provider produced a plan; built-in consensus plan used."
    bad = [a for a in result["attempts"] if a["result"] not in ("no_key", "disabled")]
    if bad:
        result["note"] += " Attempts: " + "; ".join("%s: %s" % (a["provider"], a["detail"]) for a in bad)
    return result


# --------------------------------------------------------------------------- #
# Output: terminal
# --------------------------------------------------------------------------- #
def print_terminal(res: dict, plain: bool) -> None:
    c = res["consensus"]
    if plain or not HAVE_RICH:
        print("=" * 78)
        print("AI Consensus Report - %s   (generated %s)" % (res["date"], res["generated"]))
        print("Inputs: %s" % res["input_folder"])
        print("=" * 78)
        print("Consensus direction: %s | Agreement: %.0f%% | Votes: %s" % (
            c["direction"], c["agreement_pct"], ", ".join("%s %d" % kv for kv in c["votes"].items())))
        print("\nSources:")
        for s in res["sources"]:
            print("  - %-22s %-8s %-8s tickers: %s%s" % (
                s["name"], s.get("kind", "file"), s["bias"], ", ".join(s["tickers"][:8]) or "-",
                ("  [%d flag(s)]" % len(s["flags"])) if s["flags"] else ""))
            for f in s["flags"]:
                print("      ! " + f["message"])
        print("\nTicker consensus:")
        print("  %-7s %4s %-9s %10s %-19s %-19s %s" % ("Ticker", "Src", "Stance", "Price", "Support", "Resistance", "Warn"))
        for r in c["tickers"][:15]:
            print("  %-7s %4d %-9s %10s %-19s %-19s %s" % (
                r["ticker"], r["mentions"], r["consensus_stance"], fmt_px(r["price"]), _rng(r["support_range"]),
                _rng(r["resistance_range"]), len(r["warnings"]) or ""))
        if c["agreements"]:
            print("\nAgreements:")
            for a in c["agreements"]:
                print("  + " + a)
        if c["disagreements"]:
            print("\nDisagreements / warnings:")
            for a in c["disagreements"]:
                print("  - " + a)
        print("\nBest Possible Plan for Today (%s):\n%s" % (res["plan"]["provider"], res["plan"]["text"]))
        return
    con = Console()
    col = {"Bullish": "green", "Bearish": "red"}.get(c["direction"], "yellow")
    con.print(Panel("[bold %s]%s[/]   Agreement [bold]%.0f%%[/]   Votes: %s\n[dim]Inputs: %s · Generated %s[/]" % (
        col, c["direction"], c["agreement_pct"], ", ".join("%s %d" % kv for kv in c["votes"].items()),
        res["input_folder"], res["generated"]), title="AI Consensus Report - %s" % res["date"], box=box.ROUNDED))
    t = Table(title="Sources", box=box.SIMPLE_HEAVY)
    for colname in ("Source", "Kind", "Bias", "Conf.", "Tickers", "Flags"):
        t.add_column(colname)
    for s in res["sources"]:
        bc = {"Bullish": "green", "Bearish": "red"}.get(s["bias"], "yellow")
        fl = "\n".join("[red]%s[/]" % f["message"] for f in s["flags"])
        t.add_row(s["name"], s.get("kind", "file"), "[%s]%s[/]" % (bc, s["bias"]), "%.2f" % s["bias_confidence"],
                  ", ".join(s["tickers"][:8]) or "-", fl or "0")
    con.print(t)
    t = Table(title="Ticker consensus & verified levels", box=box.SIMPLE_HEAVY)
    for colname, j in (("Ticker", "left"), ("Src", "right"), ("Stance", "left"), ("Price", "right"),
                       ("Chg", "right"), ("Support range", "right"), ("Resistance range", "right"),
                       ("EMA20 / EMA50", "right"), ("Warnings", "right")):
        t.add_column(colname, justify=j)
    for r in c["tickers"][:15]:
        bc = {"Bullish": "green", "Bearish": "red"}.get(r["consensus_stance"], "yellow")
        t.add_row(r["ticker"], str(r["mentions"]), "[%s]%s[/]" % (bc, r["consensus_stance"]), fmt_px(r["price"]),
                  fmt_pct(r["change_pct"]), _rng(r["support_range"]), _rng(r["resistance_range"]),
                  "%s / %s" % (fmt_px(r["ema20"]), fmt_px(r["ema50"])),
                  "[red]%d[/]" % len(r["warnings"]) if r["warnings"] else "")
    con.print(t)
    if c["agreements"]:
        con.print(Panel("\n".join("[green]+[/] " + a for a in c["agreements"]), title="Agreements", box=box.ROUNDED))
    if c["disagreements"]:
        con.print(Panel("\n".join("[red]-[/] " + a for a in c["disagreements"]), title="Disagreements / warnings",
                        box=box.ROUNDED))
    con.print(Panel(res["plan"]["text"], title="Best Possible Plan for Today (%s%s)" % (
        res["plan"]["provider"], (", " + res["plan"]["model"]) if res["plan"].get("model") else ""), box=box.ROUNDED))


# --------------------------------------------------------------------------- #
# Output: HTML (same dark theme as morning_brief.py)
# --------------------------------------------------------------------------- #
def export_html(res: dict, path: Path) -> None:
    c = res["consensus"]
    dc = bias_class(c["direction"])
    agree = max(0.0, min(100.0, float(c["agreement_pct"])))

    src_rows = ""
    for s in res["sources"]:
        lv_bits = []
        for t, lv in (s.get("levels") or {}).items():
            parts = []
            if lv.get("cited_prices"):
                parts.append("px " + ", ".join(fmt_px(x) for x in lv["cited_prices"][:3]))
            if lv.get("supports"):
                parts.append("S " + ", ".join(fmt_px(x) for x in lv["supports"][:4]))
            if lv.get("resistances"):
                parts.append("R " + ", ".join(fmt_px(x) for x in lv["resistances"][:4]))
            if lv.get("targets"):
                parts.append("T " + ", ".join(fmt_px(x) for x in lv["targets"][:3]))
            if parts:
                lv_bits.append("<b>%s</b>: %s" % (h(t), h(" · ".join(parts))))
        flags = "".join("<div><span class='badge bad'>&#9888; %s</span> <span class='small'>%s</span></div>" % (
            h(f["ticker"]), h(f["message"])) for f in s.get("flags", []))
        if not flags:
            flags = ("<span class='badge ok'>&#10003; prices consistent</span>" if res["market_checked"]
                     else "<span class='muted small'>not checked</span>")
        kp = "".join("<li>%s</li>" % h(k) for k in s.get("key_points", []))
        src_rows += ("<tr><td><b>%s</b><div class='muted small'>%s · %s</div></td>"
                     "<td class='%s'><b>%s</b><div class='muted small'>conf %.2f</div></td>"
                     "<td>%s</td><td class='small'>%s</td><td><ul class='kp'>%s</ul></td><td>%s</td></tr>") % (
            h(s["name"]), h(s.get("file", "")), h(s.get("kind", "file")), bias_class(s["bias"]), h(s["bias"]),
            s["bias_confidence"], h(", ".join(s["tickers"][:10]) or "—"), "<br>".join(lv_bits) or "—",
            kp or "<li class='muted'>—</li>", flags)

    tick_rows = ""
    for r in c["tickers"]:
        stances = ", ".join("%s: <span class='%s'>%s</span>" % (h(k), bias_class(v), h(v)) for k, v in r["stances"].items())
        warn = "".join("<div><span class='badge bad'>&#9888; %s</span> <span class='small'>%s</span></div>" % (
            h(w.get("source", "")), h(w["message"])) for w in r["warnings"])
        if not warn:
            warn = "<span class='badge ok'>&#10003;</span>" if r["price"] is not None else "<span class='muted small'>not verified</span>"
        chg = r["change_pct"]
        tick_rows += ("<tr><td><b>%s</b></td><td class='num'>%d</td><td class='%s'><b>%s</b>"
                      "<div class='muted small'>%.0f%% agree</div></td><td class='small'>%s</td>"
                      "<td class='num'>%s</td><td class='num %s'>%s</td><td class='num'>%s / %s</td>"
                      "<td class='num'>%s / %s</td><td class='num'>%s</td><td class='num'>%s</td><td>%s</td></tr>") % (
            h(r["ticker"]), r["mentions"], bias_class(r["consensus_stance"]), h(r["consensus_stance"]),
            r["stance_agreement_pct"], stances, fmt_px(r["price"]),
            "up" if is_num(chg) and chg > 0 else "down" if is_num(chg) and chg < 0 else "muted", fmt_pct(chg),
            fmt_px(r["low_20d"]), fmt_px(r["high_20d"]), fmt_px(r["ema20"]), fmt_px(r["ema50"]),
            h(_rng(r["support_range"])), h(_rng(r["resistance_range"])), warn)

    agree_html = "".join("<li>%s</li>" % h(a) for a in c["agreements"]) or "<li class='muted'>No clear agreements found.</li>"
    dis_html = "".join("<li>%s</li>" % h(a) for a in c["disagreements"]) or "<li class='muted'>No disagreements found.</li>"
    votes_html = "".join("<span class='chip %s'>%s <small>%d</small></span>" % (
        {"Bullish": "up", "Bearish": "down"}.get(k, ""), h(k), v) for k, v in c["votes"].items())
    notes_html = "".join("<li>%s</li>" % h(n) for n in res["notes"]) or "<li class='muted'>none</li>"
    plan = res["plan"]
    plan_src = plan["provider"] + ((", " + plan["model"]) if plan.get("model") else "")
    local_block = ""
    if plan["provider"] != "local" and plan.get("local_text"):
        local_block = "<details><summary class='muted'>Show built-in rule-based plan</summary><pre>%s</pre></details>" % h(
            plan["local_text"])
    plan_note = ("<p class='muted small'>%s</p>" % h(plan.get("note"))) if plan.get("note") else ""

    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Consensus Report — {h(res['date'])}</title>
<style>
:root{{--bg:#0b0f17;--panel:#121826;--panel2:#182033;--line:#243049;--txt:#e6ebf5;--muted:#8b97ad;--up:#22c55e;--down:#ef4444;--flat:#f59e0b;--accent:#38bdf8}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
header{{padding:22px 28px;border-bottom:1px solid var(--line);background:linear-gradient(90deg,#0f172a,#111c33)}}
h1{{margin:0;font-size:22px}} h2{{font-size:17px;margin:26px 0 10px}}
.muted{{color:var(--muted)}} .small{{font-size:12px}} .up{{color:var(--up)}} .down{{color:var(--down)}} .flat{{color:var(--flat)}}
main{{padding:10px 28px 40px;max-width:1400px;margin:auto}}
.card{{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;margin:10px 0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}}
.hero{{display:flex;gap:24px;align-items:center;flex-wrap:wrap}}
.verdict{{font-size:30px;font-weight:700}}
.meter{{flex:1;min-width:260px}} .meter .track{{height:14px;border-radius:7px;background:#1f2a40;overflow:hidden}}
.meter .fill{{height:14px;background:linear-gradient(90deg,#ef4444,#f59e0b 50%,#22c55e)}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{color:var(--muted);font-weight:600;white-space:nowrap}} td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
tr:hover td{{background:var(--panel2)}}
.chip{{display:inline-block;padding:3px 8px;margin:3px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);font-weight:600}}
.chip.down{{border-color:#7f1d1d}} .chip.up{{border-color:#14532d}} .chip small{{font-weight:400;color:var(--muted)}}
.badge{{display:inline-block;font-size:11px;padding:1px 7px;border-radius:6px;border:1px solid var(--line);margin:2px 4px 2px 0}}
.badge.bad{{border-color:#7f1d1d;color:#fca5a5;background:#2a1416}} .badge.ok{{border-color:#14532d;color:#86efac}}
ul.kp{{margin:0;padding-left:16px}} ul li{{margin:3px 0}}
.plan{{white-space:pre-wrap;font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;margin:0}}
pre{{white-space:pre-wrap;color:var(--muted)}}
.scroll{{overflow-x:auto}}
footer{{color:var(--muted);font-size:12px;padding:20px 28px;border-top:1px solid var(--line)}}
</style></head><body>
<header>
<h1>AI Consensus Report <span class='muted' style='font-weight:400'>· Morning Market Direction Utility</span></h1>
<div>Date: <b>{h(res['date'])}</b> · {len(res['sources'])} source(s) compared · Generated {h(res['generated'])}</div>
<div class='muted small' style='margin-top:6px'>Inputs: {h(res['input_folder'])} · Market verification: {h('on' if res['market_checked'] else 'skipped / unavailable')}</div>
</header>
<main>
<section class='card hero'>
  <div><div class='muted small'>Consensus direction</div><div class='verdict {dc}'>{h(c['direction'])}</div><div>{votes_html}</div></div>
  <div class='meter'><div class='muted small'>Agreement score: <b>{agree:.0f}%</b></div>
    <div class='track'><div class='fill' style='width:{agree:.0f}%'></div></div></div>
</section>

<h2>Best Possible Plan for Today <span class='muted small'>· {h(plan_src)}</span></h2>
<div class='card'><pre class='plan'>{h(plan['text'])}</pre>{plan_note}{local_block}</div>

<h2>Side-by-side AI comparison</h2>
<div class='card scroll'><table><tr><th>Source</th><th>Bias</th><th>Tickers</th><th>Cited levels</th><th>Key points</th><th>Price check</th></tr>{src_rows}</table></div>

<h2>Ticker consensus &amp; verified support / resistance</h2>
<div class='card scroll'><table><tr><th>Ticker</th><th class='num'>Sources</th><th>Consensus</th><th>Stance by source</th>
<th class='num'>Price</th><th class='num'>Chg</th><th class='num'>20d Low / High</th><th class='num'>EMA20 / EMA50</th>
<th class='num'>Support range</th><th class='num'>Resistance range</th><th>Checks</th></tr>{tick_rows or "<tr><td colspan='11' class='muted'>No tickers found.</td></tr>"}</table>
<p class='muted small'>Flag rules: cited current price more than {PRICE_TOLERANCE_PCT:.0f}% away from the actual price; support more than {LEVEL_TOLERANCE_PCT:.0f}% above the actual price; resistance more than {LEVEL_TOLERANCE_PCT:.0f}% below it. Flagged levels are excluded from the consensus ranges.</p></div>

<div class='grid'>
<div><h2>Agreements</h2><div class='card'><ul>{agree_html}</ul></div></div>
<div><h2>Disagreements &amp; warnings</h2><div class='card'><ul>{dis_html}</ul></div></div>
</div>

<h2>Run notes</h2>
<div class='card'><ul class='small muted'>{notes_html}</ul></div>
</main>
<footer>AI Consensus Analyzer v{VERSION} · For information only — not investment advice.</footer>
</body></html>"""
    path.write_text(doc, encoding="utf-8")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def open_in_browser(path: Path):
    try:
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            print("No graphical display detected; open the dashboard manually: %s" % path)
            return
        webbrowser.open(path.resolve().as_uri())
    except Exception as exc:
        print("Could not open browser (%s). Open manually: %s" % (exc, path))


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="ai_consensus.py",
        description="Compare market analyses from different AI systems, verify cited prices against real market "
                    "data, and produce the Best Possible Plan for Today.")
    p.add_argument("--input-dir", help="Folder with AI analysis files (default ai_inputs/YYYY-MM-DD, "
                                       "falling back to ai_inputs/).")
    p.add_argument("--date", help="Date YYYY-MM-DD for the input folder and report names (default today, America/Chicago).")
    p.add_argument("--with-live-ai", action="store_true",
                   help="Also ask every ready AI provider in ai_providers.json for a fresh take and include it.")
    p.add_argument("--no-ai", action="store_true", help="Do not call AI providers; use the built-in consensus plan.")
    p.add_argument("--ai", default="auto", metavar="PROVIDER",
                   help="Force one AI provider for the synthesis (default auto = balanced rotation).")
    p.add_argument("--no-market-check", action="store_true", help="Skip fetching real market prices (offline mode).")
    p.add_argument("--no-mcp", action="store_true", help="Do not use configured data providers for quotes (Yahoo Finance only).")
    p.add_argument("--no-baseline", action="store_true", help="Do not include the morning_brief.py summary as a baseline.")
    p.add_argument("--no-browser", action="store_true", help="Do not open the HTML dashboard in the browser.")
    p.add_argument("--plain", action="store_true", help="Plain-text terminal output (no rich formatting).")
    p.add_argument("--outdir", default=str(REPORTS_DIR), help="Folder for reports (default ./reports).")
    p.add_argument("--tz", default=LOCAL_TZ, help="Timezone used for 'today' (default America/Chicago).")
    p.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    load_dotenv()
    t0 = time.time()
    try:
        tz = ZoneInfo(args.tz)
    except (ZoneInfoNotFoundError, ValueError):
        print("Unknown timezone '%s', falling back to America/Chicago." % args.tz)
        tz = ZoneInfo(LOCAL_TZ)
    now = datetime.now(tz)
    date_str = args.date or now.date().isoformat()
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        print("--date must be YYYY-MM-DD")
        return 2
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    notes = []

    folder, files = discover_inputs(args, date_str, notes)
    raw_sources = []
    for f in files:
        text, note = read_input_file(f)
        if note:
            notes.append(note)
            print("[note] " + note)
        if text is None or not text.strip():
            if text is not None:
                notes.append("skipped %s: empty file" % f.name)
            continue
        raw_sources.append({"name": source_name_from_filename(f), "file": f.name, "kind": "file", "text": text})
    unique_names(raw_sources)

    baseline = None
    if not args.no_baseline:
        sp = find_summary(date_str, outdir)
        if sp is None and outdir.resolve() != REPORTS_DIR.resolve():
            sp = find_summary(date_str, REPORTS_DIR)
        if sp:
            baseline = baseline_from_summary(sp)
            if baseline:
                notes.append("Quantitative baseline loaded from reports/%s." % sp.name)
        else:
            notes.append("No morning_brief.py summary found in reports/.")

    if not raw_sources and not baseline:
        print("No AI input files found in %s." % folder)
        print("Drop .txt/.md/.json/.csv/.html/.pdf files into %s (or ai_inputs/) and run again, "
              "or pass --input-dir <folder>." % (INPUTS_DIR / date_str))
        return 1
    if not raw_sources:
        notes.append("No AI input files found; comparing only the morning brief baseline.")

    known = set(COMMON_TICKERS) | load_watchlist_symbols()
    sources = [analyse_source(s, known) for s in raw_sources]

    rank = {}
    for s in sources:
        for t in s["tickers"]:
            rank[t] = rank.get(t, 0) + 1
    top_tickers = sorted(rank, key=lambda t: (-rank[t], t))[:MAX_TICKERS_CHECKED]

    market = {}
    if args.no_market_check:
        notes.append("Market price verification skipped (--no-market-check).")
    else:
        market = fetch_market(top_tickers, notes, use_mcp=not args.no_mcp, outdir=REPORTS_DIR)
    if baseline:
        for sym, px in (baseline.get("summary_prices") or {}).items():
            if sym in top_tickers and (sym not in market or not is_num(market[sym].get("price"))):
                market.setdefault(sym, {}).update({"price": px, "price_source": "morning brief summary"})

    if args.with_live_ai and not args.no_ai:
        ticks = ", ".join(top_tickers) or "SPY, QQQ"
        prompt = ("Give your market analysis for today for these tickers: %s.\n"
                  "For each ticker state the bias (Bullish/Bearish/Neutral), the current price if known, and key "
                  "support and resistance levels with $ prices. Start with 'Overall bias: ...'. "
                  "Plain text, under 350 words. Use only the verified data below for prices.\n\n"
                  "Verified market data:\n%s" % (ticks, market_context_text(market, baseline) or "(not available)"))
        live = query_live_providers(prompt, REPORTS_DIR, notes)
        sources += [analyse_source(s, known) for s in live]
    elif args.with_live_ai:
        notes.append("--with-live-ai ignored because --no-ai was given.")

    if baseline:
        b = analyse_source(baseline, known)
        # keep the baseline focused on the tickers the AI files discuss (+ the main index ETFs)
        focus = set(rank) | {"SPY", "QQQ"}
        b["tickers"] = [t for t in b["tickers"] if t in focus]
        b["ticker_stances"] = {t: v for t, v in b["ticker_stances"].items() if t in focus}
        b["levels"] = {t: v for t, v in b["levels"].items() if t in focus}
        v = (baseline.get("verdict") or "").lower()
        if "bull" in v:
            b["bias"] = "Bullish"
        elif "bear" in v:
            b["bias"] = "Bearish"
        elif "neutral" in v or "choppy" in v:
            b["bias"] = "Neutral"
        b.pop("summary_prices", None)
        sources.append(b)

    flags = verify_sources(sources, market) if market else []
    for s in sources:
        s.setdefault("flags", [])
    consensus = build_consensus(sources, market)
    local_text = local_plan(consensus, sources, bool(market))
    if args.no_ai:
        plan = {"provider": "local", "model": None, "text": local_text,
                "note": "AI synthesis disabled (--no-ai); built-in consensus plan used.", "attempts": []}
    else:
        plan = ai_plan(consensus, sources, baseline, REPORTS_DIR, args.ai)
        if not (plan.get("text") or "").strip():
            plan["text"] = local_text
            plan["provider"] = "local"
    plan["local_text"] = local_text

    gen = datetime.now(tz)
    res = {
        "utility": "AI Consensus Analyzer", "version": VERSION, "date": date_str,
        "generated": gen.strftime("%a %b %d, %Y %I:%M %p ") + tz_label(gen), "tz": str(getattr(tz, "key", tz)),
        "input_folder": str(folder), "input_files": [f.name for f in files],
        "market_checked": bool(market), "market": market,
        "baseline": ({k: baseline.get(k) for k in ("file", "session_date", "verdict", "score")} if baseline else None),
        "sources": [{k: v for k, v in s.items() if k not in ("text", "summary_prices")} for s in sources],
        "flags": flags, "consensus": consensus, "plan": plan, "notes": notes,
    }
    json_path = outdir / ("%s_consensus.json" % date_str)
    html_path = outdir / ("%s_consensus.html" % date_str)
    json_path.write_text(json.dumps(json_safe(res), indent=2, ensure_ascii=False), encoding="utf-8")
    export_html(json_safe(res), html_path)

    print_terminal(res, plain=args.plain or not HAVE_RICH)
    if notes:
        print("\nNotes:")
        for n in notes:
            print("  - " + n)
    print("\nReports saved:\n  HTML : %s\n  JSON : %s" % (html_path, json_path))
    print("Done in %.1fs" % (time.time() - t0))
    if not args.no_browser and sys.stdout.isatty():
        open_in_browser(html_path)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
