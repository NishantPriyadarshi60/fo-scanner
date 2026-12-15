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
2. If DB is remote, keep the SSH tunnel up: `python scripts/run_tunnel.py` (auto-reconnecting; see below). Its local port must match `DB_PORT`.
3. Install:

```bash
pip install -r requirements.txt
pip install pytest
```

## Commands

```bash
# DB + Dhan auth (prints only non-secret config)
python scripts/check_connectivity.py

# Continuous soak until Ctrl+C (Nifty, 2 nearest expiries)
python scripts/run_recorder.py

# Limited run
python scripts/run_recorder.py --cycles 5

# Later: include Bank Nifty
python scripts/run_recorder.py --banknifty
```

## SSH tunnel to the database (auto-reconnect)

Instead of typing `ssh -N -L 15432:127.0.0.1:5432 seleric_admin@189.72.181.90` and re-entering the
password every time it drops ("client_loop: send disconnect: Connection reset"), run the supervised tunnel
in its own terminal. It logs in with `SSL_TUNNELING_DB` from `.env`, forwards `127.0.0.1:15432` to the
database host's `127.0.0.1:5432`, and reconnects by itself whenever the link dies.

```bash
# first run only: accept + record the server's SSH host key in ~/.ssh/known_hosts
python scripts/run_tunnel.py --trust-new-host
# afterwards (same thing: python -m fo_scanner.tunnel, or fo-scanner-tunnel after pip install -e .)
python scripts/run_tunnel.py
# validate .env without connecting (prints a non-secret summary)
python scripts/run_tunnel.py --check-config
# optional: run it inside the recorder process instead (the separate window is the recommended way)
python scripts/run_recorder.py --with-tunnel
```

`.env` — `SSL_TUNNELING_DB` takes either format (see `.env.example`):

```ini
# (a) password only; user/host/ports from defaults or TUNNEL_SSH_USER / TUNNEL_SSH_HOST / TUNNEL_SSH_PORT,
#     TUNNEL_LOCAL_PORT (15432) / TUNNEL_REMOTE_HOST (127.0.0.1) / TUNNEL_REMOTE_PORT (5432)
SSL_TUNNELING_DB=the_ssh_password
# (b) user:password@host[:port]  (password literal up to the last "@")
SSL_TUNNELING_DB=seleric_admin:<password>@189.72.181.90:22
```

`DB_HOST=127.0.0.1` and `DB_PORT` must equal `TUNNEL_LOCAL_PORT`.

How it behaves
- SSH keepalive every 15 s; health checks every 10 s (transport alive + a probe through the tunnel to the DB
  port + local TCP connect). Two failed checks drop the session and it reconnects with a 2/5/10/30/60 s
  backoff (+ jitter). The backoff resets after the tunnel stayed up for 60 s.
- If SSH is fine but the database itself is down, the tunnel stays up and reports `DEGRADED` (no pointless reconnects).
- **Wrong credential:** logged as `AUTHENTICATION FAILED ... SSL_TUNNELING_DB looks wrong`; waits 5 min before
  the next login, and after 3 consecutive failures stops trying until `.env` changes (re-read automatically).
  This avoids locking the account.
- **Local port already in use** (e.g. an old manual `ssh -L`): logged once, polled every 15 s, takes over when free.
- Ctrl+C / SIGTERM closes the session and releases the port. Logs: `logs/tunnel.log` (+ console); status:
  `data/tunnel_status.json`. Neither ever contains the credential.
- Host keys: the server key must be in `~/.ssh/known_hosts` (use `--trust-new-host` once). Unknown keys are
  rejected, and a **changed** key is always rejected (even with `--trust-new-host`) — exit codes 3 / 4.
- While the tunnel is down the recorder keeps working: snapshots go to the local Excel fallback
  (`data/fallback/`) and are replayed into Postgres automatically after the tunnel returns
  (`tests/test_tunnel_fallback_e2e.py` proves this).

Security note: the password sits in `.env` in plain text and is only ever held in memory by the tunnel (never on a
command line, never logged). **SSH key authentication is more secure** than a password — if the server admin can
install your public key, a key-based tunnel (`ssh -i`, or Windows OpenSSH + Task Scheduler) is preferable.

Start at Windows logon (Task Scheduler, run from PowerShell; adjust paths):

```powershell
$py  = "C:\Users\priya\OneDrive\Desktop\scanner\.venv\Scripts\python.exe"   # your venv python
$dir = "C:\Users\priya\OneDrive\Desktop\scanner"
$act = New-ScheduledTaskAction -Execute $py -Argument "scripts\run_tunnel.py" -WorkingDirectory $dir
$trg = New-ScheduledTaskTrigger -AtLogOn
$set = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName "fo-scanner-tunnel" -Action $act -Trigger $trg -Settings $set
```

(Run `python scripts/run_tunnel.py --trust-new-host` by hand once first so the host key is already trusted.)

## History probes + Stage A ablation (read-only)

```bash
# 1-min futures: OI presence/stickiness, gaps, alignment vs recorded snapshots
python scripts/probe_futures_1m.py --demo
python scripts/probe_futures_1m.py --security-id <NIFTY FUT id> --from 2026-12-07 --to 2026-12-11 --snapshots-db --save-out data/fut.json
#   (or --scrip-master api-scrip-master.csv to resolve the current FUTIDX contract)
# Expired options (rollingoption): span test, fields, OI stickiness; save Stage A input
python scripts/probe_rolling_option.py --demo
python scripts/probe_rolling_option.py --from 2026-11-03 --to 2026-11-07 --band 5 --span-test --save-out data/stage_a.json.gz
# Stage A OI ablation (docs/OI_ABLATION_TEST.md): M0 price-only vs +futures ΔOI vs +option OI
python scripts/run_stage_a_ablation.py --demo
python scripts/run_stage_a_ablation.py --input data/stage_a.json.gz --futures data/fut.json --json-out out/stage_a.json --md-out out/stage_a.md
```

Stage A uses bar **close** premiums (no bid/ask) and reports only OOS MSE gains, day-block
bootstrap CIs and placebo p-values (Bonferroni) — no probabilities or direction labels.

## Dashboard (read-only, local)

Pure Python (stdlib `http.server` + static HTML/JS) — no Node/npm, no new dependencies.

```bash
# Synthetic demo data, no Postgres needed
python scripts/run_dashboard.py --demo
# Recorded data from Postgres (read-only; uses the same Settings/.env as the recorder)
python scripts/run_dashboard.py
# Options: --host 127.0.0.1 --port 8765
# After `pip install -e .` you can also use: python -m fo_scanner.dashboard  /  fo-scanner-dashboard
```

Open http://127.0.0.1:8765/. Panels: per-strike buildup over 15m/30m/60m/2h/session
(+ strike counts per state), top-3 CE/PE OI walls, PCR, max-pain drift, rolling ATM straddle,
straddle IV and expected-move band (anchor ± straddle), and a **Recorder data check**
(synthetic basis QC — not a trading signal). Every DB query runs in a READ ONLY transaction;
the dashboard never applies migrations or writes.

JSON API (all GET, params `underlying`, `expiry=YYYY-MM-DD`, `window`, optional `band`):
`/api/health`, `/api/meta`, `/api/buildup`, `/api/oi`, `/api/straddle`, `/api/basis-qc`, `/api/dashboard`.

```bash
pytest -q
```

## Docs

- `docs/VALIDATED_VS_SPECULATIVE.md`
- `docs/OI_ABLATION_TEST.md`
- `F&O Scanner Research Review.md`
