# -*- coding: utf-8 -*-
"""
Trade Scoreboard — core parsing / aggregation engine.

Handles MT5 Strategy-Tester reports (xlsx + csv + html) and MT5 live-account
statements (xlsx).

Design notes / verified facts (see README):
  * Report "Date and time" columns are in the EA's own local time = HKT (GMT+8).
    Verified on SystemA v3.2: earliest entry 09:10 (= Tokyo/Start Entry Time 0905),
    a hard gap 19:00-21:59 (= NY No-Fly Zone, open-2.5h), restart 22:00,
    last entry 23:30 (= Stop Trade, open+3.5h).
  * A "week" = Monday 00:00 HKT -> next Monday 00:00 HKT.
    Weekend (Sat/Sun) activity normally belongs to the FOLLOWING week
    (user rule: only BTC trades weekends, counted forward).
  * R (risk unit) = report's "Risk Per Trade ($)" when present, else inferred
    from the modal absolute trade PnL. 1R == 2000 USD for the current presets.
"""
from __future__ import annotations

import os
import re
import csv
import io
import glob
import json
import html as _html
import datetime as dt
from collections import defaultdict, Counter

try:
    import openpyxl
except Exception:  # pragma: no cover
    openpyxl = None

# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------

WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS_ZH = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def fmt_R(v):
    """Visible R text — the SAME rule the UI uses (static/app.js fmtR).

    Snaps within 2% of ±1R: a -1977 loss against a 2000 risk unit is "1R" to a
    trader, and printing "-0.99R" just adds noise. Genuine partial exits
    (-0.3R, +0.4R) are far outside the tolerance and still show as-is.
    Keeping this in ONE place means the on-screen chips and the exported TSV
    can never disagree.
    """
    if v is None:
        return "—"
    a = abs(v)
    if abs(a - 1) <= 0.02:
        s = "1R"
    else:
        s = ("%.2f" % a).rstrip("0").rstrip(".") + "R"
    return ("+" if v > 0 else ("-" if v < 0 else "")) + s

TESTER_SHEET_NAMES = ("Trades", "List of trades", "Deals", "Orders")

# columns whose header text drifts between MT5 builds -> normalise to a key
CANON = [
    # NOTE: MetaTrader renders its report in the TERMINAL'S UI LANGUAGE, so a Chinese
    # terminal writes a Chinese report ("成交" = Deals, "趨勢" = Direction, "盈利" = Profit
    # ...).  An English-only alias list silently rejects the whole file with
    # "no recognisable trade table".  Keep the localised names alongside the English ones.
    ("trade_id",    ("trade number", "trade #", "trade no", "position", "deal", "order",
                     "成交", "訂單", "部位")),
    ("type",        ("type", "action", "類型")),
    # MT5 puts the SIDE in `type` (buy/sell) and entry-vs-exit in its OWN column;
    # TradingView packs both into `type` ("Entry long"/"Exit long").  Without this
    # key an MT5 deal list has no way to tell an open from a close.
    ("direction",   ("direction", "dir", "趨勢", "方向")),
    # MT5's Toolbox/History export and the Detailed-Report "Deals" sheet carry a
    # Position column that GROUPS the deals of one round trip.  It is also a
    # trade_id alias above, but the MT5 pairing needs to know the column exists.
    ("position",    ("position",)),
    ("datetime",    ("date and time", "time", "open time", "close time", "date", "時間")),
    ("signal",      ("signal", "comment", "註釋", "評論")),
    ("price",       ("price usd", "price", "open price", "close price", "價位", "價格")),
    ("qty",         ("size (qty)", "volume", "size (volume)", "lots", "交易量", "數量", "手數")),
    ("value",       ("size (value)",)),
    ("pnl",         ("net pnl usd", "net p&l usd", "net pnl", "net p&l", "profit",
                     "profit usd", "pnl usd", "p&l usd", "盈利", "利潤")),
    ("pnl_pct",     ("net pnl %", "net p&l %", "return %", "pnl %", "p&l %")),
    ("commission",  ("commission usd", "commission", "手續費", "佣金")),
    ("mfe",         ("favorable excursion usd", "favorable excursion")),
    ("mfe_pct",     ("favorable excursion %",)),
    ("mae",         ("adverse excursion usd", "adverse excursion")),
    ("mae_pct",     ("adverse excursion %",)),
    ("cum_pnl",     ("cumulative pnl usd", "cumulative p&l usd", "balance", "本日餘額", "餘額")),
    ("cum_pnl_pct", ("cumulative pnl %", "cumulative p&l %")),
    ("duration",    ("duration (bars)", "duration", "bars")),
    ("symbol",      ("symbol", "交易品種", "品種")),
    ("swap",        ("swap", "隔夜利息", "庫存費")),
]

# ---------------------------------------------------------------- exit reasons
# key = lowercased Signal text of the EXIT row -> (category, human label)
EXIT_REASON_MAP = [
    ("weekend close",                ("weekend",  "Weekend flatten")),
    ("weekend force close",          ("weekend",  "Weekend flatten (forced)")),
    ("holiday close",                ("holiday",  "Holiday flatten")),
    ("holiday eve force close",      ("holiday",  "Holiday-eve flatten")),
    ("easter friday close",          ("holiday",  "Easter Friday flatten")),
    ("news exit",                    ("rednews",  "RED NEWS exit (NFP/CPI)")),
    ("fomc exit",                    ("rednews",  "RED NEWS exit (FOMC)")),
    ("rsi ob exit",                  ("rsi",      "RSI over-bought exit")),
    ("rsi os exit",                  ("rsi",      "RSI over-sold exit")),
    ("rsi exit",                     ("rsi",      "RSI forced exit")),
    ("e4.1",                         ("rsi",      "RSI forced market exit")),
    ("adr low exit",                 ("adr",      "ADR boundary exit (low)")),
    ("adr high exit",                ("adr",      "ADR boundary exit (high)")),
    ("f.4.1",                        ("adr",      "ADR target reached")),
    ("trend tp",                     ("target",   "Trend take-profit")),
    ("trend stop",                   ("stoploss", "Trend stop")),
    ("flip short",                   ("flip",     "Signal flip (short)")),
    ("flip long",                    ("flip",     "Signal flip (long)")),
    ("ct exit",                      ("ct",       "Counter-trend exit")),
    ("counter-trend",                ("ct",       "Counter-trend pivot profit exit")),
    ("market long out",              ("market",   "Market close (long)")),
    ("market short out",             ("market",   "Market close (short)")),
    ("f.4.2",                        ("timeout",  "Trend-run RSI target")),
    ("f.4.3",                        ("timeout",  "Hard time-out flatten")),
    ("hard time exit",               ("timeout",  "Hard time-out flatten")),
    ("g.2",                          ("partial",  "Scale-out / partial take")),
    ("open",                         ("open",     "Still open at report end")),
]

SLTP_REASONS = (
    "long exit", "short exit", "exit long", "exit short", "long entry", "short entry",
    # MT5 deal comments: an exact "sl"/"tp" is a stop/target fill
    "sl", "tp",
)

ENTRY_SIGNALS = ("long", "short", "long entry", "short entry", "open",
                 "buy", "sell", "buy limit", "sell limit")


def classify_exit(signal: str) -> tuple[str, str]:
    """Return (category, human_label) for an exit row's Signal text."""
    s = (signal or "").strip()
    low = s.lower()
    if not low:
        return ("unknown", "—")
    for needle, out in EXIT_REASON_MAP:
        if needle in low:
            return out
    # MT5 writes its own auto-generated close comment as "sl <price>" / "tp <price>"
    # (e.g. "tp 20120.83"), so an EXACT match on "sl"/"tp" never fires.  Require the
    # marker followed only by a number -- a bare prefix test would swallow unrelated
    # comments that merely start with those two letters.
    if low in SLTP_REASONS or re.match(r"^(sl|tp)\s*[\d\s.,\-]+$", low):
        return ("sltp", "Stop / target hit")
    return ("other", s)


