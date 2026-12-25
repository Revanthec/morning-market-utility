"""
MCP Server Manager & Quota-Aware Router
======================================
Loads mcp_servers.json, tracks per-server daily usage in reports/usage_state.json
(auto-reset every day at midnight America/Chicago), probes enabled remote
Streamable-HTTP MCP servers, and routes each data category (technicals/breadth,
news, retail sentiment) to the best available server - falling back to the next
eligible server and finally to the built-in free providers.

Nothing in this module raises to the caller: every failure is recorded as a status.
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
from urllib.parse import quote
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

BASE_DIR = Path(__file__).resolve().parent
MCP_CONFIG = BASE_DIR / "mcp_servers.json"
USAGE_TZ = ZoneInfo("America/Chicago")
CATEGORIES = ("technicals", "news", "sentiment")
BUILTIN = {
    "technicals": "Built-in: Yahoo Finance (yfinance)",
    "news": "Built-in: Yahoo Finance news + Google News/Yahoo RSS",
    "sentiment": "Built-in: Stocktwits public stream",
}
_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# .env loader (shared, dependency-free)
# --------------------------------------------------------------------------- #
def load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ (existing env vars win)."""
    path = path or (BASE_DIR / ".env")
    try:
        if not path.exists():
            return
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.lower().startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Daily usage state (shared with ai_router)
# --------------------------------------------------------------------------- #
def usage_today() -> str:
    return datetime.now(USAGE_TZ).date().isoformat()


def load_usage(state_path: Path) -> dict:
    today = usage_today()
    state = {"date": today, "timezone": "America/Chicago", "mcp": {}, "ai": {}}
    try:
        if state_path.exists():
            old = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and old.get("date") == today:
                state["mcp"] = old.get("mcp") or {}
                state["ai"] = old.get("ai") or {}
    except Exception:
        pass
    return state


def save_usage(state_path: Path, state: dict) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(state_path)
    except Exception:
        pass


def get_used(state: dict, group: str, name: str) -> int:
    try:
        return int((state.get(group) or {}).get(name, {}).get("used", 0))
    except Exception:
        return 0


def add_used(state: dict, group: str, name: str, n: int = 1, error: str | None = None) -> None:
    with _LOCK:
        g = state.setdefault(group, {})
        e = g.setdefault(name, {"used": 0, "errors": 0})
        e["used"] = int(e.get("used", 0)) + n
        if error:
            e["errors"] = int(e.get("errors", 0)) + 1
            e["last_error"] = str(error)[:200]
        e["last_call"] = datetime.now(USAGE_TZ).strftime("%H:%M:%S %Z")


