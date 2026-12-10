# Storage notes (measured 2026-12-09)

## One Nifty chain snapshot (live API)

| Item | Size |
| --- | --- |
| Raw JSON response | ~177 KB (~181,449 bytes) |
| Legs | ~466 |
| Normalized legs (rough) | ~50–60 KB equivalent |

## Session estimate at 6s serial spacing

- Session length used: 6.5 hours → ~3,900 option-chain calls
- Raw JSON only: ~**0.7 GB / day**
- If raw JSON were duplicated on `chain_snapshots.payload` as well: ~**1.4 GB / day**

## Mitigations applied / planned

- [x] Stop duplicating full JSON on `chain_snapshots.payload` (keep once in `raw_events`; snapshot holds slim pointer + `underlying_ltp`)
- [ ] After a full session: `pg_total_relation_size` on `raw_events` / `chain_legs` (TOAST may beat the 0.7 GB estimate)
- [ ] Date-partition `chain_legs` and `raw_events` early (~3.9k snaps × ~400+ legs ≈ 1M+ rows/day)
- [ ] Optional lz4 on large columns (Postgres 14+) if disk is high
- [ ] Always keep normalized `chain_legs` (bid/ask cannot be backfilled)
- [ ] Schema rename `test` → `scanner` is **optional** (keeping `test` is fine)
- [ ] Local journal fallback if tunnel/DB drops mid-session

Chain **bid/ask** must keep being recorded every session — historical APIs will not reconstruct executable spreads.
