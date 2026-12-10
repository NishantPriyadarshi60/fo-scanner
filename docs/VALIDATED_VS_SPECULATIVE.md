# Validated vs speculative

Last updated: 2026-12-09

## Established (safe to implement as definitions)

| Item | Status |
| --- | --- |
| Price↑ + OI↑ → Long Buildup (label) | Conventional classification — a label, not proof of who bought |
| Price↓ + OI↑ → Short Buildup | Same |
| Price↑ + OI↓ → Short Covering | Same |
| Price↓ + OI↓ → Long Unwinding | Same |
| Max pain = settlement that minimizes combined intrinsic payout of call+put OI | Standard definition; use full chain, total OI, never invent missing as zero |
| Separate timestamps for price vs OI vs Greeks vs receipt | Required for honest “live” status |
| No invented win probabilities | Product rule |
| Post–7 Dec 2026: expiring index F&O stop ~15:30; settlement uses 15:00–15:30 VWAP of constituents | Product must record official settlement price separately from session LTP/close |

## Speculative / must not ship as “truth” yet

| Item | Why |
| --- | --- |
| Guide v1.0 / Cipher-style chain vote → “Bullish” + confidence % | Same structure: short covering + put unwinding both vote bullish; Cipher’s own 85% is leg agreement, not P(up). Show “De-risking” as description only — no direction headline, no % |
| OI imbalance (put OI added − call OI added near ATM) | Proposed — normalize by band OI; control for time-of-day and DTE |
| Writer vs buyer residual | Proposed — subtract δΔS + ½γ(ΔS)² + θΔt with **baseline** Greeks; also test relative ΔIV vs band |
| Concurrent option-chain every 3s | Docs wording is ambiguous; Dhan staff reportedly say **serial** across the endpoint. Treat as unverified |
| Unofficial hourly/daily chain caps (e.g. 600/hour, 4800/day) | Third-party / forum — unverified but high risk; operate conservatively until Dhan confirms in writing |
| Buy-vs-sell expected value with calibrated probabilities | Needs recorded bid/ask + validated scenario model |

## Engineering defaults (changeable)

- One collector process + Postgres (no Redis / multi-process leases in v1)
- Start underlyings: **Nifty first**, then Bank Nifty. Sensex only after Nifty recorder is stable
- Chain spacing default: **6.0s** between unique option-chain calls (safer under a possible ~600/hour cap)
- Cycle target ~15s for Nifty × 2 expiries
- Market-hours gate: Mon–Fri 09:15–15:45 IST; skip expiring chain after 15:30 on expiry day
- **15:30–15:45:** options may trade; spot may be stale — use **synthetic F** for ATM/moneyness; mark spot-based fields
- Walls: Top-N OI on **full expiry**, not only ATM±N band
- Net call/put ΔOI: show as **facts**; regime/confidence stay blocked
- Ablation gate before trusting OI for direction (see `docs/OI_ABLATION_TEST.md`)
- Single priority list: root `TO_DO.md` only

## Must verify on this account (Stage 1)

- OI / volume units (contracts vs underlying units)
- Whether chain `oi` / Greeks share a true observation time
- Token lifetime and renewal behaviour
- **Ask Dhan support in writing: per-minute / per-hour / per-day option-chain limits**
- Actual block / throttle behaviour under our request pattern (`scripts/check_rate_status.py`)
- Official NSE settlement price / VWAP source per expiry for max-pain research
- Historical coverage limits (not needed for live recorder day one)

## Product while ablation runs

- **Direction UI:** price structure only (clearly labelled)
- **Positioning:** per-strike buildup labels, OI change, walls, PCR, max pain — descriptive
- **Experimental:** OI imbalance / residual — shown only as “under evaluation”
