# -*- coding: utf-8 -*-
"""Strategy Compass — 4-leg book health, ported from TradeLab (TradeLab).

This is a *raw* sum of each leg's R series (close time, R).  It does NOT apply
Trade Scoreboard's combined-account rules (max 2 open positions + hard 2R daily
loss cap).  Mode 4 / COMBO remains the official combined-account board.
"""
from __future__ import annotations

from datetime import timedelta

import core
import lab_analysis as LA


def _series(sysd):
    risk, _ = LA._risk(sysd)
    return LA._series(LA._closed(sysd), risk, bucket="exit")


def _rolling(series, weeks=4):
    if not series:
        return 0.0
    last = max(dt for dt, _ in series)
    cut = last - timedelta(weeks=weeks)
    return sum(r for dt, r in series if dt >= cut)


def _leg(sysd):
    risk, risk_src = LA._risk(sysd)
    series = LA._series(LA._closed(sysd), risk, bucket="exit")
    m = LA._metrics(series, risk)
    rs = [r for _, r in series]
    m["health"] = LA.health(rs)
    if m["profit_factor"] == float("inf"):
        m["profit_factor"] = None
        m["profit_factor_label"] = "inf"
    else:
        m["profit_factor_label"] = "%.2f" % m["profit_factor"]
    return {
        "id": sysd.get("id") or sysd.get("path"),
        "name": sysd.get("label") or sysd.get("file"),
        "symbol": sysd.get("symbol"),
        "risk": risk,
        "risk_source": risk_src,
        "metrics": m,
        "series": [(ts.isoformat(sep=" "), r) for ts, r in series],
        "last4_r": _rolling(series, 4),
    }


def read(systems):
    """Return a Compass payload for the given build_system() dicts."""
    legs = [_leg(s) for s in systems]
    if not legs:
        return {"ok": True, "legs": [], "lines": ["No runs loaded."], "flags": [],
                "note": "Select 2–4 systems in the library, then open COMPASS."}

    merged = []
    for s, leg in zip(systems, legs):
        risk, _ = LA._risk(s)
        merged.extend(LA._series(LA._closed(s), risk, bucket="exit"))
    book = LA._metrics(merged, 1.0)
    if book["profit_factor"] == float("inf"):
        book["profit_factor"] = None
        book["profit_factor_label"] = "inf"
    else:
        book["profit_factor_label"] = "%.2f" % book["profit_factor"]
    book["health"] = LA.health([r for _, r in merged])

    total_abs = sum(abs(l["metrics"]["total_r"]) for l in legs) or 1.0
    top = max(legs, key=lambda l: abs(l["metrics"]["total_r"]))
    concentration_pct = abs(top["metrics"]["total_r"]) / total_abs * 100.0
    ranked = sorted(legs, key=lambda l: l["last4_r"])
    hottest = ranked[-1]["name"] if ranked else ""
    coldest = ranked[0]["name"] if ranked else ""

    lines = [
        "BOOK  %d legs · %d trades · %.1f%% WR · PF %s · EV %+.3fR · %+.2fR · maxDD %.2fR "
        "(%d wk) · %+.3f R/wk" % (
            len(legs), book["trades"], book["win_rate"],
            book["profit_factor_label"], book.get("expectancy_r") or 0.0,
            book["total_r"], book["max_dd_r"],
            book["dd_weeks"], book["r_per_week"]),
    ]
    for leg in ranked:
        m = leg["metrics"]
        h = m.get("health") or {}
        hs = h.get("health_score", -1)
        htxt = ("%3.0f" % hs) if hs is not None and hs >= 0 else " n/a"
        lines.append(
            "  %-22s %+8.2fR  %4d tr  %5.1f%%  PF %5s  EV %+6.3fR  DD %5.2fR  "
            "last4wk %+6.2fR  health %s" % (
                (leg["name"] or "?")[:22], m["total_r"], m["trades"], m["win_rate"],
                m["profit_factor_label"], m.get("expectancy_r") or 0.0,
                m["max_dd_r"], leg["last4_r"], htxt))
    if book["max_dd_r"] > 0:
        lines.append("  efficiency %.3f R/wk per 1R of drawdown" % (
            book["r_per_week"] / book["max_dd_r"]))

    flags = []
    for leg in legs:
        h = (leg["metrics"].get("health") or {})
        hs = h.get("health_score", 100)
        if hs is not None and 0 <= hs < 45:
            flags.append("%s: health %.0f - edge softening (WR %s%% -> %s%%)" % (
                leg["name"], hs, h.get("wr_first_half"), h.get("wr_second_half")))
        if leg["last4_r"] < 0:
            flags.append("%s: last 4 weeks negative (%+.2fR)" % (leg["name"], leg["last4_r"]))
    if concentration_pct > 60:
        flags.append("one leg carries %.0f%% of the book result" % concentration_pct)
    if book["dd_weeks"] >= 6:
        flags.append("book spent %d consecutive weeks below its high" % book["dd_weeks"])
    if not flags:
        flags.append("no regime flags: every leg inside its normal band")

    # drop the bulky series from the JSON payload sent to the UI
    slim = []
    for leg in legs:
        slim.append({k: v for k, v in leg.items() if k != "series"})
    return {
        "ok": True,
        "clock_label": "HKT (MT5 official deal times are broker server time, then shifted)",
        "note": ("Raw 4-leg book (sum of R).  This is not the official combined "
                 "account: Mode 4 / COMBO still apply max 2 open positions and "
                 "the hard 2R daily loss cap.  1R defaults to $2000 when a "
                 "report's risk is missing."),
        "book": book,
        "legs": slim,
        "concentration_pct": concentration_pct,
        "hottest": hottest,
        "coldest": coldest,
        "lines": lines,
        "flags": flags,
    }


def compass_for_paths(paths):
    rows, errors = [], []
    for pth in paths:
        try:
            rows.append(core.build_system(pth, risk_unit=core.RISK_UNIT))
        except Exception as exc:
            errors.append({"path": pth, "error": str(exc)[:200]})
    payload = read(rows)
    payload["errors"] = errors
    return payload
