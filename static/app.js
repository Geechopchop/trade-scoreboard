/* Trade Scoreboard — frontend
   Modes: 1 LIVE · 2 COMPARE · 3 COMBO · 4 WEEKS (official week/month board)
          5 ANALYSIS (weekday / skip-day / health) · 6 COMPASS (4-leg book)
   Theme: CYBER-SYNC HUD (default) / dim (optional softer dark) */
"use strict";

const S = {
  mode: "2",
  start: null,          // "YYYY-MM-DD" (week Monday)
  bucket: "entry",
  roll: false,
  theme: "cyber",
  sel: new Set(),       // selected system ids (paths)
  live: new Set(),      // live-flagged ids
  labels: {},           // id -> label
  lib: [],              // scan rows
  payload: null,
  hist: null,
  histBusy: false,
  weights: {},
  dstop: 0,             // daily MaxDD limit in R for the COMBINED account (0 = off)
  maxpos: 2,            // how many positions the COMBINED account may hold at once
  dedup: true,          // same-time signals -> take ONE only (NQ M5 > NQ > U30); tick box disables
  per_sys_dd: false,         // Per-system DD mode: per-system daily DD + family-scoped dedup
  showVer: false,       // library: show old versions too
  openTags: new Set(),  // per-system expansion of old versions
  mark: new Set(),      // multi-delete marks (NOT the board ticks)
  pickDel: false,       // click-to-mark mode
};

const $ = (id) => document.getElementById(id);
const el = (t, c, h) => { const e = document.createElement(t); if (c) e.className = c; if (h != null) e.innerHTML = h; return e; };
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[m]));
const WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const WDZ = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/* NB: never use Date#toISOString() on these — it converts LOCAL midnight to UTC
   and shifts the whole calendar back a day on any UTC+ timezone (HKT!). */
const pad = (n) => String(n).padStart(2, "0");
const ymd = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const parseYmd = (iso) => { const p = String(iso).slice(0, 10).split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); };
const addDays = (iso, n) => { const d = parseYmd(iso); d.setDate(d.getDate() + n); return ymd(d); };

const fmtR = (v) => {
  if (v == null) return "—";
  const a = Math.abs(v);
  let s;
  /* snap within 2% to a clean ±1R: a -1977 loss against a 2000 risk unit is "1R"
     to a trader, and printing "-0.99R" just adds noise. Genuine partial exits
     (-0.3R, +0.4R) are far outside the tolerance and still show as-is. */
  if (Math.abs(a - 1) <= 0.02) s = "1R";
  else s = (Math.round(a * 100) / 100).toFixed(2).replace(/0$/, "").replace(/\.$/, "") + "R";
  return (v > 0 ? "+" : v < 0 ? "-" : "") + s;
};
const fmtEV = (v) => {
  if (v == null || !isFinite(Number(v))) return "—";
  const n = Number(v);
  return (n > 0 ? "+" : "") + n.toFixed(3) + "R";
};
const cls = (v) => (v > 0.0001 ? "p" : v < -0.0001 ? "n" : "z");
const dstr = (iso) => { const p = String(iso).slice(0, 10).split("-"); return p[2] + "/" + p[1]; };

/* ── year × month:combo.by_month = {"2026-01":{net_R,n}} → year × month table ──
   Rows are years (newest first), columns 1..12 + Year total, plus a Total row so the
   monthly rhythm of a whole year is readable at a glance. */
const ymTable = (byMonth) => {
  const bm = byMonth || {};
  const keys = Object.keys(bm);
  if (!keys.length) return "";
  const years = [...new Set(keys.map(k => k.slice(0, 4)))].sort().reverse();
  const sign = (v) => (v > 0.05 ? "p" : v < -0.05 ? "n" : "z");
  const cell = (v, n) => (n ? `<td class="${sign(v)}">${v > 0 ? "+" : ""}${v.toFixed(1)}</td>` : `<td class="z">·</td>`);
  const tot = Array(12).fill(0);
  let grand = 0;
  let body = "";
  years.forEach((y) => {
    let sum = 0;
    let cells = "";
    for (let m = 1; m <= 12; m++) {
      const d = bm[`${y}-${pad(m)}`] || { net_R: 0, n: 0 };
      sum += d.net_R || 0;
      tot[m - 1] += d.net_R || 0;
      cells += cell(d.net_R || 0, d.n);
    }
    grand += sum;
    body += `<tr><th>${y}</th>${cells}<td class="ym-t ${sign(sum)}">${sum > 0 ? "+" : ""}${sum.toFixed(1)}</td></tr>`;
  });
  let trow = "";
  for (let m = 1; m <= 12; m++)
    trow += `<td class="${sign(tot[m - 1])}">${tot[m - 1] ? (tot[m - 1] > 0 ? "+" : "") + tot[m - 1].toFixed(1) : "·"}</td>`;
  body += `<tr class="ym-sum"><th>Total</th>${trow}<td class="ym-t ${sign(grand)}">${grand > 0 ? "+" : ""}${grand.toFixed(1)}</td></tr>`;
  const head = Array.from({ length: 12 }, (_, i) => `<th>${i + 1}</th>`).join("");
  return `<div class="ym-wrap"><div class="ym-h">Monthly results (combined) · unit R</div>
    <table class="ym"><thead><tr><th>Year</th>${head}<th>Year total</th></tr></thead><tbody>${body}</tbody></table></div>`;
};

/* ── transport ────────────────────────────────────────────────────────────
   ONE api surface, two back-ends:
     • native  — the desktop .exe (pywebview): calls go straight into Python
                 through window.pywebview.api. NO http, NO localhost socket.
     • web     — `python app.py`: the same calls go over HTTP.
   ───────────────────────────────────────────────────────────────────────── */
const NATIVE_HINT = (location.protocol === "file:") || /[?&]native=1/.test(location.search);
const isNative = () => !!(window.pywebview && window.pywebview.api);
const nativeReady = new Promise((res) => {
  if (!NATIVE_HINT) return res(false);
  if (isNative()) return res(true);
  window.addEventListener("pywebviewready", () => res(true), { once: true });
  setTimeout(() => res(isNative()), 6000);
});

function splitPath(path) {
  const s = String(path);
  const i = s.indexOf("?");
  const cmd = (i < 0 ? s : s.slice(0, i)).replace(/^\/?api\//, "").replace(/\/+$/, "");
  const q = {};
  if (i >= 0) for (const [k, v] of new URLSearchParams(s.slice(i + 1))) q[k] = v;
  return [cmd, q];
}

async function api(path, opts) {
  if (isNative()) {
    const [cmd, query] = splitPath(path);
    let body = {};
    if (opts && opts.body) { try { body = JSON.parse(opts.body); } catch (e) { body = {}; } }
    try { return await window.pywebview.api.call(cmd, query, body); }
    catch (e) { return { ok: false, error: String(e) }; }
  }
  const r = await fetch(path, opts);
  const t = await r.text();
  try { return JSON.parse(t); } catch (e) { return { ok: false, error: t.slice(0, 300) }; }
}
const post = (p, body) => api(p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

async function fetchText(path) {
  if (isNative()) {
    const [cmd, query] = splitPath(path);
    const r = await window.pywebview.api.call(cmd, query, {});
    return (r && r.__text__) || "";
  }
  const r = await fetch(path);
  return await r.text();
}

/* base64 in 32k chunks — String.fromCharCode.apply blows the arg limit on a
   whole file at once (a 65 KB report needs ~65k arguments). */
function toB64(buf) {
  const b = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return btoa(s);
}

async function uploadFile(name, buf) {
  if (isNative()) return await window.pywebview.api.upload({ filename: name }, { b64: toB64(buf) });
  const r = await fetch("/api/upload/" + encodeURIComponent(name), { method: "POST", body: buf });
  return await r.json();
}

/* ─────────────────────────── theme ────────────────────────── */
function applyTheme(t) {
  // Default is the CYBER-SYNC HUD; "dim" is the optional softer dark theme.
  // Legacy saved values ("bw" / "ink") fall back to the cyber default.
  S.theme = (t === "dim") ? "dim" : "cyber";
  document.documentElement.dataset.theme = S.theme;
  $("btnTheme").textContent = S.theme === "cyber" ? "◐ Cyber" : "◑ Dim";
}
function toggleTheme() { applyTheme(S.theme === "cyber" ? "dim" : "cyber"); persist(); }

/* ─────────────────────────── boot ─────────────────────────── */
async function boot() {
  await nativeReady;                 // in the desktop app the Python bridge must exist first
  const b = await api("/api/boot");
  S.bucket = b.config.bucket || "entry";
  S.roll = !!b.config.roll_weekend;
  S.mode = ["1", "2", "3", "4", "5", "6"].includes(String(b.config.mode)) ? String(b.config.mode) : "2";
  S.labels = b.state.labels || {};
  S.live = new Set(b.state.live || []);
  S.sel = new Set(b.state.selected || []);
  S.weights = b.state.weights || {};
  S.dstop = parseFloat(b.state.dstop) || 0;
  S.maxpos = parseInt(b.state.maxpos, 10);
  if (!isFinite(S.maxpos)) S.maxpos = 2;      // default max concurrent positions
  if (S.maxpos < 0) S.maxpos = 0;
  S.dedup = b.state.dedup !== false;          // default ON; tick box disables
  S.per_sys_dd = !!b.state.per_sys_dd;                 // Per-system DD per-system daily DD
  applyTheme(b.config.theme || "cyber");
  $("bucket").value = S.bucket;
  $("roll").checked = S.roll;
  $("cfgReports").value = b.config.reports_dir;
  $("cfgVault").value = b.config.vault;
  $("cfgNews").value = b.config.news_file;
  if ($("cfgSweep")) $("cfgSweep").value = (b.config.sweep_roots || []).join("\n");
  // Always open on this Hong Kong week (through tomorrow) so a stale saved
  // week cannot hide the most recent day.  He can still change weeks after.
  S.start = b.this_week;
  setMode(S.mode, true);
  renderWeekPick(b.weeks || []);
  await refreshLib(true);
  if (!S.sel.size) selectNewest();
  persist();
  await refresh();
  staleLivePrompt();
}

/* pick the newest report of every distinct system tag (the compare set) */
function selectNewest() {
  const byTag = newestByTag();
  S.sel.clear();
  for (const t in byTag) S.sel.add(byTag[t].path);
}
function arrivedTs(r) {
  const s = String((r && r.mtime) || "").replace(" ", "T");
  const t = Date.parse(s);
  return isFinite(t) ? t : 0;
}
function isFresh(r, hours) {
  const h = hours == null ? 36 : hours;
  const t = arrivedTs(r);
  return t > 0 && (Date.now() - t) < h * 3600 * 1000;
}
function arrivedLabel(r) {
  const exp = r.export_date ? dstr(r.export_date) : "";
  const mt = String(r.mtime || "");
  const md = mt ? dstr(mt.slice(0, 10)) : "";
  const hm = mt.length >= 16 ? mt.slice(11, 16) : "";
  if (exp && md && exp !== md) return "Tested to" + exp + "  · imported" + md + (hm ? " " + hm : "");
  if (exp && hm && isFresh(r, 36)) return exp + "  · today" + hm;
  return exp || (md ? (md + (hm ? " " + hm : "")) : "?");
}
function newerReport(a, b) {
  if (!a) return b;
  if (!b) return a;
  const ta = arrivedTs(a), tb = arrivedTs(b);
  if (isFresh(a, 36) || isFresh(b, 36)) {
    if (tb !== ta) return tb > ta ? b : a;
  }
  const da = a.export_date || "", db = b.export_date || "";
  if (db !== da) return db > da ? b : a;
  return tb >= ta ? b : a;
}
function newestByTag() {
  const out = {};
  for (const r of S.lib) {
    if (r.error) continue;
    const t = famOf(r.tag || r.name);
    out[t] = newerReport(out[t], r);
  }
  return out;
}

function weekStartIso() {
  const d = new Date();
  const dn = (d.getDay() + 6) % 7;
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - dn);
  return ymd(d);
}
function reportGroupKey(r) {
  const file = String((r && (r.file || r.name)) || (r && r.path) || "").split(/[\\/]/).pop();
  const m = file.match(/^(.*)_(\d{4}-\d{2}-\d{2})(?:_[0-9a-fA-F]{6,})?\.[^.]+$/);
  if (m) return m[1];
  return file.replace(/\.[^.]+$/, "") || "(unnamed)";
}
function isJunkReport(r) {
  const file = String((r && (r.file || r.name)) || "").split(/[\\/]/).pop().toLowerCase();
  if (file.startsWith("tradescoreboard_") && file.endsWith(".pdf")) return true;
  if (file.includes("chord_book")) return true;
  return false;
}
function isThisWeekReport(r) {
  if (!r || isJunkReport(r)) return false;
  const ws = weekStartIso();
  if (r.export_date && String(r.export_date).slice(0, 10) >= ws) return true;
  const md = String(r.mtime || "").replace("T", " ").slice(0, 10);
  return md >= ws;
}
function olderVersionRows() {
  const groups = {};
  for (const r of S.lib) {
    if (!r || r.error) continue;
    const k = reportGroupKey(r);
    (groups[k] = groups[k] || []).push(r);
  }
  const drop = [];
  for (const k of Object.keys(groups)) {
    const rows = groups[k];
    const fresh = rows.filter(isThisWeekReport);
    if (!fresh.length) { drop.push.apply(drop, rows); continue; }
    const best = fresh.reduce((a, b) => newerReport(a, b));
    for (const r of rows) if (r.path !== best.path) drop.push(r);
  }
  return drop;
}
function toggleMark(id) {
  S.mark.has(id) ? S.mark.delete(id) : S.mark.add(id);
  renderLib();
  syncMarkBar();
}
function syncMarkBar() {
  const b = $("btnDelMarked");
  if (b) {
    const n = S.mark.size;
    b.textContent = "Delete marked (" + n + ")";
    b.disabled = n === 0;
    b.classList.toggle("hidden", !S.pickDel && n === 0);
  }
  const p = $("btnPickDel");
  if (p) {
    p.className = "mini" + (S.pickDel ? " on" : "");
    p.textContent = S.pickDel ? "Exit multi-delete" : "Multi-delete";
  }
  const rail = document.querySelector(".rail");
  if (rail) rail.classList.toggle("pickdel", !!S.pickDel);
}

function renderWeekPick(weeks) {
  const sel = $("weekPick");
  sel.innerHTML = "";
  for (const w of weeks) {
    const o = el("option"); o.value = w; o.textContent = weekTitle(w);
    sel.appendChild(o);
  }
  sel.value = S.start;
}

function weekTitle(iso) {
  const d = parseYmd(iso);
  const end = parseYmd(addDays(iso, 6));
  const wk = isoWeek(d);
  return `W${wk} ${dstr(iso)} – ${pad(end.getDate())}/${pad(end.getMonth() + 1)}`;
}
function isoWeek(d) {
  const t = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const dn = (t.getDay() + 6) % 7;
  t.setDate(t.getDate() - dn + 3);
  const ft = new Date(t.getFullYear(), 0, 4);
  const fdn = (ft.getDay() + 6) % 7;
  ft.setDate(ft.getDate() - fdn + 3);
  return 1 + Math.round((t - ft) / (7 * 864e5));
}
const shiftWeek = (iso, n) => addDays(iso, 7 * n);

/* ─────────────────────── library sidebar ─────────────────── */
async function refreshLib(force) {
  const res = await api("/api/scan" + (force ? "?force=1" : ""));
  S.lib = res.rows || [];
  for (const r of S.lib) if (r.live) S.live.add(r.path);   // merge server-known live flags
  renderLib();
  renderCmpBar();
}

function renderLib() {
  const q = ($("search").value || "").toLowerCase();
  const onlySel = $("selOnly").dataset.on === "1";
  const list = $("libList");
  list.innerHTML = "";
  const groups = {};
  let n = 0, nHid = 0;
  for (const r of S.lib) {
    if (r.hidden) { nHid++; if (!S.showVer) continue; }
    if (onlySel && !S.sel.has(r.path)) continue;
    const hay = (r.file + " " + (r.tag || "") + " " + (r.name || "") + " " + (r.symbol || "") + " "
      + (r.broker || "") + " " + (r.period || "") + " " + (S.labels[r.path] || "")).toLowerCase();
    if (q && !hay.includes(q)) continue;
    n++;
    const g = famOf(r.tag || r.name) || "(unnamed)";
    (groups[g] = groups[g] || []).push(r);
  }
  const freshRows = S.lib.filter((r) => !r.error && !r.hidden && isFresh(r, 36))
    .filter((r) => {
      const hay = (r.file + " " + (r.tag || "") + " " + (r.name || "") + " " + (r.symbol || "") + " "
        + (r.broker || "") + " " + (r.period || "") + " " + (S.labels[r.path] || "")).toLowerCase();
      if (q && !hay.includes(q)) return false;
      if (onlySel && !S.sel.has(r.path)) return false;
      return true;
    })
    .slice()
    .sort((a, b) => arrivedTs(b) - arrivedTs(a));
  if (freshRows.length) {
    const head = el("div", "fgroup", `▾ Fresh today<span class="cnt">${freshRows.length}  files (by import time)</span>`);
    head.title = "Recently imported reports. Test end date may be old, so they pin on top.";
    list.appendChild(head);
    for (const r of freshRows) list.appendChild(libRow(r, 0));
  }
  const keys = Object.keys(groups).sort((a, b) => {
    const fa = Math.max(0, ...groups[a].map(arrivedTs));
    const fb = Math.max(0, ...groups[b].map(arrivedTs));
    const aFresh = groups[a].some((r) => isFresh(r, 36));
    const bFresh = groups[b].some((r) => isFresh(r, 36));
    if (aFresh !== bFresh) return bFresh ? 1 : -1;
    if (aFresh && bFresh && fb !== fa) return fb - fa;
    return a.localeCompare(b);
  });
  for (const g of keys) {
    const rows = groups[g].slice().sort((a, b) => {
      const dt = arrivedTs(b) - arrivedTs(a);
      if (dt) return dt;
      return (b.export_date || "").localeCompare(a.export_date || "");
    });
    const open = S.showVer || S.openTags.has(g);
    const shown = open ? rows : rows.slice(0, 1);
    const older = rows.length - 1;
    const head = el("div", "fgroup",
      `${open ? "▾" : "▸"} ${esc(g)} <span class="cnt">${
        older ? (open ? rows.length + " files (click to collapse)" : `Latest · plus ${older} older versions (click to expand)`)
              : "1 file"}</span>`);
    head.title = older
      ? "Click to expand all versions — keep old files and select them to compare"
      : "This system has only one report";
    if (older) {
      head.classList.add("clickable");
      head.onclick = (e) => {
        e.stopPropagation();
        S.openTags.has(g) ? S.openTags.delete(g) : S.openTags.add(g);
        renderLib();
      };
    }
    list.appendChild(head);
    for (const r of shown) list.appendChild(libRow(r, open ? 0 : older));
  }
  const hid = S.lib.filter((r) => r.hidden).length;
  $("libFoot").innerHTML = `${n}  shown · selected<b>${S.sel.size}</b>`
    + (S.pickDel ? `  · marked<b>${S.mark.size}</b>` : "")
    + (hid ? `  · hidden<b>${hid}</b> <a id="unhideAll" class="linkbtn">Unhide all</a>` : "")
    + `<br><span style="color:var(--mut2)">${S.pickDel
      ? "Multi-delete: click to mark, then Delete marked. Click Exit to cancel."
      : "Right-click = rename / hide / delete one. Use Multi-delete for many."}</span>`;
  syncMarkBar();
  const ua = document.getElementById("unhideAll");
  if (ua) ua.onclick = async () => {
    const paths = S.lib.filter((r) => r.hidden).map((r) => r.path);
    if (!paths.length) return;
    await doHide(paths, false);
    flash(`Restored<b>${paths.length}</b>  hidden report(s).`, "ok");
  };
  $("selOnly").dataset.on = onlySel ? "1" : "0";
  $("selOnly").className = "mini" + (onlySel ? " on" : "");
  $("selOnly").textContent = onlySel ? "Show all" : "Selected only";
  $("selAllVer").dataset.on = S.showVer ? "1" : "0";
  $("selAllVer").className = "mini" + (S.showVer ? " on" : "");
  $("selAllVer").textContent = S.showVer ? "Latest only" : "Show all versions";
}

function libRow(r, moreCount) {
  const on = S.sel.has(r.path);
  const live = S.live.has(r.path);
  const hid = !!r.hidden;
  const marked = S.mark.has(r.path);
  const row = el("div", "frow" + (on ? " on" : "") + (r.error ? " err" : "") + (live ? " live" : "") + (hid ? " hid" : "") + (marked ? " mark" : ""));
  const cb = el("input"); cb.type = "checkbox";
  cb.checked = S.pickDel ? marked : on;
  cb.onclick = (e) => { e.stopPropagation(); S.pickDel ? toggleMark(r.path) : toggle(r.path); };
  const st = el("span", "star" + (live ? " on" : ""), live ? "★" : "☆");
  st.title = "Mark as LIVE (shown in mode 1)";
  st.onclick = (e) => { e.stopPropagation(); toggleLive(r.path); };
  const meta = el("div", "meta");
  const nm = el("div", "nm", esc(labOf(r.path) || r.name || r.file)
    + (hid ? '<span class="tag-hid">Hidden</span>' : "")
    + (moreCount ? `<span class="vbadge">+${moreCount}  comparable</span>` : ""));
  nm.title = r.file || "";
  // Sub-line: BROKER first, then symbol / timeframe / trade count / date.
  // MT5 saves tester reports as "tl_<hash>.htm", so the broker inside the file
  // is the only thing that tells two reports apart at a glance.
  const bits = [];
  bits.push(`<b style="color:var(--fg);font-weight:600">${esc(r.broker || "Unknown broker")}</b>`);
  if (r.symbol || r.sym) bits.push(esc(String(r.symbol || r.sym).split(":").pop()));
  if (r.period) bits.push(esc(r.period));
  bits.push(r.trade_count != null ? r.trade_count + "t" : "…");
  bits.push(esc(arrivedLabel(r)));
  const sub = r.error ? `<span style="color:var(--fg)">⚠ ${esc(r.error.slice(0, 40))}</span>`
    : bits.join(" · ")
      + (r.dropped ? ' · <span style="color:var(--fg)">Dropped</span>' : "");
  meta.appendChild(nm); meta.appendChild(el("div", "sub", sub));
  row.appendChild(cb); row.appendChild(st); row.appendChild(meta);
  row.onclick = () => { S.pickDel ? toggleMark(r.path) : toggle(r.path); };
  row.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); openCtx(e, r.path); };
  return row;
}

