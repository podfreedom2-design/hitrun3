"""Effect of each Dec-2026 bug-fix switch on P3 / P2 (frozen snapshot).  Writes results/bugfix_impact.json/.csv."""
from __future__ import annotations

import copy
import json
import sys

import pandas as pd

from backtest import LEGACY_FIXES, Runner, windows
from config import ROOT, load_config
from data import load_market


def main() -> int:
    cfg = load_config()
    mkt = load_market(cfg)
    cases = [("legacy (SS-21)", {}), ("3a us_park_notrade", {"us_park_notrade": True}),
             ("3b gold_mark_bid", {"gold_mark_bid": True}), ("3d backtest_max_stale_days", {"backtest_max_stale_days": True}),
             ("all fixes (new default)", {k: True for k in LEGACY_FIXES})]
    rows, out = [], {}
    for name, fx in cases:
        c = copy.deepcopy(cfg)
        c["fixes"] = {**LEGACY_FIXES, **fx}
        r = Runner(c, mkt=mkt)
        for mode in ("P3", "P2"):
            tr: list = []
            w = windows(r.portfolio(mode, trades=tr)["equity"], c, mode)
            row = {"case": name, "mode": mode}
            for win in ("full", "is", "oos"):
                row[f"{win}_cagr"] = w[win]["cagr"]
                row[f"{win}_max_dd"] = w[win]["max_dd"]
                row[f"{win}_calmar"] = w[win]["calmar"]
            row["end_value"] = w["full"]["end_value"]
            row["worst_year_ret"] = w["full"]["worst_year"]["return"]
            row["us_fees_thb"] = sum(t["fee_thb"] for t in tr if t["sleeve"] == "US")
            row["n_trades"] = len(tr)
            rows.append(row)
    df = pd.DataFrame(rows)
    base = df[df.case == "legacy (SS-21)"].set_index("mode")
    df["delta_full_cagr_pp"] = [(r.full_cagr - base.loc[r["mode"], "full_cagr"]) * 100 for _, r in df.iterrows()]
    df["delta_full_dd_pp"] = [(r.full_max_dd - base.loc[r["mode"], "full_max_dd"]) * 100 for _, r in df.iterrows()]
    df["delta_end_value"] = [r.end_value - base.loc[r["mode"], "end_value"] for _, r in df.iterrows()]
    (ROOT / "results").mkdir(exist_ok=True)
    df.to_csv(ROOT / "results" / "bugfix_impact.csv", index=False)
    (ROOT / "results" / "bugfix_impact.json").write_text(json.dumps(df.to_dict("records"), indent=1), encoding="utf-8")
    pd.set_option("display.width", 200)
    print(df[["case", "mode", "full_cagr", "full_max_dd", "full_calmar", "oos_cagr", "end_value", "us_fees_thb",
              "delta_full_cagr_pp", "delta_end_value"]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
