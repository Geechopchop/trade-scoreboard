# -*- coding: utf-8 -*-
"""Regression guard for the WEEKS tab.

The WEEKS renderer reads a fixed set of keys off the /api/history payload.
When one of them is missing the render throws INSIDE a template literal, which
aborts the whole render and leaves the tab stuck on "Computing each week…" - the exact
freeze was reported.  Run this after touching app.py / app.js:

    .buildvenv\\Scripts\\python.exe weeks_contract.py
"""
import os, sys
proj = r"."
sys.path.insert(0, proj)
os.chdir(proj)
import app

root = os.path.join(os.environ.get("LOCALAPPDATA") or "", "TradeScoreboard")
up = os.path.join(root, "data", "uploads")
ids = [os.path.join(up, n) for n in os.listdir(up)] if os.path.isdir(up) else []
ids = ids[:3] or ["<none>"]
fails = []

COMBO = ["streak", "week_streak", "n", "weeks_traded", "net_R", "filters", "day_stop", "pos_stop",
         "max_dd_trade_R", "max_dd_week_R", "profit_factor_R", "gross_win_R", "gross_loss_R",
         "sharpe_week", "sharpe_trade", "trades_per_year", "expectancy_R", "by_week"]
LADDER = ["k", "net_R", "net_added", "max_dd_week_R", "max_dd_trade_R", "worst_day_R",
          "week_streak", "streak", "profit_factor_R", "sharpe_week", "sharpe_trade"]
SYS = ["id", "label", "risk", "total", "by_week", "best_week", "worst_week"]

for f in (0, 0.5, 2):
    pay = app.api_call("history", {"ids": "\n".join(ids), "bucket": "entry", "roll": "1",
                                   "weeks": "52", "dstop": str(f), "maxpos": "2"}, None)
    if not pay.get("systems"):
        print("SKIP dstop=%s (no resolvable systems) errors=%s" % (f, pay.get("errors")))
        continue
    c = pay["combo"] or {}
    for k in COMBO:
        if k not in c:
            fails.append("dstop=%s combo.%s missing" % (f, k))
    fil = c.get("filters") or {}
    if "worst_day_R" not in fil:
        fails.append("dstop=%s filters.worst_day_R missing" % f)
    solo = fil.get("solo") or {}
    # the renderer must tolerate a PARTIAL solo (day/pos/dup are computed independently)
    for sub in ("day", "pos", "dup"):
        if sub in solo and not isinstance(solo[sub], dict):
            fails.append("dstop=%s filters.solo.%s is not a dict" % (f, sub))
    for row in pay.get("ladder") or []:
        for k in LADDER:
            if k not in row:
                fails.append("dstop=%s ladder.%s missing" % (f, k)); break
    for s in pay.get("systems") or []:
        for k in SYS:
            if k not in s:
                fails.append("dstop=%s system.%s missing (%s)" % (f, k, s.get("label"))); break

print("RESULT:", "PASS" if not fails else "FAIL")
for x in fails:
    print("  -", x)
sys.exit(0 if not fails else 1)