const labOf = (id) => S.labels[id] || "";

/* System FAMILY = the tag with its version suffix stripped: "SystemA_v4.0",
   "SystemA_v3.4", "SystemA_v3.2" are all "SystemA".  MT5 exports name the tag after the
   EA version, so grouping on the raw tag put every version in its own group and
   old versions never collapsed — which is exactly why comparing them felt like
   it needed deleting files.  A version token needs a literal v ("V8.0", "_v4.0")
   so a real name like "Zenith-44" is left alone. */
const famOf = (tag) => {
  const t = String(tag == null ? "" : tag);
  const m = t.replace(/[_\- ]?v\d+(?:[._]\d+)*$/i, "");
  return (m && m !== t) ? m : t;
};

function toggle(id) { S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id); renderLib(); renderCmpBar(); persist(); refresh(); }
function toggleLive(id) { S.live.has(id) ? S.live.delete(id) : S.live.add(id); renderLib(); persist(); refresh(); }
async function rename(id) {
  const r = S.lib.find((x) => x.path === id);
  const cur = labOf(id) || (r && r.name) || "";
  const v = prompt("Display name:", cur);
  if (v === null) return;
  S.labels[id] = v.trim();
  renderLib(); renderCmpBar(); persist(); refresh();
}

/* Fallback label for a report that is not (yet) in the library list: keep the
   system+version head of the filename and drop the broker/symbol/date tail, e.g.
   "SystemA_v4.0_CMCMARKETS_NDAQ100_2026-09-30_e2592.xlsx" -> "SystemA_v4.0".
   Without this a compare pill showed the whole 60-char filename. */
const tagOf = (f) => {
  const s = String(f);
  const m = s.match(/^(.+?)_[A-Z][A-Za-z0-9]*_/);
  return m ? m[1] : s.replace(/\.[a-z0-9]+$/i, "");
};

/* ── compare bar: always shows WHAT is being compared ────── */
function renderCmpBar() {
  const bar = $("cmpbar");
  bar.innerHTML = "";
  bar.appendChild(el("span", "lead", "Comparing"));
  const ids = [...S.sel];
  if (!ids.length) {
    bar.appendChild(el("span", "none", "No system selected → tick on the left, or Latest per system"));
  }
  for (const id of ids) {
    const r = S.lib.find((x) => x.path === id) || {};
    const nm = labOf(id) || r.name || tagOf(baseName(id));
    const isLive = S.live.has(id);
    const p = el("span", "cpill" + (isLive ? " live" : ""));
    p.title = id;
    p.innerHTML = `${isLive ? '<span class="star">★</span>' : ""}${esc(nm)}
      <span style="color:var(--mut2);font-weight:400">${r.export_date ? dstr(r.export_date) : ""}</span>
      <span class="x" title="Remove from compare">✕</span>`;
    p.querySelector(".x").onclick = () => toggle(id);
    bar.appendChild(p);
  }
  if (ids.length > 1) {
    const b = el("button", "mini", "Clear all");
    b.onclick = () => { S.sel.clear(); renderLib(); renderCmpBar(); persist(); refresh(); };
    bar.appendChild(b);
  }
}

/* The ★ LIVE flag is a FILE path, so uploading this week's report leaves ★ on
   last week's version — mode 1 then shows a stale system.  Detect it, say it,
   and offer one click to move the flag (never move it silently: which build he
   actually runs is his call). */
function staleLive() {
  const out = [];
  for (const p of S.live) {
    const r = S.lib.find((x) => x.path === p);
    if (!r || r.error) continue;
    const tag = famOf(r.tag || r.name);
    const newest = S.lib.filter((x) => !x.error && !x.hidden && famOf(x.tag || x.name) === tag)
      .reduce((best, x) => newerReport(best, x), null);
    if (newest && newest.path !== p) out.push({ old: r, new: newest });
  }
  return out;
}
function fixStaleLive(list) {
  for (const x of list) { S.live.delete(x.old.path); S.live.add(x.new.path); }
  renderLib(); renderCmpBar(); persist(); refresh();
  flash(`★ LIVE switched to<b>${esc(list[0].new.name)}</b>(${dstr(list[0].new.export_date)})`, "ok");
}
function staleLivePrompt() {
  const st = staleLive();
  if (!st.length) return;
  const x = st[0];
  flash(`★ LIVE points at an <b>old version</b>:${esc(x.old.name)}(${dstr(x.old.export_date)})`
    + (st.length > 1 ? `  and${st.length} systems` : "")
    + `  → latest is<b>${esc(x.new.name)}</b>(${dstr(x.new.export_date)}) `
    + `<button class="mini primary" id="staleFix">Move ★ to latest</button>`, "ok");
  const b = document.getElementById("staleFix");
  if (b) b.onclick = () => { clearTimeout(flash._t); $("banner").classList.add("hidden"); fixStaleLive(staleLive()); };
}

/* ── hide (reversible) / delete to Recycle Bin ───────────── */
function flash(msg, kind) {
  $("banner").className = "banner" + (kind === "err" ? " err" : kind === "ok" ? " ok" : "");
  $("banner").innerHTML = msg;
  $("banner").classList.remove("hidden");
  clearTimeout(flash._t);
  flash._t = setTimeout(() => $("banner").classList.add("hidden"), 6000);
}

function closeCtx() { const m = document.getElementById("ctxmenu"); if (m) m.remove(); }
function closeConfirm() { const b = document.getElementById("confirmbox"); if (b) b.remove(); }

function openCtx(ev, path) {
  closeCtx();
  const r = S.lib.find((x) => x.path === path) || {};
  const hid = !!r.hidden;
  const m = el("div", "ctxmenu");
  m.id = "ctxmenu";
  m.innerHTML = `<div class="ctx-head">${esc((S.labels[path] || r.name || r.file || "").slice(0, 46))}</div>
    <button data-a="rename">✎ Rename (display only)</button>
    <button data-a="hide">${hid ? "👁 Unhide" : "🙈 Hide (keeps file, reversible)"}</button>
    <button data-a="del" class="danger">🗑 Delete → recycle bin</button>`;
  document.body.appendChild(m);
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.min(ev.clientX, window.innerWidth - w - 8) + "px";
  m.style.top = Math.min(ev.clientY, window.innerHeight - h - 8) + "px";
  m.onclick = (e) => e.stopPropagation();
  m.querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      const a = b.dataset.a; closeCtx();
      if (a === "rename") return rename(path);
      if (a === "hide") return doHide([path], !hid);
      if (a === "del") return confirmDelete([path]);
    };
  });
}
document.addEventListener("click", closeCtx);
document.addEventListener("contextmenu", (e) => { if (!e.target.closest(".frow")) closeCtx(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeCtx(); closeConfirm(); } });

async function doHide(paths, hidden) {
  if (!paths.length) return;
  await post("/api/hide", { paths, hidden });
  for (const p of paths) {
    const r = S.lib.find((x) => x.path === p);
    if (r) r.hidden = hidden;
    if (hidden) S.sel.delete(p);
  }
  renderLib(); renderCmpBar(); refresh(); persist();
}