def remaining(limit, used: int):
    if limit is None:
        return None
    try:
        return max(0, int(limit) - int(used))
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Minimal Streamable-HTTP MCP client
# --------------------------------------------------------------------------- #
class MCPError(Exception):
    def __init__(self, status: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _parse_body(resp) -> dict:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    text = resp.text or ""
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:")):
        last = None
        for line in text.splitlines():
            if line.startswith("data:"):
                try:
                    obj = json.loads(line[5:].strip())
                    if isinstance(obj, dict) and ("result" in obj or "error" in obj):
                        last = obj
                except Exception:
                    continue
        return last or {}
    try:
        return resp.json()
    except Exception:
        return {}



def _auth_cfg(server: dict) -> dict:
    a = server.get("auth") or {}
    return a if isinstance(a, dict) else {}


def auth_token(server: dict):
    """Return the configured secret for a server (env var first, then inline token)."""
    a = _auth_cfg(server)
    tok = None
    if a.get("token_env"):
        tok = (os.environ.get(a["token_env"]) or "").strip() or None
    if not tok and a.get("token"):
        tok = str(a["token"]).strip() or None
    return tok


def alpaca_secret(server: dict) -> str:
    auth = _auth_cfg(server)
    for k in (auth.get("secret_envs") or ["ALPACA_SECRET_KEY", "ALPACA_API_SECRET", "ALPACA_API_secret"]):
        v = os.environ.get(str(k), "").strip()
        if v:
            return v
    return ""


def auth_problem(server: dict):
    """Return (status, detail) if the server cannot be used without a network call, else None."""
    a = _auth_cfg(server)
    typ = str(a.get("type") or ("bearer" if a.get("token_env") else "none")).lower()
    if typ == "oauth":
        return "oauth_required", "uses interactive OAuth sign-in, which this desktop utility cannot perform"
    if typ == "none":
        return None
    if a.get("token_env") and not auth_token(server):
        return "missing_key", "set %s in .env to activate" % a["token_env"]
    return None


class MCPClient:
    def __init__(self, server: dict, timeout: float = 8.0):
        self.server = server
        self.url = server.get("url", "")
        self.timeout = float(server.get("timeout_seconds") or timeout)
        self.session_id = None
        self.calls = 0
        self.tools: list = []
        self.protocol = server.get("protocol_version", "2025-03-26")

    def headers(self) -> dict:
        hd = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        auth = _auth_cfg(self.server)
        typ = str(auth.get("type") or ("bearer" if auth.get("token_env") else "none")).lower()
        token = auth_token(self.server)
        if token and typ in ("bearer", "header"):
            if typ == "bearer":
                hd[auth.get("header", "Authorization")] = (auth.get("scheme", "Bearer") + " " + token).strip()
            else:
                scheme = auth.get("scheme", "")
                hd[auth.get("header", "X-API-Key")] = ((scheme + " ") if scheme else "") + token
        for k, v in (self.server.get("headers") or {}).items():
            if isinstance(v, str) and v.startswith("$") and len(v) > 1:
                v = os.environ.get(v[1:], "")
            hd[k] = v
        if self.session_id:
            hd["Mcp-Session-Id"] = self.session_id
        return hd

    def request_url(self) -> str:
        auth = _auth_cfg(self.server)
        typ = str(auth.get("type") or "none").lower()
        token = auth_token(self.server)
        if typ == "query" and token:
            sep = "&" if "?" in self.url else "?"
            return self.url + sep + quote(str(auth.get("param", "apikey"))) + "=" + quote(token)
        return self.url

    def _post(self, payload: dict, expect_response=True):
        if requests is None:
            raise MCPError("error", "requests not installed")
        self.calls += 1
        try:
            resp = requests.post(self.request_url(), json=payload, headers=self.headers(), timeout=self.timeout)
        except requests.exceptions.Timeout:
            raise MCPError("timeout", "timed out after %gs" % self.timeout)
        except requests.exceptions.RequestException as exc:
            raise MCPError("unreachable", type(exc).__name__)
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if resp.status_code in (401, 403):
            hint = "authentication required (OAuth sign-in or bearer token)" if resp.status_code == 401 \
                else "access forbidden"
            raise MCPError("auth_required", "HTTP %d: %s" % (resp.status_code, hint))
        if resp.status_code == 429:
            raise MCPError("rate_limited", "HTTP 429: rate limit / quota exceeded")
        if resp.status_code >= 400:
            raise MCPError("error", "HTTP %d" % resp.status_code)
        if not expect_response:
            return {}
        body = _parse_body(resp)
        if isinstance(body, dict) and body.get("error"):
            err = body["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            low = msg.lower()
            if "quota" in low or "limit" in low or "rate" in low:
                raise MCPError("quota_exhausted", "server error: " + msg[:120])
            raise MCPError("error", "server error: " + msg[:120])
        return body

    def initialize(self) -> dict:
        if self.server.get("protocol") == "rest_twelvedata":
            return {"serverInfo": {"name": "Twelve Data API"}}
        if self.server.get("protocol") == "rest_alpaca":
            return {"serverInfo": {"name": "Alpaca Market Data API"}}
        body = self._post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": self.protocol, "capabilities": {},
            "clientInfo": {"name": "morning-market-utility", "version": "1.0.0"}}})
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_response=False)
        except MCPError:
            pass
        return (body or {}).get("result", {}) if isinstance(body, dict) else {}

    def list_tools(self) -> list:
        if self.server.get("protocol") == "rest_twelvedata":
            self.tools = [{"name": "quote"}, {"name": "time_series"}]
            return self.tools
        if self.server.get("protocol") == "rest_alpaca":
            self.tools = [{"name": "snapshots"}, {"name": "bars"}]
            return self.tools
        body = self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = ((body or {}).get("result") or {}).get("tools") or []
        self.tools = tools if isinstance(tools, list) else []
        return self.tools

    def call_tool(self, name: str, arguments: dict) -> dict:
        if self.server.get("protocol") == "rest_alpaca":
            if requests is None:
                raise MCPError("error", "requests not installed")
            sec = alpaca_secret(self.server)
            if not sec:
                raise MCPError("missing_key", "set ALPACA_SECRET_KEY in .env to activate")
            syms = (arguments or {}).get("symbols") or (arguments or {}).get("symbol") or "SPY,QQQ,DIA"
            if isinstance(syms, list):
                syms = ",".join(str(x) for x in syms[:5])
            self.calls += 1
            try:
                resp = requests.get(
                    self.url,
                    params={"symbols": syms, "feed": "iex"},
                    headers={"APCA-API-KEY-ID": auth_token(self.server), "APCA-API-SECRET-KEY": sec},
                    timeout=self.timeout,
                )
            except requests.exceptions.Timeout:
                raise MCPError("timeout", "timed out after %gs" % self.timeout)
            except requests.exceptions.RequestException as exc:
                raise MCPError("unreachable", type(exc).__name__)
            if resp.status_code in (401, 403):
                raise MCPError("auth_required", "HTTP %d: invalid Alpaca API key or secret" % resp.status_code)
            if resp.status_code == 429:
                raise MCPError("rate_limited", "HTTP 429: Alpaca rate limit exceeded")
            if resp.status_code >= 400:
                raise MCPError("error", "HTTP %d: %s" % (resp.status_code, (resp.text or "")[:100]))
            data = resp.json()
            rows = []
            if isinstance(data, dict):
                for sym, snap in data.items():
                    if not isinstance(snap, dict):
                        continue
                    lt = snap.get("latestTrade") or {}
                    db = snap.get("dailyBar") or {}
                    pb = snap.get("prevDailyBar") or {}
                    price = lt.get("p") or db.get("c")
                    prev = pb.get("c")
                    chg = ((float(price) - float(prev)) / float(prev) * 100.0) if (price and prev) else None
                    rows.append({"symbol": sym, "price": price, "change_pct": round(chg, 3) if chg is not None else None})
            return {"content": [{"type": "text", "text": json.dumps({"quotes": rows})}]}
        if self.server.get("protocol") == "rest_twelvedata":
            if requests is None:
                raise MCPError("error", "requests not installed")
            syms = (arguments or {}).get("symbols") or (arguments or {}).get("symbol") or "SPY,QQQ,DIA"
            if isinstance(syms, list):
                syms = ",".join(str(x) for x in syms[:5])
            self.calls += 1
            try:
                resp = requests.get(self.url, params={"symbol": syms, "apikey": auth_token(self.server)}, timeout=self.timeout)
            except requests.exceptions.Timeout:
                raise MCPError("timeout", "timed out after %gs" % self.timeout)
            except requests.exceptions.RequestException as exc:
                raise MCPError("unreachable", type(exc).__name__)
            if resp.status_code in (401, 403):
                raise MCPError("auth_required", "HTTP %d: invalid Twelve Data API key" % resp.status_code)
            if resp.status_code == 429:
                raise MCPError("rate_limited", "HTTP 429: Twelve Data rate limit exceeded")
            if resp.status_code >= 400:
                raise MCPError("error", "HTTP %d" % resp.status_code)
            data = resp.json()
            if isinstance(data, dict) and data.get("status") == "error":
                msg = str(data.get("message") or data)
                low = msg.lower()
                if "credit" in low or "limit" in low or "quota" in low:
                    raise MCPError("quota_exhausted", msg[:120])
                if "apikey" in low or "api key" in low:
                    raise MCPError("auth_required", msg[:120])
                raise MCPError("error", msg[:120])
            rows = []
            items = [data] if isinstance(data, dict) and "symbol" in data else (list(data.values()) if isinstance(data, dict) else [])
            for it in items:
                if isinstance(it, dict) and it.get("symbol"):
                    rows.append({
                        "symbol": it.get("symbol"),
                        "price": it.get("close") or it.get("price"),
                        "change_pct": it.get("percent_change"),
                    })
            return {"content": [{"type": "text", "text": json.dumps({"quotes": rows})}]}
        body = self._post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments or {}}})
        return (body or {}).get("result", {}) if isinstance(body, dict) else {}


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
def is_live_market_hours(now=None) -> bool:
    """True during Mon-Fri 08:00-16:00 America/New_York (pre-market lead-in + regular session)."""
    from datetime import datetime, timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/New_York")
    except Exception:
        tz = timezone(timedelta(hours=-5))
    dt = now.astimezone(tz) if now is not None else datetime.now(tz)
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return (8 * 60) <= mins < (16 * 60)


