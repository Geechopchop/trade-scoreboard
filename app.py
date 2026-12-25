# -*- coding: utf-8 -*-
"""
Trade Scoreboard — local web app (stdlib only: http.server + openpyxl).

    python app.py            -> serves http://127.0.0.1:8777 and opens the browser

Endpoints (all JSON):
  GET  /api/boot                      config, calendar, saved state, cache status
  GET  /api/scan                      every report file in the reports folder
  POST /api/load   {paths:[..]}       parse (and cache) the given files
  POST /api/upload/<filename>         raw bytes of a dropped file -> parsed
  POST /api/state  {..}               persist labels / live flags / settings
  GET  /api/week?start=&bucket=&roll=&ids=a,b,c
  GET  /api/export?start=&bucket=&roll=&ids=&fmt=R|USD
  GET  /api/news
  GET  /  ...                          static UI
"""
from __future__ import annotations

import os
import re
import sys
import json
import time
import base64
import hashlib
import socket
import tempfile
import threading
import subprocess
import shutil
import webbrowser
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402
import lab_analysis  # noqa: E402
import lab_compass  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = bool(getattr(sys, "frozen", False))
# PyInstaller one-file: __file__ lives in the read-only, wiped-on-exit _MEIPASS,
# so bundled RESOURCES come from there while WRITABLE state must go elsewhere.
BUNDLE = getattr(sys, "_MEIPASS", HERE)
STATIC = os.path.join(BUNDLE, "static")


def _writable_root():
    if FROZEN:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "TradeScoreboard")
    return HERE


WROOT = _writable_root()
DATA = os.path.join(WROOT, "data")
STATE_FILE = os.path.join(DATA, "state.json")
CONFIG_FILE = os.path.join(WROOT, "config.json")
RECYCLE_PS = os.path.join(BUNDLE, "recycle.ps1")   # ships next to app.py / in the bundle

os.makedirs(DATA, exist_ok=True)
try:
    os.makedirs(STATIC, exist_ok=True)
except OSError:
    pass

# first frozen run: seed config.json from the bundled default
if FROZEN and not os.path.exists(CONFIG_FILE):
    _seed = os.path.join(BUNDLE, "config.json")
    if os.path.isfile(_seed):
        try:
            import shutil
            shutil.copy2(_seed, CONFIG_FILE)
        except OSError:
            pass

DEFAULT_CONFIG = {
    "port": 8777,
    "reports_dir": core.DEFAULT_REPORTS_DIR,
    "vault": core.DEFAULT_VAULT,
    "news_file": "rednewscalendar.md",
    "bucket": "entry",
    "roll_weekend": True,
    "mode": "2",
    "theme": "cyber",       # cyber HUD default; "dim" = softer dark
    "history_weeks": 52,    # cap on the ALL-WEEKS view
    # Extra folders the library lists (one line per broker shelf).  This MUST be
    # in the defaults: the app rewrites config.json on every UI state save, and
    # without the key here the broker shelves silently vanished from the frozen
    # config — which previously dropped extra shelves from a frozen config.
    "reports_dirs": [],
    # Extra folders Rescan walks for new MT5 tester reports (one path per line
    # in Settings).  Auto-discovery already covers MetaQuotes hashes + known
    # portables; this is the durable hook so a new terminal does not need a
    # code edit.
    "sweep_roots": [],
}
VALID_MODES = ("1", "2", "3", "4", "5", "6")
VALID_THEMES = ("cyber", "dim")


# --------------------------------------------------------------------------
# config + state
# --------------------------------------------------------------------------
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            base = dict(default)
            base.update(d)
            return base
    except Exception:
        pass
    return dict(default)


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# file management — hide (reversible) / delete to the Recycle Bin
# --------------------------------------------------------------------------
def _roots():
    """Folders this app is allowed to manage. Nothing else, ever."""
    out = [os.path.realpath(os.path.join(DATA, "uploads"))]
    rd = CFG.get("reports_dir")
    if rd and os.path.isdir(rd):
        out.append(os.path.realpath(rd))
    return out


def guard_paths(paths):
    """Split requested paths into (safe_to_touch, rejected)."""
    roots, ok, bad = _roots(), [], []
    for p in paths:
        if not isinstance(p, str) or not p.strip():
            continue
        real = os.path.realpath(os.path.abspath(p))
        if not any(real == r or real.startswith(r + os.sep) for r in roots):
            bad.append({"path": p, "why": "outside the managed folders"})
        elif os.path.splitext(real)[1].lower() not in core.SCAN_EXT:
            bad.append({"path": p, "why": "not a report file type"})
        elif not os.path.isfile(real):
            bad.append({"path": p, "why": "already gone"})
        else:
            ok.append(real)
    return ok, bad


def to_recycle_bin(paths):
    """Move files to the Windows Recycle Bin (recoverable). Never a hard delete."""
    if not paths:
        return {"recycled": 0, "failed": []}
    if not os.path.isfile(RECYCLE_PS):
        return {"recycled": 0, "failed": ["recycle.ps1 not found next to app.py"],
                "log": "missing helper"}
    fd, listfile = tempfile.mkstemp(suffix=".txt", prefix="ts_del_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(paths))
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-File", RECYCLE_PS, listfile],
                           capture_output=True, timeout=180)
        out = (r.stdout or b"").decode("utf-8", "replace") + \
              (r.stderr or b"").decode("utf-8", "replace")
        n, failed = 0, []
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("RECYCLED="):
                try:
                    n = int(line.split("=", 1)[1] or 0)
                except ValueError:
                    n = 0
            elif line.startswith("FAIL="):
                failed.append(line.split("=", 1)[1])
        return {"recycled": n, "failed": failed, "log": out[-800:]}
    except subprocess.TimeoutExpired:
        return {"recycled": 0, "failed": ["powershell timed out"], "log": ""}
    finally:
        try:
            os.remove(listfile)
        except OSError:
            pass


def forget(paths):
    """Drop every trace of the given files from caches and saved state."""
    gone = set(paths)
    with _lock:
        for p in gone:
            _syscache.pop(p, None)
    STATE["hidden"] = [p for p in STATE.get("hidden", []) if p not in gone]
    STATE["selected"] = [p for p in STATE.get("selected", []) if p not in gone]
    STATE["live"] = [p for p in STATE.get("live", []) if p not in gone]
    for k in list(STATE.get("labels", {})):
        if k in gone:
            STATE["labels"].pop(k, None)
    for p in gone:
        ERRORS.pop(p, None)
    save_json(STATE_FILE, STATE)


# --------------------------------------------------------------------------
# Hong Kong calendar + "Picked system" archive (unticked reports -> _backup)
# --------------------------------------------------------------------------
HK_TZ_NAME = "Asia/Hong_Kong"
BACKUP_DIRNAME = "_backup"
_SIDECAR_SUFFIXES = ("-holding.png", "-hst.png", "-mfemae.png", ".png")


def _hk_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(HK_TZ_NAME)
    except Exception:
        return dt.timezone(dt.timedelta(hours=8), name="HKT")


def hk_now():
    return dt.datetime.now(_hk_tz())


def hk_today():
    return hk_now().date()


def hk_tomorrow():
    return hk_today() + dt.timedelta(days=1)


def _is_backup_path(path):
    """True if this path is inside a library `_backup` folder."""
    if not path:
        return False
    parts = os.path.normpath(os.path.abspath(path)).split(os.sep)
    return BACKUP_DIRNAME in parts


def report_sidecars(report_path):
    """PNG charts that belong to the same report stem.

    Matches `{stem}.png`, `{stem}-holding.png`, `{stem}-hst.png`, `{stem}-mfemae.png`.
    If the report is `Name_abcdef.htm` (import hash), also look for `Name-*.png`.
    """
    folder, name = os.path.split(report_path)
    stem = os.path.splitext(name)[0]
    stems = [stem]
    m = re.match(r"^(.*)_([0-9a-fA-F]{6,})$", stem)
    if m and m.group(1) not in stems:
        stems.append(m.group(1))
    out, seen = [], set()
    for st in stems:
        for suf in _SIDECAR_SUFFIXES:
            p = os.path.join(folder, st + suf)
            if not os.path.isfile(p):
                continue
            real = os.path.realpath(p)
            if real in seen:
                continue
            seen.add(real)
            out.append(p)
    return out


def _unique_dest(dest_dir, filename):
    dest = os.path.join(dest_dir, filename)
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(filename)
    n = 2
    while True:
        cand = os.path.join(dest_dir, "%s_%d%s" % (stem, n, ext))
        if not os.path.exists(cand):
            return cand
        n += 1


def picked_backup_dir(reports_dir, when=None):
    when = when or hk_now()
    return os.path.join(reports_dir, BACKUP_DIRNAME, when.strftime("%Y-%m-%d_%H%M"))


def plan_picked(selected):
    """Plan moving every UNTICKED live-library report (plus sidecars) to `_backup`.

    Ticked reports in `selected` stay.  Zero ticks aborts (never archive the
    whole library by accident).  Already-backed-up paths are ignored.
    """
    rd = (CFG.get("reports_dir") or "").strip()
    if not rd or not os.path.isdir(rd):
        return {"ok": False, "error": "Reports folder not found: %s" % (rd or "(not set)")}
    rows = scan(force=True)
    lib = []
    for r in rows or []:
        p = r.get("path")
        if not p or _is_backup_path(p):
            continue
        real = os.path.realpath(os.path.abspath(p))
        if not os.path.isfile(real):
            continue
        lib.append(real)
    lib_set = set(lib)
    kept = []
    seen = set()
    for p in selected or []:
        if not isinstance(p, str) or not p.strip():
            continue
        real = os.path.realpath(os.path.abspath(p))
        if real in lib_set and real not in seen:
            seen.add(real)
            kept.append(real)
    if not kept:
        return {"ok": False,
                "error": "No systems are selected. Select the reports to keep first, otherwise the whole library would be moved."}
    move_reports = [p for p in lib if p not in seen]
    files, fseen = [], set()
    for p in move_reports:
        for src in [p] + report_sidecars(p):
            real = os.path.realpath(src)
            if real in fseen:
                continue
            fseen.add(real)
            files.append(src)
    backup = picked_backup_dir(rd)
    return {"ok": True, "kept": len(kept), "move_reports": len(move_reports),
            "move_files": len(files), "backup": backup,
            "reports": move_reports, "files": files, "kept_paths": kept}


