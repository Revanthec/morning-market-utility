"""
Multi-AI Provider Router
========================
Sends the structured morning snapshot to the highest-priority available AI
provider (Perplexity, Claude, Gemini, Grok/xAI, OpenAI) to write a concise
AI Morning Briefing. Uses plain HTTP via the requests library - no vendor SDKs.

A provider is available when it is enabled in ai_providers.json, its API key is
present in the environment or a local .env file, and it still has daily quota
left (tracked in reports/usage_state.json, reset daily at midnight America/Chicago).
On 429 / quota errors / timeouts / auth errors it falls back to the next provider.
With no keys configured, a built-in rule-based briefing is produced instead.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

from mcp_router import (BASE_DIR, add_used, get_used, load_dotenv, load_usage, remaining, save_usage)

AI_CONFIG = BASE_DIR / "ai_providers.json"

SYSTEM_PROMPT = (
    "You are a disciplined market analyst writing a pre-market morning briefing for an active trader. "
    "Use ONLY the data provided in the snapshot; do not invent prices, numbers or news. "
    "Be concise and practical. Plain text only, no markdown tables."
)

BRIEF_INSTRUCTIONS = (
    "Write an 'AI Morning Briefing' of at most 220 words with exactly these labelled sections:\n"
    "Direction thesis: (1-3 sentences, consistent with the Market Direction Score and verdict)\n"
    "Key catalysts: (bullet list from the headlines / macro, or 'none evident')\n"
    "Strong leaders: (stocks)\n"
    "Weak laggards: (stocks)\n"
    "Key risk: (1-2 sentences)\n"
)


class AIError(Exception):
    def __init__(self, status: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _http_status_error(resp) -> AIError:
    code = resp.status_code
    snippet = ""
    try:
        snippet = (resp.text or "")[:160].replace("\n", " ")
    except Exception:
        pass
    if code == 400 and ("api key not valid" in snippet.lower() or "api_key_invalid" in snippet.lower()):
        return AIError("auth_error", "HTTP 400: invalid API key")
    if code in (401, 403):
        return AIError("auth_error", "HTTP %d: invalid or unauthorized API key" % code)
    if code == 429:
        return AIError("rate_limited", "HTTP 429: rate limit / quota exceeded")
    if code == 402:
        return AIError("quota_exhausted", "HTTP 402: payment / quota required")
    low = snippet.lower()
    if "quota" in low or "resource_exhausted" in low:
        return AIError("quota_exhausted", "HTTP %d: quota exhausted" % code)
    return AIError("error", "HTTP %d %s" % (code, snippet[:80]))


def _post(url, headers, payload, timeout):
    if requests is None:
        raise AIError("error", "requests not installed")
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    except requests.exceptions.Timeout:
        raise AIError("timeout", "timed out after %gs" % timeout)
    except requests.exceptions.RequestException as exc:
        raise AIError("unreachable", type(exc).__name__)
    if resp.status_code >= 400:
        raise _http_status_error(resp)
    try:
        return resp.json()
    except Exception:
        raise AIError("error", "invalid JSON response")


def call_provider(p: dict, key: str, prompt: str) -> str:
    kind = (p.get("type") or "openai_compatible").lower()
    timeout = float(p.get("timeout_seconds") or 45)
    model = p.get("model")
    url = p.get("base_url", "")
    max_tokens = int(p.get("max_tokens") or 700)

    if kind == "anthropic":
        data = _post(url, {"x-api-key": key, "anthropic-version": p.get("anthropic_version", "2023-06-01"),
                           "content-type": "application/json"},
                     {"model": model, "max_tokens": max_tokens, "system": SYSTEM_PROMPT,
                      "messages": [{"role": "user", "content": prompt}]}, timeout)
        parts = [c.get("text", "") for c in data.get("content", []) if isinstance(c, dict)]
        text = "\n".join(x for x in parts if x).strip()
    elif kind == "gemini":
        endpoint = url.rstrip("/") + "/models/" + str(model) + ":generateContent"
        data = _post(endpoint, {"x-goog-api-key": key, "content-type": "application/json"},
                     {"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                      "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                      "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.3}}, timeout)
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        text = "\n".join(x.get("text", "") for x in parts if isinstance(x, dict)).strip()
    else:  # openai_compatible: Perplexity, xAI, OpenAI, others
        data = _post(url, {"Authorization": "Bearer " + key, "content-type": "application/json"},
                     {"model": model, "max_tokens": max_tokens, "temperature": 0.3,
                      "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                                   {"role": "user", "content": prompt}]}, timeout)
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
        cites = data.get("citations") or []
        if text and cites:
            text += "\n\nSources: " + ", ".join(str(c) for c in cites[:5])
    if not text:
        raise AIError("error", "empty response")
    return text


# --------------------------------------------------------------------------- #
# Snapshot -> prompt, and local fallback briefing
# --------------------------------------------------------------------------- #
def _p(x, d=2):
    try:
        return "n/a" if x is None else ("%+." + str(d) + "f%%") % float(x)
    except Exception:
        return "n/a"


def build_snapshot(res: dict) -> dict:
    b, tc, L = res["breadth"], res["technicals"], res["labels"]
    return {
        "session": {"date": L["session_date_long"], "status": L["session_status"], "as_of": L["as_of"],
                    "note": L["session_note"], "opening_window": L["opening_window"], "post_window": L["post_window"]},
        "direction_score": {"score": res["score"]["score"], "verdict": res["score"]["verdict"]},
        "macro": [{"symbol": m["symbol"], "price": m["price"], "change_pct": m["change_pct"], "regime": m["regime"]}
                  for m in res["macro"]],
        "breadth": {k: {kk: b[k].get(kk) for kk in ("advancing", "declining", "unchanged", "advancing_pct",
                                                     "advancing_weight_pct")}
                    for k in ("full_day", "opening_hour", "post_930")},
        "opening_hour_decliners": [x["symbol"] + " " + _p(x["pct"]) for x in b["opening_hour"]["decliners"][:12]],
        "post_window_decliners": [x["symbol"] + " " + _p(x["pct"]) for x in b["post_930"]["decliners"][:12]],
        "flipped_green_to_red": [x["symbol"] for x in b["post_930"]["green_to_red"]],
        "flipped_red_to_green": [x["symbol"] for x in b["post_930"]["red_to_green"]],
        "technicals": {
            "30m_bullish": "%s/%s" % (tc["m30"]["bull"], tc["m30"]["counted"]),
            "30m_strongest": [x["symbol"] for x in tc["m30"]["strongest"]],
            "30m_weakest": [x["symbol"] for x in tc["m30"]["weakest"]],
            "4h_bullish": "%s/%s" % (tc["h4"]["bull"], tc["h4"]["counted"]),
            "4h_strongest": [x["symbol"] for x in tc["h4"]["strongest"]],
            "4h_weakest": [x["symbol"] for x in tc["h4"]["weakest"]],
            "daily_above_20sma": "%s/%s" % (tc["daily"]["above20"], tc["daily"]["counted20"]),
            "daily_above_50sma": "%s/%s" % (tc["daily"]["above50"], tc["daily"]["counted50"]),
        },
        "news": {"tone": res["news"].get("tone_label"),
                 "headlines": ["[%s] %s" % (x["tone"], x["title"]) for x in res["news"].get("headlines", [])[:12]]},
        "retail_sentiment": {"bullish_pct_of_tagged": res["retail_sentiment"].get("bullish_pct"),
                             "available": res["retail_sentiment"].get("available", False)},
    }


def local_briefing(res: dict) -> str:
    b, tc, sc, L = res["breadth"], res["technicals"], res["score"], res["labels"]
    fd, oh, po = b["full_day"], b["opening_hour"], b["post_930"]
    macro = {m["symbol"]: m for m in res["macro"]}
    spy = macro.get("SPY", {})
    qqq = macro.get("QQQ", {})
    vix = macro.get("^VIX", {})
    lines = []
    lines.append("Direction thesis: The composite Market Direction Score is %.1f/100 (%s) for the %s session (%s). "
                 "SPY %s, QQQ %s, VIX %s (%s). Full-day breadth: %s advancing vs %s declining "
                 "(weight-adjusted advancing %s)." % (
                     sc["score"], sc["verdict"], L["session_date_long"], L["session_status"],
                     _p(spy.get("change_pct")), _p(qqq.get("change_pct")),
                     ("%.2f" % vix["price"]) if isinstance(vix.get("price"), (int, float)) else "n/a",
                     vix.get("regime", "n/a"), fd["advancing"], fd["declining"],
                     _p(fd.get("advancing_weight_pct"), 0).replace("+", "")))
    lines.append("Opening hour (%s): %s advancing / %s declining. After the opening hour (%s): %s advancing / %s declining."
                 % (L["opening_window"], oh["advancing"], oh["declining"], L["post_window"],
                    po["advancing"], po["declining"]))
    cats = [x for x in res["news"].get("headlines", []) if x.get("tone_score")][:3]
    lines.append("Key catalysts:")
    if cats:
        for c in cats:
            lines.append("  - [%s] %s" % (c["tone"], c["title"]))
    else:
        lines.append("  - none evident from scored headlines (news tone: %s)" % res["news"].get("tone_label", "n/a"))
    strong = list(dict.fromkeys([x["symbol"] for x in tc["m30"]["strongest"][:3]] +
                                [x["symbol"] for x in tc["h4"]["strongest"][:3]]))[:5]
    weak = list(dict.fromkeys([x["symbol"] for x in tc["m30"]["weakest"][:3]] +
                              [x["symbol"] for x in tc["h4"]["weakest"][:3]]))[:5]
    lines.append("Strong leaders: " + (", ".join(strong) or "n/a"))
    lines.append("Weak laggards: " + (", ".join(weak) or "n/a"))
    risks = []
    if isinstance(vix.get("price"), (int, float)) and vix["price"] >= 20:
        risks.append("elevated VIX (%.2f)" % vix["price"])
    if po.get("green_to_red"):
        risks.append("%d stocks flipped Green->Red after the opening hour (%s)" % (
            len(po["green_to_red"]), ", ".join(x["symbol"] for x in po["green_to_red"][:5])))
    if fd.get("counted") and fd["declining"] > fd["advancing"]:
        risks.append("decliners outnumber advancers")
    if tc["h4"]["bull_pct"] is not None and tc["h4"]["bull_pct"] < 40:
        risks.append("weak 4-hour participation")
    lines.append("Key risk: " + ("; ".join(risks) if risks else
                                 "no major breadth/volatility warning; watch for reversals after the opening hour."))
    g2r = ", ".join(x["symbol"] for x in po["green_to_red"]) or "none"
    r2g = ", ".join(x["symbol"] for x in po["red_to_green"]) or "none"
    lines.append("Flips after opening hour: Green->Red: %s | Red->Green: %s" % (g2r, r2g))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
class AIRouter:
    def __init__(self, state_dir: Path, config_path: Path = AI_CONFIG):
        load_dotenv()
        self.state_path = Path(state_dir) / "usage_state.json"
        self.config_path = config_path
        self.routing_strategy = "balanced"
        self.providers = self._load()

    def _load(self) -> list:
        if not self.config_path.exists():
            return []
        try:
            cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("routing_strategy"):
                self.routing_strategy = str(cfg["routing_strategy"]).lower()
            ps = cfg.get("providers", []) if isinstance(cfg, dict) else cfg
            return [p for p in (ps or []) if isinstance(p, dict) and p.get("name")]
        except Exception as exc:
            print("[warn] Could not read %s: %s. AI briefing will use the local fallback." % (self.config_path.name, exc))
            return []

    def statuses(self) -> list:
        state = load_usage(self.state_path)
        out = []
        for p in self.providers:
            env = p.get("api_key_env", "")
            has_key = bool(env and os.environ.get(env, "").strip())
            used = get_used(state, "ai", p["name"])
            limit = p.get("daily_limit")
            rem = remaining(limit, used)
            if not p.get("enabled", False):
                st, detail = "disabled", "disabled in ai_providers.json"
            elif not has_key:
                st, detail = "no_key", "set %s in .env" % env
            elif rem is not None and rem <= 0:
                st, detail = "quota_exhausted", "daily limit reached for today"
            else:
                st, detail = "ready", "key found (%s)" % env
            out.append({"name": p["name"], "enabled": bool(p.get("enabled", False)), "model": p.get("model"),
                        "priority": p.get("priority", 100), "api_key_env": env, "key_present": has_key,
                        "roles": list(p.get("roles") or []), "daily_limit": limit, "used_today": used,
                        "remaining": rem, "status": st, "detail": detail})
        return out

    def brief(self, res: dict, choice: str = "auto") -> dict:
        choice = (choice or "auto").lower()
        statuses = self.statuses()
        result = {"provider": "local", "model": None, "text": "", "attempts": [], "note": "",
                  "providers": statuses}
        if choice == "none":
            result["text"] = local_briefing(res)
            result["note"] = "AI providers disabled for this run (--ai none); built-in rule-based briefing."
            return result
        names = {s["name"].lower() for s in statuses}
        if choice != "auto" and choice not in names:
            result["note"] = "Unknown AI provider '%s'. " % choice
        if self.routing_strategy == "balanced" and choice == "auto":
            def _ai_bal(s):
                lim = s.get("daily_limit")
                used = s.get("used_today") or 0
                ratio = (used / float(lim)) if (lim and lim > 0) else (used / 1000.0)
                return (round(ratio, 6), used, s["priority"])
            order = sorted(statuses, key=_ai_bal)
        else:
            order = sorted(statuses, key=lambda s: s["priority"])
        if choice != "auto" and choice in names:
            order = [s for s in order if s["name"].lower() == choice]
        prompt = BRIEF_INSTRUCTIONS + "\nMorning snapshot (JSON):\n" + json.dumps(build_snapshot(res), default=str)
        for s in order:
            if s["status"] != "ready":
                if choice != "auto" or s["enabled"]:
                    result["attempts"].append({"provider": s["name"], "result": s["status"], "detail": s["detail"]})
                continue
            p = next(x for x in self.providers if x["name"] == s["name"])
            key = os.environ.get(p.get("api_key_env", ""), "").strip()
            state = load_usage(self.state_path)
            try:
                text = call_provider(p, key, prompt)
                add_used(state, "ai", s["name"], 1)
                save_usage(self.state_path, state)
                result.update({"provider": s["name"], "model": p.get("model"), "text": text})
                result["attempts"].append({"provider": s["name"], "result": "ok", "detail": "briefing generated"})
                result["providers"] = self.statuses()
                return result
            except AIError as exc:
                add_used(state, "ai", s["name"], 1, exc.detail)
                save_usage(self.state_path, state)
                result["attempts"].append({"provider": s["name"], "result": exc.status, "detail": exc.detail})
            except Exception as exc:
                result["attempts"].append({"provider": s["name"], "result": "error", "detail": type(exc).__name__})
        result["text"] = local_briefing(res)
        missing = [s["api_key_env"] for s in statuses if s["enabled"] and not s["key_present"]]
        note = result["note"] + "No AI provider produced a briefing; built-in rule-based briefing used."
        if missing:
            note += " To enable AI briefings, add to .env: " + ", ".join(missing) + "."
        if result["attempts"] and any(a["result"] not in ("no_key", "disabled") for a in result["attempts"]):
            note += " Attempts: " + "; ".join("%s: %s" % (a["provider"], a["detail"]) for a in result["attempts"])
        result["note"] = note
        result["providers"] = self.statuses()
        return result
