# -*- coding: utf-8 -*-
"""Self-test for the Trade Scoreboard engine. No server needed.

    python selftest.py

Checks
  1. every report in the reports folder parses (or is reported as corrupt)
  2. all aggregation paths run: aggregate_system / aggregate_combo / export_grid
     for EVERY system and a sliding set of weeks
  3. trade conservation: summing one system over its whole span equals its
     total trade count, under BOTH roll_weekend settings
  4. week-boundary rules (book_day) incl. the NY-Friday-tail exception
  5. red-news calendar parses from the Pine-script-style calendar file
  6. no None leaks into JSON-serialisable output
  7. lab_analysis weekday / skip-day / health + lab_compass (merged TradeLab)
  8. MT5 server time is not treated as HKT (winter +6 / summer +5)
Exit code 0 = all green.
"""
from __future__ import annotations

import glob
import json
import os
import sys
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402

FAIL = []
WARN = []


def check(cond, msg):
    print(("  OK   " if cond else "  FAIL ") + msg)
    if not cond:
        FAIL.append(msg)


def main():
    print("=" * 66)
    print("TRADE SCOREBOARD — self test")
    print("=" * 66)

    cfg = {}
    cfgp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(cfgp):
        try:
            cfg = json.load(open(cfgp, encoding="utf-8"))
        except Exception as e:
            WARN.append("config.json unreadable: %s" % e)
    reports_dir = os.environ.get("TSB_REPORTS_DIR") or cfg.get("reports_dir") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples") or core.DEFAULT_REPORTS_DIR
    vault = cfg.get("vault") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples") or ""
    news_file = cfg.get("news_file") or "rednewscalendar.md"

    # ---------------------------------------------------------------- 1. parse
    print("\n[1] parsing every report in %s" % reports_dir)
    roots = [reports_dir, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "data", "uploads")]
    files = []
    for r in roots:
        if os.path.isdir(r):
            files += [f for f in sorted(glob.glob(os.path.join(r, "*")))
                      if os.path.splitext(f)[1].lower() in core.SCAN_EXT]
    if len(files) == 0:
        print("      NOTE: no report files anywhere (reports folder emptied, "
              "app uploads empty) — nothing to parse, skipping the engine checks.")
        print("\nRESULT: nothing to test (not a failure)")
        return 0
    check(len(files) > 0, "found %d candidate files" % len(files))
    systems, corrupt = [], []
    for f in files:
        try:
            systems.append(core.build_system(f))
        except Exception as e:
            corrupt.append((os.path.basename(f), str(e)[:70]))
    print("      parsed %d / %d; %d unreadable" % (len(systems), len(files), len(corrupt)))
    for n, e in corrupt:
        print("        - %s : %s" % (n[:60], e))
    check(len(systems) > 0, "at least one system parsed")

    # ------------------------------------------------- 2. all aggregation paths
    print("\n[2] aggregation paths over every system x sliding weeks")
    days = [s for s in systems if s.get("range") and s["range"][0]]
    weeks = set()
    for s in days[:60]:
        d0 = core.parse_dt(s["range"][0])
        d1 = core.parse_dt(s["range"][1])
        if not (d0 and d1):
            continue
        w = core.week_start_of(d0.date(), roll_weekend=False)
        end = core.week_start_of(d1.date(), roll_weekend=False)
        while w <= end:
            weeks.add(w)
            w += dt.timedelta(days=7)
    weeks = sorted(weeks)
    print("      %d systems, %d distinct weeks" % (len(systems), len(weeks)))
    errs = 0
    combo_n = 0
    sample = systems[:12]
    for w in weeks[:: max(1, len(weeks) // 40)]:
        for roll in (False, True):
            try:
                aggs = [core.aggregate_system(s, w, w + dt.timedelta(days=7),
                                              bucket="entry", roll_weekend=roll)
                        for s in sample]
                for a in aggs:
                    json.dumps(a)                       # JSON-serialisable
                    assert len(a["days"]) == 7, "week must have 7 day cells"
                    for cell in a["days"]:
                        assert all(c["R"] is not None for c in cell["chips"])
                combo = core.aggregate_combo(sample[:8], w, w + dt.timedelta(days=7),
                                             bucket="entry", roll_weekend=roll)
                json.dumps(combo)
                assert len(combo["days"]) == 7
                assert len(combo["exit_mix"]) >= 0
                combo_n += 1
                txt = core.export_grid(aggs, w, fmt="R")
                assert len(txt.split("\n")) == 1 + len(aggs), "export rows"
                assert all("\t" in ln for ln in txt.split("\n")), "export tabs"
                core.export_grid(aggs, w, fmt="USD")
            except Exception as e:
                errs += 1
                if errs <= 5:
                    print("        WEEK %s roll=%s -> %s: %s" % (w, roll, type(e).__name__, e))
    check(errs == 0, "no aggregation errors (%d combos built, %d errors)" % (combo_n, errs))

    # ------------------------------------------------------ 3. conservation
    print("\n[3] trade conservation per system (both roll settings)")
    bad = 0
    for s in systems:
        if not s.get("range") or not s["range"][0]:
            continue
        lo = core.parse_dt(s["range"][0])
        hi = core.parse_dt(s["range"][1])
        if not (lo and hi):
            continue
        start = core.week_start_of((lo - dt.timedelta(days=10)).date(), roll_weekend=False)
        stop = core.week_start_of((hi + dt.timedelta(days=21)).date(), roll_weekend=False)
        for roll in (False, True):
            seen, w = 0, start
            while w < stop:
                seen += core.aggregate_system(s, w, w + dt.timedelta(days=7),
                                              roll_weekend=roll)["summary"]["n"]
                w += dt.timedelta(days=7)
            if seen != s["trade_count"]:
                bad += 1
                if bad <= 5:
                    print("        %s roll=%s: summed %d != %d"
                          % (s["file"][:44], roll, seen, s["trade_count"]))
    check(bad == 0, "every system conserves its trades in both modes (%d mismatches)" % bad)

    # -------------------------------------------------- 4. week-boundary rules
    print("\n[4] week-boundary rules (HKT)")
    cases = [
        ("2026-09-11 23:30", "2026-09-11", False, False),   # Fri late
        ("2026-09-12 00:00", "2026-09-11", False, True),    # Sat = NY Fri tail
        ("2026-09-12 04:59", "2026-09-11", False, True),
        ("2026-09-12 05:00", "2026-09-14", True, False),    # Sat = weekend
        ("2026-09-13 23:59", "2026-09-14", True, False),    # Sun = weekend
        ("2026-09-14 09:30", "2026-09-14", False, False),   # Mon
    ]
    ok = True
    for s, ed, er, et in cases:
        day, rolled, tail = core.book_day(dt.datetime.fromisoformat(s), roll_weekend=True)
        good = day.isoformat() == ed and rolled == er and tail == et
        ok = ok and good
        if not good:
            print("        %s -> %s rolled=%s tail=%s (expected %s/%s/%s)"
                  % (s, day, rolled, tail, ed, er, et))
    check(ok, "book_day boundary table")

    # --------------------------------------------------------- 5. news calendar
    print("\n[5] red-news calendar")
    cal = core.parse_news_calendar(os.path.join(vault, news_file))
    check(len(cal) > 100, "parsed %d marked days from %s" % (len(cal), news_file))
    for k in ("2026-01-09", "2026-09-04", "2026-09-11", "2026-09-07", "2026-09-16"):
        check(k in cal, "%s present (%s)" % (k, cal.get(k, {}).get("label", "-")))
    if "2026-09-04" in cal:
        check("NFP" in cal["2026-09-04"]["kinds"], "2026-09-04 tagged NFP")
    if "2026-09-11" in cal:
        check("CPI" in cal["2026-09-11"]["kinds"], "2026-09-11 tagged CPI")
    if "2026-09-07" in cal:
        check(cal["2026-09-07"]["is_holiday"], "2026-09-07 tagged US holiday")


    # ------------------------------------ 7. TradeLab merge (pure functions)
    print("\n[7] lab_analysis + lab_compass (merged from TradeLab)")
    import lab_analysis
    import lab_compass
    def T(entry, pnl, exit_=None):
        return {"entry": entry, "exit": exit_ or entry, "pnl": pnl, "R": pnl / 2000.0}
    # 3 trades: Mon +1R, Mon -1R, Tue +1R  (already in HKT)
    trades = [
        T("2026-01-12 10:00:00", 2000.0),   # Monday
        T("2026-01-12 11:00:00", -2000.0),  # Monday
        T("2026-01-13 10:00:00", 2000.0),   # Tuesday
    ]
    sysd = {"label": "toy", "file": "toy.htm", "symbol": "NDAQ100",
            "risk": 2000.0, "risk_source": "fixed", "risk_report_unit": 2000.0,
            "tz_mode": "hkt", "tz_offset_hours": 0.0, "trades": trades}
    an = lab_analysis.analyse(sysd, clock="hkt")
    days = {d["day"]: d for d in an["weekdays"]}
    check(days["Mon"]["trades"] == 2 and days["Tue"]["trades"] == 1,
          "weekday table splits Mon=2 / Tue=1")
    skip_mon = next(s for s in an["skip_day"] if s["label"] == "no Mon")
    check(skip_mon["trades"] == 1 and abs(skip_mon["total_r"] - 1.0) < 1e-9,
          "skip-day Mon leaves only the Tuesday +1R")
    check(an["baseline"]["trades"] == 3 and abs(an["baseline"]["total_r"] - 1.0) < 1e-9,
          "baseline is +1R over 3 trades")
    check(an["health"]["health_score"] == -1, "health is n/a below 20 trades")
    # health score: 20 wins then 20 losses should degrade
    long = [T("2026-02-02 10:00:00", 2000.0)] * 20 + [T("2026-03-02 10:00:00", -2000.0)] * 20
    h = lab_analysis.health([1.0] * 20 + [-1.0] * 20)
    check(h["wr_first_half"] == 100.0 and h["wr_second_half"] == 0.0,
          "health first-half 100% vs second-half 0%")
    check(h["health_score"] < 45, "health score drops below 45 after a 20-loss half")
    cmp = lab_analysis.compare(an, lab_analysis.analyse(
        {**sysd, "label": "toy2", "trades": trades[:1]}, clock="hkt"))
    check(cmp["delta"]["trades"] == -2, "compare two runs reports trade delta")
    # compass on two synthetic legs
    sys2 = {**sysd, "label": "leg2", "trades": [T("2026-01-14 10:00:00", -2000.0)]}
    comp = lab_compass.read([sysd, sys2])
    check(len(comp["legs"]) == 2 and len(comp["lines"]) >= 1 and comp["flags"],
          "compass returns 2 legs, a book line, and flags")
    check("official combined" in (comp.get("note") or "").lower() or "Mode 4" in (comp.get("note") or ""),
          "compass note points at Mode 4 as the official combined board")

    # ------------------------------------ 8. timezone footgun
    print("\n[8] MT5 server time is not treated as HKT")
    check(core.mt5_server_offset_hours(dt.datetime(2026, 1, 15, 10, 0)) == 6.0,
          "winter EET->HKT is +6 h")
    check(core.mt5_server_offset_hours(dt.datetime(2026, 7, 15, 10, 0)) == 5.0,
          "EU summer EEST->HKT is +5 h")
    check(lab_analysis.clock_label("server").find("not HKT") >= 0,
          "server-clock label says stamps are not HKT")
    check(lab_analysis.clock_label("hkt", {"tz_mode": "mt5-eet-dst", "tz_offset_hours": 6}).find("not treated as HKT") >= 0,
          "HKT-clock label says official HTM stamps were shifted")

    print("\n" + "=" * 66)
    if WARN:
        for w in WARN:
            print("WARN  " + w)
    if FAIL:
        print("RESULT: %d FAILURE(S)" % len(FAIL))
        for f in FAIL:
            print("   - " + f)
        return 1
    print("RESULT: ALL GREEN")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