def apply_picked(selected):
    """Move the planned files.  Best-effort: leave remaining files if one is locked."""
    plan = plan_picked(selected)
    if not plan.get("ok"):
        return plan
    dest_dir = plan["backup"]
    try:
        os.makedirs(dest_dir, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": "Cannot create the backup folder: %s" % e, "backup": dest_dir}
    moved, failed = [], []
    report_set = {os.path.realpath(p) for p in plan["reports"]}
    for src in plan["files"]:
        if not os.path.isfile(src):
            failed.append({"path": src, "why": "already gone"})
            continue
        dest = _unique_dest(dest_dir, os.path.basename(src))
        try:
            shutil.move(src, dest)
            moved.append({"from": src, "to": dest})
        except OSError as e:
            err = str(e)
            low = err.lower()
            if getattr(e, "winerror", None) in (5, 32) or "being used" in low or "access is denied" in low:
                why = "File in use; cannot move"
            else:
                why = err
            failed.append({"path": src, "why": why})
    gone = [m["from"] for m in moved if os.path.realpath(m["from"]) in report_set]
    if gone:
        forget(gone)
    scan(force=True)
    moved_reports = len(gone)
    return {"ok": True, "kept": plan["kept"], "moved": moved_reports,
            "moved_files": len(moved), "failed": failed, "backup": dest_dir,
            "partial": bool(failed)}


CFG = load_json(CONFIG_FILE, DEFAULT_CONFIG)
# 1R =ONE fixed number for every system (user rule: 2k = 1R).  config.json's
# "risk_unit" overrides it; 0/null opts back into per-report inference.
_ru = CFG.get("risk_unit", core.DEFAULT_RISK_UNIT)
core.RISK_UNIT = None if _ru in (None, "", 0, "0") else float(_ru)
# "per_system" (default) = every loss of a system reads as -1R; "fixed" = one
# global dollar unit for cross-system comparison.
core.RISK_MODE = str(CFG.get("risk_mode") or "per_system").strip().lower()
STATE = load_json(STATE_FILE, {"labels": {}, "live": [], "selected": [], "weights": {},
                               "hidden": [], "dstop": 0, "maxpos": 2})
STATE.setdefault("hidden", [])
STATE.setdefault("dstop", 0)
STATE.setdefault("maxpos", 2)      # how many positions the COMBINED account may hold
STATE.setdefault("dedup", True)    # same-time signals: take ONE only (tick box disables)
STATE.setdefault("per_sys_dd", False)   # Per-system daily drawdown: per-system daily DD + family dedup


def _apply_runtime_reports_dir():
    """CLI / env override for reports folder (multi-user + agent friendly)."""
    env = os.environ.get("TSB_REPORTS_DIR") or os.environ.get("TRADESCOREBOARD_REPORTS_DIR")
    cli = None
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a in ("--reports-dir", "--reports") and i + 1 < len(argv):
            cli = argv[i + 1]
            break
        if a.startswith("--reports-dir="):
            cli = a.split("=", 1)[1]
            break
    chosen = cli or env
    if chosen:
        CFG["reports_dir"] = os.path.abspath(os.path.expanduser(chosen))
        try:
            os.makedirs(CFG["reports_dir"], exist_ok=True)
        except OSError:
            pass
        save_json(CONFIG_FILE, CFG)
    else:
        rd = str(CFG.get("reports_dir") or "")
        low = rd.replace("\\", "/").lower()
        if (not rd) or ("/users/user" in low) or low.startswith("c:/users/user"):
            CFG["reports_dir"] = os.path.join(HERE, "reports")
            try:
                os.makedirs(CFG["reports_dir"], exist_ok=True)
            except OSError:
                pass

_apply_runtime_reports_dir()

# --------------------------------------------------------------------------
# caches
# --------------------------------------------------------------------------
_lock = threading.Lock()
_syscache = {}          # path -> (mtime, system dict)
_scancache = {"t": 0, "rows": []}
ERRORS = {}             # path -> error string


def get_system(path, label=None):
    path = os.path.abspath(path)
    try:
        mt = os.path.getmtime(path)
    except OSError as e:
        raise ValueError("file not found: %s" % e)
    with _lock:
        hit = _syscache.get(path)
    if hit and hit[0] == mt and hit[1] == core.RISK_UNIT:
        s = hit[2]
    else:
        s = core.build_system(path, risk_unit=core.RISK_UNIT)
        with _lock:
            _syscache[path] = (mt, core.RISK_UNIT, s)
    if label:
        s = dict(s)
        s["label"] = label
    return s


def labelled(s):
    s = dict(s)
    s["label"] = STATE["labels"].get(s["id"]) or s["label"]
    s["live"] = s["id"] in STATE["live"]
    return s


def _monthly(seq):
    """{YYYY-MM: {net_R, n}} for a [(ts, R)] trade sequence (calendar month)."""
    by = {}
    for t, r in seq:
        if t is None or r is None:
            continue
        k = "%04d-%02d" % (t.year, t.month)
        b = by.setdefault(k, {"net_R": 0.0, "n": 0})
        b["net_R"] += r
        b["n"] += 1
    for b in by.values():
        b["net_R"] = round(b["net_R"], 4)
    return by


def _monthly_avg(seq):
    """Average net R per month that actually had trades (None when none)."""
    by = _monthly(seq)
    months = [b["net_R"] for b in by.values() if b["n"]]
    return round(sum(months) / len(months), 4) if months else None


def report_dirs():
    """Every folder the library reads: the main reports folder first, then the
    extra broker shelves (config `reports_dirs`), then any sub-folder of the
    reports folder that itself holds reports — so a shelf can never be lost
    again just because the config key went missing."""
    out = []
    rd = CFG.get("reports_dir")
    if rd:
        out.append(rd)
    for d in (CFG.get("reports_dirs") or []):
        if d and d not in out:
            if d and not _is_backup_path(d) and os.path.basename(os.path.normpath(d)) != BACKUP_DIRNAME:
                out.append(d)
    if rd and os.path.isdir(rd):
        try:
            for name in sorted(os.listdir(rd)):
                p = os.path.join(rd, name)
                if not os.path.isdir(p) or p in out:
                    continue
                if os.path.basename(p) == BACKUP_DIRNAME or _is_backup_path(p):
                    continue
                hits = 0
                for f in os.listdir(p)[:40]:
                    if os.path.splitext(f)[1].lower() in core.SCAN_EXT:
                        hits += 1
                if hits:                       # a folder holding reports = a shelf
                    out.append(p)
        except OSError:
            pass
    return out


def _library_summary(rows):
    by = {}
    errors = 0
    for r in rows or []:
        b = (r.get("broker") or "").strip() or "Unknown broker"
        by[b] = by.get(b, 0) + 1
        if r.get("error"):
            errors += 1
    return {"library_count": len(rows or []), "by_broker": by, "parse_errors": errors}


def _apply_sweep_config():
    """Push Settings extra roots into the importer and return sweep status."""
    try:
        import tester_import
        extras = list(CFG.get("sweep_roots") or [])
        extras.extend(CFG.get("reports_dirs") or [])
        tester_import.set_extra_roots(extras)
        return tester_import.sweep_status()
    except Exception as e:
        return {"roots_ok": [], "missing_roots": [], "configured": [], "error": str(e)}


def scan(force=False, do_import=False):
    now = time.time()
    # A finished MT5 tester run only exists in the terminal's journal until you
    # press "Save as Report" — so Rescan used to find nothing. The SystemA EAs dump
    # their fills to Common\Files, and tester_import turns the newest dump into a
    # report-shaped CSV in the reports folder. Runs on Rescan (force) only.
    # Import ONLY when the user presses Rescan.  The auto-refresh watcher also
    # calls scan(force=True); if that imported too, a written file would trigger
    # the watcher again -> write -> watcher ... and the window flashed forever.
    if do_import:
        try:
            import tester_import
            _status = _apply_sweep_config()
            _imp = tester_import.import_all(
                CFG.get("reports_dir") or core.DEFAULT_REPORTS_DIR,
                ignore_hashes=STATE.get("deleted_hashes", []),
                done_keys=STATE.get("imported_runs", []),
                extra_roots=list(CFG.get("sweep_roots") or []) + list(CFG.get("reports_dirs") or []))
            _imp.setdefault("missing_roots", _status.get("missing_roots") or [])
            _imp.setdefault("roots_ok_count", len(_status.get("roots_ok") or []))
            if _imp.get("keys"):
                STATE["imported_runs"] = (list(STATE.get("imported_runs", []))
                                          + _imp["keys"])[-200:]
                save_json(STATE_FILE, STATE)
            _imp["at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _imp["frozen"] = bool(FROZEN)
            STATE["last_import"] = _imp
            try:                      # proof trail: the EXE must write this too
                save_json(os.path.join(DATA, "import_log.json"), _imp)
            except Exception:
                pass
            if _imp.get("imported"):
                _scancache.update({"t": 0, "rows": []})
        except Exception as _e:      # never let an import break the scan
            STATE["last_import"] = {"imported": [], "note": "", "hint": "import failed: %s" % _e}
    if not force and _scancache["rows"] and now - _scancache["t"] < 20:
        return _scancache["rows"]
    rows = []
    seen = set()
    for folder in report_dirs():
        for r in core.scan_folder(folder):
            key = os.path.basename(r["path"]).lower()
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)
    # Dropped-in reports live in data/uploads and were INVISIBLE in the library —
    # they only ever showed up as compare pills, so the list looked empty after a
    # drag-and-drop and there was nothing to tick.  List them, with the reports
    # folder winning when the same filename exists in both places.
    up = os.path.join(DATA, "uploads")
    if os.path.isdir(up):
        have = {os.path.basename(r["path"]).lower() for r in rows}
        for r in core.scan_folder(up):
            if os.path.basename(r["path"]).lower() not in have:
                r["dropped"] = True
                rows.append(r)
    for r in rows:
        try:
            mt = os.path.getmtime(r["path"])
        except OSError:
            mt = None
        with _lock:
            hit = _syscache.get(r["path"])
        if hit and hit[0] == mt and hit[1] == core.RISK_UNIT:
            s = hit[2]
            r.update({"trade_count": s["trade_count"], "symbol": s["symbol"],
                      "risk": s["risk"], "risk_key": s.get("risk_key"),
                      "risk_source": s["risk_source"], "range": s["range"]})
        r["label"] = STATE["labels"].get(r["path"]) or r["name"]
        r["live"] = r["path"] in STATE["live"]
        r["hidden"] = r["path"] in STATE["hidden"]
        r["tag"] = r.get("tag") or core.split_filename(r["file"])[0]
        r["error"] = ERRORS.get(r["path"])
    _scancache.update({"t": now, "rows": rows})
    return rows


def warm_up():
    """Parse every report in the background so trade counts fill in."""
    rows = scan(force=True)
    for r in rows:
        if r.get("hidden"):
            continue
        try:
            s = get_system(r["path"])
            r["trade_count"] = s["trade_count"]
            r["symbol"] = s["symbol"]
            r["risk"] = s["risk"]
            r["range"] = s["range"]
            r["error"] = None
            ERRORS.pop(r["path"], None)
        except Exception as e:
            ERRORS[r["path"]] = str(e)[:160]
            r["error"] = ERRORS[r["path"]]
        time.sleep(0.01)
    _scancache["t"] = 0


def news_calendar():
    name = CFG.get("news_file") or "rednewscalendar.md"
    if CFG.get("vault"):
        p = os.path.join(CFG["vault"], name)
    else:
        # No calendar folder configured: look next to the app, then in the
        # bundled samples folder, so the optional calendar still works out of the box.
        p = os.path.join(HERE, name)
        if not os.path.exists(p):
            alt = os.path.join(HERE, "samples", name)
            if os.path.exists(alt):
                p = alt
    try:
        return core.parse_news_calendar(p)
    except Exception:
        return {}


def week_list():
    """Week starts: calendar weeks (so the picker is never empty) + any week
    actually present in the parsed cache.  Newest first."""
    ws = set()
    today = hk_today()
    cur = core.week_start_of(today, roll_weekend=False)
    ws.add(core.week_start_of(hk_tomorrow(), roll_weekend=False))
    for i in range(32):
        ws.add(cur - dt.timedelta(days=7 * i))
    with _lock:
        items = list(_syscache.values())
    for tup in items:
        s = tup[-1]
        for t in s["trades"]:
            for k in ("entry", "exit"):
                d = core.parse_dt(t.get(k))
                if d:
                    ws.add(core.week_start_of(d.date(), roll_weekend=False))
    return sorted(ws, reverse=True)


# --------------------------------------------------------------------------
# aggregation facade
# --------------------------------------------------------------------------
def build_payload(start, ids, bucket, roll):
    cal = news_calendar()
    end = start + dt.timedelta(days=7)
    redmap = {}
    for i in range(7):
        d = start + dt.timedelta(days=i)
        k = d.isoformat()
        if k in cal:
            redmap[k] = cal[k]
    sysds, errors = [], []
    for pid in ids:
        try:
            sysds.append(get_system(pid, STATE["labels"].get(pid)))
        except Exception as e:
            errors.append({"id": pid, "error": str(e)[:200]})
    aggs = [core.aggregate_system(s, start, end, bucket=bucket, redmap=redmap)
            for s in sysds]
    combo = None
    if len(sysds) >= 1:
        combo = core.aggregate_combo(sysds, start, end, bucket=bucket, redmap=redmap,
                                     weights=STATE.get("weights") or {})
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": "W%s %s – %s" % (start.isocalendar()[1], start.strftime("%d/%m"),
                                  (start + dt.timedelta(days=6)).strftime("%d/%m")),
        "bucket": bucket,
        "roll_weekend": roll,
        "redmap": redmap,
        "systems": aggs,
        "combo": combo,
        "errors": errors,
        "weeks": [d.isoformat() for d in week_list()],
    }