class MCPRouter:
    def __init__(self, state_dir: Path, config_path: Path = MCP_CONFIG, probe: bool = True, lazy: bool = True):
        self.state_path = Path(state_dir) / "usage_state.json"
        self.config_path = config_path
        self.probe_enabled = probe
        self.lazy_probe = lazy
        self.routing_strategy = "balanced"
        self.state = load_usage(self.state_path)
        self.servers = self._load_config()
        self.clients: dict = {}
        self.status: dict = {}
        self.routing: dict = {}
        self.checked = False
        self._minute_hist: dict = {}

    def _load_config(self) -> list:
        if not self.config_path.exists():
            return []
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("routing_strategy"):
                self.routing_strategy = str(cfg["routing_strategy"]).lower()
            servers = cfg.get("servers", []) if isinstance(cfg, dict) else cfg
            return [s for s in (servers or []) if isinstance(s, dict) and s.get("name")]
        except Exception as exc:
            print("[warn] Could not read %s: %s. MCP routing disabled." % (self.config_path.name, exc))
            return []

    def _connect_one(self, s: dict, info: dict) -> MCPClient | None:
        name = s["name"]
        if name in self.clients:
            return self.clients[name]
        limit = s.get("daily_limit")
        client = MCPClient(s)
        try:
            init = client.initialize()
            try:
                tools = client.list_tools()
            except MCPError:
                tools = []
            info["tools"] = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
            srv = (init or {}).get("serverInfo") or {}
            info["status"] = "ok"
            info["detail"] = "connected%s, %d tools" % (
                (" to " + str(srv.get("name"))) if srv.get("name") else "", len(info["tools"]))
            self.clients[name] = client
        except MCPError as exc:
            info["status"], info["detail"] = exc.status, exc.detail
            client_out = None
        except Exception as exc:
            info["status"], info["detail"] = "error", type(exc).__name__
            client_out = None
        else:
            client_out = client
        if client.calls:
            add_used(self.state, "mcp", name, client.calls,
                     None if info["status"] == "ok" else info["detail"])
            info["used_today"] = get_used(self.state, "mcp", name)
            info["remaining"] = remaining(limit, info["used_today"])
            save_usage(self.state_path, self.state)
        return client_out

    def check(self) -> None:
        for s in self.servers:
            name = s["name"]
            used = get_used(self.state, "mcp", name)
            limit = s.get("daily_limit")
            rem = remaining(limit, used)
            info = {
                "name": name, "enabled": bool(s.get("enabled", False)), "url": s.get("url", ""),
                "priority": s.get("priority", 100), "capabilities": list(s.get("capabilities") or []),
                "daily_limit": limit, "per_minute_limit": s.get("per_minute_limit"),
                "used_today": used, "remaining": rem, "status": "disabled", "detail": "", "tools": [],
            }
            if not info["enabled"]:
                info["detail"] = "disabled in mcp_servers.json"
            elif not s.get("url"):
                info["status"], info["detail"] = "error", "no url configured"
            elif auth_problem(s) is not None:
                info["status"], info["detail"] = auth_problem(s)
            elif rem is not None and rem <= 0:
                info["status"], info["detail"] = "quota_exhausted", "daily limit reached for today"
            elif not self.probe_enabled:
                info["status"], info["detail"] = "not_probed", "probing skipped (--no-mcp)"
            elif self.lazy_probe:
                info["status"], info["detail"] = "ready", "ready (lazy-connect to save quota)"
            else:
                self._connect_one(s, info)
            info["fallback_only"] = bool(s.get("fallback_only", False))
            info["delayed_data"] = bool(s.get("delayed_data", False))
            self.status[name] = info
        self.checked = True
        save_usage(self.state_path, self.state)

    def ranked(self, category: str) -> list:
        cands = [i for i in self.status.values()
                 if i["enabled"] and i["status"] in ("ok", "ready") and category in i["capabilities"]
                 and (i["remaining"] is None or i["remaining"] > 0)]
        if self.routing_strategy == "balanced":
            live_only = is_live_market_hours()
            def _bal_key(i):
                lim = i.get("daily_limit")
                used = i.get("used_today") or 0
                ratio = (used / float(lim)) if (lim and lim > 0) else (used / 1000.0)
                eff_fb = i.get("fallback_only") or (live_only and i.get("delayed_data"))
                return (1 if eff_fb else 0, round(ratio, 6), used, i["priority"])
            cands.sort(key=_bal_key)
        else:
            cands.sort(key=lambda i: (i["priority"], -(i["remaining"] if i["remaining"] is not None else 10**9)))
        return cands

    def plan(self) -> dict:
        out = {}
        for cat in CATEGORIES:
            out[cat] = [c["name"] for c in self.ranked(cat)] + [BUILTIN[cat]]
        return out

    def _mark_failure(self, name: str, status: str, detail: str):
        info = self.status.get(name)
        if info is not None:
            info["status"], info["detail"] = status, detail

    def _minute_ok(self, cand: dict, need: int = 1) -> bool:
        lim = cand.get("per_minute_limit")
        if not lim:
            return True
        now = time.time()
        hist = [t for t in self._minute_hist.get(cand["name"], []) if now - t < 60]
        self._minute_hist[cand["name"]] = hist
        return len(hist) + need <= int(lim)

    def _minute_mark(self, name: str):
        self._minute_hist.setdefault(name, []).append(time.time())

    def fetch(self, category: str, context: dict) -> tuple:
        """Try eligible MCP servers for a category. Returns (payload or None, server name or None, notes)."""
        notes = []
        for cand in list(self.ranked(category)):
            name = cand["name"]
            server = next((s for s in self.servers if s["name"] == name), {})
            tool_cfg = (server.get("tools") or {}).get(category)
            if not tool_cfg or not tool_cfg.get("name"):
                notes.append("%s: no '%s' tool mapping configured -> skipped" % (name, category))
                continue
            client = self.clients.get(name) or self._connect_one(server, cand)
            if not client:
                notes.append("%s: %s -> fallback" % (name, cand.get("detail") or cand.get("status")))
                continue
            base_args = dict(tool_cfg.get("arguments") or {})
            per_symbol = bool(tool_cfg.get("per_symbol"))
            symbols = list(context.get("symbols") or [])
            if per_symbol:
                symbols = symbols[: int(tool_cfg.get("max_symbols") or 3)]
                if not symbols:
                    continue
            else:
                symbols = [None]
            if not self._minute_ok(cand, len(symbols)):
                notes.append("%s: per-minute limit reached -> fallback" % name)
                continue
            merged = None
            failed = False
            for sym in symbols:
                args = {}
                for k, v in base_args.items():
                    if isinstance(v, str) and v.startswith("{") and v.endswith("}"):
                        key = v[1:-1]
                        if key == "symbol" and sym is not None:
                            args[k] = sym
                            continue
                        if key in context:
                            args[k] = context[key]
                            continue
                    args[k] = v
                try:
                    self._minute_mark(name)
                    result = client.call_tool(tool_cfg["name"], args)
                    add_used(self.state, "mcp", name, 1)
                    err = tool_error(result)
                    if err:
                        status = "auth_required" if any(w in err.lower() for w in ("api key", "apikey", "auth", "token")) \
                            else ("quota_exhausted" if any(w in err.lower() for w in ("limit", "quota", "rate")) else "error")
                        add_used(self.state, "mcp", name, 0, err)
                        self._mark_failure(name, status, err[:160])
                        notes.append("%s: %s -> fallback" % (name, err[:160]))
                        failed = True
                        break
                    payload = normalize_tool_result(category, result, default_symbol=sym)
                    if payload:
                        merged = merge_payload(category, merged, payload)
                    else:
                        notes.append("%s: tool returned no usable %s data%s -> fallback" % (
                            name, category, (" for " + sym) if sym else ""))
                except MCPError as exc:
                    add_used(self.state, "mcp", name, 1, exc.detail)
                    self._mark_failure(name, exc.status, exc.detail)
                    notes.append("%s: %s -> fallback" % (name, exc.detail))
                    failed = True
                    break
                except Exception as exc:
                    add_used(self.state, "mcp", name, 1, type(exc).__name__)
                    notes.append("%s: %s -> fallback" % (name, type(exc).__name__))
                    failed = True
                    break
            cand["used_today"] = get_used(self.state, "mcp", name)
            cand["remaining"] = remaining(cand["daily_limit"], cand["used_today"])
            if merged and not failed:
                save_usage(self.state_path, self.state)
                return merged, name, notes
            if merged and failed:
                # partial data is still usable
                save_usage(self.state_path, self.state)
                return merged, name, notes
        save_usage(self.state_path, self.state)
        return None, None, notes

    def record_builtin(self, category: str, used_label: str, notes=None, detail: str = "") -> None:
        tried = [c["name"] for c in self.status.values() if c["enabled"] and category in c["capabilities"]]
        txt = detail or ("; ".join(notes) if notes else "")
        if not txt:
            if not tried:
                txt = "no enabled MCP server for this category; used built-in provider"
            else:
                txt = "MCP servers not usable (" + ", ".join(
                    "%s: %s" % (n, self.status[n]["status"]) for n in tried) + "); used built-in provider"
        self.routing[category] = {"used": used_label, "detail": txt}

    def record_mcp(self, category: str, name: str, notes=None) -> None:
        self.routing[category] = {"used": "MCP: " + name, "detail": "; ".join(notes or []) or "served by MCP server"}

    def summary(self) -> dict:
        servers = []
        for s in self.servers:
            i = dict(self.status.get(s["name"], {}))
            if not i:
                used = get_used(self.state, "mcp", s["name"])
                i = {"name": s["name"], "enabled": bool(s.get("enabled")), "status": "not_checked",
                     "daily_limit": s.get("daily_limit"), "used_today": used,
                     "remaining": remaining(s.get("daily_limit"), used),
                     "capabilities": list(s.get("capabilities") or []), "detail": ""}
            i.pop("tools", None)
            servers.append(i)
        return {
            "usage_date": self.state.get("date"),
            "usage_tz": "America/Chicago",
            "servers": servers,
            "plan": self.plan() if self.checked else {},
            "routing": self.routing,
        }


