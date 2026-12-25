# Morning Market Utility: Documentation

This document describes the \`morning-market-utility\` project as it exists in the code. It covers two tools that share one folder, one set of configuration files and one daily usage file:

1. **Morning Market Direction Utility** (\`morning_brief.py\`): a desktop morning report on market direction, breadth, intraday time windows, multi-timeframe technicals, news, retail sentiment and an optional AI briefing.
2. **AI Consensus Analyzer** (\`ai_consensus.py\`): compares market analyses written by different AI systems, checks the prices and levels they cite against real market data, and writes one "Best Possible Plan for Today".

Both tools work with no API keys. Market data then comes from Yahoo Finance through \`yfinance\`, and the AI text comes from a built-in rule-based generator.

> Secrets: this document lists environment variable **names** only. Never put keys in the JSON config files, and never share \`.env\`.

For information only. Not investment advice.

---

## Contents

1. [Overview and project structure](#1-overview-and-project-structure)
2. [Installation](#2-installation)
3. [Architecture and end-to-end data flow](#3-architecture-and-end-to-end-data-flow)
4. [Data provider and AI provider routing rules](#4-data-provider-and-ai-provider-routing-rules)
5. [Configuration reference](#5-configuration-reference)
6. [Module and script reference](#6-module-and-script-reference)
7. [Workflows and usage examples](#7-workflows-and-usage-examples)
8. [Reports](#8-reports)
9. [Validation, caching, usage tracking and troubleshooting](#9-validation-caching-usage-tracking-and-troubleshooting)

---

## 1. Overview and project structure

### Directory tree

\`\`\`
morning-market-utility/
├── morning_brief.py        Morning Market Direction Utility (main program, CLI)
├── ai_consensus.py         AI Consensus Analyzer (CLI)
├── mcp_router.py           Data-provider router: MCP / REST market-data servers, .env loader, daily usage state
├── ai_router.py            Multi-AI provider router and built-in rule-based briefing
├── mcp_servers.json        Data-provider (MCP / REST) configuration
├── ai_providers.json       AI provider configuration
├── watchlist.json          Watchlist presets, custom tickers, sentiment tickers, macro symbols
├── .env.example            Template listing the supported environment variable names (copy to .env)
├── .env                    Your local keys (optional, created by you; never committed or shared)
├── requirements.txt        Python dependencies
├── run_windows.bat         Windows one-click launcher for morning_brief.py
├── run_consensus.bat       Windows one-click launcher for ai_consensus.py
├── run_mac.command         macOS one-click launcher for morning_brief.py
├── README.md               Short user guide (links here)
├── DOCUMENTATION.md        This document
├── ai_inputs/
│   ├── README.txt          How to drop AI analysis files for the consensus analyzer
│   └── YYYY-MM-DD/         One folder per day for that day's AI analysis files (you create it)
├── reports/                Generated output
│   ├── YYYY-MM-DD_morning_brief.html
│   ├── YYYY-MM-DD_stocks.csv
│   ├── YYYY-MM-DD_summary.json
│   ├── YYYY-MM-DD_consensus.html
│   ├── YYYY-MM-DD_consensus.json
│   └── usage_state.json    Daily call counters for data providers and AI providers
└── .venv/                  Virtual environment created by the launchers on first run
\`\`\`

There is no \`providers.json\`. The data-provider configuration file is \`mcp_servers.json\`.

### Role of every file

| File | Role |
|---|---|
| \`morning_brief.py\` | Downloads market data, picks the session to analyse, computes breadth, time windows, technicals, the Market Direction Score, news tone and retail sentiment, asks the routers for MCP data and an AI briefing, prints the terminal dashboard and writes HTML, CSV and JSON reports. |
| \`ai_consensus.py\` | Finds AI analysis files, reads them (txt, md, json, csv, html, pdf), extracts bias, tickers, cited prices and support/resistance/target levels, adds the morning brief summary as a baseline, verifies cited numbers against market prices, builds the consensus and the plan, and writes the consensus HTML and JSON. |
| \`mcp_router.py\` | Loads \`mcp_servers.json\` and \`.env\`, keeps \`reports/usage_state.json\`, connects to remote Streamable-HTTP MCP servers (plus the Alpaca and Twelve Data REST APIs), ranks providers and routes each data category, and normalises tool results. |
| \`ai_router.py\` | Loads \`ai_providers.json\`, checks which AI providers are enabled, keyed and within quota, calls them over plain HTTP, falls back between them, and produces the built-in briefing when none works. |
| \`mcp_servers.json\` | List of data providers with priority, capabilities, limits, auth type and tool mappings. |
| \`ai_providers.json\` | List of AI providers with priority, API type, model, key variable name and daily limit. |
| \`watchlist.json\` | The stock universe and related symbol lists. |
| \`.env.example\` | Names of all supported keys, with comments. Copy it to \`.env\` and fill in values. |
| \`requirements.txt\` | \`yfinance>=0.2.40\`, \`pandas>=2.0\`, \`numpy>=1.24\`, \`rich>=13.0\`, \`requests>=2.31\`. \`rich\` is optional at runtime (plain-text output is used if it is missing). PDF input optionally needs \`pypdf\` (or \`PyPDF2\` / \`pdfplumber\`), which is not in \`requirements.txt\`. |
| \`run_windows.bat\` | Changes to its own folder, finds \`py -3\` or \`python\`, creates \`.venv\` and installs requirements on first run, then runs \`morning_brief.py --open\` with any extra arguments and pauses. |
| \`run_consensus.bat\` | Same setup as \`run_windows.bat\`, creates \`ai_inputs\` if missing, then runs \`ai_consensus.py\` with any extra arguments and pauses. |
| \`run_mac.command\` | macOS equivalent of \`run_windows.bat\`. It also reinstalls requirements when \`requirements.txt\` is newer than \`.venv/.deps_installed\`. |
| \`ai_inputs/README.txt\` | Short instructions for naming and placing AI files. |
| \`reports/usage_state.json\` | \`{"date", "timezone", "mcp": {...}, "ai": {...}}\`. Counters reset when the date (America/Chicago) changes. |

---

## 2. Installation

**Windows**
1. Install Python 3.10 or newer from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. Put the folder at \`C:\Users\revan\morning-market-utility\`.
3. Double-click \`run_windows.bat\` (morning brief) or \`run_consensus.bat\` (consensus). The first run creates \`.venv\` and installs the requirements.

**macOS**: double-click \`run_mac.command\`. If macOS blocks it, right-click and choose **Open**, or run \`chmod +x run_mac.command\` once.

**Manual (any OS)**
\`\`\`
python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS:    source .venv/bin/activate
pip install -r requirements.txt
python morning_brief.py --open
python ai_consensus.py
\`\`\`

Optional keys: copy \`.env.example\` to \`.env\` in the same folder and fill in the variables you have.

---

## 3. Architecture and end-to-end data flow

### Component diagram

\`\`\`mermaid
flowchart LR
  subgraph Config
    WL[watchlist.json]
    MS[mcp_servers.json]
    AP[ai_providers.json]
    ENV[.env / environment]
  end

  subgraph Morning["morning_brief.py"]
    DL[yfinance downloads<br/>5m, 30m, 1h, 1d]
    AN[Session pick, breadth,<br/>windows, technicals, score]
    NEWS[News + Stocktwits]
    OUT1[HTML / CSV / JSON<br/>reports]
  end

  subgraph Routers
    MR[mcp_router.MCPRouter]
    AR[ai_router.AIRouter]
    US[(reports/usage_state.json)]
  end

  subgraph Consensus["ai_consensus.py"]
    IN[ai_inputs/YYYY-MM-DD/]
    EX[Extract bias, tickers, levels]
    VER[Verify cited prices]
    CON[Consensus + plan]
    OUT2[consensus HTML / JSON]
  end

  WL --> AN
  MS --> MR
  AP --> AR
  ENV --> MR
  ENV --> AR
  DL --> AN
  MR -- quotes / news / sentiment --> AN
  MR -- quotes / news / sentiment --> NEWS
  AN --> AR
  AR -- AI Morning Briefing --> OUT1
  AN --> OUT1
  MR <--> US
  AR <--> US
  IN --> EX --> VER --> CON --> OUT2
  OUT1 -- summary.json baseline --> CON
  MR -. technicals quotes .-> VER
  AR -- plan synthesis --> CON
\`\`\`

### 3.1 Morning Market Direction Utility flow

1. **Startup.** \`main()\` loads \`.env\` (\`load_dotenv()\`), resolves \`--tz\` (default \`America/Chicago\`; an unknown zone falls back to Chicago), and handles \`--no-ai\`.
2. **Status-only modes.** \`--check-mcp\` or \`--check-providers\` runs \`check_providers()\`, which prints data-provider status, usage and the routing plan (plus AI provider status) and exits.
3. **Provider check.** \`run_once()\` creates \`MCPRouter(outdir, probe=not args.no_mcp)\` and calls \`check()\`. With the default lazy mode, eligible servers are marked \`ready\` without a network call.
4. **Universe.** \`load_watchlist()\` and \`resolve_universe()\` choose the preset (default \`default_preset\`, \`top50\`) or \`--tickers\`. \`custom_tickers\` are added as extras that are tracked but not counted in index breadth.
5. **Downloads.** Five Yahoo Finance downloads run in parallel: 5-minute bars for 10 days, 5-minute extended-hours bars for the macro symbols (5 days), 30-minute bars (60 days), 1-hour bars (60 days) and daily bars (1 year). If SPY intraday data is missing, the run stops with an error.
6. **Session selection.** \`pick_session()\` uses SPY regular-session bars. If the latest session is not today (pre-market, weekend, holiday), it analyses the most recent completed session and says so. Early-close sessions are detected.
7. **Per-stock analysis.** \`analyse_stocks()\` computes day change, gap, opening-hour change, post-9:30 AM CT change, Green→Red / Red→Green flips, 30-minute and 4-hour EMA20/RSI14 states, and daily SMA20/SMA50 position.
8. **Aggregates.** \`breadth_counts()\` builds full-day, opening-hour (8:30–9:30 AM CT) and after-9:30 AM CT breadth, including weight-adjusted breadth. \`build_macro()\` builds the macro snapshot.
9. **News and sentiment.** Unless \`--no-sentiment\` is set, \`fetch_news()\` (Yahoo Finance news plus Google News / Yahoo RSS) and \`fetch_stocktwits()\` run. Then \`mcp.fetch("news")\` and \`mcp.fetch("sentiment")\` are tried. MCP headlines are merged with the built-in headlines; MCP sentiment replaces the built-in sentiment only if it returns usable data.
10. **Chart quotes.** \`mcp.fetch("technicals", {"symbols": ["SPY", "QQQ", "DIA", "IWM"] + all symbols})\` gets quotes from the best data provider. They are recorded under \`sources.mcp_chart_quotes\`. Breadth windows and indicators are still computed from Yahoo Finance intraday bars.
11. **Score.** \`build_score()\` combines weighted components (see below).
12. **AI briefing.** \`AIRouter(outdir).brief(res, args.ai)\` writes the AI Morning Briefing, or the built-in rule-based briefing.
13. **Output.** Reports are named by the **session date**: \`<session>_morning_brief.html\`, \`<session>_stocks.csv\`, \`<session>_summary.json\`. The terminal dashboard is printed and the HTML opens if \`--open\` was given and \`--no-browser\` was not.
14. **Watch mode.** \`--watch MINUTES\` repeats steps 3–13 on an interval until Ctrl+C. The browser opens only on the first refresh.

**Market Direction Score components and weights**

| Component | Weight |
|---|---|
| Index momentum (SPY/QQQ/DIA/IWM) | 15 |
| VIX regime | 10 |
| Full-day breadth | 20 |
| Intraday windows (opening hour + post) | 10 |
| 30-minute strength | 15 |
| 4-hour strength | 15 |
| Daily trend (above 20/50-day SMA) | 5 |
| News headline tone | 5 |
| Retail sentiment (Stocktwits) | 5 |

Unavailable components are dropped and their weight is spread over the rest. Verdicts in the code: **Strong Bullish** at 75 or more, **Bullish** from 60 up to 75, **Neutral / Choppy** above 40 and below 60, **Bearish** above 25 up to 40, **Strong Bearish** at 25 or below. A stock "does well" on the 30-minute or 4-hour chart when its close is above the 20-period EMA and RSI(14) is above 50. 4-hour candles are built from 1-hour bars by \`resample_4h()\`.

### 3.2 AI Consensus Analyzer flow

1. **Startup.** \`main()\` loads \`.env\`, resolves \`--tz\` (default America/Chicago) and the date (\`--date\` or today in that zone). An invalid \`--date\` exits with code 2.
2. **Input discovery** (\`discover_inputs()\`):
   - With \`--input-dir\`, files in that folder are used. If it has none and contains a \`<date>\` subfolder, that subfolder is used.
   - Otherwise \`ai_inputs/<date>/\` is used. If that folder is missing or empty, files placed directly in \`ai_inputs/\` are used.
   - \`list_input_files()\` accepts \`.txt .md .markdown .json .csv .html .htm .pdf\`, skips hidden files, \`~\` files and \`README.txt\` / \`README.md\`, and does not recurse into other subfolders.
3. **Reading** (\`read_input_file()\`): JSON is flattened to \`key: value\` lines, CSV rows become sentences (header names are prefixed to cells), HTML is converted to text, and PDFs are read with \`pypdf\`, \`PyPDF2\` or \`pdfplumber\`. Each file is cut to \`MAX_FILE_CHARS\` (60,000 characters).
4. **Source names** (\`source_name_from_filename()\`): the file name is matched against known AI names (for example \`claude\`, \`chatgpt\`/\`gpt\`, \`perplexity\`/\`pplx\`, \`gemini\`, \`antigravity\`/\`agy\`, \`grok\`/\`xai\`, \`copilot\`, \`deepseek\`). Duplicate names get the file stem appended.
5. **Baseline.** \`find_summary()\` picks \`reports/<date>_summary.json\`, otherwise the latest summary dated on or before \`<date>\`, otherwise the latest summary. \`baseline_from_summary()\` turns it into a "Morning Brief" source with its verdict, score, macro prices and biggest movers.
6. If there are no input files and no baseline, the program prints where to put files and exits with code 1.
7. **Extraction** (\`analyse_source()\`): overall bias (\`classify_bias()\`, keyword scoring with negation handling and explicit "bias: ..." statements), tickers (\`find_tickers()\`, using a built-in list plus symbols from \`watchlist.json\`), per-ticker stance, cited prices, supports, resistances and targets (\`extract_levels()\`), and up to four key points.
8. **Market data** (\`fetch_market()\`): the 15 most-mentioned tickers (\`MAX_TICKERS_CHECKED\`) get daily history from Yahoo Finance (latest close, previous close, 20-day high/low, EMA20, EMA50). It then tries the configured data providers for quotes (see the note in section 4.4). Missing prices are filled from the baseline summary when available. \`--no-market-check\` skips this step.
9. **Live AI (optional).** \`--with-live-ai\` asks every ready AI provider for a fresh take, giving it the verified market data, and adds each answer as a source named "<Provider> (live)". It is ignored if \`--no-ai\` is also given.
10. **Baseline as a source.** The baseline is analysed and added, limited to tickers the AI files discuss plus SPY and QQQ. Its bias is taken from the morning brief verdict.
11. **Verification** (\`verify_sources()\`): cited numbers are compared with market prices and flagged (section 9.1). The baseline itself is never flagged.
12. **Consensus** (\`build_consensus()\`): direction vote, agreement percentage, per-ticker rows (mentions, stance by source, consensus stance, verified price, support/resistance ranges, median consensus support/resistance, nearest support/resistance), and lists of agreements and disagreements. Flagged levels are excluded from the consensus levels.
13. **Plan.** \`local_plan()\` always builds a rule-based plan. Unless \`--no-ai\` is set, \`ai_plan()\` asks the AI providers (balanced rotation with fallback) to write the "Best Possible Plan for Today". If no provider succeeds, the rule-based plan is used.
14. **Output.** \`reports/<date>_consensus.json\` and \`reports/<date>_consensus.html\` are written, a terminal summary is printed, and the HTML opens in the browser unless \`--no-browser\` is set or output is not a terminal.

---

## 4. Data provider and AI provider routing rules

### 4.1 Data providers configured in \`mcp_servers.json\`

| Server | Protocol | Priority | Capabilities | Daily limit | Per-minute limit | Key variable(s) | Flags |
|---|---|---|---|---|---|---|---|
| \`alpaca\` | \`rest_alpaca\` (Alpaca snapshots, IEX feed) | 1 | technicals | none | 200 | \`ALPACA_API_KEY\` + \`ALPACA_SECRET_KEY\` (or \`ALPACA_API_SECRET\`, \`ALPACA_API_secret\`) | |
| \`finnhub\` | MCP | 1 | technicals, news | none | 60 | \`FINNHUB_API_KEY\` | |
| \`fmp\` | MCP | 2 | technicals, news | 250 | none | \`FMP_API_KEY\` | \`delayed_data: true\` |
| \`twelvedata\` | \`rest_twelvedata\` | 3 | technicals | 800 | 8 | \`TWELVEDATA_API_KEY\` | |
| \`alphavantage\` | MCP | 4 | technicals | 25 | none | \`ALPHAVANTAGE_API_KEY\` | \`delayed_data: true\` |
| \`massive\` | MCP (OAuth) | 5 | technicals | none | none | none | disabled |
| \`tradingview\` | MCP | 10 | technicals, screener, news | 50 | 10 | \`TRADINGVIEW_MCP_TOKEN\` | \`fallback_only: true\`, no tool mapping |
| \`stocktwits\` | MCP | 11 | sentiment, news | 100 | 20 | \`STOCKTWITS_MCP_TOKEN\` | disabled placeholder |
| \`custom\` | MCP | 12 | technicals, news, sentiment | none | none | \`CUSTOM_MCP_TOKEN\` | disabled template |

\`routing_strategy\` is \`"balanced"\` in both \`mcp_servers.json\` and \`ai_providers.json\`.

### 4.2 Status check (\`MCPRouter.check()\`)

For each server, in order:
1. \`enabled: false\` gives \`disabled\`.
2. No URL gives \`error\`.
3. \`auth_problem()\`: \`auth.type: "oauth"\` gives \`oauth_required\`; a \`token_env\` whose variable is empty gives \`missing_key\`. Neither makes a network call, so no quota is used.
4. Daily limit reached gives \`quota_exhausted\`.
5. \`--no-mcp\` gives \`not_probed\`.
6. Otherwise, with lazy mode (the default, \`lazy=True\`), the status is \`ready\` ("ready (lazy-connect to save quota)"). Only with \`lazy=False\` would the server be connected during the check.

**Lazy MCP connection.** A \`ready\` server is connected only when it is actually chosen in \`fetch()\`: \`_connect_one()\` runs \`initialize\` and \`tools/list\` (REST providers skip these) and reuses the client afterwards. Probe calls count toward daily usage.

### 4.3 Ranking (\`MCPRouter.ranked(category)\`)

Candidates are enabled servers whose status is \`ok\` or \`ready\`, that list the category in \`capabilities\`, and that still have quota left.

With \`routing_strategy: "balanced"\`, candidates are sorted by this key, lowest first:

\`\`\`
(1 if fallback_only or (live_hours and delayed_data) else 0,
 round(used_today / daily_limit, 6),      # servers without a daily limit use used_today / 1000
 used_today,
 priority)
\`\`\`

- **Lowest daily usage balancing.** Among servers in the same group, the one with the lowest share of its daily limit used so far (\`used / daily_limit\`) goes first. Ties go to the lower absolute usage, then the lower priority number.
- **Live market hours vs. after-hours.** \`is_live_market_hours()\` is true Monday to Friday from 08:00 up to 16:00 America/New_York (07:00–15:00 CT). During that window, servers marked \`delayed_data: true\` (\`fmp\`, \`alphavantage\`) are moved to the fallback group, so live-capable providers are preferred. Outside that window, including weekends, delayed-data servers compete normally on usage ratio.
- **TradingView is strictly fallback-only.** \`tradingview\` has \`fallback_only: true\`, so it is always in the fallback group, behind every non-fallback provider. It also has no \`tools\` mapping, so even when reached it is skipped with "no 'technicals' tool mapping configured". Without \`TRADINGVIEW_MCP_TOKEN\` it is \`missing_key\` and never called.
- With any other \`routing_strategy\`, candidates are sorted by priority, then by most remaining quota.

**Fetching (\`MCPRouter.fetch()\`)** walks the ranked list:
- A server without a tool mapping for the category is skipped.
- A server over its \`per_minute_limit\` is skipped for this run.
- \`per_symbol: true\` mappings call the tool once per symbol, up to \`max_symbols\`. Placeholders \`{symbol}\`, \`{symbols}\` and \`{query}\` are filled from the context.
- Each call increments usage. Errors (401/403 \`auth_required\`, 429 \`rate_limited\`, quota messages \`quota_exhausted\`, timeouts, unreachable) mark the server failed and move on to the next one. Partial data collected before a failure is still returned.
- If no provider returns usable data, the caller uses the **built-in provider**: Yahoo Finance (\`yfinance\`) for technicals, Yahoo Finance news plus Google News / Yahoo RSS for news, and the public Stocktwits stream for sentiment. **Yahoo Finance is always the final fallback.**

\`plan()\` shows the resulting order per category, ending with the built-in provider. \`python morning_brief.py --check-providers\` prints it.

### 4.4 Data providers inside \`ai_consensus.py\`

\`fetch_market()\` first loads daily history from Yahoo Finance. Unless \`--no-mcp\` is given, it then creates \`MCPRouter(outdir, probe=True, lazy=True)\` and calls \`mcp.fetch("technicals", ...)\`. It does **not** call \`mcp.check()\`, and \`ranked()\` only considers servers recorded by \`check()\`. As a result the ranked list is empty, no configured data provider is contacted, and price verification uses Yahoo Finance prices (plus baseline prices for gaps). This was confirmed by inspecting the router state: before \`check()\`, \`ranked("technicals")\` returns an empty list. The routing rules in section 4.3 therefore apply to \`morning_brief.py\`; in the consensus analyzer, Yahoo Finance is effectively the price source.

### 4.5 AI providers configured in \`ai_providers.json\`

| Provider | Enabled | Priority | Type | Model | Key variable | Daily limit |
|---|---|---|---|---|---|---|
| \`perplexity\` | yes | 1 | openai_compatible | \`sonar\` | \`PERPLEXITY_API_KEY\` | 50 |
| \`claude\` | yes | 2 | anthropic | \`claude-sonnet-4-5\` | \`ANTHROPIC_API_KEY\` | 50 |
| \`gemini\` | yes | 3 | gemini | \`gemini-3-flash-preview\` | \`GEMINI_API_KEY\` | 100 |
| \`openrouter\` | yes | 3 | openai_compatible | \`openrouter/free\` | \`OPENROUTER_API_KEY\` | 50 |
| \`cerebras\` | yes | 4 | openai_compatible | \`gpt-oss-120b\` | \`CEREBRAS_API_KEY\` | 50 |
| \`grok\` | no | 4 | openai_compatible | \`grok-4\` | \`XAI_API_KEY\` | 50 |
| \`openai\` | no | 5 | openai_compatible | \`gpt-4.1-mini\` | \`OPENAI_API_KEY\` | 50 |

Gemini, OpenRouter (\`openrouter/free\`) and Cerebras are the enabled providers intended for free-tier use. The code does not check billing; it only checks \`enabled\`, whether the key variable is set, and the daily limit.

**Status (\`AIRouter.statuses()\`):** \`disabled\`, \`no_key\` (variable not set), \`quota_exhausted\`, or \`ready\`.

**Order (\`AIRouter.brief()\` and \`ai_consensus._ordered_providers()\`):**
- With \`routing_strategy: "balanced"\` and \`auto\`, providers are sorted by \`(round(used_today / daily_limit, 6), used_today, priority)\`, so the provider with the lowest share of its daily limit is tried first. Priority only breaks ties.
- Otherwise providers are sorted by priority.
- A forced provider (\`--ai claude\`, for example) limits the list to that provider.
- Providers that are not \`ready\` are skipped and recorded as attempts. On an error (401/403 \`auth_error\`, 400 invalid key, 429 \`rate_limited\`, 402 \`quota_exhausted\`, timeout, unreachable, empty response), the next provider is tried. Every call, successful or failed, counts toward that provider's daily usage.
- If no provider produces text, the built-in rule-based text is used (\`local_briefing()\` in the morning brief, \`local_plan()\` in the consensus analyzer).

\`--with-live-ai\` is different: \`query_live_providers()\` calls **every** ready provider once, in configuration order, to collect several fresh opinions.

---

## 5. Configuration reference

### 5.1 \`mcp_servers.json\`

Top level: \`_comment\`, \`servers\` (list), \`routing_strategy\` (\`"balanced"\`).

| Key per server | Meaning |
|---|---|
| \`name\` | Unique name used in status output and \`usage_state.json\`. |
| \`enabled\` | \`true\` allows the server to be used. |
| \`url\` | Endpoint URL. |
| \`protocol\` | Optional. \`rest_alpaca\` or \`rest_twelvedata\` for plain REST APIs; omitted for MCP servers. \`protocol_version\` optionally sets the MCP protocol version (default \`2025-03-26\`). |
| \`priority\` | Lower number is preferred; used as a tie-breaker in balanced mode. |
| \`capabilities\` | Any of \`technicals\`, \`news\`, \`sentiment\` (\`screener\` is informational). |
| \`daily_limit\` | Maximum calls per day, or \`null\` for unlimited. Resets at midnight America/Chicago. |
| \`per_minute_limit\` | Optional soft cap per minute within one run. |
| \`timeout_seconds\` | HTTP timeout. |
| \`auth\` | \`type\`: \`query\` (key in URL, \`param\`), \`header\` (key in \`header\`, optional \`scheme\`), \`bearer\` (\`Authorization: Bearer\`), \`none\`, or \`oauth\` (not supported, skipped). \`token_env\` names the environment variable holding the key. Alpaca also uses \`secret_envs\`. |
| \`headers\` | Optional extra headers. A value starting with \`$\` is read from that environment variable. |
| \`tools\` | Maps a category to \`{"name", "arguments", "per_symbol", "max_symbols"}\`. Without a mapping the server cannot supply that category. |
| \`fallback_only\` | \`true\` puts the server behind all normal providers. |
| \`delayed_data\` | \`true\` puts the server in the fallback group during live market hours. |
| \`notes\` | Informational text. |

### 5.2 \`ai_providers.json\`

Top level: \`_comment\`, \`providers\` (list), \`routing_strategy\` (\`"balanced"\`).

| Key per provider | Meaning |
|---|---|
| \`name\` | Provider name, also used with \`--ai\`. |
| \`enabled\` | \`true\` allows use. |
| \`priority\` | Lower number wins ties. |
| \`type\` | \`openai_compatible\`, \`anthropic\` or \`gemini\`. |
| \`base_url\` | API endpoint. For \`gemini\`, \`/models/<model>:generateContent\` is appended. |
| \`model\` | Model name. |
| \`api_key_env\` | Environment variable holding the key. |
| \`daily_limit\` | Maximum calls per day, or \`null\`. |
| \`timeout_seconds\` | HTTP timeout. |
| \`max_tokens\` | Maximum output tokens. |
| \`anthropic_version\` | Optional, default \`2023-06-01\`. |
| \`roles\` | Informational (\`synthesis\`, \`news_research\`). |

### 5.3 \`watchlist.json\`

| Key | Meaning |
|---|---|
| \`default_preset\` | Preset used when \`--preset\` is not given (\`top50\`). |
| \`presets\` | \`top50\` (50 entries), \`nasdaq25\` (25), \`dow30\` (30), \`mag7\` (7). Each entry has \`symbol\`, \`name\`, \`weight\` (approximate index weight in %, used only for weight-adjusted breadth). |
| \`custom_tickers\` | Extra tickers (currently \`BMNR\`) shown in the table, CSV and sentiment, but not counted in index breadth. |
| \`sentiment_tickers\` | Symbols checked on Stocktwits (\`SPY\`, \`QQQ\`, \`NVDA\`, \`AAPL\`, \`TSLA\`). |
| \`macro\` | Macro snapshot symbols: \`SPY\`, \`QQQ\`, \`DIA\`, \`IWM\`, \`^VIX\`, \`^TNX\`, \`DX-Y.NYB\`, \`BTC-USD\`, \`ETH-USD\`. |

Use Yahoo Finance symbols (\`BRK-B\`, not \`BRK.B\`). If the file is missing or invalid, \`morning_brief.py\` uses built-in defaults (the mag7 list).

### 5.4 Environment variables (\`.env\` or system environment)

\`mcp_router.load_dotenv()\` reads \`KEY=VALUE\` lines from \`.env\` next to the scripts. Lines starting with \`#\`, blank lines and an optional \`export \` prefix are handled, and surrounding quotes are removed. Variables already set in the system environment take precedence.

| Variable | Used by |
|---|---|
| \`PERPLEXITY_API_KEY\` | AI provider \`perplexity\` |
| \`ANTHROPIC_API_KEY\` | AI provider \`claude\` |
| \`GEMINI_API_KEY\` | AI provider \`gemini\` |
| \`OPENROUTER_API_KEY\` | AI provider \`openrouter\` |
| \`CEREBRAS_API_KEY\` | AI provider \`cerebras\` |
| \`XAI_API_KEY\` | AI provider \`grok\` (disabled by default) |
| \`OPENAI_API_KEY\` | AI provider \`openai\` (disabled by default) |
| \`ALPACA_API_KEY\` | Data provider \`alpaca\` (key ID) |
| \`ALPACA_SECRET_KEY\` (alternatives \`ALPACA_API_SECRET\`, \`ALPACA_API_secret\`) | Data provider \`alpaca\` (secret) |
| \`FINNHUB_API_KEY\` | Data provider \`finnhub\` |
| \`FMP_API_KEY\` | Data provider \`fmp\` |
| \`TWELVEDATA_API_KEY\` | Data provider \`twelvedata\` |
| \`ALPHAVANTAGE_API_KEY\` | Data provider \`alphavantage\` |
| \`TRADINGVIEW_MCP_TOKEN\` | Data provider \`tradingview\` (fallback only) |
| \`STOCKTWITS_MCP_TOKEN\` | Data provider \`stocktwits\` (disabled) |
| \`CUSTOM_MCP_TOKEN\` | Data provider \`custom\` (disabled template) |

---

## 6. Module and script reference

### 6.1 \`morning_brief.py\`

Key functions: \`load_watchlist\`, \`resolve_universe\`, \`download\`, \`regular_session\`, \`pick_session\`, \`ema\`, \`rsi\`, \`resample_4h\`, \`tech_state\`, \`breadth_counts\`, \`macro_regime\`, \`build_macro\`, \`previous_closes\`, \`analyse_stocks\`, \`score_headline\`, \`fetch_news\`, \`fetch_stocktwits\`, \`build_score\`, \`run_analysis\`, \`print_rich\`, \`print_plain\`, \`export_csv\`, \`export_json\`, \`export_html\`, \`print_sources_and_ai\`, \`check_providers\`, \`parse_args\`, \`run_once\`, \`main\`.

| Option | Meaning |
|---|---|
| \`--preset top50\|nasdaq25\|dow30\|mag7\` | Watchlist preset from \`watchlist.json\`. |
| \`--tickers AAPL,NVDA,MSFT\` | Your own list (overrides \`--preset\`). |
| \`--tz America/Chicago\` | Timezone for window labels (default \`America/Chicago\`). |
| \`--open\` | Open the HTML dashboard (the launchers add this). |
| \`--no-browser\` | Never open the browser (overrides \`--open\`). |
| \`--no-sentiment\` | Skip news and Stocktwits. |
| \`--watch MINUTES\` | Live mode: refresh every N minutes until Ctrl+C. |
| \`--plain\` | Plain-text output (automatic if \`rich\` is missing). |
| \`--outdir reports\` | Output folder. |
| \`--check-mcp\` | Show data-provider status, usage and routing plan, then exit. |
| \`--check-providers\` | Same, plus AI provider status and quota. |
| \`--no-mcp\` | Do not probe data providers; built-in providers only. |
| \`--ai auto\|none\|perplexity\|claude\|gemini\|grok\|openai\` (or any configured name) | AI briefing provider. |
| \`--no-ai\` | Same as \`--ai none\`. |
| \`--version\` | Print version (\`1.0.0\`). |

Exit codes: 0 on success, 1 on error, 130 on Ctrl+C.

### 6.2 \`ai_consensus.py\`

Key functions and classes: \`load_watchlist_symbols\`, \`list_input_files\`, \`discover_inputs\`, \`_HTMLText\` / \`html_to_text\`, \`_flatten_json\`, \`read_pdf\`, \`read_input_file\`, \`source_name_from_filename\`, \`unique_names\`, \`find_summary\`, \`baseline_from_summary\`, \`classify_bias\`, \`find_tickers\`, \`extract_levels\`, \`ticker_stance\`, \`key_points\`, \`analyse_source\`, \`fetch_market\`, \`verify_sources\`, \`market_context_text\`, \`_ordered_providers\`, \`query_live_providers\`, \`build_consensus\`, \`local_plan\`, \`ai_plan\`, \`print_terminal\`, \`export_html\`, \`parse_args\`, \`main\`.

Constants: \`SUPPORTED_EXT\`, \`MAX_FILE_CHARS = 60000\`, \`MAX_TICKERS_CHECKED = 15\`, \`PRICE_TOLERANCE_PCT = 5.0\`, \`LEVEL_TOLERANCE_PCT = 3.0\`, \`STALE_LEVEL_PCT = 15.0\`.

| Option | Meaning |
|---|---|
| \`--input-dir FOLDER\` | Folder with AI analysis files (default \`ai_inputs/YYYY-MM-DD\`, falling back to \`ai_inputs/\`). |
| \`--date YYYY-MM-DD\` | Date for the input folder and report names (default today, America/Chicago). |
| \`--with-live-ai\` | Also ask every ready AI provider for a fresh take and include it. |
| \`--no-ai\` | Do not call AI providers; use the built-in consensus plan. |
| \`--ai PROVIDER\` | Force one AI provider for the plan (default \`auto\`, balanced rotation). |
| \`--no-market-check\` | Skip fetching market prices (offline). |
| \`--no-mcp\` | Do not use configured data providers for quotes (Yahoo Finance only). |
| \`--no-baseline\` | Do not include the morning brief summary as a baseline. |
| \`--no-browser\` | Do not open the HTML report. |
| \`--plain\` | Plain-text terminal output. |
| \`--outdir reports\` | Reports folder. |
| \`--tz America/Chicago\` | Timezone used for "today". |
| \`--version\` | Print version (\`1.0.0\`). |

Exit codes: 0 on success, 1 when there are no inputs and no baseline, 2 for a bad \`--date\`, 130 on Ctrl+C.

### 6.3 \`mcp_router.py\`

- \`load_dotenv(path=None)\`: dependency-free \`.env\` loader.
- Usage helpers: \`usage_today\`, \`load_usage\`, \`save_usage\` (atomic write through a \`.tmp\` file), \`get_used\`, \`add_used\`, \`remaining\`.
- \`MCPError(status, detail)\`, \`_parse_body\` (handles JSON and server-sent events).
- Auth helpers: \`_auth_cfg\`, \`auth_token\`, \`alpaca_secret\`, \`auth_problem\`.
- \`MCPClient\`: \`headers\`, \`request_url\`, \`_post\`, \`initialize\`, \`list_tools\`, \`call_tool\` (with REST handling for Alpaca and Twelve Data).
- \`is_live_market_hours(now=None)\`.
- \`MCPRouter(state_dir, config_path=MCP_CONFIG, probe=True, lazy=True)\`: \`_load_config\`, \`_connect_one\`, \`check\`, \`ranked\`, \`plan\`, \`_mark_failure\`, \`_minute_ok\`, \`_minute_mark\`, \`fetch\`, \`record_builtin\`, \`record_mcp\`, \`summary\`.
- Result normalisation: \`normalize_tool_result\`, \`tool_error\`, \`merge_payload\`, \`parse_chart_payload\` and helpers.

### 6.4 \`ai_router.py\`

- \`AIError(status, detail)\`, \`_http_status_error\`, \`_post\`, \`call_provider(p, key, prompt)\`.
- \`build_snapshot(res)\`: compact JSON snapshot of the morning brief sent to the AI.
- \`local_briefing(res)\`: built-in rule-based briefing.
- \`AIRouter(state_dir, config_path=AI_CONFIG)\`: \`_load\`, \`statuses\`, \`brief(res, choice="auto")\`.

### 6.5 Launchers

| Launcher | Runs | Notes |
|---|---|---|
| \`run_windows.bat\` | \`.venv\Scripts\python.exe morning_brief.py --open %*\` | Uses \`py -3\` if available, otherwise \`python\`. Creates \`.venv\` and installs requirements when \`.venv\Scripts\python.exe\` or \`.venv\.deps_installed\` is missing. Pauses at the end. |
| \`run_consensus.bat\` | \`.venv\Scripts\python.exe ai_consensus.py %*\` | Same setup; also creates \`ai_inputs\` if missing. |
| \`run_mac.command\` | \`.venv/bin/python morning_brief.py --open "$@"\` | Also reinstalls when \`requirements.txt\` is newer than the marker file. |

Extra arguments are passed through, for example \`run_windows.bat --preset mag7 --no-ai\` or \`run_consensus.bat --date 2026-12-24\`.

---

## 7. Workflows and usage examples

### 7.1 Morning analysis

1. Windows: double-click \`run_windows.bat\`. Or run:
   \`\`\`
   .venv\Scripts\python.exe morning_brief.py --open
   \`\`\`
2. Read the terminal dashboard, or the HTML dashboard that opens in the browser.
3. Before the open, on weekends or on holidays, the report covers the most recent completed session and says so at the top. Run again after 9:30 AM CT, or use \`--watch 5\`, for live opening-hour data.

Useful variants:
\`\`\`
python morning_brief.py --preset mag7
python morning_brief.py --tickers AAPL,NVDA,MSFT --no-ai
python morning_brief.py --watch 5 --no-browser
python morning_brief.py --check-providers
python morning_brief.py --no-mcp --no-sentiment
\`\`\`

### 7.2 Adding AI consensus inputs

1. Save each AI's analysis as a file named after the AI, for example \`claude_morning.md\`, \`chatgpt.txt\`, \`perplexity.txt\`, \`antigravity_googl.txt\`, \`grok.txt\`, \`gemini.txt\`.
2. Put the files in \`ai_inputs\YYYY-MM-DD\\\` for that day, for example \`ai_inputs\2026-12-25\\\`, or directly in \`ai_inputs\\\`.
3. Supported types: \`.txt\`, \`.md\`, \`.markdown\`, \`.json\`, \`.csv\`, \`.html\`, \`.htm\`, \`.pdf\`. PDFs need \`pip install pypdf\`.

### 7.3 Running the consensus analyzer

Windows: double-click \`run_consensus.bat\`. Or:
\`\`\`
python ai_consensus.py
python ai_consensus.py --date 2026-12-24
python ai_consensus.py --input-dir C:\path\to\files
python ai_consensus.py --with-live-ai
python ai_consensus.py --no-ai
python ai_consensus.py --no-market-check
python ai_consensus.py --no-browser
\`\`\`

A typical morning: run the morning brief first so \`reports/<session>_summary.json\` exists, drop the AI files into \`ai_inputs/<today>/\`, then run the consensus analyzer. The morning brief summary is added automatically as the quantitative baseline.

### 7.4 Scheduling (Windows Task Scheduler)

1. Task Scheduler, **Create Basic Task**, name "Morning Market Brief".
2. Trigger: Weekly, Monday to Friday, 8:00 AM.
3. Action: Start a program \`C:\Users\revan\morning-market-utility\run_windows.bat\`, Start in \`C:\Users\revan\morning-market-utility\`.

---

## 8. Reports

All reports go to \`reports/\` (or \`--outdir\`).

| File | Written by | Contents |
|---|---|---|
| \`YYYY-MM-DD_morning_brief.html\` | \`morning_brief.py\` (named by session date) | Dark dashboard with tabs: Verdict (score breakdown, macro snapshot), Time Windows, 30m / 4H Technicals, News, Retail Sentiment, AI Brief & Sources, All Stocks (sortable). Works offline. |
| \`YYYY-MM-DD_stocks.csv\` | \`morning_brief.py\` | One row per stock: \`session_date, symbol, name, custom, weight, prev_close, open, high, low, price_at_930ct, last, gap_pct, day_pct, opening_hour_pct, opening_hour_vs_prev_pct, post_930_pct, flip, m30_close, m30_ema20, m30_rsi14, m30_bullish, h4_close, h4_ema20, h4_rsi14, h4_bullish, daily_sma20, daily_sma50, above_sma20, above_sma50\`. |
| \`YYYY-MM-DD_summary.json\` | \`morning_brief.py\` | Everything in machine-readable form: \`universe\`, \`labels\`, \`score\`, \`macro\`, \`breadth\`, \`technicals\`, \`news\`, \`retail_sentiment\`, \`stocks\`, \`sources\` (provider status, plan, routing, \`mcp_chart_quotes\`), \`ai_briefing\`. Used as the consensus baseline. |
| \`YYYY-MM-DD_consensus.html\` | \`ai_consensus.py\` (named by \`--date\` or today) | Sections: consensus hero with direction and agreement, **Best Possible Plan for Today** (with the rule-based plan), **Side-by-side AI comparison**, **Ticker consensus & verified support / resistance**, **Agreements**, **Disagreements & warnings**, **Run notes**. |
| \`YYYY-MM-DD_consensus.json\` | \`ai_consensus.py\` | \`date\`, \`generated\`, \`input_folder\`, \`input_files\`, \`market_checked\`, \`market\`, \`baseline\`, \`sources\`, \`flags\`, \`consensus\`, \`plan\`, \`notes\`. |
| \`usage_state.json\` | both routers | Daily counters per data provider (\`mcp\`) and AI provider (\`ai\`): \`used\`, \`errors\`, \`last_error\`, \`last_call\`. |

Neither script writes Markdown reports. Any \`.md\` files in \`reports/\` were placed there separately.

Running again for the same date overwrites that date's report files.

---

## 9. Validation, caching, usage tracking and troubleshooting

### 9.1 Price and level validation in \`ai_consensus.py\`

\`verify_sources()\` compares each non-baseline source's cited numbers with the market price of the ticker:

| Flag kind | Condition |
|---|---|
| \`cited_price\` | A cited "current price" differs from the actual price by more than 5% (\`PRICE_TOLERANCE_PCT\`). |
| \`support_above_price\` | A support level is more than 3% above the actual price (\`LEVEL_TOLERANCE_PCT\`). |
| \`stale_support\` | A support level is more than 15% below the actual price (\`STALE_LEVEL_PCT\`), marked "likely stale". |
| \`resistance_below_price\` | A resistance level is more than 3% below the actual price. |
| \`stale_resistance\` | A resistance level is more than 15% above the actual price, marked "likely stale". |

Flagged values appear as red warning badges ("⚠") in the HTML, are listed under Disagreements & warnings, and are left out of the consensus support, resistance and cited-price lists. Sources without flags show a green "prices consistent" badge when market data was checked, or "not checked" otherwise. Tickers without a market price are not verified. Only the 15 most-mentioned tickers get market data.

### 9.2 Usage tracking and rate limits

- Counters live in \`reports/usage_state.json\` and reset automatically when the America/Chicago date changes. If the file is corrupt it is treated as empty.
- A data provider whose \`daily_limit\` is used up gets \`quota_exhausted\` and is skipped. \`per_minute_limit\` is enforced within a single run.
- HTTP 429 becomes \`rate_limited\`; server messages mentioning quota, limit, rate or credit become \`quota_exhausted\`. The router then tries the next provider and finally the built-in one.
- AI providers: 429 is \`rate_limited\`, 402 is \`quota_exhausted\`, and the next provider is tried.
- Lazy connection avoids probe calls to providers that are not used.
- Stocktwits or news failures are reported in the output and the run continues.

### 9.3 Common Windows problems

| Symptom | What to do |
|---|---|
| "Python 3 is not installed." | Install Python 3.10+ and tick **Add python.exe to PATH**, then reopen the launcher. |
| "Could not create .venv" | Check that Python includes \`venv\`, and that the folder is writable. |
| "Package installation failed." | Check the internet connection or proxy, then delete \`.venv\` and run the launcher again. |
| New packages added to \`requirements.txt\` are not installed | On Windows the launchers reinstall only when \`.venv\.deps_installed\` is missing. Delete that file (or \`.venv\`) to force a reinstall, or run \`.venv\Scripts\python.exe -m pip install -r requirements.txt\`. |
| \`.venv\` copied from another computer does not work | Delete \`.venv\` and let the launcher recreate it. |
| \`ZoneInfoNotFoundError\` for America/Chicago | Install timezone data: \`.venv\Scripts\python.exe -m pip install tzdata\`. |
| Double-clicking opens and closes instantly | Run the \`.bat\` from Command Prompt to read the error, or run \`.venv\Scripts\python.exe morning_brief.py\` directly. |
| "Could not download intraday data for SPY" | No internet, or Yahoo Finance is blocking or rate-limiting. Try again later. |
| A data provider shows \`missing_key\` | Add the named variable to \`.env\` (copy \`.env.example\`). Check names with \`python morning_brief.py --check-providers\`. |
| A provider shows \`oauth_required\` | That server needs interactive sign-in, which this utility cannot do. It is skipped. |
| Consensus says "No AI input files found" | Put files in \`ai_inputs\YYYY-MM-DD\\\` for today (Chicago date), use \`--date\`, or pass \`--input-dir\`. |
| PDF skipped | Run \`.venv\Scripts\python.exe -m pip install pypdf\`, or save the analysis as \`.txt\` or \`.md\`. |
| Consensus HTML does not open | It opens only when run from a terminal or launcher; otherwise open \`reports\<date>_consensus.html\` yourself. |
| Keys seem ignored | \`.env\` must be in the same folder as the scripts. System environment variables override \`.env\`. |
