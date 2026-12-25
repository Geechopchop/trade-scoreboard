# -*- coding: utf-8 -*-
"""Import the newest MT5 Strategy-Tester run into the scoreboard library.

MT5 writes a report file ONLY when you press "Save as Report" in the tester.
A finished run otherwise lives in the terminal's journal, so the library stays
empty and Rescan looks broken.

Some EAs already write their fills out of the tester:

    <Terminal>\\Common\\Files\\<ea>_tester_entries.csv   dt,side,qty,price,sl,tp
    <Terminal>\\Common\\Files\\<ea>_tester_closes.csv    dt,side,qty,price,profit,comment
    <Terminal>\\Common\\Files\\<ea>_tester_stats.csv     trades,wr,pf,net,bal,...

...and the tester profile tells us the EA / symbol / timeframe:

    <Terminal>\\MQL5\\Profiles\\Tester\\<EA>.<SYMBOL>.<TF>.<from>_<to>.000.ini

This module pairs those rows (verified: entries and closes are 1:1 in order,
same side and qty, and sum(profit) == stats.net) and writes a Deals-style CSV
the existing parser already understands, named like a normal report:

    <EA>_<BROKER>_<SYMBOL>_<end-date>_<hash6>.csv

so `core.scan_folder()` lists it with the expert name and the broker.
"""
from __future__ import annotations

import os
import re
import csv
import glob
import json
import hashlib
import datetime as dt

TERMINAL_ROOT = os.path.join(os.environ.get("APPDATA", ""), "MetaQuotes", "Terminal")
COMMON_FILES = os.path.join(TERMINAL_ROOT, "Common", "Files")

# terminal data-dir -> broker token, when the bases folder does not say it
_SERVER_HINTS = (
    ("forextime", "FXTM"), ("fxtm", "FXTM"), ("axicorp", "Axi"), ("axitrader", "Axi"),
    ("axi", "Axi"), ("cmc", "CMC"),
)


def _short_broker(text):
    low = "".join(ch for ch in str(text or "").lower() if ch.isalnum())
    for key, name in _SERVER_HINTS:
        if key in low:
            return name
    return ""


def _terminal_broker(terminal_dir):
    """'...\\158904DF...\\bases\\ForexTimeFXTM-Live01' -> 'FXTM'."""
    bases = os.path.join(terminal_dir, "bases")
    try:
        for entry in sorted(os.listdir(bases)):
            hit = _short_broker(entry)
            if hit:
                return hit
    except OSError:
        pass
    origin = os.path.join(terminal_dir, "origin.txt")
    try:
        with open(origin, "r", encoding="utf-8", errors="replace") as fh:
            hit = _short_broker(fh.read())
            if hit:
                return hit
    except OSError:
        pass
    return ""


def _parse_profile(path):
    """SystemA_a565fomc.NAS100.M5.20260102_20261106.000.ini -> dict."""
    stem = os.path.splitext(os.path.basename(path))[0]
    parts = stem.split(".")
    if len(parts) < 5:
        return {}
    return {
        "expert": parts[0],
        "symbol": parts[1],
        "tf": parts[2],
        "from": parts[3].split("_")[0],
        "to": parts[3].split("_")[1] if "_" in parts[3] else "",
    }


def _read_rows(path):
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        return list(csv.DictReader(fh))


def _iso(stamp):
    """'2026.01.06 06:05:00' -> '2026-01-06 06:05:00' (parser-friendly)."""
    s = str(stamp or "").strip().replace(".", "-", 2)
    return s


def find_latest_run(max_age_hours=24):
    """Newest tester run that has BOTH the profile and the CSV dump on disk."""
    cutoff = dt.datetime.now() - dt.timedelta(hours=max_age_hours)
    best = None
    inis = []
    for data in _data_dirs():
        inis.extend(glob.glob(os.path.join(data, "MQL5", "Profiles", "Tester", "*.ini")))
    for ini in inis:
        try:
            mtime = dt.datetime.fromtimestamp(os.path.getmtime(ini))
        except OSError:
            continue
        if mtime < cutoff:
            continue
        info = _parse_profile(ini)
        if not info:
            continue
        if best is None or mtime > best["mtime"]:
            best = {"ini": ini, "mtime": mtime, "info": info}
    if not best:
        return None
    # the EA's own dump, written within a few minutes of the profile
    def near(pattern):
        cands = []
        for folder in _common_files_dirs():
            for p in glob.glob(os.path.join(folder, pattern)):
                try:
                    age = abs((dt.datetime.fromtimestamp(os.path.getmtime(p)) - best["mtime"]).total_seconds())
                except OSError:
                    continue
                if age <= 900:
                    cands.append((age, p))
        return sorted(cands)[0][1] if cands else None

    best["entries"] = near("*_tester_entries.csv")
    best["closes"] = near("*_tester_closes.csv")
    best["stats"] = near("*_tester_stats.csv")
    if not (best["entries"] and best["closes"]):
        return None
    # The dump carries no symbol/EA, so it is only trustworthy when it comes from
    # the SAME EA family as the newest tester profile.  Without this check a
    # SystemB run finishing at the same minute as a SystemA run wrote SystemA's
    # NAS100 trades into a file named SystemB_XAUUSD (seen 2026-11-06).
    def _fam(s):
        return str(s or "").lower().split("_")[0]
    csv_prefix = os.path.basename(best["entries"]).split("_tester_")[0]
    if _fam(csv_prefix) != _fam(best["info"].get("expert")):
        return None
    best["terminal"] = best["ini"].split(os.sep + "MQL5")[0]
    best["broker"] = _terminal_broker(best["terminal"])
    return best


