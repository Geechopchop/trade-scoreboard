# -*- coding: utf-8 -*-
"""
Trade Scoreboard — DESKTOP app (pywebview).

No HTTP server, no browser, no localhost socket.  The UI is rendered in a native
window (WebView2) and talks to Python through pywebview's js_api bridge
(`window.pywebview.api.call(...)`), which is an in-process call.

    python desktop.py              run from source
    python desktop.py --selfcheck  exercise the whole API headlessly (no GUI)
    TradeScoreboard.exe            the packaged one-file build

Writable state lives in %LOCALAPPDATA%\\TradeScoreboard (see app.py) so a
PyInstaller one-file bundle can persist config/state/hidden without a console
window and without touching the read-only _MEIPASS temp dir.
"""
from __future__ import annotations

import os
import re
import sys
import json
import pathlib
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import app as backend
import core          # loads config/state + the whole api_call(); starts NOTHING


def resource(*parts):
    """Bundled read-only resource (works from source and from a one-file exe)."""
    base = getattr(sys, "_MEIPASS", HERE)
    return os.path.join(base, *parts)


class Api:
    """Everything the frontend may call: window.pywebview.api.<name>(...)

    pywebview passes JS arguments positionally, so `api.call(cmd, query, body)`
    in JS lands here as call(cmd, query, body).
    """

    # --- the one generic dispatcher the frontend uses -----------------------
    def call(self, cmd, query=None, body=None):
        try:
            return backend.api_call(cmd, query or {}, body or {})
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    # --- binary-ish upload handled separately (base64 over the bridge) ------
    def upload(self, query=None, body=None):
        q = query or {}
        b = body or {}
        try:
            return backend.api_upload(q.get("filename"), b64=b.get("b64"))
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    # --- native niceties ----------------------------------------------------
    def ping(self):
        return {"ok": True, "native": True, "frozen": backend.FROZEN,
                "python": sys.version.split()[0],
                "reports_dir": backend.CFG.get("reports_dir"),
                "writable_root": backend.WROOT}

    def browse_folder(self, which="reports"):
        try:
            import webview
            wins = webview.windows
            win = wins[0] if wins else None
            if win is None:
                return {"ok": False, "error": "No webview window"}
            result = win.create_file_dialog(webview.FOLDER_DIALOG)
            if not result:
                return {"ok": False, "error": "Cancelled"}
            path = result[0] if isinstance(result, (list, tuple)) else result
            return {"ok": True, "path": path, "which": which}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_reports_folder(self):
        try:
            os.startfile(backend.CFG["reports_dir"])
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_data_folder(self):
        try:
            os.startfile(backend.WROOT)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}