# --------------------------------------------------------------------------- #
# Tool-result normalisation (best effort; unknown shapes -> None -> fallback)
# --------------------------------------------------------------------------- #
def _result_payload(result):
    if not isinstance(result, dict):
        return None
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    texts = []
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            texts.append(c.get("text", ""))
    joined = " ".join(" ".join(texts).split())
    if not joined:
        return None
    try:
        return json.loads(joined)
    except Exception:
        return joined


def _find_list(obj, keys):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in keys:
            if isinstance(obj.get(k), list):
                return obj[k]
        for v in obj.values():
            if isinstance(v, (dict, list)):
                found = _find_list(v, keys)
                if found:
                    return found
    return None


def normalize_tool_result(category: str, result, default_symbol=None) -> dict | None:
    payload = _result_payload(result)
    if payload is None:
        return None
    if category == "news":
        items = _find_list(payload, ("headlines", "news", "items", "articles", "results", "data"))
        out = []
        for it in items or []:
            if isinstance(it, str):
                out.append({"title": it.strip(), "link": "", "source": "MCP", "published": None})
            elif isinstance(it, dict):
                title = it.get("title") or it.get("headline") or it.get("name")
                if title:
                    src = it.get("source") or it.get("provider") or "MCP"
                    if isinstance(src, dict):
                        src = src.get("name") or "MCP"
                    out.append({"title": str(title).strip(),
                                "link": it.get("url") or it.get("link") or "",
                                "source": str(src),
                                "published": it.get("published") or it.get("published_at") or it.get("date")})
        return {"items": out} if out else None
    if category == "sentiment":
        rows = _find_list(payload, ("symbols", "sentiment", "results", "data", "items"))
        out = []
        for it in rows or []:
            if not isinstance(it, dict):
                continue
            sym = it.get("symbol") or it.get("ticker")
            bull = it.get("bullish", it.get("bullish_count"))
            bear = it.get("bearish", it.get("bearish_count"))
            try:
                bull = int(bull) if bull is not None else None
                bear = int(bear) if bear is not None else None
            except Exception:
                bull = bear = None
            if sym and bull is not None and bear is not None:
                tagged = bull + bear
                try:
                    msgs = int(it.get("messages", tagged) or tagged)
                except Exception:
                    msgs = tagged
                out.append({"symbol": str(sym).upper(), "ok": True, "messages": msgs,
                            "bullish": bull, "bearish": bear, "tagged": tagged,
                            "untagged": max(0, msgs - tagged),
                            "bullish_pct": (bull / tagged * 100.0) if tagged else None,
                            "samples": [], "url": "https://stocktwits.com/symbol/" + str(sym).upper()})
        return {"symbols": out} if out else None
    if category == "technicals":
        out = parse_chart_payload(payload, default_symbol)
        return {"quotes": out} if out else None
    return None


