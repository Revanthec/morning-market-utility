AI Consensus Analyzer - where to drop your AI files
====================================================
1. Save each AI's market analysis as a file named after the AI, e.g. claude_morning.md, chatgpt.txt,
   perplexity.txt, antigravity_googl.txt, grok.txt, gemini.txt (supported: .txt .md .json .csv .html .pdf*).
2. Put today's files in ai_inputs\YYYY-MM-DD\ (e.g. ai_inputs\2026-12-25\), or just drop them here in ai_inputs\.
3. Double-click run_consensus.bat (or run: python ai_consensus.py). Add --with-live-ai to also include fresh
   takes from your configured free AI providers (Gemini, OpenRouter).
4. The report opens in your browser: reports\YYYY-MM-DD_consensus.html (plus a .json copy).
5. Cited prices are checked against real market data; stale or hallucinated prices get a warning badge.
* PDF needs the optional package: pip install pypdf