def is_entry_signal(signal: str) -> bool:
    return (signal or "").strip().lower() in ENTRY_SIGNALS


# --------------------------------------------------------------------------
# low level helpers
# --------------------------------------------------------------------------

def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    # MT5 uses a (non-breaking) SPACE as the thousands separator ("1 673.73",
    # "-312 818.52"); TradingView uses a comma.  Strip both.
    s = re.sub(r"[\s\u00a0]+", "", str(v)).replace(",", "")
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
    "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
    "%Y-%m-%d", "%Y.%m.%d",
)


def _dt(v):
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    s = str(v).strip()
    for f in _DT_FORMATS:
        try:
            return dt.datetime.strptime(s, f)
        except ValueError:
            pass
    return None


def canon_header(header) -> dict:
    """Map canonical key -> column index (first match wins)."""
    out = {}
    norm = [(str(h).strip().lower() if h is not None else "") for h in header]
    for key, aliases in CANON:
        for i, h in enumerate(norm):
            if h in aliases and key not in out:
                out[key] = i
                break
    return out


def _row_get(row, cmap, key):
    i = cmap.get(key)
    if i is None or i >= len(row):
        return None
    return row[i]


# --------------------------------------------------------------------------
# MetaTrader 5 deal lists
#
# MT5 (Strategy-Tester HTML report, Toolbox -> History CSV, and the "Deals"
# sheet of a Detailed Report XLSX) works differently from a TradingView export:
#   * the SIDE lives in `Type`            -> buy / sell
#   * entry-vs-exit lives in `Direction`  -> in / out   (a SEPARATE column)
# and `Profit` on a deal is GROSS of swap/commission, so a position's net is
# Sum(Profit) + Sum(Swap) + Sum(Commission) over all of that position's deals.
# The old pairing (group by Trade #, sum the Exit row's PnL) therefore both
# mis-classified the open/close rows and under-stated every trade.
# --------------------------------------------------------------------------

MT5_NON_TRADE_TYPES = ("balance", "credit", "charge", "correction", "bonus",
                       "commission", "swap", "dividend")

# Broker server time -> HKT.  CMC Markets (like most MT5 brokers) runs on EET:
# GMT+2 in winter, GMT+3 in EU summer (last Sunday of March -> last Sunday of
# October).  HKT is GMT+8, so the shift to HKT is +6 h in winter and +5 h in
# summer.  This is NORMALISATION, not an assumption that the report is already
# in HKT: TradingView exports stay at offset 0, MT5 input is shifted first.
HKT_UTC_HOURS = 8
MT5_SERVER_STD_UTC = 2       # EET  (GMT+2)
MT5_SERVER_DST_UTC = 3       # EEST (GMT+3)


def _last_sunday(year, month):
    d = dt.date(year, month, 28)
    while (d + dt.timedelta(days=1)).month == month:
        d += dt.timedelta(days=1)
    while d.weekday() != 6:
        d -= dt.timedelta(days=1)
    return d


def eu_summer_time(d):
    """True when EU summer time (EEST, GMT+3) is in force on date `d`."""
    return _last_sunday(d.year, 3) <= d < _last_sunday(d.year, 10)


def mt5_server_offset_hours(ts):
    """Hours to ADD to an MT5 broker-server timestamp to make it HKT."""
    base = MT5_SERVER_DST_UTC if eu_summer_time(ts.date()) else MT5_SERVER_STD_UTC
    return float(HKT_UTC_HOURS - base)


def mt5_direction(row, cmap):
    """'in' | 'out' | '' for an MT5 deal row (never inferred from buy/sell)."""
    v = _row_get(row, cmap, "direction")
    if v is not None:
        s = str(v).strip().lower()
        if s in ("in", "out"):
            return s
    # a few builds drop the Direction column and put in/out in the type column
    t = _row_get(row, cmap, "type")
    s = str(t).strip().lower() if t is not None else ""
    return s if s in ("in", "out") else ""


def is_mt5_deal_table(cmap, rows):
    """True when the table is an MT5 deal list, not a TradingView export."""
    for r in rows[:50]:
        # a TradingView export packs in/out INTO `type` ("Entry long"/"Exit long")
        if str(_row_get(r, cmap, "type") or "").strip().lower().startswith(("entry", "exit")):
            return False
    if "direction" in cmap:
        return True
    if "position" in cmap:
        for r in rows[:50]:
            if str(_row_get(r, cmap, "type") or "").strip().lower() in ("buy", "sell"):
                return True
    return sum(1 for r in rows[:200]
               if mt5_direction(r, cmap) in ("in", "out")) >= 2


def _mt5_side(row, cmap):
    t = str(_row_get(row, cmap, "type") or "").strip().lower()
    if t.startswith("buy"):
        return "long"
    if t.startswith("sell"):
        return "short"
    return "?"


def _mt5_net(rows_, cmap):
    """A position's net = Sum(Profit) + Sum(Swap) + Sum(Commission) over its deals."""
    tot = 0.0
    for r in rows_:
        for k in ("pnl", "swap", "commission"):
            v = _num(_row_get(r, cmap, k))
            if v:
                tot += v
    return round(tot, 4)


def mt5_pair(cmap, rows):
    """Pair MT5 deal rows into round-trip trades (no timezone shift applied).

    Two shapes, in order of preference:
      1. an explicit in/out `Direction` column -> FIFO-match each `out` to the
         oldest still-open `in` of the same symbol (the tester HTML report);
      2. a `Position` column -> group the deals by position (Toolbox/History
         CSV or the Deals sheet of a Detailed Report).
    Returns (trades, matched); matched=False means neither shape applied and the
    caller should fall back to the legacy row pairing.
    """
    def ok(r):
        # a totals/blank row has no parsable time and must never become a trade
        return _dt(_row_get(r, cmap, "datetime")) is not None

    key_col = "position" if "position" in cmap else None
    use_dir = sum(1 for r in rows[:200] if mt5_direction(r, cmap) in ("in", "out")) >= 2
    if not use_dir and key_col is None:
        return [], False

    groups = []
    if use_dir:
        open_by = defaultdict(list)
        for r in rows:
            typ = str(_row_get(r, cmap, "type") or "").strip().lower()
            if (not ok(r)) or typ in MT5_NON_TRADE_TYPES:
                continue
            d = mt5_direction(r, cmap)
            sym = str(_row_get(r, cmap, "symbol") or "")
            if d == "in":
                open_by[sym].append([r])
            elif d == "out":
                if open_by[sym]:
                    g = open_by[sym].pop(0)
                else:
                    g = []
                groups.append(g)
                g.append(r)
            else:
                groups.append([r])
        for _sym, lst in open_by.items():      # never closed -> open at report end
            groups.extend(lst)
    else:
        bypos, order = defaultdict(list), []
        for r in rows:
            if not ok(r):
                continue
            pid = _row_get(r, cmap, key_col)
            if pid in (None, ""):
                groups.append([r])
                continue
            if pid not in bypos:
                order.append(pid)
            bypos[pid].append(r)
        groups = [bypos[p] for p in order]

    def tms(lst):
        return [t for t in (_dt(_row_get(r, cmap, "datetime")) for r in lst) if t]

    out = []
    for gi, g in enumerate(groups):
        ins = [r for r in g if mt5_direction(r, cmap) == "in"]
        ots = [r for r in g if mt5_direction(r, cmap) == "out"]
        if not use_dir:                      # position-grouped (no in/out markers)
            ins, ots = g[:1], g[1:]
        # closed = the group carries a real exit deal, or (no direction info at
        # all, i.e. the Position-column shape) it simply has more than one row
        closed = bool(ots) if use_dir else (len(g) >= 2)
        e_row = (ins or g[:1])[0]
        x_rows = ots if closed else []
        ets, xts = tms(ins or g[:1]), tms(x_rows)
        if not ets and not xts:
            continue
        pid = _row_get(g[0], cmap, key_col) if key_col else None
        sig_exit = ""
        for r in (x_rows or g):
            s = _row_get(r, cmap, "signal")
            if s:
                sig_exit = str(s)
                break
        cat, lab = (classify_exit(sig_exit) if closed
                    else ("open", "Still open at report end"))
        out.append({
            "id": str(pid) if pid not in (None, "") else "p%d" % (gi + 1),
            "side": _mt5_side(e_row, cmap),
            "entry": min(ets).isoformat(sep=" ") if ets else None,
            "exit": max(xts).isoformat(sep=" ") if xts else None,
            "pnl": _mt5_net(g, cmap) if closed else None,
            "signal_exit": sig_exit,
            "exit_cat": cat, "exit_label": lab,
            "mae": None, "mfe": None,
            "qty": _num(_row_get(e_row, cmap, "qty")),
            "price_in": _num(_row_get(e_row, cmap, "price")),
            "price_out": _num(_row_get(x_rows[0], cmap, "price")) if x_rows else None,
            "bars": None,
        })
    return out, bool(out)