def tool_error(result):
    """Detect tool-level errors (isError, embedded error objects, auth failure text)."""
    if not isinstance(result, dict):
        return None
    texts = [c.get("text", "") for c in (result.get("content") or []) if isinstance(c, dict) and c.get("type") == "text"]
    joined = " ".join(" ".join(texts).split())
    if result.get("isError"):
        return (joined or "tool returned an error")[:300]
    payload = _result_payload(result)
    if isinstance(payload, dict):
        for k in ("error", "Error Message", "Error", "Information"):
            if payload.get(k):
                e = payload[k]
                if isinstance(e, dict):
                    return str(e.get("message") or e.get("detail") or e)[:300]
                return str(e)[:300]
    low = joined.lower()
    if joined and len(joined) < 600 and any(w in low for w in ("invalid api key", "authentication failed", "rate limit")):
        return joined[:300]
    return None


def merge_payload(category, a, b):
    if a is None:
        return b
    if category == "technicals":
        q = dict(a.get("quotes") or {})
        q.update(b.get("quotes") or {})
        return {"quotes": q}
    if category == "news":
        return {"items": (a.get("items") or []) + (b.get("items") or [])}
    if category == "sentiment":
        return {"symbols": (a.get("symbols") or []) + (b.get("symbols") or [])}
    return b