def redmap_for(start, cal):
    """Red-news / holiday entries for the 7 days from `start`."""
    out = {}
    for i in range(7):
        k = (start + dt.timedelta(days=i)).isoformat()
        if k in cal:
            out[k] = cal[k]
    return out


def _trade_seq(sysd, start, end, bucket, roll):
    """[(close_ts, R)] for one system over [start, end), in CLOSE order.

    Close order is what a single account actually experiences, which is the only
    fair basis for drawdown / losing-streak numbers.
    """
    rows = core.trades_in_range(sysd, start, end, bucket=bucket, roll_weekend=roll)
    seq = [(core.parse_dt(t["exit"] or t["entry"]) or dt.datetime.max, t["R"])
           for _ts, t, _d, _rl, _tl in rows]
    seq.sort(key=lambda x: x[0])
    return seq


def _perf(rs, weekly_nets, years):
    """Profit factor + Sharpe for an R sequence.

    Two Sharpes ON PURPOSE, because they answer different questions and quoting
    the wrong one is how backtests lie:
      * sharpe_trade — mean/stdev of per-trade R, annualised by trades per year.
        That is the EA's edge as usually quoted.
      * sharpe_week  — mean/stdev of WEEKLY net R, annualised by sqrt(52). That is
        what his weekly scoreboard actually experiences (clustering of losses
        inside a week is invisible to the trade-level number).
    Mean/stdev of R, so no risk-free rate and no currency conversion.
    PF = gross win / gross loss, in R (never None when there were no losses —
    that is a real, infinite edge and printing "None" would hide it).
    """
    n = len(rs)
    gw = sum(r for r in rs if r > 0)
    gl = -sum(r for r in rs if r < 0)
    mean = (sum(rs) / n) if n else 0.0

    def _sd(xs):
        if len(xs) < 2:
            return 0.0
        m = sum(xs) / len(xs)
        return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5

    sdt, sdw = _sd(rs), _sd(weekly_nets)
    tpy = (n / years) if (years and years > 0) else 0.0
    wm = (sum(weekly_nets) / len(weekly_nets)) if weekly_nets else 0.0
    return {
        "gross_win_R": round(gw, 4), "gross_loss_R": round(gl, 4),
        "profit_factor_R": (round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else None)),
        "expectancy_R": round(mean, 4), "std_R": round(sdt, 4),
        "trades_per_year": round(tpy, 1), "years": (round(years, 2) if years else None),
        "sharpe_trade": (round(mean / sdt * (tpy ** 0.5), 2) if (sdt > 0 and tpy > 0) else None),
        "sharpe_week": (round(wm / sdw * (52 ** 0.5), 2)
                        if (len(weekly_nets) > 1 and sdw > 0) else None),
        "weeks_measured": len(weekly_nets),
    }


def _trade_seq_week(sysd, start, end, bucket, roll):
    """[(close_ts, R, week_iso)] for one system, in CLOSE order.

    `week_iso` is the Monday of the week the trade is BOOKED to (i.e. `day_used`
    after book_day's Sat-05:00 NY-tail roll), so a per-week slice counts exactly
    the same population as that system's own `by_week` bucket — a naive calendar
    week would move Friday's NY tail into the wrong week.
    """
    rows = core.trades_in_range(sysd, start, end, bucket=bucket, roll_weekend=roll)
    out = []
    for _ts, t, d, _rl, _tl in rows:
        dd_ = d.date() if isinstance(d, dt.datetime) else d
        mon = dd_ - dt.timedelta(days=dd_.weekday())
        out.append((core.parse_dt(t["exit"] or t["entry"]) or dt.datetime.max,
                    t["R"], mon.isoformat()))
    out.sort(key=lambda x: x[0])
    return out


def _trade_seq_full(sysd, start, end, bucket, roll):
    """[(entry_ts, exit_ts, R, week_iso)] for one system, in ENTRY order.

    Both timestamps are needed the moment a rule has to decide AT ENTRY TIME:
    "only X positions may be open at once" is decided when the signal arrives,
    and the day's realised loss is only knowable from trades already closed.
    Degenerate reports (exit stamped at or before entry) get the exit nudged 1s
    later so a trade can never free its own slot before it occupies it.
    """
    rows = core.trades_in_range(sysd, start, end, bucket=bucket, roll_weekend=roll)
    out = []
    for _ts, t, d, _rl, _tl in rows:
        dd_ = d.date() if isinstance(d, dt.datetime) else d
        mon = dd_ - dt.timedelta(days=dd_.weekday())
        e = core.parse_dt(t["entry"]) or core.parse_dt(t["exit"]) or dt.datetime.max
        x = core.parse_dt(t["exit"]) or e
        if x <= e:
            x = e + dt.timedelta(seconds=1)
        out.append((e, x, t["R"], mon.isoformat(), sysd.get("label") or ""))
    out.sort(key=lambda r: (r[0], r[1]))
    return out


def _ts_iso(v):
    """'YYYY-MM-DD HH:MM' for the filter audit list (never raises)."""
    try:
        return v.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "" if v is None else str(v)


def _as_bool(v, default=None):
    """Query strings arrive as text: '0'/'false'/'off' are False, not truthy strings."""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _product_family(symbol):
    """Map a broker symbol to a product family for prop-style rules.

    Some prop rules forbid more than one max daily drawdown on the SAME product.  SYS_US30=US30,
    SystemA=NAS100, SYS_XAU=XAU are three products; SystemB shares NAS100 with SystemA so it is
    excluded from the allowed set.  Recognises prop suffixes (.r) and aliases
    (DJ30, USTEC/USTECH) that the older portfolio _sys_rank keywords missed.
    """
    sym = (symbol or "").upper()
    if any(k in sym for k in ("NAS", "NQ", "NDX", "NDAQ", "USTEC", "USTECH", "US100", "ND100")):
        return "NAS"
    if any(k in sym for k in ("US30", "DOW", "YM", "DJI", "DJ30", "DJIA")):
        return "US30"
    if any(k in sym for k in ("XAU", "GOLD")):
        return "XAU"
    base = sym.split(".")[0].strip()
    return base or "OTHER"


def _sys_rank(sysd):
    """Priority rank for the SAME-TIME de-duplication.  Lower = higher priority.

    The user's rule: **NQ M5 > NQ > U30** — Nasdaq first, and within the same family the
    FASTER timeframe wins (M5 beats M10).  Derived from the system's own symbol/timeframe
    rather than from a hard-coded name list, so a renamed or new system still sorts sanely:
    (family, timeframe_minutes) with Nasdaq=0, Dow/US30=1, anything else=2.

    Timeframe parsing accepts MT5's "M5 (date - date)" shape.  Product-family keywords
    stay the ORIGINAL set (NAS/NQ/…, US30/DOW/…) so existing portfolio 1/1 and 2/2
    scores on prop-style reports (DJ30.r / USTEC.r) do not shift; Per-system daily drawdown uses
    _product_family() + family-scoped dedup instead.
    """
    import re
    sym = (sysd.get("symbol") or "").upper()
    tf = (sysd.get("timeframe") or "").lower()
    mins = 999
    m = re.search(r"\bm(\d+)\b", tf)
    if m:
        mins = int(m.group(1))
    else:
        m = re.search(r"\bh(\d+)\b", tf)
        if m:
            mins = int(m.group(1)) * 60
        else:
            m = re.search(r"\bd(\d+)\b", tf)
            if m:
                mins = int(m.group(1)) * 1440
            else:
                for tok in tf.replace("-", " ").split():
                    if tok.isdigit():
                        mins = int(tok)
                        break
    if any(k in sym for k in ("NAS", "NQ", "NDX", "NDAQ")):
        fam = 0
    elif any(k in sym for k in ("US30", "DOW", "YM", "DJI")):
        fam = 1
    else:
        fam = 2
    return (fam, mins)


