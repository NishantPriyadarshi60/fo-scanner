# F&O Scanner (foundation)

Real-time Indian index options **recorder** + pure calculation helpers.

## What this stage is

- Dhan option-chain snapshots → Postgres (raw JSON + normalized legs)
- Buildup labels (conventional price–OI classifications)
- Full-chain max pain (brute force; missing OI never coerced to 0)
- Nifty-first recorder (Bank Nifty opt-in)

## What this stage is not

- No “aligned bullish” direction engine (see `docs/OI_ABLATION_TEST.md`)
- No buy/sell strategy ranking
- No Redis / multi-process orchestration

## Setup

1. Copy `.env.example` → `.env` and fill locally (**never commit or paste secrets**).
2. If DB is remote, keep your SSH tunnel up (e.g. local port matching `DB_PORT`).
3. Install:

```bash
pip install -r requirements.txt
pip install pytest
```

## Commands

```bash
# DB + Dhan auth (prints only non-secret config)
python scripts/check_connectivity.py

# One Nifty capture cycle (2 nearest expiries)
python scripts/run_recorder.py --cycles 1

# Continuous-ish: 5 cycles (~20s target spacing)
python scripts/run_recorder.py --cycles 5

# Later: include Bank Nifty
python scripts/run_recorder.py --cycles 1 --banknifty
```

```bash
pytest -q
```

## Docs

- `docs/VALIDATED_VS_SPECULATIVE.md`
- `docs/OI_ABLATION_TEST.md`
- `F&O Scanner Research Review.md`
