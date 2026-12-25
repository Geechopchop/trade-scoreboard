# -*- coding: utf-8 -*-
"""Weekday / skip-day / health analysis on Trade Scoreboard systems.

Adapted from TradeLab (TradeLab) tradelab/analysis.py and metrics._health.
Works on build_system() trade dicts (entry / exit / pnl / R).

Clock:
  * "hkt"    — use the timestamps already normalised to HKT by core.build_system
               (MT5 broker server time is shifted +6 h in winter, +5 h in EU
               summer).  TradingView exports are already HKT (offset 0).
  * "server" — rebuild the system with tz_offset_hours=0 so stamps stay as the
               official HTM printed them (broker server time, not HKT).
1R defaults to the scoreboard's fixed RISK_UNIT ($2000) when a report's risk is
missing or only estimated; the payload always says which source was used.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from statistics import mean, pstdev

import core

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _dt(s):
    return core.parse_dt(s) if s else None


def _risk(sysd):
    r = sysd.get("risk")
    if r and float(r) > 0:
        return float(r), sysd.get("risk_source") or "fixed"
    unit = float(core.RISK_UNIT or core.DEFAULT_RISK_UNIT or 2000.0)
    return unit, "fixed-default-2000"


def _closed(sysd):
    out = []
    for t in sysd.get("trades") or []:
        if t.get("pnl") is None:
            continue
        entry, exit_ = _dt(t.get("entry")), _dt(t.get("exit"))
        if not entry and not exit_:
            continue
        out.append(t)
    return out


def _r(t, risk):
    if t.get("R") is not None:
        return float(t["R"])
    if t.get("pnl") is not None and risk:
        return float(t["pnl"]) / risk
    return 0.0


def _series(trades, risk, bucket="exit"):
    rows = []
    for t in trades:
        ts = _dt(t.get(bucket)) or _dt(t.get("exit")) or _dt(t.get("entry"))
        if ts is None:
            continue
        rows.append((ts, _r(t, risk)))
    rows.sort(key=lambda x: x[0])
    return rows


def health(rs):
    """First-half vs second-half drift + 0-100 health score (TradeLab formula)."""
    n = len(rs)
    if n < 20:
        return {"samples": n, "health_score": -1,
                "verdict": "too few trades for a health read"}
    half = n // 2
    first, second = rs[:half], rs[half:]
    wr1 = sum(1 for r in first if r > 0) / len(first) * 100
    wr2 = sum(1 for r in second if r > 0) / len(second) * 100
    er1, er2 = mean(first), mean(second)
    out = {
        "samples": n,
        "wr_first_half": round(wr1, 1),
        "wr_second_half": round(wr2, 1),
        "wr_drift": round(wr2 - wr1, 1),
        "exp_first_half": round(er1, 3),
        "exp_second_half": round(er2, 3),
        "exp_drift": round(er2 - er1, 3),
        "stdev_r": round(pstdev(rs), 3),
        "rolling20_wr": round(sum(1 for r in rs[-20:] if r > 0) / 20 * 100, 1),
    }
    score = 100.0
    score -= max(0.0, -out["wr_drift"]) * 2.0
    score -= max(0.0, -out["exp_drift"]) * 40.0
    if out["rolling20_wr"] < 50:
        score -= 15
    out["health_score"] = round(max(0.0, min(100.0, score)), 1)
    if out["health_score"] >= 70:
        out["verdict"] = "healthy - edge intact"
    elif out["health_score"] >= 45:
        out["verdict"] = "watch - edge softening"
    else:
        out["verdict"] = "degraded - reduce or re-tune"
    return out


def _metrics(series, risk):
    if not series:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "profit_factor": 0.0,
                "total_r": 0.0, "expectancy_r": None, "max_dd_r": 0.0,
                "dd_weeks": 0, "r_per_week": 0.0}
    rs = [r for _, r in series]
    wins = sum(1 for r in rs if r > 0)
    gp = sum(r for r in rs if r > 0)
    gl = -sum(r for r in rs if r < 0)
    pf = (gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0)
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    weekly = {}
    for ts, r in series:
        y, w, _ = ts.isocalendar()
        weekly.setdefault("%d-W%02d" % (y, w), 0.0)
        weekly["%d-W%02d" % (y, w)] += r
    weeks = len(weekly) or 1
    cum = hi = below = longest = 0.0
    longest = 0
    below = 0
    for key in sorted(weekly):
        cum += weekly[key]
        if cum >= hi - 1e-12:
            hi = cum
            below = 0
        else:
            below += 1
            longest = max(longest, below)
    return {
        "trades": len(rs),
        "wins": wins,
        "win_rate": wins / len(rs) * 100.0,
        "profit_factor": pf,
        "total_r": sum(rs),
        "expectancy_r": (sum(rs) / len(rs)) if rs else None,
        "max_dd_r": dd,
        "dd_weeks": int(longest),
        "r_per_week": sum(rs) / weeks,
    }


def weekday_table(trades, risk, bucket="entry"):
    buckets = {}
    for t in trades:
        ts = _dt(t.get(bucket)) or _dt(t.get("entry"))
        if ts is None:
            continue
        buckets.setdefault(ts.weekday(), []).append(t)
    out = []
    for idx in sorted(buckets):
        rows = buckets[idx]
        wins = sum(1 for t in rows if _r(t, risk) > 0)
        total = sum(_r(t, risk) for t in rows)
        out.append({
            "day": DAYS[idx],
            "trades": len(rows),
            "wins": wins,
            "win_rate": wins / len(rows) * 100 if rows else 0.0,
            "total_r": total,
            "avg_r": total / len(rows) if rows else 0.0,
        })
    return out


def skip_day(trades, risk, day, bucket="entry"):
    idx = DAYS.index(day) if day in DAYS else -1
    keep = []
    for t in trades:
        ts = _dt(t.get(bucket)) or _dt(t.get("entry"))
        if ts is None or ts.weekday() == idx:
            continue
        keep.append(t)
    m = _metrics(_series(keep, risk), risk)
    m["label"] = "no " + day
    return m


def streaks(trades, risk):
    seq = [1 if _r(t, risk) > 0 else 0 for t in sorted(
        trades, key=lambda t: t.get("exit") or t.get("entry") or "")]
    best_w = best_l = cur_w = cur_l = 0
    for w in seq:
        cur_w, cur_l = (cur_w + 1, 0) if w else (0, cur_l + 1)
        best_w, best_l = max(best_w, cur_w), max(best_l, cur_l)
    return {"win": best_w, "loss": best_l}


def extremes(trades, risk, n=5):
    ordered = sorted(trades, key=lambda t: _r(t, risk))
    def row(t):
        return {"time": t.get("entry") or t.get("exit"), "R": _r(t, risk),
                "pnl": t.get("pnl")}
    return {"best": [row(t) for t in ordered[::-1][:n]],
            "worst": [row(t) for t in ordered[:n]]}


def clock_label(clock, sysd=None):
    if clock == "server":
        return "broker server time (as stamped in the official HTM; not HKT)"
    tz_mode = (sysd or {}).get("tz_mode") or ""
    off = (sysd or {}).get("tz_offset_hours")
    if tz_mode == "hkt" or (off in (0, 0.0) and tz_mode != "mt5-eet-dst"):
        return "HKT (this file was already in HKT; no shift applied)"
    return ("HKT (MT5 official deal times are broker server time, then shifted "
            "+6 h in winter / +5 h in EU summer; they are not treated as HKT)")


def load_system_for_clock(path, clock="hkt"):
    """Parse `path` in the requested clock. Default 1R is the scoreboard unit."""
    if clock == "server":
        return core.build_system(path, risk_unit=core.RISK_UNIT, tz_offset_hours=0)
    return core.build_system(path, risk_unit=core.RISK_UNIT)


def analyse(sysd, clock="hkt"):
    risk, risk_src = _risk(sysd)
    trades = _closed(sysd)
    series = _series(trades, risk)
    base = _metrics(series, risk)
    base["label"] = "all"
    skips = []
    for day in DAYS:
        v = skip_day(trades, risk, day)
        if v["trades"] == base["trades"]:
            continue
        v["delta_total_r"] = v["total_r"] - base["total_r"]
        v["delta_max_dd_r"] = v["max_dd_r"] - base["max_dd_r"]
        skips.append(v)
    ext = extremes(trades, risk, 3)
    pf = base["profit_factor"]
    if pf == float("inf"):
        pf_out = None
        pf_label = "inf"
    else:
        pf_out = pf
        pf_label = "%.2f" % pf
    base_out = dict(base)
    base_out["profit_factor"] = pf_out
    base_out["profit_factor_label"] = pf_label
    for s in skips:
        if s["profit_factor"] == float("inf"):
            s["profit_factor"] = None
            s["profit_factor_label"] = "inf"
        else:
            s["profit_factor_label"] = "%.2f" % s["profit_factor"]
    return {
        "id": sysd.get("id") or sysd.get("path"),
        "label": sysd.get("label") or sysd.get("file"),
        "file": sysd.get("file"),
        "symbol": sysd.get("symbol"),
        "clock": clock,
        "clock_label": clock_label(clock, sysd),
        "tz_mode": sysd.get("tz_mode"),
        "tz_offset_hours": sysd.get("tz_offset_hours"),
        "risk": risk,
        "risk_source": risk_src,
        "risk_report_unit": sysd.get("risk_report_unit"),
        "baseline": base_out,
        "weekdays": weekday_table(trades, risk),
        "skip_day": skips,
        "streaks": streaks(trades, risk),
        "health": health([r for _, r in series]),
        "best": ext["best"],
        "worst": ext["worst"],
        "trade_count": len(trades),
    }


def compare(a, b):
    """Side-by-side of two analyse() payloads (TradeLab Compare 2 runs)."""
    keys = ("trades", "wins", "win_rate", "profit_factor", "expectancy_r",
            "total_r", "max_dd_r", "dd_weeks", "r_per_week")
    ba, bb = a.get("baseline") or {}, b.get("baseline") or {}
    delta = {}
    for k in keys:
        va, vb = ba.get(k), bb.get(k)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            delta[k] = vb - va
        else:
            delta[k] = None
    ha = (a.get("health") or {}).get("health_score", -1)
    hb = (b.get("health") or {}).get("health_score", -1)
    delta["health_score"] = (None if (ha is None or hb is None or ha < 0 or hb < 0)
                             else hb - ha)
    return {"a": a, "b": b, "delta": delta}


def analyses_for_paths(paths, clock="hkt"):
    rows, errors = [], []
    for pth in paths:
        try:
            sysd = load_system_for_clock(pth, clock)
            rows.append(analyse(sysd, clock=clock))
        except Exception as exc:
            errors.append({"path": pth, "error": str(exc)[:200]})
    cmp = compare(rows[0], rows[1]) if len(rows) == 2 else None
    return {"ok": True, "clock": clock, "analyses": rows, "compare": cmp, "errors": errors}