function confirmDelete(paths) {
  closeConfirm();
  const names = paths.map(baseName);
  const box = el("div", "drawer");
  box.id = "confirmbox";
  box.innerHTML = `<div class="drawer-in">
    <h3>Delete${paths.length}  report(s)?</h3>
    <p class="hint">Files move to the <b>recycle bin</b> (recoverable), not permanent delete.</p>
    <div class="del-list">${names.slice(0, 12).map((n) => `<div>${esc(n)}</div>`).join("")}
      ${names.length > 12 ? `<div>… plus${names.length - 12}  more</div>` : ""}</div>
    <div class="row"><button class="mini danger" id="cfYes">Move to recycle bin</button>
      <button class="mini" id="cfNo">Cancel</button></div></div>`;
  document.body.appendChild(box);
  box.querySelector("#cfNo").onclick = closeConfirm;
  box.onclick = (e) => { if (e.target === box) closeConfirm(); };
  box.querySelector("#cfYes").onclick = async () => {
    const b = box.querySelector("#cfYes");
    b.disabled = true; b.textContent = "Working…";
    const r = await post("/api/delete", { paths });
    closeConfirm();
    for (const p of paths) { S.sel.delete(p); S.mark.delete(p); }
    await refreshLib(true);
    renderLib(); renderCmpBar(); persist(); refresh();
    let msg = `🗑 Moved to recycle bin: <b>${r.recycled || 0}</b>  .`;
    if (r.rejected && r.rejected.length) msg += `<br>⚠ Rejected${r.rejected.length}  :${esc(r.rejected[0].why)}`;
    if (r.failed && r.failed.length) msg += `<br>⚠ Failed${r.failed.length}  :${esc(String(r.failed[0]).slice(0, 120))}`;
    flash(msg, r.failed && r.failed.length ? "err" : "ok");
  };
}

async function runPickedSystem() {
  const r = await post("/api/picked", { selected: [...S.sel], preview: true });
  if (!r || r.ok === false) {
    flash("⚠ " + esc((r && r.error) || "Picked-systems failed"), "err");
    return;
  }
  if (!(r.move_reports > 0)) {
    flash("Selected systems already fill the library; nothing unselected to move.", "ok");
    return;
  }
  closeConfirm();
  const names = r.names || [];
  const box = el("div", "drawer");
  box.id = "confirmbox";
  box.innerHTML = `<div class="drawer-in">
    <h3>Picked systems: move unselected reports?</h3>
    <p class="hint">Keep selected <b>${r.kept}</b> file(s); move <b>${r.move_reports}</b> unselected report(s) (plus chart sidecars) to backup — not delete.<br><code>${esc(r.backup || "")}</code></p>
    <div class="del-list">${names.slice(0, 12).map((n) => `<div>${esc(n)}</div>`).join("")}
      ${r.more ? `<div>… plus${r.more}  more</div>` : ""}</div>
    <div class="row"><button class="mini primary" id="cfYes">Move to backup</button>
      <button class="mini" id="cfNo">Cancel</button></div></div>`;
  document.body.appendChild(box);
  box.querySelector("#cfNo").onclick = closeConfirm;
  box.onclick = (e) => { if (e.target === box) closeConfirm(); };
  box.querySelector("#cfYes").onclick = async () => {
    const b = box.querySelector("#cfYes");
    b.disabled = true; b.textContent = "Working…";
    const res = await post("/api/picked", { selected: [...S.sel], preview: false });
    closeConfirm();
    if (!res || res.ok === false) {
      flash("⚠ " + esc((res && res.error) || "Move failed"), "err");
      return;
    }
    await refreshLib(true);
    const still = new Set((S.lib || []).map((x) => x.path));
    for (const p of [...S.sel]) if (!still.has(p)) S.sel.delete(p);
    for (const p of [...S.mark]) if (!still.has(p)) S.mark.delete(p);
    renderLib(); renderCmpBar(); persist(); refresh();
    let msg = `Picked systems: kept <b>${res.kept || 0}</b>, moved <b>${res.moved || 0}</b> → <code>${esc(res.backup || "")}</code>`;
    if (res.partial || (res.failed && res.failed.length)) {
      const why = (res.failed && res.failed[0] && (res.failed[0].why || res.failed[0].path)) || "Some files could not move (maybe in use)";
      msg += `<br>⚠${res.failed.length}  could not move:${esc(String(why).slice(0, 160))}`;
    }
    flash(msg, res.failed && res.failed.length ? "err" : "ok");
  };
}

function persist() {
  post("/api/state", {
    labels: S.labels, live: [...S.live], selected: [...S.sel],
    weights: S.weights, bucket: S.bucket, roll_weekend: S.roll, mode: S.mode,
    week: S.start, theme: S.theme, dstop: S.dstop, maxpos: S.maxpos, dedup: S.dedup, per_sys_dd: !!S.per_sys_dd,
  });
}

/* ─────────────────────── load + dispatch ─────────────────── */
async function refresh() {
  if (S.mode === "4") return loadHistory();
  if (S.mode === "5") return loadAnalysis();
  if (S.mode === "6") return loadCompass();
  return load();
}

async function load() {
  const ids = [...S.sel];
  $("banner").classList.add("hidden");
  if (!ids.length) { S.payload = null; renderAll(); return; }
  const q = new URLSearchParams({ start: S.start, bucket: S.bucket, roll: S.roll ? "1" : "0", ids: ids.join("\n") });
  const p = await api("/api/week?" + q.toString());
  S.payload = p;
  if (p.errors && p.errors.length) {
    $("banner").classList.remove("hidden");
    $("banner").className = "banner err";
    $("banner").innerHTML = "⚠ " + p.errors.map((e) => esc(baseName(e.id) + " — " + e.error)).join("<br>");
  }
  renderAll();
}
const baseName = (p) => String(p).split(/[\\/]/).pop();
// a missing field must never throw inside a template literal: it aborts the whole
// render and leaves the WEEKS tab stuck on "Computing each week…" for ever.
const num = (v, d = 0) => (typeof v === "number" && isFinite(v)) ? v : d;

async function loadHistory() {
  const ids = [...S.sel];
  $("banner").classList.add("hidden");
  if (!ids.length) { S.hist = null; renderAll(); return; }
  if (S.histBusy) {
    // a request that never came back must not freeze the WEEKS tab for ever
    if (S.histStart && Date.now() - S.histStart > 15000) { S.histBusy = false; S.histStart = 0; S.histQueued = false; }
    else { S.histQueued = true; return; }
  }
  S.histBusy = true;
  S.histStart = Date.now();
  $("viewWeeks").innerHTML = `<div class="panel">Computing each week…</div>`;
  const q = new URLSearchParams({ ids: ids.join("\n"), bucket: S.bucket, roll: S.roll ? "1" : "0",
                                  dstop: String(S.dstop || 0),
                                  maxpos: String(isFinite(parseInt(S.maxpos, 10)) ? parseInt(S.maxpos, 10) : 2),
                                  dedup: S.dedup === false ? "0" : "1",
                                  per_sys_dd: S.per_sys_dd ? "1" : "0" });
  try {
    const r = await api("/api/history?" + q.toString());
    if (r && r.ok === false && r.error) throw new Error(r.error);
    S.hist = r; S.histErr = null;
  } catch (e) {
    S.histErr = (e && e.message) ? e.message : String(e);
    if (!S.hist || !S.hist.weeks) S.hist = { weeks: [], systems: [], errors: [] };
  } finally {
    S.histBusy = false;                       // ALWAYS release the latch
  }
  if (S.histQueued) { S.histQueued = false; return loadHistory(); }
  if (S.histErr) {
    $("banner").className = "banner err";
    $("banner").classList.remove("hidden");
    $("banner").innerHTML = "⚠ Week compute failed:" + esc(S.histErr);
  }
  try { renderAll(); } catch (e) {
    $("viewWeeks").innerHTML = `<div class="panel">Weeks computed, but render failed:<br><b>${esc((e && e.message) ? e.message : String(e))}</b><br><br>Report this message to fix it.</div>`;
  }
}

/* ─────────────────────────── render ──────────────────────── */
function renderAll() {
  if (S.mode === "4") return renderWeeksView();
  if (S.mode === "5") return renderAnalysisView();
  if (S.mode === "6") return renderCompassView();
  hideLabViews();
  $("viewWeeks").classList.add("hidden");
  $("newsStrip").classList.remove("hidden");
  const p = S.payload;
  const vc = $("viewCards"), vt = $("viewWeeks");
  vt.innerHTML = "";
  if (!p) {
    $("weekLabel").textContent = weekTitle(S.start);
    $("weekSub").textContent = "No system selected";
    $("newsStrip").innerHTML = "";
    vc.className = "view";
    vc.innerHTML = `<div class="panel" style="grid-column:1/-1">Select one or more MT5 reports on the left to see the scoreboard.<br><br>
      <span style="color:var(--mut2)">1) Select systems on the left (Latest per system is fastest) → 2) Switch modes 1 LIVE / 2 COMPARE / 3 COMBO / 4 WEEKS / 5 ANALYSIS / 6 COMPASS
      <span style="color:var(--mut2)">1) Select systems on the left (Latest per system is fastest) → 2) Switch modes 1–6 above → 3) Read daily R; weekly net is top-right on each card.<br>Or drop .xlsx / .csv / .htm here. ⇩ PDF always exports the Mode 4 week/month board.</span></div>`;
    $("insights").innerHTML = "";
    $("ledger").innerHTML = "";
    return;
  }
  $("weekLabel").textContent = weekTitle(p.start);
  if (p.weeks && p.weeks.length) renderWeekPick(p.weeks);
  $("weekSub").innerHTML = `${esc(p.start)} → ${esc(p.end)}  · book by:${p.bucket === "entry" ? "entry" : "exit"}`
    + `${p.roll_weekend ? "  · roll weekend" : ""}  · showing HKT (MT5 stamps are server time)`;
  renderNews(p);
  renderLanes(p);
  renderInsights(p);
  renderLedger(p);
}
const dayIso = (start, i) => addDays(start, i);

function renderNews(p) {
  const box = $("newsStrip");
  box.innerHTML = "";
  for (let i = 0; i < 7; i++) {
    const iso = dayIso(p.start, i);
    const red = p.redmap[iso];
    const sev = red ? red.severity : "none";
    const weekend = i >= 5;
    const c = el("div", "nscell " + (weekend ? "weekend " : "") +
      (sev === "red" ? "red" : sev === "holiday" ? "holiday" : sev === "fed" ? "fed" : ""));
    let ev = "";
    if (red) ev = `<div class="ev">${sev === "red" ? "🔴" : sev === "holiday" ? "⚫" : "🟠"} ${esc(red.label)}</div>`;
    else ev = `<div class="ev" style="color:var(--mut2);font-weight:400">—</div>`;
    c.innerHTML = `<div class="d">${WD[i]} (${WDZ[i]})</div><div class="dd">${iso.slice(8)}</div>${ev}`;
    box.appendChild(c);
  }
}

function chipHtml(c, opt) {
  const v = c.R;
  const forced = c.exit_cat && !["sltp", "open"].includes(c.exit_cat) ? " forced" : "";
  const mark = c.weekend_rolled ? "ᵂ" : (c.ny_tail ? "ᵗ" : "");
  const note = c.weekend_rolled ? "\n[Weekend trade → booked this week]\n" : (c.ny_tail ? "\n[NY Friday tail → HKT Saturday early]\n" : "");
  const exact = (typeof v === "number") ? `${fmtR(v)}      (exact${v.toFixed(4)}R)` : "";
  const pnl = (c.pnl == null) ? "" : `\nPnL = ${Math.round(c.pnl)}`;
  const title = note + `${opt && opt.sys ? opt.sys + " · " : (c.sys ? c.sys + " · " : "")}${c.side}\nentry ${c.entry || "?"}\nexit  ${c.exit || "?"}\nreason: ${c.exit_label || "—"}`
    + exact + pnl + `\nrisk unit = ${opt && opt.risk ? Math.round(opt.risk) : "?"}`;
  const small = (opt && opt.small) ? " sm" : "";
  return `<span class="chip ${cls(v)}${forced}${small}" title="${esc(title)}">${fmtR(v)}<i class="mk">${mark}</i></span>`;
}

/* one lane per system: big NET on the right, big chips across the days */
function laneHtml(o) {
  const sm = o.summary || {};
  const unc = o.covered === false;
  const net = sm.net_R == null ? 0 : sm.net_R;
  const riskTip = o.riskTip || "";
  const head = `<div class="lane-head">
      <div class="lane-id">
        <div class="lane-name">${o.live ? '<span class="lv">★</span> ' : ""}${esc(o.label)}${o.tag ? " " + o.tag : ""}</div>
        <div class="lane-meta" title="${esc(riskTip)}">${esc(o.meta || "")}</div>
      </div>
      <div class="lane-right">
        <div class="lane-kpi"><div class="k">MaxDD</div><div class="v">${o.dd == null ? "—" : o.dd.toFixed(2) + "R"}</div></div>
        <div class="lane-kpi"><div class="k">Win%</div><div class="v">${sm.win_rate == null ? "—" : sm.win_rate.toFixed(0) + "%"}</div></div>
        <div>
          <div class="bigsum ${unc ? "z" : cls(net)}">${unc ? "—" : fmtR(net)}</div>
          <div class="lane-sub">Week net R</div>
        </div>
      </div>
    </div>`;
  const days = (o.days || []).map((d, i) => dayCellBig(d, { risk: o.risk, small: !!o.chipSmall }, i)).join("");
  return `<div class="lane${unc ? " dim" : ""}">${head}<div class="lane-days">${days}</div></div>`;
}

function dayCellBig(d, opt, i) {
  const red = d.red ? " red" : "";
  const dh = `<div class="dh"><span class="dt">${WD[i]}</span><span>${dstr(d.date)}${d.red ? (d.red.severity === "red" ? " 🔴" : d.red.severity === "holiday" ? " ⚫" : " 🟠") : ""}</span></div>`;
  if (!d.n) {
    const t = d.red ? (d.red.is_red ? "NO TRADE (news)" : d.red.is_holiday ? "NO TRADE (holiday)" : "no trade")
      : (i >= 5 ? "—" : "no trade");
    return `<div class="dcell${red}">${dh}<div class="dchips"><span class="notrade">${esc(t)}</span></div><div class="dnet z"></div></div>`;
  }
  const chips = d.chips.map((c) => chipHtml(c, opt)).join("");
  const net = d.net_R;
  return `<div class="dcell${red}">${dh}<div class="dchips">${chips}</div>
    <div class="dnet ${cls(net)}">${d.n > 1 ? "Δ " + fmtR(net) : ""}</div></div>`;
}

