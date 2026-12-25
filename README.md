# Morning Market Direction Utility

A standalone desktop utility you run each morning to judge the day's market direction from
**macro/index snapshot, major index-mover breadth, intraday time windows, 30-minute / 4-hour / daily technicals,
news headline tone, retail sentiment (Stocktwits)** and an optional **AI Morning Briefing**.
It prints a terminal dashboard and saves an interactive HTML dashboard plus CSV and JSON reports.

No API keys are required. Market data comes from Yahoo Finance via `yfinance` (may be delayed).

The folder also contains the **AI Consensus Analyzer** (`ai_consensus.py`, Windows launcher `run_consensus.bat`),
which compares market analyses from different AI systems. Full technical documentation for both tools is in
**[DOCUMENTATION.md](DOCUMENTATION.md)**.

## Quick start

**macOS**
1. Unzip the folder, e.g. to your Desktop.
2. Double-click `run_mac.command`. If macOS blocks it, right-click it and choose **Open**, or run
   `chmod +x run_mac.command` once in Terminal.
3. The first run creates a `.venv` folder and installs the requirements; later runs start immediately.
   The HTML dashboard opens in your browser.

**Windows**
1. Install Python 3.10+ from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. Unzip the folder and double-click `run_windows.bat`.
3. The first run creates `.venv` and installs the requirements; the HTML dashboard opens in your browser.

**Manual (any OS)**
```
python3 -m venv .venv
# macOS:            source .venv/bin/activate
# Windows:          .venv\Scripts\activate
pip install -r requirements.txt
python morning_brief.py --open
```

## What it shows

| Section | Details |
|---|---|
| Market Direction Score | 0-100 score and verdict: **Strong Bullish** (75+), **Bullish** (60-75), **Neutral / Choppy** (40-60), **Bearish** (25-40), **Strong Bearish** (<25), with a component breakdown. |
| Macro & index snapshot | SPY, QQQ, DIA, IWM, ^VIX, ^TNX (10Y yield), DX-Y.NYB (US Dollar Index), BTC-USD, ETH-USD: price, % change, regime tag. |
| Full-day breadth | Advancing / declining / unchanged counts and %, plus weight-adjusted breadth using the approximate index weights in `watchlist.json`. |
| Opening hour | 8:30-9:30 AM Central (the first hour of the regular session): advancing vs declining, and the list of stocks that declined during that hour (change from the session open). |
| After 9:30 AM Central | From 9:30 AM CT to the latest bar/close: advancing vs declining, declining list, and stocks that flipped **Green->Red** or **Red->Green** (colour vs previous close at 9:30 AM CT compared with now). |
| Technicals | 30-minute and 4-hour: count and % "doing well" = close above the 20-period EMA **and** RSI(14) > 50, with strongest/weakest lists. 4-hour candles are built from 1-hour bars (regular session: 9:30-13:30 and 13:30-16:00 ET). Daily: % above the 20-day and 50-day SMA. |
| News | Latest market and top-mover headlines (Yahoo Finance news + Google News / Yahoo RSS), each tagged Bullish / Bearish / Neutral by keyword tone, with links. |
| Retail sentiment | Stocktwits public streams for SPY, QQQ, NVDA, AAPL, TSLA and custom tickers (e.g. BMNR). If Stocktwits is blocked or rate-limited the report says so and continues. |
| AI Morning Briefing | Direction thesis, catalysts, leaders, laggards, key risk - from Perplexity / Claude / Gemini if a key is set, otherwise a built-in rule-based briefing. |
| Data Sources & MCP Usage | MCP server and AI provider status, daily usage, and which source supplied each data category. |

**Pre-market, weekends and holidays:** if today has no regular-session bars yet (e.g. 7:00 AM CT, a weekend, or
Christmas Day), the utility automatically analyses the most recent completed session and labels the session date
and time at the top, so a morning run is always useful. Early-close sessions (e.g. Christmas Eve) are detected and labelled.

Score weights: index momentum 15, VIX regime 10, full-day breadth 20, intraday windows 10, 30-minute strength 15,
4-hour strength 15, daily trend 5, news tone 5, retail sentiment 5. If a component is unavailable its weight is
redistributed across the others.

