# HitRun P3 (standalone) — พอร์ต 50% V3 ไทย + 50% US (QQQ / GLDM → SGOV) + ปรับสัดส่วน 50/50 ทุก 6 เดือน (variant A)

> **สถานะ / Status:** โค้ดสำหรับ *ตรวจสอบ (audit)* ก่อนเทรดจริง — **ยังไม่ผ่านการ paper-trade** และ **ไม่มีโค้ดส่งคำสั่งซื้อขาย** (`live_signal.py` เป็น dry-run เท่านั้น).
> Code for an external audit before live trading — **not yet paper-traded** and **contains no broker-execution code** (`live_signal.py` is dry-run only).
> โฟลเดอร์นี้แยกอิสระ: ไม่แตะ V2 / V3 / repo `hitrun3` / `/workspace/v3`. This folder is fully standalone.

## 1. กฎของระบบ / Rules (pre-specified, no tuning)

เรียกทุกสิ้นเดือน (วันทำการสุดท้ายของ SET) / evaluated once a month at the last SET trading day. Sleeves are independent **except** the official **variant A** (Task-4 default): on the **June and December** month-end decision (SET holiday calendar, e.g. 30 Dec 2026) the Thai and US sleeves are brought back to **50/50** — the richer leg sends |Thai−US|/2 to the other, cost 0.4 % of the moved amount. No other wires.

| Sleeve | Rule |
|---|---|
| **Thai (50%)** = HitRun V3 | `SET > SMA200` → STOCKS: equal-weight **top-5** of the 64-name V3 universe by 252-observation momentum (adjclose), momentum must be > 0, 100-share lots · else `THGOLD > SMA200` → GOLD (gold bar) · else CASH |
| **US (50%), MODE=P3** | candidates = {QQQ, GLD} with `price > SMA200` **and** 12m momentum > 0 → hold the higher momentum; none → **SGOV**. **Signals use QQQ and GLD history; what you BUY is `QQQ` and `GLDM`** (GLD→GLDM: same gold, 0.10 % vs 0.40 % fee) |
| **US (50%), MODE=P2** | `QQQ > SMA200` → QQQ else SGOV |
| **Sleeve rebalance (variant A, default)** | Jun + Dec official month-end: transfer = |Thai value − US value| / 2 from the richer to the poorer sleeve; live_signal shows direction + THB/≈USD amount |