function renderLanes(p) {
  const box = $("viewCards");
  box.className = "view lanes";
  box.classList.remove("hidden");
  let rows = p.systems;
  let note = "";
  if (S.mode === "1") {
    const live = rows.filter((s) => S.live.has(s.id));
    if (live.length) rows = live;
    else note = `<div class="panel">No ★ LIVE system; showing all selected. Click ☆ on the left to mark LIVE.</div>`;
    rows = rows.slice().sort((a, b) => (S.live.has(b.id) ? 1 : 0) - (S.live.has(a.id) ? 1 : 0));
  }
  if (!rows.length) { box.innerHTML = note + `<div class="panel">No systems to show.</div>`; return; }
  let h = "";
  if (note) h += note;

  // Σ of everything selected (or everything shown in mode 1)
  if (rows.length > 1) {
    const tot = { days: [], summary: { n: 0, net_R: 0, wins: 0, losses: 0 }, risk: rows[0].risk };
    for (let i = 0; i < 7; i++) {
      let n = 0, net = 0; const chips = [];
      for (const s of rows) {
        const d = s.days[i]; n += d.n; net += d.net_R;
        chips.push(...d.chips.map((c) => ({ ...c, sys: s.label })));
      }
      tot.days.push({ n, net_R: net, chips, red: p.redmap[dayIso(p.start, i)], date: dayIso(p.start, i) });
      tot.summary.n += n; tot.summary.net_R += net;
    }
    h += laneHtml({
      label: "Σ All together (unweighted)", tag: "", live: false,
      meta: `${rows.length}  systems combined ·${tot.summary.n} trades`,
      summary: tot.summary, days: tot.days, dd: null, chipSmall: true,
      riskTip: "Treat all systems above as one account for this week. See DD in mode 3 COMBO.",
    });
  }
  for (const s of rows) {
    const sm = s.summary;
    const unc = s.covered === false;
    const riskTip = s.risk_source === "fixed"
      ? `1R =${Math.round(s.risk)}(fixed · config.json risk_unit)\nAll systems on this board use this 1R, so R is comparable`
        + (s.risk_mismatch ? `\n\n⚠ This report's own preset is${Math.round(s.risk_report_unit)},\n   still scoring with${Math.round(s.risk)}` : "")
      : `1R =${Math.round(s.risk)}(${s.risk_source === "properties" ? "from report " + (s.risk_key || "") : (String(s.risk_source).indexOf("per_system") === 0 ? "this system's stop" : "estimated")})`;
    h += laneHtml({
      label: s.label, tag: "", live: S.live.has(s.id),
      meta: unc ? `⚠ This report does not cover this week (${String((s.range || [])[0] || "?").slice(0, 10)} → ${String((s.range || [])[1] || "?").slice(0, 10)})`
        : `${s.symbol} · ${sm.n} trades · 1R=${Math.round(s.risk)}${s.risk_source === "fixed" ? " fixed" : (s.risk_source === "properties" ? " (preset)" : (String(s.risk_source).indexOf("per_system") === 0 ? " (System)" : " (estimated)"))}${s.risk_mismatch ? " ⚠" : ""}`
          + (sm.profit_factor_R != null ? ` · PF ${sm.profit_factor_R >= 999 ? "∞" : sm.profit_factor_R.toFixed(2)}` : "")
          + (sm.expectancy_R != null ? ` · Expectancy ${fmtEV(sm.expectancy_R)}` : ""),
      summary: sm, days: s.days, dd: sm.max_dd_R, risk: s.risk, riskTip,
    });
  }
  if (S.mode === "3" && p.combo && p.systems.length >= 1) {
    const c = p.combo, sm = c.summary;
    h += laneHtml({
      label: "⊕ COMBO (combined account)", tag: "", live: false,
      meta: c.members.map((m) => esc(m.label.slice(0, 16)) + (m.weight !== 1 ? "@" + m.weight : "")).join(" + ")
        + ` · ${sm.n} trades`
        + (sm.profit_factor_R != null ? ` · PF ${sm.profit_factor_R >= 999 ? "∞" : sm.profit_factor_R.toFixed(2)}` : "")
        + (sm.expectancy_R != null ? ` · Expectancy ${fmtEV(sm.expectancy_R)}` : ""),
      summary: sm, days: c.days, dd: sm.max_dd_R,
    });
  }
  h += `<p class="legend">W = weekend trade (this week) · T = NY Friday tail (HKT Sat early) · Dashed = non SL/TP exit (filter / news / timeout / forced) · Hover chip for times<br>
    <b>Solid = loss, outlined = win</b> (high-contrast chips)</p>`;
  box.innerHTML = h;
}

