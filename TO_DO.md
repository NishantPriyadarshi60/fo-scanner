# F&O Scanner — full plan checklist

Last updated: 2026-12-10 (Cipher screenshot failure mode + history Stage A)

Use this as the **single** progress board and **single** priority order.  
Mark `[x]` only when verified. Feature detail: `docs/CIPHER_PRODUCT_MAP.md`.

**Principles**
- Validate before trusting OI for direction; no invented win probabilities.
- Secrets in local `.env` only.
- Nifty first; Bank Nifty later; Sensex after Nifty is stable.
- Descriptive facts OK. Regime **word** (e.g. De-risking) may describe shedding — **never** with “Bullish” or a confidence %.
- Prefer **synthetic forward F** for ATM/QC; flag spot after 15:30 IST. F is a check, not a signal.
- Stage A can use Dhan **expired/rolling options history** as dev set; live recordings = held-out (see `docs/OI_ABLATION_TEST.md`).
- Keep schema **`test`** unless you choose to rename.

---

## Legend

| Mark | Meaning |
| --- | --- |
| `[x]` | Done / verified |
| `[ ]` | Not done |
| `[~]` | Partial — code exists but not live-verified |
| `(!)` | Blocked on external answer or live market |

---

## Suggested next actions (priority order) — THE list

1. [ ] **Thu 10 Dec:** renew Dhan **access token** before 09:15; full-session soak @ 6s; quality report (`check_rate_status.py`)  
   - JWT ~24h — renew daily. If an **API key/secret** was ever leaked, rotate that (long-lived).  
2. [~] **Probes built, need live run with token** (`scripts/probe_futures_1m.py`, `scripts/probe_rolling_option.py --span-test`): (a) **1-min Nifty futures** history — OI? timestamp align with snapshots? (b) **OI units** — Dhan `oi` vs NSE **and/or Cipher screen** same minute (c) probe **rollingoption** expired API — days-per-call, OI/IV/strike fields  
3. [ ] **This week:** partition plan + `pg_total_relation_size`; **local journal fallback** + error alert  
4. [~] **Next (dashboard built, needs live check):** `scripts/run_dashboard.py` — synth F on snapshots → descriptive panel: buildup windows, full-chain walls, net ΔOI, PCR, max pain drift, **rolling ATM straddle + IV + expected-move band** — **no Bullish/85%**  
5. [~] **Pipeline built (demo-verified), needs real history:** `scripts/run_stage_a_ablation.py --input …` — Stage A **dev** ablation on expired-options history (5m/15m windows; rebuild from per-bar strike; close not bid/ask)  
6. [ ] **Before 25 Dec:** holiday-aware gate (confirm NSE 2026 list; Christmas)  
7. [ ] **Tue 15 Dec:** live-verify expiry 15:30 cutoff + settlement-window flag (`[~]` until then)  

**Already done (do not reorder above):**
- [x] Read-only adapter + tests  
- [x] Storage estimate + stop duplicate JSON on snapshots  
- [x] Synthetic forward helper + tests (`analytics/synthetic_forward.py`)  
- [x] `spot_may_be_stale()` for 15:30–15:45  

WebSocket priority: **revisit after Thu evening futures-history result** (may jump ahead of descriptive panel if 1m history lacks what we need).

---

## 0. Research posture

- [x] Reject guide v1.0 chain-vote direction engine  
- [x] `docs/VALIDATED_VS_SPECULATIVE.md`  
- [x] `docs/OI_ABLATION_TEST.md`  
- [x] `docs/CIPHER_PRODUCT_MAP.md`  
- [ ] Email Dhan: option-chain rate limits `(!)`  
- [ ] Decide: section-6 public “reel briefs” vs private only (SEBI RA angle)  
- [ ] Ask TestAlgo whether Cipher cloud history **exports** (terms); no scraping

---

## 1. Security

- [x] `.gitignore` / `.env.example` / no secret logging  
- [x] Read-only broker proxy  
- [x] `docs/TOKEN_RENEWAL.md`  
- [ ] Daily token renewal habit  
- [ ] Rotate long-lived API key/secret if any leak (JWT alone is short-lived)

---

## 2. Database & storage

- [x] Tunnel + schema apply; tables in `test`  
- [x] Missing OI = NULL; deduped raw JSON  
- [x] Payload size notes (`docs/STORAGE_NOTES.md`)  
- [ ] Optional rename `test` → `scanner` (you may keep `test`)  
- [ ] Date partitioning for `chain_legs` / `raw_events`  
- [ ] Post-session `pg_total_relation_size`; lz4 if needed  
- [ ] Local raw journal fallback if Postgres/tunnel down  
- [ ] `settlement_prices` table  
- [ ] Futures candle/OI tables (after Thu history test)

---

## 3. Recorder

### 3.1 Option chain

- [x] Adapter, 6s serial limiter, Nifty-first, legs+bid/ask, `underlying_ltp`  
- [x] Market hours Mon–Fri 09:15–15:45 (holiday gap remains)  
- [~] Skip expiring chain after 15:30 — **verify live Tue 15 Dec**  
- [~] Flag 15:00–15:30 settlement window — **verify live Tue 15 Dec**  
- [x] Code: `spot_may_be_stale` 15:30–15:45  
- [ ] Holiday calendar gate (before 25 Dec)  
- [ ] Full-day soak + quality report  
- [ ] Local journal + alerts  
- [ ] Bank Nifty after Nifty soak clean  

### 3.2 Streaming / history

- [~] 1m futures history OI + timestamp alignment probe (`scripts/probe_futures_1m.py`; live run pending)  
- [ ] Persist futures (and settlement VWAP) as needed  
- [ ] WebSocket — priority after Thu test  

### 3.3 Discovery

- [x] Expiry list from API  
- [ ] Instrument master versioning  

---

## 4. Calculations

- [x] Buildup labels + tests  
- [x] Max pain + tests + per-snapshot store  
- [x] Synthetic forward F + ATM-from-F + basis + tests  
- [ ] Persist F / ATM / basis on each snapshot  
- [ ] PCR; **full-chain** walls; net/gross ΔOI facts  
- [ ] Rolling ATM straddle series; honest expected-move band  
- [ ] Multi-horizon buildup on stored data  
- [ ] Descriptive panel (**no confidence / no regime badge**)  
- [ ] Direction = price structure only until ablation  

---

## 5. Ablation

- [x] Spec (`docs/OI_ABLATION_TEST.md` — history = Stage A dev; live = held-out)  
- [~] Probe rollingoption (window length, OI stickiness) — code done; live run pending (`scripts/probe_rolling_option.py`)  
- [~] Stage A on history + placebo — pipeline `fo_scanner/ablation/` done on demo data; run on real saved history  
- [ ] Stage B only with bid/ask (our recordings)  
- [ ] ~60 live sessions before promoting OI into **product** direction — not before starting Stage A  

---

## 6. Interface

- [ ] Read-only API / descriptive UI / freshness  
- [ ] Experimental OI marked under evaluation  

---

## 7. Operations

- [x] check_connectivity / check_dhan_only / run_recorder / check_rate_status / estimate_storage  
- [ ] Task Scheduler only after token + journal + alerts  
- [ ] Backup for `test` schema  

---

## Changelog

- 2026-12-09: Foundation, recorder, buildup, max pain, 6s spacing  
- 2026-12-09: Read-only guard, storage measure, Cipher map  
- 2026-12-09: Review sync — synth F; spot-stale; walls=full chain; net ΔOI as fact  
- 2026-12-10: Cipher failure mode (no Bullish/85%); copy straddle/EM band; Stage A via expired-options history; OI units vs Cipher screen  
