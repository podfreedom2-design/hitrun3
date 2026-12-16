"""Parity of the standalone backtest with the SS-21 / p3-gold-overlap reference numbers."""
import hashlib
import json
from pathlib import Path

import pytest

from backtest import windows
from config import resolve

# Reference: /workspace/portfolio-300k-design/results/ss21_summary.json  and  /workspace/p3-gold-overlap/README.md
REF = {
    "P3": {"full": dict(cagr=0.17319, max_dd=-0.20849, calmar=0.831, end_value=3243743.72),
           "oos": dict(cagr=0.20396, max_dd=-0.20849, calmar=0.978, end_value=897323.10),
           "is": dict(cagr=0.1524, max_dd=-0.1839, calmar=0.829)},
    "P2": {"full": dict(cagr=0.17602, max_dd=-0.20738, calmar=0.849, end_value=3362546.21),
           "oos": dict(cagr=0.18050, max_dd=-0.20738, calmar=0.870),
           "is": dict(cagr=0.1725, max_dd=-0.1764, calmar=0.978)},
}


def test_snapshot_hashes_unchanged(cfg):
    snap = resolve(cfg["backtest"]["snapshot_dir"])
    man = json.loads((snap / "MANIFEST.json").read_text())
    bad = [m["file"] for m in man.values() if hashlib.sha256((snap / m["file"]).read_bytes()).hexdigest() != m["sha256"]]
    assert not bad, f"frozen snapshot modified: {bad}"


@pytest.mark.parametrize("mode", ["P3", "P2"])
def test_reference_numbers(cfg, legacy_runner, mode):
    """Legacy engine (fixes off) must still reproduce SS-21 exactly."""
    p = legacy_runner.portfolio(mode)
    w = windows(p["equity"], cfg, mode)
    for win, ref in REF[mode].items():
        got = w[win]
        assert got["cagr"] == pytest.approx(ref["cagr"], abs=2e-4), (mode, win, "cagr")
        assert got["max_dd"] == pytest.approx(ref["max_dd"], abs=2e-4), (mode, win, "max_dd")
        assert got["calmar"] == pytest.approx(ref["calmar"], abs=2e-3), (mode, win, "calmar")
        if "end_value" in ref:
            assert got["end_value"] == pytest.approx(ref["end_value"], abs=2.0), (mode, win, "end_value")
    assert w["full"]["start"] == "2012-01-04" and w["full"]["end"] == "2026-11-30"


# Official numbers after the Dec-2026 bug-fixes (3a SGOV no-churn, 3b gold marked at bid, 3d stale filter).
# Only 3a changes P3 (+0.010 pp CAGR); 3b/3d change nothing on the frozen snapshot (see AUDIT.md §bug-fixes).
REF_FIXED = {
    "P3": {"full": dict(cagr=0.17329, max_dd=-0.20826, calmar=0.8321, end_value=3247828.10),
           "oos": dict(cagr=0.20421, max_dd=-0.20826, calmar=0.9806),
           "is": dict(cagr=0.15245, max_dd=-0.18390, calmar=0.829)},
}


def test_reference_numbers_with_fixes(cfg, runner):
    assert runner.fixes == {"us_park_notrade": True, "gold_mark_bid": True, "backtest_max_stale_days": True}
    w = windows(runner.portfolio("P3")["equity"], cfg, "P3")
    for win, ref in REF_FIXED["P3"].items():
        assert w[win]["cagr"] == pytest.approx(ref["cagr"], abs=2e-4), win
        assert w[win]["max_dd"] == pytest.approx(ref["max_dd"], abs=2e-4), win
        assert w[win]["calmar"] == pytest.approx(ref["calmar"], abs=2e-3), win
        if "end_value" in ref:
            assert w[win]["end_value"] == pytest.approx(ref["end_value"], abs=2.0)


def test_p3_year_2022_worst(cfg, runner, legacy_runner):
    w = windows(legacy_runner.portfolio("P3")["equity"], cfg, "P3")["full"]
    assert w["worst_year"]["year"] == 2022
    assert w["worst_year"]["return"] == pytest.approx(-0.111, abs=2e-3)
    w2 = windows(runner.portfolio("P3")["equity"], cfg, "P3")["full"]      # with fix 3a (no SGOV churn in 2022)
    assert w2["worst_year"]["year"] == 2022
    assert w2["worst_year"]["return"] == pytest.approx(-0.1087, abs=5e-4)


def test_month_count_and_us_split(runner):
    assert len(runner.ends) == 179
    us = list(runner._dec_us["P3"].values())
    assert (us.count("RISK"), us.count("GLD"), sum(1 for x in us if x in ("SGOV", "TBILL"))) == (119, 41, 19)


def test_gold_overlap_matches_reference(runner):
    from backtest import gold_overlap

    o = gold_overlap(runner, "P3")
    assert o["both_gold_months"] == 18 and o["n_months"] == 179
    assert len(o["episodes"]) == 6
    assert o["thai_gold_only_months"] == 42 and o["us_gld_only_months"] == 23 and o["any_gold_months"] == 83


def test_p2_is_mode_switch_of_us_sleeve_only(cfg, runner):
    a, b = runner.portfolio("P3"), runner.portfolio("P2")
    assert a["thai_eq"].equals(b["thai_eq"])          # Thai sleeve identical in both modes
    assert not a["us_eq"].equals(b["us_eq"])
