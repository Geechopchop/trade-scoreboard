# Trade Scoreboard

Local weekly **R** scoreboard for MetaTrader 5 Strategy Tester reports and TradingView trade-list exports.

**Inputs:** MT5 `.htm` / `.html` (and `.xlsx` / `.csv`) · TradingView trade-list **CSV/XLSX**
**Not an input:** TradingView **PDF** (detected and rejected)

## Features

- Combined account in R, max positions, daily drawdown, same-time dedup
- Per-system daily drawdown mode (generic prop-style product rule)
- Modes: LIVE · COMPARE · COMBO · WEEKS · ANALYSIS · COMPASS
- Cyberpunk HUD theme (dark navy + electric cyan)
- Portable samples + self-test (no personal folders)

## Quick start

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    cp config.example.json config.json
    python app.py --reports-dir ./reports --no-browser
    # open http://127.0.0.1:8777/

## Change the reports folder

| Method | How |
|--------|-----|
| Settings UI | **Folders** → Reports folder → Save & rescan |
| Environment | `TSB_REPORTS_DIR=/path/to/reports` |
| CLI | `python app.py --reports-dir /path/to/reports` |
| config.json | `"reports_dir": "./reports"` (gitignored when personal) |

Default is `./reports` next to the app.

## Self-test

    TSB_REPORTS_DIR=./samples python selftest.py

## Agent notes

See AGENTS.md for the local HTTP API and runbook.

## License

MIT