# --------------------------------------------------------------------------
# readers: return (header_list, rows_list) of the raw trade table
# --------------------------------------------------------------------------

def _read_text(path):
    """Read a report as text, tolerating MT5's UTF-16 output.

    MT5 writes its Strategy-Tester HTML report and its Toolbox CSV exports as
    UTF-16-LE (BOM, else NUL-laced); TradingView writes UTF-8.  Decoding a
    UTF-16 report as UTF-8 yields garbage and the table is never found — on its
    own that made every real MT5 HTML report fail with "no recognisable trade
    table inside the file".
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.count(b"\x00") > max(4, len(raw) // 10):     # no BOM, still UTF-16
        return raw.decode("utf-16-le", errors="replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _looks_like_header(row):
    """A trade-table header must expose PnL + a time + a way to tell in/out."""
    cm = canon_header(row)
    return "pnl" in cm and "datetime" in cm and ("type" in cm or "direction" in cm)


def _read_xlsx_tester(path):
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        # Tester / Detailed-report sheets.  "Deals" is MT5's; "Trades" and
        # "List of trades" are TradingView's.  Scan for the header instead of
        # assuming the first non-empty row, because an MT5 sheet can carry a
        # title/preamble above the table.
        for name in TESTER_SHEET_NAMES:
            if name not in wb.sheetnames:
                continue
            rows = [list(r) for r in wb[name].iter_rows(values_only=True)]
            for i, r in enumerate(rows):
                if r and any(x is not None for x in r) and _looks_like_header(r):
                    header = list(r)
                    body = [x for x in rows[i + 1:] if x and any(v is not None for v in x)]
                    return header, body, _props_from_wb(wb)
        # otherwise maybe a live statement workbook
        return _read_xlsx_statement(wb)
    finally:
        wb.close()


def _props_from_wb(wb):
    if "Properties" not in wb.sheetnames:
        return {}
    out = {}
    for r in wb["Properties"].iter_rows(max_col=2, values_only=True):
        if r and r[0] is not None:
            out[str(r[0]).strip()] = r[1]
    return out


_STMT_HEADER_KEYS = ("symbol", "time", "profit", "volume", "type", "price")


def _read_xlsx_statement(wb):
    """MT5 live-account statement: find the table whose header has symbol+profit."""
    for name in wb.sheetnames:
        ws = wb[name]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        for i, r in enumerate(rows):
            cells = [str(x).strip().lower() if x is not None else "" for x in r]
            joined = {c for c in cells if c}
            if "symbol" in joined and ("profit" in joined or any("profit" in c for c in joined)):
                header = r
                body = [x for x in rows[i + 1:] if x and any(v is not None for v in x)]
                return header, body, {}
    return None, None, {}


def _read_csv(path):
    text = _read_text(path)
    sample = text[:8192]
    delim = ","
    if sample.count(";") > sample.count(","):
        delim = ";"
    elif sample.count("\t") > sample.count(","):
        delim = "\t"
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)]
    for i, r in enumerate(rows):
        low = [str(c).strip().lower() for c in r]
        if ("type" in low) and any(h.startswith("date and time") or h == "time" for h in low):
            header = r
            body = [x for x in rows[i + 1:] if x and any(c.strip() for c in x)]
            return header, body, {}
        # MT5 Toolbox -> History export: Time, Position, Symbol, Type, ...
        if _looks_like_header(r):
            header = r
            body = [x for x in rows[i + 1:] if x and any(c.strip() for c in x)]
            return header, body, {}
    return None, None, {}


class _TableParser:
    """Collect <table> rows from an HTML file (MT5 statement / report)."""

    def __init__(self):
        self.tables = []

    def feed(self, text):
        import html.parser as hp

        outer = self

        class P(hp.HTMLParser):
            def __init__(self):
                super().__init__()
                self.depth = 0
                self.cur = None
                self.row = None
                self.cell = None

            def handle_starttag(self, tag, attrs):
                if tag == "table":
                    self.depth += 1
                    if self.depth == 1:
                        self.cur = []
                elif tag == "tr" and self.depth == 1:
                    self.row = []
                elif tag in ("td", "th") and self.depth == 1:
                    self.cell = []

            def handle_endtag(self, tag):
                if tag == "table":
                    if self.depth == 1 and self.cur is not None:
                        outer.tables.append(self.cur)
                        self.cur = None
                    self.depth = max(0, self.depth - 1)
                elif tag == "tr" and self.depth == 1 and self.row is not None:
                    self.cur.append(self.row)
                    self.row = None
                elif tag in ("td", "th") and self.depth == 1 and self.cell is not None:
                    if self.row is not None:
                        self.row.append(_html.unescape("".join(self.cell)).strip())
                    self.cell = None

            def handle_data(self, data):
                if self.cell is not None:
                    self.cell.append(data)

        P().feed(text)


# settings labels worth keeping out of the Settings block of an MT5 tester report
_HTML_SETTING_KEYS = ("expert", "symbol", "period", "broker", "company", "currency",
                      "leverage", "initial deposit", "deposit", "dates", "spread",
                      "modelling", "execution", "optimization", "forward", "bars")

# MT5 renders the Settings/Inputs block in the TERMINAL'S UI LANGUAGE.  A Chinese
# terminal writes "專家: SampleEA", "交易品種: US30", "期間: M30 (...)", "輸入: ..."
# — without this map the Symbol/Period in the library come back blank and the EA's
# risk input is never found.
_HTML_SETTING_ALIASES = {
    "專家": "expert", "顧問": "expert",
    "交易品種": "symbol", "品種": "symbol", "代號": "symbol",
    "期間": "period", "週期": "period",
    "經紀商": "broker", "公司": "company", "貨幣": "currency", "槓桿": "leverage",
    "初始存款": "initial deposit", "存款": "deposit", "入金": "deposit",
    "點差": "spread", "模型": "modelling", "建模": "modelling",
    "執行": "execution", "執行模式": "execution", "優化": "optimization",
    "輸入": "inputs", "參數": "inputs", "日期": "dates", "柱": "bars", "點": "bars",
}


def _props_from_html(text):
    """Settings / Inputs block of an MT5 tester HTML report -> props dict.

    The HTML report has no "Properties" sheet, so without this the EA's own
    risk parameter (InpRiskPerTrade=...) is invisible to find_risk_prop() and the
    Symbol/Period shown in the library would be blank.
    """
    plain = _html.unescape(re.sub(r"<[^>]*>", "\n", text))
    cells = [c.strip() for c in plain.split("\n")]
    cells = [c for c in cells if c]
    out, i = {}, 0
    while i < len(cells) - 1:
        # Any "label:" cell — including CJK labels from a localised MT5 terminal.
        m = re.match(r"^([^\n:]{1,40}):$", cells[i])
        if not m:
            i += 1
            continue
        label = m.group(1).strip()
        low = _HTML_SETTING_ALIASES.get(label, label).lower()
        if low == "inputs":                       # the EA's Inputs=... block
            i += 1
            while i < len(cells) and "=" in cells[i] and not cells[i].endswith(":"):
                k, _, v = cells[i].partition("=")
                if k.strip():
                    out[k.strip()] = v.strip()
                i += 1
            continue
        if low in _HTML_SETTING_KEYS:
            # FIRST WINS.  The report repeats some labels later in its results summary
            # ("交易品種: 1" = the number of symbols tested) — last-wins would overwrite
            # the real Symbol from the Settings block with that count.
            def _set(k, v):
                if k and k not in out:
                    out[k] = v
            _set(label, cells[i + 1])
            # A localised label must ALSO be filed under its English name, or every
            # downstream lookup (Symbol / Expert / ...) comes back blank.
            if label in _HTML_SETTING_ALIASES:
                _set(_HTML_SETTING_ALIASES[label].title(), cells[i + 1])
            if low == "period":
                _set("Timeframe", cells[i + 1])
            if low in ("initial deposit", "deposit"):
                _set("Initial capital", cells[i + 1])
            i += 2
            continue
        i += 1
    return out


def _read_html(path):
    text = _read_text(path)
    tp = _TableParser()
    tp.feed(text)
    props = _props_from_html(text)
    # An MT5 tester report carries BOTH an "Orders" table and a "Deals" table,
    # and the Orders header matches the TradingView pattern ("type"+"symbol").
    # The Deals table is the one with a Direction column — prefer it outright,
    # or the report would be parsed as a list of orders (wrong count, wrong PnL).
    # Match through canon_header(), not raw strings: the report is rendered in the
    # TERMINAL'S UI LANGUAGE, so a Chinese terminal writes "趨勢" not "Direction".
    def _keys(row):
        return set(canon_header(row).keys())
    for table in tp.tables:
        for i, r in enumerate(table):
            k = _keys(r)
            if "direction" in k and "type" in k:
                return r, table[i + 1:], props
    for table in tp.tables:
        for i, r in enumerate(table):
            k = _keys(r)
            if "type" in k and ("symbol" in k or "signal" in k or "datetime" in k):
                return r, table[i + 1:], props
            if "symbol" in k and "pnl" in k:
                return r, table[i + 1:], props
    return None, None, props


def read_trade_table(path):
    """Dispatch by extension -> (header, rows, properties)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        if openpyxl is None:
            raise RuntimeError("openpyxl not available")
        return _read_xlsx_tester(path)
    if ext == ".csv":
        return _read_csv(path)
    if ext in (".html", ".htm"):
        return _read_html(path)
    raise ValueError("unsupported file type: " + ext)


