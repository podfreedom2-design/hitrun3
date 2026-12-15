"""Build a self-contained offline HTML dashboard (Thai + English), V3 visual style.

  python dashboard.py                         # writes out/dashboard.html
  python dashboard.py --out out/dashboard.html --no-signal

Uses the frozen snapshot or data/cache for the current signal, and results/ for
backtest charts (equity, drawdown, yearly, metrics). Never talks to a broker.
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from config import ROOT, load_config, resolve
from data import load_market
import live_signal as ls
import signals as sg

OUT_DEFAULT = ROOT / "out" / "dashboard.html"

# V3 colour language
COL = {
    "P3": "#1f4eb4", "P2": "#16a34a", "P1": "#d95f02", "BH": "#64748b",
    "STOCKS": "#16a34a", "GOLD": "#ca8a04", "CASH": "#64748b",
    "RISK": "#2563eb", "GLD": "#ca8a04", "SGOV": "#64748b", "TBILL": "#64748b",
    "dd": "#dc2626", "ok": "#16a34a", "bad": "#dc2626",
}
REG_TH = {
    "CASH": ("เงินสด / CASH", COL["CASH"]),
    "STOCKS": ("หุ้นไทย Top-5 / THAI STOCKS", COL["STOCKS"]),
    "GOLD": ("ทองแท่ง THGOLD / GOLD BAR", COL["GOLD"]),
}
US_TH = {
    "SGOV": ("พัก SGOV / PARK SGOV", COL["SGOV"]),
    "TBILL": ("พัก T-bill / PARK T-BILL", COL["TBILL"]),
    "GLDM": ("ถือทอง GLDM / HOLD GLDM (สัญญาณ GLD)", COL["GLD"]),
    "GLD": ("ถือทอง GLDM / HOLD GLDM (สัญญาณ GLD)", COL["GLD"]),
    "QQQ": ("ถือ QQQ / HOLD QQQ", COL["RISK"]),
    "RISK": ("ถือ QQQ / HOLD QQQ", COL["RISK"]),
}

CSS = """
body{font-family:Tahoma,'Sarabun',sans-serif;background:#f1f5f9;margin:0;color:#0f172a}
.wrap{max-width:1200px;margin:auto;padding:18px}h1{margin:4px 0}h2{margin:0 0 10px;font-size:19px}
.card{background:#fff;border-radius:14px;padding:16px 18px;margin:14px 0;box-shadow:0 1px 3px #0002}
.b{color:#fff;border-radius:999px;padding:3px 12px;font-size:14px;white-space:nowrap}
.reg{font-size:22px;font-weight:bold;color:#fff;border-radius:12px;padding:10px 18px;display:inline-block;margin:4px 8px 4px 0}
.alert{border-radius:10px;padding:12px 16px;margin:8px 0;font-size:16px;font-weight:bold}
.alert.due{background:#fef3c7;border:2px solid #f59e0b}.alert.regime{background:#fee2e2;border:2px solid #ef4444}
.alert.error{background:#fee2e2;border:2px solid #b91c1c}
.alert.info{background:#e0f2fe;border:1px solid #38bdf8;font-weight:normal}
.alert.ok{background:#dcfce7}
table{border-collapse:collapse;width:100%}td,th{padding:8px;border-bottom:1px solid #e2e8f0;text-align:left}
th{background:#f8fafc}tr.pick{background:#f0fdf4}
.kpis{display:flex;gap:12px;flex-wrap:wrap}
.kpi{flex:1;min-width:160px;background:#fff;border-radius:14px;padding:14px;box-shadow:0 1px 3px #0002}
.kt{color:#64748b;font-size:13px}.kv{font-size:24px;font-weight:bold}.ks{color:#64748b;font-size:12px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}@media(max-width:900px){.grid{grid-template-columns:1fr}}
.foot{color:#64748b;font-size:12px}a{color:#1d4ed8}
.neg{color:#dc2626}.pos{color:#16a34a}
.dry{background:#fff7ed;border:1px solid #fdba74;border-radius:10px;padding:8px 12px;margin:8px 0;font-size:14px}
"""


def _esc(s) -> str:
    return html.escape("" if s is None else str(s))


def _pct(x, digits=1):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return "n/a"
    return f"{x*100:+.{digits}f}%"


def _num(x, digits=2, comma=True):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return "n/a"
    fmt = f",.{digits}f" if comma else f".{digits}f"
    return format(float(x), fmt)


def _badge(ok, yes, no):
    if ok is None:
        return '<span class="b" style="background:#94a3b8">ไม่มีข้อมูล / n/a</span>'
    return f'<span class="b" style="background:{"#16a34a" if ok else "#dc2626"}">{yes if ok else no}</span>'


def _kpi(title, value, sub=""):
    return f'<div class="kpi"><div class="kt">{title}</div><div class="kv">{value}</div><div class="ks">{sub}</div></div>'


def _fig_html(fig, first: bool) -> str:
    import plotly.io as pio
    fig.update_layout(template="plotly_white", margin=dict(l=40, r=20, t=40, b=30), height=380,
                      font=dict(family="Tahoma, Sarabun, sans-serif"),
                      legend=dict(orientation="h", y=1.12))
    return pio.to_html(fig, include_plotlyjs=True if first else False, full_html=False,
                       config={"displaylogo": False, "responsive": True})


def _load_results(results: Path) -> dict:
    out = {"metrics": None, "equity": None, "yearly": None, "overlap": None, "signal": None}
    mj = results / "metrics.json"
    if mj.exists():
        out["metrics"] = json.loads(mj.read_text(encoding="utf-8"))
    eq = results / "equity_curves.csv"
    if eq.exists():
        df = pd.read_csv(eq, parse_dates=["date"]).set_index("date")
        out["equity"] = df
    yr = results / "yearly_returns.csv"
    if yr.exists():
        out["yearly"] = pd.read_csv(yr)
    ov = results / "gold_overlap.json"
    if ov.exists():
        out["overlap"] = json.loads(ov.read_text(encoding="utf-8"))
    vj = results / "variants" / "variants_results.json"
    if vj.exists():
        try:
            out["variants"] = json.loads(vj.read_text(encoding="utf-8"))
        except Exception:
            pass
    for name in ("current_signal.json", "current_signal_latest.json", "current_signal_2026-11-30_official.json"):
        p = results / name
        if p.exists():
            try:
                out["signal"] = json.loads(p.read_text(encoding="utf-8"))
                break
            except Exception:
                pass
    return out


def _metrics_table(summary: dict) -> str:
    """summary is metrics.json['summary'] -> {P3: {full,is,oos}, ...}"""
    rows = ""
    order = [("P3", "P3 + A (official)"), ("P3_noA", "P3 without A"), ("P2", "P2 + A"), ("P2_noA", "P2 without A"),
             ("P1_V3_only", "P1 (V3 only)"),
             ("BH_50_50_SET_QQQ_nocost", "BH 50/50 SET+QQQ (no cost)")]
    wins = [("full", "Full 2012–2026"), ("is", "IS 2012–2020"), ("oos", "OOS 2021+")]
    head = "<tr><th>Portfolio</th><th>Window</th><th>CAGR</th><th>Max DD</th><th>Calmar</th><th>Sharpe</th><th>End (THB)</th></tr>"
    for key, lab in order:
        block = (summary or {}).get(key) or {}
        for w, wlab in wins:
            m = block.get(w) or {}
            if not m or m.get("cagr") is None:
                continue
            dd = m.get("max_dd")
            rows += (f"<tr><td><b>{_esc(lab)}</b></td><td>{_esc(wlab)}</td>"
                     f"<td>{_pct(m.get('cagr'))}</td>"
                     f"<td class='neg'>{_pct(dd)}</td>"
                     f"<td>{_num(m.get('calmar'), 3)}</td>"
                     f"<td>{_num(m.get('sharpe'), 2)}</td>"
                     f"<td>{_num(m.get('end_value'), 0)}</td></tr>")
    if not rows:
        return "<p class='foot'>ยังไม่มีผล backtest — รัน BACKTEST.bat ก่อน / No backtest results yet.</p>"
    return f"<table>{head}{rows}</table>"


def _charts(equity: pd.DataFrame | None, overlap: dict | None, yearly: pd.DataFrame | None) -> list[str]:
    import plotly.graph_objects as go

    figs = []
    if equity is not None and len(equity):
        f1 = go.Figure()
        styles = [
            ("P3", "P3 + A (official)", COL["P3"], 2.6),
            ("P3_noA", "P3 without A", "#8fa9de", 1.6),
            ("P2", "P2 + A", COL["P2"], 2.2),
            ("P1_V3_only", "P1 V3 only", COL["P1"], 1.4),
            ("BH_50_50_SET_QQQ_nocost", "BH 50/50 SET+QQQ (no cost)", COL["BH"], 1.2),
        ]
        for col, name, c, w in styles:
            if col in equity.columns:
                s = equity[col].dropna()
                f1.add_scatter(x=s.index, y=s.values, name=name, line=dict(width=w, color=c))
        # gold-overlap shading (P3)
        eps = ((overlap or {}).get("P3") or {}).get("episodes") or []
        first_shade = True
        for ep in eps:
            x0 = pd.Timestamp(ep["first_signal"])
            # hold through the month of last_signal (~ next month start)
            x1 = pd.Timestamp(ep["last_signal"]) + pd.offsets.MonthBegin(1)
            f1.add_vrect(x0=x0, x1=x1, fillcolor="#facc15", opacity=0.18, line_width=0,
                         annotation_text="gold overlap" if first_shade else None,
                         annotation_position="top left")
            first_shade = False
        f1.update_yaxes(type="log", title="THB (log)")
        f1.update_layout(title="มูลค่าพอร์ต / Equity — เริ่ม 300,000 บาท (แถบเหลือง = ช่วงถือทองซ้อนกันทั้งสองขา)")
        f1.add_vline(x=pd.Timestamp("2021-01-04"), line_dash="dot", line_color="#000")
        figs.append(_fig_html(f1, True))

        f2 = go.Figure()
        for col, name, c, w in styles[:3]:
            if col in equity.columns:
                s = equity[col].dropna()
                dd = (s / s.cummax() - 1) * 100
                f2.add_scatter(x=dd.index, y=dd.values, name=name, line=dict(width=w, color=c),
                               fill="tozeroy" if col == "P3" else None)
        f2.update_layout(title="Drawdown (%) จากจุดสูงสุด / from peak", yaxis_title="%")
        figs.append(_fig_html(f2, False))
    else:
        figs.append("<p class='foot'>ไม่มีกราฟ equity — รัน BACKTEST.bat ก่อน</p>")
        figs.append("")

    if yearly is not None and len(yearly):
        import plotly.graph_objects as go
        f3 = go.Figure()
        ycol = yearly.columns[0]
        years = yearly[ycol].tolist() if ycol.lower() in ("year", "years") else yearly.iloc[:, 0].tolist()
        # the file is year,P3,P2,...
        if "year" in yearly.columns:
            years = yearly["year"].tolist()
            for col, c in (("P3", COL["P3"]), ("P2", COL["P2"]), ("P1_V3_only", COL["P1"])):
                if col in yearly.columns:
                    vals = [v * 100 for v in yearly[col].tolist()]
                    f3.add_bar(x=years, y=vals, name=col, marker_color=c)
        f3.update_layout(title="ผลตอบแทนรายปี / Calendar-year return (%)", barmode="group", yaxis_title="%")
        figs.append(_fig_html(f3, False))
    else:
        figs.append("")
    return figs


def _order_table(orders: list, sleeve_label: str) -> str:
    if not orders:
        return f"<p>ไม่มีคำสั่งในฝั่งนี้ / no orders — { _esc(sleeve_label) }</p>"
    # orders are dicts with mixed keys
    keys = []
    for o in orders:
        for k in o:
            if k not in keys:
                keys.append(k)
    head = "".join(f"<th>{_esc(k)}</th>" for k in keys)
    rows = ""
    for o in orders:
        tds = ""
        for k in keys:
            v = o.get(k, "")
            if k == "action":
                col = "#16a34a" if str(v).upper() == "BUY" else "#dc2626" if str(v).upper() == "SELL" else "#64748b"
                tds += f'<td><span class="b" style="background:{col}">{_esc(v)}</span></td>'
            else:
                tds += f"<td>{_esc(v)}</td>"
        rows += f"<tr>{tds}</tr>"
    return f"<table><tr>{head}</tr>{rows}</table>"


def _inputs_table(inputs: dict) -> str:
    rows = ""
    for k, v in inputs.items():
        if k == "USDTHB":
            rows += f"<tr><td><b>USDTHB</b></td><td>{_num(v, 3)}</td><td></td><td></td><td></td><td></td></tr>"
            continue
        if not isinstance(v, dict):
            continue
        close, sma = v.get("close"), v.get("sma200")
        gap = v.get("gap_vs_sma")
        mom = v.get("mom12m")
        above = None if (close is None or sma is None) else close > sma
        rows += (f"<tr><td><b>{_esc(k)}</b></td><td>{_num(close)}</td><td>{_num(sma)}</td>"
                 f"<td class='{'pos' if (gap or 0) > 0 else 'neg'}'>{_pct(gap)}</td>"
                 f"<td class='{'pos' if (mom or 0) > 0 else 'neg'}'>{_pct(mom) if mom is not None or 'mom12m' in v else '—'}</td>"
                 f"<td>{_esc(v.get('bar_date'))} {_badge(above, 'เหนือ SMA200 ✓ / above', 'ต่ำกว่า SMA200 ✗ / below')}</td></tr>")
    return ("<table><tr><th>Series</th><th>Close</th><th>SMA200</th><th>Gap</th><th>12m mom</th><th>Bar / สถานะ</th></tr>"
            f"{rows}</table>")


def _variant_panel(src: dict, res: dict, sig: dict) -> str:
    """Small side panel: research variant B next to the official P3 signal.  PAPER-TRADE ONLY."""
    vp = (src or {}).get("variant_paper") or {}
    if not vp or "error" in vp:
        return ""
    k = vp.get("k", 0)
    exp = vp.get("thai_stock_exposure", 0.0)
    smas = vp.get("set_smas") or {}
    above = vp.get("above") or {}
    chips = " ".join(
        _badge(above.get(n), f"SMA{_esc(n)} {_num(v)} ✓", f"SMA{_esc(n)} {_num(v)} ✗")
        for n, v in smas.items())
    reg = vp.get("thai_regime")
    names = vp.get("thai_names") or []
    nm = (", ".join(_esc(r["symbol"].replace(".BK", "")) for r in names) if names else "—")
    p3_th = sig.get("thai_regime") or "?"
    lo = (src or {}).get("variant_paper_last_official") or {}
    lo_html = (f"<div class='foot'>สิ้นเดือนล่าสุด / last official month-end {_esc(lo.get('asof'))}: "
               f"SET เหนือ {lo.get('k')}/3 เส้น → หุ้นไทย {_pct(lo.get('thai_stock_exposure'))} ({_esc(lo.get('thai_regime'))})</div>"
               if lo else "")
    vm = ""
    v = (res or {}).get("variants") or {}
    t1 = v.get("test1") or {}
    if t1:
        rows = "".join(
            f"<tr><td><b>{_esc(name)}</b></td><td>{_pct(t1[key].get('cagr'))}</td><td>{_pct(t1[key].get('max_dd'))}</td>"
            f"<td>{_num(t1[key].get('calmar'), 2)}</td><td>{_pct(t1[key].get('oos_dd'))}</td></tr>"
            for name, key in (("P3 without A", "P3"), ("A: 50/50 every 6m (= official default)", "A"), ("B: A + graded SMA (paper)", "B")) if key in t1)
        vm = ("<table><tr><th>Backtest 2012–2026</th><th>CAGR</th><th>Max DD</th><th>Calmar</th><th>OOS DD</th></tr>"
              f"{rows}</table>")
    return f"""<div class="card" style="border:2px dashed #a855f7">
  <h2>🧪 Variant B — PAPER-TRADE ONLY / ทดลองบนกระดาษเท่านั้น (ไม่ใช่สัญญาณจริง)</h2>
  <p>ระบบจริง = <b>P3 + A</b> (ไทย: {_esc(p3_th)}). Variant B (= A + ปรับสัดส่วนหุ้นไทยตามจำนวนเส้น SMA): หุ้นไทย = จำนวนเส้น SMA ที่ SET อยู่เหนือ ÷ 3, ที่เหลือถือเงินสด;
     ทองเฉพาะเมื่อ SET ต่ำกว่าทุกเส้น; ปรับสองขากลับ 50/50 ทุก 6 เดือนเหมือน A (ค่าโอน/FX 0.4%).</p>
  <div>{chips}</div>
  <p>SET {_num(vp.get('set_close'))} เหนือ <b>{k}/3</b> เส้น → หุ้นไทย <b>{_pct(exp)}</b> ({_esc(reg)}) · หุ้น: {nm} ·
     US: <b>{_esc(vp.get('us_target'))}</b> · rebalance ถัดไป: {_esc(vp.get('next_sleeve_rebalance'))}</p>
  {lo_html}{vm}
  <div class='foot'>Do not trade this panel. It exists to paper-trade variant B next to the official P3 for a few months (see AUDIT.md §Variants).</div>
</div>"""


def _rebalance_card(src: dict) -> str:
    """Variant A (official default): Jun/Dec 50/50 sleeve rebalance -> direction + THB/USD amount (or formula + example)."""
    rb = (src or {}).get("rebalance") or {}
    if not rb or not rb.get("enabled"):
        return ""
    hot = rb.get("applies_now")
    month = rb.get("is_rebalance_month")
    cls = "due" if hot else ("info" if not month else "due")
    body = ""
    if month or hot:
        if not rb.get("leg_values_known"):
            e = rb.get("example") or {}
            body = (f"<p>ไม่มีมูลค่าพอร์ตจริงที่ยืนยันได้ จึงไม่ระบุยอดโอน / "
                    f"no verified account values, no transfer instruction.</p>"
                    f"<p><b>สูตร / Formula:</b> {_esc(rb.get('formula'))}</p>"
                    f"<p>ตัวอย่าง / Example: ไทย {_num(e.get('thai_thb'), 0)} / US {_num(e.get('us_thb'), 0)} บาท → โอน "
                    f"<b>{_num(e.get('amount_thb'), 0)} บาท {_esc(e.get('direction'))}</b> (ค่าโอน ~{_num(e.get('fee_thb'), 0)} บาท) "
                    f"→ ไทย {_num(e.get('thai_after_thb'), 0)} / US {_num(e.get('us_after_thb'), 0)}</p>")
        elif rb.get("direction") == "NONE":
            body = (f"<p>ไทย {_num(rb.get('thai_value_thb'), 0)} บาท · US {_num(rb.get('us_value_thb'), 0)} บาท → "
                    f"สมดุล 50/50 แล้ว ไม่ต้องโอน / already 50/50.</p>")
        else:
            body = (f"<p>ขาไทย {_num(rb.get('thai_value_thb'), 0)} บาท · ขา US {_num(rb.get('us_value_thb'), 0)} บาท "
                    f"(USDTHB {_num(rb.get('usdthb'), 2)})</p>"
                    f"<p class='alert due'>โอน / TRANSFER <b>{_esc(rb.get('direction'))}</b>: "
                    f"<b>{_num(rb.get('amount_thb'), 0)} บาท</b> (≈ ${_num(rb.get('amount_usd'), 2)}) · ค่า FX/โอนโดยประมาณ "
                    f"{_num(rb.get('fee_thb'), 0)} บาท (≈ ${_num(rb.get('fee_usd'), 2)}) → ไทย {_num(rb.get('thai_after_thb'), 0)} / "
                    f"US {_num(rb.get('us_after_thb'), 0)} บาท</p>"
                    + ("<p class='foot'>ใบสั่งด้านล่างรวมการโอนนี้แล้ว / order sheet below already includes the transfer</p>" if hot else
                       "<p class='foot'>ตัวเลขชั่วคราว — ยืนยันตอนปิดตลาดวันสิ้นเดือน / indicative until the month-end close</p>"))
    else:
        body = f"<p class='foot'>{_esc(rb.get('formula'))}</p>"
    return f"""<div class="card" style="border:2px solid #2563eb">
  <h2>⚖️ ปรับสัดส่วน 50/50 ทุก 6 เดือน / Sleeve rebalance (variant A = ค่าเริ่มต้นของระบบ)</h2>
  <div class="alert {cls}">{_esc(rb.get('headline'))}</div>{body}
  <div class="foot">SET decision date: {_esc(rb.get('decision_date'))}</div>
</div>"""


def render(cfg, res, live, generated: str) -> str:
    source = live or res.get("signal") or {}
    sig = source.get("signal") or {}
    data_checks = source.get("data_checks") or {}
    expiry = source.get("orders_valid_until_bangkok")
    current_plan = bool(source.get("orders_ready") and expiry and ls._bangkok_now() < pd.Timestamp(expiry))
    thai_orders = dict(source.get("thai_orders") or {})
    us_orders = dict(source.get("us_orders") or {})
    note = source.get("rebalance_note") or ""
    win = source.get("plan_window") or {}
    thai_until = win.get("thai_leg_valid_until_bangkok")
    thai_closed = bool(current_plan and thai_until and ls._bangkok_now() >= pd.Timestamp(thai_until))
    if thai_closed:   # SET closed: a stored Thai sheet must not be re-shown during the remaining US window
        thai_orders["orders"] = []
    if not current_plan:
        thai_orders["orders"] = us_orders["orders"] = []
        if source.get("rebalance"):
            source = {**source, "rebalance": {**source["rebalance"], "applies_now": False,
                                             "headline": "Preview only — no current order plan"}}
    # The DATA banner reports the real data check (fix 6). A missing/expired order plan is shown separately and
    # never alters the data verdict; orders stay hidden whenever there is no current plan (above).
    stored_label = ""
    if live is None and data_checks:
        stored_label = f" (as of {_esc(generated)}; stored signal, not re-checked now / ผลตรวจที่บันทึกไว้ ไม่ได้ตรวจใหม่ตอนนี้)"
    mode = sig.get("mode") or cfg.get("mode") or "P3"
    asof = sig.get("asof") or "—"
    us_asof = sig.get("us_asof") or asof
    thai_reg = sig.get("thai_regime") or "?"
    us_tgt = sig.get("us_target") or "?"
    tlab, tcol = REG_TH.get(thai_reg, (thai_reg, "#64748b"))
    ulab, ucol = US_TH.get(us_tgt, (us_tgt, "#64748b"))

    # alerts
    alerts = []
    alerts.append(f'<div class="dry">DRY-RUN เท่านั้น — โปรแกรมนี้ไม่ส่งคำสั่งซื้อขายจริง / '
                  f'This dashboard never talks to a broker. Place orders yourself.</div>')
    if note:
        cls = "due" if "OFFICIAL" in note or "CANDIDATE" in note else "info"
        alerts.append(f'<div class="alert {cls}">{_esc(note)}</div>')
    if current_plan:
        plan_txt = "<br>".join(_esc(x) for x in ls.plan_lines(source)) if win else (
            f"earliest execution {_esc(source['execution_date'])} · valid until {_esc(expiry)} Bangkok")
        alerts.append(f'<div class="alert info">{plan_txt}<br>'
                      f'ตรวจราคาและรอเงินเคลียร์ก่อนซื้อ / recheck prices and wait for funds to settle before buying'
                      f'{"<br><b>THAI LEG CLOSED / ขาไทยปิดแล้ว (SET ปิด)</b>" if thai_closed else ""}</div>')
    elif sig or source.get("order_blockers"):
        reasons = source.get("order_blockers") or ["No verified current order plan"]
        alerts.append('<div class="alert info">ยังไม่มีแผนเทรดรอบนี้ / No current order plan — preview only · '
                      'do not place orders from this page / ห้ามส่งคำสั่งตามหน้านี้</div>')
        alerts.append(f'<div class="alert error">ORDERS BLOCKED / ไม่ออกใบสั่ง: {_esc("; ".join(reasons))}</div>')
    if data_checks:
        if data_checks.get("ok"):
            alerts.append(f'<div class="alert ok">ข้อมูลราคาพร้อมใช้ / Market data looks fresh (DATA: OK{stored_label})</div>')
        else:
            stale = data_checks.get("stale_core_series") or []
            nerr = data_checks.get("n_validation_errors") or 0
            alerts.append(f'<div class="alert error">ข้อมูลไม่พร้อมเทรด / DATA NOT OK{stored_label} — '
                          f'stale={_esc(stale)} validation_errors={nerr}. อย่าเทรดตามสัญญาณนี้ / do not trade on this signal.</div>')
            for e in (data_checks.get("validation_errors") or [])[:8]:
                alerts.append(f'<div class="alert info">⚠️ {_esc(e)}</div>')
        lag = data_checks.get("lag") or {}
        if lag:
            bits = " · ".join(f"{k} {v.get('last_bar')} ({v.get('days_behind')}d)" for k, v in lag.items())
            alerts.append(f'<div class="foot">Last bars / แท่งล่าสุด: {_esc(bits)}</div>')

    names = sig.get("thai_names") or []
    names_html = ""
    if thai_reg == "STOCKS" and names:
        names_html = "<p>Top-5: " + ", ".join(
            f"<b>{_esc(r['symbol'].replace('.BK',''))}</b> {_pct(r.get('mom'))}" for r in names) + "</p>"
    w = sig.get("target_weights") or {}
    w_html = ", ".join(f"{_esc(k)} {v:.0%}" for k, v in w.items()) if w else "—"

    inputs = sig.get("inputs") or {}
    inputs_html = _inputs_table(inputs) if inputs else "<p class='foot'>ยังไม่มีสัญญาณ — รัน SIGNAL.bat</p>"

    tnav = thai_orders.get("sleeve_nav_thb")
    unav = us_orders.get("sleeve_nav_usd")
    ufx = us_orders.get("fx_usdthb")
    thai_ord_html = _order_table(thai_orders.get("orders") or [], "Thai")
    us_ord_html = _order_table(us_orders.get("orders") or [], "US")
    tnotes = "".join(f"<div class='foot'>note: {_esc(n)}</div>" for n in (thai_orders.get("notes") or []))
    unotes = "".join(f"<div class='foot'>note: {_esc(n)}</div>" for n in (us_orders.get("notes") or []))

    summary = ((res.get("metrics") or {}).get("summary")) if res else None
    kpis = ""
    p3f = ((summary or {}).get("P3") or {}).get("full") or {}
    p3o = ((summary or {}).get("P3") or {}).get("oos") or {}
    p2f = ((summary or {}).get("P2") or {}).get("full") or {}
    if p3f:
        kpis = (
            _kpi("P3 + A CAGR (full)", _pct(p3f.get("cagr")), f"Max DD {_pct(p3f.get('max_dd'))} · Calmar {_num(p3f.get('calmar'),3)}")
            + _kpi("P3 + A OOS 2021+", _pct(p3o.get("cagr")), f"Calmar {_num(p3o.get('calmar'),3)}")
            + _kpi("P2 + A CAGR (full)", _pct(p2f.get("cagr")), f"Max DD {_pct(p2f.get('max_dd'))} · Calmar {_num(p2f.get('calmar'),3)}")
            + _kpi("P3 + A จบที่ / end", f"{_num(p3f.get('end_value'),0)} บาท", f"{p3f.get('start')} → {p3f.get('end')}")
        )

    figs = _charts(res.get("equity") if res else None, res.get("overlap") if res else None,
                   res.get("yearly") if res else None)
    met_table = _metrics_table(summary)
    saved_delay = ((res.get("metrics") or {}).get("config") or {}).get("backtest", {}).get("exec_delay_trading_days")
    if summary and not saved_delay:
        met_table = ('<p class="alert info">ผลย้อนหลังแบบใช้ราคาปิดวันสัญญาณ / legacy same-close results. '
                     'Run BACKTEST.bat for the next-session model.</p>' + met_table)
    ov = ((res.get("overlap") or {}).get("P3") or {}) if res else {}
    ov_html = ""
    if ov:
        eps = ov.get("episodes") or []
        elist = "".join(f"<li>{_esc(e.get('first_signal'))} → {_esc(e.get('last_signal'))} ({e.get('months')} เดือน / months)</li>" for e in eps)
        ov_html = (f"<p>ถือทองพร้อมกันทั้งสองขา / both sleeves in gold: <b>{ov.get('both_gold_months',0)}</b> จาก "
                   f"{ov.get('n_months',0)} เดือน ({_pct(ov.get('both_gold_pct'))}) · {ov.get('overlap_days',0)} วัน</p>"
                   f"<ul>{elist}</ul>"
                   f"<p class='foot'>Thai-gold-only {ov.get('thai_gold_only_months',0)} · US-GLD-only {ov.get('us_gld_only_months',0)} · "
                   f"any gold {ov.get('any_gold_months',0)}</p>")

    rebalance_html = _rebalance_card(source)
    variant_html = _variant_panel((live or res.get("signal") or {}), res, sig)

    audit_notes = """
<p><b>อ่านก่อนใช้จริง / Read before going live</b> — รายละเอียดเต็มใน <code>AUDIT.md</code>:</p>
<ul>
<li>ระบบจริง = P3 + A: ขา US ซื้อ <b>QQQ</b> / ทอง <b>GLDM</b> (สัญญาณคำนวณจาก GLD) / พัก <b>SGOV</b>; QQQM เป็นกอง DCA ส่วนตัว ระบบไม่แตะ.</li>
<li>ตัวเลข backtest <b>ไม่ใช่คำสัญญาผลตอบแทน</b> / not a promise of future returns.</li>
<li>จักรวาลหุ้นไทยมี <b>survivorship / การคัดชื่อแบบมองย้อนหลัง</b> — ค่า CAGR ฝั่งไทยอาจสูงเกินจริง.</li>
<li>P3 ชนะ P2 ใน OOS ส่วนใหญ่เพราะรอบทองปี 2025 รอบเดียว / P3’s OOS edge is mostly the 2025 gold run.</li>
<li>โมเดลปัจจุบันใช้ US close ก่อนวันตัดสินใจ และจำลองซื้อขายวันถัดไปที่ทั้งสองตลาดเปิด; ไม่จำลองเวลารอเงินโอน.</li>
<li>ยังไม่มี paper-trade — แนะนำทดลองอย่างน้อย 3 รอบสิ้นเดือน หรือเริ่มด้วยเงินน้อย (10–25%).</li>
<li>ถ้าแถบด้านบนขึ้นว่า <b>DATA NOT OK</b> ห้ามเทรดตามสัญญาณนี้.</li>
</ul>"""

    doc = f"""<!doctype html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HitRun P3 — Dashboard</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>📈 HitRun { _esc(mode) } — แดชบอร์ด / Dashboard</h1>
<div class="foot">สัญญาณ ณ { _esc(asof) } (ข้อมูลสหรัฐ { _esc(us_asof) }) · สร้างเมื่อ { _esc(generated) } (Asia/Bangkok)
 · ไฟล์นี้เปิดออฟไลน์ได้ / works offline</div>

<div class="card">{''.join(alerts)}</div>

<div class="card" id="holdings-card">
  <h2>🧾 ยอดพอร์ตของฉัน / My holdings</h2>
  <p>กรอกเงินสดและจำนวนหุ้นของ P3 ได้ในแบบฟอร์ม แล้วกด <b>บันทึก</b> — ดับเบิลคลิก <b>HOLDINGS.bat</b> ในโฟลเดอร์โปรแกรม
  แล้วเปิด <a href="http://127.0.0.1:8765/">http://127.0.0.1:8765/</a> (ลิงก์นี้ใช้ได้เมื่อ HOLDINGS.bat กำลังเปิดอยู่)<br>
  Type P3's cash and share counts in the form and press <b>Save</b>: double-click <b>HOLDINGS.bat</b>, then open the link above
  (it works only while HOLDINGS.bat is running).</p>
  <p class="foot">⚠️ หุ้นไทยที่ไม่ติด Top-5 จะถูกสั่งขายทั้งหมด — ใส่เฉพาะของ P3 / Thai stocks outside the top-5 get a full SELL order — enter P3's only.</p>
</div>

<div class="card">
  <h2>สภาวะวันนี้ / Current regime</h2>
  <div><span class="reg" style="background:{tcol}">ฝั่งไทย / Thai 50%: { _esc(tlab) }</span>
       <span class="reg" style="background:{ucol}">ฝั่งสหรัฐ / US 50%: { _esc(ulab) }</span></div>
  {names_html}
  <p>น้ำหนักเป้าหมาย / Target weights: <b>{ _esc(w_html) }</b></p>
</div>

{rebalance_html}

{variant_html}

<div class="card">
  <h2>ราคาเทียบ SMA200 และโมเมนตัม 12 เดือน / Prices vs SMA200 &amp; 12m momentum</h2>
  {inputs_html}
</div>

<div class="card">
  <h2>🛒 ใบสั่งซื้อขาย (dry-run) / Order sheet — คุณกดซื้อขายเองที่โบรกเกอร์</h2>
  <p>ฝั่งไทย NAV { _num(tnav, 0) } บาท</p>
  {thai_ord_html}{tnotes}
  <p>ฝั่งสหรัฐ NAV { _num(unav, 2) } USD (~{ _num((unav or 0)*(ufx or 0), 0) } บาท @ USDTHB { _num(ufx, 3) })</p>
  {us_ord_html}{unotes}
</div>

<div class="kpis">{kpis}</div>

<div class="card"><h2>ผลทดสอบ / Backtest metrics (ทุนเริ่ม 300,000 บาท)</h2>{met_table}</div>

<div class="card">{figs[0] if figs else ''}</div>
<div class="grid">
  <div class="card">{figs[1] if len(figs)>1 else ''}</div>
  <div class="card">{figs[2] if len(figs)>2 else ''}</div>
</div>

<div class="card">
  <h2>ช่วงถือทองซ้อนกัน / Gold-overlap episodes (P3)</h2>
  {ov_html or "<p class='foot'>ไม่มีสถิติ overlap — รัน BACKTEST.bat</p>"}
</div>

<div class="card foot">{audit_notes}
<p>แหล่งข้อมูลและวิธีทำซ้ำตัวเลขทั้งหมดอยู่ใน <code>AUDIT.md</code> และ <code>README.md</code>.</p>
</div>
</div></body></html>"""
    return doc


def build(cfg: dict, out_path: Path, results_dir: Path, cache_dir: Path | None, compute_signal: bool = True) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res = _load_results(Path(results_dir))
    live = None
    if compute_signal:
        cache = Path(cache_dir) if cache_dir else resolve(cfg["live"]["cache_dir"])
        if not any(cache.glob("*.csv")):
            cache = resolve(cfg["backtest"]["snapshot_dir"])
        try:
            live = ls.build(cfg, cache)
        except Exception as e:  # still render charts if the signal path fails
            live = {"signal": (res.get("signal") or {}).get("signal") or {},
                    "data_checks": {"ok": False, "validation_errors": [{"error": str(e)}],
                                    "n_validation_errors": 1, "stale_core_series": ["signal_failed"]},
                    "thai_orders": {}, "us_orders": {},
                    "rebalance_note": f"[signal failed: {e}]"}
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    html_doc = render(cfg, res, live, generated)
    out_path.write_text(html_doc, encoding="utf-8")
    # also keep a copy next to the backtest artefacts when writing the official path
    if out_path.resolve() == Path(OUT_DEFAULT).resolve():
        try:
            shutil.copy(out_path, ROOT / "results" / "dashboard.html")
        except Exception:
            pass
    return out_path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--out", default=str(OUT_DEFAULT))
    ap.add_argument("--results", default=str(ROOT / "results"))
    ap.add_argument("--cache", default=None)
    ap.add_argument("--no-signal", action="store_true", help="use results/*.json only; do not recompute the live signal")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    path = build(cfg, Path(a.out), Path(a.results), Path(a.cache) if a.cache else None,
                 compute_signal=not a.no_signal)
    print(f"wrote {path}  ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
