# AUDIT.md — HitRun P3 (standalone) · for an external AI / human reviewer

Prepared 2 Dec 2026 (Asia/Bangkok) by the builder agent for POD. **Goal of this document:** let you decide whether the system is ready for live trading, by giving the exact rules, data, assumptions, my own honest PASS / FAIL / UNKNOWN self-assessment, and how to reproduce every number. **I have tried to list weaknesses, not to sell the system.** Verdict at the end of §9.

Nothing here modifies V2, live V3, the `hitrun3` repo or `/workspace/v3`. No broker code exists; no git push was made.

**10 Dec 2026 follow-up:** This document preserves the original same-close research and its numbers. The current dry-run requires a verified current signal and account inputs, uses the preceding US session for the decision, and blocks unpriced holdings/targets. The default backtest now executes on the next common Thai/US session. See `README.md` for the live procedure; the original tables are not results for the changed timing, and the simulator still does not model cash settlement or transfer transit.

---
## 1. Exact rules (all pre-specified; no parameter was tuned on this backtest)

Capital 300,000 THB, split into two sleeves (150k Thai broker + 150k Webull). *(Superseded by §13: sleeves are rebalanced back to 50/50 every June/December — variant A is now the default; QQQ/GLDM are the traded symbols.)* No other wires. Decision once per month at the **last SET trading day's close** (`signals.true_month_ends` on the SET calendar).

**Thai sleeve (HitRun V3 logic)** — `signals.thai_regime`, `signals.rank_momentum`
1. `SET close > SMA200(SET)` (strict; SMA over the last 200 *observations*) → regime STOCKS.
2. else `THGOLD > SMA200(THGOLD)` → regime GOLD.
3. else CASH (0% interest assumed).
STOCKS: universe = the same 64 names as V3 (`data/universe_thai.txt`, verified identical to V3 `universe.txt`). Rank by 252-observation momentum `adj[t]/adj[t-252]-1` on **dividend-adjusted** close; keep only momentum > 0; take top 5 (ties → universe-file order). Slot = cash/5; buy `floor(slot / (100 × raw close))` lots of 100 shares **sized on raw close**; a name whose single lot exceeds the slot is skipped and its slot stays cash (no replacement). While in STOCKS the engine **sells everything and rebuys every month** (costs paid both ways). GOLD: buy gold bar (THGOLD) with all cash, fee 5 THB, **sell at price − 200 THB/baht-weight**.

**US sleeve** — `signals.us_target`
* **P3:** candidates = {QQQ(M), GLD}; each needs `price > SMA200` **and** 12m (252-obs) momentum > 0 (adjclose); choose higher momentum (exact tie → QQQ(M)); no candidate → SGOV.
* **P2:** QQQ(M) if `> SMA200` else SGOV.
* 1-share lots on raw close, leftover cash goes to SGOV. Before SGOV existed (< 2020-06-01) the park asset is a synthetic T-bill TR from ^IRX (actual/360).
* Backtest proxy = **QQQ**; live = **QQQM** (config `us.risk_symbol_*`). Signals agree in all 61 comparable months (2021-11 → 2026-11) — `results/qqq_vs_qqqm_signal_agreement.json`.