# --------------------------------------------------------------------------
# system building
# --------------------------------------------------------------------------

DEFAULT_REPORTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")
DEFAULT_VAULT = ""

# ---------------------------------------------------------------------------
# The R unit.  ONE fixed number for every system — the user's rule: 2k = 1R.
# A backtest's own "risk per trade" preset is NOT necessarily what gets traded
# live, and mixing the two made systems non-comparable (a stale 20000 preset
# shrank every R to a tenth).  We still READ the report's parameter and surface
# it, but by default it does not drive the maths.
# Override in config.json ("risk_unit": <number>), or set to 0/null to opt back
# into "trust the report, else infer from |PnL|".
# ---------------------------------------------------------------------------
DEFAULT_RISK_UNIT = 2000.0
RISK_UNIT = DEFAULT_RISK_UNIT

# How 1R is decided.
#   "per_system" (default, user rule 2026-11-06): 1R =this system's own typical
#       full stop, so EVERY loss reads as -1R no matter what the EA risks or how
#       its TP/SL ratio is configured.  Without this, a system that risks $1,500
#       shows -0.75R and comparing systems with different ratios is meaningless.
#   "fixed": the old single global unit (RISK_UNIT) for cross-system $ comparison.
RISK_MODE = "per_system"

NAME_RE = re.compile(
    r"^(?P<name>.+?)_(?P<broker>[A-Z][A-Za-z0-9]*)_(?P<sym>[A-Za-z0-9\.\-#]+)_"
    r"(?P<date>\d{4}-\d{2}-\d{2})_(?P<hash>[0-9a-f]{3,8})(?: \(\d+\))?$"
)


# ---------------------------------------------------------------------------
# Version-label aliases.  TradingView names the export after the strategy()
# title, so a LABEL-ONLY version bump would otherwise register as a brand new
# system and split that system's history in two.
#
# Only label-only bumps belong here.  A genuine config change (e.g. SEF v3 ->
# v3.1: minSL 500->600, VSLRT short entry on, weekend force-close on) is
# deliberately NOT aliased - it must start its own series.
# Comparison ignores case and all punctuation, so "SEF_v3_-_Strict_Entry_Flip"
# (the filename form TradingView writes) matches "SEF v3 - Strict Entry Flip".
# ---------------------------------------------------------------------------
NAME_ALIASES = [
    ("SystemAV8.0", ("SystemAV8.0", "SystemAV8.1")),
]