def _apply_portfolio_filters(seq4, day_limit=0.0, max_pos=0, day_hard=False,
                             dedup=False, prio=None, day_scope="portfolio",
                             fam_by_label=None):
    """Combined-account rules, decided at ENTRY time — the only way a rule can
    "not take the signal".

    seq4 = [(entry_ts, exit_ts, R, week_iso, label?, news?)]  (weight already applied)

      * day_limit  — a daily loss limit, in R.  TWO semantics:

        day_hard=False (the legacy, "realised" rule)
            A signal is refused if the trades already CLOSED today have lost that
            much.  The trade that takes the day to the limit still counts, so a
            day can END DEEPER THAN THE LIMIT — with 1R risk per trade the real
            cap is `limit + 1R`.  A stop that slips (a -0.9983R loss against a
            1.0000R threshold) does not even trip the lock, so the day can go to
            `limit + 2R`.  Reported as `worst_day_R`.

        day_hard=True (the "hard" rule)
            A signal is refused when TAKING it could push the day past the limit:
            the check is `day_net - risk <= -limit` with risk = 1R per trade.  The
            day's realised loss can then never exceed the limit — this is what a
            trader means by "my daily max loss is 2R".  A day that hits the limit
            exactly still locks, so a stop that slips by a hair cannot sneak the
            next trade in.

        Both semantics bucket the day by the CALENDAR DATE THE LOSS IS REALISED
        (the close), which is the day the money actually moves; a trade that opens
        at 23:30 and closes at 01:45 counts against the second day, and the
        entry-time check reads the same calendar day, so the two always agree.

      * day_scope  — WHERE the day_limit is measured:

        "portfolio" (default, old behaviour)
            One shared day_net / day_locked for the whole combined account.

        "per_system" (Per-system daily drawdown)
            Each system/product has its OWN day_net and day_locked.  Hitting -1R
            on SYS_US30 stops only SYS_US30 for the rest of that day; SystemA and SYS_XAU keep
            running.  max_pos stays portfolio-wide (margin).

      * max_pos    — a concurrency cap: a signal is refused while `max_pos` trades
        are already open (margin).  A slot frees the instant a trade closes, so at
        an identical timestamp the CLOSE is processed before the OPEN.

      * dedup      — same-time de-duplication:
        True / "all"  — one trade per entry timestamp across ALL systems (old).
        "family"      — one trade per (entry timestamp, product family).  Per-system-DD
                        default: different products (US30 / NAS / XAU) may all
                        fire at the same moment; only same-product collisions
                        (e.g. SystemA + SystemB on NAS) collapse.
        False         — off.

    Both refusals delete the trade entirely (no R, no DD, no PF/Sharpe impact).
    Returns (kept, info).
    """
    n = len(seq4)
    taken = [False] * n
    open_n = 0
    peak = 0
    day_net = {}
    day_locked = set()
    rej_day = rej_day_R = 0
    rej_pos = rej_pos_R = 0
    rej_news = rej_news_R = 0
    rej_dup = rej_dup_R = 0
    rejects = []
    per_sys_lock = {}
    per_sys_rej_day = {}
    per_sys_kept = {}
    events = []
    for i, row in enumerate(seq4):
        e, x, _r = row[0], row[1], row[2]
        events.append((x, 0, i))      # 0 = CLOSE first at an identical timestamp
        events.append((e, 1, i))
    events.sort(key=lambda t: (t[0], t[1], t[2]))
    per_sys = (str(day_scope or "portfolio").lower() == "per_system")
    # normalise dedup mode
    if isinstance(dedup, str):
        _dm = dedup.strip().lower()
        if _dm in ("0", "false", "off", "no", ""):
            dedup_mode = False
        elif _dm in ("family", "product", "per_family"):
            dedup_mode = "family"
        else:
            dedup_mode = "all"
    else:
        dedup_mode = "all" if dedup else False
    fam_by_label = fam_by_label or {}
    # ── SAME-TIME DE-DUPLICATION ───────────────────────────────────────────────
    blocked = set()
    dup_groups = []
    if dedup_mode and prio:
        best = {}
        for i, row in enumerate(seq4):
            lab = row[4] if len(row) > 4 else ""
            if dedup_mode == "family":
                fam = fam_by_label.get(lab) or _product_family(lab)
                k = (row[0], fam)
            else:
                k = row[0]
            rk = prio.get(lab, (9, 999))
            if k not in best or rk < best[k][0]:
                best[k] = (rk, i)
        keep = {v[1] for v in best.values()}
        blocked = {i for i in range(n) if i not in keep}
        # group report: only groups that actually collapsed >1
        buckets = {}
        for i, row in enumerate(seq4):
            lab = row[4] if len(row) > 4 else ""
            if dedup_mode == "family":
                fam = fam_by_label.get(lab) or _product_family(lab)
                k = (row[0], fam)
            else:
                k = row[0]
            buckets.setdefault(k, []).append(i)
        for k, grp in buckets.items():
            if len(grp) <= 1:
                continue
            win = best[k][1]
            dup_groups.append({
                "t": _ts_iso(k[0] if isinstance(k, tuple) else k),
                "family": (k[1] if isinstance(k, tuple) else None),
                "kept": seq4[win][4] if len(seq4[win]) > 4 else "",
                "dropped": [seq4[i][4] if len(seq4[i]) > 4 else "" for i in grp if i != win],
                "dropped_R": round(sum(seq4[i][2] for i in grp if i != win), 4),
            })
    for ts, kind, i in events:
        row = seq4[i]
        _e, _x, r = row[0], row[1], row[2]
        _sys = row[4] if len(row) > 4 else ""
        _news = row[5] if len(row) > 5 else None
        if kind == 1:                 # a signal arrives
            if i in blocked:          # same-time duplicate -> only the top-priority one trades
                rej_dup += 1
                rej_dup_R += r
                if _news:
                    rej_news += 1
                    rej_news_R += r
                rejects.append({"t": _ts_iso(ts), "sys": _sys, "R": round(r, 4),
                                "why": "dup", "news": _news, "day_net_R": None,
                                "open": open_n})
                continue
            _dk = (ts.date(), _sys) if per_sys else ts.date()
            _dn = day_net.get(_dk, 0.0)
            if day_limit > 0 and _dk in day_locked:
                rej_day += 1
                rej_day_R += r
                per_sys_rej_day[_sys] = per_sys_rej_day.get(_sys, 0) + 1
                if _news:
                    rej_news += 1
                    rej_news_R += r
                rejects.append({"t": _ts_iso(ts), "sys": _sys, "R": round(r, 4),
                                "why": "day", "news": _news,
                                "day_net_R": round(_dn, 4),
                                "open": open_n})
                continue
            # the HARD cap: taking this trade (1R of risk) must not breach the limit
            if day_hard and day_limit > 0 and (_dn - 1.0) < -day_limit:
                rej_day += 1
                rej_day_R += r
                per_sys_rej_day[_sys] = per_sys_rej_day.get(_sys, 0) + 1
                if _news:
                    rej_news += 1
                    rej_news_R += r
                rejects.append({"t": _ts_iso(ts), "sys": _sys, "R": round(r, 4),
                                "why": "day_hard", "news": _news,
                                "day_net_R": round(_dn, 4),
                                "open": open_n})
                continue
            if max_pos > 0 and open_n >= max_pos:
                rej_pos += 1
                rej_pos_R += r
                if _news:
                    rej_news += 1
                    rej_news_R += r
                rejects.append({"t": _ts_iso(ts), "sys": _sys, "R": round(r, 4),
                                "why": "pos", "news": _news, "day_net_R": round(_dn, 4),
                                "open": open_n})
                continue
            open_n += 1
            taken[i] = True
            peak = max(peak, open_n)
        else:                         # a trade closes -> frees a slot, books its R
            if taken[i]:
                open_n -= 1
                d = ts.date()
                _dk = (d, _sys) if per_sys else d
                day_net[_dk] = day_net.get(_dk, 0.0) + r
                per_sys_kept[_sys] = per_sys_kept.get(_sys, 0) + 1
                if day_limit > 0 and day_net[_dk] <= -day_limit:
                    if _dk not in day_locked:
                        per_sys_lock[_sys] = per_sys_lock.get(_sys, 0) + 1
                    day_locked.add(_dk)
                elif day_hard and day_limit > 0 and (day_net[_dk] - 1.0) < -day_limit:
                    # the hard cap locks the day one 1R-risk trade EARLIER, so a
                    # stop that slips to -0.9983R still stops the day.
                    if _dk not in day_locked:
                        per_sys_lock[_sys] = per_sys_lock.get(_sys, 0) + 1
                    day_locked.add(_dk)
    kept = [seq4[i] for i in range(n) if taken[i]]
    # the counterfactual: the worst DAY and the plain net with nothing applied
    all_days = {}
    for row in seq4:
        x, r = row[1], row[2]
        all_days[x.date()] = all_days.get(x.date(), 0.0) + r
    # worst day under the active scope
    if per_sys:
        # portfolio-day sum of per-system nets (for display); also per-system worst
        port_day = {}
        for dk, v in day_net.items():
            port_day[dk[0]] = port_day.get(dk[0], 0.0) + v
        worst_day = min(port_day.values(), default=0.0)
        locked_list = [f"{d.isoformat()}|{sys}" for (d, sys) in sorted(day_locked)][:20]
    else:
        worst_day = min(day_net.values(), default=0.0)
        locked_list = [d.isoformat() for d in sorted(day_locked)][:10]
    # per-system kept R / n from kept rows
    per_sys_stats = {}
    for row in kept:
        lab = row[4] if len(row) > 4 else ""
        st = per_sys_stats.setdefault(lab, {"n": 0, "net_R": 0.0})
        st["n"] += 1
        st["net_R"] += row[2]
    for lab, st in per_sys_stats.items():
        st["net_R"] = round(st["net_R"], 4)
        st["locked_days"] = per_sys_lock.get(lab, 0)
        st["rej_day_n"] = per_sys_rej_day.get(lab, 0)
    info = {
        "day_limit_R": round(day_limit, 4),
        "day_scope": "per_system" if per_sys else "portfolio",
        "max_pos": int(max_pos or 0),
        "kept_n": len(kept),
        "rejected_n": n - len(kept),
        "rejected_R": round(rej_day_R + rej_pos_R + rej_dup_R, 4),
        "rej_day_n": rej_day,
        "rej_day_R": round(rej_day_R, 4),
        "rej_pos_n": rej_pos,
        "rej_pos_R": round(rej_pos_R, 4),
        "dedup": dedup_mode if dedup_mode else False,
        "rej_dup_n": rej_dup,
        "rej_dup_R": round(rej_dup_R, 4),
        "dup_groups": dup_groups[:40],
        "dup_groups_total": len(dup_groups),
        "peak_open": peak,
        "kept_net_R": round(sum(row[2] for row in kept), 4),
        "locked_days": len(day_locked),
        "locked_days_list": locked_list,
        "locked_days_by_sys": dict(per_sys_lock),
        "rej_day_by_sys": dict(per_sys_rej_day),
        "kept_by_sys": per_sys_stats,
        "worst_day_R": round(worst_day, 4),
        "worst_day_R_off": round(min(all_days.values(), default=0.0), 4),
        "days_total": len(all_days),
        # the AUDIT: every signal that was refused, in time order, with the state
        # that refused it — "exactly know which trade will filter".
        "rej_news_n": rej_news,
        "rej_news_R": round(rej_news_R, 4),
        "filtered": sorted(rejects, key=lambda r: r["t"])[:600],
        "filtered_total": len(rejects),
        "filtered_truncated": len(rejects) > 600,
    }
    return kept, info


