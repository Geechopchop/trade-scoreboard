# AGENTS.md

## Run

    pip install -r requirements.txt
    export TSB_REPORTS_DIR="$(pwd)/samples"
    python app.py --reports-dir "$TSB_REPORTS_DIR" --no-browser

## API (127.0.0.1 only)

- GET /api/boot — config + state
- GET /api/scan — library rows
- POST /api/state {"reports_dir":"/path"} — change folder + rescan
- POST /api/load {"paths":[...]}
- GET /api/week?start=YYYY-MM-DD&ids=...&bucket=entry&roll=1
- GET /api/history?ids=...&dstop=2&maxpos=2&dedup=1&per_sys_dd=1

per_sys_dd=1 enables per-system daily drawdown.

## Inputs

MT5 HTML/HTM and TradingView CSV/XLSX only. Never treat PDF as a score input.

## Self-test

    TSB_REPORTS_DIR=./samples python selftest.py