def _fold(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def canon_name(name):
    """Map a report's strategy title to the canonical series key."""
    f = _fold(name)
    if not f:
        return name
    for canon, variants in NAME_ALIASES:
        if any(_fold(v) == f for v in variants):
            return canon
    return name


def split_filename(fname):
    base = os.path.splitext(fname)[0]
    m = NAME_RE.match(base)
    if m:
        g = m.groupdict()
        return canon_name(g["name"].strip()), g["broker"], g["sym"], g["date"]
    # looser: <something>_<DATE>_<hash>
    m2 = re.match(r"^(?P<name>.+?)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<hash>[0-9a-f]{3,8})$", base)
    if m2:
        g = m2.groupdict()
        return canon_name(g["name"].strip()), "", "", g["date"]
    return base, "", "", ""


def find_risk_prop(props):
    """Find the EA's own risk-per-trade setting, whatever it is called.

    Parameter names differ per build and biting on that is a real bug source:
        SystemA            -> "Risk Per Trade ($)"
        SystemB            -> "Fixed Risk Per Trade ($)"
    Match on the NORMALISED key (letters+digits only) requiring both "risk" and
    "trade", and excluding reward/ratio/daily variants.  Returns (value, key).
    """
    best = None
    for k, v in (props or {}).items():
        nk = re.sub(r"[^a-z0-9]", "", str(k).lower())
        if "risk" not in nk or "trade" not in nk:
            continue
        if any(b in nk for b in ("reward", "ratio", "perday", "daily", "percent", "pct")):
            continue
        val = _num(v)
        if not val or val <= 0:
            continue
        rank = 0 if nk == "riskpertrade" else (1 if nk.endswith("riskpertrade") else 2)
        cand = (rank, len(nk), str(k), val)
        if best is None or cand[:2] < best[:2]:
            best = cand
    return (best[3], best[2]) if best else (None, None)


def per_system_unit(pnls, prop_val=None, fallback=None):
    """1R for THIS system = the cluster where its full stop-outs land.

    Every system stops out at a repeatable dollar amount; that amount is its 1R.
    Losses that cluster within ±5% vote for the unit (partial exits and RSI exits
    do not), and a report-declared risk preset is honoured when it agrees.
    """
    losses = sorted(abs(float(p)) for p in pnls if p is not None and float(p) < 0)
    if len(losses) >= 3:
        best = []
        for x in losses:
            grp = [y for y in losses if 0.95 * x <= y <= 1.05 * x]
            if len(grp) > len(best):
                best = grp
        if len(best) >= max(3, int(0.25 * len(losses))):
            unit = sum(best) / len(best)
        else:
            unit = losses[int(len(losses) * 0.7)]      # fall back to the p70 stop
        if prop_val and unit and abs(float(prop_val) - unit) / unit <= 0.25:
            return float(prop_val), "per_system (report preset)"
        return round(unit, 2), "per_system"
    if prop_val:
        return float(prop_val), "per_system (report preset)"
    if losses:
        return round(sum(losses) / len(losses), 2), "per_system"
    return (float(fallback or DEFAULT_RISK_UNIT), "fixed")


def infer_risk(pnls, props_risk=None):
    """R unit. Prefer the EA's own risk-per-trade parameter, else modal |PnL|."""
    if props_risk is not None:
        v = _num(props_risk)
        if v and v > 0:
            return v, "properties"
    abs_p = [abs(p) for p in pnls if p]
    if not abs_p:
        return 1.0, "none"
    rounded = Counter(round(p / 100.0) * 100 for p in abs_p)
    if rounded:
        mode_val, mode_n = rounded.most_common(1)[0]
        # 15% (not 25%): systems with many small partial exits still have a clear
        # ±1R cluster, and a hard threshold would miss it.
        if mode_n >= max(2, len(abs_p) * 0.15) and mode_val > 0:
            return float(mode_val), "inferred"
    abs_p.sort()
    return float(abs_p[len(abs_p) // 2]), "inferred-median"


def build_system(path, label=None, risk_unit=None, tz_offset_hours=None):
    """Parse a report into a scoreable system.

    `tz_offset_hours` normalises the report's clock to HKT (which every part of
    the scoreboard assumes):
      * None (default) -> AUTO.  A TradingView export is already HKT, so it is
        left at offset 0.  An MT5 deal list is in BROKER SERVER TIME and is
        shifted to HKT first (EET: +5 h in EU summer, +6 h in winter; see
        mt5_server_offset_hours).  MT5 timestamps are NEVER treated as HKT.
      * a number -> shift EVERY timestamp by exactly that many hours ("fixed").
    """
    header, rows, props = read_trade_table(path)
    if header is None or rows is None:
        raise ValueError("no recognisable trade table inside the file")

    cmap = canon_header(header)
    if "pnl" not in cmap or "datetime" not in cmap:
        raise ValueError("trade table lacks a PnL / datetime column "
                         "(found: %s)" % [str(h) for h in header][:12])

    # ---- pair entry/exit rows into trades ---------------------------------
    # An MT5 deal list is paired by its Direction column (below); the legacy
    # Trade#-based pairing stays for TradingView, which encodes entry/exit in
    # `type`.  Feeding MT5 rows to the legacy loop mis-classifies them.
    mt5_table = is_mt5_deal_table(cmap, rows)
    groups = defaultdict(lambda: {"entry": [], "exit": []})
    seq = 0
    for r in (() if mt5_table else rows):
        typ = (_row_get(r, cmap, "type") or "")
        typ_s = str(typ).strip().lower()
        tid = _row_get(r, cmap, "trade_id")
        if tid in (None, ""):
            tid = "row%d" % seq
        seq += 1
        key = str(tid)
        if typ_s.startswith("entry") or typ_s.startswith("in ") or typ_s == "in":
            groups[key]["entry"].append(r)
        elif typ_s.startswith("exit") or typ_s.startswith("out") or typ_s == "out":
            groups[key]["exit"].append(r)
        else:
            # unknown type: decide by signal text
            sig = str(_row_get(r, cmap, "signal") or "")
            (groups[key]["entry"] if is_entry_signal(sig) else groups[key]["exit"]).append(r)

    trades = []
    for key, g in groups.items():
        def times(lst):
            return [t for t in (_dt(_row_get(r, cmap, "datetime")) for r in lst) if t]
        ets, xts = times(g["entry"]), times(g["exit"])
        if not xts and not ets:
            continue
        exit_pnl = sum(_num(_row_get(r, cmap, "pnl")) or 0.0 for r in g["exit"])
        if g["entry"] and not g["exit"]:
            exit_pnl = None  # still open
        sig_exit = ""
        for r in g["exit"]:
            s = _row_get(r, cmap, "signal")
            if s:
                sig_exit = str(s)
                break
        side_src = ""
        for r in (g["entry"] + g["exit"]):
            t = str(_row_get(r, cmap, "type") or "")
            if t:
                side_src = t
                break
        side = "long" if "long" in side_src.lower() else ("short" if "short" in side_src.lower() else "?")
        mae = None
        for r in (g["exit"] + g["entry"]):
            v = _num(_row_get(r, cmap, "mae"))
            if v is not None:
                mae = v
                break
        mfe = None
        for r in (g["exit"] + g["entry"]):
            v = _num(_row_get(r, cmap, "mfe"))
            if v is not None:
                mfe = v
                break
        qty = _num(_row_get(g["entry"][0] if g["entry"] else g["exit"][0], cmap, "qty"))
        pin = _num(_row_get(g["entry"][0], cmap, "price")) if g["entry"] else None
        pxout = _num(_row_get(g["exit"][0], cmap, "price")) if g["exit"] else None
        dur = _num(_row_get(g["exit"][0], cmap, "duration")) if g["exit"] else None
        cat, lab = classify_exit(sig_exit) if g["exit"] else ("open", "Still open at report end")
        trades.append({
            "id": key,
            "side": side,
            "entry": min(ets).isoformat(sep=" ") if ets else None,
            "exit": max(xts).isoformat(sep=" ") if xts else None,
            "pnl": exit_pnl,
            "signal_exit": sig_exit,
            "exit_cat": cat,
            "exit_label": lab,
            "mae": mae, "mfe": mfe,
            "qty": qty, "price_in": pin, "price_out": pxout,
            "bars": dur,
        })

    if mt5_table:
        trades, _matched = mt5_pair(cmap, rows)
        if not _matched:
            raise ValueError("MT5 deal table found but no in/out Direction to pair on")
    trades.sort(key=lambda t: (t["entry"] or "9999", t["exit"] or "9999"))

    # ---- broker time -> HKT ------------------------------------------------
    if tz_offset_hours is None:
        tz_mode = "mt5-eet-dst" if mt5_table else "hkt"
        tz_fn = mt5_server_offset_hours if mt5_table else (lambda ts: 0.0)
    else:
        tz_mode = "fixed"
        _fx = float(tz_offset_hours)
        tz_fn = lambda ts, _o=_fx: _o                      # noqa: E731
    tz_used = None
    if tz_mode != "hkt":
        for t in trades:
            anchor = parse_dt(t["entry"] or t["exit"])
            if anchor is None:
                continue
            off = tz_fn(anchor)
            for k in ("entry", "exit"):
                if t[k]:
                    t[k] = (parse_dt(t[k]) + dt.timedelta(hours=off)).isoformat(sep=" ")
            if tz_used is None:
                tz_used = off

    closed = [t for t in trades if t["pnl"] is not None]
    risk_val, risk_key = find_risk_prop(props)
    unit = RISK_UNIT if risk_unit is None else risk_unit
    mode = (RISK_MODE or "per_system").lower()
    if mode == "fixed" and unit:
        risk, risk_src = float(unit), "fixed"
    elif mode == "per_system":
        risk, risk_src = per_system_unit([t["pnl"] for t in closed], risk_val, unit)
    else:                                      # opt-out: trust the report, else infer
        risk, risk_src = infer_risk([t["pnl"] for t in closed], risk_val)
    for t in trades:
        t["R"] = round(t["pnl"] / risk, 4) if (t["pnl"] is not None and risk) else None

    name, broker, sym, rdate = split_filename(os.path.basename(path))
    props_symbol = props.get("Symbol")
    symbol = str(props_symbol) if props_symbol else (("%s:%s" % (broker, sym)) if broker else sym)
    try:
        mtime = dt.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(sep=" ", timespec="seconds")
    except OSError:
        mtime = None
    starts = [t["entry"] for t in trades if t["entry"]]
    ends = [t["exit"] for t in trades if t["exit"]]
    return {
        "id": os.path.abspath(path),
        "label": label or name or os.path.splitext(os.path.basename(path))[0],
        "auto_name": name,
        "file": os.path.basename(path),
        "path": os.path.abspath(path),
        "broker": broker,
        "symbol": symbol or "?",
        "export_date": rdate,
        "mtime": mtime,
        "timeframe": props.get("Timeframe"),
        "initial_capital": _num(props.get("Initial capital") or props.get("Initial Capital ($)")),
        "currency": props.get("Currency") or "USD",
        "risk": risk,
        "risk_source": risk_src,
        "risk_prop": risk_val,
        "risk_key": risk_key,
        # What the report itself declared. Shown for transparency only — it does
        # NOT drive R (see RISK_UNIT). A mismatch means the backtest was run with
        # a different preset than the 1R this scoreboard scores against.
        "risk_report_unit": risk_val,
        "risk_mismatch": bool(risk_val and abs(float(risk) - float(risk_val)) > 1),
        # clock normalisation that was applied to reach HKT
        "tz_mode": tz_mode,
        "tz_offset_hours": (tz_used if tz_used is not None else 0.0),
        "range": [min(starts) if starts else None, max(ends) if ends else None],
        "trade_count": len(closed),
        "open_count": len(trades) - len(closed),
        "props": {k: str(v) for k, v in props.items()},
        "trades": trades,
    }


# --------------------------------------------------------------------------
# week / day bucketing
# --------------------------------------------------------------------------

def week_start_of(d: dt.date, roll_weekend=True) -> dt.date:
    """Monday of the trading week that `d` belongs to.

    roll_weekend=True  -> Sat/Sun activity belongs to the FOLLOWING week
                          (user rule: only BTC trades weekends, counted forward)
    """
    if roll_weekend and d.weekday() >= 5:
        # jump to next Monday
        return d + dt.timedelta(days=(7 - d.weekday()))
    return d - dt.timedelta(days=d.weekday())


# HKT hour at which Saturday stops being "Friday's NY session tail".
# NY closes 17:00 ET = 05:00 HKT (EDT) / 06:00 HKT (EST) on Saturday.
WEEKEND_CUTOFF_HOUR = 5


def book_day(ts, roll_weekend=False, cutoff=WEEKEND_CUTOFF_HOUR):
    """Which calendar day a trade is BOOKED to.

    Returns (day, weekend_rolled, ny_tail).

    * Sat 00:00-cutoff  = tail of Friday's NY session -> booked to FRIDAY
      (verified: indices/US30/GOLD/FX only ever trade Sat 00:00-05:00, and
       Sunday is 100% BYBIT BTCUSDT.P).
    * Sat >= cutoff and all Sunday = genuine weekend -> booked to the FOLLOWING
      Monday when roll_weekend is on, otherwise to the day itself.
    """
    d, h, wd = ts.date(), ts.hour, ts.weekday()
    if wd == 5 and h < cutoff:
        return d - dt.timedelta(days=1), False, True
    if roll_weekend and (wd == 6 or (wd == 5 and h >= cutoff)):
        return d + dt.timedelta(days=(7 - wd)), True, False
    return d, False, False


def parse_dt(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return _dt(s)


core_dt = parse_dt


def trades_in_range(sysd, start=None, end=None, bucket="entry", roll_weekend=False):
    """Return [(ts, trade, day_used, weekend_rolled, ny_tail)], time-ordered.

    day_used = the calendar day a trade is BOOKED to (see book_day):
      * Saturday 00:00-05:00 HKT (= Friday's NY session tail) -> Friday
      * Saturday >= 05:00 and Sunday -> next Monday when roll_weekend, else the
        day itself (the user's rule: only BTC trades weekends, counted forward)
    """
    out = []
    for t in sysd["trades"]:
        if t["pnl"] is None:
            continue
        ts = parse_dt(t["entry"] if bucket == "entry" else (t["exit"] or t["entry"]))
        if ts is None:
            continue
        d, rolled, tail = book_day(ts, roll_weekend)
        if start is not None and d < start:
            continue
        if end is not None and d >= end:
            continue
        out.append((ts, t, d, rolled, tail))
    out.sort(key=lambda x: x[0])
    return out


def equity_stats(rs):
    """Given an ordered list of R results, return cumulative-curve stats."""
    cum = 0.0
    peak = 0.0
    maxdd = 0.0
    curve = [0.0]
    for r in rs:
        cum += r
        curve.append(round(cum, 4))
        peak = max(peak, cum)
        maxdd = max(maxdd, peak - cum)
    return {"net": round(cum, 4), "max_dd": round(maxdd, 4), "curve": curve}


def dd_and_streaks(seq):
    """Drawdown + losing streaks for a time-ordered sequence of (ts, R).

    TWO different questions, reported TOGETHER (the user, 2026-10-07: "no need to
    change definition, maybe both display together"):

      * `max_dd`       = deepest peak-to-trough of the cumulative curve — how much
                         was given back overall.  May span weeks and contain winners.
                         This is what a DD budget is measured against.
      * `max_dd_chain` = the longest UNBROKEN run of losing trades, in R — how much
                         was lost in a row.  Same run as `streak`.
      * `streak`       = that run with its length, R and from/to timestamps.

    Neither replaces the other; both are always returned.

    A flat/win trade resets the streak; a zero-R trade is not a loss either.
    Ties on length keep the run that lost more.
    """
    order = sorted(seq, key=lambda x: (x[0] is None, x[0]))
    rs = [r for _, r in order]
    eq = equity_stats(rs)
    best = {"n": 0, "R": 0.0, "from": None, "to": None}
    cur_n, cur_R, cur_from = 0, 0.0, None
    for ts, r in order:
        if r is not None and r < 0:
            cur_n += 1
            cur_R += r
            if cur_from is None:
                cur_from = ts
            if (cur_n, -round(cur_R, 4)) > (best["n"], -best["R"]):
                best = {"n": cur_n, "R": round(cur_R, 4), "from": cur_from, "to": ts}
        else:
            cur_n, cur_R, cur_from = 0, 0.0, None
    return {
        # `max_dd` stays the peak-to-trough equity drawdown (the DD-budget number,
        # and what every existing consumer expects).  The losing CHAIN is reported
        # alongside it — never instead of it — so the two are read together:
        #   max_dd        = how much was given back (peak -> trough)
        #   max_dd_chain  = how much was lost in a row (the longest unbroken run)
        "max_dd": eq["max_dd"],
        "max_dd_chain": round(abs(best["R"]), 4),
        "max_dd_chain_n": best["n"],
        "net": eq["net"],
        "curve": eq["curve"],
        "streak": {
            "n": best["n"],
            "R": best["R"],
            "from": _ts_str(best["from"]),
            "to": _ts_str(best["to"]),
        },
    }


def _ts_str(v):
    """Timestamps here are datetimes in the app, but the function is also used
    with plain sortable keys in tests — never blow up on either."""
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    return str(v)


def aggregate_system(sysd, start, end, bucket="entry", roll_weekend=False, redmap=None):
    """Per-day + weekly scoreboard for ONE system over [start, end)."""
    rows = trades_in_range(sysd, start, end, bucket=bucket, roll_weekend=roll_weekend)
    days = defaultdict(list)
    for ts, t, d, rolled, tail in rows:
        days[d].append((t, rolled, tail))

    day_list = []
    ordered_rs = []
    for i in range(7):
        d = start + dt.timedelta(days=i)
        tl = sorted(days.get(d, []), key=lambda x: parse_dt(x[0]["entry"]) or dt.datetime.max)
        rs = [t["R"] for t, _, _ in tl]
        ordered_rs.extend(rs)
        red = None
        if redmap:
            red = redmap.get(d.isoformat())
        day_list.append({
            "date": d.isoformat(),
            "wd": WEEKDAYS_EN[d.weekday()],
            "wd_zh": WEEKDAYS_ZH[d.weekday()],
            "chips": [{"R": t["R"], "pnl": t["pnl"], "side": t["side"],
                       "entry": t["entry"], "exit": t["exit"],
                       "exit_label": t["exit_label"], "exit_cat": t["exit_cat"],
                       "bars": t["bars"], "id": t["id"],
                       "weekend_rolled": rl, "ny_tail": tl_} for t, rl, tl_ in tl],
            "net_R": round(sum(rs), 4) if rs else 0.0,
            "pnl": round(sum(t["pnl"] for t, _, _ in tl), 2) if tl else 0.0,
            "n": len(tl),
            "red": red,
        })

    wins = [r for r in ordered_rs if r > 0]
    losses = [r for r in ordered_rs if r < 0]
    eq = equity_stats(ordered_rs)
    gross_win = sum(r for r in wins)
    gross_loss = -sum(r for r in losses)
    best = max(day_list, key=lambda x: x["net_R"]) if day_list else None
    worst = min(day_list, key=lambda x: x["net_R"]) if day_list else None
    # does this report actually span the requested week?
    rng = sysd.get("range") or [None, None]
    lo = core_dt(rng[0]); hi = core_dt(rng[1])
    covered = True
    if lo is None:
        covered = False
    elif hi is not None and (hi.date() < start):
        covered = False
    elif lo is not None and lo.date() > end:
        covered = False
    return {
        "id": sysd["id"],
        "label": sysd["label"],
        "symbol": sysd["symbol"],
        "risk": sysd["risk"],
        "risk_source": sysd["risk_source"],
        "risk_key": sysd.get("risk_key"),
        "risk_report_unit": sysd.get("risk_report_unit"),
        "risk_mismatch": sysd.get("risk_mismatch"),
        "range": rng,
        "covered": covered,

        "days": day_list,
        "summary": {
            "n": len(ordered_rs),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / len(ordered_rs), 1) if ordered_rs else None,
            "net_R": eq["net"],
            "net_usd": round(sum(x[1]["pnl"] for x in rows), 2) if rows else 0.0,
            "max_dd_R": eq["max_dd"],
            "curve": eq["curve"],
            "gross_win_R": round(gross_win, 4),
            "gross_loss_R": round(gross_loss, 4),
            "profit_factor_R": round(gross_win / gross_loss, 3) if gross_loss else None,
            "expectancy_R": (round(eq["net"] / len(ordered_rs), 4) if ordered_rs else None),
            "best_day": {"date": best["date"], "net_R": best["net_R"]} if best else None,
            "worst_day": {"date": worst["date"], "net_R": worst["net_R"]} if worst else None,
            "trading_days": sum(1 for d in day_list if d["n"] > 0),
            "red_days_traded": sum(1 for d in day_list if d["red"] and d["n"] > 0),
            "red_days_blocked": sum(1 for d in day_list if d["red"] and d["n"] == 0),
        },
        "exit_mix": dict(Counter(x[1]["exit_label"] for x in rows)),
    }


def aggregate_combo(sysds, start, end, bucket="entry", roll_weekend=False, redmap=None,
                    weights=None):
    """Mode 3: merge several systems into one portfolio sequence."""
    weights = weights or {}
    merged = []
    per_sys = []
    for s in sysds:
        w = float(weights.get(s["id"], 1.0))
        rows = trades_in_range(s, start, end, bucket=bucket, roll_weekend=roll_weekend)
        for ts, t, d, rolled, tail in rows:
            merged.append((ts, t, s, w, d, rolled, tail))
        per_sys.append({"id": s["id"], "label": s["label"], "weight": w,
                        "n": len(rows), "net_R": round(sum(x[1]["R"] * w for x in rows), 4)})
    # portfolio drawdown is driven by CLOSE order
    merged_close = sorted(
        merged,
        key=lambda x: parse_dt(x[1]["exit"] or x[1]["entry"]) or dt.datetime.max)
    seq = [t["R"] * w for _, t, _, w, _, _, _ in merged_close]
    eq = equity_stats(seq)

    days = defaultdict(list)
    for ts, t, s, w, d, rolled, tail in merged:
        days[d].append((ts, t, s, w, rolled, tail))

    day_list = []
    for i in range(7):
        d = start + dt.timedelta(days=i)
        tl = sorted(days.get(d, []), key=lambda x: x[0])
        rs = [t["R"] * w for _, t, _, w, _, _ in tl]
        day_list.append({
            "date": d.isoformat(), "wd": WEEKDAYS_EN[d.weekday()], "wd_zh": WEEKDAYS_ZH[d.weekday()],
            "chips": [{"R": t["R"] * w, "R_raw": t["R"], "sys": s["label"], "side": t["side"],
                       "entry": t["entry"], "exit": t["exit"],
                       "exit_label": t["exit_label"], "exit_cat": t["exit_cat"],
                       "weekend_rolled": rl, "ny_tail": tl_} for _, t, s, w, rl, tl_ in tl],
            "net_R": round(sum(rs), 4) if rs else 0.0,
            "n": len(tl),
            "red": redmap.get(d.isoformat()) if redmap else None,
        })

    wins = [r for r in seq if r > 0]
    losses = [r for r in seq if r < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    return {
        "id": "__combo__",
        "label": "COMBO",
        "members": per_sys,
        "days": day_list,
        "summary": {
            "n": len(seq), "wins": len(wins), "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / len(seq), 1) if seq else None,
            "net_R": eq["net"],
            "max_dd_R": eq["max_dd"],
            "curve": eq["curve"],
            "profit_factor_R": round(gross_win / gross_loss, 3) if gross_loss else None,
            "expectancy_R": (round(eq["net"] / len(seq), 4) if seq else None),
            "trading_days": sum(1 for d in day_list if d["n"] > 0),
            "red_days_traded": sum(1 for d in day_list if d["red"] and d["n"] > 0),
            "red_days_blocked": sum(1 for d in day_list if d["red"] and d["n"] == 0),
        },
        "exit_mix": dict(Counter(x[1]["exit_label"] for x in merged)),
    }


# --------------------------------------------------------------------------
# red-news calendar (parsed from a Pine-script-style calendar file)
# --------------------------------------------------------------------------

ROW_RE = re.compile(r"\(y==(\d{4}) and m==(\d{1,2}) and \(([^)]*?)\)\)")

# verified vs Fed/BLS (see skill us-macro-news-calendar)
FOMC_DECISIONS = {
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29",
    "2026-09-16", "2026-10-28", "2026-12-09",
}
JACKSON_HOLE = {"2026-08-27", "2026-08-28", "2026-08-29"}


def _blocks(text):
    """Split the pine library into {'isNFPCPIDay':.., 'isFOMCFedDay':.., 'isMarketClosed':..}."""
    out = {}
    marks = [(m.start(), m.group(1)) for m in re.finditer(r"export\s+(\w+)\s*\(", text)]
    for i, (pos, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        out[name] = text[pos:end]
    return out


def parse_news_calendar(path):
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    blk = _blocks(text)
    cal = defaultdict(lambda: {"kinds": [], "label": ""})

    def add(y, m, d, kind, label):
        key = "%04d-%02d-%02d" % (y, m, d)
        if kind not in cal[key]["kinds"]:
            cal[key]["kinds"].append(kind)
        if label and label not in cal[key]["label"]:
            cal[key]["label"] = (cal[key]["label"] + " + " + label).strip(" +")

    # NFP / CPI : positional tuple -> index 0 = NFP, index 1 = CPI
    for line in blk.get("isNFPCPIDay", "").splitlines():
        for m in ROW_RE.finditer(line):
            y, mo = int(m.group(1)), int(m.group(2))
            ds = [int(x) for x in re.findall(r"d==(\d{1,2})", m.group(3))]
            if len(ds) >= 2:
                add(y, mo, ds[0], "NFP", "NFP")
                add(y, mo, ds[1], "CPI", "CPI")
            elif len(ds) == 1:
                add(y, mo, ds[0], "NFP/CPI", "NFP/CPI (rescheduled)")

    for line in blk.get("isFOMCFedDay", "").splitlines():
        for m in ROW_RE.finditer(line):
            y, mo = int(m.group(1)), int(m.group(2))
            for dv in re.findall(r"d==(\d{1,2})", m.group(3)):
                d = int(dv)
                key = "%04d-%02d-%02d" % (y, mo, d)
                if key in FOMC_DECISIONS:
                    add(y, mo, d, "FOMC", "FOMC decision")
                elif key in JACKSON_HOLE:
                    add(y, mo, d, "JACKSON", "Jackson Hole")
                else:
                    add(y, mo, d, "FED", "Fed (minutes/speak)")

    for line in blk.get("isMarketClosed", "").splitlines():
        for m in ROW_RE.finditer(line):
            y, mo = int(m.group(1)), int(m.group(2))
            for dv in re.findall(r"d==(\d{1,2})", m.group(3)):
                add(y, mo, int(dv), "HOLIDAY", "US market closed")

    out = {}
    for k, v in cal.items():
        kinds = v["kinds"]
        out[k] = {
            "date": k,
            "kinds": kinds,
            "label": v["label"],
            "is_red": any(x in ("NFP", "CPI", "NFP/CPI", "FOMC") for x in kinds),
            "is_fed": "FED" in kinds,
            "is_holiday": "HOLIDAY" in kinds,
            "severity": ("holiday" if "HOLIDAY" in kinds else
                         "red" if any(x in ("NFP", "CPI", "NFP/CPI", "FOMC") for x in kinds) else
                         "fed" if "FED" in kinds or "JACKSON" in kinds else "none"),
        }
    return out


# --------------------------------------------------------------------------
# folder scan
# --------------------------------------------------------------------------

SCAN_EXT = (".xlsx", ".xlsm", ".csv", ".html", ".htm")

# --------------------------------------------------------------------------
# Report header meta — Expert (the .ex5 / strategy name) and Company (broker).
#
# MT5 saves a Strategy-Tester report as "tl_<hash>.htm" when you press Save-As
# and accept the default name, so the FILENAME says nothing. The header inside
# still says /Expert = SystemB_v560_fix and /Company = FXTM, which is what
# a trader recognises. Parsing the head of the file (not the trade table) keeps
# this cheap enough to run on every scan.
# --------------------------------------------------------------------------
_META_CACHE = {}
_META_CACHE_MAX = 512

BROKER_SHORT = (
    ("forextime", "FXTM"), ("fxtm", "FXTM"),
    ("axicorp", "Axi"), ("axitrader", "Axi"), ("axi", "Axi"),
    ("cmcmarkets", "CMC"), ("cmc", "CMC"),
    
    ("icmarkets", "ICMarkets"), ("pepperstone", "Pepperstone"),
    ("exness", "Exness"), ("tradeday", "TradeDay"),
)


def short_broker(company):
    """'Some Broker Limited' -> short name; unknown names pass through."""
    c = str(company or "").strip()
    if not c:
        return ""
    low = re.sub(r"[^a-z0-9]", "", c.lower())
    for key, short in BROKER_SHORT:
        if key in low:
            return short
    return c


def _decode_head(raw):
    """Same encoding rules as _read_text(), applied to a byte slice."""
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


def header_meta(path, limit=160000):
    """{expert, company, broker, symbol, period, period_short} from an MT5 HTML head.

    Cached on (path, size, mtime).  Non-HTML files return {} — an xlsx report
    names itself, so there is nothing to rescue there.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".htm", ".html"):
        return {}
    try:
        st = os.stat(path)
    except OSError:
        return {}
    key = (os.path.abspath(path), st.st_size, int(st.st_mtime))
    hit = _META_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        with open(path, "rb") as fh:
            props = _props_from_html(_decode_head(fh.read(limit)))
    except Exception:
        props = {}
    meta = {
        "expert": props.get("Expert") or props.get("專家") or "",
        "company": props.get("Company") or props.get("公司") or "",
        "symbol": props.get("Symbol") or props.get("交易品種") or props.get("品種") or "",
        "period": props.get("Period") or props.get("期間") or props.get("週期") or "",
    }
    meta["broker"] = short_broker(meta["company"])
    meta["period_short"] = str(meta["period"]).split("(")[0].strip()
    if len(_META_CACHE) > _META_CACHE_MAX:
        _META_CACHE.clear()
    _META_CACHE[key] = meta
    return meta


def scan_folder(folder):
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    for f in sorted(glob.glob(os.path.join(folder, "*"))):
        if os.path.splitext(f)[1].lower() not in SCAN_EXT:
            continue
        name, broker, sym, rdate = split_filename(os.path.basename(f))
        meta = header_meta(f)
        # "tl_<hash>.htm" (MT5's default Save-As name) carries no meaning at all,
        # so fall back to the 專家/Expert printed inside the report.  A filename
        # that DOES say something (StrategyX_build80_...) keeps its own name and only
        # gains the broker from the header.
        generic = not broker and not sym and not rdate
        hash_name = re.match(
            r"^(?:mt5[_\-\s]*)?(?:tl[_\-\s]*[0-9a-f]{6,10}"
            r"|reporttester[_\-\s]*\d*|report[_\-\s]*\d*)$",
            str(name).strip(), re.I)
        if meta:
            if not sym:
                sym = meta.get("symbol") or ""
            if not broker:
                broker = meta.get("broker") or ""
            if generic and hash_name and meta.get("expert"):
                name = meta["expert"]
        try:
            st = os.stat(f)
        except OSError:
            continue
        out.append({
            "path": os.path.abspath(f),
            "file": os.path.basename(f),
            "name": name,
            "tag": name,
            "broker": broker,
            "company": meta.get("company") or "",
            "expert": meta.get("expert") or "",
            "sym": sym,
            "symbol_meta": meta.get("symbol") or "",
            "period": meta.get("period_short") or "",
            "generic": generic,
            "export_date": rdate,
            "size": st.st_size,
            "mtime": dt.datetime.fromtimestamp(st.st_mtime).isoformat(sep=" ", timespec="seconds"),
        })
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def discover_weeks(sysds):
    ws = set()
    for s in sysds:
        for t in s["trades"]:
            for k in ("entry", "exit"):
                d = parse_dt(t.get(k))
                if d:
                    ws.add(week_start_of(d.date(), roll_weekend=False))
    return sorted(ws)


# --------------------------------------------------------------------------
# Google-Sheet style export
# --------------------------------------------------------------------------

def export_grid(agg_list, week_start, fmt="R"):
    """Build a TSV grid: rows = systems, columns = Mon..Sun + totals.

    Header stays on ONE line (no embedded newlines) so it pastes cleanly into a
    Google Sheet.  fmt="R" -> "+1R -1R" cells, fmt="USD" -> raw dollars.
    """
    hdr = (["System"]
           + ["%s %s" % (WEEKDAYS_EN[i], (week_start + dt.timedelta(days=i)).strftime("%d/%m"))
              for i in range(7)]
           + ["Trades", "Net", "MaxDD", "Win%"])
    lines = ["\t".join(hdr)]
    for a in agg_list:
        row = [a["label"]]
        for d in a["days"]:
            if fmt == "R":
                cell = " ".join(fmt_R(c["R"]) for c in d["chips"])
            else:
                cell = " ".join("%+d" % round(c["pnl"]) for c in d["chips"])
            if d["red"] and d["red"]["is_red"]:
                cell = ("[NEWS] " + cell) if cell else "[NEWS] —"
            row.append(cell)
        s = a["summary"]
        row += [str(s["n"]), "%+.2fR" % s["net_R"], "%.2fR" % s["max_dd_R"],
                ("%.1f%%" % s["win_rate"]) if s["win_rate"] is not None else "—"]
        lines.append("\t".join(row))
    return "\n".join(lines)


def summarize_week(agg_list, week_start):
    """Plain-text weekly digest for chat / sheet notes."""
    e = (week_start + dt.timedelta(days=6)).strftime("%d/%m")
    s0 = week_start.strftime("%d/%m")
    out = ["WEEK %s - %s" % (s0, e), ""]
    for a in sorted(agg_list, key=lambda x: -x["summary"]["net_R"]):
        s = a["summary"]
        out.append("%-22s %+6.2fR  n=%-3d  W/L=%d/%d  DD=%.2fR  %s" % (
            a["label"][:22], s["net_R"], s["n"], s["wins"], s["losses"],
            s["max_dd_R"], ("WR %.0f%%" % s["win_rate"]) if s["win_rate"] is not None else ""))
    return "\n".join(out)