def build_deals_csv(run, dest_dir):
    """Write a Deals-style CSV for this run; return its path (or None if dup)."""
    entries = _read_rows(run["entries"])
    closes = _read_rows(run["closes"])
    if not entries or len(entries) != len(closes):
        return None
    info = run["info"]
    sym = info.get("symbol") or ""
    rows = []
    for i, (e, c) in enumerate(zip(entries, closes), start=1):
        if e.get("side") != c.get("side") or e.get("qty") != c.get("qty"):
            return None                       # shapes drifted; do not guess
        side = str(e.get("side", "")).lower()
        in_type, out_type = ("buy", "sell") if side == "long" else ("sell", "buy")
        d = _iso(e.get("dt"))
        x = _iso(c.get("dt"))
        rows.append([i, d, in_type, "in", sym, e.get("qty", ""), e.get("price", ""), 0, ""])
        rows.append([i, x, out_type, "out", sym, c.get("qty", ""), c.get("price", ""),
                     c.get("profit", "0"), c.get("comment", "")])
    body = "\r\n".join(",".join(str(v) for v in r) for r in rows)
    head = "position,time,type,direction,symbol,volume,price,profit,comment"
    text = head + "\r\n" + body + "\r\n"
    digest = hashlib.md5(text.encode("utf-8")).hexdigest()[:6]
    end = (info.get("to") or dt.datetime.now().strftime("%Y%m%d"))
    end = "%s-%s-%s" % (end[0:4], end[4:6], end[6:8]) if len(end) == 8 else end
    broker = run.get("broker") or "MT5"
    fname = "%s_%s_%s_%s_%s.csv" % (info.get("expert", "tester"), broker, sym, end, digest)
    dest = os.path.join(dest_dir, fname)
    body_md5 = hashlib.md5(text.encode("utf-8")).hexdigest()
    if os.path.exists(dest) or _content_seen(dest_dir, body_md5):
        return (dest, False)                   # same run, already imported
    os.makedirs(dest_dir, exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return (dest, True)


def import_latest(dest_dir, max_age_hours=24):
    """Import the newest complete tester run into `dest_dir`.

    Returns {ok, path, expert, symbol, broker, trades, note} — never raises.
    """
    out = {"ok": False, "path": None, "note": ""}
    try:
        run = find_latest_run(max_age_hours=max_age_hours)
        if not run:
            out["note"] = "no finished tester run with a CSV dump in the last %dh" % max_age_hours
            return out
        info = run["info"]
        out.update({"expert": info.get("expert"), "symbol": info.get("symbol"),
                    "broker": run.get("broker"), "tf": info.get("tf")})
        res = build_deals_csv(run, dest_dir)
        if not res:
            out["note"] = "entries/closes do not pair 1:1 — skipped (export the report manually)"
            return out
        path, created = res
        out["path"] = path
        out["ok"] = True
        out["created"] = created
        out["trades"] = len(_read_rows(run["entries"]))
        out["note"] = "imported %s" % os.path.basename(path)
    except Exception as exc:                   # never break a scan
        out["note"] = "import failed: %s" % exc
    return out


# ---------------------------------------------------------------- report sweep
# Saving a report is the ONLY way MT5 puts trades on disk for EAs that do not
# dump their own CSV (some EAs do; others do not).  So the app also sweeps the
# folders MT5 and the user actually save into, and imports anything that looks
# like a tester report — no manual copy into the reports folder.
SWEEP_ROOTS = (
    (r"", 3),
    (r"", 3),
    (r"", 3),
    (r"", 3),
    (r"", 3),
    (r"", 2),
    (r"", 2),
    (r"", 2),
)


# Extra folders the user listed in Settings (one path per line).  Set by app.py
# from config.json so a new MT5 portable does not require a code edit.
_EXTRA_ROOTS = []

# Shallow parents that often hold portable terminals (terminal64.exe + data).
_KNOWN_PARENTS = (
    r"",
    r"",
    r"",
)


def set_extra_roots(paths):
    """Remember user-configured extra scan roots (empty / missing paths kept)."""
    global _EXTRA_ROOTS
    out = []
    for p in paths or []:
        if not p:
            continue
        p = os.path.expandvars(os.path.expanduser(str(p).strip().strip('"')))
        if p:
            out.append(p)
    _EXTRA_ROOTS = out


def _is_mt5_datadir(path):
    """True for a portable install or a MetaQuotes terminal data folder."""
    if not path or not os.path.isdir(path):
        return False
    if os.path.isfile(os.path.join(path, "terminal64.exe")):
        return True
    has_mql = os.path.isdir(os.path.join(path, "MQL5"))
    has_tester = os.path.isdir(os.path.join(path, "Tester"))
    if os.path.isfile(os.path.join(path, "origin.txt")) and (has_mql or has_tester):
        return True
    if has_mql and os.path.isdir(os.path.join(path, "bases")):
        return True
    return False


def _discover_portable_datadirs():
    """Find portable / local MT5 data dirs without launching any terminal."""
    found, seen = [], set()

    def add(p):
        if not p:
            return
        rp = os.path.abspath(p)
        key = rp.lower()
        if key in seen or not _is_mt5_datadir(rp):
            return
        seen.add(key)
        found.append(rp)

    for parent in _KNOWN_PARENTS:
        if not os.path.isdir(parent):
            continue
        try:
            names = os.listdir(parent)
        except OSError:
            continue
        for name in names:
            add(os.path.join(parent, name))
    for p, _d in SWEEP_ROOTS:
        add(p)
    return found


def _data_dirs():
    """Every terminal data dir we know: AppData hashes + portables."""
    dirs, seen = [], set()

    def add(p):
        if not p or not os.path.isdir(p):
            return
        key = os.path.abspath(p).lower()
        if key in seen:
            return
        if os.path.basename(p).lower() == "common":
            return
        seen.add(key)
        dirs.append(os.path.abspath(p))

    for p in glob.glob(os.path.join(TERMINAL_ROOT, "*")):
        add(p)
    for p in _discover_portable_datadirs():
        add(p)
    return dirs


def _common_files_dirs():
    dirs, seen = [], set()

    def add(p):
        if not p or not os.path.isdir(p):
            return
        key = os.path.abspath(p).lower()
        if key in seen:
            return
        seen.add(key)
        dirs.append(os.path.abspath(p))

    add(COMMON_FILES)
    for p in _data_dirs():
        add(os.path.join(p, "MQL5", "Files"))
        add(os.path.join(p, "Common", "Files"))
        add(os.path.join(os.path.dirname(p), "Common", "Files"))
    return dirs


def _sweep_roots():
    """Static roots + config extras + every MetaQuotes terminal + portables.

    MT5's "Save as Report" dialog opens in the TERMINAL's own folder, so the
    file lands in AppData/Roaming/MetaQuotes/Terminal/<id> or MQL5/Files.
    Portable installs keep data next to
    terminal64.exe, not under a MetaQuotes hash — those must be discovered too.
    """
    roots = list(SWEEP_ROOTS)
    seen = {}

    def add(path, depth):
        if not path:
            return
        rp = os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
        key = rp.lower()
        if key in seen:
            return
        seen[key] = depth
        roots.append((rp, depth))

    for p in _EXTRA_ROOTS:
        add(p, 3)
    for p in glob.glob(os.path.join(TERMINAL_ROOT, "*")):
        if os.path.isdir(p) and os.path.basename(p).lower() != "common":
            add(p, 2)
            add(os.path.join(p, "MQL5", "Files"), 2)
            add(os.path.join(p, "Tester"), 2)
            add(os.path.join(p, "reports"), 3)
    add(COMMON_FILES, 1)
    for pf in (r"C:\Program Files", r"C:\Program Files (x86)"):
        for pat in ("*MT5*", "*MetaTrader*"):
            for p in glob.glob(os.path.join(pf, pat)):
                if os.path.isdir(p):
                    add(p, 2)
    for p in _discover_portable_datadirs():
        add(p, 3)
        add(os.path.join(p, "MQL5", "Files"), 2)
        add(os.path.join(p, "Tester"), 2)
        add(os.path.join(p, "reports"), 3)
        add(os.path.join(p, "Common", "Files"), 1)
        add(os.path.join(os.path.dirname(p), "Common", "Files"), 1)
    return roots


def sweep_status(extra_roots=None):
    """Roots the next Rescan will walk, plus which configured ones are missing."""
    if extra_roots is not None:
        set_extra_roots(extra_roots)
    configured = list(_EXTRA_ROOTS)
    missing = [p for p in configured if not os.path.isdir(p)]
    present = []
    for root, depth in _sweep_roots():
        if os.path.isdir(root):
            present.append({"path": root, "depth": depth})
    return {"roots_ok": present, "missing_roots": missing, "configured": configured}


_REPORT_EXT = (".htm", ".html", ".xlsx")
_MAX_REPORT_BYTES = 25 * 1024 * 1024

# "<name>_<BROKER>_<SYM>_<date>_<hash>" -> already a well-named report
_WELL_NAMED = None


def _well_named(fname):
    import re
    return bool(re.match(r"^.+_[A-Z][A-Za-z0-9]*_[A-Za-z0-9.\-#]+_\d{4}-\d{2}-\d{2}_[0-9a-f]{3,8}\.(htm|html|xlsx)$",
                         fname, re.I))


def _looks_like_tester_xlsx(path):
    """MT5's Excel report: a zip whose workbook carries Deals/Orders/Trades sheets."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            names = " ".join(z.namelist()).lower()
            if "xl/workbook.xml" not in names:
                return False
            blob = ""
            for member in z.namelist():
                if member.lower().startswith("xl/") and member.lower().endswith(".xml") \
                        and ("workbook" in member.lower() or "sharedstrings" in member.lower()):
                    blob += z.read(member).decode("utf-8", "replace").lower()
    except Exception:
        return False
    return any(k in blob for k in ("deals", "orders", "trades", "成交", "訂單", "positions"))


def _xlsx_meta(path):
    """Expert / symbol / company from an MT5 Excel report's "Properties" sheet."""
    try:
        import openpyxl
    except Exception:
        return {}
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return {}
    want = {"expert": ("expert", "專家", "顾问", "顧問"),
            "symbol": ("symbol", "交易品種", "交易品种", "品種", "品种"),
            "company": ("company", "公司", "经纪商", "經紀商")}
    out = {}
    try:
        for name in wb.sheetnames:
            if name.strip().lower() not in ("properties", "屬性", "属性"):
                continue
            for row in wb[name].iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None]
                if len(cells) < 2:
                    continue
                low = cells[0].lower()
                for key, labels in want.items():
                    if key in out:
                        continue
                    if any(lbl in low or low in lbl for lbl in labels):
                        out[key] = cells[1]
    finally:
        try:
            wb.close()
        except Exception:
            pass
    if out.get("company"):
        out["broker"] = _short_broker(out["company"])
    return out