**QQQM is NOT part of the system** (it is POD's separate personal DCA pot): a `QQQM` line in `holdings.json` is ignored. GLDM is optional for calculating the signal, but if GLDM is the target or already held, a missing or stale quote blocks the order plan instead of suggesting a guessed USD amount.

สัญญาณใช้ SET close สิ้นเดือนและ **US close รอบล่าสุดที่วันตามปฏิทินนิวยอร์กอยู่ก่อนวันสัญญาณไทย** (ไม่ใช้ US close วันที่เดียวกับ SET) แล้วเริ่มแผนซื้อขายได้เร็วสุดวันถัดไปที่ทั้งสองตลาดเปิด Backtest ปัจจุบันจำลองราคาปิดวันร่วมถัดไป และยังใช้ GLD เป็นตัวแทน GLDM ใน backtest ไม่มีการจำลองเวลารอชำระราคาหรือเงินโอนเข้าปลายทาง

## 2. โครงสร้างไฟล์ / Files

| File | What |
|---|---|
| `config.yaml` / `config.py` | all parameters (MODE=P3\|P2, costs, dates). `HITRUN_MODE` env var overrides mode |
| `signals.py` | **pure** functions: SMA, momentum, ranking, regimes, US target, FX clean, T-bill index |
| `data.py` | load caches → `Market`; validation (stale/NaN/jumps); `refresh` from Yahoo / GTA / SET |
| `backtest.py` | engines (Thai lots + gold, US lots + SGOV), metrics, stress, null tests, charts → `results/` |
| `live_signal.py` | this month's target + **dry-run order sheet** (shares / THB / USD) from your holdings |
| `notify.py` | optional Telegram (env vars only; token never printed) |
| `dashboard.py` | writes `out/dashboard.html` (self-contained, Thai+English, offline) |
| `set_calendar.py` / `set_holidays.yaml` / `us_calendar.py` | SET holiday calendar (2025–2027; **update every year**) and US equity session dates |
| `variants.py` | research variants A (6-monthly 50/50 sleeve rebalance) and B (A + graded SET SMA100/150/200) → `results/variants/` — **paper-trade only** |
| `bugfix_impact.py` | effect of each Dec-2026 bug-fix switch → `results/bugfix_impact.*` |
| `tests/` | Signals, legacy parity, execution dates, live order funding, refresh/validation, holidays and dashboard |
| `data/snapshot_2026-11-30/` | frozen reference data (73 CSV + `MANIFEST.json` with SHA-256); never modified by code |
| `data/cache/` | live cache, created by `refresh` (git-ignored; seeded from the snapshot) |
| `results/` | backtest outputs (see AUDIT.md §7) |
| `AUDIT.md` | **for the external reviewer**: rules, data, assumptions, checklist (PASS/FAIL/UNKNOWN), risks, reproduction |

## 3. ใช้งานบน Windows / Windows usage

```bat
:: 1) one-time (Python 3.10+ from python.org, tick "Add to PATH")
cd hitrun_p3
run.bat setup

:: 2) verify everything on your PC (≈15 s, offline)
run.bat test

:: 3) reproduce backtest numbers -> results\   (≈15 min with the 200-run null tests; add --quick for 20 s)
run.bat backtest

:: 4) monthly routine, on the LAST SET trading day of the month, after the close
::    (or just double-click SIGNAL.bat)
run.bat signal                  :: refresh + dry-run plan from holdings.json, or signal only if absent
run.bat dashboard               :: rebuild the dashboard only, then open out\dashboard.html
```
The dashboard is a single HTML file at `out\dashboard.html` (Thai + English, works offline). SIGNAL.bat, BACKTEST.bat and DASHBOARD.bat rebuild it and open it in your browser unless `HITRUN_NO_OPEN` is set (same as V3).

`data.py refresh` downloads the **full daily history of every Yahoo ticker each time** and replaces the file only after validation (Dec-2026 fix: the old 14-day incremental splice mixed two dividend/split adjustment bases). A truncated / monthly / inconsistent download is **REJECTED** (old file kept, `*.csv.rejected` written, exit code 1); a dividend or split re-basing is reported as `re-based`. It has retries/backoff and a clear end-of-run summary. Yahoo prices are fetched from the public chart API first (no cookie/crumb). On Windows, yfinance 1.8 often failed every ticker with `Cookie/crumb fetch failed (SSLError)` / `possibly delisted`; the chart API does not have that problem. SET history uses WSJ → CNBC → Yahoo `^SET.BK` (Yahoo only ever returns ~1 daily bar for the SET). Re-run `python data.py refresh` if a few tickers fail; the summary lists them.
Direct commands (any OS): `python live_signal.py --capital 300000 --holdings holdings.json --mode P3 --refresh`.

`holdings.json` สำหรับพอร์ตที่มีอยู่แล้ว: ใส่ทั้งสองขาและใช้ยอดเงินที่พร้อมใช้จริง ไม่รวมเงินโอนที่ยังมาไม่ถึง ถ้าไม่มีไฟล์โปรแกรมแสดงเฉพาะสัญญาณ ใช้ `python live_signal.py --refresh --fresh --capital 300000` เฉพาะตอนเริ่มพอร์ตใหม่:
```json
{"thai": {"cash_thb": 0, "positions": {"ADVANC": 300, "PTT": 1000}, "gold_baht": 0.0},
 "us":   {"cash_usd": 12.5, "positions": {"SGOV": 44}}}
```
Telegram (optional): copy `.env.example` → `.env`, fill `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, then `python live_signal.py --notify`. Test without credentials: `python notify.py --text hi --dry-run`.

**Important live notes / ข้อควรรู้**
* ประมวลผลหลัง **17:00 น. กรุงเทพฯ ในวันทำการสุดท้ายของ SET** เช่น 30 ธ.ค. 2026; วันเริ่มดำเนินการเร็วสุดในรอบนี้คือ 4 ม.ค. 2027 สัญญาณย้อนหลังอาจยังมีป้าย `OFFICIAL` แต่ไม่ออกใบสั่งจาก snapshot หรือเมื่อพ้นรอบดำเนินการ
* ตรวจวันล่าสุดที่ SET ควรปิดแล้วตามเวลาไทย และตรวจว่ามีราคาตรงรอบ US close ที่ต้องใช้ ถ้าข้อมูลไม่ครบ การรีเฟรชหลักล้ม หรือหาอ้างอิงราคาของที่ถือไม่ได้ ระบบไม่ออกใบสั่ง
* ใบสั่งเป็นแบบ *diff*: ขายก่อน รอให้ยอดขายชำระและเงินโอนเข้า แล้วตรวจราคากับกำลังซื้ออีกครั้งก่อนซื้อ ห้ามโอนซ้ำจากแผนเดิมขณะที่รายการก่อนหน้ายังไม่เสร็จ ฝั่งไทยอาจต้องขายทองบางส่วนเพื่อหาเงินโอน ให้ตรวจหน่วยขายขั้นต่ำกับผู้ให้บริการ ส่วนการขายหุ้นเศษ US ให้ตรวจว่าโบรกเกอร์รองรับวิธีส่งที่เลือก
* ไม่เคยมีโค้ดส่งคำสั่งจริง — คุณกดซื้อ/ขายเองที่โบรกเกอร์ไทยและ Webull. You place the orders yourself.

## 4. ผลย้อนหลังอ้างอิงแบบเดิม / Legacy same-close reference (300,000 THB, 2012-01-04 → 2026-11-30)

ตารางนี้เก็บเพื่อเทียบผลเดิม ไม่ใช่ผลของจุดตัดเวลาใหม่ ใช้ `run.bat backtest` เพื่อสร้างผลแบบวันร่วมถัดไปและอัปเดตแดชบอร์ด

| | CAGR | Max DD | Calmar | End (THB) |
|---|---:|---:|---:|---:|
| **P3 + A (legacy timing)** full | 17.93% | −20.51% | 0.874 | 3,504,041 |
| P3 + A, IS 2012–2020 / OOS 2021+ (re-based) | 15.75% / 21.27% | −15.68% / −20.51% | 1.005 / 1.037 | |
| P3 **without A** (old official, comparison) full | 17.33% | −20.83% | 0.832 | 3,247,828 |
| P3 without A, IS / OOS | 15.24% / 20.42% | −18.39% / −20.83% | 0.829 / 0.981 | |
| **P2 + A** full | 18.31% | −20.54% | 0.892 | 3,679,084 |
| P2 without A full | 17.64% | −20.75% | 0.850 | 3,379,366 |
| P3 legacy engine = SS-21 reference | 17.32% | −20.85% | 0.831 | 3,243,744 |
| Variant B (paper-trade only) | 17.91% | −15.68% | 1.142 | |
| V3 only (P1) | 18.99% | −27.95% | 0.679 | 4,002,773 |

A costs 29 transfers in 15 years (~2 per year, 3,630 THB total fees at 0.4 %); random-timing null p = 0.02 (CAGR) / 0.035 (Calmar). Parity with the SS-21 reference is **exact** with the bug-fix switches off (`fixes:` in config; end value 3,243,743.72 THB). Variants: AUDIT.md §12 — B's DD advantage over A comes from the Oct–Nov 2026 episode only (B stays paper-trade). Task-4 change log: AUDIT.md §13. Full tables, stress tests, null tests: `AUDIT.md` and `results/`.
**ตัวเลขเหล่านี้ไม่ใช่คำสัญญาผลตอบแทน** — ดู AUDIT.md §5–§8 สำหรับข้อจำกัด (survivorship, ไม่ใช่ OOS จริง, ต้นทุน, ภาษี). Not a promise of returns.

## Fix-5 notes (11 Dec 2026)
- **Plan window**: an official month-end plan is valid from the SET close of the signal day until the US regular session of the
  execution day (next common SET/US session) has closed + `live.us_plan_buffer_hours` (1 h) — DST- and early-close-aware
  (`us_calendar.session_bounds_bangkok`). E.g. signal 30 Dec 2026 → execution Mon 4 Jan 2027: Thai leg during SET hours
  (closes 17:00 4 Jan), US leg = US session 21:30 4 Jan → 04:00 5 Jan Bangkok, plan expires 05:00 5 Jan. The backtest fills both legs
  on that same common-session date.
- **Exit codes**: `live_signal.py` returns 1 when data is not OK *or* the account input is missing/invalid (no `--holdings`/`--fresh`,
  negative cash...). The blocked JSON is still published and no Telegram is sent; `SIGNAL.bat`/`NOTIFY.bat` then print a Thai+English failure message.
- **Halted stocks**: a candidate with no bar on the signal day uses its last close within `live.max_stale_days` (note "price from <date>, possibly halted/suspended");
  with no usable price it is skipped (slot stays cash). A *held* stock with no price still blocks the Thai sheet.
- **THGOLD** must also be within `live.gold_max_stale_days` (3) of the real Bangkok date.
- **Gold step**: `live.gold_sell_step_baht` (0.01 baht-weight): sells round up (capped at the holding), buys round down.

## Holdings input form (fix 7) / ช่องกรอกยอดพอร์ต

Double-click `HOLDINGS.bat` (runs `holdings_editor.py`): a local page at http://127.0.0.1:8765/ opens in the browser (127.0.0.1 only, nothing leaves this PC).
Fill Thai cash / gold (baht-weight) / whole-share positions and US cash / positions (fractional OK; QQQM is refused), press **Save**.
The numbers are checked with the same rules as `live_signal.py`; invalid input is shown inline and nothing is written. The previous file is copied to
`results/holdings_backups/` before every overwrite. Any Thai stock listed under positions that is not in the top-5 gets a full SELL order: enter only P3's holdings.
กดปิดหน้าต่างสีดำเพื่อหยุดเซิร์ฟเวอร์ / close the black window to stop it.


## Fix 8 - Save button works in Chrome; daily 08:00 Telegram
* **Bug fixed:** the holdings form (fix 7) showed "forbidden" / saved nothing in Chrome. The page sent `Referrer-Policy: no-referrer`, so Chrome posted the form with `Origin: null`, which the local server refused with 403. The page now uses `same-origin` and `Origin: null` is accepted (the per-run token and the Host check still protect it). Number boxes also accept `150,000`, `150 000`, `150000 บาท`, `$4,402.58` and Thai digits.
* **Daily Telegram:** `DAILY0800.bat` -> `daily_notify.py` refreshes data, computes the signal from `holdings.json`, sends it (split into <=3800-char messages) and appends one line per run to `results\notify_log.txt` (time, signal exit code, Telegram HTTP status). Preview without sending: `DAILY0800.bat --dry-run`.
* `holdings.json` with `"simulated": true` is labelled SIMULATED in the message; saving real numbers in the form removes the flag.
* Telegram credentials: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` (copy `.env.example`) or the user environment. Never printed or logged.
* Scheduled task `HitrunP3_Daily0800`: daily 08:00 (PC time = Bangkok), run only when POD is logged on, runs a missed start as soon as possible, wakes the PC. The PC must be on (or asleep, not shut down) at 08:00.