/* ── MODE 4: every week at once ──────────────────────────── */
function renderWeeksView() {
  hideLabViews();
  const vc = $("viewCards"); vc.classList.add("hidden"); vc.innerHTML = "";
  $("newsStrip").classList.add("hidden");
  $("insights").innerHTML = "";
  $("ledger").innerHTML = "";
  $("ledger").classList.add("hidden");
  const box = $("viewWeeks");
  box.classList.remove("hidden");
  const h = S.hist;
  $("weekLabel").textContent = "All weeks";
  if (!h || !h.weeks || !h.weeks.length) {
    $("weekSub").textContent = "No system selected";
    box.innerHTML = `<div class="panel">Select one or more systems to list <b>each week's score</b> — one row per week, one cell per system; rightmost is week total.<br><br>
      <span style="color:var(--mut2)">This page is all weeks at once: losing streaks and who offsets whom.</span></div>`;
    return;
  }
  const sys = h.systems;
  const combo = h.combo || null;
  $("weekSub").innerHTML = `${h.start} → ${h.end} · ${h.weeks.length} weeks${h.truncated ? ` (of ${h.weeks_total} weeks, showing latest ${h.weeks.length} weeks)` : ""}  · showing HKT (MT5 stamps are server time)`;

  // per-week combined net (server-side; only systems whose report covers the week)
  const comb = {};
  for (const w of h.weeks) {
    const b = combo && combo.by_week && combo.by_week[w];
    // carry the WHOLE server object through — re-projecting it to
    // {net_R,n,cov} here silently dropped max_dd_R / streak / dd_run_R, which
    // is why the Σ column showed no DD even after the backend started sending it.
    if (b) { comb[w] = { net_R: b.net_R, n: b.n, cov: b.systems,
                         max_dd_R: b.max_dd_R, streak: b.streak,
                         dd_run_R: b.dd_run_R }; continue; }
    let net = 0, n = 0, cov = 0;
    for (const s of sys) {
      const x = s.by_week[w];
      if (!x || !x.in_range) continue;
      cov++; net += x.net_R; n += x.n;
    }
    comb[w] = { net_R: net, n, cov };
  }
  const weeksDesc = h.weeks.slice().reverse();

  let t = "";

  // ── THE COMBINED NUMBER: everything selected, merged into one account ──
  if (combo && sys.length) {
    const cs = combo.streak || {}, cw = combo.week_streak || {};
    t += `<div class="combocard">
      <div class="cc-head">
        <div class="cc-title">Σ Combined account (${sys.length} systems)</div>
        <div class="cc-sub">${combo.n} trades · ${combo.weeks_traded} weeks with trades · span ${h.weeks.length} weeks<br>
          Each system fixed 1R =${Math.round(sys[0].risk)}, so R adds directly</div>
      </div>
      <div>
        <div class="bigsum ${cls(combo.net_R)}">${fmtR(combo.net_R)}</div>
        <div class="lane-sub">Combined total Net R</div>
      </div>
      <div class="cc-dd">
        <div class="cc-kpi bad ddstar">
          <div class="k">Longest losing streak (trades)</div>
          <div class="v n">${cs.n || 0} trades</div>
          <div class="s"><b>${fmtR(cs.R || 0)}</b>${cs.from ? " · " + String(cs.from).slice(0, 10) + " → " + String(cs.to).slice(0, 10) : ""}</div>
        </div>
        <div class="cc-kpi bad">
          <div class="k">Worst single day</div>
          <div class="v n">${num(combo.filters && combo.filters.worst_day_R).toFixed(2)}R</div>
          <div class="s">Deepest day total (after day-stop / max positions)</div>
        </div>
        <div class="cc-kpi bad">
          <div class="k">Longest losing streak (weeks)</div>
          <div class="v n">${cw.n || 0} weeks</div>
          <div class="s">${cw.R ? fmtR(cw.R) : "—"}${cw.from ? " · " + String(cw.from).slice(0, 10) + " from" : ""}</div>
        </div>
        <div class="cc-kpi">
          <div class="k">Trade MaxDD (peak→trough)</div>
          <div class="v">${num(combo.max_dd_trade_R).toFixed(2)}R</div>
          <div class="s">May span days with wins in between — not a pure losing streak</div>
        </div>
      </div>
      <div class="cc-kpis">
        <div class="cc-kpi"><div class="k">Weekly drawdown (≠ losing streak)</div><div class="v">${num(combo.max_dd_week_R).toFixed(2)}R</div>
          <div class="s">On weekly equity · longest losing weeks <b>${cw.n || 0}</b> weeks${cw.R ? " " + fmtR(cw.R) : ""}</div></div>
        <div class="cc-kpi"><div class="k">Longest losing streak (trades)</div><div class="v">${cs.n || 0} trades</div>
          <div class="s">${cs.R ? fmtR(cs.R) : "—"}${cs.from ? " · " + cs.from.slice(0, 10) + " from" : ""}</div></div>
        <div class="cc-kpi"><div class="k">DD / earn 1R</div><div class="v">${combo.net_R > 0 ? (combo.max_dd_week_R / combo.net_R).toFixed(3) : "—"}</div>
          <div class="s">Lower is better</div></div>
        <div class="cc-kpi"><div class="k">Avg per week</div><div class="v">${combo.weeks_traded ? fmtR(combo.net_R / combo.weeks_traded) : "—"}</div>
          <div class="s">Combined / weeks with trades</div></div>
        <div class="cc-kpi"><div class="k">Avg per month</div><div class="v">${combo.avg_month_R != null ? fmtR(combo.avg_month_R) : "—"}</div>
          <div class="s">${combo.months_traded || 0} months with trades · best ${combo.best_month ? fmtR((combo.by_month[combo.best_month] || {}).net_R || 0) : "—"} / worst ${combo.worst_month ? fmtR((combo.by_month[combo.worst_month] || {}).net_R || 0) : "—"}</div></div>
        <div class="cc-kpi"><div class="k">Profit Factor</div>
          <div class="v ${combo.profit_factor_R != null && combo.profit_factor_R >= 1.5 ? "p" : (combo.profit_factor_R != null && combo.profit_factor_R < 1.2 ? "n" : "")}">${combo.profit_factor_R == null ? "—" : (combo.profit_factor_R >= 999 ? "∞" : combo.profit_factor_R.toFixed(3))}</div>
          <div class="s">Gross win ${combo.gross_win_R == null ? "—" : combo.gross_win_R.toFixed(0)}R ÷ gross loss ${combo.gross_loss_R == null ? "—" : combo.gross_loss_R.toFixed(0)}R</div></div>
        <div class="cc-kpi"><div class="k">Expectancy</div>
          <div class="v ${cls(combo.expectancy_R)}">${combo.expectancy_R == null ? "—" : fmtEV(combo.expectancy_R)}</div>
          <div class="s">Avg R per trade (incl. losses)</div></div>
        <div class="cc-kpi"><div class="k">Sharpe (weekly)</div><div class="v">${combo.sharpe_week == null ? "—" : combo.sharpe_week.toFixed(2)}</div>
          <div class="s">Weekly net R · ann. √52</div></div>
        <div class="cc-kpi"><div class="k">Sharpe (per trade)</div><div class="v">${combo.sharpe_trade == null ? "—" : combo.sharpe_trade.toFixed(2)}</div>
          <div class="s">${combo.trades_per_year ? Math.round(combo.trades_per_year) + " tr/yr" : "tr/yr —"}</div></div>
      </div>
      ${ymTable(combo.by_month)}
    </div>`;
  }

  // ── THE LADDER: 1 system, +1, +1 … where does another system stop buying
  //    return and start buying drawdown?  ("how much system is too much")
  const lad = h.ladder || [];
  if (lad.length > 1) {
    let worstD = null, bestD = null;
    for (const r of lad) {
      if (r.dd_week_delta == null) continue;
      if (worstD === null || r.dd_week_delta > lad[worstD].dd_week_delta) worstD = lad.indexOf(r);
      if (bestD === null || r.dd_week_delta < lad[bestD].dd_week_delta) bestD = lad.indexOf(r);
    }
    t += `<div class="panel" style="margin-bottom:14px">
      <h4>Add one-by-one → combined DD (order = left checkbox order)</h4>
      <table class="lt ladder"><thead><tr>
        <th>#</th><th>Combo</th><th class="n">This leg Net R</th><th class="n">Combined Net R</th>
        <th class="n">△Net R</th><th class="n">Longest streak</th><th class="n">Worst single day</th>
        <th class="n">Weekly DD</th><th class="n">Δ week DD</th>
        <th class="n">PF</th><th class="n">Sharpe weeks</th>
        <th>Longest losing weeks</th><th class="n">Trade MaxDD</th><th class="n">DD/earn1R</th></tr></thead><tbody>`;
    lad.forEach((r, i) => {
      const cwr = r.week_streak || {};
      const dcls = r.dd_week_delta == null ? "" : (r.dd_week_delta > 0 ? "bad" : "good");
      const mark = (i === worstD && r.dd_week_delta > 0) ? ' <span class="tag red">DD rose most</span>'
        : (i === bestD && r.dd_week_delta < 0) ? ' <span class="tag ok">DD fell</span>' : "";
      t += `<tr class="${r.k === lad.length ? "rn" : ""}">
        <td>${r.k}</td>
        <td>${r.k === 1 ? esc(r.added) : "+ " + esc(r.added)}${mark}</td>
        <td class="n">${fmtR(r.k === 1 ? r.net_R : r.net_added)}</td>
        <td class="n">${fmtR(r.net_R)}</td>
        <td class="n">${fmtR(r.net_R - (i ? lad[i - 1].net_R : 0))}</td>
        <td class="n streak"><b>${r.streak_n || 0}</b> trades / <b>${(r.streak_R || 0).toFixed(2)}R</b></td>
        <td class="n streak">${(r.worst_day_R || 0).toFixed(2)}R</td>
        <td class="n">${num(r.max_dd_week_R).toFixed(2)}R</td>
        <td class="n ${dcls}">${r.dd_week_delta == null ? "—" : (r.dd_week_delta > 0 ? "+" : "") + r.dd_week_delta.toFixed(2) + "R"}</td>
        <td class="n">${r.profit_factor_R == null ? "—" : (r.profit_factor_R >= 999 ? "∞" : r.profit_factor_R.toFixed(2))}</td>
        <td class="n">${r.sharpe_week == null ? "—" : r.sharpe_week.toFixed(2)}</td>
        <td>${cwr.n || 0} weeks${cwr.R ? " / " + fmtR(cwr.R) : ""}</td>
        <td class="n">${num(r.max_dd_trade_R).toFixed(2)}R</td>
        <td class="n">${r.dd_per_R == null ? "—" : r.dd_per_R.toFixed(3)}</td></tr>`;
    });
    t += `</tbody></table>`;
    const last = lad[lad.length - 1], prev = lad[lad.length - 2];
    const d = last.dd_week_delta || 0;
    t += `<p class="legend" style="margin-top:8px">Now ${lad.length}  systems: when adding #${last.k} systems(${esc(last.added)}) ,
      weekly MaxDD ${prev.max_dd_week_R.toFixed(2)}R → <b>${last.max_dd_week_R.toFixed(2)}R</b>
      (<b class="${d > 0 ? "neg" : "pos"}">${d > 0 ? "+" : ""}${d.toFixed(2)}R</b>),
      while adding <b class="pos">${fmtR(last.net_R - prev.net_R)}</b>.<br>
      <b>DD/earn1R</b> from ${prev.dd_per_R == null ? "—" : prev.dd_per_R.toFixed(3)} →
      ${last.dd_per_R == null ? "—" : last.dd_per_R.toFixed(3)}${
        last.dd_per_R != null && prev.dd_per_R != null && last.dd_per_R <= prev.dd_per_R
          ? "(improved: adding this system lowered DD per 1R profit)"
          : (last.dd_per_R != null && prev.dd_per_R != null ? "(worse: adding this system raised DD per 1R profit)" : "")}.</p>`;
    t += `</div>`;
  }

  // ── Sync: systems lockstep vs independent ───────────────────────────────
  const sy = h.sync || null;
  if (sy && sy.labels && sy.labels.length > 1 && sy.ratio != null) {
    const pct = (sy.ratio * 100).toFixed(0);
    // 100% = every system bottoms at the same moment; low = they cover each other
    const tag = sy.ratio >= 0.85 ? ["Lockstep", "bad"]
              : sy.ratio >= 0.6 ? ["Mostly synced", "warn"] : ["Mostly independent", "good"];
    t += `<div class="panel" style="margin-bottom:14px">
      <h4>System sync — combined DD overlaps; it is not a sum</h4>
      <div class="syncrow">
        <div class="synckpi"><div class="k">Sync ratio</div>
          <div class="v ${tag[1]}">${pct}%<span class="tag ${tag[1] === "bad" ? "red" : "ok"}">${tag[0]}</span></div>
          <div class="s">Combined MaxDD <b>${sy.merged_dd_R.toFixed(2)}R</b> ÷ sum of per-system MaxDD
            <b>${sy.sum_individual_dd_R.toFixed(2)}R</b><br>
            100% = systems bottom together | lower = they offset</div></div>
        <div class="synckpi"><div class="k">Co-loss weeks</div>
          <div class="v">${sy.co_loss_weeks_ge2}<span class="s2"> / ${sy.weeks_measured}</span></div>
          <div class="s">2+ systems negative the same week${sy.co_loss_weeks_all ? `(${sy.co_loss_weeks_all} weeks all negative together)` : ""}</div></div>
        <div class="synckpi"><div class="k">Per-system MaxDD</div>
          <div class="v" style="font-size:15px">${sy.individual_dd_R.map((v) => v.toFixed(2) + "R").join(" · ")}</div>
          <div class="s">Sum = ${sy.sum_individual_dd_R.toFixed(2)}R (fully-synced ceiling)</div></div>
      </div>
      <table class="lt sync"><thead><tr><th>Weekly corr</th>`;
    for (const l of sy.labels) t += `<th class="n">${esc(l)}</th>`;
    t += `</tr></thead><tbody>`;
    sy.corr.forEach((row, i) => {
      t += `<tr><td>${esc(sy.labels[i])}</td>`;
      row.forEach((v, k) => {
        const cls = i === k ? "diag" : (v == null ? "" : v > 0.35 ? "bad" : v < -0.1 ? "good" : "");
        t += `<td class="n ${cls}">${v == null ? "—" : v.toFixed(2)}</td>`;
      });
      t += `</tr>`;
    });
    t += `</tbody></table>
      <p class="legend" style="margin-top:6px">Correlation = how aligned two systems' <b>weekly Net R</b> are (1 = lockstep, 0 = none, negative = hedge).
      <b>Red</b> = move together (drawdowns stack); <b>green</b> = opposite (one offsets the other).</p></div>`;
  }

  t += `<div class="legend" style="margin:0 0 8px">One cell per system = <b>that week's Net R</b> (<span style="color:var(--pos)">green=up</span> / <span style="color:var(--neg)">red=down</span>);
    <b>Σ Total</b> = sum of systems that cover the week; next line is combined cumulative R.
      <br><b>Σ row streak = longest consecutive losing trades in the combined week (a win breaks it) and R lost; deepest DD = peak-to-trough that week (wins allowed in between).</b>
     — streaks/DD continue across weeks; the DD under a single-system cell is that system alone.
    <b>Streak</b> = consecutive losing trades in the combined week; <b>Off peak</b> = how far below the equity peak at week end.
    "—" = report does not cover this week (not a zero). Click a row to open that week's daily board.</div>`;
  // ── MM control: per-system RISK WEIGHT feeding the merged (Σ) numbers.
  //    This is a dial, not advice — the app never judges the mix, it recomputes.
  const _wt = (id) => {
    const v = parseFloat((S.weights || {})[id]);
    return (isFinite(v) && v > 0) ? v : 1;
  };
  const anyW = sys.some((s) => _wt(s.id) !== 1);
  t += `<div class="mmbar"><b>Combo weights · MM control</b>
    <span class="mmhint">Risk share per system; <b>only affects Σ combo and ladder</b>, not each system's own ledger</span>`;
  for (const s of sys) {
    const w = _wt(s.id);
    t += `<label class="mmw${w !== 1 ? " on" : ""}" title="${esc(s.label)} risk multiple in the combo (0.25 = quarter risk)">${esc(s.label)}
      <input type="number" class="mmin" data-wid="${esc(s.id)}" value="${w}" min="0.25" max="5" step="0.25">×</label>`;
  }
  t += `<button class="mini" id="mmReset" title="Reset all to 1×">All 1×</button>`;
  t += anyW ? `<span class="mmwarn">Weights on → Σ and ladder below are weighted</span>` : ``;
  t += `</div>`;
  // ── PER-SYSTEM DAILY DD: per-system daily DD (product rule) + family-scoped dedup.
  const _fx = !!S.per_sys_dd;
  t += `<div class="dstopbar${_fx ? " on" : ""}">
    <b>Per-system daily drawdown</b>
    <label class="dsin"><input type="checkbox" id="perSysDdChk"${_fx ? " checked" : ""}> Enable</label>
    <span class="mmhint">Each system/product tracks its own daily DD (default 1R hard); different products may open together; legacy combo 1/1·2/2·3/3 unchanged</span>
  </div>`;
  // ── DAILY MAX DD (day stop): portfolio (old) or per-system (Per-system DD).
  const _ds = parseFloat(S.dstop) || 0;
  const _dinfo = (h.combo && h.combo.day_stop) || null;
  t += `<div class="dstopbar${_ds > 0 ? " on" : ""}">
    <b>${_fx ? "Per-system daily MaxDD" : "Daily MaxDD cap"}</b>
    <label class="dsin">Stop after -<input type="number" id="dstopIn" value="${_ds}" min="0" max="20" step="0.5">  R → done for the day</label>
    <span class="mmhint">${_fx
      ? "Set 1 = each system stops itself after -1R that day; others continue (per-system daily DD)"
      : "Set 2 = once combined day hits -2R, later same-day trades are <b>excluded from the combo</b>"}</span>
    <button class="mini" data-ds="0">Off</button><button class="mini" data-ds="2">2R</button>
    <button class="mini" data-ds="3">3R</button><button class="mini" data-ds="5">5R</button>`;
  if (_dinfo) {
    const _dn = _dinfo.net_R_off, _ddT = _dinfo.max_dd_trade_R_off, _ddW = _dinfo.max_dd_week_R_off;
    const _dNet = h.combo.net_R - _dn, _dT = h.combo.max_dd_trade_R - _ddT, _dW = h.combo.max_dd_week_R - _ddW;
    t += `<div class="dsout">
      <span>Skipped <b>${_dinfo.skipped_n}</b> trades (total <b class="${_dinfo.skipped_R > 0 ? "neg" : "p"}">${fmtR(_dinfo.skipped_R)}</b>,${_dinfo.skipped_R > 0 ? "" : ""})</span>
      <span>Locked <b>${_dinfo.locked_days}</b> / ${_dinfo.days_total} trading days</span>
      <span>Net <b>${fmtR(_dn)}</b> → <b class="${cls(h.combo.net_R)}">${fmtR(h.combo.net_R)}</b> (${_dNet >= 0 ? "+" : ""}${_dNet.toFixed(2)}R)</span>
      <span>Trade DD ${_ddT.toFixed(2)}R → <b class="${_dT > 0 ? "p" : (_dT < 0 ? "neg" : "")}">${num(h.combo.max_dd_trade_R).toFixed(2)}R</b></span>
      <span>Weekly DD ${_ddW.toFixed(2)}R → <b class="${_dW > 0 ? "p" : (_dW < 0 ? "neg" : "")}">${num(h.combo.max_dd_week_R).toFixed(2)}R</b></span>
      <span>Worst day <b class="${_dinfo.worst_day_R_off < _dinfo.worst_day_R - 1e-9 ? "p" : ""}">${(Math.abs(_dinfo.worst_day_R_off) < 1e-9 ? _dinfo.worst_day_R : _dinfo.worst_day_R_off).toFixed(2)}R</b> → <b>${_dinfo.worst_day_R.toFixed(2)}R</b> <span class="dswhy">(Daily MaxDD is this number: the running day total at the moment the limit is hit counts in full, so one trade larger than the limit can still overshoot)</span></span>
    </div>`;
  }
  t += `</div>`;
  // ── MAX CONCURRENT POSITIONS on the COMBINED account: a signal is refused while
  //    this many trades are already open ("margin can't take the 4th one").
  const _mpv = parseInt(S.maxpos, 10);
  const _mp = isFinite(_mpv) ? _mpv : 2;
  const _pinfo = (h.combo && h.combo.pos_stop) || null;
  const _finfo = (h.combo && h.combo.filters) || null;
  t += `<div class="dstopbar posbar${_mp > 0 ? " on" : ""}">
    <b>Max concurrent positions</b>
    <label class="dsin">Max <input type="number" id="maxposIn" value="${_mp}" min="0" max="10" step="1"> positions open at once</label>
    <span class="mmhint">At the cap → new signals are <b>rejected</b> (margin); 0 = unlimited</span>
    <button class="mini" data-mp="0">Off</button><button class="mini" data-mp="1">1</button>
    <button class="mini" data-mp="2">2</button><button class="mini" data-mp="3">3</button>`;
  // the server only fills the sub-objects that were actually computed
  // (solo.day needs a day stop, solo.pos a position cap) — a missing one used to
  // throw here and abort the whole WEEKS render.
  const _solo = _finfo && _finfo.solo;
  const _soloTxt = _solo ? [
    _solo.day ? `Day-stop <b>${fmtR(_solo.day.net_R)}</b> (rej ${num(_solo.day.rejected_n)})` : "",
    _solo.pos ? `Position cap <b>${fmtR(_solo.pos.net_R)}</b> (rej ${num(_solo.pos.rejected_n)})` : "",
    `Both together <b>${fmtR(num(h.combo && h.combo.net_R))}</b>`,
  ].filter(Boolean).join("|") : "";
  if (_pinfo) {
    const _dn = (_finfo && _finfo.net_R_off != null) ? _finfo.net_R_off : h.combo.net_R;
    const _dNet = h.combo.net_R - _dn;
    t += `<div class="dsout">
      <span>Rejected <b>${_pinfo.rejected_n}</b> signal trades (total <b class="${_pinfo.rejected_R > 0 ? "neg" : "p"}">${fmtR(_pinfo.rejected_R)}</b>,${_pinfo.rejected_R > 0 ? "" : ""})</span>
      <span>Peak open <b>${_finfo ? _finfo.peak_open : "—"}</b></span>
      <span>Net <b>${fmtR(_dn)}</b> → <b class="${cls(h.combo.net_R)}">${fmtR(h.combo.net_R)}</b> (${_dNet >= 0 ? "+" : ""}${_dNet.toFixed(2)}R)</span>
      <span>Trade DD ${(_finfo && _finfo.max_dd_trade_R_off != null ? _finfo.max_dd_trade_R_off : h.combo.max_dd_trade_R).toFixed(2)}R → <b>${h.combo.max_dd_trade_R.toFixed(2)}R</b></span>
      <span>Weekly DD ${(_finfo && _finfo.max_dd_week_R_off != null ? _finfo.max_dd_week_R_off : h.combo.max_dd_week_R).toFixed(2)}R → <b>${h.combo.max_dd_week_R.toFixed(2)}R</b></span>
      ${_soloTxt ? `<span>Solo breakdown: ${_soloTxt}</span>` : ""}
    </div>`;
  }
  t += `</div>`;
  // ── SAME-TIME DE-DUPLICATION: when two systems fire at the SAME moment, the account
  //    takes ONE trade only — the highest-priority system (NQ M5 > NQ > U30).  Tick box
  //    turns the rule off; nothing changes until it is on.
  const _dupOn = S.dedup !== false;
  const _dupi = (_finfo && _finfo.rej_dup_n != null) ? _finfo : null;
  t += `<div class="dstopbar dupbar${_dupOn ? " on" : ""}">
    <b>Same-time signals: take one</b>
    <label class="dsin"><input type="checkbox" id="dedupChk"${_dupOn ? " checked" : ""}> Enable</label>
    <span class="mmhint">If two systems signal at the <b>same time</b>, keep the higher-priority one (faster timeframe / ranked symbol); untick = take both</span>`;
  if (_dupi) {
    const _dr = _dupi.rej_dup_R || 0;
    t += `<div class="dsout">
      <span>Same-time collisions <b>${_dupi.dup_groups_total || 0}</b> groups → drop <b>${_dupi.rej_dup_n || 0}</b> trades (total <b class="${_dr > 0 ? "neg" : "p"}">${fmtR(_dr)}</b>,${_dr > 0 ? "" : ""})</span>
      ${(_dupi.solo && _dupi.solo.dup) ? `<span>This rule alone: Net <b>${fmtR(_dupi.solo.dup.net_R)}</b> (rej ${_dupi.solo.dup.rejected_n} trades)</span>` : ""}
    </div>`;
  }
  t += `</div>`;
  // ── THE AUDIT: every signal the settings refused, in time order, with the state
  //    that refused it.  This is what makes the combined result checkable trade by
  //    trade instead of a black box ("exactly which trade will filter").
  if (_finfo && _finfo.filtered && _finfo.filtered.length) {
    const _rows = _finfo.filtered.slice(0, 300);
    t += `<details class="faudit">
      <summary>Filtered trades: <b>${_finfo.filtered_total}</b> trades(Day-stop <b>${_finfo.rej_day_n}</b> · position full <b>${_finfo.rej_pos_n}</b>${_finfo.rej_dup_n ? ` · same-time <b>${_finfo.rej_dup_n}</b>` : ""}${_finfo.rej_news_n ? ` · Red news <b>${_finfo.rej_news_n}</b> trades ${fmtR(_finfo.rej_news_R)}` : ""})— </summary>
      <div class="wk-wrap"><div class="wk-scroll"><table class="lt audit">
        <thead><tr><th>Signal time</th><th>System</th><th class="n">Would-be R</th><th>Reason</th>
          <th>Red news</th><th class="n">Open then</th><th class="n">Day total</th></tr></thead><tbody>`;
    for (const f of _rows) {
      t += `<tr><td class="mono">${esc(f.t)}</td><td>${esc(f.sys || "")}</td>
        <td class="n ${f.R > 0 ? "neg" : "p"}">${(f.R > 0 ? "+" : "") + f.R.toFixed(2)}R</td>
        <td>${f.why === "day" ? "Day-stop (hit daily loss)" : (f.why === "day_hard" ? "Day-stop (hard cap)" : (f.why === "dup" ? "Same-time (take one)" : "Position full (already " + f.open + " open)"))}</td>
        <td>${f.news ? `<span class="nbadge">${esc(f.news)}</span>` : `<span class="mut">—</span>`}</td>
        <td class="n">${f.open}</td><td class="n">${f.day_net_R == null ? "—" : (f.day_net_R > 0 ? "+" : "") + f.day_net_R.toFixed(2) + "R"}</td></tr>`;
    }
    t += `</tbody></table></div></div>
      <div class="mmhint">Time = signal arrival (before entry). Would-be R = P&amp;L if taken: <b>positive = the filter cost you gains</b>.${_finfo.filtered_truncated ? " (list capped at 300 trades)" : ""}</div>
    </details>`;
  }
  // ── red-news vs calm, per system AND combined.  Some systems make their money
  //    through news and some lose it there, so the news days are REPORTED rather
  //    than blanket-blocked — per-system figures stay on that system's raw record.
  if (combo.news_split) {
    const _nrow = (lb, ns) => {
      if (!ns) return "";
      const w = ns.news, c = ns.calm;
      const diff = (w.n ? w.net_R / w.n : 0) - (c.n ? c.net_R / c.n : 0);
      return `<tr><td>${esc(lb)}</td>
        <td class="n">${w.n}</td><td class="n ${cls(w.net_R)}">${fmtR(w.net_R)}</td>
        <td class="n">${w.win_rate == null ? "—" : w.win_rate.toFixed(0) + "%"}</td>
        <td class="n">${c.n}</td><td class="n ${cls(c.net_R)}">${fmtR(c.net_R)}</td>
        <td class="n">${c.win_rate == null ? "—" : c.win_rate.toFixed(0) + "%"}</td>
        <td class="n ${diff < 0 ? "neg" : "p"}">${(diff >= 0 ? "+" : "") + diff.toFixed(3)}R/trade</td></tr>`;
    };
    t += `<div class="newspanel"><b>Red-news vs normal days</b>
      <span class="mmhint">Calendar is day-level (NFP/CPI/FOMC), matched on <b>entry day</b>; each system uses its raw ledger (ignores day-stop / maxpos)</span>
      <div class="wk-wrap"><div class="wk-scroll"><table class="lt news">
        <thead><tr><th>System</th><th class="n">News trades</th><th class="n">News Net</th><th class="n">WR</th>
          <th class="n">Normal trades</th><th class="n">Normal Net</th><th class="n">WR</th>
          <th class="n">Per-trade diff</th></tr></thead><tbody>`;
    for (const s of sys) t += _nrow(s.label, (s.total || {}).news_split);
    t += _nrow("Σ Combo (filters on)", combo.news_split);
    t += `</tbody></table></div></div>
      <div class="mmhint">Per-trade diff = news-day avg R − normal avg R: <b>negative = weaker on red-news days</b>; positive = it likes news.</div>
    </div>`;
  }
  t += `<div class="wk-wrap"><div class="wk-scroll"><table class="wk"><thead><tr>
    <th class="wkcol">Week</th>`;
  for (const s of sys) t += `<th>${esc(s.label)}<br><span style="font-weight:400;text-transform:none">${esc((s.symbol || "").split(":").pop())} · ${Math.round(s.risk)}/R</span></th>`;
  t += `<th class="sumcol">Σ Total</th><th>Trades</th><th>Red days</th></tr></thead><tbody>`;

  // running cumulative of the combined curve — computed BEFORE the rows so each
  // row can show where the merged account stood at the end of that week
  const cumByWeek = {};
  let acc = 0;
  for (const w of h.weeks) { acc += comb[w].net_R; cumByWeek[w] = acc; }
  // the week whose COMBINED intra-week drawdown was deepest — the one to look
  // at when asking "how much system is too much"
  let worstDdw = null, worstDdwV = 0;
  for (const w of weeksDesc) {
    const v = (comb[w] && comb[w].max_dd_R) || 0;
    if (v > worstDdwV) { worstDdwV = v; worstDdw = w; }
  }
  for (const w of weeksDesc) {
    const cur = (w === S.start) ? " class=\"cur\"" : "";
    const meta = h.week_meta[w] || {};
    const c = comb[w];
    t += `<tr${cur}>`;
    t += `<td class="wkcol wkcurbtn" data-week="${w}" title="Jump to this week">
      <b>W${isoWeek(parseYmd(w))}</b> ${dstr(w)}–${dstr(addDays(w, 6))}
      <span class="wksub">${w}</span></td>`;
    for (const s of sys) {
      const b = s.by_week[w];
      if (!b || !b.in_range) { t += `<td><span class="wkc na">—</span></td>`; continue; }
      t += `<td><span class="wkc ${cls(b.net_R)}">${b.n ? fmtR(b.net_R) : "0R"}</span>
        <span class="wksub">${b.n} trades</span>${b.max_dd_R ? `<span class="wkdd" title="This system's peak-to-trough DD inside the week">DD ${b.max_dd_R.toFixed(2)}R</span>` : ""}</td>`;
    }
    const cd = c.max_dd_R || 0, cst = c.streak || {};
    t += `<td class="sumcol"><span class="wksum ${cls(c.net_R)}">${fmtR(c.net_R)}</span>
      <span class="wksub">${c.cov} systems · ${c.n} trades${cd > 0 && w === worstDdw ? ` <span class="tag red">Deepest DD week</span>` : ""}</span>
      <span class="wksub"><b class="ddw" title="Longest consecutive losing trades in the combined week (a win breaks it) and R lost — not peak-to-trough DD.">Streak ${cst.n || 0} trades${cst.R ? " " + fmtR(cst.R) : ""}</b>${cd > 0 ? ` <b class="ddw" title="Combined week peak-to-trough DD R"> DD ${cd.toFixed(2)}R</b>` : ""}${c.dd_run_R > 0.05 ? ` ·  ${c.dd_run_R.toFixed(1)}R` : ""}</span>
      <span class="wkcum">Cum ${fmtR(cumByWeek[w])}</span></td>`;
    t += `<td>${c.n}</td>`;
    // the calendar is DAY-level (NFP / CPI / FOMC …): say WHICH event, not a count —
    // some systems trade through news and some stand aside, so the label is the
    // information, the block is not.
    const _ev = (meta.events || []).filter((e) => e.is_red).map((e) => e.label || "RED");
    t += `<td class="wknews">${_ev.length ? `<span class="nbadge" title="${esc(_ev.join(" / "))}">${esc(_ev.join(" · "))}</span>` : ""}${meta.holiday ? `<span class="nbadge hol">Holiday×${meta.holiday}</span>` : ""}</td>`;
    t += `</tr>`;
  }
  // totals
  const sumNet = sys.reduce((a, s) => a + s.total.net_R, 0);
  const sumN = sys.reduce((a, s) => a + s.total.n, 0);
  const cNet = combo ? combo.net_R : sumNet;
  const cN = combo ? combo.n : sumN;
  t += `</tbody><tfoot><tr><td class="wkcol">Total <span class="wksub">${h.weeks.length} weeks</span></td>`;
  for (const s of sys) {
    const tt = s.total;
    const st = tt.streak || {}, ws = tt.week_streak || {};
    t += `<td><span class="wktot ${cls(tt.net_R)}">${fmtR(tt.net_R)}</span>
      <span class="wksub">${tt.weeks} weeks traded · ${tt.n} trades · WR ${tt.win_rate == null ? "—" : tt.win_rate.toFixed(0) + "%"} · PF ${tt.profit_factor_R == null ? "—" : (tt.profit_factor_R >= 999 ? "∞" : tt.profit_factor_R.toFixed(2))} · Expectancy ${fmtEV(tt.expectancy_R)} · Sharpe ${tt.sharpe_week == null ? "—" : tt.sharpe_week.toFixed(2)}</span>
      <span class="wkdd"><b>Longest streak ${st.n || 0} trades${st.R ? " " + fmtR(st.R) : ""}</b>${ws.n > 1 ? ` / ${ws.n} weeks` : ""}
        · MaxDD trades ${(tt.max_dd_trade_R == null ? tt.max_dd_R : tt.max_dd_trade_R).toFixed(2)}R · weekly ${tt.max_dd_R.toFixed(2)}R</span></td>`;
  }
  t += `<td class="sumcol"><span class="wktot ${cls(cNet)}">${fmtR(cNet)}</span>
    <span class="wksub">Combo PF ${combo && combo.profit_factor_R != null ? (combo.profit_factor_R >= 999 ? "∞" : combo.profit_factor_R.toFixed(2)) : "—"}
      · Expectancy ${combo ? fmtEV(combo.expectancy_R) : "—"}
      · Sharpe weeks ${combo && combo.sharpe_week != null ? combo.sharpe_week.toFixed(2) : "—"} · per-trade ${combo && combo.sharpe_trade != null ? combo.sharpe_trade.toFixed(2) : "—"}</span>
    <span class="wkdd"><b class="ddw" title="Longest consecutive losing trades after combine (a win breaks it) and R lost.">Longest streak ${combo && combo.streak ? combo.streak.n : 0} trades ${combo && combo.streak && combo.streak.R ? fmtR(combo.streak.R) : ""}</b>
      · Combo MaxDD trades ${combo ? combo.max_dd_trade_R.toFixed(2) : "—"}R · weekly ${combo ? combo.max_dd_week_R.toFixed(2) : "—"}R</span>
    <td>${cN}</td><td></td></tr></tfoot>`;
  t += `</table></div></div>`;
  t += `<p class="legend"><b>Σ weekly Total</b> = only systems that cover the week; early weeks may show one system.<br>
    <b>MaxDD trades</b> = deepest peak-to-trough on combined fills; <b>Weekly DD</b> uses weekly equity (usually smaller).<br>
    <b>Longest streak</b> = most consecutive losing trades and R lost. Combined MaxDD is often larger because losses can stack.</p>`;

  // per-system summary cards
  t += `<div class="insights" style="margin-top:14px">`;
  for (const s of sys) {
    const tt = s.total;
    t += `<div class="panel"><h4>${esc(s.label)} · full span</h4>
      <div class="kv">
        <div class="k">Range</div><div class="v">${String((s.range || [])[0] || "?").slice(0, 10)} → ${String((s.range || [])[1] || "?").slice(0, 10)}</div>
        <div class="k">Weeks with trades</div><div class="v">${tt.weeks} / ${s.weeks_in_range}</div>
        <div class="k">Total trades</div><div class="v">${tt.n}</div>
        <div class="k">Win rate</div><div class="v">${tt.win_rate == null ? "—" : tt.win_rate.toFixed(1) + "%"}</div>
        <div class="k">Best week</div><div class="v">${s.best_week ? fmtR(s.best_week.net_R) + " (" + dstr(s.best_week.week) + ")" : "—"}</div>
        <div class="k">Worst week</div><div class="v">${s.worst_week ? fmtR(s.worst_week.net_R) + " (" + dstr(s.worst_week.week) + ")" : "—"}</div>
        <div class="k">Weekly DD</div><div class="v">${tt.max_dd_R.toFixed(2)}R</div>
        <div class="k">Profit Factor</div><div class="v">${tt.profit_factor_R == null ? "—" : (tt.profit_factor_R >= 999 ? "∞" : tt.profit_factor_R.toFixed(3))}</div>
        <div class="k">Expectancy</div><div class="v">${tt.expectancy_R == null ? "—" : fmtEV(tt.expectancy_R)}</div>
        <div class="k">Sharpe (weekly)</div><div class="v">${tt.sharpe_week == null ? "—" : tt.sharpe_week.toFixed(2)}</div>
        <div class="k">Sharpe (per trade)</div><div class="v">${tt.sharpe_trade == null ? "—" : tt.sharpe_trade.toFixed(2)}${tt.trades_per_year ? " · " + Math.round(tt.trades_per_year) + "tr/yr" : ""}</div>
      </div></div>`;
  }
  t += `</div>`;
  box.innerHTML = t;
  box.querySelectorAll(".wkcurbtn").forEach((b) => {
    b.onclick = () => { S.start = b.dataset.week; $("weekPick").value = S.start; setMode("2"); load(); };
  });
  // MM dial: change a weight -> merged Σ + ladder recompute
  box.querySelectorAll(".mmin").forEach((inp) => {
    inp.onchange = () => {
      const id = inp.dataset.wid;
      const v = parseFloat(inp.value);
      S.weights = S.weights || {};
      if (!isFinite(v) || v <= 0 || v === 1) delete S.weights[id];
      else S.weights[id] = Math.min(5, Math.max(0.25, v));
      persist(); refresh();
    };
  });
  const mr = box.querySelector("#mmReset");
  if (mr) mr.onclick = () => { S.weights = {}; persist(); refresh(); };
  // day stop (daily MaxDD on the combined account)
  const dsi = box.querySelector("#dstopIn");
  if (dsi) {
    const apply = () => {
      let v = parseFloat(dsi.value);
      if (!isFinite(v) || v < 0) v = 0;
      v = Math.min(20, v);
      S.dstop = v === Math.round(v) ? Math.round(v) : v;
      persist(); refresh();
    };
    dsi.onchange = apply;
  }
  box.querySelectorAll("[data-ds]").forEach((b) => {
    b.onclick = () => { S.dstop = parseFloat(b.dataset.ds) || 0; persist(); refresh(); };
  });
  // max concurrent positions (the margin cap)
  const mpi = box.querySelector("#maxposIn");
  if (mpi) {
    mpi.onchange = () => {
      let v = parseInt(mpi.value, 10);
      if (!isFinite(v) || v < 0) v = 0;
      S.maxpos = Math.min(10, v);
      persist(); refresh();
    };
  }
  box.querySelectorAll("[data-mp]").forEach((b) => {
    b.onclick = () => { S.maxpos = parseInt(b.dataset.mp, 10) || 0; persist(); refresh(); };
  });
  // same-time de-duplication tick box (NQ M5 > NQ > U30)
  const ddc = box.querySelector("#dedupChk");
  if (ddc) ddc.onchange = () => { S.dedup = !!ddc.checked; persist(); refresh(); };
  const fxc = box.querySelector("#perSysDdChk");
  if (fxc) fxc.onchange = () => {
    S.per_sys_dd = !!fxc.checked;
    if (S.per_sys_dd) {
      if (!(parseFloat(S.dstop) > 0)) S.dstop = 1;
      if (!(parseInt(S.maxpos, 10) > 0)) S.maxpos = 3;
    }
    persist(); refresh();
  };
}