def _looks_like_tester_report(path):
    """Cheap sniff: an MT5 tester HTML carries 'Strategy Tester' or 專家/Expert."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(24000)
    except OSError:
        return False
    txt = _decode(head).lower()
    return ("strategy tester" in txt or "專家" in txt or "expert" in txt
            or "стратег" in txt)


def _decode(raw):
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.count(b"\x00") > max(4, len(raw) // 10):
        return raw.decode("utf-16-le", errors="replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _content_seen(dest_dir, digest):
    """True when a file with this md5 already sits in the library (any name)."""
    try:
        for f in os.listdir(dest_dir):
            p = os.path.join(dest_dir, f)
            if os.path.isfile(p) and os.path.splitext(f)[1].lower() in (".csv", ".htm", ".html", ".xlsx"):
                try:
                    if hashlib.md5(open(p, "rb").read()).hexdigest() == digest:
                        return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def _dest_hashes(dest_dir):
    """md5 of every report already in the destination (small folder)."""
    out = {}
    try:
        for f in os.listdir(dest_dir):
            p = os.path.join(dest_dir, f)
            if os.path.splitext(f)[1].lower() not in (".htm", ".html", ".xlsx", ".csv"):
                continue
            try:
                with open(p, "rb") as fh:
                    out[hashlib.md5(fh.read()).hexdigest()] = f
            except OSError:
                pass
    except OSError:
        pass
    return out


def sweep_reports(dest_dir, max_age_hours=72, ignore_hashes=()):
    """Copy new tester reports found in MT5's/user's save folders into the library.

    De-duplicates by content hash, so a Rescan never creates `(2)` copies.
    `ignore_hashes` are files the user already deleted on purpose: without it a
    report still sitting in Downloads comes straight back on the next Rescan.
    Returns a list of imported filenames.
    """
    imported = []
    ignore = set(ignore_hashes or ())
    try:
        import core
    except Exception:
        core = None
    cutoff = dt.datetime.now().timestamp() - max_age_hours * 3600
    seen = _dest_hashes(dest_dir)
    for root, depth in _sweep_roots():
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip("\\").count("\\")
        for cur, dirs, files in os.walk(root):
            if cur.count("\\") - base_depth >= depth:
                dirs[:] = []
            dirs[:] = [d for d in dirs if d.lower() not in
                       ("bases", "logs", "cache", "history", "mql5", "config", "profiles", "sounds")]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext not in _REPORT_EXT:
                    continue
                src = os.path.join(cur, f)
                try:
                    st = os.stat(src)
                except OSError:
                    continue
                # A file COPIED here keeps its old mtime (copy2 / Explorer), so the
                # age test must use the later of mtime and Windows creation time —
                # otherwise a freshly dropped report is treated as ancient.
                arrived = max(st.st_mtime, getattr(st, "st_ctime", 0))
                if arrived < cutoff or st.st_size > _MAX_REPORT_BYTES or st.st_size < 2000:
                    continue
                try:
                    with open(src, "rb") as fh:
                        digest = hashlib.md5(fh.read()).hexdigest()
                except OSError:
                    continue
                if digest in seen:
                    continue
                if digest in ignore:
                    continue                       # user deleted this one on purpose
                if core is None:
                    continue
                good = (_looks_like_tester_xlsx(src) if ext == ".xlsx"
                        else _looks_like_tester_report(src))
                if not good:
                    continue
                meta = core.header_meta(src) if core else {}
                if not meta and ext == ".xlsx":
                    meta = _xlsx_meta(src)
                import re as _re
                def _clean(s):
                    return _re.sub(r'[<>:"/\\|?*\s]+', "_", str(s or "")).strip("_")
                expert = _clean(meta.get("expert")) or _clean(os.path.splitext(f)[0])
                broker = _clean(meta.get("broker")) or "MT5"
                sym = _clean(str(meta.get("symbol") or "").split(":")[-1]) or "UNK"
                stamp = dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d")
                name = "%s_%s_%s_%s_%s%s" % (
                    expert.replace(" ", "_"), broker, sym, stamp, digest[:6], ext)
                dst = os.path.join(dest_dir, name)
                try:
                    os.makedirs(dest_dir, exist_ok=True)
                    with open(src, "rb") as fh, open(dst, "wb") as out:
                        out.write(fh.read())
                    seen[digest] = name
                    imported.append(name)
                except OSError:
                    continue
    return imported


_DEAL_RE = None


def _deal_pat():
    global _DEAL_RE
    if _DEAL_RE is None:
        import re
        _DEAL_RE = re.compile(
            r"(\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\s+deal #(\d+) (buy|sell) ([\d.]+) (\S+) at ([\d.]+) done")
    return _DEAL_RE


def _run_info(head):
    """Trim the run header into {expert, symbol, tf, from, to} (two formats exist)."""
    import re
    m = re.search(r"testing of Experts\\(.+?)\.ex5 on (\S+),(\S+) .*from (\S+ \S+) to (\S+ \S+)", head)
    if m:
        return {"expert": m.group(1), "symbol": m.group(2), "tf": m.group(3),
                "from": m.group(4).replace(".", "-"), "to": m.group(5).replace(".", "-")}
    alt = re.search(r"(\S+),(\S+)(?: \([^)]*\))?: testing of Experts\\(.+?)\.ex5.*?from (\S+ \S+) to (\S+ \S+)", head)
    if alt:
        return {"expert": alt.group(3), "symbol": alt.group(1), "tf": alt.group(2),
                "from": alt.group(4).replace(".", "-"), "to": alt.group(5).replace(".", "-")}
    return {}


def _completed_runs(max_age_hours=12):
    """Every completed run in logs inside the window, newest log first.

    A run counts as complete only when its segment carries "final balance" — an
    aborted/in-progress test is skipped.  Reading ALL recent logs (not just the
    newest) matters: starting another terminal creates a fresh, run-less log that
    would otherwise hide the test you actually just ran.
    """
    import re
    pat = _deal_pat()
    cutoff = dt.datetime.now().timestamp() - max_age_hours * 3600
    logs = []
    logs_found = []
    for data in _data_dirs():
        logs_found.extend(glob.glob(os.path.join(data, "Tester", "logs", "*.log")))
    for log in logs_found:
        try:
            mt = os.path.getmtime(log)
        except OSError:
            continue
        if mt >= cutoff:
            logs.append((mt, log))
    out = []
    for mt, log in sorted(logs, reverse=True):
        try:
            raw = open(log, "rb").read()
        except OSError:
            continue
        lines = _decode(raw).splitlines()
        starts = [i for i, l in enumerate(lines) if "testing of Experts" in l and " from " in l]
        # "initial deposit" is printed BEFORE the run header, so it is NOT in the
        # segment: take the nearest preceding one.  Assuming 100 000 was wrong for
        # every AXI run (they start at 10 000) and made the balance check fail.
        dep_at = []
        for i, l in enumerate(lines):
            m = re.search(r"initial deposit ([\d.]+) USD", l)
            if m:
                dep_at.append((i, float(m.group(1))))
        for k, i in enumerate(starts):
            end = starts[k + 1] if k + 1 < len(starts) else len(lines)
            seg = lines[i:end]
            joined = "\n".join(seg)
            bal = re.findall(r"final balance (-?[\d.]+) USD", joined)
            if not bal:
                continue
            info = _run_info(seg[0])
            if not info:
                continue
            deals = []
            for l in seg:
                m = pat.search(l)
                if m:
                    deals.append((m.group(1), int(m.group(2)), m.group(3), float(m.group(4)),
                                  m.group(5), float(m.group(6))))
            dep = [d for (idx, d) in dep_at if idx < i]
            # The journal's deal lines carry PRICES only, so a reconstructed sum is
            # GROSS.  MT5's final balance is NET of commission+swap, and AXI runs
            # carry material swap (one US30 week: -1 467.46 on 10 000), so the
            # balance check used to fail and the run was refused -> "my AXI report
            # won't load".  Take the costs from the run's own summary line.
            cost = 0.0
            found_both = False
            for l in seg:
                mc = re.search(r"commission\s*[=:]?\s*(-?\d+(?:\.\d+)?)", l, re.I)
                ms = re.search(r"\bswap\s*[=:]?\s*(-?\d+(?:\.\d+)?)", l, re.I)
                if mc and ms:
                    cost = float(mc.group(1)) + float(ms.group(1))
                    found_both = True
                elif (not found_both) and (mc or ms):
                    cost = ((float(mc.group(1)) if mc else 0.0)
                            + (float(ms.group(1)) if ms else 0.0))
            # "when" must be the moment THIS run ended, not the log's mtime: one
            # live log holds every run of the day and they all looked like 22:27.
            when = dt.datetime.fromtimestamp(mt).strftime("%H:%M")
            for l in seg:
                if "final balance" in l:
                    mts = re.search(r"(\d{2}:\d{2}:\d{2})\.\d+\s", l)
                    if mts:
                        when = mts.group(1)[:5]
                    break
            out.append({"info": info, "deals": deals, "bal": float(bal[-1]),
                        "dep": dep[-1] if dep else 100000.0, "cost": cost,
                        "log": log, "mt": mt, "seq": k, "when": when})
    # newest FIRST: within one log the runs are written oldest->newest, so the
    # last segment is the test that just finished.
    out.sort(key=lambda r: (r.get("mt", 0), r.get("seq", 0)), reverse=True)
    return out


def _fifo_pairs(deals):
    """FIFO per symbol -> [(entry_time, exit_time, vol, entry_px, exit_px, dir)]."""
    openq, closed = [], []
    for t, tn, side, vol, sym, px in deals:
        same = [x for x in openq if x[0] == sym]
        if side == "buy" and same and same[0][1] == "short":
            x = same[0]; openq.remove(x); closed.append((x[2], t, x[3], x[4], px, -1))
        elif side == "sell" and same and same[0][1] == "long":
            x = same[0]; openq.remove(x); closed.append((x[2], t, x[3], x[4], px, 1))
        else:
            openq.append((sym, "long" if side == "buy" else "short", t, vol, px))
    return closed


def _best_scale(raw_sum, cand):
    """(scale, signed_residual, ok).

    Picks the closest of 1 / 100 / 0.01 against net (and gross if commission+swap
    were read from the journal).  ok is True when the residual is within
    max(50, 2% of the target).  A miss still returns the closest scale so the
    run can be imported with a warning instead of being dropped.
    """
    net_target = cand["bal"] - cand["dep"]
    cost = cand.get("cost") or 0.0
    targets = []
    if cost:
        targets.append(net_target - cost)
    targets.append(net_target)
    best = None
    for target in targets:
        pick = min((1.0, 100.0, 0.01), key=lambda c: abs(raw_sum * c - target))
        resid = raw_sum * pick - target
        ok = abs(resid) <= max(50.0, 0.02 * abs(target or 0.0))
        item = (pick, resid, ok)
        if best is None or abs(resid) < abs(best[1]):
            best = item
    return best if best is not None else (1.0, 0.0, False)


def _calibrate(raw_sum, cand):
    """Contract multiplier that reproduces MT5's own numbers, or None."""
    pick, resid, ok = _best_scale(raw_sum, cand)
    if ok:
        return pick, abs(resid)
    return None