## Command-line options

```
python morning_brief.py [options]
  --preset top50|nasdaq25|dow30|mag7   watchlist preset from watchlist.json
  --tickers AAPL,NVDA,MSFT             analyse your own list (overrides --preset)
  --tz America/Chicago                 timezone for window labels (default America/Chicago;
                                       e.g. America/New_York shows 9:30-10:30 AM EST)
  --open                               open the HTML dashboard in the browser (launchers do this)
  --no-browser                         never open the browser
  --no-sentiment                       skip news and Stocktwits
  --watch 5                            live mode: refresh every 5 minutes (Ctrl+C to stop)
  --plain                              plain-text output (automatic if 'rich' is missing)
  --ai auto|none|perplexity|claude|gemini|grok|openai
  --no-ai                              skip AI providers (same as --ai none)
  --check-mcp                          show MCP server status, daily usage and routing plan
  --check-providers                    same, plus AI provider status and quota
  --no-mcp                             skip MCP probing
  --outdir reports                     output folder
```

Outputs (in `reports/`, named by the session date):
- `YYYY-MM-DD_morning_brief.html` - dark dashboard with tabs: Verdict, Time Windows, 30m/4H Technicals, News, Retail Sentiment, AI Brief & Sources, All Stocks (sortable table). Works offline.
- `YYYY-MM-DD_stocks.csv` - one row per stock.
- `YYYY-MM-DD_summary.json` - everything, machine-readable.
- `usage_state.json` - daily MCP / AI call counters.

## Watchlist

Edit `watchlist.json`:
- `presets.top50` (default), `nasdaq25`, `dow30`, `mag7` - each entry has `symbol`, `name`, `weight` (approximate index weight %).
- `custom_tickers` - extra tickers such as `BMNR` that are tracked in the table, CSV and Stocktwits sentiment but **not** counted in index breadth.
- `sentiment_tickers` - symbols checked on Stocktwits.
- Use Yahoo symbols (`BRK-B`, not `BRK.B`).

## MCP servers (optional)

`mcp_servers.json` lists remote Streamable-HTTP MCP servers. The utility works fully without any MCP server, using the
built-in free providers (Yahoo Finance, RSS, public Stocktwits).

```json
{
  "name": "my-server",
  "enabled": true,
  "url": "https://my-mcp-server.example.com/mcp",
  "priority": 1,
  "capabilities": ["technicals", "news", "sentiment"],
  "daily_limit": 50,
  "per_minute_limit": 10,
  "timeout_seconds": 8,
  "auth": {"type": "bearer", "token_env": "CUSTOM_MCP_TOKEN"},
  "tools": {
    "news": {"name": "get_market_news", "arguments": {"query": "{query}"}},
    "sentiment": {"name": "get_sentiment", "arguments": {"symbols": "{symbols}"}}
  }
}
```

- `priority`: lower number = tried first. `daily_limit`: max calls per day (`null` = unlimited).
- Put tokens in a local `.env` file (copy `.env.example` to `.env`), e.g. `CUSTOM_MCP_TOKEN=...`. Never paste secrets into the JSON.
- `tools` maps a category to the server's tool name. Without a mapping, a reachable server is shown in the status panel but data still comes from the built-in provider.
- Before fetching, the utility checks each enabled server's remaining quota (`daily_limit - used_today`), probes it
  (MCP `initialize` + `tools/list`), and records statuses such as `ok`, `auth_required` (401/OAuth), `rate_limited` (429),
  `quota_exhausted`, `timeout` or `unreachable`. It never crashes on these.
- Routing: each category (technicals/breadth, news, sentiment) goes to the best enabled, healthy server with
  quota left (see the balancing rules below); on failure it tries the next server, then the built-in provider (Yahoo Finance, RSS, public Stocktwits).
- Usage is stored in `reports/usage_state.json` and resets automatically at midnight Central.
- Auth types (`auth.type`):
  - `query`: API key added to the URL, e.g. `{"type": "query", "param": "apikey", "token_env": "ALPHAVANTAGE_API_KEY"}`
  - `header`: API key in a custom header, e.g. `{"type": "header", "header": "X-Finnhub-Token", "token_env": "FINNHUB_API_KEY"}`
  - `bearer`: `Authorization: Bearer <token>`
  - `none`: no authentication
  - `oauth`: interactive browser sign-in, which this desktop utility cannot perform (server is skipped)
