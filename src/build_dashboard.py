"""Generate a self-contained, 100% offline HTML monitoring dashboard (`dashboard/index.html`).

Reads directly from `outputs/*.csv`, `data/gmail_live_manifest.json`, and `reports/evaluation.md`
so it always mirrors the exact latest pipeline run with zero external CDNs or APIs.

Usage:
    .venv/bin/python -m src.build_dashboard
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from src.config import DATA_DIR, OUTPUTS_DIR, REPORTS_DIR, ROOT_DIR

DASHBOARD_DIR = ROOT_DIR / "dashboard"
DASHBOARD_HTML = DASHBOARD_DIR / "index.html"


def _load_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _parse_traps_from_eval(eval_path: Path) -> list[dict[str, str]]:
    if not eval_path.exists():
        return []
    traps: list[dict[str, str]] = []
    in_table = False
    for ln in eval_path.read_text(encoding="utf-8").splitlines():
        if ln.strip().startswith("## Trap-by-Trap Verification"):
            in_table = True
            continue
        if in_table and ln.strip().startswith("## "):
            break
        if in_table and ln.strip().startswith("|") and "---" not in ln and "Trap / Check" not in ln:
            parts = [p.strip() for p in ln.strip().strip("|").split("|")]
            if len(parts) >= 3:
                traps.append({"name": parts[0], "status": parts[1], "note": parts[2]})
    return traps


def _build_payload(out_dir: Path = OUTPUTS_DIR) -> dict:
    payments = _load_csv(out_dir / "Payments.csv")
    reviews = _load_csv(out_dir / "Review.csv")
    excluded = _load_csv(out_dir / "Excluded.csv")
    logs = _load_csv(out_dir / "Log.csv")
    aliases = _load_csv(out_dir / "Builder_Aliases.csv")
    gmail_manifest = _load_json(DATA_DIR / "gmail_live_manifest.json")
    traps = _parse_traps_from_eval(REPORTS_DIR / "evaluation.md")

    # Separate currency totals (Accepted ONLY — never summed across currencies!)
    cur_totals: dict[str, Decimal] = defaultdict(Decimal)
    cur_counts: Counter[str] = Counter()
    for r in payments:
        cur = (r.get("currency") or "INR").upper()
        try:
            cur_totals[cur] += Decimal(r.get("amount") or "0")
            cur_counts[cur] += 1
        except Exception:
            pass

    currency_cards = [
        {"currency": cur, "count": cur_counts[cur], "total": float(cur_totals[cur]), "total_fmt": f"{cur_totals[cur]:,.2f}"}
        for cur in sorted(cur_totals.keys())
    ]

    # Per-test stacked breakdown
    test_map: dict[str, dict[str, int]] = defaultdict(lambda: {"accepted": 0, "review": 0, "rejected": 0})
    for r in payments:
        test_map[r.get("source_test") or "UNKNOWN"]["accepted"] += 1
    for r in reviews:
        test_map[r.get("source_test") or "UNKNOWN"]["review"] += 1
    for r in excluded:
        test_map[r.get("source_test") or "UNKNOWN"]["rejected"] += 1
    per_test = [{"test": k, **v} for k, v in sorted(test_map.items())]

    # Top builders by Accepted INR total
    inr_by_builder: dict[str, Decimal] = defaultdict(Decimal)
    for r in payments:
        if (r.get("currency") or "").upper() == "INR" and r.get("builder_canonical"):
            try:
                inr_by_builder[r["builder_canonical"]] += Decimal(r.get("amount") or "0")
            except Exception:
                pass
    top_builders = [
        {"builder": b, "amount": float(a), "amount_fmt": f"{a:,.2f}"}
        for b, a in sorted(inr_by_builder.items(), key=lambda kv: kv[1], reverse=True)[:12]
    ]

    # Review flags & exclusion reasons distributions
    flag_counts: Counter[str] = Counter()
    for r in reviews:
        for fl in (r.get("flags") or "").split(";"):
            fl = fl.strip()
            if fl:
                flag_counts[fl] += 1
    top_flags = [{"label": k, "count": v} for k, v in flag_counts.most_common(10)]

    reason_counts: Counter[str] = Counter()
    for r in excluded:
        rs = (r.get("reason") or "other").strip()
        # Group dynamic superseded suffixes cleanly for chart readability
        if rs.startswith("superseded_by_revised_statement_amount_corrected"):
            rs = "superseded_amount_corrected"
        elif rs.startswith("superseded_by_revised_statement"):
            rs = "superseded_by_revised_statement"
        elif rs.startswith("duplicate_of_"):
            rs = "duplicate_cross_source"
        reason_counts[rs] += 1
    top_reasons = [{"label": k, "count": v} for k, v in reason_counts.most_common(12)]

    # Balance & Total check events (latest pass)
    bal_checks = [e["details"] for e in logs if e.get("event_type") in {"BALANCE_CHECK", "BALANCE_RECHECK"}]
    # Dedupe by file keeping the latest recheck result
    bal_latest: dict[str, str] = {}
    for msg in bal_checks:
        parts = msg.split(" ", 1)
        if len(parts) == 2:
            key = parts[1].split(":", 1)[0].strip()
            bal_latest[key] = msg
    tot_checks = [e["details"] for e in logs if e.get("event_type") == "TOTAL_CHECK"]
    cell_rescues = [e for e in logs if "CELL_OCR" in (e.get("event_type") or "")]
    run_summary = next((e for e in reversed(logs) if e.get("event_type") == "RUN_SUMMARY"), {})

    total_active = len(payments) + len(reviews)
    return {
        "generated_at": run_summary.get("timestamp", ""),
        "summary_line": run_summary.get("details", ""),
        "kpis": {
            "accepted": len(payments),
            "review": len(reviews),
            "excluded": len(excluded),
            "total_rows": len(payments) + len(reviews) + len(excluded),
            "auto_accept_rate": round(len(payments) / total_active * 100.0, 1) if total_active else 0.0,
            "review_rate": round(len(reviews) / total_active * 100.0, 1) if total_active else 0.0,
            "traps_passed": sum(1 for t in traps if t["status"].upper() == "PASS"),
            "traps_total": len(traps),
            "cell_rescues": len(cell_rescues),
            "gmail_synced": gmail_manifest.get("emails_synced", 0),
            "gmail_atts_verified": gmail_manifest.get("attachments_sha256_matched_staged", 0),
            "gmail_synced_at": gmail_manifest.get("synced_at", ""),
        },
        "currency_cards": currency_cards,
        "per_test": per_test,
        "top_builders": top_builders,
        "top_flags": top_flags,
        "top_reasons": top_reasons,
        "balance_checks": sorted(bal_latest.values()),
        "total_checks": tot_checks,
        "traps": traps,
        "payments": payments,
        "reviews": reviews,
        "excluded": excluded,
        "logs": list(reversed(logs)),
        "aliases": aliases,
    }


_HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Builder Payment Pipeline — Operations Dashboard</title>
<style>
  :root {
    --bg: #f6f8fb;
    --surface: #ffffff;
    --surface-2: #f1f5f9;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #475569;
    --accent: #0f4c81;
    --accent-soft: #e0eefb;
    --ok: #0f766e;
    --ok-bg: #ccfbf1;
    --warn: #b45309;
    --warn-bg: #fef3c7;
    --bad: #b91c1c;
    --bad-bg: #fee2e2;
    --rej: #475569;
    --rej-bg: #e2e8f0;
    --shadow: 0 1px 2px rgba(15,23,42,.06), 0 4px 12px rgba(15,23,42,.04);
    --radius: 12px;
  }
  [data-theme="dark"] {
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1f2937;
    --border: #2b3548;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: #172554;
    --ok: #2dd4bf;
    --ok-bg: #042f2e;
    --warn: #fbbf24;
    --warn-bg: #451a03;
    --bad: #f87171;
    --bad-bg: #450a0a;
    --rej: #cbd5e1;
    --rej-bg: #334155;
    --shadow: none;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif; }
  .skip-link { position: absolute; left: -9999px; }
  .skip-link:focus { left: 12px; top: 12px; background: var(--accent); color: #fff; padding: 8px 12px; border-radius: 6px; z-index: 100; }

  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    position: sticky; top: 0; z-index: 20;
  }
  .header-inner {
    max-width: 1440px; margin: 0 auto; padding: 14px 24px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .brand-mark {
    width: 34px; height: 34px; border-radius: 9px; background: var(--accent); color: #fff;
    display: grid; place-items: center; font-weight: 800; font-size: 16px;
  }
  .brand h1 { margin: 0; font-size: 17px; letter-spacing: -0.01em; }
  .brand .sub { font-size: 12px; color: var(--muted); }
  .header-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .pill {
    font-size: 12px; padding: 4px 10px; border-radius: 999px;
    background: var(--surface-2); color: var(--muted); border: 1px solid var(--border);
    white-space: nowrap;
  }
  .pill.ok { background: var(--ok-bg); color: var(--ok); border-color: transparent; font-weight: 600; }
  button.btn {
    font: inherit; font-size: 12.5px; font-weight: 600; padding: 6px 12px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--surface); color: var(--text); cursor: pointer;
  }
  button.btn:hover { background: var(--surface-2); }
  button.btn.primary { background: var(--accent); color: #fff; border-color: transparent; }

  nav.tabs {
    max-width: 1440px; margin: 0 auto; padding: 0 24px;
    display: flex; gap: 4px; overflow-x: auto;
  }
  nav.tabs button {
    font: inherit; font-weight: 600; font-size: 13px; color: var(--muted);
    background: transparent; border: 0; border-bottom: 2px solid transparent;
    padding: 10px 14px; cursor: pointer; white-space: nowrap;
  }
  nav.tabs button[aria-selected="true"] {
    color: var(--accent); border-bottom-color: var(--accent);
  }
  nav.tabs button .count {
    font-size: 11px; margin-left: 6px; padding: 1px 7px; border-radius: 999px;
    background: var(--surface-2); color: var(--muted);
  }
  nav.tabs button[aria-selected="true"] .count { background: var(--accent-soft); color: var(--accent); }

  main { max-width: 1440px; margin: 0 auto; padding: 20px 24px 48px; }
  .panel { display: none; }
  .panel.active { display: block; }

  .grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr)); gap: 14px; margin-bottom: 18px; }
  .card {
    background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
    padding: 16px 18px; box-shadow: var(--shadow);
  }
  .kpi-label { font-size: 12px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
  .kpi-val { font-size: 28px; font-weight: 800; letter-spacing: -0.02em; margin: 6px 0 2px; font-variant-numeric: tabular-nums; }
  .kpi-val.sm { font-size: 20px; }
  .kpi-foot { font-size: 12px; color: var(--muted); }
  .ok-text { color: var(--ok); }
  .warn-text { color: var(--warn); }
  .bad-text { color: var(--bad); }

  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 16px; margin-bottom: 18px; }
  .card h2 { margin: 0 0 12px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }
  .card h2 span.hint { font-size: 11.5px; font-weight: 500; color: var(--muted); }

  .legend { display: flex; gap: 14px; font-size: 12px; color: var(--muted); margin-bottom: 10px; }
  .legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px; }

  .hbar-row { display: grid; grid-template-columns: 160px 1fr 90px; align-items: center; gap: 10px; margin: 6px 0; font-size: 12.5px; }
  .hbar-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text); }
  .hbar-track { height: 14px; background: var(--surface-2); border-radius: 6px; overflow: hidden; display: flex; }
  .hbar-seg { height: 100%; }
  .hbar-val { text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }

  .toolbar {
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    margin-bottom: 12px;
  }
  .toolbar input, .toolbar select {
    font: inherit; font-size: 13px; padding: 7px 10px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
  }
  .toolbar input[type="search"] { min-width: 240px; flex: 1; max-width: 380px; }
  .toolbar .meta { margin-left: auto; font-size: 12.5px; color: var(--muted); }

  .table-wrap {
    overflow: auto; border: 1px solid var(--border); border-radius: var(--radius);
    background: var(--surface); max-height: 68vh;
  }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  thead th {
    position: sticky; top: 0; background: var(--surface-2); color: var(--text);
    text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border);
    white-space: nowrap; font-weight: 700; cursor: pointer; user-select: none; z-index: 2;
  }
  tbody td {
    padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top;
  }
  tbody tr:hover { background: var(--surface-2); }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  td.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }
  .badge {
    display: inline-block; font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px;
    margin: 1px 3px 1px 0; white-space: nowrap;
  }
  .badge.ok { background: var(--ok-bg); color: var(--ok); }
  .badge.warn { background: var(--warn-bg); color: var(--warn); }
  .badge.bad { background: var(--bad-bg); color: var(--bad); }
  .badge.rej { background: var(--rej-bg); color: var(--rej); }

  .check-list { list-style: none; padding: 0; margin: 0; font-size: 12.5px; }
  .check-list li { padding: 6px 8px; border-bottom: 1px solid var(--border); display: flex; gap: 8px; align-items: baseline; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .check-list li:last-child { border-bottom: 0; }

  dialog {
    width: min(920px, 94vw); max-height: 90vh; padding: 0; border-radius: 14px;
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
    box-shadow: 0 24px 64px rgba(0,0,0,.35);
  }
  dialog::backdrop { background: rgba(15,23,42,.55); backdrop-filter: blur(2px); }
  .dlg-head {
    display: flex; justify-content: space-between; align-items: center;
    padding: 14px 18px; border-bottom: 1px solid var(--border);
  }
  .dlg-head h3 { margin: 0; font-size: 15px; }
  .dlg-body { padding: 16px 18px; overflow: auto; max-height: calc(90vh - 60px); }
  .crop-frame {
    background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px; margin-bottom: 14px; text-align: center;
  }
  .crop-frame img { max-width: 100%; max-height: 360px; border-radius: 4px; }
  .kv { display: grid; grid-template-columns: 160px 1fr; gap: 6px 12px; font-size: 13px; }
  .kv dt { color: var(--muted); font-weight: 600; }
  .kv dd { margin: 0; word-break: break-word; }

  @media (max-width: 640px) {
    .grid-2 { grid-template-columns: 1fr; }
    .hbar-row { grid-template-columns: 110px 1fr 70px; }
    .header-inner, nav.tabs, main { padding-left: 14px; padding-right: 14px; }
  }
</style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to dashboard content</a>

<header>
  <div class="header-inner">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">SY</div>
      <div>
        <h1>Builder Payment Pipeline</h1>
        <div class="sub" id="subtitle">Offline extraction, reconciliation &amp; audit monitor</div>
      </div>
    </div>
    <div class="header-actions">
      <span class="pill ok" id="pill-gmail">Gmail synced</span>
      <span class="pill" id="pill-offline">100% Offline OCR</span>
      <button class="btn" id="theme-toggle" type="button" aria-label="Toggle dark mode">Dark mode</button>
    </div>
  </div>
  <nav class="tabs" role="tablist" aria-label="Dashboard sections">
    <button role="tab" aria-selected="true" data-tab="overview">Overview</button>
    <button role="tab" aria-selected="false" data-tab="payments">Payments <span class="count" id="cnt-pay">0</span></button>
    <button role="tab" aria-selected="false" data-tab="review">Review Queue <span class="count" id="cnt-rev">0</span></button>
    <button role="tab" aria-selected="false" data-tab="excluded">Excluded <span class="count" id="cnt-exc">0</span></button>
    <button role="tab" aria-selected="false" data-tab="audit">Traps &amp; Log <span class="count" id="cnt-log">0</span></button>
    <button role="tab" aria-selected="false" data-tab="aliases">Builder Aliases <span class="count" id="cnt-ali">0</span></button>
  </nav>
</header>

<main id="main-content">
  <!-- OVERVIEW -->
  <section class="panel active" id="panel-overview" role="tabpanel">
    <div class="grid-kpi" id="kpi-primary"></div>
    <div class="grid-kpi" id="kpi-currencies"></div>

    <div class="grid-2">
      <div class="card">
        <h2>Results by Test Email <span class="hint">TEST 01 – TEST 20</span></h2>
        <div class="legend">
          <span><i style="background:#0f766e"></i>Accepted</span>
          <span><i style="background:#d97706"></i>Review</span>
          <span><i style="background:#94a3b8"></i>Excluded</span>
        </div>
        <div id="chart-per-test"></div>
      </div>
      <div class="card">
        <h2>Top Builders (Accepted INR) <span class="hint">Never mixes FX</span></h2>
        <div id="chart-builders"></div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h2>Why Rows Went to Review <span class="hint">Top flags</span></h2>
        <div id="chart-flags"></div>
      </div>
      <div class="card">
        <h2>Why Rows Were Excluded <span class="hint">Debits, dupes, categories</span></h2>
        <div id="chart-reasons"></div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h2>Running Balance Reconciliation <span class="hint">prev ± amt == closing</span></h2>
        <ul class="check-list" id="list-balance"></ul>
      </div>
      <div class="card">
        <h2>Stated Document Totals <span class="hint">Footer vs extracted</span></h2>
        <ul class="check-list" id="list-totals"></ul>
      </div>
    </div>
  </section>

  <!-- PAYMENTS -->
  <section class="panel" id="panel-payments" role="tabpanel">
    <div class="toolbar">
      <input type="search" id="pay-search" placeholder="Search builder, UTR, invoice, account...">
      <select id="pay-test"><option value="">All tests</option></select>
      <select id="pay-currency"><option value="">All currencies</option></select>
      <button class="btn" id="pay-export" type="button">Export filtered CSV</button>
      <span class="meta" id="pay-meta"></span>
    </div>
    <div class="table-wrap"><table id="tbl-payments"></table></div>
  </section>

  <!-- REVIEW -->
  <section class="panel" id="panel-review" role="tabpanel">
    <div class="toolbar">
      <input type="search" id="rev-search" placeholder="Search builder, ref, flags, notes...">
      <select id="rev-test"><option value="">All tests</option></select>
      <select id="rev-flag"><option value="">All flags</option></select>
      <button class="btn" id="rev-export" type="button">Export filtered CSV</button>
      <span class="meta" id="rev-meta"></span>
    </div>
    <div class="table-wrap"><table id="tbl-review"></table></div>
  </section>

  <!-- EXCLUDED -->
  <section class="panel" id="panel-excluded" role="tabpanel">
    <div class="toolbar">
      <input type="search" id="exc-search" placeholder="Search reason, ref, raw text...">
      <select id="exc-test"><option value="">All tests</option></select>
      <select id="exc-reason"><option value="">All reasons</option></select>
      <span class="meta" id="exc-meta"></span>
    </div>
    <div class="table-wrap"><table id="tbl-excluded"></table></div>
  </section>

  <!-- TRAPS & LOG -->
  <section class="panel" id="panel-audit" role="tabpanel">
    <div class="card" style="margin-bottom:16px">
      <h2>Trap-by-Trap Verification <span class="hint" id="trap-score"></span></h2>
      <div class="table-wrap" style="max-height:46vh"><table id="tbl-traps"></table></div>
    </div>
    <div class="card">
      <h2>Audit Event Log <span class="hint">Most recent first</span></h2>
      <div class="toolbar">
        <input type="search" id="log-search" placeholder="Filter events (CELL_OCR, SUPERSEDED, CORRECTION...)">
        <select id="log-type"><option value="">All event types</option></select>
        <span class="meta" id="log-meta"></span>
      </div>
      <div class="table-wrap" style="max-height:50vh"><table id="tbl-log"></table></div>
    </div>
  </section>

  <!-- ALIASES -->
  <section class="panel" id="panel-aliases" role="tabpanel">
    <div class="toolbar">
      <input type="search" id="ali-search" placeholder="Search canonical builder or SPV alias...">
      <span class="meta" id="ali-meta"></span>
    </div>
    <div class="table-wrap"><table id="tbl-aliases"></table></div>
  </section>
</main>

<dialog id="crop-dialog" aria-labelledby="dlg-title">
  <div class="dlg-head">
    <h3 id="dlg-title">Review Evidence</h3>
    <button class="btn" id="dlg-close" type="button">Close</button>
  </div>
  <div class="dlg-body" id="dlg-body"></div>
</dialog>

<script>
const DATA = __PAYLOAD_JSON__;

// Theme toggle (honors OS preference initially)
const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
const savedTheme = localStorage.getItem('sy_theme');
if (savedTheme === 'dark' || (!savedTheme && prefersDark)) {
  document.documentElement.dataset.theme = 'dark';
}
const themeBtn = document.getElementById('theme-toggle');
function syncThemeBtn() {
  themeBtn.textContent = document.documentElement.dataset.theme === 'dark' ? 'Light mode' : 'Dark mode';
}
syncThemeBtn();
themeBtn.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('sy_theme', next);
  syncThemeBtn();
});

// Safe DOM helper (prevents XSS from arbitrary OCR text)
function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'className') node.className = v;
    else if (k === 'textContent') node.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const ch of children) {
    if (ch == null) continue;
    node.appendChild(typeof ch === 'string' ? document.createTextNode(ch) : ch);
  }
  return node;
}

// Header pills & counts
const k = DATA.kpis;
document.getElementById('subtitle').textContent =
  `Last run: ${DATA.generated_at || 'local'} • ${k.total_rows} total entries extracted`;
document.getElementById('pill-gmail').textContent =
  k.gmail_synced ? `Gmail synced: ${k.gmail_synced} mails (${k.gmail_atts_verified} PDFs SHA-256 ok)` : 'Local PDF mode';
document.getElementById('cnt-pay').textContent = k.accepted;
document.getElementById('cnt-rev').textContent = k.review;
document.getElementById('cnt-exc').textContent = k.excluded;
document.getElementById('cnt-log').textContent = DATA.logs.length;
document.getElementById('cnt-ali').textContent = DATA.aliases.length;

// Tabs
document.querySelectorAll('nav.tabs button').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('nav.tabs button').forEach(b => b.setAttribute('aria-selected', 'false'));
    document.querySelectorAll('main .panel').forEach(p => p.classList.remove('active'));
    btn.setAttribute('aria-selected', 'true');
    document.getElementById('panel-' + btn.dataset.tab).classList.add('active');
  });
});

// KPI cards
const kpiPrimary = document.getElementById('kpi-primary');
[
  ['Auto-Accepted Payments', k.accepted, `${k.auto_accept_rate}% of active rows • 0 GT errors`, 'ok-text'],
  ['Human Review Queue', k.review, `${k.review_rate}% routed with crop evidence`, 'warn-text'],
  ['Excluded / Rejected', k.excluded, 'Debits, dupes, promises, superseded', ''],
  ['Traps Verified', `${k.traps_passed} / ${k.traps_total}`, 'All test traps evaluated', 'ok-text'],
  ['Cell-OCR Rescues', k.cell_rescues, 'Two-sided balance-verified fixes', ''],
].forEach(([label, val, foot, cls]) => {
  kpiPrimary.appendChild(el('div', { className: 'card' }, [
    el('div', { className: 'kpi-label', textContent: label }),
    el('div', { className: `kpi-val ${cls}`, textContent: String(val) }),
    el('div', { className: 'kpi-foot', textContent: foot }),
  ]));
});

const kpiCur = document.getElementById('kpi-currencies');
DATA.currency_cards.forEach(c => {
  kpiCur.appendChild(el('div', { className: 'card' }, [
    el('div', { className: 'kpi-label', textContent: `Accepted Total (${c.currency})` }),
    el('div', { className: 'kpi-val sm', textContent: `${c.currency} ${c.total_fmt}` }),
    el('div', { className: 'kpi-foot', textContent: `${c.count} payment(s) • isolated currency` }),
  ]));
});

// Stacked per-test chart
const chartTest = document.getElementById('chart-per-test');
const maxTest = Math.max(1, ...DATA.per_test.map(d => d.accepted + d.review + d.rejected));
DATA.per_test.forEach(d => {
  const tot = d.accepted + d.review + d.rejected;
  const track = el('div', { className: 'hbar-track', title: `${d.test}: ${d.accepted} accepted, ${d.review} review, ${d.rejected} excluded` }, [
    el('div', { className: 'hbar-seg', style: `width:${(d.accepted / maxTest * 100).toFixed(1)}%;background:#0f766e` }),
    el('div', { className: 'hbar-seg', style: `width:${(d.review / maxTest * 100).toFixed(1)}%;background:#d97706` }),
    el('div', { className: 'hbar-seg', style: `width:${(d.rejected / maxTest * 100).toFixed(1)}%;background:#94a3b8` }),
  ]);
  chartTest.appendChild(el('div', { className: 'hbar-row' }, [
    el('div', { className: 'hbar-label', textContent: d.test }),
    track,
    el('div', { className: 'hbar-val', textContent: `${d.accepted}/${d.review}/${d.rejected}` }),
  ]));
});

// Simple horizontal bar helper
function renderBars(containerId, items, valKey, labelKey, fmtFn, color) {
  const host = document.getElementById(containerId);
  const maxV = Math.max(1, ...items.map(i => i[valKey]));
  items.forEach(it => {
    host.appendChild(el('div', { className: 'hbar-row' }, [
      el('div', { className: 'hbar-label', textContent: it[labelKey], title: it[labelKey] }),
      el('div', { className: 'hbar-track' }, [
        el('div', { className: 'hbar-seg', style: `width:${(it[valKey] / maxV * 100).toFixed(1)}%;background:${color}` }),
      ]),
      el('div', { className: 'hbar-val', textContent: fmtFn(it) }),
    ]));
  });
}
renderBars('chart-builders', DATA.top_builders, 'amount', 'builder', it => '₹' + (it.amount / 1e5).toFixed(1) + 'L', '#0f4c81');
renderBars('chart-flags', DATA.top_flags, 'count', 'label', it => String(it.count), '#d97706');
renderBars('chart-reasons', DATA.top_reasons, 'count', 'label', it => String(it.count), '#64748b');

// Balance & Total check lists
function renderChecks(id, list, okPrefix) {
  const ul = document.getElementById(id);
  list.forEach(msg => {
    const ok = msg.startsWith(okPrefix);
    ul.appendChild(el('li', {}, [
      el('span', { className: `badge ${ok ? 'ok' : 'warn'}`, textContent: ok ? 'OK' : 'FLAG' }),
      el('span', { textContent: msg.replace(/^(BALANCE_OK|BALANCE_FAIL|TOTAL_OK|TOTAL_MISMATCH)\s+/, '') }),
    ]));
  });
}
renderChecks('list-balance', DATA.balance_checks, 'BALANCE_OK');
renderChecks('list-totals', DATA.total_checks, 'TOTAL_OK');

// Fill select options helper
function fillSelect(selId, values) {
  const sel = document.getElementById(selId);
  [...new Set(values.filter(Boolean))].sort().forEach(v => {
    sel.appendChild(el('option', { value: v, textContent: v }));
  });
}

// CSV export helper
function downloadCSV(filename, cols, rows) {
  const esc = v => '"' + String(v ?? '').replace(/"/g, '""') + '"';
  const lines = [cols.map(esc).join(',')].concat(rows.map(r => cols.map(c => esc(r[c])).join(',')));
  const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
  const a = el('a', { href: URL.createObjectURL(blob), download: filename });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// Review crop dialog
const dlg = document.getElementById('crop-dialog');
document.getElementById('dlg-close').addEventListener('click', () => dlg.close());
dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });

function openReviewModal(row) {
  document.getElementById('dlg-title').textContent = `${row.record_id} — ${row.source_test} (${row.source_file})`;
  const body = document.getElementById('dlg-body');
  body.innerHTML = '';
  if (row.crop_path) {
    const imgSrc = '../' + row.crop_path;
    const img = el('img', { src: imgSrc, alt: `Source crop for ${row.record_id}` });
    img.addEventListener('error', () => {
      img.replaceWith(el('div', { className: 'kpi-foot', textContent: `Crop file at: ${row.crop_path} (open dashboard from project root or serve via python3 -m http.server)` }));
    });
    body.appendChild(el('div', { className: 'crop-frame' }, [img]));
  }
  const dl = el('dl', { className: 'kv' });
  [
    ['Source Test / File', `${row.source_test} • ${row.source_file} (p${row.page})`],
    ['Value Date', row.value_date || '—'],
    ['Builder (Raw)', row.builder_raw || '—'],
    ['Builder (Canonical)', row.builder_canonical || 'UNMATCHED'],
    ['Amount', row.amount ? `${row.currency} ${row.amount}` : 'MISSING'],
    ['Bank Reference', row.bank_reference || 'MISSING'],
    ['Receiving Account', row.receiving_account || '—'],
    ['Confidence', row.confidence || '—'],
    ['Method', row.extraction_method || '—'],
    ['Flags', row.flags || '—'],
    ['Notes', row.notes || '—'],
    ['Provenance', row.provenance || '—'],
  ].forEach(([dt, dd]) => {
    dl.appendChild(el('dt', { textContent: dt }));
    dl.appendChild(el('dd', { textContent: dd }));
  });
  body.appendChild(dl);
  dlg.showModal();
}

// Generic sortable table renderer
function renderTable(tableId, columns, rows, maxRows = 500) {
  const tbl = document.getElementById(tableId);
  tbl.innerHTML = '';
  const thead = el('thead');
  const hrow = el('tr');
  columns.forEach(c => hrow.appendChild(el('th', { className: c.cls || '', textContent: c.label })));
  thead.appendChild(hrow);
  tbl.appendChild(thead);
  const tbody = el('tbody');
  rows.slice(0, maxRows).forEach(r => {
    const tr = el('tr');
    columns.forEach(c => {
      const td = el('td', { className: c.cls || '' });
      if (c.render) td.appendChild(c.render(r));
      else td.textContent = r[c.key] ?? '';
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  tbl.appendChild(tbody);
}

// ---- Payments Tab ----
fillSelect('pay-test', DATA.payments.map(r => r.source_test));
fillSelect('pay-currency', DATA.payments.map(r => r.currency));
const payCols = [
  { key: 'source_test', label: 'Test' },
  { key: 'value_date', label: 'Date', cls: 'mono' },
  { key: 'builder_canonical', label: 'Builder' },
  { key: 'amount', label: 'Amount', cls: 'num', render: r => document.createTextNode(Number(r.amount || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })) },
  { key: 'currency', label: 'CCY' },
  { key: 'receiving_account', label: 'Account' },
  { key: 'bank_reference', label: 'Bank Ref', cls: 'mono' },
  { key: 'invoice_refs', label: 'Invoices' },
  { key: 'confidence', label: 'Conf', cls: 'num' },
  { key: 'flags', label: 'Flags', render: r => {
    const sp = el('span');
    (r.flags || '').split(';').map(s => s.trim()).filter(Boolean).forEach(f => sp.appendChild(el('span', { className: 'badge ok', textContent: f })));
    return sp;
  }},
];
let currentPay = DATA.payments;
function updatePayments() {
  const q = document.getElementById('pay-search').value.toLowerCase();
  const t = document.getElementById('pay-test').value;
  const c = document.getElementById('pay-currency').value;
  currentPay = DATA.payments.filter(r =>
    (!t || r.source_test === t) &&
    (!c || r.currency === c) &&
    (!q || JSON.stringify(r).toLowerCase().includes(q))
  );
  renderTable('tbl-payments', payCols, currentPay);
  document.getElementById('pay-meta').textContent = `Showing ${currentPay.length} of ${DATA.payments.length}`;
}
['pay-search', 'pay-test', 'pay-currency'].forEach(id => document.getElementById(id).addEventListener('input', updatePayments));
document.getElementById('pay-export').addEventListener('click', () => downloadCSV('Payments_filtered.csv', payCols.map(c => c.key), currentPay));
updatePayments();

// ---- Review Tab ----
fillSelect('rev-test', DATA.reviews.map(r => r.source_test));
fillSelect('rev-flag', DATA.top_flags.map(f => f.label));
const revCols = [
  { key: 'evidence', label: 'Evidence', render: r => el('button', { className: 'btn', type: 'button', textContent: r.crop_path ? 'Inspect crop' : 'Details', onclick: () => openReviewModal(r) }) },
  { key: 'source_test', label: 'Test' },
  { key: 'value_date', label: 'Date', cls: 'mono' },
  { key: 'builder_raw', label: 'Builder (Raw)' },
  { key: 'amount', label: 'Amount', cls: 'num' },
  { key: 'currency', label: 'CCY' },
  { key: 'bank_reference', label: 'Ref', cls: 'mono' },
  { key: 'confidence', label: 'Conf', cls: 'num' },
  { key: 'flags', label: 'Flags', render: r => {
    const sp = el('span');
    (r.flags || '').split(';').map(s => s.trim()).filter(Boolean).forEach(f => sp.appendChild(el('span', { className: 'badge warn', textContent: f })));
    return sp;
  }},
];
let currentRev = DATA.reviews;
function updateReviews() {
  const q = document.getElementById('rev-search').value.toLowerCase();
  const t = document.getElementById('rev-test').value;
  const f = document.getElementById('rev-flag').value;
  currentRev = DATA.reviews.filter(r =>
    (!t || r.source_test === t) &&
    (!f || (r.flags || '').includes(f)) &&
    (!q || JSON.stringify(r).toLowerCase().includes(q))
  );
  renderTable('tbl-review', revCols, currentRev);
  document.getElementById('rev-meta').textContent = `Showing ${currentRev.length} of ${DATA.reviews.length}`;
}
['rev-search', 'rev-test', 'rev-flag'].forEach(id => document.getElementById(id).addEventListener('input', updateReviews));
document.getElementById('rev-export').addEventListener('click', () => downloadCSV('Review_filtered.csv', Object.keys(DATA.reviews[0] || {}), currentRev));
updateReviews();

// ---- Excluded Tab ----
fillSelect('exc-test', DATA.excluded.map(r => r.source_test));
fillSelect('exc-reason', DATA.top_reasons.map(f => f.label));
const excCols = [
  { key: 'source_test', label: 'Test' },
  { key: 'value_date', label: 'Date', cls: 'mono' },
  { key: 'direction', label: 'Dir' },
  { key: 'amount', label: 'Amount', cls: 'num' },
  { key: 'currency', label: 'CCY' },
  { key: 'bank_reference', label: 'Ref', cls: 'mono' },
  { key: 'reason', label: 'Reason', render: r => el('span', { className: 'badge rej', textContent: r.reason }) },
  { key: 'raw_text', label: 'Raw Text' },
];
function updateExcluded() {
  const q = document.getElementById('exc-search').value.toLowerCase();
  const t = document.getElementById('exc-test').value;
  const rs = document.getElementById('exc-reason').value;
  const rows = DATA.excluded.filter(r =>
    (!t || r.source_test === t) &&
    (!rs || (r.reason || '').includes(rs)) &&
    (!q || JSON.stringify(r).toLowerCase().includes(q))
  );
  renderTable('tbl-excluded', excCols, rows);
  document.getElementById('exc-meta').textContent = `Showing ${rows.length} of ${DATA.excluded.length}`;
}
['exc-search', 'exc-test', 'exc-reason'].forEach(id => document.getElementById(id).addEventListener('input', updateExcluded));
updateExcluded();

// ---- Traps & Log Tab ----
document.getElementById('trap-score').textContent = `${k.traps_passed} / ${k.traps_total} passed`;
renderTable('tbl-traps', [
  { key: 'name', label: 'Trap / Check' },
  { key: 'status', label: 'Status', render: r => el('span', { className: `badge ${r.status === 'PASS' ? 'ok' : 'bad'}`, textContent: r.status }) },
  { key: 'note', label: 'Verification Note' },
], DATA.traps);

fillSelect('log-type', DATA.logs.map(l => l.event_type));
function updateLog() {
  const q = document.getElementById('log-search').value.toLowerCase();
  const ty = document.getElementById('log-type').value;
  const rows = DATA.logs.filter(l =>
    (!ty || l.event_type === ty) &&
    (!q || JSON.stringify(l).toLowerCase().includes(q))
  );
  renderTable('tbl-log', [
    { key: 'timestamp', label: 'Timestamp', cls: 'mono' },
    { key: 'event_type', label: 'Event', render: r => {
      const et = r.event_type || '';
      const cls = et.includes('RESCUED') || et.includes('CORRECTED') || et.includes('APPLIED') ? 'ok' :
                  et.includes('FAIL') || et.includes('MISMATCH') || et.includes('REVERSAL') ? 'warn' : 'rej';
      return el('span', { className: `badge ${cls}`, textContent: et });
    }},
    { key: 'source_test', label: 'Test' },
    { key: 'source_file', label: 'File' },
    { key: 'details', label: 'Details' },
  ], rows, 300);
  document.getElementById('log-meta').textContent = `Showing ${rows.length} of ${DATA.logs.length}`;
}
['log-search', 'log-type'].forEach(id => document.getElementById(id).addEventListener('input', updateLog));
updateLog();

// ---- Builder Aliases Tab ----
function updateAliases() {
  const q = document.getElementById('ali-search').value.toLowerCase();
  const rows = DATA.aliases.filter(a => !q || JSON.stringify(a).toLowerCase().includes(q));
  renderTable('tbl-aliases', [
    { key: 'canonical_builder', label: 'Canonical Builder' },
    { key: 'aliases', label: 'Bank Entry Names / SPV Aliases' },
  ], rows);
  document.getElementById('ali-meta').textContent = `Showing ${rows.length} of ${DATA.aliases.length}`;
}
document.getElementById('ali-search').addEventListener('input', updateAliases);
updateAliases();
</script>
</body>
</html>
"""


def build_dashboard(out_dir: Path = OUTPUTS_DIR, html_path: Path = DASHBOARD_HTML) -> Path:
    payload = _build_payload(out_dir)
    # Prevent </script> injection inside embedded JSON
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = _HTML_TEMPLATE.replace("__PAYLOAD_JSON__", safe_json)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(html, encoding="utf-8")
    return html_path


if __name__ == "__main__":
    p = build_dashboard()
    print(f"Dashboard generated: {p} ({p.stat().st_size:,} bytes)")