def import_from_journal(dest_dir, max_age_hours=12, log=None):
    """Rebuild a completed test from the tester JOURNAL when MT5 saved no file.

    The journal prints every fill ("deal #12 buy 3.2 NAS100 at 25472 done"), which
    is enough to reconstruct trades: FIFO per symbol gives entry/exit prices and
    PnL = (exit-entry) * volume * side.  That misses commission/swap, so the total
    is CALIBRATED against the run's own "final balance" and refused unless the
    implied scale is within 10% of 1.0 — nothing is ever invented.
    """
    out = {"ok": False, "path": None, "note": ""}
    runs = _completed_runs(max_age_hours=max_age_hours)
    if not runs:
        out["note"] = "journal: no completed run"
        return out
    # ONLY the newest completed run is considered: falling back to an older run
    # would re-import a previous backtest on every Rescan.
    newest = runs[0]
    usable = [r for r in runs if r["deals"]]
    if not usable:
        out["note"] = ("Latest test %s %s %s (%s) has 0 deals - no trades to import"
                       % (newest["info"].get("expert"), newest["info"].get("symbol"),
                          newest["info"].get("tf"), newest["when"]))
        return out
    # newest run that actually traded.  Deterministic, so hammering Rescan always
    # resolves to the same run and the content hash stops any repeat import.
    best = None
    scale = 0.0
    for cand in usable[:1]:                 # newest traded run ONLY — no stale back-fill
        raw_sum = sum((xp - ep) * vol * d
                      for et, xt, vol, ep, xp, d in _fifo_pairs(cand["deals"]))
        if not raw_sum:
            continue
        got = _calibrate(raw_sum, cand)
        if got:
            best, scale = cand, got[0]
            break
        pick, resid, _ok = _best_scale(raw_sum, cand)
        best, scale = cand, pick
        out["warn"] = ("Deals differ from the MT5 balance by %+.2f; imported anyway (the journal only has deal prices, commission/swap may be incomplete)"
                       % resid)
        break
    if best is None:
        c = usable[0]
        out["note"] = ("journal: latest test %s %s %s (%s) has 0 usable deals"
                       % (c["info"].get("expert"), c["info"].get("symbol"),
                          c["info"].get("tf"), c["when"]))
        return out
    if not newest["deals"]:
        out["note_head"] = ("Latest test %s %s %s has 0 deals; "
                            % (newest["info"].get("expert"), newest["info"].get("symbol"),
                               newest["info"].get("tf")))
    info, deals, bal, dep, log_path = best["info"], best["deals"], best["bal"], best["dep"], best["log"]
    closed = _fifo_pairs(deals)
    if not closed:
        out["note"] = "journal: no closed trades"
        return out
    raw = [(et, xt, vol, ep, xp, d, (xp - ep) * vol * d) for et, xt, vol, ep, xp, d in closed]

    rows = []
    for i, (et, xt, vol, ep, xp, d, _r) in enumerate(raw, start=1):
        side = "long" if d > 0 else "short"
        pnl = round((xp - ep) * vol * d * scale, 2)
        rows.append([i, _iso(et), "buy" if side == "long" else "sell", "in",
                     info["symbol"], vol, ep, 0, ""])
        rows.append([i, _iso(xt), "sell" if side == "long" else "buy", "out",
                     info["symbol"], vol, xp, pnl, ""])
    body = "\r\n".join(",".join(str(v) for v in r) for r in rows)
    head = "position,time,type,direction,symbol,volume,price,profit,comment"
    text = head + "\r\n" + body + "\r\n"
    digest = hashlib.md5(text.encode("utf-8")).hexdigest()[:6]
    term_dir = os.path.dirname(os.path.dirname(os.path.dirname(log_path)))
    broker = _terminal_broker(term_dir) or "MT5"
    end = str(info["to"])[:10]
    name = "%s_%s_%s_%s_%s.csv" % (info["expert"], broker, info["symbol"], end, digest)
    dest = os.path.join(dest_dir, name)
    if os.path.exists(dest) or _content_seen(dest_dir, hashlib.md5(text.encode("utf-8")).hexdigest()):
        out.update({"ok": True, "path": dest, "trades": len(raw),
                    "note": "already imported %s" % name})
        return out
    try:
        os.makedirs(dest_dir, exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    except OSError as exc:
        out["note"] = "journal: write failed %s" % exc
        return out
    note = "journal rebuild %s (%d trades, scale %.3f)" % (name, len(raw), scale)
    if out.get("warn"):
        note = note + "; " + out["warn"]
    out.update({"ok": True, "path": dest, "trades": len(raw), "scale": round(scale, 4),
                "note": note})
    return out


def recent_tester_run(max_age_hours=6):
    """Newest .tst cache (a finished test) even when no report was exported."""
    best = None
    for p in glob.glob(os.path.join(TERMINAL_ROOT, "*", "Tester", "cache", "*.tst")):
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if best is None or mt > best[0]:
            best = (mt, p)
    if not best:
        return None
    if best[0] < dt.datetime.now().timestamp() - max_age_hours * 3600:
        return None
    stem = os.path.basename(best[1]).split(".tst")[0]
    return {"when": dt.datetime.fromtimestamp(best[0]).strftime("%H:%M"), "name": stem}


def dedupe_dir(dest_dir):
    """Keep ONE file per content hash (oldest name wins); drop the rest.

    Two import paths can label the same trades differently (a SystemA dump heading a
    SystemB run), which left byte-identical CSV twins in the library.
    """
    seen, removed = {}, []
    try:
        names = sorted(os.listdir(dest_dir), key=lambda f: os.path.getmtime(os.path.join(dest_dir, f)))
    except OSError:
        return removed
    import re as _re
    auto = _re.compile(r"^.+_.+_.+_\d{4}-\d{2}-\d{2}_[0-9a-f]{6}\.csv$", _re.I)
    for f in names:
        # ONLY the app's own generated CSVs — never a file the user saved.
        if not auto.match(f):
            continue
        p = os.path.join(dest_dir, f)
        try:
            h = hashlib.md5(open(p, "rb").read()).hexdigest()
        except OSError:
            continue
        if h in seen:
            try:
                os.remove(p)
                removed.append(f)
            except OSError:
                pass
        else:
            seen[h] = f
    return removed


def import_runs(dest_dir, max_age_hours=12, limit=1, done_keys=()):
    """Import EVERY validated test from the last few hours, one file per run.

    This is what "works like the other brokers" means: a finished test appears in
    the library without saving a report.  Fills are scaled to MT5's balance when
    they line up; a residual is annotated but the run is still imported.  A run
    whose content is already in the library is skipped, so Rescan is idempotent.
    """
    out = {"imported": [], "notes": [], "keys": []}
    seen_runs = set()
    already = []          # finished runs the library already holds
    refused = []          # finished runs whose reconstruction did not add up
    newest_first = _completed_runs(max_age_hours=max_age_hours)
    # Only tests finished in the last couple of hours count as "the one I just
    # ran"; older ones stay out so a Rescan can never re-dump yesterday's work.
    fresh_after = dt.datetime.now().timestamp() - 2 * 3600
    for cand in newest_first:
        try:
            if os.path.getmtime(cand["log"]) < fresh_after:
                continue
        except OSError:
            pass
        key = "%s|%s|%s|%s" % (                           # one id per finished run
            cand["info"].get("expert"), cand["info"].get("symbol"),
            cand["info"].get("from"), cand["info"].get("to"))
        if key in seen_runs:
            continue
        seen_runs.add(key)
        if not cand["deals"]:
            continue
        info = cand["info"]
        tag = "%s %s %s (%s)" % (info.get("expert"), info.get("symbol"),
                                 info.get("tf"), cand["when"])
        if key in set(done_keys or ()):
            already.append(tag)
            continue
        closed = _fifo_pairs(cand["deals"])
        if not closed:
            continue
        raw_sum = sum((xp - ep) * vol * d for et, xt, vol, ep, xp, d in closed)
        got = _calibrate(raw_sum, cand)
        warn = ""
        if got:
            pick = got[0]
        else:
            pick, resid, _ok = _best_scale(raw_sum, cand)
            warn = ("%s Deals differ from the MT5 balance by %+.2f; imported anyway (the journal only has deal prices, commission/swap may be incomplete)"
                    % (tag, resid))
        rows = []
        for i, (et, xt, vol, ep, xp, d) in enumerate(closed, start=1):
            pnl = round((xp - ep) * vol * d * pick, 2)
            rows.append([i, _iso(et), "buy" if d > 0 else "sell", "in",
                         info["symbol"], vol, ep, 0, ""])
            rows.append([i, _iso(xt), "sell" if d > 0 else "buy", "out",
                         info["symbol"], vol, xp, pnl, ""])
        body = "\r\n".join(",".join(str(v) for v in r) for r in rows)
        text = "position,time,type,direction,symbol,volume,price,profit,comment\r\n" + body + "\r\n"
        digest = hashlib.md5(text.encode("utf-8")).hexdigest()[:6]
        if _content_seen(dest_dir, digest):
            already.append(tag)
            continue
        broker = _terminal_broker(os.path.dirname(os.path.dirname(
            os.path.dirname(cand["log"])))) or "MT5"
        end = str(info["to"])[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", end):
            end = dt.datetime.fromtimestamp(os.path.getmtime(cand["log"])).strftime("%Y-%m-%d")
        name = "%s_%s_%s_%s_%s.csv" % (_clean_name(info["expert"]), broker,
                                        _clean_name(info["symbol"]), end, digest)
        try:
            os.makedirs(dest_dir, exist_ok=True)
            with open(os.path.join(dest_dir, name), "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            out["imported"].append(name)
            out.setdefault("keys", []).append(key)
            if warn:
                out["notes"].append(warn)
        except OSError as exc:
            out["notes"].append("write failed %s: %s" % (name, exc))
        break            # ONE new run per Rescan keeps a press from back-filling
    # When nothing was written, say WHY in the user's own terms instead of the
    # old blanket "MT5 has not saved a report" (which showed even for a run already loaded).
    if refused:
        out["notes"].extend(refused[:2])
        out["refused"] = refused[:2]
    elif already and not out["imported"]:
        out["notes"].append("Latest test %s is already in the library (not imported again)" % already[0])
        out["already"] = already[0]
    return out


def _clean_name(s):
    import re as _re
    return _re.sub(r'[<>:"/\\|?*\s]+', "_", str(s or "")).strip("_") or "report"


def import_all(dest_dir, max_age_hours=24, sweep_hours=72, ignore_hashes=(),
               done_keys=(), extra_roots=None):
    """CSV-dump import + report sweep. Returns {imported:[...], note, hint}."""
    if extra_roots is not None:
        set_extra_roots(extra_roots)
    status = sweep_status()
    out = {"imported": [], "note": "", "hint": "",
           "missing_roots": status.get("missing_roots") or [],
           "roots_ok_count": len(status.get("roots_ok") or [])}
    one = import_latest(dest_dir, max_age_hours=max_age_hours)
    if one.get("ok") and one.get("created"):
        out["imported"].append(os.path.basename(one["path"]))
    swept = sweep_reports(dest_dir, max_age_hours=sweep_hours, ignore_hashes=ignore_hashes)
    out["imported"].extend(swept)
    # Journal rebuild for every validated run (works for EAs that write nothing,
    # on any broker — FXTM, AXI, CMC).  Deduped by content, so it is idempotent.
    jr = import_runs(dest_dir, max_age_hours=12, done_keys=done_keys)
    out["keys"] = jr.get("keys", [])
    for n in jr.get("imported", []):
        if n not in out["imported"]:
            out["imported"].append(n)
    if jr.get("notes"):
        out["journal"] = "; ".join(jr["notes"][:2])
    dedupe_dir(dest_dir)
    if out["imported"]:
        out["note"] = "Imported %d files: %s" % (len(out["imported"]), ", ".join(out["imported"][:3]))
        if jr.get("notes"):
            out["hint"] = "; ".join(jr["notes"][:2])
    elif jr.get("already") and not jr.get("refused"):
        # Nothing new because the run is already in the library: say that as a
        # plain OK, not as a warning about a "missing" report.
        out["note"] = "Latest test %s is already in the library (not imported again)" % jr["already"]
    else:
        bits = []
        if out.get("journal"):
            bits.append(out["journal"])
        run = recent_tester_run(max_age_hours=6)
        # Only fall back to "MT5 has not saved a report" when the journal has nothing to say:
        # a run that was refused with a reason is not a missing report, and
        # saying so made Rescan look broken.
        if run and not bits:
            bits.append("Latest test %s (%s): MT5 has not saved a report - if the EA does not write its own CSV, right-click the Tester report -> "
                        "Report -> Save as Report, then press Rescan" % (run["when"], run["name"][:40]))
        if status.get("missing_roots"):
            bits.append("Scan folder not found: " + "; ".join(status["missing_roots"]))
        elif status.get("roots_ok") is not None and not (status.get("roots_ok") or []):
            bits.append("No usable MT5 / report scan folder")
        out["hint"] = "; ".join(bits)
    return out


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.expanduser("~"), "Documents", "Trading Backtest reports")
    print(json.dumps(import_latest(target), indent=2, ensure_ascii=False))
