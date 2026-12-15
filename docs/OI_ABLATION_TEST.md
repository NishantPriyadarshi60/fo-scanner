# OI ablation test (specification only)

Status: **spec written; Stage A pipeline implemented (`src/fo_scanner/ablation/`, `scripts/run_stage_a_ablation.py`) and checked on synthetic data only; not yet run on real history**. Do not claim OI adds directional edge until Stage A/B pass.

Implementation notes (Dec 2026): current Dhan docs say rollingoption returns **up to one day per call** (probe with `--span-test`); `expiryCode` is 1/2/3 (near/next/far). Expired futures contracts are **not** in `/charts/intraday` (active instruments only), so M1 (futures ΔOI%) only runs where futures bars are supplied; otherwise the label falls back to rollingoption `spot` and M1/M3 are reported NOT_RUN. Expiry days are approximated by weekday rule (Thu → Tue from 1 Sep 2025; holidays per known calendar).

## Goal

Decide whether OI-derived features beat **price alone** for short-horizon directional usefulness on Nifty (then Bank Nifty).

## Label (must be numeric)

Forward **Nifty futures mid** (or futures close if mid unavailable) return over **5 and 15 minutes**, from time `t`.

Exclude expiry-day **15:00–15:30 IST** settlement window from the normal sample.  
Tag sessions by **regime** (pre/post weekly-expiry weekday changes; pre/post **7 Dec 2026** settlement rules).

## What Cipher’s own UI teaches us

On their Step 6 screenshot (7 Dec ~15:30): headline “Bullish · De-risking · 85%” while the sentence says both legs are **shedding** — risk off, not a directional bet.  
The % tracks **leg agreement**, not P(up).  

**Product rule:** if we ever show a regime word (e.g. De-risking), it is a **description only** — no “Bullish/Bearish” headline and **no confidence %** until ablation earns it.

## Models

1. **M0 — price only** (+ time-of-day, DTE controls)  
2. **M1 — price + futures ΔOI%** (and interaction with price) — **not** the buildup vote label  
3. **M2 — price + option OI features** (normalized near-ATM imbalance; residual with θ; relative ΔIV)  
4. **M3 — M0 + M1 + M2**

Do **not** use guide/Cipher chain-vote → bullish/bearish as a model.

## Data strategy — do **not** wait 60 live sessions for Stage A

| Set | Source | Role |
| --- | --- | --- |
| **Development** | Dhan **expired/rolling options** history (`/charts/rollingoption`) — up to ~5y, minute bars, can include OI, IV, close, spot, **strike** | Stage A feature tests |
| **Held-out** | Our own recorded full-chain sessions (from 9 Dec onward) | Final check; has bid/ask |

### Expired-options API constraints (verify live)

- Docs: up to **30 days per call** (some third-party notes say 31); test the live API — do not assume 1 day vs 30.  
- Strike param is **ATM / ATM±N** (index near expiry up to ±10) — **rebuild contracts from per-bar `strike` field**, not from the offset label alone (ATM rolls with spot; community/docs disagree on exact roll semantics — treat as fragile).  
- **No bid/ask** → use **close** for premiums in Stage A.  
- Minute OI may be sticky → prefer **5m / 15m** windows for OI features.  
- Our live features use ~ATM±5 → fits inside ATM±10 history band.  
- Cipher cloud 2020+ may help only if TestAlgo **exports** legally — **ask them; do not scrape**.

### What history cannot replace

- Futures/option **bid/ask** for Stage B costs  
- Sub-minute microstructure  
- Full-chain walls outside ±10 (live recorder still required)

## Two stages

**Stage A — information (can start on history):** residual tests after M0; day-block bootstrap; **placebo** (shuffle OI across days).  

**Stage B — trading:** only features that pass A; P&L after costs on data with executable prices (our recordings).

## Pre-registration

- Live held-out: aim ~60 sessions before **product** promotion of OI into direction.  
- Dev set: can be much larger via expired-options history **before** those 60 exist.  
- “Beats M0” = walk-forward + CI excludes zero + beats placebo.

## Pass / fail

| Result | Action |
| --- | --- |
| Fail A / lose to placebo | OI stays **descriptive** (buildup bars, net ΔOI, walls, PCR, max pain) |
| Pass A then B on held-out | Promote features with versioned config — still no fake % |

## Prerequisite

Live recorder continues (full chain + bid/ask). History probe script for rollingoption limits + OI presence.