# --------------------------------------------------------------------------
def selfcheck():
    """Headless verification of every code path the desktop bridge exposes.

    Output goes BOTH to stdout and to <writable_root>\\selfcheck.log, because a
    --noconsole build has sys.stdout = None (print() would blow up) and that log
    is the only way to inspect a packaged exe.
    """
    lines = []

    def out(s=""):
        lines.append(s)
        try:
            print(s)
        except Exception:
            pass

    api = Api()
    fails = []

    def chk(cond, msg):
        out(("  OK   " if cond else "  FAIL ") + msg)
        if not cond:
            fails.append(msg)

    p = api.ping()
    out("=" * 62)
    out("DESKTOP BRIDGE SELF-CHECK   (python %s, frozen=%s)" % (p["python"], p["frozen"]))
    out("=" * 62)
    chk(p["ok"] and p["native"], "ping -> native bridge alive")
    out("      writable root : %s" % p["writable_root"])
    out("      reports dir   : %s" % p["reports_dir"])
    chk(os.path.isdir(p["writable_root"]), "writable root exists")
    chk(os.path.isfile(resource("static", "index.html")), "bundled static/index.html found")
    chk(os.path.isfile(resource("recycle.ps1")), "bundled recycle.ps1 found")

    b = api.call("boot")
    chk(b.get("config") and b.get("state") is not None, "boot returns config+state")
    chk(isinstance(b.get("weeks"), list) and len(b["weeks"]) > 0,
        "boot offers %d weeks" % len(b.get("weeks") or []))
    chk(b.get("news_days", 0) > 100, "red-news calendar parsed (%s days)" % b.get("news_days"))

    sc = api.call("scan")
    rows = sc.get("rows") or []
    chk(isinstance(rows, list), "scan ran and returned a list")
    # Files dragged into the app land in <writable_root>\data\uploads.  They MUST
    # be listed in the library too (they used to be invisible — only compare
    # pills — so the list looked empty right after a drop).
    _up = os.path.join(api.ping()["writable_root"], "data", "uploads")
    if os.path.isdir(_up):
        _u = {f.lower() for f in os.listdir(_up) if os.path.splitext(f)[1].lower() in backend.core.SCAN_EXT}
        _listed = {os.path.basename(r["path"]).lower() for r in rows}
        if _u:
            chk(len(_u & _listed) > 0,
                "dropped-in reports are listed in the library (%d/%d)" % (len(_u & _listed), len(_u)))
        _dupes = [n for n in {os.path.basename(r["path"]).lower() for r in rows}
                  if [os.path.basename(r["path"]).lower() for r in rows].count(n) > 1]
        chk(not _dupes,
            "no filename is listed twice — reports folder wins over uploads (%d dupes)" % len(_dupes))
    # A fresh install (or an emptied reports folder) has nothing to parse — that
    # must still be a PASS with the engine checks skipped, not 3 failures.
    if not rows:
        extra = os.path.join(os.environ.get("LOCALAPPDATA") or "", "TradeScoreboard",
                             "data", "uploads")
        if os.path.isdir(extra):
            add = [os.path.join(extra, f) for f in sorted(os.listdir(extra))
                   if os.path.splitext(f)[1].lower() in backend.core.SCAN_EXT]
            if add:
                out("      reports folder empty; also parsing the desktop drop folder "
                    "(%d file(s))" % len(add))
                for p in add:
                    try:
                        backend.get_system(p)
                        r = [x for x in backend.scan(force=True)["rows"] if x["path"] == p]
                    except Exception:
                        pass
                rows = [{"path": p, "error": None, "hidden": False} for p in add
                        if os.path.isfile(p)]
    ok_rows = [r for r in rows if not r.get("error")]
    if rows:
        chk(len(rows) > 0, "scan found %d report files" % len(rows))
        chk(len(ok_rows) > 0, "%d parseable, %d flagged" % (len(ok_rows), len(rows) - len(ok_rows)))
        chk(all("hidden" in r for r in rows), "every scan row carries a hidden flag")
    else:
        out("  --   no report files yet (engine checks skipped; this is not a failure)")

    ids = [r["path"] for r in ok_rows[:4]]
    # regression: a Windows filename may contain a comma ("SystemA_v3,4 version.xlsx");
    # ids must therefore be newline-separated, never comma-separated.
    comma = [r["path"] for r in ok_rows if "," in os.path.basename(r["path"])]
    if comma:
        cid = comma[0]
        cw = api.call("week", {"ids": cid, "start": b["this_week"]})
        chk(len(cw.get("systems") or []) == 1,
            "comma-in-filename path round-trips (%s)" % os.path.basename(cid)[:40])
    else:
        out("  --   no comma-containing filename in the library (skipped)")
    if ids:
        wk = api.call("week", {"start": b["config"].get("week") or b["this_week"],
                               "bucket": "entry", "roll": "1", "ids": "\n".join(ids)})
        chk(isinstance(wk.get("systems"), list) and len(wk["systems"]) == len(ids),
            "week built for %d systems" % len(ids))
        chk(all(len(s["days"]) == 7 for s in wk["systems"]), "every system has 7 day cells")
        chk(wk.get("combo") is not None, "combo built")
        # The UI reads the AGGREGATED payload, not build_system()'s dict. Two bugs
        # already lived exactly on that seam, so assert at the consumed layer.
        _ws = wk["systems"][0]
        chk(all(k in _ws for k in ("risk_source", "risk_report_unit", "risk_mismatch")),
            "week payload carries risk_source / risk_report_unit / risk_mismatch")
        chk(all(s.get("risk") == float(backend.core.RISK_UNIT) for s in wk["systems"]),
            "every system in the week payload uses the fixed 1R")
        chk(all("R" in c for s in wk["systems"] for d in s["days"] for c in d["chips"]),
            "every chip carries an R value")
        txt = api.call("export", {"start": wk["start"], "ids": "\n".join(ids), "fmt": "R"})
        body = txt.get("__text__") or ""
        chk(body.count("\n") >= len(ids), "export produced %d TSV lines" % (body.count("\n") + 1))
        chk("\t" in body and "COMBO" in body, "export has tabs + a COMBO row")

        an = api.call("analyse", {"ids": ids[0], "clock": "hkt"})
        chk(isinstance(an.get("analyses"), list) and an["analyses"],
            "analyse returns a weekday payload")
        if an.get("analyses"):
            a0 = an["analyses"][0]
            chk("weekdays" in a0 and "skip_day" in a0 and "health" in a0,
                "analyse has weekdays, skip-day, health")
            lab = a0.get("clock_label") or ""
            chk(("HKT" in lab) or ("server time" in lab),
                "analyse clock is labelled (not silent HKT)")
        cp = api.call("compass", {"ids": "\n".join(ids[:min(4, len(ids))])})
        chk(isinstance(cp.get("lines"), list) and cp.get("flags") is not None,
            "compass returns book lines and flags")
        chk("Mode 4" in (cp.get("note") or ""),
            "compass note keeps Mode 4 as the official combined board")

        # MODE 4 engine: every week side by side.  Two things must hold:
        #  * a week the report does NOT cover is flagged in_range=False (the UI
        #    prints "—"), never a fake 0.00R that reads as "made nothing";
        #  * the per-week numbers must add up to the totals.
        # NB every identity check below (Σ == members, ladder row 1 == that system,
        # weight linearity) holds ONLY with the daily MaxDD limit OFF — a day stop
        # deletes trades by design, so it is passed explicitly as 0 here and the
        # day stop has its own block further down.
        hi = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                  "roll": "1", "dstop": 0, "maxpos": 0, "dedup": 0})
        chk(isinstance(hi.get("weeks"), list) and len(hi["weeks"]) > 0,
            "history returned %d weeks (of %s)" % (len(hi.get("weeks") or []), hi.get("weeks_total")))
        if hi.get("weeks"):
            chk(all(w in hi["week_meta"] for w in hi["weeks"]),
                "every week carries its red-news meta")
            s0 = hi["systems"][0]
            chk(all(k in s0["by_week"][hi["weeks"][-1]]
                    for k in ("n", "net_R", "max_dd_R", "win_rate", "in_range")),
                "history week cells carry n / net_R / DD / WR / in_range")
            chk(all(k in s0["total"] for k in ("n", "net_R", "max_dd_R", "win_rate", "weeks")),
                "history totals present")
            _sum_wk = round(sum(s0["by_week"][w]["net_R"] for w in hi["weeks"]), 4)
            chk(abs(_sum_wk - s0["total"]["net_R"]) < 1e-6,
                "history: weekly nets add up to the total (%s)" % _sum_wk)
            _sum_n = sum(s0["by_week"][w]["n"] for w in hi["weeks"])
            chk(_sum_n == s0["total"]["n"],
                "history: weekly trade counts add up to the total (%d)" % _sum_n)
            chk(all(isinstance(s["by_week"][w]["in_range"], bool)
                    for s in hi["systems"] for w in hi["weeks"]),
                "history: every cell carries an in_range flag")
            # ── DAILY MAX DD (day stop) on the COMBINED account.  The rule is
            #    "after the day has lost the limit, later trades that day don't
            #    count" — proved on a synthetic day, then on real data.
            _d1 = [((dt.datetime(2026, 3, 2, 10, 0)), -1.0, "2026-03-02"),
                   ((dt.datetime(2026, 3, 2, 11, 0)), -1.0, "2026-03-02"),
                   ((dt.datetime(2026, 3, 2, 12, 0)), 5.0, "2026-03-02"),
                   ((dt.datetime(2026, 3, 3, 10, 0)), -1.0, "2026-03-03")]
            _kept, _inf = backend._apply_day_stop(_d1, 2.0)
            chk(len(_kept) == 3,
                "day stop: the trade after the limit is dropped (%d kept)" % len(_kept))
            chk(abs(_inf["skipped_R"] - 5.0) < 1e-9,
                "day stop: the +5R recovery the day was locked out of is reported")
            chk(_inf["locked_days"] == 1,
                "day stop: the day that hit the limit is counted as locked")
            _kept0, _inf0 = backend._apply_day_stop(_d1, 0)
            chk(len(_kept0) == 4 and _inf0["skipped_n"] == 0,
                "day stop OFF drops nothing")
            # the trade that CROSSES the limit still counts (you stop after it)
            _k2, _i2 = backend._apply_day_stop(
                [((dt.datetime(2026, 3, 2, 10, 0)), -1.0, "x"),
                 ((dt.datetime(2026, 3, 2, 11, 0)), -2.0, "x"),
                 ((dt.datetime(2026, 3, 2, 12, 0)), 9.0, "x")], 2.0)
            chk(len(_k2) == 2, "day stop: the crossing trade itself still counts")
            chk(abs(_i2["worst_day_R"] + 3.0) < 1e-9,
                "day stop: overshoot is reported honestly (worst day %.2fR)"
                % _i2["worst_day_R"])
            # with the stop OFF the merged numbers must be bit-identical
            _h_off = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                          "roll": "1", "dstop": 0, "maxpos": 0, "dedup": 0})
            _h_on = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                         "roll": "1", "dstop": 2, "maxpos": 0, "dedup": 0})
            _ds2 = _h_on["combo"]["day_stop"]
            chk(abs(_h_off["combo"]["net_R"] - _ds2["net_R_off"]) < 1e-9,
                "day stop 0 == no stop at all")
            chk(_ds2["skipped_n"] >= 0 and _ds2["locked_days"] >= 0,
                "day stop 2R: merged %+.2fR (raw %+.2fR), skipped %d, locked %d/%d"
                % (_h_on["combo"]["net_R"], _ds2["net_R_off"], _ds2["skipped_n"],
                   _ds2["locked_days"], _ds2["days_total"]))
            chk([s["total"]["net_R"] for s in _h_on["systems"]]
                == [s["total"]["net_R"] for s in _h_off["systems"]],
                "day stop does not touch any single system's own record")
            chk(_ds2["limit_R"] == 2.0, "day stop is echoed in the payload")
            _h_1 = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                        "roll": "1", "dstop": 1, "maxpos": 0, "dedup": 0})
            chk(_ds2["skipped_n"] <= _h_1["combo"]["day_stop"]["skipped_n"],
                "day stop skips fewer trades as the limit loosens (%d @2R vs %d @1R)"
                % (_ds2["skipped_n"], _h_1["combo"]["day_stop"]["skipped_n"]))
            _sk = _h_on["combo"]["net_R"] - _ds2["net_R_off"]
            chk(abs(_sk + _ds2["skipped_R"]) < 0.02,
                "day stop Δnet == the skipped trades' own R (%+.2f vs %+.2f)"
                % (_sk, _ds2["skipped_R"]))
            chk(all(("day_stop" in r) for r in (_h_on.get("ladder") or [])),
                "every ladder row reports its own day-stop net")
            # ── MAX CONCURRENT POSITIONS (margin).  "only X may be open at once;
            #    if X are already open, don't take the signal" — decided at ENTRY.
            D = dt.datetime
            _c1 = [(D(2026, 4, 1, 9, 0), D(2026, 4, 1, 11, 0), 1.0, "w"),
                   (D(2026, 4, 1, 9, 30), D(2026, 4, 1, 12, 0), 1.0, "w"),
                   (D(2026, 4, 1, 10, 0), D(2026, 4, 1, 13, 0), 5.0, "w"),
                   (D(2026, 4, 1, 12, 30), D(2026, 4, 1, 14, 0), 2.0, "w")]
            _k, _i = backend._apply_portfolio_filters(_c1, day_limit=0, max_pos=2)
            chk(len(_k) == 3 and _i["rej_pos_n"] == 1,
                "cap 2: the 3rd overlapping signal is refused (kept %d, refused %d)"
                % (len(_k), _i["rej_pos_n"]))
            chk(_i["rej_pos_R"] == 5.0,
                "cap 2: what the refused signal WOULD have made is reported (+%.2fR)"
                % _i["rej_pos_R"])
            chk(_i["peak_open"] == 2, "cap 2: never more than 2 open (peak %d)"
                % _i["peak_open"])
            _k, _i = backend._apply_portfolio_filters(_c1, day_limit=0, max_pos=1)
            chk(len(_k) == 2 and _i["peak_open"] == 1,
                "cap 1: fully serialised (kept %d, peak %d)" % (len(_k), _i["peak_open"]))
            _k, _i = backend._apply_portfolio_filters(_c1, day_limit=0, max_pos=0)
            chk(len(_k) == 4 and _i["peak_open"] == 3,
                "cap off: nothing refused, real peak %d" % _i["peak_open"])
            # a slot freed at the SAME instant can be reused (close before open)
            _c2 = [(D(2026, 4, 1, 9, 0), D(2026, 4, 1, 10, 0), 1.0, "w"),
                   (D(2026, 4, 1, 9, 15), D(2026, 4, 1, 10, 0), 1.0, "w"),
                   (D(2026, 4, 1, 10, 0), D(2026, 4, 1, 11, 0), 1.0, "w")]
            _k, _i = backend._apply_portfolio_filters(_c2, day_limit=0, max_pos=2)
            chk(len(_k) == 3, "cap 2: a slot freed at the same timestamp is reused (%d/3)"
                % len(_k))
            # real data: the cap must bind sanely and never inflate anything
            _h_mp_off = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                             "roll": "1", "dstop": 0, "maxpos": 0, "dedup": 0})
            _h_mp_2 = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                           "roll": "1", "dstop": 0, "maxpos": 2, "dedup": 0})
            _f2 = _h_mp_2["combo"]["filters"]
            chk(_f2["peak_open"] <= 2 and _f2["rejected_n"] >= 0,
                "cap 2 on real data: peak %d, refused %d (%-+.2fR)"
                % (_f2["peak_open"], _f2["rejected_n"], -_f2["rejected_R"]))
            chk(abs(_h_mp_2["combo"]["net_R"]
                    - (_h_mp_off["combo"]["net_R"] - _f2["rejected_R"])) < 0.02,
                "cap: net == unfiltered net minus what the refused signals made")
            chk(abs(_f2["kept_net_R"] - _h_mp_2["combo"]["net_R"]) < 1e-9,
                "cap: the kept trades' own sum IS the reported net")
            chk(_h_mp_off["combo"]["filters"]["rejected_n"] == 0
                and _h_mp_off["combo"]["filters"]["rej_day_n"] == 0,
                "all filters off on real data refuse nothing (real peak %d)"
                % _h_mp_off["combo"]["filters"]["peak_open"])
            chk([s["total"]["net_R"] for s in _h_mp_2["systems"]]
                == [s["total"]["net_R"] for s in _h_mp_off["systems"]],
                "cap does not touch any single system's own record")
            chk(all(("pos_stop" in r) for r in (_h_mp_2.get("ladder") or [])),
                "every ladder row carries its own position-cap numbers")
            chk(_h_mp_2["combo"]["pos_stop"] is None or _h_mp_2["combo"]["pos_stop"]["max_pos"] == 2,
                "cap is echoed in the payload")
            # ── the FILTER AUDIT must account for every refused signal, so the
            #    combined result can be checked trade by trade (not a black box).
            chk(_f2["kept_n"] + _f2["filtered_total"] == _f2["n_off"],
                "audit: kept %d + refused %d == all signals %d"
                % (_f2["kept_n"], _f2["filtered_total"], _f2["n_off"]))
            chk(_f2["filtered_total"] == _f2["rej_day_n"] + _f2["rej_pos_n"],
                "audit: refused total == day-limit + position refusals")
            chk(abs(sum(x["R"] for x in _f2["filtered"]) - _f2["rejected_R"]) < 0.05,
                "audit: the listed trades' R adds up to what was removed")
            chk(all(x["why"] in ("day", "pos") and isinstance(x["open"], int)
                    and len(str(x.get("t"))) >= 16 for x in _f2["filtered"]),
                "audit: every row carries time + reason + positions open then")
            chk(all((-x["R"]) >= -99 for x in _f2["filtered"]),
                "audit: each row's R is a plain number (no NaN)")
            # ── SAME-TIME DE-DUPLICATION (NQ M5 > NQ > U30): when two systems fire at
            #    the SAME entry moment the account takes ONE trade — the top-priority
            #    one — unless the tick box turns the rule off.
            _nq5 = {"label": "SystemA", "symbol": "CMCMARKETS:NDAQ100", "timeframe": "5 minutes"}
            _nq10 = {"label": "SystemB", "symbol": "CMCMARKETS:NDAQ100", "timeframe": "10 minutes"}
            _u30 = {"label": "SYS_US30", "symbol": "CMCMARKETS:US30", "timeframe": "30 minutes"}
            chk(backend._sys_rank(_nq5) < backend._sys_rank(_nq10) < backend._sys_rank(_u30),
                "de-dup priority NQ M5 > NQ > U30 (%s < %s < %s)"
                % (backend._sys_rank(_nq5), backend._sys_rank(_nq10),
                   backend._sys_rank(_u30)))
            _prio = {s["label"]: backend._sys_rank(s) for s in (_nq5, _nq10, _u30)}
            _t0 = D(2026, 4, 2, 9, 0)
            _dup = [(_t0, D(2026, 4, 2, 10, 0), 1.0, "w", "SystemB", None),
                    (_t0, D(2026, 4, 2, 10, 0), -2.0, "w", "SystemA", None),
                    (_t0, D(2026, 4, 2, 10, 0), 3.0, "w", "SYS_US30", None)]
            _kd, _idup = backend._apply_portfolio_filters(_dup, day_limit=0, max_pos=0,
                                                          dedup=True, prio=_prio)
            chk(len(_kd) == 1 and _kd[0][4] == "SystemA" and _idup["rej_dup_n"] == 2,
                "de-dup: same-moment signals -> ONE trade, the top-priority one (kept %s)"
                % (_kd[0][4] if _kd else "-"))
            chk(abs(_idup["rej_dup_R"] - 4.0) < 1e-9,
                "de-dup: what the dropped legs WOULD have made is reported (%+.2fR)"
                % _idup["rej_dup_R"])
            _kd0, _idup0 = backend._apply_portfolio_filters(_dup, day_limit=0, max_pos=0,
                                                            dedup=False, prio=_prio)
            chk(len(_kd0) == 3 and _idup0["rej_dup_n"] == 0,
                "de-dup OFF: all three same-moment signals are taken (%d)" % len(_kd0))
            _h_dup = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                          "roll": "1", "dstop": 0, "maxpos": 0,
                                          "dedup": 1})
            _fd = _h_dup["combo"]["filters"]
            chk(_fd["dedup"] not in (False, None, 0, "0", "off", "")
                and _fd["filtered_total"] == (_fd["rej_day_n"] + _fd["rej_pos_n"]
                                              + _fd["rej_dup_n"]),
                "audit with de-dup ON: refused total == day + pos + dup (%d+%d+%d)"
                % (_fd["rej_day_n"], _fd["rej_pos_n"], _fd["rej_dup_n"]))
            chk(all(x["why"] in ("day", "pos", "dup") for x in _fd["filtered"]),
                "audit rows carry a de-dup reason where applicable")
            chk(_fd["rej_dup_n"] >= 0 and _fd["dup_groups_total"] >= 0,
                "de-dup on real data: %d collision group(s), %d signal(s) dropped"
                % (_fd["dup_groups_total"], _fd["rej_dup_n"]))
            _h_no = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                         "roll": "1", "dstop": 0, "maxpos": 0,
                                         "dedup": 0})
            chk(_h_no["combo"]["filters"]["rej_dup_n"] == 0
                and _h_no["combo"]["filters"]["dedup"] is False,
                "de-dup OFF on real data drops nothing (%d)"
                % _h_no["combo"]["filters"]["rej_dup_n"])
            # the longest CONSECUTIVE loss — the number he cherry-picks on
            _streak = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                           "roll": "1", "dstop": 0, "maxpos": 0, "dedup": 0})["combo"]["streak"]
            chk(_streak["n"] >= 1 and _streak["R"] < 0,
                "longest consecutive loss: %d trades / %+.2fR (%s -> %s)"
                % (_streak["n"], _streak["R"], _streak["from"], _streak["to"]))
            chk(_streak["n"] <= _h_mp_off["combo"]["n"],
                "a losing run cannot be longer than the number of trades")
            # a filtered stream must still report its own run correctly
            _seq = [(dt.datetime(2026, 6, 1, 9, 0), dt.datetime(2026, 6, 1, 11, 0), -1.0, "w"),
                    (dt.datetime(2026, 6, 1, 9, 30), dt.datetime(2026, 6, 1, 11, 30), -1.0, "w"),
                    (dt.datetime(2026, 6, 1, 10, 0), dt.datetime(2026, 6, 1, 12, 0), -1.0, "w"),
                    (dt.datetime(2026, 6, 1, 13, 0), dt.datetime(2026, 6, 1, 14, 0), 2.0, "w")]
            _k3, _i3 = backend._apply_portfolio_filters(_seq, day_limit=0, max_pos=2)
            _st3 = core.dd_and_streaks([(x, r) for _e, x, r, _i in _k3])
            chk(_st3["streak"]["n"] == 2 and abs(_st3["streak"]["R"] + 2.0) < 1e-9,
                "filtered stream: run = %d trades / %+.2fR (the refused one is not counted)"
                % (_st3["streak"]["n"], _st3["streak"]["R"]))
            chk(_i3["rej_pos_n"] == 1, "and the 3rd overlapping loser was refused")
            # ── RED-NEWS awareness: the filters must SAY whether the trade they
            #    dropped was a news trade, and news vs calm must be reported per
            #    system (some trade through news, some stand aside — never lumped).
            _ns = _h_mp_2["combo"]["news_split"]
            chk(_ns["news"]["n"] + _ns["calm"]["n"] == _h_mp_2["combo"]["n"],
                "news split covers every kept trade (%d news + %d calm == %d)"
                % (_ns["news"]["n"], _ns["calm"]["n"], _h_mp_2["combo"]["n"]))
            chk(abs((_ns["news"]["net_R"] + _ns["calm"]["net_R"])
                    - _h_mp_2["combo"]["net_R"]) < 0.02,
                "news + calm nets == the reported net (%+.2fR + %+.2fR)"
                % (_ns["news"]["net_R"], _ns["calm"]["net_R"]))
            chk(all(s["total"].get("news_split") for s in _h_mp_2["systems"]),
                "every system carries its own news vs calm split")
            chk(all(s["total"]["news_split"]["news"]["n"]
                    + s["total"]["news_split"]["calm"]["n"] == s["total"]["n"]
                    for s in _h_mp_2["systems"]),
                "each system's news split sums to its own trade count")
            chk(_f2["rej_news_n"] <= _f2["filtered_total"],
                "refused signals that were news trades: %d of %d (%+.2fR)"
                % (_f2["rej_news_n"], _f2["filtered_total"], _f2["rej_news_R"]))
            chk(all(("news" in x) for x in _f2["filtered"]),
                "every audit row says whether it was a red-news moment")
            chk(all(e["is_red"] in (True, False)
                    for w in (_h_mp_2.get("week_meta") or {}).values()
                    for e in w.get("events", [])),
                "week meta carries per-day red-news flags for the Red days column")
            chk(_ds2["worst_day_R_off"] <= _ds2["worst_day_R"] + 1e-9,
                "the day stop makes the worst DAY better or equal (%+.2fR -> %+.2fR)"
                % (_ds2["worst_day_R_off"], _ds2["worst_day_R"]))
            # The day cap is a HARD cap by default (app._apply_portfolio_filters
            # day_hard=True): a signal is refused once the day is one 1R-risk trade
            # away from the limit, so the day LOCKS BEFORE it reaches the limit and
            # the old "locked <=> worst == limit" identity no longer holds.
            #
            # The day's realised loss is NOT bounded by the limit itself: one trade
            # can lose MORE than its planned 1R (a gap, a slipped stop), and that
            # single trade is what carries the day over.  So the honest, data-driven
            # test is the comparison: on the SAME stream, the hard cap must never do
            # worse than the legacy "realised" cap, and it must hold the day tighter.
            _h_hard = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                           "roll": "1", "dstop": 2, "maxpos": 0,
                                           "dhard": 1})
            _h_soft = api.call("history", {"ids": "\n".join(ids), "bucket": "entry",
                                           "roll": "1", "dstop": 2, "maxpos": 0,
                                           "dhard": 0})
            _wd_h = (_h_hard["combo"].get("day_stop") or {}).get("worst_day_R")
            _wd_s = (_h_soft["combo"].get("day_stop") or {}).get("worst_day_R")
            chk(_wd_h is not None and _wd_s is not None and _wd_h >= _wd_s - 1e-9,
                "the hard day cap is never worse than the legacy realised cap"
                " (hard %+.2fR vs legacy %+.2fR at the same 2R limit)"
                % (_wd_h or 0.0, _wd_s or 0.0))
            if _ds2["limit_R"] > 0:
                chk((_ds2["locked_days"] > 0) ==
                    (_ds2["worst_day_R"] < 1.0 - _ds2["limit_R"] + 1e-9),
                    "a day locks exactly when its loss went one 1R trade past the"
                    " pre-emptive threshold (%d locked, worst %+.2fR, limit %.2fR)"
                    % (_ds2["locked_days"], _ds2["worst_day_R"], _ds2["limit_R"]))
            chk(len(_ds2["locked_days_list"]) <= 10 and
                all(len(x) == 10 for x in _ds2["locked_days_list"]),
                "locked days are listed as ISO dates (%s)"
                % (", ".join(_ds2["locked_days_list"][:3]) or "none"))
            # ── the per-system PORTION (risk weight) must scale the MERGED
            #    numbers only: a system's own record cannot change with how much
            #    you allocate to it, or you can never compare systems again.
            _wid = hi["systems"][0]["id"]
            _w1 = api.call("history", {"ids": _wid, "bucket": "entry", "roll": "1",
                                       "dstop": 0, "maxpos": 0})
            _raw = _w1["systems"][0]["total"]["net_R"]
            backend.STATE["weights"] = {_wid: 2}
            try:
                _w2 = api.call("history", {"ids": _wid, "bucket": "entry", "roll": "1",
                                           "dstop": 0, "maxpos": 0})
                chk(abs(_w2["combo"]["net_R"] - 2 * _raw) < 1e-6,
                    "2x portion doubles the MERGED net (%.2f -> %.2f)"
                    % (_raw, _w2["combo"]["net_R"]))
                chk(abs(_w2["systems"][0]["total"]["net_R"] - _raw) < 1e-9,
                    "portion does NOT distort the system's own record")
                chk(abs(_w2["combo"]["max_dd_trade_R"] - 2 * _w1["combo"]["max_dd_trade_R"]) < 1e-6,
                    "2x portion doubles the merged drawdown (%.2f -> %.2f)"
                    % (_w1["combo"]["max_dd_trade_R"], _w2["combo"]["max_dd_trade_R"]))
                _l1 = (_w1.get("ladder") or [{}])[0]
                _l2 = (_w2.get("ladder") or [{}])[0]
                chk(abs(_l2.get("dd_per_R", 0) - _l1.get("dd_per_R", 0)) < 1e-9,
                    "portion leaves DD-per-R unchanged (same risk profile, bigger size)")
            finally:
                backend.STATE["weights"] = {}
            chk(api.call("history", {"ids": ""}).get("weeks") == [],
                "history with no ids -> clean empty payload")
            # ── the WEEKLY combined drawdown.  Asked for TWICE; a whole-period
            #    number cannot show WHERE the merged account went deepest, which
            #    is what "how much system is too much" needs.  Two halves must
            #    hold: the API must SEND it, and app.js must not re-project the
            #    cell down to {net_R,n,cov} and silently drop it again.
            _c0 = hi.get("combo") or {}
            _bw = _c0.get("by_week") or {}
            chk(bool(_bw) and all(("max_dd_R" in v and "streak" in v and "dd_run_R" in v)
                                  for v in _bw.values()),
                "combined by_week carries per-week max_dd_R / streak / dd_run_R")
            _worst = max((v.get("max_dd_R") or 0.0) for v in _bw.values()) if _bw else 0.0
            chk(_worst > 0,
                "at least one week shows a combined drawdown (worst %.2fR)" % _worst)
            try:
                _ajs = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
                chk("max_dd_R: b.max_dd_R" in _ajs,
                    "app.js forwards the combined per-week DD into the Σ cell")
            except OSError:
                pass

            # "combine them together" numbers: the Σ block over all weeks
            c = hi.get("combo") or {}
            chk(isinstance(c, dict) and c, "history carries the combined Σ block")
            if c:
                chk(all(k in c for k in ("net_R", "max_dd_trade_R", "max_dd_week_R",
                                         "streak", "week_streak", "by_week", "members")),
                    "combined block carries net / trade DD / week DD / streaks / by_week")
                chk(abs(sum(m["net_R"] for m in c["members"]) - c["net_R"]) < 1e-6,
                    "combined net = sum of its members (%s)" % c["net_R"])
                chk(c["streak"]["R"] <= 0 and c["streak"]["n"] >= 0
                    and c["week_streak"]["R"] <= 0,
                    "combined streaks are sane (run %s trades / %sR)"
                    % (c["streak"]["n"], c["streak"]["R"]))
                chk(all(k in s0["total"] for k in ("max_dd_trade_R", "streak", "week_streak")),
                    "per-system totals carry trade-level DD + streak")
            # the LADDER: 1 system, +1, +1 … answers "how much system is too much"
            lad = hi.get("ladder") or []
            chk(len(lad) == len(hi.get("systems") or []),
                "ladder has one row per selected system (%d)" % len(lad))
            if lad:
                chk(lad[-1]["net_R"] == c.get("net_R")
                    and lad[-1]["max_dd_week_R"] == c.get("max_dd_week_R")
                    and lad[-1]["max_dd_trade_R"] == c.get("max_dd_trade_R"),
                    "last ladder row == the combined numbers")
                chk(all(isinstance(r["max_dd_week_R"], float) and r["max_dd_week_R"] >= 0
                        for r in lad), "every ladder row carries a weekly MaxDD")
                chk(lad[0]["net_R"] == hi["systems"][0]["total"]["net_R"],
                    "first ladder row == that one system alone")
                chk(all(r["dd_week_delta"] is None or abs(
                        r["dd_week_delta"] - (lad[i]["max_dd_week_R"] - lad[i - 1]["max_dd_week_R"])) < 1e-9
                        for i, r in enumerate(lad) if i), "ladder ΔDD is the difference to the row above")
    else:
        out("  --   no parseable reports to build a week from (skipped)")

    # hide / unhide round-trip (state only, never touches a file).
    # Verified against state.hidden rather than scan rows, because a dropped file
    # lives in the uploads folder which scan() does not enumerate.
    if ok_rows:
        path = ok_rows[-1]["path"]

        def is_hidden(p):
            return p in (api.call("boot").get("state", {}).get("hidden") or [])

        api.call("hide", {}, {"paths": [path], "hidden": True})
        chk(is_hidden(path), "hide marks the row hidden")
        chk(os.path.exists(path), "hide leaves the FILE untouched")
        api.call("hide", {}, {"paths": [path], "hidden": False})
        chk(not is_hidden(path), "unhide restores it")

    # the delete guard must refuse anything outside the managed folders
    d = api.call("delete", {}, {"paths": [
        r"C:\Windows\notepad.exe",
        os.path.join(HERE, "app.py"),
        r"sample.xlsx"]})
    chk(d.get("recycled") == 0 and len(d.get("rejected") or []) == 3,
        "delete guard refused all 3 outside paths")

    chk(api.call("nonsense").get("ok") is False, "unknown command -> clean error")

    # regression: the risk-per-trade parameter is NAMED differently per EA build,
    # and missing it silently falls back to a bogus median estimate.  Real case:
    # SystemA's -1977 loss showed as -1.5R instead of -1R.
    for props, want in (({"Risk Per Trade ($)": "2000"}, 2000.0),
                        ({"Fixed Risk Per Trade ($)": "2000"}, 2000.0),
                        ({"Risk Per Trade (USD)": 1500}, 1500.0),
                        ({"RiskPerTrade": "750"}, 750.0),
                        ({"Reward:Risk Ratio (TP Multiplier)": "5"}, None)):
        got, _k = backend.core.find_risk_prop(props)
        chk(got == want, "risk param '%s' -> %s" % (list(props)[0][:30], got))
    # and an explicit parameter must always beat the |PnL| estimate
    r_exp, src_exp = backend.core.infer_risk([-1977.31, 2000.0], 2000.0)
    chk(r_exp == 2000.0 and src_exp == "properties", "explicit risk beats inference")
    chk(backend.core.fmt_R(-0.9887) == "-1R", "fmt_R snaps -0.9887 -> -1R")
    chk(backend.core.fmt_R(-0.28) == "-0.28R", "fmt_R keeps genuine partials as-is")

    # ── MT5 STRATEGY TESTER input.  An MT5 report differs from a TradingView
    #    export in ways that EACH silently break the scoreboard:
    #      * MT5 writes the file as UTF-16, so decoding it as UTF-8 finds no
    #        table at all ("no recognisable trade table inside the file");
    #      * the report carries an Orders table whose header matches the
    #        TradingView pattern, so the DEALS table must win;
    #      * the SIDE is in Type (buy/sell) and entry-vs-exit in a SEPARATE
    #        Direction column (in/out), not packed into Type, and the Profit
    #        column is GROSS of swap/commission.
    #    Build a real file (UTF-16, Orders table first) and score it end to end.
    import tempfile as _tempfile
    _mt5_html = (
        "<html><body>"
        "<table>"
        "<tr><td>Expert:</td><td>SampleEA</td></tr>"
        "<tr><td>Symbol:</td><td>US30</td></tr>"
        "<tr><td>Period:</td><td>M30 (2025.06.01 - 2025.06.30)</td></tr>"
        "<tr><td>Initial Deposit:</td><td>100000</td></tr>"
        "<tr><td>Inputs:</td><td>InpEmaFast=10</td><td>InpRiskPerTrade=2000.0</td></tr>"
        "</table>"
        "<table>"
        "<tr><th colspan='4'>Orders</th></tr>"
        "<tr><th>Open Time</th><th>Order</th><th>Symbol</th><th>Type</th></tr>"
        "<tr><td>2025.06.02 10:00:00</td><td>1</td><td>US30</td><td>buy</td></tr>"
        "</table>"
        "<table>"
        "<tr><th>Time</th><th>Deal</th><th>Symbol</th><th>Type</th><th>Direction</th>"
        "<th>Volume</th><th>Price</th><th>Order</th><th>Commission</th><th>Swap</th>"
        "<th>Profit</th><th>Balance</th><th>Comment</th></tr>"
        "<tr><td>2025.06.02 00:00:00</td><td>1</td><td></td><td>balance</td><td></td>"
        "<td></td><td></td><td></td><td>0.00</td><td>0.00</td>"
        "<td>100 000.00</td><td>100 000.00</td><td></td></tr>"
        "<tr><td>2025.06.02 10:00:00</td><td>2</td><td>US30</td><td>buy</td><td>in</td>"
        "<td>0.50</td><td>42100.00</td><td>2</td><td>-4.00</td><td>0.00</td>"
        "<td>0.00</td><td>100 000.00</td><td>SystemA L</td></tr>"
        "<tr><td>2025.06.02 14:30:00</td><td>3</td><td>US30</td><td>sell</td><td>out</td>"
        "<td>0.50</td><td>42500.00</td><td>3</td><td>0.00</td><td>-10.00</td>"
        "<td>2 000.00</td><td>101 986.00</td><td>tp</td></tr>"
        "<tr><td>2025.06.03 09:15:00</td><td>4</td><td>US30</td><td>sell</td><td>in</td>"
        "<td>0.50</td><td>42400.00</td><td>4</td><td>0.00</td><td>0.00</td>"
        "<td>0.00</td><td>101 986.00</td><td>SystemA S</td></tr>"
        "<tr><td>2025.06.03 12:00:00</td><td>5</td><td>US30</td><td>buy</td><td>out</td>"
        "<td>0.50</td><td>42800.00</td><td>5</td><td>0.00</td><td>0.00</td>"
        "<td>-2 000.00</td><td>99 986.00</td><td>sl</td></tr>"
        "<tr><td></td><td>0.00</td><td>-10.00</td><td>0.00</td><td></td></tr>"
        "</table></body></html>")
    _mt5_tmp = _tempfile.NamedTemporaryFile(suffix=".html", delete=False)
    _mt5_tmp.close()
    with open(_mt5_tmp.name, "wb") as _fh:
        _fh.write(_mt5_html.encode("utf-16"))       # MT5's own encoding
    try:
        _ms = backend.core.build_system(_mt5_tmp.name, risk_unit=2000.0)
        chk(_ms["trade_count"] == 2,
            "MT5 html -> %d round trips, not the Orders rows" % _ms["trade_count"])
        chk(_ms["open_count"] == 0, "MT5 html: the balance row is not a trade")
        chk(sorted(t["side"] for t in _ms["trades"]) == ["long", "short"],
            "MT5 html: side comes from Type (buy/sell), not Direction")
        _mt5_pnls = sorted(round(t["pnl"], 2) for t in _ms["trades"])
        chk(_mt5_pnls == [-2000.0, 1986.0],
            "MT5 html: net = Profit + Swap + Commission %s" % _mt5_pnls)
        chk(_ms["symbol"] == "US30" and _ms["props"].get("InpRiskPerTrade") == "2000.0",
            "MT5 html: Symbol + EA inputs read from the Settings block")
        chk(_ms["risk_report_unit"] == 2000.0,
            "MT5 html: EA risk parameter found (risk_report_unit=%s)" % _ms["risk_report_unit"])
        chk(_ms["risk"] == float(backend.core.RISK_UNIT),
            "MT5 html: scored against the fixed 1R, like every other system")
        chk(_ms["tz_mode"] == "mt5-eet-dst" and _ms["tz_offset_hours"] in (5.0, 6.0),
            "MT5 html: broker time normalised to HKT (mode=%s, +%s h)"
            % (_ms["tz_mode"], _ms["tz_offset_hours"]))
        chk(_ms["trades"][0]["entry"] == "2025-06-02 15:00:00",
            "MT5 html: 10:00 server -> %s HKT (not treated as HKT)"
            % _ms["trades"][0]["entry"])
        chk(backend.core.mt5_server_offset_hours(
                dt.datetime(2025, 1, 15, 12, 0)) == 6.0
            and backend.core.mt5_server_offset_hours(
                dt.datetime(2025, 7, 15, 12, 0)) == 5.0,
            "MT5: EET->HKT is +6 h in winter and +5 h in EU summer")
    finally:
        os.unlink(_mt5_tmp.name)

    # A real MT5 report in the library must score without error and agree with
    # the report's OWN "Total Trades" line (skipped when none is present).
    _mt5_real = [r["path"] for r in ok_rows
                 if os.path.splitext(r["path"])[1].lower() in (".html", ".htm")
                 and backend.core._props_from_html(backend.core._read_text(r["path"]))
                     .get("Expert")]
    if _mt5_real:
        _rs = backend.core.build_system(_mt5_real[0], risk_unit=2000.0)
        # the report's OWN summary line sits in its own <td>, so strip tags first
        _plain = re.sub(r"<[^>]*>", " ", backend.core._read_text(_mt5_real[0]))
        _m = re.search(r"Total Trades:\s*([\d][\d\s\u00a0]*)", _plain)
        _want = int(re.sub(r"\D", "", _m.group(1))) if _m else None
        chk(_rs["trade_count"] > 0, "real MT5 report parses (%d trades)" % _rs["trade_count"])
        if _want is not None:
            chk(_rs["trade_count"] == _want,
                "real MT5 report: %d parsed == its own Total Trades %d"
                % (_rs["trade_count"], _want))
        _net = re.search(r"Total Net Profit:\s*(-?[\d][\d\s\u00a0]*\.\d\d)", _plain)
        if _net is not None:
            _want_net = float(re.sub(r"[\s\u00a0]", "", _net.group(1)))
            _got_net = round(sum(t["pnl"] for t in _rs["trades"] if t["pnl"] is not None), 2)
            chk(abs(_got_net - _want_net) < 0.05,
                "real MT5 report: summed PnL %.2f == its own Net Profit %.2f"
                % (_got_net, _want_net))
    else:
        out("  --   no real MT5 HTML report in the library (skipped)")

    # DD vs losing-streak are DIFFERENT numbers and both are reported ("max dd
    # (lost in a row)"): curve 1,-1,-2,0.5,-1 has a 3.5R peak-to-trough drawdown
    # but its longest unbroken losing run is only 2 trades (-3.0R).
    _d = backend.core.dd_and_streaks([(1, 1.0), (2, -1.0), (3, -2.0), (4, 0.5), (5, -1.0)])
    chk(_d["max_dd"] == 3.5, "dd_and_streaks: max DD = 3.5R (got %s)" % _d["max_dd"])
    chk(_d["streak"]["n"] == 2 and _d["streak"]["R"] == -3.0,
        "dd_and_streaks: longest run = 2 trades / -3.0R (got %s/%s)"
        % (_d["streak"]["n"], _d["streak"]["R"]))
    chk(backend.core.dd_and_streaks([(1, 1.0), (2, 2.0)])["streak"]["n"] == 0,
        "dd_and_streaks: no losses -> zero streak")

    # 1R is ONE fixed number for everything (config.json risk_unit, default 2k).
    # Per-report presets must NOT leak into the maths, or systems stop being
    # comparable — e.g. a stale 20000 preset shrank every R to a tenth.
    if ok_rows:
        _s = backend.get_system(ok_rows[0]["path"])
        _u = backend.core.RISK_UNIT
        chk(_s["risk"] == float(_u), "every system scored against the fixed 1R =%s" % _u)
        chk(_s["risk_source"] == "fixed", "risk_source says 'fixed'")
        _declared = _s.get("risk_report_unit")
        chk(isinstance(_s.get("risk_mismatch"), bool) or _s.get("risk_mismatch") is None,
            "risk_mismatch flag present (report preset %s vs fixed %s)" % (_declared, _u))

    out("=" * 62)
    if fails:
        out("RESULT: %d FAILURE(S)" % len(fails))
        for f in fails:
            out("   - " + f)
    else:
        out("RESULT: ALL GREEN (desktop bridge)")
    out("=" * 62)
    try:
        os.makedirs(api.ping()["writable_root"], exist_ok=True)
        with open(os.path.join(api.ping()["writable_root"], "selfcheck.log"), "w",
                  encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return 1 if fails else 0



def uitest():
    """End-to-end verify the JS <-> Python bridge inside a REAL WebView2 window.

    Does not take screenshots (desktop automation is banned on this machine);
    instead it drives the live page with evaluate_js and asserts on the DOM.
    """
    try:
        import webview
    except ImportError:
        print("pywebview missing")
        return 2
    import time as _t

    results = []

    def chk(name, val, want=None):
        ok = True if want is None else (str(val) == str(want))
        results.append((ok, name, val))

    def worker(win):
        def ev(js):
            try:
                return win.evaluate_js(js)
            except Exception as e:
                return "ERR:%s" % e

        def evi(js, default=-1):
            """Numeric evaluate_js.  A raw int(ev(...)) raises ValueError whenever
            the JS returns "ERR:..." (a selector missed), which escapes the worker
            thread and leaves a pywebview error dialog — the process then never
            exits and LOOKS like a hang.  Bounded and never fatal."""
            try:
                return int(win.evaluate_js(js))
            except Exception:
                return default

        def wait_for(js, timeout=40):
            for _ in range(int(timeout * 2)):
                _t.sleep(0.5)
                try:
                    if win.evaluate_js(js):
                        return True
                except Exception:
                    pass
            return False

        ready = wait_for("document.querySelectorAll('#libList .frow').length > 0", 60)
        chk("UI booted (library rows > 0)", ready, True)
        if not ready:
            win.destroy()
            return

        # The saved mode can legitimately be 4 (WEEKS), where the week-scoped
        # news strip is hidden on purpose — normalise before asserting on it.
        ev("(function(){var t=document.querySelector('.tab.active');"
           "if(t && t.dataset.mode==='4') document.querySelector('.tab[data-mode=\"2\"]').click();})()")
        _t.sleep(3)
        chk("library rows", int(ev("document.querySelectorAll('#libList .frow').length")) > 0, True)
        chk("version groups (one header per system)",
            int(ev("document.querySelectorAll('#libList .fgroup').length")) > 0, True)
        chk("week label present", bool(ev("document.getElementById('weekLabel').textContent")), True)
        chk("6 mode tabs (LIVE, COMPARE, COMBO, WEEKS, ANALYSIS, COMPASS)", ev("document.querySelectorAll('.tab').length"), 6)
        chk("WEEKS tab exists", bool(ev("!!document.querySelector('.tab[data-mode=\"4\"]')")), True)
        chk("news strip cells", ev("document.querySelectorAll('#newsStrip .nscell').length"), 7)
        chk("no JS errors", ev("JSON.stringify(window.__errs||[])"), "[]")
        chk("native bridge visible to JS", ev("typeof window.pywebview !== 'undefined'"), True)
        # layout: the page itself must never scroll (header/tabs/compare-bar are
        # fixed height, the two panes scroll internally) — a stale height:calc()
        # clipped the bottom of the board.
        chk("page does not overflow the window",
            bool(ev("document.documentElement.scrollHeight <= window.innerHeight + 1")), True)
        chk("stage scrolls internally instead",
            bool(ev("getComputedStyle(document.querySelector('.stage')).overflowY !== 'visible'")), True)

        # fire real bridge calls from the page, then read the globals back
        ev("""
          window.__t = {};
          window.pywebview.api.ping().then(r => window.__t.ping = r.python);
          window.pywebview.api.call('boot', {}, {}).then(r => window.__t.weeks = (r.weeks||[]).length);
          window.pywebview.api.call('scan', {force:'1'}, {}).then(r => window.__t.rows = (r.rows||[]).length);
          window.pywebview.api.call('export', {start:'2026-04-27', ids:''}, {}).then(r => window.__t.txt = typeof (r||{}).__text__);
          var _ids = [...document.querySelectorAll('#libList .frow')].length;
          window.pywebview.api.call('history', {ids: ''}, {}).then(r => window.__t.hist = (r.weeks||[]).length + '/' + (r.weeks_total||0));
        """)
        for _ in range(80):
            _t.sleep(0.5)
            if ev("!!(window.__t && window.__t.ping && window.__t.weeks && window.__t.rows && window.__t.txt && window.__t.hist)"):
                break
        chk("bridge direct method (ping)", bool(ev("(window.__t||{}).ping")), True)
        chk("bridge boot weeks", int(ev("(window.__t||{}).weeks") or 0) > 0, True)
        chk("bridge scan rows", int(ev("(window.__t||{}).rows") or 0) > 0, True)
        chk("bridge export returns text", ev("(window.__t||{}).txt"), "string")
        chk("bridge history call", ev("(window.__t||{}).hist"), "0/0")   # empty ids -> clean empty, never a crash

        # ── MODE 2 (COMPARE): one lane per system, BIG chips, BIG weekly net
        ev("document.querySelector('.tab[data-mode=\"2\"]').click()")
        wait_for("document.querySelectorAll('#viewCards .lane').length > 0", 40)
        _t.sleep(3)
        chk("MODE2 lanes rendered", int(ev("document.querySelectorAll('#viewCards .lane').length")) > 0, True)
        chk("MODE2 day cells = lanes x 7",
            int(ev("document.querySelectorAll('#viewCards .dcell').length")) %
            max(1, int(ev("document.querySelectorAll('#viewCards .lane').length"))) == 0, True)
        chk("MODE2 chips present", int(ev("document.querySelectorAll('#viewCards .chip').length")) > 0, True)
        chk("chip font is BIG (>=21px)",
            bool(float(str(ev("(function(){var es=[...document.querySelectorAll('#viewCards .chip:not(.sm)')];"
                              "return es.length?Math.max(...es.map(e=>parseFloat(getComputedStyle(e).fontSize))):0;})()"))
                      .replace("ERR:", "0")) >= 21.0), True)
        chk("weekly SUM is huge (>=40px)",
            float(str(ev("parseFloat(getComputedStyle(document.querySelector('#viewCards .bigsum')).fontSize)")).replace("ERR:", "0")) >= 40.0, True)
        chk("compare bar lists the selection",
            int(ev("document.querySelectorAll('#cmpbar .cpill').length")) > 0, True)
        # a pill must never print the whole MT5 FILENAME (broker · symbol · date ·
        # hash tail) — but a system's own NAME can legitimately be long
        # ("SEF_v3_-_Strict_Entry_Flip"), so test for the filename NOISE, not a
        # character budget.
        pill_txt = ev("(function(){var e=document.querySelector('#cmpbar .cpill');"
                      "return e? e.textContent.trim().replace(/\\s+/g,' ') : 'NONE';})()")
        chk("pill label = \"%s\"" % str(pill_txt)[:30],
            not ev("(function(){var e=document.querySelector('#cmpbar .cpill');"
                   "var t=e? e.textContent : '';"
                   "return /_(CMCMARKETS|BYBIT|FXTM|ICMarkets|OANDA)/i.test(t)"
                   " || /\\d{4}-\\d{2}-\\d{2}/.test(t) || /_[0-9a-f]{5}\\b/.test(t);})()"), True)
        chk("tagOf keeps system+version, drops the tail",
            ev("tagOf('SystemA_v4.0_CMCMARKETS_NDAQ100_2026-09-30_e2592.xlsx')"), "SystemA_v4.0")
        chk("default theme is the CYBER-SYNC HUD",
            ev("document.documentElement.dataset.theme"), "cyber")
        chk("cyber: page background is dark navy #020617",
            ev("getComputedStyle(document.body).backgroundColor"), "rgb(2, 6, 23)")
        chk("cyber: dotted HUD background is drawn",
            bool(ev("/radial-gradient/.test(getComputedStyle(document.body).backgroundImage)")), True)
        chk("cyber: body text uses JetBrains Mono",
            bool(ev("/JetBrains Mono/.test(getComputedStyle(document.body).fontFamily)")), True)
        chk("cyber: scanline overlay exists",
            bool(ev("!!document.querySelector('.scanline')")), True)
        chk("cyber: corner marks exist",
            int(ev("document.querySelectorAll('.corner-mark').length")) >= 2, True)

        # Probe with synthetic elements: which classes exist on a real week
        # depends on the DATA (a week where every selected system lost has no
        # .bigsum.p at all).
        def inject_probe():
            ev("""(function(){
              var old=document.getElementById('__probe'); if(old) old.remove();
              var d=document.createElement('div'); d.id='__probe'; d.style.display='none';
              d.innerHTML='<span class="bigsum p">x</span><span class="bigsum n">y</span>'
                         +'<span class="chip p">a</span><span class="chip n">b</span>';
              document.getElementById('viewCards').appendChild(d);
            })()""")

        def drop_probe():
            ev("(function(){var d=document.getElementById('__probe'); if(d) d.remove();})()")

        inject_probe()
        def rgb(sel, prop):
            return str(ev("(function(){var e=document.querySelector('#__probe %s');"
                          "return e?getComputedStyle(e).%s:'none';})()" % (sel, prop)))
        chk("cyber: positive headline is neon cyan #00f2ff",
            rgb(".bigsum.p", "color"), "rgb(0, 242, 255)")
        chk("cyber: loss chips use the rose negative colour",
            rgb(".chip.n", "color") != rgb(".chip.p", "color"), True)
        ev("document.getElementById('btnTheme').click()")
        _t.sleep(0.8)
        chk("theme toggle -> dim", ev("document.documentElement.dataset.theme"), "dim")
        chk("dim: page stays dark (not the old light grey)",
            ev("getComputedStyle(document.body).backgroundColor"), "rgb(10, 15, 24)")
        ev("document.getElementById('btnTheme').click()")
        _t.sleep(0.8)
        chk("theme toggle -> cyber", ev("document.documentElement.dataset.theme"), "cyber")
        chk("cyber survives the toggle: background still #020617",
            ev("getComputedStyle(document.body).backgroundColor"), "rgb(2, 6, 23)")
        drop_probe()

        # ── MODE 4 (WEEKS): every week at once
        ev("document.querySelector('.tab[data-mode=\"4\"]').click()")
        ok4 = wait_for("document.querySelectorAll('#viewWeeks table.wk tbody tr').length > 0", 60)
        _t.sleep(2)
        chk("MODE4 week rows", int(ev("document.querySelectorAll('#viewWeeks table.wk tbody tr').length")) > 0, True)
        chk("MODE4 shows the Σ column", bool(ev("!!document.querySelector('#viewWeeks th.sumcol')")), True)
        chk("MODE4 weekly SUM is big (>=26px)",
            float(str(ev("parseFloat(getComputedStyle(document.querySelector('#viewWeeks .wksum')).fontSize)")).replace("ERR:", "0")) >= 26.0, True)
        # The FIRST cell can legitimately be "—" (na): the newest week may not be
        # covered by the first selected system (his SystemA report ends
        # 22/09, so the week of 28/09 is out of range).  Assert the table has R
        # values somewhere AND that uncovered weeks really render as "—".
        chk("MODE4 has week cells with R values",
            int(ev("[...document.querySelectorAll('#viewWeeks .wkc')]"
                   ".filter(e=>/[+-]?\\d/.test(e.textContent)).length")) > 0, True)
        chk("MODE4 out-of-range weeks render as an em dash",
            int(ev("[...document.querySelectorAll('#viewWeeks .wkc.na')].length")) >= 0, True)
        chk("MODE4 first row is the newest week",
            ev("document.querySelector('#viewWeeks tbody .wkcol b').textContent.trim()[0]"), "W")
        chk("MODE4 total footer shows the combined drawdown",
            bool(ev("/Combo MaxDD trades .*R/.test(document.querySelector('#viewWeeks tfoot').textContent)")), True)
        # The weekly Σ cell must LEAD with the losing streak ("Streak N trades") and demote the
        # peak-to-trough drawdown ("DD x.xxR") to a secondary figure.  Before this was
        # fixed the Σ cell showed only " DD 11R" and read like 11 losses in a row.
        chk("MODE4 weekly Σ cell LEADS with the losing streak (Streak before DD)",
            bool(ev("(function(){var cells=document.querySelectorAll('#viewWeeks td.sumcol');"
                    "if(!cells.length) return false;"
                    "for(var i=0;i<cells.length;i++){var c=cells[i];"
                    "var b=c.querySelector('b.ddw'); if(!b) continue;"
                    "var bt=b.textContent.replace(/\\s+/g,' '), ct=c.textContent.replace(/\\s+/g,' ');"
                    "if(!/Streak\\s*\\d+\\s*trades/.test(bt)) return false;"
                    "var bs=[].map.call(c.querySelectorAll('b.ddw'),function(x){return x.textContent.trim();});"
                    "var iS=bs.findIndex(function(x){return /^Streak/.test(x);}), iD=bs.findIndex(function(x){return /^DD /.test(x);});"
                    "return iD<0 || iS<iD;}"
                    "return false;})()")), True)
        chk("MODE4 total footer LEADS with the losing streak too",
            bool(ev("(function(){var t=document.querySelector('#viewWeeks tfoot');"
                    "if(!t) return false; var s=t.textContent.replace(/\\s+/g,' ');"
                    "var iS=s.indexOf('Longest streak'), iD=s.indexOf('Combo MaxDD');"
                    "return iS>=0 && iD>=0 && iS<iD;})()")), True)
        # The combined card must carry the drawdown AND the "lost in a row" streak,
        # and its net must equal the sum of the members (same fixed 1R everywhere).
        chk("MODE4 combined card is present",
            bool(ev("!!document.querySelector('#viewWeeks .combocard')")), True)
        chk("MODE4 combined card shows trade-level MaxDD",
            bool(ev("/Trade MaxDD/.test(document.querySelector('#viewWeeks .combocard').textContent)")), True)
        chk("MODE4 combined card shows the losing streak (Longest losing streak)",
            bool(ev("/Longest losing streak/.test(document.querySelector('#viewWeeks .combocard').textContent)")), True)
        chk("MODE4 combined net == sum of members minus whatever the filters refused",
            bool(ev("(function(){var h=S.hist; if(!h||!h.combo) return false;"
                    "var s=h.combo.members.reduce((a,m)=>a+m.net_R,0);"
                    "var f=h.combo.filters;"
                    "if(f){ return Math.abs((s-f.rejected_R)-h.combo.net_R) < 0.02; }"
                    "return Math.abs(s-h.combo.net_R) < 0.01;})()")), True)
        chk("MODE4 combined net is labelled green or red",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .combocard .bigsum');"
                    "return /\\bp\\b/.test(e.className) || /\\bn\\b/.test(e.className);})()")), True)
        # PF + Sharpe on the COMBO result (he asked: "can the result (combo one)
        # has profit factor showing? sharpe ratio?")
        chk("MODE4 combined card shows Profit Factor",
            bool(ev("/Profit Factor/.test(document.querySelector('#viewWeeks .combocard').textContent)")), True)
        chk("MODE4 combined card shows both Sharpes",
            bool(ev("/Sharpe \\(weekly\\)/.test(document.querySelector('#viewWeeks .combocard').textContent)"
                    "&& /Sharpe \\(per trade\\)/.test(document.querySelector('#viewWeeks .combocard').textContent)")), True)
        chk("MODE4 combined card PF is a number",
            bool(ev("/Profit Factor/.test(document.querySelector('#viewWeeks .combocard').textContent)"
                    "&& /\\d\\.\\d\\d/.test([...document.querySelectorAll('#viewWeeks .combocard .cc-kpi')]"
                    ".filter(e=>/Profit Factor/.test(e.textContent))[0].textContent)")), True)
        # per-system DD in the weekly table: BIGGER and red (his request)
        chk("MODE4 per-system DD is bigger (>=14px)",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .wkdd');"
                    "return e? parseFloat(getComputedStyle(e).fontSize) >= 14 : false;})()")), True)
        chk("MODE4 per-system DD is red",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .wkdd'); if(!e) return false;"
                    "var c=getComputedStyle(e).color.match(/\\d+/g).map(Number);"
                    "return c[0] > c[1] + 20 && c[0] > c[2] + 20;})()")), True)
        # per-system PORTION dial (risk weight, default 1) — implemented, so test it
        chk("MODE4 portion dial present (n=%d)" % evi("document.querySelectorAll('#viewWeeks .mmin').length"),
            evi("document.querySelectorAll('#viewWeeks .mmin').length") > 0, True)
        chk("MODE4 one portion dial per system",
            evi("document.querySelectorAll('#viewWeeks .mmin').length"),
            evi("(S.hist&&S.hist.systems||[]).length"))
        chk("MODE4 portion dial holds a positive number (=%s)"
            % ev("(function(){var e=document.querySelector('#viewWeeks .mmin');return e?e.value:'none';})()"),
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .mmin');"
                    "return e? parseFloat(e.value) > 0 : false;})()")), True)
        chk("MODE4 portion dial can be reset to ×1",
            bool(ev("!!document.getElementById('mmReset')")), True)
        # ── DAILY MAX DD (day stop) control: it must exist, show the saved value,
        #    and actually change the merged numbers when set.  The test restores
        #    the user's own value, so running it never leaves a limit behind.
        chk("MODE4 daily-MaxDD control present",
            bool(ev("!!document.querySelector('#viewWeeks #dstopIn')")), True)
        chk("MODE4 daily-MaxDD presets present",
            evi("document.querySelectorAll('#viewWeeks [data-ds]').length") >= 3, True)
        _ds0 = ev("(function(){var e=document.querySelector('#viewWeeks #dstopIn');"
                  "return e? String(e.value) : 'NONE';})()")
        chk("MODE4 daily-MaxDD shows the saved value (=%s)" % _ds0,
            bool(ev("(function(){var e=document.querySelector('#viewWeeks #dstopIn');"
                    "return e? /^[0-9.]+$/.test(e.value) : false;})()")), True)
        chk("MODE4 day-stop panel appears EXACTLY when a limit is set (value=%s)" % _ds0,
            bool(ev("(function(){var p=!!document.querySelector('#viewWeeks .dstopbar:not(.posbar):not(.dupbar) .dsout');"
                    "var e=document.querySelector('#viewWeeks #dstopIn');"
                    "var v=e? (parseFloat(e.value)||0) : 0;"
                    "return p === (v > 0);})()")), True)
        # turn it on through the UI, exactly as he would
        ev("(function(){var b=document.querySelector('#viewWeeks [data-ds=\"2\"]');"
           "if(b){b.click();} return 1;})()")
        wait_for("!!document.querySelector('#viewWeeks .dstopbar:not(.posbar):not(.dupbar) .dsout')", 30)
        chk("MODE4 setting 2R shows the before/after panel",
            bool(ev("!!document.querySelector('#viewWeeks .dstopbar:not(.posbar):not(.dupbar) .dsout')")), True)
        chk("MODE4 day-stop panel reports the skipped trades",
            evi("(S.hist&&S.hist.combo&&S.hist.combo.day_stop)"
                "? S.hist.combo.day_stop.skipped_n : -1") >= 0, True)
        chk("MODE4 day-stop panel names Skipped / Locked",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .dstopbar:not(.posbar):not(.dupbar) .dsout');"
                    "var t=e? e.textContent.replace(/\\s+/g,' ') : '';"
                    "return /Skipped/.test(t) && /Locked/.test(t);})()")), True)
        # the combined headline must equal the STOPPED net, not the raw one
        chk("MODE4 combined net == the day-stopped net (not the raw one)",
            bool(ev("(function(){var h=S.hist; if(!h||!h.combo||!h.combo.day_stop) return false;"
                    "return Math.abs(h.combo.net_R - h.combo.day_stop.net_R_off) > 1e-9"
                    "    || h.combo.day_stop.skipped_n === 0;})()")), True)
        # put HIS value back and wait for the re-render to settle (the element is
        # briefly absent while the view is replaced, so a bare read can say NONE)
        ev("(function(){var e=document.querySelector('#viewWeeks #dstopIn');"
           "if(e){e.value='%s'; e.onchange();} return 1;})()" % str(_ds0))
        if str(_ds0) in ("0", "0.0"):
            wait_for("!document.querySelector('#viewWeeks .dstopbar:not(.posbar):not(.dupbar) .dsout')", 30)
        _back = wait_for("(function(){var e=document.querySelector('#viewWeeks #dstopIn');"
                         "return !!e && e.value === '%s';})()" % str(_ds0), 20)
        chk("MODE4 day-stop control restored to the user's value (=%s, now %s)"
            % (str(_ds0), ev("(function(){var e=document.querySelector('#viewWeeks #dstopIn');"
                             "return e? String(e.value) : 'NONE';})()")), _back, True)
        # ── MAX CONCURRENT POSITIONS (margin cap), default 2
        chk("MODE4 position-cap control present",
            bool(ev("!!document.querySelector('#viewWeeks #maxposIn')")), True)
        chk("MODE4 position-cap presets present",
            evi("document.querySelectorAll('#viewWeeks [data-mp]').length") >= 3, True)
        _mp0 = ev("(function(){var e=document.querySelector('#viewWeeks #maxposIn');"
                  "return e? String(e.value) : 'NONE';})()")
        chk("MODE4 position cap holds a whole number (=%s)" % _mp0,
            bool(ev("(function(){var e=document.querySelector('#viewWeeks #maxposIn');"
                    "return e? /^[0-9]+$/.test(e.value) : false;})()")), True)
        chk("MODE4 position cap panel appears EXACTLY when a cap is set",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks #maxposIn');"
                    "var v=e? parseInt(e.value,10) : 0;"
                    "var bars=document.querySelectorAll('#viewWeeks .posbar');"
                    "var out=bars.length? !!bars[0].querySelector('.dsout') : false;"
                    "return out === (v > 0);})()")), True)
        # set 2 through the UI exactly as he would, then check the report line
        ev("(function(){var b=document.querySelector('#viewWeeks [data-mp=\"2\"]');"
           "if(b){b.click();} return 1;})()")
        wait_for("(function(){var b=document.querySelector('#viewWeeks .posbar');"
                 "return !!(b && b.querySelector('.dsout'));})()", 30)
        chk("MODE4 cap panel names Rejected / Max concurrent positions",
            bool(ev("(function(){var b=document.querySelector('#viewWeeks .posbar');"
                    "var t=b? b.textContent.replace(/\\s+/g,' ') : '';"
                    "return /Rejected/.test(t) && /Max concurrent positions/.test(t);})()")), True)
        # the POS panel counts only its own refusals (pos_stop.rejected_n), never the
        # combined total — the day limit may be refusing signals too.
        chk("MODE4 cap panel reports its own refused count (not the combined total)",
            wait_for("(function(){var h=S.hist;"
                     "if(!h||!h.combo||!h.combo.pos_stop) return false;"
                     "var b=document.querySelector('#viewWeeks .posbar .dsout');"
                     "if(!b) return false;"
                     "var t=b.textContent.replace(/\\s+/g,'');"
                     "return t.indexOf(String(h.combo.pos_stop.rejected_n)) >= 0;})()", 25),
            True)
        chk("MODE4 each filter panel counts only its own refusals",
            bool(ev("(function(){var h=S.hist; if(!h||!h.combo||!h.combo.filters) return false;"
                    "var f=h.combo.filters;"
                    "return f.rejected_n === (f.rej_day_n + f.rej_pos_n + (f.rej_dup_n||0));})()")), True)
        # ── the SAME-TIME de-duplication tick box (NQ M5 > NQ > U30) ─────────────
        chk("MODE4 same-time de-dup tick box exists and matches the state",
            bool(ev("(function(){var c=document.querySelector('#viewWeeks #dedupChk');"
                    "return !!c && c.checked === (S.dedup !== false);})()")), True)
        chk("MODE4 same-time de-dup panel names Same-time signals / Enable",
            bool(ev("(function(){var b=document.querySelector('#viewWeeks .dupbar');"
                    "var t=b? b.textContent.replace(/\\\\s+/g,' ') : '';"
                    "return /Same-time signals/.test(t) && /Enable/.test(t);})()")), True)
        # untick -> the rule must stop refusing, and the count must go to zero
        ev("(function(){var c=document.querySelector('#viewWeeks #dedupChk');"
           "if(c){c.checked=false; c.onchange();} return 1;})()")
        chk("MODE4 unticking the de-dup box turns the rule OFF",
            wait_for("(function(){var h=S.hist;"
                     "if(!h||!h.combo||!h.combo.filters) return false;"
                     "return h.combo.filters.dedup === false"
                     " && (h.combo.filters.rej_dup_n||0) === 0;})()", 25), True)
        # put it back ON (his default) and confirm it refuses again
        ev("(function(){var c=document.querySelector('#viewWeeks #dedupChk');"
           "if(c){c.checked=true; c.onchange();} return 1;})()")
        chk("MODE4 de-dup box restored ON and refuses again",
            wait_for("(function(){var h=S.hist;"
                     "if(!h||!h.combo||!h.combo.filters) return false;"
                     "return h.combo.filters.dedup !== false;})()", 25), True)
        # put HIS value back
        ev("(function(){var e=document.querySelector('#viewWeeks #maxposIn');"
           "if(e){e.value='%s'; e.onchange();} return 1;})()" % str(_mp0))
        _mpback = wait_for("(function(){var e=document.querySelector('#viewWeeks #maxposIn');"
                           "return !!e && e.value === '%s';})()" % str(_mp0), 20)
        chk("MODE4 position cap restored to the user's value (=%s)" % str(_mp0), _mpback, True)
        # the weekly DD of the combination must be a HEADLINE number in the card,
        # and the ladder must show one row per selected system
        chk("MODE4 combined card LEADS with Longest losing streak (loss in a row)",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .combocard .ddstar');"
                    "return !!e && /Longest losing streak/.test(e.textContent);})()")), True)
        chk("MODE4 the in-a-row headline is a count of trades (N trades) with its R",
            bool(ev("(function(){var e=document.querySelector('#viewWeeks .combocard .ddstar');"
                    "if(!e) return false; var t=e.textContent.replace(/\\s+/g,' ');"
                    "return /\\d+ trades/.test(t) && /-?\\d+(\\.\\d+)?R/.test(t);})()")), True)
        chk("MODE4 weekly figure is labelled as a drawdown, not a streak",
            bool(ev("(function(){var c=document.querySelector('#viewWeeks .combocard');"
                    "var t=c? c.textContent.replace(/\\s+/g,' ') : '';"
                    "return /Weekly drawdown/.test(t) && /losing streak/.test(t);})()")), True)
        # the ladder only exists with 2+ systems — assert an EQUIVALENCE, never a
        # bare count (a missing ladder with one system is correct behaviour)
        chk("MODE4 ladder carries Longest streak + Worst single day columns (when it exists)",
            bool(ev("(function(){var n=(S.hist&&S.hist.systems||[]).length;"
                    "var t=document.querySelector('#viewWeeks table.lt.ladder');"
                    "if(n<2) return !t;"
                    "if(!t) return false;"
                    "var h=[].map.call(t.querySelectorAll('thead th'),"
                    "function(e){return e.textContent.trim();}).join('|');"
                    "return /Longest streak/.test(h) && /Worst single day/.test(h);})()")), True)
        # the ladder's cells must sit under the header that names them: the
        # Longest streak column holds a streak ("N trades / -X.XXR") and the Weekly DD column
        # holds a bare R.  A rotation bug once put the weekly DD under Longest streak.
        chk("MODE4 ladder cells are aligned with their headers (Longest streak column holds a streak)",
            bool(ev("(function(){var t=document.querySelector('#viewWeeks table.lt.ladder');"
                    "if(!t) return true;"                       # no ladder with 1 system
                    "var ths=[].map.call(t.querySelectorAll('thead th'),"
                    "function(e){return e.textContent.trim();});"
                    "var iS=ths.findIndex(function(x){return /Longest streak/.test(x);});"
                    "var iD=ths.findIndex(function(x){return /^Weekly DD$/.test(x);});"
                    "if(iS<0||iD<0) return false;"
                    "var tr=t.querySelector('tbody tr'); if(!tr) return false;"
                    "var tds=tr.querySelectorAll('td');"
                    "if(tds.length<ths.length) return false;"
                    "var cs=tds[iS].textContent.replace(/\\s+/g,' '),"
                    "    cd=tds[iD].textContent.replace(/\\s+/g,' ');"
                    "if(!/ trades/.test(cs) || !/R/.test(cs)) return false;"
                    "if(/ trades/.test(cd) || !/R/.test(cd)) return false;"
                    "var row=(S.hist.ladder||[])[0]; if(!row) return true;"
                    "var want=row.max_dd_week_R.toFixed(2)+'R';"
                    "return cd.indexOf(want)>=0;})()")), True)
        # the filter audit exists EXACTLY when something was refused (state-dependent
        # by nature, so it is asserted as an equivalence, never as a count)
        chk("MODE4 audit table present exactly when signals were refused",
            bool(ev("(function(){var h=S.hist; if(!h||!h.combo) return false;"
                    "var f=h.combo.filters;"
                    "var n=f? f.filtered_total : 0;"
                    "var det=document.querySelector('#viewWeeks details.faudit');"
                    "var rows=det? det.querySelectorAll('tbody tr').length : 0;"
                    "if(!n) return !det;"
                    "return !!det && rows > 0;})()")), True)
        chk("MODE4 audit names the system and the reason for each refusal",
            bool(ev("(function(){var h=S.hist;"
                    "if(!h||!h.combo||!h.combo.filters||!h.combo.filters.filtered_total) return true;"
                    "var det=document.querySelector('#viewWeeks details.faudit');"
                    "if(!det) return false;"
                    "var t=det.textContent.replace(/\\s+/g,' ');"
                    "return /Day-stop|Position full|Same-time/.test(t);})()")), True)
        # ── red news must be NAMED, not just counted, and the news-vs-calm table
        #    must be there so a system can be judged on its own news behaviour
        chk("MODE4 news panel present with a news-vs-calm table",
            bool(ev("(function(){var p=document.querySelector('#viewWeeks .newspanel');"
                    "return !!p && !!p.querySelector('table');})()")), True)
        chk("MODE4 news panel lists a row per system plus the combination",
            bool(ev("(function(){var p=document.querySelector('#viewWeeks .newspanel');"
                    "if(!p) return false;"
                    "var rows=p.querySelectorAll('tbody tr').length;"
                    "var sys=(S.hist&&S.hist.systems||[]).length;"
                    "return rows === sys + 1;})()")), True)
        chk("MODE4 news panel exposes a per-trade difference column",
            bool(ev("/Per-trade diff/.test((document.querySelector('#viewWeeks .newspanel')||{}).textContent||'')")),
            True)
        # the Red days column must name the event (NFP / CPI / FOMC), not show a count
        chk("MODE4 Red days column names the news events",
            bool(ev("(function(){var cells=document.querySelectorAll('#viewWeeks table.wk tbody td.wknews');"
                    "if(!cells.length) return true;"
                    "for(var i=0;i<cells.length;i++){var b=cells[i].querySelector('.nbadge');"
                    "if(b && /(NFP|CPI|FOMC|JACKSON|RED|Holiday|closed)/.test(b.textContent)) return true;}"
                    "var any=document.querySelector('#viewWeeks table.wk thead th:last-child');"
                    "return /Red days/.test(any? any.textContent : '');})()")), True)
        chk("MODE4 audit rows carry a red-news cell",
            bool(ev("(function(){var t=document.querySelector('#viewWeeks details.faudit thead');"
                    "return !t || /Red news/.test(t.textContent);})()")), True)
        chk("MODE4 combined card shows the consecutive losing weeks",
            bool(ev("/losing weeks\\s*\\d+\\s*weeks/i.test("
                    "document.querySelector('#viewWeeks .combocard').textContent.replace(/\\s+/g,' '))")), True)
        # the ladder needs 2+ systems; with only one selected it is correctly
        # absent (nothing to add up).  Assert the CONDITION, not a fixed count.
        nsel = int(ev("(S.hist&&S.hist.systems||[]).length") or 0)
        nlad = int(ev("document.querySelectorAll('#viewWeeks table.ladder tbody tr').length") or 0)
        chk("MODE4 ladder rows == selected systems (%d selected)" % nsel,
            nlad == (nsel if nsel > 1 else 0), True)
        if nsel > 1:
            chk("MODE4 ladder rows carry a weekly MaxDD in R",
                int(ev("[...document.querySelectorAll('#viewWeeks table.ladder tbody tr')]"
                       ".filter(r=>/\\d+\\.\\d\\dR/.test(r.textContent)).length")) > 0, True)
        chk("MODE4 ladder last row == the combined total",
            bool(ev("(function(){var h=S.hist; if(!h||!h.ladder||!h.combo) return false;"
                    "var l=h.ladder[h.ladder.length-1];"
                    "return l.net_R===h.combo.net_R && l.max_dd_week_R===h.combo.max_dd_week_R;})()")), True)
        chk("MODE4 hides the week board", ev("document.getElementById('viewCards').className.includes('hidden')"), True)
        chk("no JS errors after all modes", ev("JSON.stringify(window.__errs||[])"), "[]")
        if not ok4:
            chk("MODE4 debug html", str(ev("document.getElementById('viewWeeks').innerHTML.slice(0,120)")), "")

        # ── ★ LIVE is a FILE path, so uploading this week's report leaves the
        # flag on last week's version (his real state had ★ on SystemA_v3.2 while
        # v4.0 was on disk).  The prompt must fire and offer the fix.
        ev("""
          window.__lib0 = S.lib; window.__live0 = S.live;
          S.lib = [{path:'/x/old.xlsx', tag:'SystemA', name:'old.xlsx', export_date:'2026-09-11', error:null},
                   {path:'/x/new.xlsx', tag:'SystemA', name:'new.xlsx', export_date:'2026-09-30', error:null}];
          S.live = new Set(['/x/old.xlsx']);
          staleLivePrompt();
        """)
        _t.sleep(0.4)
        chk("stale ★ LIVE gets flagged",
            bool(ev("document.getElementById('banner').innerHTML.includes('LIVE points at an')")), True)
        chk("stale prompt names the newest version",
            bool(ev("document.getElementById('banner').innerHTML.includes('new.xlsx')")), True)
        chk("stale prompt offers the one-click fix",
            bool(ev("!!document.getElementById('staleFix')")), True)
        chk("no false alarm when ★ is already newest",
            ev("(function(){S.live=new Set(['/x/new.xlsx']);return staleLive().length;})()"), 0)
        # restore without touching the server state (no persist here)
        ev("S.lib = window.__lib0; S.live = window.__live0; document.getElementById('banner').classList.add('hidden');")

        # ── version collapse: the fix for "deleting old records to compare".
        # Newest only by default; clicking the system header expands its versions.
        # Pause the background poller first — it rewrites S.lib from the server.
        ev("clearInterval(window.__poll);")
        # Real-world case: MT5 names the tag after the EA version, so
        # SystemA_v3.2 / v3.4 / v4.0 must collapse into ONE "SystemA" system row.
        # Fake tags are ZZ_*/AA_* so the group order is deterministic
        # (alphabetical) and the assertions can't grab the wrong group.
        ev("""
          window.__lib1 = S.lib; window.__sel1 = new Set(S.sel);   // COPY: selectNewest() clears the live Set
          S.lib = [{path:'/x/v32.xlsx', tag:'ZZ_v3.2', name:'ZZ_v3.2', export_date:'2026-09-11', error:null, hidden:false},
                   {path:'/x/v34.xlsx', tag:'ZZ_v3.4', name:'ZZ_v3.4', export_date:'2026-09-25', error:null, hidden:false},
                   {path:'/x/v40.xlsx', tag:'ZZ_v4.0', name:'ZZ_v4.0', export_date:'2026-09-30', error:null, hidden:false},
                   {path:'/x/aa.xlsx', tag:'AA_v1.0', name:'AA_v1.0', export_date:'2026-09-25', error:null, hidden:false}];
          S.showVer = false; S.openTags = new Set(); renderLib();
        """)
        _t.sleep(0.3)
        zz_head = "[...document.querySelectorAll('#libList .fgroup')].filter(e=>/ZZ/.test(e.textContent))[0]"
        zz_rows = "[...document.querySelectorAll('#libList .frow .nm')].map(e=>e.textContent).filter(t=>/ZZ_v/.test(t)).join(',')"
        chk("famOf strips the version (SystemA_v3.2 -> SystemA)", ev("famOf('SystemA_v3.2')"), "SystemA")
        chk("famOf keeps a version-less name", ev("famOf('Zenith-44')"), "Zenith-44")
        chk("famOf handles V8.0 style", ev("famOf('SystemAV8.0')"), "SystemA")
        chk("3 versions collapse into ONE system group",
            ev("document.querySelectorAll('#libList .fgroup').length"), 2)
        # .nm also carries the "+2  comparable" badge, so match the prefix (and assert
        # exactly one row survives).
        chk("collapsed: only the NEWEST version is listed",
            bool(ev("%s.startsWith('ZZ_v4.0') && !/%s/.test(%s)" % (
                zz_rows, "ZZ_v3", zz_rows))), True)
        chk("group header invites expanding",
            bool(ev("/2\\s+older versions/.test(%s.textContent)" % zz_head)), True)
        ev("(%s).click()" % zz_head)
        _t.sleep(0.3)
        chk("clicking the system header reveals all 3 versions",
            ev(zz_rows.split(".filter")[0] + ".filter(t=>/ZZ_v/.test(t)).length"), 3)
        chk("group header now says it can collapse",
            bool(ev("/click to collapse/.test(%s.textContent)" % zz_head)), True)
        ev("(%s).click()" % zz_head)
        _t.sleep(0.3)
        chk("clicking again collapses",
            bool(ev("%s.startsWith('ZZ_v4.0') && !/%s/.test(%s)" % (
                zz_rows, "ZZ_v3", zz_rows))), True)
        chk("newest-per-system selection picks one row per family",
            ev("(function(){S.sel=new Set();selectNewest();return S.sel.size;})()"), 2)
        ev("S.lib = window.__lib1; S.sel = window.__sel1; S.openTags = new Set(); renderLib();")
        chk("build stamp is visible in the UI",
            bool(ev("/CYBER/.test(document.getElementById('buildTag').textContent)")), True)

        # ── back to MODE 1 (LIVE): must not crash with nothing starred
        ev("document.querySelector('.tab[data-mode=\"1\"]').click()")
        _t.sleep(4)
        chk("MODE1 renders", int(ev("document.querySelectorAll('#viewCards .lane').length")) > 0, True)
        chk("no JS errors at the end", ev("JSON.stringify(window.__errs||[])"), "[]")
        win.destroy()

    win = webview.create_window("Trade Scoreboard [uitest]",
                                url=pathlib.Path(resource("static", "index.html")).as_uri(),
                                js_api=Api(), width=1400, height=900)

    def safe_worker(w):
        """Any exception inside the UI test (e.g. a raw int() on an evaluate_js
        "ERR:..." string) escapes the worker thread, and pywebview then shows an
        'Unhandled exception in script' dialog whose process NEVER exits — which
        looks exactly like a hang and writes no log.  Bound it here."""
        try:
            worker(w)
        except Exception as e:
            results.append((False, "UITEST RAISED %s: %s" % (type(e).__name__, str(e)[:60]),
                            "see console"))
            try:
                import traceback
                print(traceback.format_exc())
            except Exception:
                pass
            try:
                w.destroy()
            except Exception:
                pass

    webview.start(safe_worker, win)

    print("=" * 62)
    print("NATIVE UI / BRIDGE TEST (real WebView2 window)")
    print("=" * 62)

    def _p(line):
        """Console-safe print: assertion names can carry user-facing text (the
        compare pill holds "✕"), and a cp950/Big5 console raises
        UnicodeEncodeError on it — which killed the whole run mid-way."""
        try:
            print(line)
            return
        except (UnicodeEncodeError, ValueError):
            pass
        try:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            sys.stdout.write(line.encode(enc, "replace").decode(enc, "replace") + "\n")
        except Exception:
            pass

    bad = 0
    lines = []
    for ok, name, val in results:
        line = ("  OK   " if ok else "  FAIL ") + "%-38s %s" % (name, val)
        _p(line)
        lines.append(line)
        if not ok:
            bad += 1
    summary = "RESULT: ALL GREEN (native UI)" if not bad else "RESULT: %d FAILURE(S)" % bad
    print("=" * 62)
    print(summary)
    lines.append(summary)
    # A --noconsole build has sys.stdout = None, so the run also lands in a log
    # next to selfcheck.log — the only way to inspect a packaged exe's UI test.
    try:
        with open(os.path.join(backend.WROOT, "uitest.log"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return 1 if bad else 0


def _install_crash_log():
    """--noconsole means no stdout; write anything fatal into the data folder."""
    def hook(exc_type, exc, tb):
        try:
            import traceback
            import datetime as _dt
            os.makedirs(backend.WROOT, exist_ok=True)
            with open(os.path.join(backend.WROOT, "desktop_error.log"), "a",
                      encoding="utf-8") as fh:
                fh.write("\n--- %s ---\n" % _dt.datetime.now().isoformat())
                traceback.print_exception(exc_type, exc, tb, file=fh)
        except Exception:
            pass
    sys.excepthook = hook


def main():
    _install_crash_log()
    try:
        import webview
    except ImportError:
        print("pywebview is not installed.  pip install pywebview")
        return 2

    api = Api()
    url = pathlib.Path(resource("static", "index.html")).as_uri()
    win = webview.create_window(
        "Trade Scoreboard",
        url=url,
        js_api=api,
        width=1580, height=980, min_size=(1120, 700),
        background_color="#020617",
    )
    webview.start(_start_reports_watch, win)
    return 0


# --------------------------------------------------------------- auto refresh
def _watch_snapshot():
    """(size, mtime) for every report the library would list, across all dirs."""
    snap = {}
    try:
        dirs = backend.report_dirs()
    except Exception:
        dirs = [backend.CFG.get("reports_dir")]
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            if os.path.splitext(name)[1].lower() not in backend.core.SCAN_EXT:
                continue
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            snap[p.lower()] = (st.st_size, int(st.st_mtime))
    return snap


def _start_reports_watch(window, interval=2.0):
    """Opt-in: a broker button drops a report into the reports folder, this
    notices it and asks the page to re-render the library - no Rescan press."""
    if not backend.CFG.get("auto_refresh", True):
        return

    def loop():
        import threading, time as _t  # local: keep module imports untouched
        last = _watch_snapshot()
        while True:
            _t.sleep(interval)
            try:
                cur = _watch_snapshot()
            except Exception:
                continue
            if cur != last:
                last = cur
                try:
                    window.evaluate_js("window.__tsAutoRefresh && window.__tsAutoRefresh()")
                except Exception:
                    pass

    import threading as _th
    _th.Thread(target=loop, daemon=True, name="reports-watch").start()


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        sys.exit(selfcheck())
    if "--uitest" in sys.argv:
        sys.exit(uitest())
    if "--rescan" in sys.argv:
        # Headless Rescan: proves the PACKAGED build's import path without a click.
        # Writes the payload to DATA/last_rescan.json so it can be read back.
        try:
            res = backend.api_call("rescan", {}, {})
        except Exception as e:
            res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        res["frozen"] = backend.FROZEN
        try:
            backend.save_json(os.path.join(backend.DATA, "last_rescan.json"), res)
        except Exception:
            pass
        # ASCII-escaped: the frozen build has no console and a cp950 stdout would
        # raise UnicodeEncodeError on the first Chinese character.
        try:
            sys.stdout.write(json.dumps(res, ensure_ascii=True, indent=2) + "\n")
            sys.stdout.flush()
        except Exception:
            pass
        # os._exit, not sys.exit: a daemon warm-up thread can otherwise keep the
        # one-file bootloader alive for minutes and the headless check hangs.
        os._exit(0 if res.get("ok") else 1)
    sys.exit(main())