**Costs (config.yaml):** Thai 0.168%/side; US 0.05%/side (assumes Webull $0 commission + spread; the task's 0.10%/side is the 2× stress); gold fee 5 THB + 200 THB spread on sell. Cash 0%.
**Valuation:** US assets converted to THB at cleaned Yahoo `THB=X` (36 reverting ±2.5% spikes dropped, then ffill).
**Calendar/window:** 2012-01-04 → 2026-11-30, 179 monthly decisions (first = 2012-01-31; Jan-2012 is cash). IS = to 2020-12-31 (same start capital), OOS = from 2021-01-04 re-based to 300k.

## 2. Code map (what to read)
`signals.py` (pure rules, ~200 lines) → `backtest.py` (`run_thai_sleeve`, `run_us_sleeve`, `metrics`, nulls) → `data.py` (loaders/validation/refresh) → `live_signal.py` (current target + dry-run orders). The engine is a deliberate line-by-line port of the SS-21 reference (`/workspace/portfolio-300k-design/run_ss21.py`); decisions are now computed separately from execution so that delay/null tests are possible.

## 3. Parity with the SS-21 reference — **PASS (exact, legacy engine)**
> Since the Dec-2026 review the official engine has three bug-fix switches ON (§11). With them OFF (`fixes:` all false = `tests/conftest.py::legacy_runner`) the numbers below are reproduced exactly; with them ON P3 is 17.329% / −20.826% / 0.8321 (end 3,247,828.10). §4 tables below are the pre-fix (legacy) numbers; `results/metrics.*` now hold the fixed numbers.
| Quantity | Reference | This repo |
|---|---:|---:|
| P3 full CAGR / MaxDD / Calmar | 17.32% / −20.85% / 0.831 | 17.319% / −20.849% / 0.8307 |
| P3 full end value | 3,243,744 | 3,243,743.72 |
| P3 OOS 2021+ Calmar | 0.978 | 0.9783 (CAGR 20.40%, end 897,323.10) |
| P3 IS 2012–20 | 15.24% / −18.39% / 0.829 | same |
| P2 full | 17.60% / −20.74% / 0.849 | 17.602% / −20.738% / 0.8488 (end 3,362,546.21) |
| months QQQ / GLD / park | 119 / 41 / 19 | 119 / 41 / 19 |
| both-legs-gold months | 18 of 179 (6 episodes) | 18 of 179 (6 episodes) |
Only difference: the reference calendar also includes HK (2800.HK) trading days (3,873 vs 3,871 daily marks) → Sharpe differs in the 4th decimal. `tests/test_parity.py` asserts these numbers.
**Caveat:** parity proves I reproduced the reference, **not** that the reference is correct or realistic. §5 lists what it assumes.

## 4. Results (`results/`)
Full window, 300k THB start. (`metrics.csv`, `metrics.json`; yearly: `yearly_returns.csv`; trades: `trades_P3.csv`, `trades_P2.csv`; chart: `chart.png`; equity: `equity_curves.csv`)

| Portfolio / scenario | CAGR | MaxDD | Calmar | Sharpe | End THB |
|---|---:|---:|---:|---:|---:|
| **P3** base | 17.32% | −20.85% | 0.831 | 1.11 | 3,243,744 |
| **P2** base | 17.60% | −20.74% | 0.849 | 1.16 | 3,362,546 |
| P1 = V3 only (300k Thai) | 18.99% | −27.95% | 0.679 | 0.95 | 4,002,773 |
| Buy&hold QQQ in THB (no cost) | 19.35% | −33.69% | 0.574 | – | 4,188,133 |
| Buy&hold 50/50 SET(price idx)+QQQ (no cost) | 14.67% | −28.28% | 0.519 | – | 2,306,646 |
| Buy&hold THGOLD (no cost) / SET price index | 6.24% / 2.37% | −31.1% / −44.3% | 0.20 / 0.05 | – | 739,973 / 425,158 |
| P3 IS 2012–2020 / OOS 2021–26 | 15.24% / 20.40% | −18.39% / −20.85% | 0.829 / **0.978** | | |
| P2 IS / OOS | 17.25% / 18.05% | −17.64% / −20.74% | **0.978** / 0.870 | | |

**Note the honest comparisons:** P3's CAGR is *below* QQQ buy-and-hold (17.3% vs 19.4%) and below V3 alone (19.0%); what it buys is a shallower drawdown (−21% vs −34% / −28%). The "OOS Calmar 0.978" is a *sub-period* number; over the full window P2 ≥ P3, and in the IS period P2 (0.978) clearly beats P3 (0.829). **P3's OOS advantage comes essentially from 2025** (P3 +41.1% vs P2 +19.5%; the 8-month both-legs-gold episode Jan–Sep 2025 returned +31.1%).

Calendar-year returns P3 / P2 / V3-only: 2012 28.5/36.0/70.4 · 2013 27.1/28.3/17.6 · 2014 21.0/21.0/22.2 · 2015 4.7/5.1/1.4 · 2016 22.3/26.2/50.0 · 2017 5.4/6.8/−0.4 · 2018 −0.7/0.4/−5.6 · 2019 −0.4/3.5/−4.2 · 2020 35.7/34.6/40.3 · 2021 54.9/53.0/62.7 · **2022 −11.1/−9.2/−12.6** · 2023 12.4/24.4/13.3 · 2024 17.6/16.7/8.9 · **2025 41.1/19.5/39.4** · 2026 (to 30 Nov) 17.5/11.2/15.9.

### 4.1 Stress tests (full window)
| Scenario | P3 CAGR / DD / Calmar | P2 CAGR / DD / Calmar |
|---|---|---|
| Costs ×1 (base) | 17.32% / −20.85% / 0.831 | 17.60% / −20.74% / 0.849 |
| Costs ×2 (all costs incl. gold) | 15.22% / −20.69% / 0.736 | 15.64% / −20.56% / 0.760 |
| Costs ×3 | 13.45% / −21.79% / 0.617 | 13.95% / −20.24% / 0.689 |
| US cost 10 bp/side only (Webull 0.10%) | 17.21% / −20.89% / 0.824 | 17.54% / −20.77% / 0.844 |
| Execution 1 trading day after the signal | 17.70% / −21.24% / 0.834 | 18.08% / −20.99% / 0.862 |
| Survivorship proxy: drop DELTA, HANA, KCE | **15.60%** / −21.01% / 0.743 | 15.95% / −20.87% / 0.764 |
| Re-run on refreshed Yahoo cache (same window) | 17.35% / −20.85% / 0.832 (OOS 0.982) | 17.63% / −20.74% / 0.850 |
(IS/OOS for every scenario are in `metrics.csv`; e.g. P3 ×2 costs: IS 12.97% / OOS 18.62%.)
Reading: costs ×3 still leaves ~13% CAGR; delaying execution did **not** hurt (not evidence of anything beyond "no obvious timing dependence"); removing just three well-known winners costs ~1.7 pp/yr — the Thai universe is the most fragile element.

### 4.2 Null / random comparisons (200 runs each, full engine with costs)
* **Random timing** (permute which month gets which regime; same time-in-market, same stock ranks): P3 actual 17.32% vs null mean 12.44% (5–95%: 8.4–17.0%), **p = 0.025** (Calmar p = 0.030). P2: actual 17.60% vs 14.15% (11.1–17.0%), p = 0.025 (Calmar p = 0.015). → timing adds something, but P2/P3 sit only just beyond the 95th percentile; 179 monthly observations, one gold super-cycle.
* **Random stock selection** (Thai sleeve alone, actual timing, 5 random names instead of momentum top-5 from the same 64): null mean 8.69% (4.8–12.5%) vs actual 18.99%, **p < 0.005** (0/200). → momentum ranking is the strongest component **inside this universe**; it says nothing about survivorship of the universe itself.
* Files: `random_timing_null_P*.csv`, `random_stock_selection_null_thai_sleeve.csv`.

### 4.3 Gold overlap (both sleeves in gold ⇒ ~100% gold) — `results/gold_overlap.json`
18 of 179 month-end decisions (10.1%; 390 of 3,871 days), 6 episodes: 2016-02 (1 m), 2019-09→10 (2), 2020-03→05 (3), 2023-03→04 (2), 2024-07→08 (2), **2025-01→08 (8 m, +31.1%, path DD −6.5%)**. The five short episodes together were ≈ −1%. Thai-gold-only 42 months, US-GLD-only 23, any gold 83 (46%). P3's max DD (−20.85%, Oct–Nov 2026) was **not** a gold-overlap event. P2 never overlaps (Thai gold only: 60 months). A 50% gold cap variant (earlier study) cut P3 to Calmar 0.75.

## 5. Data sources and known limitations
| Series | Source | Notes / issues |
|---|---|---|
| 64 Thai stocks (adjclose + raw close) | Yahoo via yfinance (cached by an earlier project, V4) | **Survivorship/selection bias (FAIL, see §8)**; some Yahoo tickers have broken history (SCB.BK starts 2022-04-20 after the SCBX holding restructure; GULF.BK 2025-04-03, TIDLOR 2025-05-16, ITC/BTG 2022); only 41 of 64 names have ≥253 bars in Jan-2012 and 62 in 2024 (`results/universe_availability.json`) |
| SET index | WSJ CSV seed (2008-12-30→) + Yahoo `^SET.BK` (Yahoo gives ~1 bar/day, so history can't be re-pulled from Yahoo) | price index (no dividends) — used only for the SMA200 filter. Live refresh relies on 1 Yahoo bar/day; WSJ/CNBC fallback was inherited from V3 and **not exercised here** |
| THGOLD | Thai Gold Traders Assoc. (goldtraders.or.th) gold-bar 96.5% **sell** price, last announcement of the day | the price you *pay*; the sell side is modeled by a flat 200 THB spread (**assumption, not measured**). **In the frozen reference snapshot the last 15 rows (2026-11-10→30) were synthetic GC=F×USDTHB stand-ins** (≤ 0.9% off the real GTA values); live cache now has real GTA rows. Weekend announcement rows exist in the series and count as SMA200 observations. |
| QQQ, QQQM, GLD, SGOV, ^IRX, THB=X | Yahoo | single vendor, no independent cross-check; adjclose changes retroactively with dividends (re-run on refreshed cache moved P3 CAGR by +0.03 pp) ; ^IRX used for pre-2020 cash proxy |
| FX | THB=X | Yahoo spikes cleaned heuristically (36 dropped). **No FX conversion cost** for funding Webull / withdrawing (typ. 0.2–0.5% each way, one-off per deposit) |
Validation: `python data.py validate` (stale > 5 days, NaN, non-positive since 2011, >35% jumps). Flags currently: EA.BK −42% (2024-07-18), SCB.BK +40% (2022-04-27, restructure), TRUE.BK +69% (2023-03-03, merger) — **I did not verify whether these are true corporate-action discontinuities or adjustment errors, and they can feed momentum ranks.** Snapshot validates with 0 errors; the snapshot SHA-256 manifest is checked by the test-suite.

## 6. Assumptions that favour (or may flatter) the backtest
1. **Same-bar execution:** signal computed from the month-end close, trades filled at that same close. For the US sleeve this is physically impossible (the Thai-date US close prints ~04:00 Bangkok next day; an MOC order must be placed before it). Mitigation tested: execution one trading day later (§4.1) — no deterioration. In practice expect to trade next session at open/close with slippage.
2. **Universe selected with hindsight** (current liquid names; no delisted/bankrupt names). §4.1 drop-3-winners = −1.7 pp; the true bias is unknown and could be larger.
3. **Not a clean out-of-sample:** SMA200 / 12m / top-5 come from V3, which was developed on this same history; P3 was chosen among 7 candidate portfolios after seeing results; IS/OOS split is a reporting split, not a held-out test. Parameter sensitivity was not run here (I do not offer one: that would be tuning).
4. **Taxes not modeled:** Thai dividend withholding (10%, adjclose is gross total return), US dividend/interest withholding on QQQM/SGOV (treaty 15% if W-8BEN; SGOV is mostly interest-related), possible Thai tax on foreign income remitted (rules changed in 2024). Effect on SGOV-parked years (~4%/yr) could be ~0.3–0.6 pp.
5. **Costs are assumptions**: Thai 0.168%/side all-in (check your broker plan), US 5 bp (Webull TH quoted 0.10%/side = the ×2 scenario), gold spread flat 200 THB, no gold-bar making fee, no market impact/tick slippage, no limit-order non-fills, full fill at close for 100-share lots.
6. **Full monthly liquidate-and-rebuy** in STOCKS (conservative vs. live diff orders); lot rounding keeps ~1.3–2.2% idle cash.
7. Cash earns 0% in the Thai sleeve; SGOV/T-bill income is modeled gross.
8. THGOLD is assumed purchasable in arbitrary fractions of a baht-weight (e.g. via a gold-savings app) at the association price; whether the user's channel allows this at that price is **UNKNOWN**.
9. Momentum counts the last 252 *observations* of each series; names with missing days drift from 12 calendar months (small).

## 7. Reproduce every number
```
python -m venv .venv && .venv/bin/pip install -r requirements.txt     # Windows: run.bat setup
.venv/bin/python -m pytest -v tests         # 89 tests, ~25 s, offline  (saved in results/pytest_output.txt)
python bugfix_impact.py                      # §11 per-fix effect -> results/bugfix_impact.*
python variants.py                           # §12 variants A/B, Test 1 + Test 2 -> results/variants/ (~7 min)
.venv/bin/python backtest.py                # ~12 min incl. 3×200-run null tests (results/backtest_stdout.txt); --quick = 20 s, no stress
.venv/bin/python data.py validate --snapshot
.venv/bin/python live_signal.py --asof 2026-11-30      # official Nov signal      (results/current_signal_2026-11-30_official.*)
.venv/bin/python live_signal.py                        # latest data (1 Dec)       (results/current_signal_latest.*)
.venv/bin/python data.py refresh                       # needs internet; rewrites data/cache only (snapshot never touched)
```
Result files: `metrics.csv/json` (full / IS / OOS × all scenarios), `yearly_returns.csv`, `equity_curves.csv`, `trades_P3.csv`, `trades_P2.csv` (every buy/sell with qty, price, fee), `thai_sleeve_monthly_*.csv`, `us_sleeve_monthly_*.csv`, `gold_overlap.json`, null-test CSVs, `rerun_on_refreshed_cache.json`, `qqq_vs_qqqm_signal_agreement.json`, `universe_availability.json`, `data_validation_*.txt`, `pytest_output.txt`, `chart.png`. Numpy RNG seeds are fixed (7 and 11) so null tests are repeatable.
Independent checks I'd suggest to the reviewer: (a) recompute `thai_regime`/`rank_momentum` for one month by hand from the CSVs; (b) diff `trades_P3.csv` against the monthly CSVs; (c) re-pull Yahoo for 5 random names and compare raw closes; (d) check the GTA 2025 prices against Thai gold association archives.

## 8. Live-readiness checklist (my own, honest)
Legend: **PASS** = evidence in this repo · **FAIL** = known problem · **UNKNOWN** = not verified.
| # | Item | Status | Evidence / comment |
|---|---|---|---|
| 1 | Rules unambiguous and implemented as pure functions | PASS | `signals.py`, 24 unit tests incl. ties/missing/month-end |
| 2 | Backtest reproduces reference numbers exactly | PASS | §3, `test_parity.py` |
| 3 | No look-ahead in signals | PASS | truncation test on 14 month-ends, garbage-future test, causal SMA test |
| 4 | No look-ahead in **execution** | **FAIL (modelled optimistic)** | same-close fills; 1-day-delay test shows no degradation (PASS as sensitivity) but US timing mismatch remains |
| 5 | Survivorship-free universe | **FAIL** | hindsight universe, missing delisted names, broken Yahoo histories (SCB); drop-3 test −1.7 pp |
| 6 | True out-of-sample evidence | **FAIL** | no held-out period; P3 vs P2 not distinguishable; OOS edge is 2025 gold |
| 7 | Statistical edge vs random | PASS (weak) | timing p≈0.025 (P3/P2), stock-selection p<0.005; one regime, n=179 |
| 8 | Robust to higher costs | PASS | ×3 costs ⇒ P3 13.5% CAGR, Calmar 0.62 |
| 9 | Cost assumptions match my broker accounts | UNKNOWN | need real Thai commission+VAT, Webull TH fee schedule, gold shop/app spread |
| 10 | Lot/size feasibility at 150k per sleeve | PASS | integer lots modelled; 30k/slot; unaffordable names skipped; idle cash ~1–2% |
| 11 | Data: independent second source | **FAIL** | Yahoo single vendor; SET live bar from 1 Yahoo row/day |
| 12 | Data: freshness/validation guard in live path | PASS | `live_signal.py` prints `DATA: NOT OK` on stale/invalid; live-only stale-name guard (not in backtest) |
| 13 | Corporate-action handling (splits, mergers, ticker changes) | UNKNOWN | 3 large jumps flagged, not verified; no corp-action feed |
| 14 | THGOLD execution channel/price/spread | UNKNOWN | spread 200 THB is an assumption; fractional baht availability unverified |
| 15 | Live order sheet correctness | PASS (unit-tested) / UNKNOWN (real broker) | lots, affordability, diff orders tested on synthetic holdings; never compared to a real account |
| 16 | Paper-trade / forward test | **FAIL (not done)** | recommend ≥ 3 monthly cycles or one regime change before real money |
| 17 | Scheduling, alert state, idempotency | **FAIL** | no scheduler / state file by design; (V3's `alert_state.json` bug class not addressed—manual monthly run) |
| 18 | Telegram notification safe | PASS | env/.env only, token never printed (tested) |
| 19 | No broker/execution code (cannot misfire) | PASS | tested (`test_no_broker_code`) |
| 20 | Tax treatment (TH + US withholding, foreign income) | UNKNOWN | not modeled |
| 21 | FX funding cost & USD/THB risk | UNKNOWN / partly modelled | USD sleeve marked in THB; funding spread not charged |
| 22 | Drawdown tolerance | UNKNOWN (user) | history −20.9% (a 20% loss on 300k ≈ −63k THB), and P3 can hold ~100% gold for months |
| 23 | Mode choice P3 vs P2 justified | **FAIL / inconclusive** | P2 ≥ P3 full-sample and IS; P3 wins OOS only because of 2025; choose on belief about gold, not on the evidence |
| 24 | Code review / independent reimplementation | UNKNOWN | one author; engine ported from reference; please review `backtest.py` lines for lot/fee order |

## 9. Open risks and my overall assessment
Top risks: (1) **Thai-universe survivorship/selection** – likely overstates the Thai sleeve; (2) **single-regime evidence for gold overlap** (2025); (3) the sleeves can be simultaneously in the same asset or simultaneously drawn down (Oct–Nov 2026: −20.9% with Thai stocks + QQQ); (4) execution/timing assumptions; (5) data vendor and corporate-action errors; (6) whipsaw/flat years (2015, 2017–2019 ≈ 0–5%).
**Assessment: NOT ready for full-size live trading. Conditionally ready for a small-size paper/pilot phase.** The mechanics and code are verified and reproducible; the *evidence of edge* is moderate and contaminated by hindsight in the universe. Before real money I recommend: (a) fix items 5/11/13 (point-in-time universe incl. delisted names, second data source, corporate-action review); (b) paper-trade ≥ 3 month-ends with this script and compare to actual fills; (c) pilot with ≤ 10–25% of intended capital; (d) decide P2 vs P3 by gold view and risk appetite, not by the backtest.

## 10. Current signal (data to 1 Dec 2026) — `results/current_signal_*.json|txt`
**Official month-end decision 30 Nov 2026 (US data to 30 Nov): Thai = CASH, US = SGOV → 50% THB cash + 50% SGOV (P3 = P2 today).**
| Input | Close | SMA200 | Gap | Note |
|---|---:|---:|---:|---|
| SET | 1,468.51 | 1,532.36 | −4.2% | OFF → test THGOLD |
| THGOLD (GTA sell) | 58,650 | 66,327 | −11.6% | OFF → CASH |
| QQQM | 270.85 | 281.23 | −3.7% | 12m +7.6%; OFF |
| GLD | 332.15 | 402.57 | −17.5% | 12m −13.3%; OFF |
Latest bars (1 Dec; indicative only): SET 1,467.51 vs 1,533.02; QQQM 275.85 vs 281.37 (−2.0%); GLD 330.62 vs 401.91 (−17.7%); USDTHB 33.89 → same decision. Fresh-deployment sheet for 300k: Thai broker keep **150,000 THB cash**; Webull buy **≈43–44 SGOV** (~$100.4–100.7, ≈ $4.4k, no wires). Next official decision: last SET trading day of Dec 2026 (check the SET holiday calendar; likely 30 Dec). QQQM would need to close above its SMA200 (~281) at that date to switch the US sleeve on.


---
## 11. Dec-2026 external review ("opus"): bug fixes and their effect

| # | Bug | Fix | Effect on P3 (full 2012-01-04 → 2026-11-30) |
|---|---|---|---|
| 1 | Month-end status used `pd.offsets.BDay` (ignores SET holidays) → data to 30-Dec-2025 showed INDICATIVE; 30-Dec-2026 would too | `set_calendar.py` + maintained `set_holidays.yaml` (2025–2027, from set.or.th incl. the 19-Nov-2026 amendment: 16-Oct and 16-Dec-2026 special holidays). `live_signal.classify_bar`: OFFICIAL if the bar is the last SET trading day of its month and the close is final (later data, or run ≥ 17:00 Bangkok); CANDIDATE if same-day before 17:00; else INDICATIVE. Warns when next year's holidays are missing. | Live labelling only; backtest unaffected (it uses the actual SET bars). Calendar reproduces all 463 actual SET bars Jan-2025 → Nov-2026 exactly (test). |
| 2 | Incremental refresh spliced cached rows with a fresh 14-day pull (`keep_old_on_overlap=True`) → after a dividend/split the file held two adjustment bases (momentum error ≈ the dividend %) | `refresh` now **always** downloads the full daily history per ticker and **replaces** the file via `data._replace_full`: rejects (keeps the old file, writes `*.csv.rejected`, exit code 1) if the new history is truncated, monthly-sampled, or has a non-monotone dividend factor; reports `identical / rebase (dividend/split) / mixed (old cache was spliced – repaired)`. Batch path removed. Also found & fixed: Yahoo `range=max` silently returns **monthly** bars — now `period1/period2` is always used. | Live data only (backtest uses the frozen snapshot). Tests simulate a 3 % dividend and a 1:10 reverse split. |
| 3a | US sleeve sold and re-bought SGOV every parked month | `fixes.us_park_notrade`: keep SGOV if the target stays SGOV | P3 +0.010 pp CAGR (17.319 → 17.329%), DD −20.849 → −20.826%, end +4,084 THB; US fees 14.9k → 11.5k THB. P2 +0.039 pp (17.602 → 17.642%). 2022 −11.08 → −10.87%. |
| 3b | THGOLD marked at the ask | `fixes.gold_mark_bid`: mark at price − 200 THB | Headline unchanged (max-DD episode and end date are not in gold); daily equity up to −0.68 % lower on 1,296 gold-holding days. |
| 3c | `us_orders` priced a held QQQ as 0 when the live symbol is QQQM | every held symbol is priced from the data dir; unknown symbol → loud "NO PRICE" note | Live order sheet only. |
| 3d | backtest ranked without the live `max_stale_days` filter | `fixes.backtest_max_stale_days`: same filter (5 calendar days) | No change on the snapshot (no month's top-5 differs). |

All three engine fixes default ON (`config.yaml: fixes:`). Per-switch table: `results/bugfix_impact.csv|json` (`python bugfix_impact.py`). New official P3: **17.33% / −20.83% / Calmar 0.832**, IS 15.24% / −18.39%, OOS 20.42% / −20.83% / 0.981. P2: 17.64% / −20.75% / 0.850.

## 12. Variants A / B (research, paper-trade only; `variants.py`, `results/variants/`)
* **A** = P3 + bring the two sleeves back to 50/50 at the Jun/Dec month-end, 0.4 % FX/transfer cost on the moved amount (sells happen first, the transfer, then buys; kept positions are partially sold only if cash is short).
* **B** = A + Thai stock exposure k/3 where k = # of SET SMA100/150/200 the SET is above (rest cash); THGOLD (if > SMA200) only when k = 0.
* Engine: `backtest.run_joint` (both sleeves on the month-end schedule). With rebalancing off it equals the official engine to 1e-6 THB (test).

### 12.1 Test 1 — independent replication vs the reviewer's claims
| | Claimed CAGR / DD / Calmar | Ours (fixed engine) | Ours (legacy engine) | IS DD claimed / ours | OOS DD claimed / ours |
|---|---|---|---|---|---|
| P3 | – | 17.33% / −20.83% / 0.832 | 17.32% / −20.85% / 0.831 | – / −18.39% | – / −20.83% |
| A | 17.95% / −20.49% / 0.88 | **17.93% / −20.51% / 0.874** | 17.92 / −20.52 / 0.873 | −15.5 / −15.68% | −20.5 / −20.51% |
| B | 17.93% / −15.66% / 1.14 | **17.91% / −15.68% / 1.142** | 17.89 / −15.65 / 1.143 | −15.5 / −15.68% | −15.7 / −14.79% |
| B, Thai costs 2× | 16.57% / −16.68% / 0.99 | 16.11% / −15.71% / 1.026 | 16.12 / −15.83 / 1.018 | | |
| B, all costs 2× (Thai+US+transfer) | – | 15.99% / −15.71% / 1.018 | | | |
A and B replicate within 0.02 pp CAGR / 0.03 pp DD (residual = rebalance mechanics / gold top-up details). The B 2×-cost case differs (ours −0.46 pp CAGR, +1 pp better DD): the claim's cost model is not specified; ours doubles Thai commission, gold fee and spread. OOS DD for B: the reviewer's −15.7 % is the full-window DD; the OOS-only DD is −14.8 %.

### 12.2 Test 2 — robustness (full table `variants_metrics.csv`, chart `robustness_calmar.png`)
| Test | A (CAGR / DD / Calmar) | B (CAGR / DD / Calmar) |
|---|---|---|
| base | 17.93 / −20.51 / 0.874 | 17.91 / −15.68 / 1.142 |
| SMA sets 90/140/190 · 110/160/210 · 80/130/180 · 120/170/220 · 50/100/200 | (A uses one SMA) 150: 18.34/−15.68/1.17 · 180: 18.26/−15.68/1.17 · 190: 18.35/−15.68/1.17 · 210: 17.74/−20.50/0.87 · 220: 17.74/−20.50/0.87 · 250: 17.07/−20.53/0.83 | 18.08/−15.68/1.153 · 18.11/−15.68/1.155 · 18.02/−15.68/1.149 · 18.41/−15.68/1.175 · 18.06/−15.68/1.152 |
| rebalance 0 / 3 / 6 / 12 m | 17.33/−20.83 · 17.89/−20.37 · 17.93/−20.51 · 17.94/−20.44 | 17.27/−19.18 · 17.86/−15.68 · 17.91/−15.68 · 17.95/−15.83 |
| 6-m rebalance phase (6 different month pairs) | CAGR 17.93–18.48, DD −20.28…−20.53 | CAGR 17.91–18.51, DD −15.53…−15.87, Calmar 1.13–1.19 |
| costs 1× / 2× / 3× (all) | 17.93 / 16.14 / 14.26 | 17.91 / 15.99 / 14.16 (DD −18.1 at 3×) |
| transfer cost 0 / 0.4 / 0.8 / 1.2 % | 17.95 → 17.85 | 17.97 → 17.88 |
| drop DELTA/HANA/KCE | 16.57 / −20.99 / 0.79 | 16.79 / −15.79 / 1.06 |
| drop top-10 P&L names (harsh) | 13.66 / −25.86 / 0.53 | 13.58 / −24.18 / 0.56 |
| random timing (200 perms, Calmar p) | p = 0.03 (null mean 0.52) | p = 0.005 (null mean 0.53, p95 0.84) |
| IS 2012–20 / OOS 2021+ | 15.75/−15.68 · 21.27/−20.51 | 15.99/−15.68 · 20.84/−14.79 |
(P3 for reference: costs 2× 15.26, drop-3 15.61, drop-10 13.06/−25.9, random timing p 0.02.)

Yearly B − P3 (pp): 2012 −3.6 · 2013 +6.5 · 2014 +2.7 · 2015 +1.4 · 2016 −7.4 · 2017 +4.8 · 2018 +4.0 · 2019 +2.7 · 2020 −6.3 · 2021 −0.1 · 2022 +1.4 · 2023 −4.9 · 2024 +5.5 · 2025 −5.1 · 2026 +4.4 (`yearly_returns_variants.csv`).

Worst drawdowns: **P3** Oct-26→Nov-26 −20.8 % (open), 2021-09→2022-12 −19.8 %, 2013 −18.4 %. **A** Oct–Nov-26 −20.5 % (open), COVID 2020 −15.7 %, 2013 −15.1 %. **B** COVID 2020 −15.7 %, 2013 −15.0 %, **Oct–Nov-26 −14.8 % (open)**, 2021-22 −14.6 %.
**Oct–Nov 2026:** return 1-Oct→30-Nov P3 −12.8 %, A −12.6 %, **B −8.8 %**; worst DD in the window P3 −20.8 %, A −20.5 %, **B −14.8 %** — yes, B would have reduced it (exposure 67 % at 30-Sep, 33 % at 30-Oct, 0 % at 30-Nov).

### 12.3 Overfit verdict
* **SMA grid: plateau.** B's Calmar is 1.14–1.18 for all six SMA sets and B's base is the *lowest* of them — not a tuned spike. But the reason is that B's max DD is the COVID crash (−15.68 %) for every set, i.e. the grid hardly tests the rule.
* **The B-vs-A edge is one episode, and it is the episode that motivated the proposal.** Up to 30-Sep-2026 (before Oct–Nov 2026): P3 18.64 % / −19.80 % / 0.94, **A 19.23 % / −15.68 % / 1.23, B 18.87 % / −15.68 % / 1.20** — A ≥ B. So B's lower full-window DD (−15.7 vs −20.5) comes entirely from Oct–Nov 2026, data the reviewer had already seen when designing B. A plain faster filter (A with SMA150–190) gives the same −15.68 % DD — the improvement is "a faster trend filter happened to exit earlier this time", not specifically the grading. (`pre_oct2026_metrics.json`)
* **A (the 50/50 rebalance) is the robust part:** +0.6 pp CAGR and IS DD −18.4 → −15.7 %, stable across 3/6/12-month intervals, all 6 phases and 0–1.2 % transfer costs; it costs ~29 transfers in 15 years (~3.6k THB fees). Its downside is operational (moving money THB↔USD twice a year, FX/tax paperwork).
* Survivorship hurts every variant equally (harsh cut → ~13.6 % CAGR, DD ~−25 %); variants do not fix the main weakness (hindsight-selected Thai universe).

### 12.4 Recommendation
Keep **P3 as the official system** (now with fixes 3a/3b/3d). Variant **A** is a reasonable candidate for adoption after paper-trading (rule is simple, robust, small cost) if two FX transfers a year are acceptable. Variant **B**: paper-trade only — its headline advantage over A is a single, already-seen episode; it is not harmful (plateau, similar CAGR, more months partly invested) but there is no out-of-sample evidence for it yet. Re-evaluate B after ≥ 12 more month-ends. The dashboard shows B's current state in a dashed "PAPER-TRADE ONLY" panel; `variants.enabled` stays false.

## 13. Task-4 change log (2 Dec 2026) — three approved changes

Approved by POD (messages "แก้ได้เลย เปิดคอมไว้แล้ว"). Signal logic, costs and data snapshot are unchanged; only *what is traded* and *the default portfolio rule* changed.

| # | Change | Where |
|---|---|---|
| 1 | **Nasdaq instrument traded: QQQM → QQQ.** QQQM is POD's separate personal DCA pot; the system never tells him to buy/sell it (`us.ignore_symbols: [QQQM]`: a QQQM line in `holdings.json` is ignored with a note and excluded from sleeve NAV). Backtest already used QQQ prices → numbers unchanged. | `config.yaml us.risk_symbol_live`, `live_signal.us_orders`, `data.py` (QQQM no longer fetched / validated), dashboard labels |
| 2 | **Gold instrument traded: GLD → GLDM.** Signals (dual momentum, SMA200) still use **GLD** history (longer). Live orders / share counts use the **GLDM** raw close; `signal['us_target']` is now `GLDM` (with `us_signal_asset = GLD`). GLDM added to `data.py refresh` via the same Yahoo v8 chart-API path and to validation as an **optional** series. **Fallback:** missing/empty/stale GLDM (> `live.max_stale_days`) → the order is emitted as a USD amount (`shares=None, notional_usd`), a `!! GLDM PRICE UNAVAILABLE` note, `DATA` warning; never a silent switch to GLD, never a crash, refresh exit code stays 0 for an optional failure. | `config.yaml us.gold_trade_symbol`, `data.py`, `live_signal.trade_symbol / gldm_price / us_orders / data_checks` |
| 3 | **Variant A is the official default** (`variants.A_enabled: true`, `B_enabled: false` – B stays paper-only). Thai and US sleeves are brought back to 50/50 at the **June and December** official month-end (`signals.is_rebalance_month`, SET holiday calendar → 30 Dec 2026), moved amount = |T−U|/2, cost 0.4 % of the moved amount (`signals.plan_rebalance`, same arithmetic as `backtest.run_joint`). Backtest headline = `Runner.official()` (joint engine); the no-A numbers are kept as `P3_noA` / `P2_noA`. Live: `live_signal` / dashboard / Telegram text show direction (THAI->US or US->THAI), THB and ≈USD amount and cost when holdings are given (order sheets on the decision day are sized on the post-transfer sleeve values); without holdings they show the formula + an example. In a rebalance month before the decision day the amount is labelled indicative. | `config.yaml variants`, `signals.py`, `backtest.py`, `live_signal.rebalance_info`, `dashboard._rebalance_card` |

### 13.1 Backtest after the change (300k THB, 2012-01-04 → 2026-11-30, with the Dec-2026 bug-fixes)
| | CAGR | Max DD | Calmar | IS DD | OOS CAGR / Calmar |
|---|---:|---:|---:|---:|---:|
| **P3 + A (new default)** | **17.93 %** | **−20.51 %** | **0.874** | −15.68 % | 21.27 % / 1.037 |
| P3 without A (previous default) | 17.33 % | −20.83 % | 0.832 | −18.39 % | 20.42 % / 0.981 |
| P2 + A | 18.31 % | −20.54 % | 0.892 | −15.68 % | 18.50 % / 0.901 |
| P2 without A | 17.64 % | −20.75 % | 0.850 | −17.64 % | 18.15 % / 0.875 |

Stress (P3 + A, all costs incl. transfer cost): 2× → 16.14 % / −20.64 % / 0.78; 3× → 14.26 % / −20.77 % / 0.69; US commission 10 bp/side → 17.84 % / 0.869; drop DELTA+HANA+KCE → 16.57 % / −20.99 % / 0.79; random-timing null p = 0.02 (CAGR), 0.035 (Calmar). Execution-delay-1-day row is computed on the independent-sleeve engine (the joint engine is delay-0 only): 17.71 % / −21.22 % / 0.835 (label `*_exec_delay_1d_noA`). 29 transfers in 15 years, 3,630 THB total fees. The parity tests (SS-21 reference, legacy engine) still pass because `Runner.portfolio` is unchanged; A is layered on top through `Runner.official`.

### 13.2 Caveats (honest)
* A's benefit is mostly a lower IS drawdown and +0.6 pp CAGR from rebalancing back into the lagging sleeve; the OOS gain is dominated by the 2025 gold episode like P3 itself. It adds an operational burden: two THB↔USD transfers a year (FX spread, bank paperwork, possible tax treatment of FX gains — not modeled beyond the 0.4 % assumption).
* Live rebalance amounts use *current* sleeve values; the backtest transfers between the sell phase and the buy phase of the same close. Values can differ by the day's moves.
* GLDM replaces GLD only for execution. GLDM/GLD tracking difference (fee 0.10 % vs 0.40 %, price ≈ 1/50 oz) is not backtested (the backtest still marks GLD). GLDM history starts 2018-06; signals deliberately do not use it.
* Tests: `tests/test_task4.py` (ticker mapping, GLDM price / missing / stale fallback, refresh non-fatal optional failure, rebalance timing 30 Dec 2026 / 30 Jun, amounts, live transfer sizing) → full suite 109 passed.