def _f(x):
    try:
        if x is None:
            return None
        if isinstance(x, str):
            x = x.strip().replace("%", "").replace(",", "")
        return float(x)
    except Exception:
        return None


def _csv_rows(text):
    try:
        lines = [l for l in text.splitlines() if l.strip()]
        if len(lines) < 2 or "," not in lines[0]:
            return None
        return list(csv.DictReader(io.StringIO("\n".join(lines))))
    except Exception:
        return None


def parse_chart_payload(payload, default_symbol=None) -> dict:
    """Best-effort extraction of quotes/OHLCV from common provider shapes.
    Returns {SYMBOL: {price, change_pct, ...}}."""
    out = {}

    def put(sym, price=None, change_pct=None, prev=None, extra=None):
        if not sym:
            return
        sym = str(sym).upper()
        price, change_pct, prev = _f(price), _f(change_pct), _f(prev)
        if change_pct is None and price is not None and prev:
            change_pct = (price / prev - 1) * 100
        d = {"price": price, "change_pct": change_pct}
        if extra:
            d.update(extra)
        if price is not None or change_pct is not None:
            out[sym] = d

    # CSV text (Alpha Vantage default datatype=csv)
    if isinstance(payload, str):
        rows = _csv_rows(payload)
        if rows:
            payload = rows
        else:
            return out

    # Alpha Vantage GLOBAL_QUOTE JSON
    if isinstance(payload, dict) and isinstance(payload.get("Global Quote"), dict):
        g = payload["Global Quote"]
        put(g.get("01. symbol") or default_symbol, g.get("05. price"), g.get("10. change percent"), g.get("08. previous close"))
        return out

    # Alpha Vantage time series JSON: {"Meta Data": {...}, "Time Series (Daily)": {"date": {"4. close": ...}}}
    if isinstance(payload, dict):
        ts_key = next((k for k in payload if isinstance(k, str) and k.lower().startswith("time series")), None)
        if ts_key and isinstance(payload[ts_key], dict) and payload[ts_key]:
            meta = payload.get("Meta Data") or {}
            sym = next((v for k, v in meta.items() if "symbol" in str(k).lower()), None) or default_symbol
            series = payload[ts_key]
            keys = sorted(series.keys(), reverse=True)
            def close_of(row):
                return next((row[k] for k in row if "close" in k.lower()), None)
            last = series[keys[0]]
            prev = series[keys[1]] if len(keys) > 1 else {}
            put(sym, close_of(last), None, close_of(prev) if prev else None,
                {"bars": len(keys), "last_bar": keys[0]})
            return out
        # Finnhub quote: {"c": current, "d": change, "dp": percent, "pc": prev close}
        if "c" in payload and ("dp" in payload or "pc" in payload) and default_symbol:
            put(default_symbol, payload.get("c"), payload.get("dp"), payload.get("pc"))
            return out
        # Finnhub candles: {"c": [...], "o": [...], "h": [...], "l": [...], "t": [...], "s": "ok"}
        if isinstance(payload.get("c"), list) and payload.get("c") and default_symbol:
            closes = payload["c"]
            put(default_symbol, closes[-1], None, closes[-2] if len(closes) > 1 else None, {"bars": len(closes)})
            return out

    rows = payload if isinstance(payload, list) else _find_list(payload, ("quotes", "data", "results", "symbols", "historical"))
    if isinstance(rows, list) and rows:
        # FMP / generic list of quote rows or EOD/intraday bars (newest first or oldest first)
        dict_rows = [r for r in rows if isinstance(r, dict)]
        bar_rows = [r for r in dict_rows if "date" in r and ("close" in r or "price" in r) and "changePercentage" not in r
                    and "changesPercentage" not in r and "change" not in r]
        if bar_rows and len(bar_rows) == len(dict_rows):
            sym = bar_rows[0].get("symbol") or default_symbol
            srt = sorted(bar_rows, key=lambda r: str(r.get("date")), reverse=True)
            last = srt[0].get("close", srt[0].get("price"))
            prev = srt[1].get("close", srt[1].get("price")) if len(srt) > 1 else None
            put(sym, last, None, prev, {"bars": len(srt), "last_bar": str(srt[0].get("date"))})
            return out
        for it in dict_rows:
            sym = it.get("symbol") or it.get("ticker") or default_symbol
            price = it.get("price", it.get("close", it.get("c")))
            chg = it.get("changePercentage", it.get("changesPercentage", it.get("change_pct", it.get("changePercent"))))
            prev = it.get("previousClose", it.get("prev_close"))
            put(sym, price, chg, prev)
    return out