/* ── insights: ranking + exit mix + red-news behaviour ───── */
function renderInsights(p) {
  const box = $("insights");
  box.innerHTML = "";
  const rows = p.systems;
  if (!rows.length) return;

  const pan1 = el("div", "panel");
  pan1.innerHTML = `<h4>This week winners & losers (Net R)</h4>`;
  const rk = el("div", "rank");
  const srt = rows.slice().sort((a, b) => b.summary.net_R - a.summary.net_R);
  const mx = Math.max(0.001, ...srt.map((s) => Math.abs(s.summary.net_R)));
  for (const s of srt) {
    const sm = s.summary;
    const r = el("div", "rrow");
    r.innerHTML = `<div>${S.live.has(s.id) ? "★" : ""}</div><div class="nm">${esc(s.label)}</div>
      <div class="nv">${fmtR(sm.net_R)}</div>
      <div style="font-family:var(--mono);font-size:10px;color:var(--mut2);text-align:right">DD ${sm.max_dd_R.toFixed(1)}R</div>`;
    rk.appendChild(r);
    const b = el("div", "bar"); const i = el("i");
    const w = Math.abs(sm.net_R) / mx * 50;
    i.style.left = sm.net_R >= 0 ? "50%" : (50 - w) + "%";
    i.style.width = w + "%";
    i.style.background = sm.net_R >= 0 ? "var(--pos)" : "var(--neg)";
    b.appendChild(i); rk.appendChild(b);
  }
  pan1.appendChild(rk);
  box.appendChild(pan1);

  // red news behaviour
  const pan2 = el("div", "panel");
  let traded = 0, blocked = 0, redDays = 0, newsExit = 0;
  for (const s of rows) {
    if (s.covered === false) continue;   // skip reports that do not cover this week so they are not fake 'no trade'
    for (const d of s.days) { if (d.red) { d.n ? traded++ : blocked++; } }
  }
  const covCount = rows.filter((s) => s.covered !== false).length;
  for (let i = 0; i < 7; i++) if (p.redmap[dayIso(p.start, i)]) redDays++;
  for (const s of rows) for (const k in (s.exit_mix || {})) if (/NEWS/.test(k)) newsExit += s.exit_mix[k];
  pan2.innerHTML = `<h4>Red-news day behaviour</h4>
    <div class="kv">
      <div class="k">Marked days this week</div><div class="v">${redDays} / 7</div>
      <div class="k">Systems counted</div><div class="v">${covCount} / ${rows.length}</div>
      <div class="k">System×red-day with trades</div><div class="v">${traded}</div>
      <div class="k">System×red-day with no trades</div><div class="v">${blocked}</div>
      <div class="k">News/FOMC forced exits</div><div class="v">${newsExit}</div>
    </div>
    <div class="mix" style="margin-top:9px"></div>
    <p class="hint">[NEWS] = EA news filter fired (forced exit). "0" = no trades that day; report cannot tell filter vs no signal.</p>`;
  const mbox = pan2.querySelector(".mix");
  for (let i = 0; i < 7; i++) {
    const iso = dayIso(p.start, i); const red = p.redmap[iso];
    if (!red) continue;
    const per = rows.map((s) => s.covered === false ? ""
      : `${esc(s.label.slice(0, 10))}:${s.days[i].n ? `<b>${s.days[i].n}t</b>` : "<b>0</b>"}`).join("  ");
    const t = el("div", "mrow");
    t.innerHTML = `<div class="mt"><span class="tag ${red.severity === "red" ? "red" : "hol"}">${esc(red.label)}</span> ${dstr(iso)}</div>
      <div class="mc" style="grid-column:2/4;font-size:10.5px">${per}</div>`;
    mbox.appendChild(t);
  }
  box.appendChild(pan2);

  // exit mix
  const pan3 = el("div", "panel");
  const mix = {};
  for (const s of rows) for (const k in (s.exit_mix || {})) mix[k] = (mix[k] || 0) + s.exit_mix[k];
  const tot = Object.values(mix).reduce((a, b) => a + b, 0) || 1;
  const sorted = Object.entries(mix).sort((a, b) => b[1] - a[1]).slice(0, 9);
  pan3.innerHTML = `<h4>This week's exit-reason mix</h4><div class="mix"></div>`;
  const mbox3 = pan3.querySelector(".mix");
  for (const [k, v] of sorted) {
    const r = el("div", "mrow");
    r.innerHTML = `<div class="mt">${esc(k)}</div><div class="mc">${v}</div><div class="mn">${(v / tot * 100).toFixed(0)}%</div>`;
    mbox3.appendChild(r);
    const b = el("div", "mbar"); const i = el("i"); i.style.width = (v / tot * 100) + "%";
    i.style.opacity = /NEWS|FOMC/.test(k) ? "1" : /Weekend|Holiday/.test(k) ? ".55" : ".8";
    b.appendChild(i); mbox3.appendChild(b);
  }
  box.appendChild(pan3);

  // equity curve
  const pan4 = el("div", "panel");
  pan4.innerHTML = `<h4>Cumulative R (with drawdown depth)</h4>`;
  pan4.appendChild(curveSvg(rows, p.combo));
  box.appendChild(pan4);
}

