# Trade Scoreboard

Trade Scoreboard is a local weekly scoreboard for **MetaTrader 5 Strategy Tester** reports and **TradingView trade-list** exports. It puts several trading systems on one board, scores every trade in **R**, and lets you change the risk ratio of each system in the combined account.

It runs on your own machine. The reports stay in a folder you choose.

## Screenshots

These screens use the sample reports included in this repository.

![COMPARE view of the sample systems](docs/screenshots/01-main.png)

![COMBO view of the combined sample account](docs/screenshots/02-combo.png)

![Folder settings for the reports folder](docs/screenshots/03-folders.png)

![WEEKS view of the combined account](docs/screenshots/04-weeks.png)


## Why the score has to be in R

A dollar result cannot compare systems, and it cannot be added across them.

Each system has its own typical full stop. One system may lose about $2,000 when it is stopped out. Another may lose about $500. The same dollar loss is a full loss for one system and only part of a loss for the other. Starting capital can differ as well.

R puts every trade on one scale:

```text
R = trade profit or loss / that system's 1R
```

By default, **1R is that system's own typical full stop**. A full stop then reads as about **-1R**, whatever dollar amount that system risks, and whatever reward-to-risk ratio it uses. A win of twice that stop reads as about **+2R**.

After that conversion, systems can be compared side by side, and their trades can be merged into one account. A combined figure such as **+1R** is not a result by itself. It only means something together with **which systems were included**, and with the **maximum positions** and **daily loss limit** used for that merge.

If a report does not contain enough losing trades to find the stop, the board falls back to the risk written in the report, or to a configured unit. The screen shows where that 1R came from. Set `"risk_mode": "fixed"` in `config.json` if every system should use one shared dollar unit instead (`risk_unit`, default `2000`).

## Why allocate a different ratio to each system

Markets change. A system that carried the book for one stretch can go quiet, or start losing, when the regime shifts, while another system starts to fit the new conditions. Removing a system after one bad stretch, or giving every system the same risk forever, ignores the fact that the systems do not fail and recover together.

Because the trades are already in R, the mix can be changed as a **risk ratio**, not as a dollar amount.

On the **WEEKS** board, **Combo weights · MM control** sets a risk multiple for each system, from **0.25×** to **5×**. The default is **1×**.

| Weight | Meaning in the combined account |
|--------|----------------------------------|
| 0.25× | That system contributes a quarter of its own R |
| 1× | Its R is used as recorded |
| 2× | Its R counts double |

The weight changes only the merged total and the ladder. Each system's own column stays unweighted, so its record is not rewritten by how much risk you assign to it. The board does not choose the mix. It recomputes the combined result after you set the ratios.

Use **COMPARE**, **ANALYSIS**, and **COMPASS** to see which systems are winning, which are softening, and whether one system is carrying most of the book. Then change the ratios and read the combined account again, under the same position cap and daily loss limit. That is how a market shift is handled: keep the systems that still fit, reduce the share of a system that has gone cold, and check the combined R, the drawdown, and the losing streak before treating the new mix as better.

**COMPASS** is a raw sum of each system's R. It can flag a softening edge, a negative last four weeks, one leg carrying more than 60% of the book result, and a book that has spent six or more weeks below its high. Those flags describe the mix. They are not the official combined-account result. **COMBO** and **WEEKS** apply the combined-account rules.

## What it reads

| Accepted | Not accepted |
|----------|--------------|
| MT5 Strategy Tester `.htm` / `.html` | TradingView **PDF** (detected and rejected) |
| MT5 `.xlsx` / `.csv` trade reports | Parameter-optimisation exports that are not trade lists |
| TradingView trade-list **CSV** / **XLSX** | |

Sample files are in `reports/` and `samples/`, so the board can be opened without any personal report folder.

## Modes

| Mode | What it is for |
|------|----------------|
| **LIVE** | The system marked with a star, and that week's daily R |
| **COMPARE** | Selected systems side by side, day by day, including the win and loss pattern |
| **COMBO** | Selected systems merged into one account for the chosen week |
| **WEEKS** | The weekly and monthly board, including the combined account, combo weights, drawdown, and losing streaks |
| **ANALYSIS** | Weekday results, skip-day checks, and first-half versus second-half health |
| **COMPASS** | Health of the selected systems as a book, with regime flags. This page is a raw R sum |

## Combined-account rules

The merged account is replayed as one account, not as a simple sum of separate reports.

- **Max positions** limits how many positions the combined account may hold at once. The stored default is 2.
- **Daily drawdown** is a daily loss limit in R. `0` means the limit is off. A setting such as 2/2 means at most 2 positions and a 2R daily loss limit.
- Trades that land at the same time can be counted once, so two systems signalling together are not treated as two independent risks unless you turn that check off.
- **Per-system daily drawdown**, when enabled, tracks each system's own daily loss instead of one shared daily limit.

A week runs from Monday 00:00 to the next Monday 00:00. MT5 deal times are broker server time and are shifted to Hong Kong time before they are placed in a week. TradingView exports that are already in Hong Kong time are not shifted again.

## Start

### Windows

Double-click `Start Scoreboard.bat`. It looks for Python, installs `openpyxl` if needed, and starts the board.

Or, from this folder:

```bat
python -m pip install -r requirements.txt
python app.py --reports-dir .\reports
```

Then open [http://127.0.0.1:8777/](http://127.0.0.1:8777/).

### macOS and Linux

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
python app.py --reports-dir ./reports --no-browser
```

Then open [http://127.0.0.1:8777/](http://127.0.0.1:8777/).

## Change the reports folder

The default folder is `./reports`, next to the app. Another user can point the board at a different folder without editing the program.

| Method | How |
|--------|-----|
| Settings | **Folders** → Reports folder → Save & rescan |
| Environment | `TSB_REPORTS_DIR=/path/to/reports` |
| Command line | `python app.py --reports-dir /path/to/reports` |
| `config.json` | `"reports_dir": "./reports"` |

`config.json` is local and is not committed. Copy `config.example.json` if you want to edit it.

An optional news-calendar file can sit in that folder. The default filename is `rednewscalendar.md`. A sample is in `samples/rednewscalendar.md`.

## For agents

See [AGENTS.md](AGENTS.md) for the local HTTP API.

The server listens on `127.0.0.1` only. Set the folder with `TSB_REPORTS_DIR` or `--reports-dir`, then call:

- `GET /api/boot` for config and state
- `GET /api/scan` for the report library
- `POST /api/state` with `{"reports_dir":"/path"}` to change the folder and rescan
- `GET /api/history?ids=...&dstop=2&maxpos=2` for the combined weekly board

## Self-test

```bash
TSB_REPORTS_DIR=./samples python selftest.py
```

## Limits

- A report records fills. A day with no trade does not show whether a filter blocked a signal or whether no signal appeared.
- TradingView PDF exports are not scored. Export the trade list as CSV or XLSX.
- Combo weights are a manual risk multiple. The board recomputes the mix you set. It does not pick the mix for you.

## License

MIT