- If a server's `token_env` is empty, it is skipped with status `missing_key` **without making any network call**, so it
  costs no quota. As soon as you put the key in `.env`, that server is used automatically.

### Chart / technical MCP servers (saving TradingView calls)

With `"routing_strategy": "balanced"`, eligible providers are ordered by the lowest share of their daily limit used so far
(`used_today / daily_limit`; ties go to lower usage, then lower `priority`). During live market hours (Mon-Fri 08:00-16:00 ET)
providers marked `"delayed_data": true` (FMP, Alpha Vantage) are moved behind the others. TradingView is marked
`"fallback_only": true`, so it is only a last-resort provider, and the built-in Yahoo Finance (`yfinance`) data is always the final fallback.
Servers are connected only when they are actually used (lazy connection), which saves quota.

| Priority | Server | URL | Key in `.env` | Free tier | Sign up |
|---|---|---|---|---|---|
| 1 | Alpaca (REST snapshots) | `https://data.alpaca.markets/v2/stocks/snapshots` | `ALPACA_API_KEY` + `ALPACA_SECRET_KEY` | 200 calls/minute (IEX feed) | https://alpaca.markets |
| 1 | Finnhub | `https://mcp.finnhub.io/mcp` (header `X-Finnhub-Token`) | `FINNHUB_API_KEY` | 60 calls/minute | https://finnhub.io/register |
| 2 | Financial Modeling Prep | `https://financialmodelingprep.com/mcp` (key as `?apikey=`) | `FMP_API_KEY` | 250 calls/day | https://site.financialmodelingprep.com/developer/docs |
| 3 | Twelve Data (REST quote) | `https://api.twelvedata.com/quote` | `TWELVEDATA_API_KEY` | 800 credits/day, 8/minute | https://twelvedata.com/account/api-keys |
| 4 | Alpha Vantage | `https://mcp.alphavantage.co/mcp` (key as `?apikey=`) | `ALPHAVANTAGE_API_KEY` | 25 requests/day | https://www.alphavantage.co/support/#api-key |
| 10 | TradingView (fallback only) | `https://mcp.tradingview.com/mcp` | `TRADINGVIEW_MCP_TOKEN` | paid plans, 10-500 calls/day | https://www.tradingview.com |
| last | Built-in Yahoo Finance | - | none | unlimited | - |

The Massive/Polygon hosted MCP server (`https://mcp.massive.com/`) uses interactive OAuth sign-in only, so it is listed but disabled.
Twelve Data is configured through its REST quote API instead of its OAuth MCP server. EODHD's MCP server is self-hosted (no official public
remote URL was found).

What the MCP chart data is used for: each run requests quotes for SPY, QQQ, DIA, IWM and the analysed symbols from the selected provider
(for example Alpha Vantage `GLOBAL_QUOTE`, FMP `quote`, Finnhub `quote`; at most 3-5 symbols per server) and records them in the JSON summary under `sources.mcp_chart_quotes`. The
breadth windows and 30-minute / 4-hour indicators are still calculated from Yahoo Finance intraday bars, because one MCP
call per stock for 50 stocks would use up free daily quotas. To save Alpha Vantage quota, set `"enabled": false` for it or
lower `max_symbols` in its `tools.technicals` mapping.

To activate: copy `.env.example` to `.env` and paste any key, e.g. `ALPHAVANTAGE_API_KEY=YOUR_KEY`. Then run
`python morning_brief.py --check-mcp`.
- Check status: `python morning_brief.py --check-mcp`.

## AI providers (optional)

Copy `.env.example` to `.env` in the same folder and add any keys you have:

```
PERPLEXITY_API_KEY=...     # https://www.perplexity.ai/settings/api
ANTHROPIC_API_KEY=...      # https://console.anthropic.com/  (Claude)
GEMINI_API_KEY=...         # https://aistudio.google.com/apikey (Gemini)
XAI_API_KEY=...            # optional Grok
OPENAI_API_KEY=...         # optional OpenAI
```