function curveSvg(rows, combo) {
  const W = 560, H = 132, P = 6;
  const series = rows.map((s) => ({ name: s.label, c: s.summary.curve, hl: S.live.has(s.id) }))
    .concat(combo && rows.length > 1 ? [{ name: "COMBO", c: combo.summary.curve, hl: false, combo: true }] : []);
  let n = 0; let mn = 0, mx = 0;
  for (const s of series) { n = Math.max(n, s.c.length); for (const v of s.c) { mn = Math.min(mn, v); mx = Math.max(mx, v); } }
  if (n < 2) return el("div", "hint", "Not enough data");
  const x = (i) => P + i * (W - 2 * P) / (n - 1);
  const y = (v) => H - P - (v - mn) / Math.max(0.001, mx - mn) * (H - 2 * P);
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", "100%");
  svg.setAttribute("height", H);
  const zero = document.createElementNS(ns, "line");
  zero.setAttribute("x1", P); zero.setAttribute("x2", W - P);
  zero.setAttribute("y1", y(0)); zero.setAttribute("y2", y(0));
  zero.setAttribute("stroke", "var(--line2)"); zero.setAttribute("stroke-dasharray", "3 3");
  svg.appendChild(zero);
  const pal = ["#111", "#666", "#999", "#bbb", "#333", "#777", "#aaa", "#555"];
  series.forEach((s, k) => {
    const pth = document.createElementNS(ns, "path");
    let d = "";
    s.c.forEach((v, i) => { d += (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); });
    pth.setAttribute("d", d); pth.setAttribute("fill", "none");
    pth.setAttribute("stroke", "var(--fg)");
    pth.setAttribute("stroke-opacity", s.combo ? "1" : (s.hl ? "1" : ".45"));
    pth.setAttribute("stroke-dasharray", s.combo ? "5 3" : "");
    pth.setAttribute("stroke-width", s.combo || s.hl ? 2.4 : 1.5);
    svg.appendChild(pth);
  });
  const wrap = el("div");
  wrap.appendChild(svg);
  const lg = el("div", "kv");
  lg.style.marginTop = "6px";
  series.forEach((s, k) => {
    const d = el("div", "kv");
    d.innerHTML = `<div class="k"><span style="display:inline-block;width:11px;height:2.5px;background:var(--fg);opacity:${s.combo ? 1 : (s.hl ? 1 : .45)};vertical-align:middle;margin-right:5px"></span>${esc(s.name)}</div>
      <div class="v">${fmtR(s.c[s.c.length - 1])}</div>`;
    wrap.appendChild(d);
  });
  return wrap;
}

/* ── ledger: every trade of the week ─────────────────────── */
function renderLedger(p) {
  const box = $("ledger");
  const rows = [];
  for (const s of p.systems) for (const d of s.days) for (const c of d.chips)
    rows.push({ sys: s.label, d: d.date, ...c });
  rows.sort((a, b) => String(a.entry).localeCompare(String(b.entry)));
  if (!rows.length) { box.innerHTML = ""; box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  let h = `<h4 style="font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--mut);margin:0 0 8px">
    Trade ledger (${rows.length} trades)</h4><table class="lt"><thead><tr>
    <th>System</th><th>Entry (HKT)</th><th>Exit (HKT)</th><th>Side</th><th>Exit reason</th><th>bars</th><th>PnL</th><th>R</th></tr></thead><tbody>`;
  for (const r of rows) {
    const f = r.exit_cat && !["sltp", "open"].includes(r.exit_cat) ? " class='fm'" : "";
    h += `<tr class="${r.R > 0 ? "rp" : r.R < 0 ? "rn" : ""}"><td>${esc(r.sys)}</td>
      <td>${esc(r.entry || "")}</td><td>${esc(r.exit || "")}</td><td>${esc(r.side)}</td>
      <td${f}>${esc(r.exit_label || "")}</td><td class="n">${r.bars ?? ""}</td>
      <td class="n">${r.pnl == null ? "" : Math.round(r.pnl)}</td>
      <td class="n"><b>${fmtR(r.R)}</b></td></tr>`;
  }
  h += `</tbody></table><p class="hint">Dashed box = non SL/TP exits (filter / timeout / news / weekend forced close).</p>`;
  box.innerHTML = h;
}


function hideLabViews() {
  const a = $("viewLab"), c = $("viewCompass");
  if (a) a.classList.add("hidden");
  if (c) c.classList.add("hidden");
}

function fmtPF(v, label) {
  if (label === "inf" || v == null && label === "inf") return "inf";
  if (typeof v === "number" && isFinite(v)) return v.toFixed(2);
  return label || "—";
}

async function loadAnalysis() {
  const ids = [...S.sel];
  $("banner").classList.add("hidden");
  S.labClock = S.labClock || "hkt";
  if (!ids.length) { S.lab = null; renderAll(); return; }
  const q = new URLSearchParams({ ids: ids.join("\n"), clock: S.labClock || "hkt" });
  try {
    S.lab = await api("/api/analyse?" + q.toString());
    S.labErr = (S.lab && S.lab.ok === false) ? (S.lab.error || "analyse failed") : null;
  } catch (e) {
    S.labErr = (e && e.message) ? e.message : String(e);
    S.lab = { analyses: [], errors: [] };
  }
  renderAll();
}

async function loadCompass() {
  const ids = [...S.sel];
  $("banner").classList.add("hidden");
  if (!ids.length) { S.compass = null; renderAll(); return; }
  const q = new URLSearchParams({ ids: ids.join("\n") });
  try {
    S.compass = await api("/api/compass?" + q.toString());
    S.compassErr = (S.compass && S.compass.ok === false) ? (S.compass.error || "compass failed") : null;
  } catch (e) {
    S.compassErr = (e && e.message) ? e.message : String(e);
    S.compass = { lines: [], flags: [], legs: [] };
  }
  renderAll();
}

function renderAnalysisView() {
  hideLabViews();
  const vc = $("viewCards"), vw = $("viewWeeks"), box = $("viewLab"), vc2 = $("viewCompass");
  vc.classList.add("hidden"); vc.innerHTML = "";
  vw.classList.add("hidden");
  if (vc2) vc2.classList.add("hidden");
  $("newsStrip").classList.add("hidden");
  $("insights").innerHTML = "";
  $("ledger").innerHTML = "";
  $("ledger").classList.add("hidden");
  box.classList.remove("hidden");
  $("weekLabel").textContent = "ANALYSIS";
  const clock = S.labClock || "hkt";
  const lab = S.lab;
  if (!S.sel.size) {
    $("weekSub").textContent = "No system selected";
    box.innerHTML = `<div class="panel">Select 1 MT5 report (or 2 to compare). Shows <b>weekday</b> results, skip-day sims, and first/second-half health.<br><br>
      <span style="color:var(--mut2)">Clock can switch HKT vs broker server time. Official MT5 HTM timestamps are server time. ⇩ PDF still exports Mode 4 weeks board, not this page.</span></div>`;
    return;
  }
  if (S.labErr) {
    $("weekSub").textContent = "Analysis failed";
    box.innerHTML = `<div class="panel">⚠ ${esc(S.labErr)}</div>`;
    return;
  }
  if (!lab || !lab.analyses) {
    $("weekSub").textContent = "Analysing…";
    box.innerHTML = `<div class="panel">Analysing…</div>`;
    return;
  }
  $("weekSub").innerHTML = esc((lab.analyses[0] && lab.analyses[0].clock_label) || (clock === "hkt" ? "Showing HKT" : "server time"));
  const toggle = `<div class="labtoggle">
    <span>Clock</span>
    <button class="mini ${clock === "server" ? "primary" : ""}" id="labClockServer">server time (report stamps)</button>
    <button class="mini ${clock === "hkt" ? "primary" : ""}" id="labClockHkt">HKT (+6 winter / +5 summer)</button>
    <span class="labclock">Default 1R=$2000 (noted when report risk missing/estimated)</span>
  </div>`;
  let body = "";
  for (const a of lab.analyses) {
    const b = a.baseline || {};
    const h = a.health || {};
    const hs = h.health_score;
    const htxt = (hs == null || hs < 0) ? "n/a (not enough trades)" : `${hs}/100 · ${esc(h.verdict || "")}`;
    let days = "";
    for (const d of (a.weekdays || [])) {
      days += `<tr><td>${esc(d.day)}</td><td>${d.trades}</td><td>${d.wins}</td><td>${(d.win_rate||0).toFixed(1)}%</td><td class="${cls(d.total_r)}">${fmtR(d.total_r)}</td><td class="${cls(d.avg_r)}">${fmtR(d.avg_r)}</td></tr>`;
    }
    let skips = "";
    for (const s of (a.skip_day || [])) {
      skips += `<tr><td>${esc(s.label)}</td><td>${s.trades}</td><td>${fmtPF(s.profit_factor, s.profit_factor_label)}</td><td class="${cls(s.total_r)}">${fmtR(s.total_r)}</td><td>${fmtR(s.max_dd_r)}</td><td class="${cls(s.delta_total_r)}">${fmtR(s.delta_total_r)} vs all</td><td>${fmtR(s.delta_max_dd_r)} DD</td></tr>`;
    }
    const riskNote = a.risk_source === "fixed-default-2000"
      ? `1R =$${Math.round(a.risk)} (risk missing; default $2000)`
      : `1R =$${Math.round(a.risk)}(${esc(a.risk_source || "fixed")})`;
    body += `<div class="labcard">
      <h3>${esc(a.label || a.file || "")} · ${esc(a.symbol || "")}</h3>
      <p class="labclock">${esc(a.clock_label || "")}<br>${riskNote} · ${b.trades||0} trades · WR ${(b.win_rate||0).toFixed(1)}% · PF ${fmtPF(b.profit_factor, b.profit_factor_label)} · Expectancy ${fmtEV(b.expectancy_r)} · ${fmtR(b.total_r)} · DD ${fmtR(b.max_dd_r)}</p>
      <p>Health: ${htxt}${(h.wr_first_half != null) ? ` · Win rate ${h.wr_first_half}% → ${h.wr_second_half}% (drift ${h.wr_drift}) · Expectancy ${h.exp_first_half} → ${h.exp_second_half} R` : ""}</p>
      <table class="lt"><thead><tr><th>Day</th><th>Trades</th><th>Wins</th><th>WR</th><th>Total R</th><th>Avg R</th></tr></thead><tbody>${days}</tbody></table>
      <p class="labnote">skip-day: what if that weekday is skipped (by entry weekday)</p>
      <table class="lt"><thead><tr><th></th><th>Trades</th><th>PF</th><th>Total R</th><th>maxDD</th><th>ΔR</th><th>ΔDD</th></tr></thead><tbody>${skips}</tbody></table>
      <p class="labnote">Longest win streak ${((a.streaks||{}).win)||0} · longest loss streak ${((a.streaks||{}).loss)||0}</p>
    </div>`;
  }
  if (lab.compare && lab.analyses.length === 2) {
    const d = lab.compare.delta || {};
    const A = lab.analyses[0], B = lab.analyses[1];
    body += `<div class="labcard" style="grid-column:1/-1">
      <h3>Compare two runs</h3>
      <p class="labclock">${esc(A.label)}  vs  ${esc(B.label)}</p>
      <table class="lt"><thead><tr><th></th><th>${esc(A.label)}</th><th>${esc(B.label)}</th><th>Δ (B−A)</th></tr></thead><tbody>
        <tr><td>Trades</td><td>${(A.baseline||{}).trades||0}</td><td>${(B.baseline||{}).trades||0}</td><td>${d.trades==null? "—" : (d.trades>0?"+":"")+d.trades}</td></tr>
        <tr><td>Win rate</td><td>${((A.baseline||{}).win_rate||0).toFixed(1)}%</td><td>${((B.baseline||{}).win_rate||0).toFixed(1)}%</td><td>${d.win_rate==null?"—":((d.win_rate>0?"+":"")+d.win_rate.toFixed(1)+"%")}</td></tr>
        <tr><td>PF</td><td>${fmtPF((A.baseline||{}).profit_factor,(A.baseline||{}).profit_factor_label)}</td><td>${fmtPF((B.baseline||{}).profit_factor,(B.baseline||{}).profit_factor_label)}</td><td>${d.profit_factor==null?"—":((d.profit_factor>0?"+":"")+Number(d.profit_factor).toFixed(2))}</td></tr>
        <tr><td>Expectancy</td><td>${fmtEV((A.baseline||{}).expectancy_r)}</td><td>${fmtEV((B.baseline||{}).expectancy_r)}</td><td>${d.expectancy_r==null?"—":fmtEV(d.expectancy_r)}</td></tr>
        <tr><td>Total R</td><td class="${cls((A.baseline||{}).total_r)}">${fmtR((A.baseline||{}).total_r)}</td><td class="${cls((B.baseline||{}).total_r)}">${fmtR((B.baseline||{}).total_r)}</td><td class="${cls(d.total_r)}">${fmtR(d.total_r)}</td></tr>
        <tr><td>maxDD</td><td>${fmtR((A.baseline||{}).max_dd_r)}</td><td>${fmtR((B.baseline||{}).max_dd_r)}</td><td>${fmtR(d.max_dd_r)}</td></tr>
        <tr><td>Health</td><td>${(A.health&&A.health.health_score>=0)?A.health.health_score:"n/a"}</td><td>${(B.health&&B.health.health_score>=0)?B.health.health_score:"n/a"}</td><td>${d.health_score==null?"—":((d.health_score>0?"+":"")+Number(d.health_score).toFixed(1))}</td></tr>
      </tbody></table>
    </div>`;
  }
  if (lab.errors && lab.errors.length) {
    body += `<div class="labcard"><h3>Load failed</h3>${lab.errors.map(e => `<p>${esc(e.path)} — ${esc(e.error)}</p>`).join("")}</div>`;
  }
  box.innerHTML = `<div class="labwrap">${toggle}<div class="labgrid">${body}</div></div>`;
  const sBtn = $("labClockServer"), hBtn = $("labClockHkt");
  if (sBtn) sBtn.onclick = () => { S.labClock = "server"; loadAnalysis(); };
  if (hBtn) hBtn.onclick = () => { S.labClock = "hkt"; loadAnalysis(); };
}

function renderCompassView() {
  hideLabViews();
  const vc = $("viewCards"), vw = $("viewWeeks"), box = $("viewCompass"), lab = $("viewLab");
  vc.classList.add("hidden"); vc.innerHTML = "";
  vw.classList.add("hidden");
  if (lab) lab.classList.add("hidden");
  $("newsStrip").classList.add("hidden");
  $("insights").innerHTML = "";
  $("ledger").innerHTML = "";
  $("ledger").classList.add("hidden");
  box.classList.remove("hidden");
  $("weekLabel").textContent = "COMPASS";
  const c = S.compass;
  if (!S.sel.size) {
    $("weekSub").textContent = "No system selected";
    box.innerHTML = `<div class="panel">Select 2–4 legs (e.g. SystemA / SystemB / SYS_XAU / SYS_US30) for the health book and regime flags.<br><br>
      <span style="color:var(--mut2)">This page is <b>raw R sum</b> — it does not apply combo max-positions / hard daily 2R. Official combo results are Mode 4 / COMBO. ⇩ PDF always exports Mode 4.</span></div>`;
    return;
  }
  if (S.compassErr) {
    $("weekSub").textContent = "Compass failed";
    box.innerHTML = `<div class="panel">⚠ ${esc(S.compassErr)}</div>`;
    return;
  }
  if (!c || !c.lines) {
    $("weekSub").textContent = "Computing…";
    box.innerHTML = `<div class="panel">Computing Compass…</div>`;
    return;
  }
  $("weekSub").innerHTML = esc(c.clock_label || "Showing HKT (MT5 stamps are server time)");
  const flags = (c.flags || []).map((f) => `<li>${esc(f)}</li>`).join("");
  let legs = "";
  for (const L of (c.legs || [])) {
    const m = L.metrics || {};
    const h = m.health || {};
    const hs = h.health_score;
    legs += `<tr>
      <td>${esc(L.name)}</td>
      <td class="${cls(m.total_r)}">${fmtR(m.total_r)}</td>
      <td>${m.trades||0}</td>
      <td>${(m.win_rate||0).toFixed(1)}%</td>
      <td>${fmtPF(m.profit_factor, m.profit_factor_label)}</td>
      <td class="${cls(m.expectancy_r)}">${fmtEV(m.expectancy_r)}</td>
      <td>${fmtR(m.max_dd_r)}</td>
      <td class="${cls(L.last4_r)}">${fmtR(L.last4_r)}</td>
      <td>${(hs==null||hs<0)?"n/a":hs}</td>
    </tr>`;
  }
  box.innerHTML = `<div class="labwrap">
    <p class="labclock">${esc(c.note || "")}</p>
    <pre class="labpre">${esc((c.lines || []).join("\n"))}</pre>
    <table class="lt"><thead><tr><th>Leg</th><th>Total R</th><th>Trades</th><th>WR</th><th>PF</th><th>Expectancy</th><th>maxDD</th><th>Last 4w</th><th>Health</th></tr></thead><tbody>${legs}</tbody></table>
    <div class="labflags"><b>FLAGS</b><ul>${flags}</ul></div>
  </div>`;
}

/* ─────────────────────────── wiring ──────────────────────── */

function setMode(m, silent) {
  S.mode = m;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === m));
  if (!silent) { persist(); refresh(); }
}

