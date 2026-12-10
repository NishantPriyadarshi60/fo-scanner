# Cipher AI → Our scanner product map

Source: *Cipher AI (TestAlgo) — User Handbook* + Instagram reels.  
Purpose: their **UI shape** → our checklist — without copying the failure mode in their own screenshot.

**Rules**
- Facts / conventional labels → show.
- “Bullish” + confidence % → **leave out** (see § Failure mode).
- Regime **word** (e.g. De-risking) → optional **description only**, never paired with direction or %.
- Synthetic F → **data-quality check** + ATM reference, not a trade signal.
- Single priority list: root `TO_DO.md` only.

Last updated: 2026-12-10

---

## Failure mode (Cipher Step 6, 7 Dec ~15:30)

| UI element | What it showed | Our take |
| --- | --- | --- |
| Headline | “Bullish · De-risking · confidence 85%” | **Don’t copy** Bullish or 85% |
| Body text | Calls covered, puts unwound — “risk coming off the board rather than a directional bet” | This matches **De-risking** as a description |
| Leg scores | Calls +0.89, Puts +1.00 | Same structure as the premium-sign vote table we rejected |

**Ship:** per-strike buildup, net ΔOI, walls, PCR, max pain, straddle / expected-move.  
**Don’t ship:** directional headline + confidence figure until ablation earns them.

---

## A. Product surface

| Cipher area | Our equivalent | Status |
| --- | --- | --- |
| OI Analysis | Spot/F, ATM, max pain, walls, PCR, replay | `[~]` data; panel `[ ]` |
| OI Buildup | Window selector + 4-state bars + strike counts + net ΔOI | labels `[x]`; UI `[ ]` |
| Option Charts | Rolling ATM straddle, IV, expected-move, PCR vs spot, wall migration… | `[ ]` — **High**; inputs for later buy-vs-sell |
| Pattern / PA / Blazescript / License | Deferred / skip | skip |

---

## B1. Facts to copy

| Concept | Status | Notes |
| --- | --- | --- |
| Buildup bars + windows (15m/30m/60m/2h/session) | `[ ]` UI | Labels exist |
| Strike counts per state | `[ ]` | |
| Top 3 CE / PE OI — **full chain** | `[ ]` | Not band-only |
| PCR, max pain drift | `[ ]` / `[~]` | |
| Net call/put ΔOI, gross added vs shed | `[ ]` | Facts, not regime |
| Rolling ATM straddle + straddle IV | `[ ]` | From `chain_legs` + F-ATM |
| Expected-move band | `[ ]` | ~straddle / 1.25×straddle; label **market-implied** |
| Synthetic F + basis | `[x]` helper | QC + ATM; not a signal |
| Spot stale 15:30–15:45 | `[x]` helper | Prefer F |

## B2. Blocked as product signal

Direction headline, confidence %, leg-agreement scores as “edge”, AI explain without fact citations.

---

## C. Reel brief

Sections 2–4 facts + buildup counts OK.  
Section 6 if/then: private OK; public posting may trigger SEBI RA issues — decide before building.

---

## D. Research acceleration

- **Don’t wait 60 live sessions for Stage A.** Use Dhan rolling/expired options history (OI, IV, close, spot, strike; ~ATM±10) as **dev set**; our recordings as **held-out**.  
- Rebuild from per-bar **strike**; use **5m/15m** OI windows; no bid/ask → close only.  
- Test live API for days-per-call (docs say up to 30).  
- OI units: compare Dhan vs **Cipher screen** and/or NSE at same minute (free check).  
- Cipher cloud export: ask TestAlgo + read terms — **no scraping**.

Detail: `docs/OI_ABLATION_TEST.md`.

---

## E. Build order

Follow `TO_DO.md` only. Descriptive panel = F-ATM + full-chain walls + net ΔOI + PCR + max pain + rolling straddle — **no Bullish/85%**.