def _apply_day_stop(seq, limit):
    """Back-compat wrapper: a daily loss limit over [(ts, R[, ...])] where a trade's
    entry and exit are the SAME stamped moment (the shape the older tests build).
    Returns (kept, info) with the same keys as before."""
    seq4 = [(row[0], row[0] + dt.timedelta(seconds=1), row[1], "") for row in seq]
    kept, info = _apply_portfolio_filters(seq4, day_limit=limit, max_pos=0)
    out = []
    for (ts, _x, r, _i) in kept:
        for row in seq:
            if row[0] == ts and row[1] == r:
                out.append(row)
                break
    info["skipped_n"] = info["rejected_n"]
    info["skipped_R"] = info["rejected_R"]
    info["limit_R"] = info["day_limit_R"]
    return out, info


def history_payload(ids, bucket, roll, limit=52, dstop=None, maxpos=None, dhard=None,
                    dedup=None, per_sys_dd=None):
    """MODE 4 — every week the selected systems traded, side by side.

    Rows = weeks (newest last), one column per system: the "am I improving, and
    which week did it break" view.  A week a report does NOT cover is flagged
    `in_range=False` so the UI can print "—" — never a fake 0.00R that would
    read as "this system made nothing that week".

    `dstop` = DAILY MAX DD limit in R (0/off by default).  Scope depends on per_sys_dd:
    portfolio (old) or per-system (Per-system daily drawdown).
    `dhard` = enforce it as a HARD cap (default on): a signal is refused when
    taking it (1R of risk) could push the day past the limit, so the day's
    realised loss can never exceed `dstop`.  With dhard off you get the legacy
    "realised" rule, where the trade that reaches the limit still counts and the
    real cap is `dstop + 1R` (see _apply_portfolio_filters).
    `per_sys_dd` = Per-system daily drawdown (default off).  When on: day_scope=per_system, and if
    dedup is left at the default True it becomes family-scoped so independent
    products (US30 / NAS / XAU) are not collapsed against each other.
    """
    if dstop is None:
        dstop = STATE.get("dstop") or 0
    try:
        dstop = float(dstop)
    except Exception:
        dstop = 0.0
    if dstop < 0 or dstop != dstop:      # junk or NaN -> off
        dstop = 0.0
    # maxpos = how many positions the COMBINED account may hold at once.  Default
    # 2 is the setting he asked for; 0 = no cap.
    if maxpos is None:
        maxpos = STATE.get("maxpos")
        if maxpos is None:
            maxpos = 2
    try:
        maxpos = int(float(maxpos))
    except Exception:
        maxpos = 2
    if maxpos < 0:
        maxpos = 0
    # dedup = SAME-TIME de-duplication: when two systems fire at the same entry moment the
    # account takes ONE trade only, the highest-priority system (NQ M5 > NQ > U30).  Default
    # ON; the UI tick box turns it off.
    if dedup is None:
        dedup = STATE.get("dedup", True)
    dedup = bool(dedup)
    # dhard = enforce the day limit as a HARD cap, i.e. the day's realised loss can
    # never exceed `dstop`.  Default ON: that is what a trader means by "my daily
    # max loss is 2R".  Pass dhard=0 for the legacy "realised" rule (cap = dstop+1R).
    if dhard is None:
        dhard = STATE.get("dhard")
        if dhard is None:
            dhard = True
    if isinstance(dhard, str):
        dhard = dhard.strip().lower() not in ("0", "false", "off", "no", "")
    else:
        dhard = bool(dhard)
    # per_sys_dd = per-system daily DD (per-system daily DD rule).  Default OFF so old
    # portfolio 1/1 · 2/2 · 3/3 · 4/4 paths stay bit-identical.
    if per_sys_dd is None:
        per_sys_dd = STATE.get("per_sys_dd", False)
    if isinstance(per_sys_dd, str):
        per_sys_dd = per_sys_dd.strip().lower() not in ("0", "false", "off", "no", "")
    else:
        per_sys_dd = bool(per_sys_dd)
    day_scope = "per_system" if per_sys_dd else "portfolio"
    # In Per-system daily drawdown the default "all systems" same-time dedup would wrongly drop
    # a gold trade because a Dow trade fired at the same second.  Promote the
    # bare True default to family-scoped; an explicit False stays off.
    dedup_arg = dedup
    if per_sys_dd and dedup is True:
        dedup_arg = "family"
    cal = news_calendar()
    sysds, errors = [], []
    for pid in ids:
        try:
            sysds.append(get_system(pid, STATE["labels"].get(pid)))
        except Exception as e:
            errors.append({"id": pid, "error": str(e)[:200]})
    # ── MM control: a per-system RISK WEIGHT.  core.aggregate_combo already
    #    honours it in mode 3, but this all-weeks view ignored it completely and
    #    no UI existed to set it.  The weight multiplies that system's R in the
    #    MERGED numbers only (Σ + ladder); the per-system columns stay RAW, so a
    #    system's own record is never distorted by how much you allocate to it.
    _wts = STATE.get("weights") or {}

    def _wt(sid):
        """Risk weight for one system.  Missing / 0 / junk -> 1.0 (never zero:
        a system silently dropping out of the merge is a trap, not a feature)."""
        try:
            v = float(_wts.get(sid, 1.0))
        except (TypeError, ValueError):
            return 1.0
        return v if v > 0 else 1.0

    base = {"weeks": [], "systems": [], "errors": errors, "bucket": bucket,
            "roll_weekend": roll, "week_meta": {}, "weeks_total": 0, "truncated": False,
            "combo": None, "ladder": [], "start": None, "end": None}
    if not sysds:
        return base

    weeks = sorted(set(core.discover_weeks(sysds)))
    # Keep the Mode 4 window open through tomorrow (HKT) so the most recent
    # day cannot fall off a stale or trade-only week list.
    _horizon = hk_tomorrow()
    weeks = sorted(set(weeks) | {
        core.week_start_of(hk_today(), roll_weekend=False),
        core.week_start_of(_horizon, roll_weekend=False),
    })
    n_weeks_total = len(weeks)
    if limit and len(weeks) > limit:
        weeks = weeks[-int(limit):]
    wk_iso = [w.isoformat() for w in weeks]

    week_meta = {}
    redmaps = {}
    for w in weeks:
        rm = redmap_for(w, cal)
        redmaps[w.isoformat()] = rm
        ev = [{"date": k, "label": v.get("label"), "severity": v.get("severity"),
               "is_red": bool(v.get("is_red")), "is_holiday": bool(v.get("is_holiday"))}
              for k, v in sorted(rm.items())]
        week_meta[w.isoformat()] = {"events": ev,
                                    "red": sum(1 for e in ev if e["is_red"]),
                                    "holiday": sum(1 for e in ev if e["is_holiday"])}

    # ── red-news DAY map: "NFP" / "CPI · FOMC" …  Some systems trade THROUGH news
    #    and some stand aside, so a rule that silently deletes trades must say
    #    whether the trade it dropped was a news trade — and every per-system
    #    figure is reported news vs calm, never lumped together.
    news_day, hol_day = {}, {}
    for _iso, _m in week_meta.items():
        for _e in _m["events"]:
            if _e["is_red"]:
                _lab = _e["label"] or "RED"
                if _lab not in news_day.get(_e["date"], ""):
                    news_day[_e["date"]] = (news_day.get(_e["date"], "") + " · " + _lab).strip(" ·")
            if _e["is_holiday"]:
                hol_day[_e["date"]] = _e["label"] or "holiday"

    def _news_of(ts):
        try:
            return news_day.get(ts.date().isoformat())
        except Exception:
            return None

    def _news_split(rows):
        """{'news': n/net_R/wins/losses, 'calm': …} over [(ts, R, news_label)]."""
        out = {"news": {"n": 0, "net_R": 0.0, "wins": 0, "losses": 0},
               "calm": {"n": 0, "net_R": 0.0, "wins": 0, "losses": 0}}
        for _t, _r, _lb in rows:
            b = out["news"] if _lb else out["calm"]
            b["n"] += 1
            b["net_R"] += _r
            if _r > 0:
                b["wins"] += 1
            elif _r < 0:
                b["losses"] += 1
        for b in out.values():
            b["net_R"] = round(b["net_R"], 4)
            b["win_rate"] = (round(100.0 * b["wins"] / b["n"], 1) if b["n"] else None)
        return out

    out_sys = []
    span_end = weeks[-1] + dt.timedelta(days=7)
    _end_floor = hk_tomorrow() + dt.timedelta(days=1)  # exclusive end: include tomorrow
    if span_end < _end_floor:
        span_end = _end_floor
    for s in sysds:
        rng = s.get("range") or [None, None]
        lo, hi = core.core_dt(rng[0]), core.core_dt(rng[1])
        byw = {}
        for w in weeks:
            iso = w.isoformat()
            ws, we = w, w + dt.timedelta(days=6)
            if lo is None:
                in_range = False
            elif hi is not None and hi.date() < ws:
                in_range = False
            elif lo.date() > we:
                in_range = False
            else:
                in_range = True
            a = core.aggregate_system(s, w, w + dt.timedelta(days=7), bucket=bucket,
                                      roll_weekend=roll, redmap=redmaps[iso])
            sm = a["summary"]
            byw[iso] = {"n": sm["n"], "wins": sm["wins"], "losses": sm["losses"],
                        "net_R": sm["net_R"], "max_dd_R": sm["max_dd_R"],
                        "win_rate": sm["win_rate"], "in_range": bool(in_range and a["covered"])}
        # NB: aggregate_system() only buckets 7 DAYS from its start — it is a
        # WEEK aggregator.  Ask it for a 9-month span and every total comes back
        # 0 (found the hard way).  Totals are therefore rolled up from the weeks.
        wk_nets = [byw[iso]["net_R"] for iso in wk_iso if byw[iso]["in_range"]]
        eq = core.equity_stats(wk_nets)
        n_all = sum(byw[iso]["n"] for iso in wk_iso)
        w_all = sum(byw[iso]["wins"] for iso in wk_iso)
        l_all = sum(byw[iso]["losses"] for iso in wk_iso)
        # trade-level DD / losing streak for the whole span (close order = the
        # order a single account would actually feel it)
        seq = _trade_seq(s, weeks[0], span_end, bucket, roll)
        ts_dd = core.dd_and_streaks(seq)
        wk_seq = [(dt.datetime.fromisoformat(iso), byw[iso]["net_R"])
                  for iso in wk_iso if byw[iso]["in_range"]]
        wk_dd = core.dd_and_streaks(wk_seq)
        # the system's OWN profit factor + Sharpe (unweighted: a system's record
        # must not change because of how much you allocate to it)
        _rs_sys = [r for _t, r in sorted(seq, key=lambda x: (x[0] is None, x[0]))]
        _wns_sys = [byw[iso]["net_R"] for iso in wk_iso if byw[iso]["in_range"]]
        perf_sys = _perf(_rs_sys, _wns_sys, max((span_end - weeks[0]).days / 365.25, 1e-9))
        # this system's own trades WITH the red-news tag — the raw basis, because a
        # system's record must never depend on the account-level filters
        _sys4 = [(_e, _x, _r, _iso, s["label"], _news_of(_e))
                 for _e, _x, _r, _iso, _sy in _trade_seq_full(s, weeks[0], span_end,
                                                              bucket, roll)]
        cum, curve = 0.0, []
        for iso in wk_iso:
            cum += byw[iso]["net_R"]
            curve.append(round(cum, 4))
        traded = [iso for iso in wk_iso if byw[iso]["n"]]
        best = max(((iso, byw[iso]["net_R"]) for iso in traded), key=lambda x: x[1], default=None)
        worst = min(((iso, byw[iso]["net_R"]) for iso in traded), key=lambda x: x[1], default=None)
        out_sys.append({
            "id": s["id"], "label": s["label"], "symbol": s["symbol"],
            "weight": _wt(s["id"]),
            "risk": s["risk"], "risk_source": s["risk_source"], "range": rng,
            "by_week": byw,
            "by_month": _monthly(seq),
            "avg_month_R": _monthly_avg(seq),
            "weeks_traded": len(traded),
            "weeks_in_range": sum(1 for iso in wk_iso if byw[iso]["in_range"]),
            "best_week": {"week": best[0], "net_R": best[1]} if best else None,
            "worst_week": {"week": worst[0], "net_R": worst[1]} if worst else None,
            "curve": curve,
            "total": {"n": n_all, "wins": w_all, "losses": l_all,
                      "win_rate": round(100.0 * w_all / n_all, 1) if n_all else None,
                      "net_R": eq["net"], "max_dd_R": eq["max_dd"],
                      "max_dd_trade_R": ts_dd["max_dd"], "streak": ts_dd["streak"],
                      "week_streak": wk_dd["streak"], "week_curve": wk_dd["curve"],
                      "news_split": _news_split(
                          [(x, r, (row[5] if len(row) > 5 else None))
                           for row in _sys4 for x, r in [(row[1], row[2])]]),
                      "profit_factor_R": perf_sys["profit_factor_R"],
                      "sharpe_trade": perf_sys["sharpe_trade"],
                      "sharpe_week": perf_sys["sharpe_week"],
                      "expectancy_R": perf_sys["expectancy_R"],
                      "trades_per_year": perf_sys["trades_per_year"],
                      "weeks": len(traded),
                      "dd_note": "Weekly DD (from weekly equity) / trade DD (in trade close order)"},
        })

    # ── Σ of EVERYTHING selected, over every week: the "combine them together"
    #    number.  Drawdown is measured on the merged CLOSE order, which is the
    #    order one account would experience, not on the sum of weekly totals.
    _byid = {s["id"]: s for s in out_sys}

    def _merge_stats(sub, stop=None, cap=None):
        """One account's numbers for a subset of the selected systems.

        `stop` = DAILY MaxDD limit in R and `cap` = max positions open at once, both
        for THIS account (None = take the payload defaults, 0 = off).  They are
        applied to the merged stream because that is the account that would hit a
        daily limit / a margin limit; per-system records stay raw.
        """
        stop = dstop if stop is None else stop
        cap = maxpos if cap is None else cap
        # priority for the same-time de-duplication (NQ M5 > NQ > U30), from each system's
        # own symbol/timeframe so a renamed or new system still sorts sanely
        _prio = {s["label"]: _sys_rank(s) for s in sub}
        _fam = {s["label"]: _product_family(s.get("symbol")) for s in sub}
        _all4 = []
        for s in sub:
            _w = _wt(s["id"])
            _all4.extend((_e, _x, _r * _w, _iso, s["label"], _news_of(_e))
                         for _e, _x, _r, _iso, _sy in _trade_seq_full(
                             s, weeks[0], span_end, bucket, roll))
        _all4.sort(key=lambda r: (r[0], r[1]))
        _kept4, filt = _apply_portfolio_filters(
            _all4, day_limit=stop, max_pos=cap, day_hard=dhard,
            dedup=dedup_arg, prio=_prio, day_scope=day_scope, fam_by_label=_fam)
        if stop or cap or dedup_arg:
            # the counterfactual, so the user reads "limited vs unlimited", not an abstract cap
            _off = core.dd_and_streaks([(row[1], row[2]) for row in _all4])
            filt["net_R_off"] = round(_off["net"], 4)
            filt["n_off"] = len(_all4)
            filt["max_dd_trade_R_off"] = round(_off["max_dd"], 4)
            filt["streak_off"] = _off["streak"]
            if stop and cap:
                # each rule ALONE, so "day stop vs position cap" is attributable
                _sd = _apply_portfolio_filters(
                    _all4, day_limit=stop, max_pos=0, day_hard=dhard,
                    day_scope=day_scope, fam_by_label=_fam)[1]
                _sp = _apply_portfolio_filters(_all4, day_limit=0, max_pos=cap)[1]  # pos only: day rule off
                filt["solo"] = {
                    "day": {"net_R": _sd["kept_net_R"], "rejected_n": _sd["rejected_n"],
                            "peak_open": _sd["peak_open"]},
                    "pos": {"net_R": _sp["kept_net_R"], "rejected_n": _sp["rejected_n"],
                            "peak_open": _sp["peak_open"]},
                }
            if dedup_arg:
                # the de-duplication ALONE, so its cost/benefit is separable
                _su = _apply_portfolio_filters(
                    _all4, day_limit=0, max_pos=0, dedup=dedup_arg, prio=_prio,
                    fam_by_label=_fam)[1]
                filt.setdefault("solo", {})["dup"] = {
                    "net_R": _su["kept_net_R"], "rejected_n": _su["rejected_n"],
                    "rejected_R": _su["rejected_R"], "rej_dup_n": _su["rej_dup_n"],
                    "rej_dup_R": _su["rej_dup_R"], "groups": _su["dup_groups_total"],
                    "peak_open": _su["peak_open"]}
        seq = sorted([(row[1], row[2]) for row in _kept4], key=lambda t: t[0])
        ts = core.dd_and_streaks(seq)

        # merged trades tagged with the week they are BOOKED to, so a per-week
        # slice is the same population the per-system columns count.
        # ── the merged account is ONE curve: walk the weighted sequence in TIME
        #    order and carry the running peak.  Measuring each week against its own
        #    Monday peak understates any drawdown that spans a week boundary —
        #    "you can't calculate it simply by that, match it day by day".
        wk_seq = {}
        for _e, _x, _r, _iso, _sy, _nw in [row + (None,) * (6 - len(row)) for row in _kept4]:
            wk_seq.setdefault(_iso, []).append((_x, _r))
        _ordered = sorted(
            ((_tx, _r, _iso) for _iso, _lst in wk_seq.items() for (_tx, _r) in _lst),
            key=lambda x: x[0])
        _eq = _pk = 0.0
        _dd_in_week, _dd_at_end = {}, {}
        for _tx, _r, _iso in _ordered:
            _eq += _r
            _pk = max(_pk, _eq)
            _d = _pk - _eq
            if _d > _dd_in_week.get(_iso, 0.0):
                _dd_in_week[_iso] = _d
            _dd_at_end[_iso] = _d

        by, wk = {}, []
        for iso in wk_iso:
            nets, nn, cov = [], 0, 0
            for s in sub:
                b = _byid[s["id"]]["by_week"][iso]
                if not b["in_range"]:
                    continue
                cov += 1
                nn += b["n"]
                nets.append(b["net_R"] * _wt(s["id"]))
            net = round(sum(nets), 4)
            # ── the WEEKLY combined drawdown ("max DD weekly, loss in row"):
            #    a whole-period number cannot show WHERE the merged account
            #    went deepest, which is what "how much system is too much" needs.
            _wsub = sorted(wk_seq.get(iso, []), key=lambda x: x[0])
            if stop or cap:
                # a daily stop DELETES whole trades, so the week must be counted
                # from the trades that actually counted — never from the member
                # systems' own (unstopped) weekly sums, which would overstate it.
                net = round(sum(_r for _t, _r in _wsub), 4)
                nn = len(_wsub)
            _wss = (core.dd_and_streaks(_wsub) if _wsub else
                    {"max_dd": 0.0, "net": 0.0, "curve": [],
                     "streak": {"n": 0, "R": 0.0, "from": None, "to": None}})
            by[iso] = {"n": nn, "net_R": net, "systems": cov,
                       # from the MERGED running peak, not a weekly reset
                       "max_dd_R": round(_dd_in_week.get(iso, 0.0), 4),
                       "streak": _wss["streak"],
                       "dd_run_R": round(_dd_at_end.get(iso, 0.0), 4)}
            if cov:
                wk.append((dt.datetime.fromisoformat(iso), net))
        wdd = core.dd_and_streaks(wk)
        # the global merged dd MUST equal the deepest aligned weekly dd — same
        # population, one curve.  If these ever disagree the merge is not aligned.
        _mx = max((v["max_dd_R"] for v in by.values()), default=0.0)
        assert abs(_mx - ts["max_dd"]) < 0.51, (
            "merged dd mismatch: aligned weekly max %.4f vs sequence max %.4f"
            % (_mx, ts["max_dd"]))
        curve, c = [], 0.0
        for iso in wk_iso:
            c += by[iso]["net_R"]
            curve.append(round(c, 4))
        _years = max((span_end - weeks[0]).days / 365.25, 1e-9)
        # ---- MONTHLY roll-up (calendar month of the trade's booking time) ----
        by_m = {}
        for _t, _r in seq:
            if _t is None or _r is None:
                continue
            _k = "%04d-%02d" % (_t.year, _t.month)
            _b = by_m.setdefault(_k, {"net_R": 0.0, "n": 0})
            _b["net_R"] += _r
            _b["n"] += 1
        for _k, _b in by_m.items():
            _b["net_R"] = round(_b["net_R"], 4)
        _mt = sum(1 for _b in by_m.values() if _b["n"])
        out = {"n": len(seq), "net_R": ts["net"],
               "max_dd_trade_R": ts["max_dd"], "max_dd_week_R": wdd["max_dd"],
               "streak": ts["streak"], "week_streak": wdd["streak"],
               "by_week": by, "by_month": by_m, "curve": curve, "week_curve": wdd["curve"],
               "weeks_traded": sum(1 for iso in wk_iso if by[iso]["n"]),
               "months_traded": _mt,
               "avg_month_R": round(ts["net"] / _mt, 4) if _mt else None,
               "best_month": (max(by_m.items(), key=lambda kv: kv[1]["net_R"])[0] if by_m else None),
               "worst_month": (min(by_m.items(), key=lambda kv: kv[1]["net_R"])[0] if by_m else None)}
        # PF / Sharpe for the merged account (trade-level AND weekly)
        _rs = [r for _t, r in sorted(seq, key=lambda x: (x[0] is None, x[0]))]
        out.update(_perf(_rs, [v for _t, v in wk], _years))
        out["net_R"] = ts["net"]
        if stop or cap:
            # the un-filtered weekly series, so the card can say what the rules
            # actually bought (or cost): " vs ", never an abstract cap
            _offby = {}
            for _e, _x, _r, _iso, _sy, _nw in [row + (None,) * (6 - len(row)) for row in _all4]:
                _offby.setdefault(_iso, []).append(_r)
            _offss = core.dd_and_streaks(
                [(dt.datetime.fromisoformat(iso), sum(_offby[iso]))
                 for iso in wk_iso if _offby.get(iso)])
            filt["max_dd_week_R_off"] = round(_offss["max_dd"], 4)
            filt["week_streak_off"] = _offss["streak"]
            filt["skipped_n"] = filt["rej_day_n"]      # day-limit rejects
            filt["skipped_R"] = filt["rej_day_R"]
            filt["limit_R"] = filt["day_limit_R"]
        # news vs calm over the trades that actually counted (kept ones), so the
        # split describes the account as configured, never the raw pile
        out["news_split"] = _news_split(
            [(x, r, (row[5] if len(row) > 5 else None))
             for row in _kept4 for x, r in [(row[1], row[2])]])
        out["filters"] = filt or None
        # split views, so each control's own panel counts only its own refusals
        out["day_stop"] = (dict(filt) if (stop and filt) else None)
        out["pos_stop"] = (dict(filt) if (cap and filt) else None)
        if out["day_stop"] is not None:
            out["day_stop"]["skipped_n"] = filt["rej_day_n"]
            out["day_stop"]["skipped_R"] = filt["rej_day_R"]
        if out["pos_stop"] is not None:
            out["pos_stop"]["rejected_n"] = filt["rej_pos_n"]
            out["pos_stop"]["rejected_R"] = filt["rej_pos_R"]
        return out

    combo = _merge_stats(sysds)
    combo["label"] = "Σ All combined"
    combo["members"] = [{"label": s["label"], "n": _byid[s["id"]]["total"]["n"],
                         "net_R": _byid[s["id"]]["total"]["net_R"]} for s in sysds]

    # ── The LADDER: 1 system, then +1, then +1 … so he can SEE where adding
    #    another system stops buying return and starts buying drawdown
    #    ("how much system is too much").  Order = the order they were ticked.
    ladder, prev_w, prev_t = [], None, None
    for k in range(1, len(sysds) + 1):
        st = _merge_stats(sysds[:k])
        ladder.append({
            "k": k, "added": sysds[k - 1]["label"],
            "labels": [s["label"] for s in sysds[:k]],
            "net_R": st["net_R"], "n": st["n"], "weeks_traded": st["weeks_traded"],
            "max_dd_week_R": st["max_dd_week_R"], "max_dd_trade_R": st["max_dd_trade_R"],
            "week_streak": st["week_streak"], "streak": st["streak"],
            # the CHERRY-PICKING numbers: how many losses in a row this prefix of
            # systems produced, and the worst single day — the two things that
            # decide "which system do I add, and how much".
            "streak_n": (st.get("streak") or {}).get("n", 0),
            "streak_R": (st.get("streak") or {}).get("R", 0.0),
            "worst_day_R": (st.get("filters") or {}).get("worst_day_R", 0.0),
            "filtered_n": (st.get("filters") or {}).get("rejected_n", 0),
            "news_split": st.get("news_split"),
            "net_R_off": (st.get("filters") or {}).get("net_R_off"),
            "skipped_n": (st.get("filters") or {}).get("rej_day_n", 0),
            "rej_pos_n": (st.get("filters") or {}).get("rej_pos_n", 0),
            "peak_open": (st.get("filters") or {}).get("peak_open"),
            "day_stop": st.get("day_stop"), "pos_stop": st.get("pos_stop"),
            "d_week_R": None,
            "dd_week_delta": None if prev_w is None else round(st["max_dd_week_R"] - prev_w, 4),
            "dd_trade_delta": None if prev_t is None else round(st["max_dd_trade_R"] - prev_t, 4),
            "dd_per_R": round(st["max_dd_week_R"] / st["net_R"], 3) if st["net_R"] > 0 else None,
            "profit_factor_R": st.get("profit_factor_R"),
            "sharpe_week": st.get("sharpe_week"),
            "sharpe_trade": st.get("sharpe_trade"),
        })
        prev_w, prev_t = st["max_dd_week_R"], st["max_dd_trade_R"]
    for i, row in enumerate(ladder):
        row["net_added"] = round(row["net_R"] - (ladder[i - 1]["net_R"] if i else 0.0), 4)
    # the WEEKS view reads combo.filters.worst_day_R; _merge_stats keeps only a
    # slim copy of the filter audit, so surface the merged worst day explicitly
    # (a missing key here used to throw in the renderer and freeze the tab).
    if ladder:
        if not isinstance(combo.get("filters"), dict):
            combo["filters"] = {}
        combo["filters"].setdefault("worst_day_R", ladder[-1].get("worst_day_R", 0.0))

    # ── HOW DO THE SYSTEMS RELATE: totally sync, or independent? ────────────
    #    The merged dd is not the sum of the parts — its depth IS the overlap of
    #    their losing periods.  This is the observation the time-alignment exists
    #    to make possible.
    _wknet = {s["id"]: {iso: s["by_week"][iso]["net_R"] for iso in wk_iso
                        if s["by_week"][iso]["in_range"]} for s in out_sys}

    def _corr(a, b):
        ks = [k for k in wk_iso if k in a and k in b]
        if len(ks) < 4:
            return None
        xs = [a[k] for k in ks]
        ys = [b[k] for k in ks]
        n = len(ks)
        mx_, my = sum(xs) / n, sum(ys) / n
        sx = sum((x - mx_) ** 2 for x in xs) ** 0.5
        sy = sum((y - my) ** 2 for y in ys) ** 0.5
        if sx == 0 or sy == 0:
            return None
        return round(sum((x - mx_) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 3)

    _corr_m = [[1.0 if i == j else _corr(_wknet[a["id"]], _wknet[b["id"]])
                for j, b in enumerate(out_sys)] for i, a in enumerate(out_sys)]
    _coloss = {}
    for iso in wk_iso:
        k = sum(1 for s in out_sys
                if s["by_week"][iso]["in_range"] and s["by_week"][iso]["net_R"] < 0)
        if k:
            _coloss[iso] = k
    _sum_indiv = sum(s["total"]["max_dd_trade_R"] for s in out_sys)
    _mdd = combo["max_dd_trade_R"] if combo else 0.0
    sync = {
        "labels": [s["label"] for s in out_sys],
        "corr": _corr_m,
        "individual_dd_R": [s["total"]["max_dd_trade_R"] for s in out_sys],
        "sum_individual_dd_R": round(_sum_indiv, 4),
        "merged_dd_R": round(_mdd, 4),
        "ratio": (round(_mdd / _sum_indiv, 3) if _sum_indiv else None),
        "co_loss": _coloss,
        "co_loss_weeks_ge2": sum(1 for v in _coloss.values() if v >= 2),
        "co_loss_weeks_all": sum(1 for v in _coloss.values() if v >= len(out_sys)),
        "weeks": len(wk_iso),
        "weeks_measured": sum(1 for iso in wk_iso
                              if sum(1 for s in out_sys if s["by_week"][iso]["in_range"]) >= 2),
    }

    base.update({"weeks": wk_iso, "systems": out_sys, "week_meta": week_meta,
                 "combo": combo, "ladder": ladder, "sync": sync,
                 "weeks_total": n_weeks_total, "truncated": len(weeks) < n_weeks_total,
                 "start": wk_iso[0], "end": span_end.isoformat()})
    return base


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# transport-agnostic API — ONE implementation, used by the HTTP server AND by
# the pywebview desktop bridge.  Nothing here knows about HTTP.
# --------------------------------------------------------------------------
def _q1(v):
    return v[0] if isinstance(v, (list, tuple)) and v else ("" if isinstance(v, (list, tuple)) else v)


def _ids_bucket_roll(query):
    """Shared `ids` / `bucket` / `roll` parsing for week|export|history.

    NB: ids are newline-separated, NOT comma-separated — Windows filenames may
    legally contain a comma (e.g. "SystemA_v3,4 version.xlsx").
    """
    raw_ids = query.get("ids") or ""
    if isinstance(raw_ids, (list, tuple)):
        raw_ids = "\n".join(str(x) for x in raw_ids)
    ids = [x.strip() for x in re.split(r"[\r\n]+", str(raw_ids)) if x.strip()]
    bucket = query.get("bucket") or CFG["bucket"]
    roll = (query.get("roll") or ("1" if CFG["roll_weekend"] else "0")) == "1"
    return ids, bucket, roll


def api_call(cmd, query=None, body=None):
    """cmd: boot|scan|news|week|export|history|load|state|hide|delete|picked|rescan|analyse|compass

    Returns a JSON-able dict.  Commands that produce raw text return
    {"ok": True, "__text__": "..."} so every transport can unwrap it.
    """
    query = {k: _q1(v) for k, v in (query or {}).items()}
    body = body or {}
    today = hk_today()
    tomorrow = hk_tomorrow()
    today_week = core.week_start_of(today, roll_weekend=False).isoformat()

    if cmd == "boot":
        return {"config": CFG, "state": STATE,
                "weeks": [d.isoformat() for d in week_list()],
                "today": today.isoformat(),
                "tomorrow": tomorrow.isoformat(),
                "this_week": today_week,
                "news_days": len(news_calendar())}

    if cmd == "scan":
        return {"rows": scan(force=bool(query.get("force")))}

    if cmd == "news":
        return {"days": news_calendar()}

    if cmd in ("week", "export"):
        try:
            start = dt.date.fromisoformat(query.get("start") or today_week)
        except ValueError:
            start = core.week_start_of(hk_today(), roll_weekend=False)
        ids, bucket, roll = _ids_bucket_roll(query)
        pay = build_payload(start, ids, bucket, roll)
        if cmd == "week":
            return pay
        fmt = query.get("fmt") or "R"
        txt = core.export_grid(pay["systems"], start, fmt=fmt)
        if pay["combo"] and len(pay["systems"]) > 1:
            c = pay["combo"]
            txt += "\n" + "\t".join(
                ["COMBO"]
                + [" ".join(core.fmt_R(ch["R"]) for ch in d["chips"]) for d in c["days"]]
                + [str(c["summary"]["n"]), "%+.2fR" % c["summary"]["net_R"],
                   "%.2fR" % c["summary"]["max_dd_R"], ""])
        return {"ok": True, "__text__": txt}

    if cmd == "history":
        ids, bucket, roll = _ids_bucket_roll(query)
        try:
            limit = int(query.get("weeks") or CFG.get("history_weeks") or 52)
        except (TypeError, ValueError):
            limit = 52
        return history_payload(ids, bucket, roll, limit, query.get("dstop"),
                               query.get("maxpos"), query.get("dhard"),
                               _as_bool(query.get("dedup")),
                               _as_bool(query.get("per_sys_dd")))

    if cmd == "load":
        out, errors = [], []
        for pth in body.get("paths", []):
            try:
                s = labelled(get_system(pth))
                out.append({k: s[k] for k in ("id", "label", "symbol", "file", "trade_count",
                                              "risk", "risk_source", "range", "live",
                                              "open_count")})
                ERRORS.pop(os.path.abspath(pth), None)
            except Exception as e:
                ERRORS[os.path.abspath(pth)] = str(e)[:160]
                errors.append({"path": pth, "error": str(e)[:200]})
        _scancache["t"] = 0
        return {"ok": True, "systems": out, "errors": errors}

    if cmd == "state":
        for k in ("labels", "live", "selected", "weights", "hidden", "dstop", "maxpos"):
            if k in body:
                STATE[k] = body[k]
        if "dedup" in body:                      # same-time de-dup tick box
            v = body["dedup"]
            STATE["dedup"] = bool(v) if not isinstance(v, str) else v.strip().lower() in ("1", "true", "yes", "on")
        if "per_sys_dd" in body:                      # Per-system-DD per-system daily DD mode
            v = body["per_sys_dd"]
            STATE["per_sys_dd"] = bool(v) if not isinstance(v, str) else v.strip().lower() in ("1", "true", "yes", "on")
        for k in ("bucket", "roll_weekend", "mode", "reports_dir", "week", "theme", "sweep_roots"):
            if k in body:
                CFG[k] = body[k]
        if CFG.get("mode") not in VALID_MODES:
            CFG["mode"] = "2"
        if CFG.get("bucket") not in ("entry", "exit"):
            CFG["bucket"] = "entry"
        if CFG.get("theme") not in VALID_THEMES:
            CFG["theme"] = "cyber"
        save_json(STATE_FILE, STATE)
        save_json(CONFIG_FILE, CFG)
        if "reports_dir" in body or "sweep_roots" in body:
            scan(force=True)
        return {"ok": True, "config": CFG, "state": STATE}


    if cmd == "browse_folder":
        which = (body or {}).get("which") or "reports"
        return {
            "ok": False,
            "error": "Native folder picker unavailable in the HTTP server. Paste a path in Settings, or start with --reports-dir /path or TSB_REPORTS_DIR=/path.",
            "which": which,
            "hint": "TSB_REPORTS_DIR or --reports-dir",
        }
    if cmd == "hide":
        want = [os.path.abspath(p) for p in body.get("paths", []) if isinstance(p, str)]
        hide = bool(body.get("hidden", True))
        hid = set(STATE.get("hidden") or [])
        for p in want:
            if hide:
                hid.add(p)
                STATE["selected"] = [x for x in STATE["selected"] if x != p]
            else:
                hid.discard(p)
        STATE["hidden"] = sorted(hid)
        save_json(STATE_FILE, STATE)
        scan(force=True)
        return {"ok": True, "hidden": len(STATE["hidden"])}

    if cmd == "delete":
        safe, bad = guard_paths(body.get("paths", []))
        # Remember the CONTENT of what he deleted: the importer sweep would
        # otherwise re-import the same report from Downloads on the next Rescan.
        try:
            _hashes = []
            for p in safe:
                try:
                    with open(p, "rb") as _fh:
                        _hashes.append(hashlib.md5(_fh.read()).hexdigest())
                except OSError:
                    pass
            if _hashes:
                keep = list(STATE.get("deleted_hashes", [])) + _hashes
                STATE["deleted_hashes"] = keep[-2000:]
                save_json(STATE_FILE, STATE)
        except Exception:
            pass
        res = to_recycle_bin(safe)
        forget(safe)
        scan(force=True)
        return {"ok": True, "recycled": res.get("recycled", 0),
                "failed": res.get("failed", []), "rejected": bad,
                "log": res.get("log", "")}

    if cmd == "picked":
        selected = body.get("selected") or body.get("paths") or []
        if body.get("preview"):
            plan = plan_picked(selected)
            if not plan.get("ok"):
                return plan
            names = [os.path.basename(p) for p in plan["reports"]]
            return {"ok": True, "preview": True, "kept": plan["kept"],
                    "move_reports": plan["move_reports"],
                    "move_files": plan["move_files"],
                    "backup": plan["backup"],
                    "names": names[:20],
                    "more": max(0, len(names) - 20)}
        return apply_picked(selected)

    if cmd == "rescan":
        rows = scan(force=True, do_import=True)
        threading.Thread(target=warm_up, daemon=True).start()
        summary = _library_summary(rows)
        imp = dict(STATE.get("last_import") or {})
        imp.update(summary)
        STATE["last_import"] = imp
        try:
            save_json(os.path.join(DATA, "import_log.json"), imp)
        except Exception:
            pass
        return {"ok": True, "import": imp,
                "library_count": summary["library_count"],
                "by_broker": summary["by_broker"],
                "missing_roots": imp.get("missing_roots") or []}

    if cmd == "analyse":
        ids, bucket, roll = _ids_bucket_roll(query)
        clock = (query.get("clock") or body.get("clock") or "hkt").strip().lower()
        if clock not in ("hkt", "server"):
            clock = "hkt"
        return lab_analysis.analyses_for_paths(ids, clock=clock)

    if cmd == "compass":
        ids, bucket, roll = _ids_bucket_roll(query)
        return lab_compass.compass_for_paths(ids)

    return {"ok": False, "error": "unknown command: %s" % cmd}


def api_upload(filename, data=None, b64=None):
    """Save a dropped file into data/uploads and parse it."""
    fname = os.path.basename(filename or "upload.bin")
    d = os.path.join(DATA, "uploads")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, fname)
    payload = base64.b64decode(b64) if b64 is not None else (data or b"")
    with open(dst, "wb") as fh:
        fh.write(payload)
    ext = os.path.splitext(fname)[1].lower()
    if ext == ".pdf":
        kind = "PDF"
        try:
            head = payload[:16]
        except Exception:
            head = b""
        # TradingView / Pine PDFs vs a printed MT5 report: we can tell them
        # apart, but neither format is a trade log the parser can score.
        return {"ok": False, "path": dst, "error":
                "Detected %s. Scoreboard reads MT5 .htm / .html / .xlsx / .csv; "
                "for TradingView / Pine, export the trade-list CSV and drop that in. "
                "The PDF was saved but is not loaded as a backtest result." % kind}
    try:
        s = labelled(get_system(dst))
        return {"ok": True, "system": {k: s[k] for k in (
            "id", "label", "symbol", "file", "trade_count", "risk", "risk_source",
            "range", "live", "open_count")}}
    except Exception as e:
        ERRORS[os.path.abspath(dst)] = str(e)[:160]
        return {"ok": False, "path": dst, "error": str(e)[:200]}


MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png"}


class Handler(BaseHTTPRequestHandler):
    server_version = "TradeScoreboard/1.0"

    def log_message(self, fmt, *a):  # quiet
        if os.environ.get("TS_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % a))

    # ---------------------------------------------------------------- helpers
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    # ------------------------------------------------------------------- GET
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path

        if p.startswith("/api/"):
            return self._api(p[len("/api/"):], q, None)

        if p in ("/", "/index.html"):
            p = "/index.html"
        fp = os.path.normpath(os.path.join(STATIC, p.lstrip("/")))
        if not fp.startswith(STATIC) or not os.path.isfile(fp):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        with open(fp, "rb") as fh:
            data = fh.read()
        self._send(200, data, MIME.get(os.path.splitext(fp)[1].lower(), "application/octet-stream"))

    def _api(self, cmd, query, body):
        """Thin HTTP shim over the transport-agnostic api_call()."""
        try:
            res = api_call(cmd, query, body)
        except Exception as e:
            return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)
        if isinstance(res, dict) and "__text__" in res:
            return self._send(200, res["__text__"], "text/plain; charset=utf-8")
        return self._json(res)

    # ------------------------------------------------------------------ POST
    def do_POST(self):
        u = urlparse(self.path)
        try:
            if u.path.startswith("/api/upload/"):
                fname = os.path.basename(unquote(u.path[len("/api/upload/"):]))
                return self._json(api_upload(fname, data=self._body()))
            body = json.loads(self._body() or b"{}")
            return self._api(u.path[len("/api/"):] if u.path.startswith("/api/") else "",
                             None, body)
        except Exception as e:
            return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)


def free_port(pref):
    for p in [pref] + list(range(pref + 1, pref + 20)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return pref


def write_pidfile(port):
    """Record our own PID + port so a restart kills exactly this process."""
    try:
        with open(os.path.join(DATA, "server_%d.pid" % port), "w") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass


def main():
    _apply_runtime_reports_dir()
    port = free_port(int(CFG.get("port", 8777)))
    write_pidfile(port)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    print("=" * 62)
    print("  TRADE SCOREBOARD  ->  %s" % url)
    print("  reports folder      :  %s" % CFG["reports_dir"])
    print("  red-news calendar   :  %s" % ((os.path.join(CFG.get("vault") or "", CFG.get("news_file") or "") if CFG.get("vault") else "(optional)")) )
    print("  (close this window to stop the app)")
    print("=" * 62)
    threading.Thread(target=warm_up, daemon=True).start()
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