document.querySelectorAll(".tab").forEach((t) => t.onclick = () => { setMode(t.dataset.mode); refresh(); });
$("prevWeek").onclick = () => { S.start = shiftWeek(S.start, -1); $("weekPick").value = S.start; refresh(); };
$("nextWeek").onclick = () => { S.start = shiftWeek(S.start, 1); $("weekPick").value = S.start; refresh(); };
$("thisWeek").onclick = async () => { const b = await api("/api/boot"); S.start = b.this_week; $("weekPick").value = S.start; refresh(); };
$("weekPick").onchange = (e) => { S.start = e.target.value; refresh(); };
$("bucket").onchange = (e) => { S.bucket = e.target.value; persist(); refresh(); };
$("roll").onchange = (e) => { S.roll = e.target.checked; persist(); refresh(); };
$("search").oninput = renderLib;
$("btnTheme").onclick = toggleTheme;
$("selOnly").dataset.on = "0";
$("selOnly").onclick = () => { $("selOnly").dataset.on = $("selOnly").dataset.on === "1" ? "0" : "1"; renderLib(); };
$("selAllVer").dataset.on = "0";
$("selAllVer").onclick = () => { S.showVer = !S.showVer; renderLib(); };
$("selNone").onclick = () => { S.sel.clear(); renderLib(); renderCmpBar(); persist(); refresh(); };
$("btnPicked").onclick = () => { runPickedSystem(); };
$("selLatest").onclick = () => { selectNewest(); renderLib(); renderCmpBar(); persist(); refresh(); };
$("btnPickDel").onclick = () => {
  S.pickDel = !S.pickDel;
  if (S.pickDel) {
    S.showVer = true;
    flash("Multi-delete on: mark reports, then Delete marked. Board selection unchanged.", "ok");
  } else {
    S.mark.clear();
  }
  renderLib();
  syncMarkBar();
};
$("btnDelMarked").onclick = () => {
  const paths = [...S.mark];
  if (!paths.length) return flash("No reports marked for delete.", "err");
  confirmDelete(paths);
};
$("btnPurgeOld").onclick = () => {
  const rows = olderVersionRows();
  if (!rows.length) return flash("Already only this week's latest; nothing older to purge.", "ok");
  confirmDelete(rows.map((r) => r.path));
};
function offerSwitchToFresh() {
  const offers = [];
  const seen = new Set();
  for (const id of [...S.sel]) {
    const cur = S.lib.find((x) => x.path === id);
    if (!cur) continue;
    const tag = cur.tag || cur.name;
    const newer = S.lib.filter((x) => !x.error && !x.hidden && (x.tag || x.name) === tag && x.path !== id)
      .reduce((best, x) => newerReport(best, x), null);
    if (newer && newerReport(cur, newer) === newer && !seen.has(newer.path)) {
      seen.add(newer.path);
      offers.push({ old: cur, neu: newer });
    }
  }
  return offers;
}
$("btnRescan").onclick = async () => {
  $("libFoot").textContent = "Scanning…";
  const r = await post("/api/rescan");
  const imp = (r && r.import) || {};
  const missing = (r && r.missing_roots) || imp.missing_roots || [];
  const n = (r && r.library_count != null) ? r.library_count : imp.library_count;
  const by = (r && r.by_broker) || imp.by_broker || {};
  const bits = Object.keys(by).sort().map((k) => k + " " + by[k]);
  await refreshLib(true);
  refresh();
  const offers = offerSwitchToFresh();
  const names = (imp.imported || []).filter(Boolean);
  let msg = "";
  let kind = "ok";
  if (r && r.ok === false) { msg = "⚠ Rescan failed:" + esc(r.error || "unknown"); kind = "err"; }
  else if (missing.length) { msg = "⚠ Scan folder missing:" + esc(missing.join(";")) + (n != null ? " (library has " + n + " files)" : ""); kind = "err"; }
  else if (n === 0) { msg = "⚠ Rescan done but library empty. Set reports folder in ⚙, or drop .htm / .xlsx / .csv."; kind = "err"; }
  else {
    msg = "✅ " + esc(imp.note || ("Rescan done · library" + n + " files"));
    if (imp.note && n != null) msg += "  · library" + n + " files";
    if (imp.hint) msg += "<br>⚠ " + esc(imp.hint);
  }
  if (offers.length) {
    const x = offers[0];
    msg += (msg ? "<br>" : "")
      + "Still comparing<b>" + esc(x.old.file || x.old.name) + "</b>(" + esc(arrivedLabel(x.old)) + ")"
      + "  → newer is<b>" + esc(x.neu.file || x.neu.name) + "</b>(" + esc(arrivedLabel(x.neu)) + ") "
      + '<button class="mini primary" id="switchFresh">Switch to newer</button>';
  }
  if (msg) flash(msg, kind);
  const b = document.getElementById("switchFresh");
  if (b) b.onclick = () => {
    for (const x of offerSwitchToFresh()) {
      S.sel.delete(x.old.path);
      S.sel.add(x.neu.path);
    }
    renderLib(); renderCmpBar(); persist(); refresh();
    flash("Switched to newer report", "ok");
  };
};
$("btnPdf").onclick = async () => {
  // Official export is ALWAYS the Mode 4 week/month board — never a Compass /
  // four-pillars summary.  Switch first, wait for the board, then print.
  if (S.mode !== "4") {
    setMode("4", true);
    await loadHistory();
  }
  window.print();
};
$("btnExport").onclick = async () => {
  const ids = [...S.sel]; if (!ids.length) return;
  const q = new URLSearchParams({ start: S.start, bucket: S.bucket, roll: S.roll ? "1" : "0", ids: ids.join("\n"), fmt: "R" });
  const t = await fetchText("/api/export?" + q.toString());
  const b = new Blob([t], { type: "text/tab-separated-values;charset=utf-8" });
  const a = el("a"); a.href = URL.createObjectURL(b);
  a.download = `scoreboard_${S.start}.tsv`; a.click();
};
$("btnCopy").onclick = async () => {
  const ids = [...S.sel]; if (!ids.length) return;
  const q = new URLSearchParams({ start: S.start, bucket: S.bucket, roll: S.roll ? "1" : "0", ids: ids.join("\n"), fmt: "R" });
  const t = await fetchText("/api/export?" + q.toString());
  try { await navigator.clipboard.writeText(t); }
  catch (e) { flash("Clipboard blocked; use ⇩ TSV download instead.", "err"); return; }
  $("btnCopy").textContent = "✓ Copied"; setTimeout(() => ($("btnCopy").textContent = "⧉ Copy"), 1400);
};
$("btnFolder").onclick = () => $("drawer").classList.remove("hidden");
$("cfgClose").onclick = () => $("drawer").classList.add("hidden");
$("cfgSave").onclick = async () => {
  const extra = ($("cfgSweep") && $("cfgSweep").value || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  await post("/api/state", { reports_dir: $("cfgReports").value, vault: $("cfgVault").value, news_file: $("cfgNews").value, sweep_roots: extra });
  $("drawer").classList.add("hidden"); await refreshLib(true); refresh();
};

/* ── drag & drop upload ─────────────────────────────────── */
let dragN = 0;
window.addEventListener("dragenter", (e) => { e.preventDefault(); dragN++; $("dropmask").classList.remove("hidden"); });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("dragleave", (e) => { if (--dragN <= 0) { dragN = 0; $("dropmask").classList.add("hidden"); } });
window.addEventListener("drop", async (e) => {
  e.preventDefault(); dragN = 0; $("dropmask").classList.add("hidden");
  const files = [...(e.dataTransfer?.files || [])];
  if (!files.length) return;
  $("dropCount").textContent = `Loading${files.length}  file(s)…`;
  const added = [];
  const errs = [];
  for (const f of files) {
    const buf = await f.arrayBuffer();
    const j = await uploadFile(f.name, buf);
    if (j && j.ok) { added.push(j.system.id); S.labels[j.system.id] = ""; }
    else errs.push(f.name + ": " + ((j && j.error) || "?"));
  }
  for (const id of added) S.sel.add(id);
  await refreshLib(true);
  renderLib(); renderCmpBar(); persist();
  await refresh();
  staleLivePrompt();
  if (errs.length) { $("banner").classList.remove("hidden"); $("banner").className = "banner err"; $("banner").innerHTML = "⚠ " + errs.map(esc).join("<br>"); }
});

boot();
/* Background warm-up poller: fills in trade counts while scan parses files.
   Handle exposed so a UI test can pause it — it rewrites S.lib from the server
   and will otherwise race any test that injects a fake library. */
window.__poll = setInterval(async () => {
  if (S.lib.some((r) => r.trade_count == null && !r.error)) { await refreshLib(false); }
}, 2500);

// ---- auto refresh (desktop watcher) --------------------------------------
// The Go broker buttons copy a report into the reports folder; desktop.py
// notices and calls this so the library re-renders without pressing Rescan.
window.__tsAutoRefresh = async function () {
  try {
    await refreshLib(true);
    if (typeof refresh === "function") refresh();
    if (typeof flash === "function") flash("new report detected");
  } catch (e) { /* never break the page for a refresh */ }
};


// ---- folder browse (public) ------------------------------------------------
(function () {
  const btn = $("cfgBrowseReports");
  if (!btn) return;
  btn.onclick = async () => {
    try {
      const r = await post("/api/browse_folder", { which: "reports" });
      if (r && r.path) {
        $("cfgReports").value = r.path;
        flash("Folder selected: " + r.path, "ok");
      } else if (r && r.error) {
        flash(r.error, "err");
      } else {
        flash("Type or paste a folder path. Agents can set TSB_REPORTS_DIR or --reports-dir.", "ok");
      }
    } catch (e) {
      flash("Browse unavailable here — paste a path or set TSB_REPORTS_DIR.", "err");
    }
  };
})();