`ai_providers.json` controls which providers are enabled, their priority (lower = first), model and daily limit.
Defaults: Perplexity `sonar` (priority 1), Claude `claude-sonnet-4-5` (2), Gemini `gemini-3-flash-preview` (3), OpenRouter `openrouter/free` (3)
and Cerebras `gpt-oss-120b` (4) are enabled; Grok and OpenAI are disabled. Optional keys: `OPENROUTER_API_KEY`, `CEREBRAS_API_KEY`.
With the default `"routing_strategy": "balanced"`, the router tries the ready provider with the lowest share of its daily limit used so far
(`used_today / daily_limit`; priority breaks ties); on 401/429/quota/timeout
errors it falls back to the next one. With no keys, the built-in rule-based briefing is used and the report lists the
env vars you can set. Use `--ai claude` to force one provider or `--ai none` to skip AI calls.
Check status: `python morning_brief.py --check-providers`.

## AI Consensus Analyzer (`ai_consensus.py`)

Compares market analyses written by different AI systems and produces one **Best Possible Plan for Today**.

1. Save each AI's analysis (Claude, ChatGPT, Perplexity, Gemini, Antigravity, Grok, ...) as `.txt`, `.md`, `.json`,
   `.csv`, `.html` or `.pdf` and name it after the AI, e.g. `claude_morning.md`, `perplexity.txt`.
2. Drop the files into `ai_inputs/YYYY-MM-DD/` (today, America/Chicago) or directly into `ai_inputs/`.
3. Windows: double-click `run_consensus.bat`. Any OS: `python ai_consensus.py`.

What it does:
- Extracts each source's overall bias, tickers, cited prices, support/resistance levels and key points.
- Adds the latest `reports/*_summary.json` from `morning_brief.py` as a quantitative baseline.
- Checks cited prices against real market data (configured data providers, then Yahoo Finance) and flags
  stale/hallucinated numbers: cited price >5% off, support >3% above price, resistance >3% below price,
  or levels >15% away from price.
- Computes the direction consensus and agreement score, ranks tickers by how many sources mention them,
  and lists agreements vs. disagreements.
- Writes the "Best Possible Plan for Today" with your AI providers (balanced rotation with fallback), or a
  built-in rule-based plan when no AI provider is available or `--no-ai` is used.
- Saves `reports/YYYY-MM-DD_consensus.html` (dark dashboard, opens in the browser) and `reports/YYYY-MM-DD_consensus.json`.

```
python ai_consensus.py                          # today's ai_inputs folder
python ai_consensus.py --input-dir C:\path\to\files
python ai_consensus.py --date 2026-12-24
python ai_consensus.py --with-live-ai           # also ask every ready AI provider for a fresh take
python ai_consensus.py --no-ai                  # built-in plan only, no AI calls
python ai_consensus.py --no-market-check        # offline, skip price verification
python ai_consensus.py --no-browser             # do not open the HTML report
```

PDF files need the optional `pypdf` package (`pip install pypdf`); without it PDFs are skipped with a note.

## Schedule a daily run

**macOS (cron)** - `crontab -e`, weekdays 8:00 AM:
```
0 8 * * 1-5 cd "$HOME/Desktop/morning-market-utility" && ./run_mac.command --no-browser
```
(or use `launchd` with a plist that runs `/bin/bash /path/to/morning-market-utility/run_mac.command` with `StartCalendarInterval` Hour 8, Minute 0).

**Windows Task Scheduler**
1. Open Task Scheduler -> **Create Basic Task** -> name "Morning Market Brief".
2. Trigger: **Weekly**, Mon-Fri, 8:00 AM.
3. Action: **Start a program** -> `C:\path\to\morning-market-utility\run_windows.bat`; *Start in*: the same folder.
4. Finish. Reports appear in the `reports` folder.

Before the open, the report covers the previous completed session; run again after 9:30 AM CT (or use `--watch 5`) for live opening-hour data.

## Notes
- Index weights are approximate and only affect weight-adjusted breadth.
- For information only - not investment advice.
