"""Research variants A / B of HitRun P3 (paper-trade only; official rules stay P3 — see config `variants:`).

  A : P3 + bring the Thai and US sleeves back to 50/50 every N months (default 6, Jun/Dec month-end),
      paying `transfer_cost` (0.4 %) on the moved amount (FX + bank transfer).
  B : A + graded Thai stock exposure: k = number of SET SMAs (100/150/200) the SET is above, stocks = k/3 of
      the Thai sleeve (rest cash); THGOLD (if > its SMA200) only when k == 0.

Run:  python variants.py              -> results/variants/  (Test 1 + Test 2 of the Dec-2026 review)
      python variants.py --quick      -> headline numbers only
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import signals as sg
from backtest import Runner, metrics, run_joint, scale_start, windows
from config import ROOT, load_config
from data import Market, load_market

px = sg.last_on_or_before

CLAIMS = {  # external reviewer ("opus"), Dec-2026
    "A": {"cagr": 0.1795, "max_dd": -0.2049, "calmar": 0.88, "is_dd": -0.155, "oos_dd": -0.205},
    "B": {"cagr": 0.1793, "max_dd": -0.1566, "calmar": 1.14, "is_dd": -0.155, "oos_dd": -0.157},
    "B_thai_cost_2x": {"cagr": 0.1657, "max_dd": -0.1668, "calmar": 0.99},
}


# ───────────────────────────── decisions ─────────────────────────────


def _sma_cache(mkt: Market) -> dict:
    if not hasattr(mkt, "_sma_cache"):
        object.__setattr__(mkt, "_sma_cache", {})
    return mkt._sma_cache


def set_sma(mkt: Market, n: int) -> pd.Series:
    c = _sma_cache(mkt)
    if n not in c:
        c[n] = sg.sma(mkt.set_px, n).dropna()
    return c[n]


def ranks_for(r: Runner) -> dict:
    if not hasattr(r, "_ranks"):
        s = r.cfg["signals"]
        r._ranks = {d: sg.rank_momentum(r.mkt.thai_adj, d, s["top_n"], s["mom_days"], s["min_mom"], r._stale) for d in r.ends}
    return r._ranks


def graded_exposure(mkt: Market, dt, smas=(100, 150, 200)) -> tuple[int, dict]:
    above = {}
    for n in smas:
        above[n] = bool(sg.is_above_sma(mkt.set_px, set_sma(mkt, n), dt))
    return sum(above.values()), above


def thai_decisions_variant(r: Runner, graded: bool, smas=(100, 150, 200)) -> dict:
    """graded=False: P3 Thai rule with SET > SMA(smas[-1]) (smas=(200,) = official).  graded=True: variant B."""
    mkt, ranks, out = r.mkt, ranks_for(r), {}
    for d in r.ends:
        if graded:
            k, _ = graded_exposure(mkt, d, smas)
            if k > 0:
                out[d] = {"regime": "STOCKS", "names": ranks[d], "exposure": k / len(smas), "k": k}
            else:
                reg = "GOLD" if sg.is_above_sma(mkt.gold, mkt.gold_sma, d) else "CASH"
                out[d] = {"regime": reg, "names": [], "exposure": 0.0, "k": 0}
        else:
            n = smas[-1]
            if sg.is_above_sma(mkt.set_px, set_sma(mkt, n), d):
                out[d] = {"regime": "STOCKS", "names": ranks[d], "exposure": 1.0, "k": 1}
            else:
                reg = "GOLD" if sg.is_above_sma(mkt.gold, mkt.gold_sma, d) else "CASH"
                out[d] = {"regime": reg, "names": [], "exposure": 0.0, "k": 0}
    return out


def run_variant(r: Runner, variant: str, rebalance_months: int | None = None, smas=None, cost_mult=1.0,
                thai_cost_mult=None, transfer_cost=None, phase=0, thai_dec=None, us_tg=None, trades=None, mode="P3"):
    vc = r.cfg.get("variants") or {}
    rb = vc.get("rebalance_months", 6) if rebalance_months is None else rebalance_months
    tc = vc.get("transfer_cost", 0.004) if transfer_cost is None else transfer_cost
    if variant == "P3":
        rb, graded, smas = 0, False, (smas or (r.cfg["signals"]["sma_days"],))
    elif variant == "A":
        graded, smas = False, (smas or (r.cfg["signals"]["sma_days"],))
    elif variant == "B":
        graded, smas = True, tuple(smas or vc.get("graded_smas", (100, 150, 200)))
    else:
        raise ValueError(variant)
    if thai_dec is None:
        thai_dec = thai_decisions_variant(r, graded, smas)
    fx = r.fixes
    return run_joint(r.mkt, r.cfg, r.days, r.ends, thai_dec, us_tg or r._dec_us[mode], rebalance_months=rb,
                     transfer_cost=tc, cost_mult=cost_mult, thai_cost_mult=thai_cost_mult, trades=trades,
                     gold_mark_bid=fx["gold_mark_bid"], park_notrade=fx["us_park_notrade"], rebalance_phase=phase)


# ───────────────────────────── analysis helpers ─────────────────────────────


def summarize(eq: pd.Series, cfg: dict, label: str) -> dict:
    w = windows(eq, cfg, label)
    f, i, o = w["full"], w["is"], w["oos"]
    return {"label": label, "cagr": f["cagr"], "max_dd": f["max_dd"], "calmar": f["calmar"], "sharpe": f["sharpe"],
            "end_value": f["end_value"], "is_cagr": i.get("cagr"), "is_dd": i.get("max_dd"), "is_calmar": i.get("calmar"),
            "oos_cagr": o["cagr"], "oos_dd": o["max_dd"], "oos_calmar": o["calmar"], "worst_year": f["worst_year"]["year"],
            "worst_year_ret": f["worst_year"]["return"]}


def dd_episodes(eq: pd.Series, n: int = 5) -> list[dict]:
    eq = eq.dropna()
    peak = eq.cummax()
    dd = eq / peak - 1
    eps, in_dd, start = [], False, None
    for t, v in dd.items():
        if v < 0 and not in_dd:
            in_dd, start = True, t
        elif v >= 0 and in_dd:
            seg = dd[start:t]
            eps.append({"peak": str(eq[:start].index[-2].date()) if len(eq[:start]) > 1 else str(start.date()),
                        "trough": str(seg.idxmin().date()), "recovered": str(t.date()), "depth": float(seg.min())})
            in_dd = False
    if in_dd:
        seg = dd[start:]
        eps.append({"peak": str(eq[:start].index[-2].date()) if len(eq[:start]) > 1 else str(start.date()),
                    "trough": str(seg.idxmin().date()), "recovered": None, "depth": float(seg.min())})
    return sorted(eps, key=lambda e: e["depth"])[:n]


def window_dd(eq: pd.Series, a, b) -> dict:
    """Return and max drawdown inside [a, b], plus drawdown at b measured from the running peak (all history)."""
    eq = eq.dropna()
    seg = eq[(eq.index >= pd.Timestamp(a)) & (eq.index <= pd.Timestamp(b))]
    prev = eq[eq.index < pd.Timestamp(a)]
    base = float(prev.iloc[-1]) if len(prev) else float(seg.iloc[0])
    inside = (seg / seg.cummax().clip(lower=base) - 1).min() if len(seg) else np.nan
    peak_all = eq[eq.index <= pd.Timestamp(b)].cummax()
    return {"return": float(seg.iloc[-1] / base - 1), "max_dd_inside": float(inside),
            "dd_from_alltime_peak_at_end": float(eq[eq.index <= pd.Timestamp(b)].iloc[-1] / peak_all.iloc[-1] - 1),
            "worst_dd_from_peak_in_window": float((seg / peak_all.reindex(seg.index) - 1).min())}


def yearly(eq: pd.Series) -> dict:
    m = metrics(eq, "y")
    return {y["year"]: y["return"] for y in m["yearly"]}


def realized_pnl_by_symbol(trades: list) -> pd.Series:
    df = pd.DataFrame([t for t in trades if t["sleeve"] == "THAI" and t["symbol"] != "THGOLD"])
    if not len(df):
        return pd.Series(dtype=float)
    df["cf"] = np.where(df.side == "SELL", df.gross_thb - df.fee_thb, -(df.gross_thb + df.fee_thb))
    return df.groupby("symbol")["cf"].sum().sort_values(ascending=False)


def random_timing(r: Runner, variant: str, n_runs=200, seed=17) -> pd.DataFrame:
    """Permute the month-by-month Thai state (regime/exposure, names of that month kept) and US targets."""
    rng = np.random.default_rng(seed)
    base = thai_decisions_variant(r, variant == "B", tuple((r.cfg.get("variants") or {}).get("graded_smas", (100, 150, 200)))
                                  if variant == "B" else (r.cfg["signals"]["sma_days"],))
    ranks = ranks_for(r)
    states = [(base[d]["regime"], base[d]["exposure"], base[d]["k"]) for d in r.ends]
    us = [r._dec_us["P3"][d] for d in r.ends]
    rows = []
    for _ in range(n_runs):
        ts = [states[i] for i in rng.permutation(len(states))]
        ut = [us[i] for i in rng.permutation(len(us))]
        dt = {d: {"regime": ts[i][0], "exposure": ts[i][1], "k": ts[i][2], "names": ranks[d] if ts[i][0] == "STOCKS" else []}
              for i, d in enumerate(r.ends)}
        du = {d: ut[i] for i, d in enumerate(r.ends)}
        eq = run_variant(r, variant, thai_dec=dt, us_tg=du)["equity"]
        m = metrics(scale_start(eq, r.cfg["capital_thb"], r.start), "null")
        rows.append({"cagr": m["cagr"], "max_dd": m["max_dd"], "calmar": m["calmar"]})
    return pd.DataFrame(rows)


# ───────────────────────────── live (paper-trade) signal ─────────────────────────────


def live_variant_signal(cfg: dict, mkt: Market, asof, us_target: str) -> dict:
    """Current variant-B Thai state (paper-trade only) for the dashboard / live_signal."""
    vc = cfg.get("variants") or {}
    smas = tuple(vc.get("graded_smas", (100, 150, 200)))
    asof = pd.Timestamp(asof)
    k, above = graded_exposure(mkt, asof, smas)
    gold_on = bool(sg.is_above_sma(mkt.gold, mkt.gold_sma, asof))
    s = cfg["signals"]
    names = sg.rank_momentum(mkt.thai_adj, asof, s["top_n"], s["mom_days"], s["min_mom"], cfg["live"]["max_stale_days"]) if k else []
    reg = "STOCKS" if k else ("GOLD" if gold_on else "CASH")
    nxt = None
    if vc.get("rebalance_months", 6):
        n = vc.get("rebalance_months", 6)
        m = asof.month
        nm = m if m % n == 0 else m + (n - m % n)
        y = asof.year + (1 if nm > 12 else 0)
        nxt = f"{y}-{((nm - 1) % 12) + 1:02d} month-end"
    return {"variant": vc.get("name", "B"), "paper_trade_only": True, "asof": str(asof.date()),
            "set_close": px(mkt.set_px, asof),
            "set_smas": {str(n): px(set_sma(mkt, n), asof) for n in smas}, "above": {str(n): v for n, v in above.items()},
            "k": k, "thai_stock_exposure": k / len(smas), "thai_regime": reg, "thai_names": names,
            "thgold_above_sma200": gold_on, "us_target": us_target,
            "next_sleeve_rebalance": nxt, "transfer_cost": vc.get("transfer_cost", 0.004)}


# ───────────────────────────── Test 1 + Test 2 driver ─────────────────────────────


def _row(s: dict, **kw) -> dict:
    out = dict(kw)
    for k in ("cagr", "max_dd", "calmar", "sharpe", "end_value", "is_cagr", "is_dd", "is_calmar", "oos_cagr", "oos_dd",
              "oos_calmar", "worst_year", "worst_year_ret"):
        out[k] = s.get(k)
    return out


def main(argv=None):
    from backtest import LEGACY_FIXES

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "results" / "variants"))
    ap.add_argument("--null-runs", type=int, default=200)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    mkt = load_market(cfg)
    r = Runner(cfg, mkt=mkt)
    cfg_leg = copy.deepcopy(cfg)
    cfg_leg["fixes"] = dict(LEGACY_FIXES)
    r_leg = Runner(cfg_leg, mkt=mkt)
    cap = cfg["capital_thb"]
    rows, eqs, payload = [], {}, {"claims": CLAIMS}

    def go(label, variant, group, rr=None, **kw):
        rr = rr or r
        res = run_variant(rr, variant, **kw)
        s = summarize(res["equity"], rr.cfg, label)
        rows.append(_row(s, group=group, label=label, variant=variant, n_transfers=len(res["transfers"]),
                         transfer_fees_thb=sum(t["fee_thb"] for t in res["transfers"])))
        return res, s

    # ── Test 1: headline replication ──
    head = {}
    for v in ("P3", "A", "B"):
        tr: list = []
        res, s = go(v, v, "headline", trades=tr)
        head[v] = {"summary": s, "transfers": res["transfers"]}
        eqs[v] = scale_start(res["equity"], cap, r.start)
        pd.DataFrame(tr).to_csv(out / f"trades_{v}.csv", index=False)
        pd.DataFrame(res["thai_stats"]).to_csv(out / f"monthly_{v}.csv", index=False)
        if v == "B":
            trades_B = tr
        if v == "P3":
            trades_P3 = tr
    for v in ("P3", "A", "B"):
        go(f"{v} (legacy engine, no bug-fixes)", v, "headline_legacy", rr=r_leg)
    _, s2 = go("B Thai cost 2x", "B", "headline", thai_cost_mult=2.0)
    go("B all costs 2x (Thai+US+transfer)", "B", "headline", cost_mult=2.0)
    go("B Thai cost 2x, legacy engine", "B", "headline_legacy", rr=r_leg, thai_cost_mult=2.0)
    payload["test1"] = {k: v["summary"] for k, v in head.items()}
    payload["test1"]["B_thai_cost_2x"] = s2
    payload["transfers"] = {v: head[v]["transfers"] for v in ("A", "B")}
    if a.quick:
        pd.DataFrame(rows).to_csv(out / "variants_metrics.csv", index=False)
        print(pd.DataFrame(rows)[["label", "cagr", "max_dd", "calmar"]])
        return 0

    # ── Test 2a: SMA sets ──
    sma_sets = [(100, 150, 200), (90, 140, 190), (110, 160, 210), (80, 130, 180), (120, 170, 220), (50, 100, 200)]
    for ss in sma_sets:
        go(f"B SMA {'/'.join(map(str, ss))}", "B", "sma_B", smas=ss)
    for n in (150, 180, 190, 200, 210, 220, 250):
        go(f"A SMA {n}", "A", "sma_A", smas=(n,))
        go(f"P3 SMA {n}", "P3", "sma_P3", smas=(n,))
    # ── 2b: rebalance interval and phase ──
    for v in ("A", "B"):
        for n in (0, 3, 6, 12):
            go(f"{v} rebalance {n}m" if n else f"{v} no rebalance", v, f"interval_{v}", rebalance_months=n)
        for ph in range(6):
            go(f"{v} 6m phase {ph} (months {ph or 6}/{ph + 6 if ph else 12})", v, f"phase_{v}", phase=ph)
    # ── 2c: costs ──
    for v in ("P3", "A", "B"):
        for cm in (1.0, 2.0, 3.0):
            go(f"{v} all costs {cm:g}x", v, "costs", cost_mult=cm)
        for cm in (2.0, 3.0):
            go(f"{v} Thai costs {cm:g}x", v, "costs_thai", thai_cost_mult=cm)
    for v in ("A", "B"):
        for tc in (0.0, 0.004, 0.008, 0.012):
            go(f"{v} transfer cost {tc:.1%}", v, "transfer_cost", transfer_cost=tc)
    # ── 2d: survivorship ──
    m_drop = load_market(cfg, thai_drop={"DELTA.BK", "HANA.BK", "KCE.BK"})
    r_drop = Runner(cfg, mkt=m_drop)
    pnl = realized_pnl_by_symbol(trades_B)
    top10 = list(pnl.index[:10])
    m_h = load_market(cfg, thai_drop=set(top10))
    r_h = Runner(cfg, mkt=m_h)
    for v in ("P3", "A", "B"):
        go(f"{v} drop DELTA/HANA/KCE", v, "survivorship", rr=r_drop)
        go(f"{v} drop top-10 P&L names", v, "survivorship", rr=r_h)
    payload["harsh_cut_names"] = top10
    payload["thai_pnl_by_symbol_B"] = {k: float(v) for k, v in pnl.items()}
    # ── 2e: random timing ──
    rt = {}
    for v in ("P3", "A", "B"):
        df = random_timing(r, v, a.null_runs)
        df.to_csv(out / f"random_timing_{v}.csv", index=False)
        act = head[v]["summary"]
        rt[v] = {"n": len(df), "null_cagr_mean": float(df.cagr.mean()), "null_cagr_p95": float(df.cagr.quantile(.95)),
                 "null_calmar_mean": float(df.calmar.mean()), "null_calmar_p95": float(df.calmar.quantile(.95)),
                 "null_dd_median": float(df.max_dd.median()), "actual_cagr": act["cagr"], "actual_calmar": act["calmar"],
                 "p_cagr": float((df.cagr >= act["cagr"]).mean()), "p_calmar": float((df.calmar >= act["calmar"]).mean())}
        print("random timing", v, rt[v], flush=True)
    payload["random_timing"] = rt
    # ── 2f: yearly, DD episodes, Oct-Nov 2026 ──
    yr = pd.DataFrame({v: yearly(eqs[v]) for v in ("P3", "A", "B")})
    yr["B_minus_P3"] = yr["B"] - yr["P3"]
    yr.rename_axis("year").to_csv(out / "yearly_returns_variants.csv", float_format="%.6f")
    payload["yearly"] = {v: {int(k): float(x) for k, x in yr[v].items()} for v in ("P3", "A", "B")}
    payload["dd_episodes"] = {v: dd_episodes(eqs[v], 5) for v in ("P3", "A", "B")}
    payload["oct_nov_2026"] = {v: window_dd(eqs[v], "2026-10-01", "2026-11-30") for v in ("P3", "A", "B")}
    bm = pd.DataFrame(head["B"]["summary"] and run_variant(r, "B")["thai_stats"])
    payload["B_exposure_2026"] = bm[bm["date"] >= "2026-06-01"][["date", "regime", "exposure", "names"]].to_dict("records")
    # ── plateau verdict ──
    df = pd.DataFrame(rows)
    verdict = {}
    for v, grp in (("B", "sma_B"), ("A", "sma_A")):
        g = df[df.group == grp]
        base = head[v]["summary"]
        verdict[v] = {"base_calmar": base["calmar"], "grid_calmar_min": float(g.calmar.min()),
                      "grid_calmar_median": float(g.calmar.median()), "grid_calmar_max": float(g.calmar.max()),
                      "grid_cagr_min": float(g.cagr.min()), "grid_cagr_max": float(g.cagr.max()),
                      "grid_dd_worst": float(g.max_dd.min()), "grid_dd_best": float(g.max_dd.max()),
                      "base_rank_calmar": int((g.calmar > base["calmar"] + 1e-9).sum()) + 1, "n_grid": int(len(g))}
        ratio = verdict[v]["grid_calmar_median"] / base["calmar"]
        verdict[v]["median_over_base"] = ratio
        verdict[v]["verdict"] = ("PLATEAU (neighbours ~ as good as the chosen setting)" if ratio >= 0.9 and
                                 verdict[v]["grid_calmar_min"] >= 0.75 * base["calmar"] else
                                 "SPIKE (chosen setting is an outlier)" if ratio < 0.8 else "MIXED")
    payload["plateau"] = verdict
    df.to_csv(out / "variants_metrics.csv", index=False)
    eqdf = pd.DataFrame(eqs)
    eqdf.index.name = "date"
    eqdf.to_csv(out / "equity_P3_A_B.csv", float_format="%.2f")
    (out / "variants_results.json").write_text(json.dumps(payload, indent=1, default=float, ensure_ascii=False), encoding="utf-8")
    make_charts(eqs, df, rt, out)
    print("wrote", out)
    return 0


def make_charts(eqs: dict, df: pd.DataFrame, rt: dict, out: Path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    col = {"P3": "#1f4eb4", "A": "#d95f02", "B": "#1a9850"}
    fig, ax = plt.subplots(2, 1, figsize=(12, 8.5), gridspec_kw={"height_ratios": [3, 1.4]}, sharex=True)
    for k, s in eqs.items():
        ax[0].plot(s.index, s.values, label=k, color=col[k], lw=1.8)
        ax[1].plot(s.index, (s / s.cummax() - 1) * 100, color=col[k], lw=1)
    ax[0].set_yscale("log")
    ax[0].set_title("P3 vs variant A (6m 50/50 rebalance) vs variant B (A + graded SET SMA100/150/200) — 300k THB")
    ax[0].legend()
    ax[0].grid(alpha=.3)
    ax[1].set_ylabel("DD %")
    ax[1].grid(alpha=.3)
    fig.tight_layout()
    fig.savefig(out / "equity_dd_P3_A_B.png", dpi=120)
    plt.close(fig)

    groups = [("sma_B", "B: SMA sets"), ("sma_A", "A: single SMA"), ("interval_B", "B: rebalance interval"),
              ("phase_B", "B: 6m rebalance phase"), ("costs", "costs"), ("survivorship", "survivorship")]
    fig, axs = plt.subplots(len(groups), 1, figsize=(12, 3.0 * len(groups)))
    for ax_, (g, t) in zip(axs, groups):
        d = df[df.group == g]
        ax_.barh(d.label, d.calmar, color="#5b8def")
        for i, (c, dd, cg) in enumerate(zip(d.calmar, d.max_dd, d.cagr)):
            ax_.text(c, i, f"  Calmar {c:.2f} | CAGR {cg:.1%} | DD {dd:.1%}", va="center", fontsize=8)
        ax_.set_title(t, fontsize=10)
        ax_.set_xlim(0, max(1.6, float(d.calmar.max()) * 1.6))
        ax_.tick_params(axis="y", labelsize=8)
    fig.tight_layout()
    fig.savefig(out / "robustness_calmar.png", dpi=110)
    plt.close(fig)

    fig, axs = plt.subplots(1, 3, figsize=(14, 3.6))
    for ax_, v in zip(axs, ("P3", "A", "B")):
        d = pd.read_csv(out / f"random_timing_{v}.csv")
        ax_.hist(d.calmar, bins=30, color="#bbbbbb")
        ax_.axvline(rt[v]["actual_calmar"], color=col[v], lw=2)
        ax_.set_title(f"{v}: random timing Calmar (p={rt[v]['p_calmar']:.3f})", fontsize=10)
    fig.tight_layout()
    fig.savefig(out / "random_timing_calmar.png", dpi=110)
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
