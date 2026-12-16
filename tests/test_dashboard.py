"""Dashboard generation — offline, uses the frozen snapshot + checked-in results."""
from pathlib import Path

import pytest

from config import ROOT, load_config, resolve
import dashboard as dash


@pytest.fixture(scope="module")
def html_path(tmp_path_factory, cfg):
    out = tmp_path_factory.mktemp("dash") / "dashboard.html"
    results = ROOT / "results"
    cache = resolve(cfg["backtest"]["snapshot_dir"])  # frozen, no network
    p = dash.build(cfg, out, results, cache, compute_signal=True)
    assert p.exists() and p.stat().st_size > 10_000
    return p


@pytest.fixture(scope="module")
def doc(html_path):
    return html_path.read_text(encoding="utf-8")


def test_is_self_contained_utf8_html(doc, html_path):
    assert doc.startswith("<!doctype html>") or doc.lower().startswith("<!doctype html>")
    assert 'charset="utf-8"' in doc
    # plotly.js is inlined so the file works with no internet
    assert "plotly" in doc.lower()
    assert html_path.stat().st_size > 50_000


def test_has_bilingual_sections_and_v3_style(doc):
    must = ("HitRun", "แดชบอร์ด", "Dashboard", "ฝั่งไทย", "ฝั่งสหรัฐ",
            "SMA200", "12m", "ใบสั่งซื้อขาย", "Order sheet", "Drawdown",
            "Gold-overlap", "ถือทอง", "AUDIT.md",
            "DRY-RUN", "ไม่ส่งคำสั่งซื้อขายจริง")
    for s in must:
        assert s in doc, s
    # Plotly stores Thai chart titles as \uXXXX escapes; English title is literal
    assert ("ผลตอบแทนรายปี" in doc) or ("Calendar-year" in doc)
    # V3 visual language
    assert "Tahoma" in doc and "Sarabun" in doc
    assert "background:#f1f5f9" in doc


def test_shows_november_2026_cash_sgov_signal(doc):
    # snapshot / official month-end is CASH + SGOV
    assert "CASH" in doc and "SGOV" in doc
    assert "SMA200" in doc


def test_metrics_and_equity_present(doc):
    assert "17.93%" in doc or "17.9%" in doc          # P3 + A (official default)
    assert "17.33%" in doc or "17.3%" in doc          # P3 without A (comparison row)
    assert "P3 without A" in doc
    assert "Calmar" in doc
    assert "P3" in doc and "P2" in doc
    # log equity + yearly + drawdown figures
    assert "Equity" in doc or "มูลค่าพอร์ต" in doc


def test_dashboard_without_results_still_renders(tmp_path, cfg):
    empty = tmp_path / "no-results"
    empty.mkdir()
    out = tmp_path / "d.html"
    cache = resolve(cfg["backtest"]["snapshot_dir"])
    p = dash.build(cfg, out, empty, cache, compute_signal=True)
    t = p.read_text(encoding="utf-8")
    assert "HitRun" in t and "แดชบอร์ด" in t
    assert "ยังไม่มีผล backtest" in t or "No backtest" in t


def test_render_does_not_raise_on_empty_payloads(cfg):
    html = dash.render(cfg, {"metrics": None, "equity": None, "yearly": None, "overlap": None}, None,
                       "2026-12-02 10:00")
    assert "HitRun" in html and "charset" in html


def test_dashboard_does_not_republish_expired_order_sheet(cfg):
    stored = {"signal": {"mode": "P3"}, "data_checks": {"ok": True}, "orders_ready": True,
              "orders_valid_until_bangkok": "2026-01-05T17:00:00",
              "thai_orders": {"orders": [{"action": "BUY", "symbol": "EXPIRED_ORDER_TEST"}]}}
    html = dash.render(cfg, {"signal": stored}, None, "2026-12-10 18:00")
    assert "ORDERS BLOCKED" in html and "EXPIRED_ORDER_TEST" not in html


def test_variant_b_paper_panel(doc):
    """Variant B is shown next to P3, clearly marked paper-trade only, and never in the order sheet."""
    assert "Variant B" in doc and "PAPER-TRADE ONLY" in doc
    assert "SMA100" in doc and "SMA150" in doc
    assert doc.index("Variant B") < doc.index("Order sheet")


def test_snapshot_month_end_is_official(doc):
    # 30-Nov-2026 is the last SET trading day of November -> OFFICIAL (SET holiday calendar)
    assert "OFFICIAL MONTH-END SIGNAL" in doc


def test_rebalance_card_and_traded_symbols(doc):
    assert "Sleeve rebalance" in doc and "variant A" in doc
    assert "30 Dec 2026" in doc or "2026-12-30" in doc          # next official rebalance date
    assert "GLDM" in doc and "QQQ" in doc
    assert "QQQM เป็นกอง DCA ส่วนตัว" in doc                      # system never touches QQQM
    assert "<b>QQQM</b>" not in doc
