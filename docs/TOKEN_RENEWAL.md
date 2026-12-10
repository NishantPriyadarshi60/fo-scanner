# Dhan access-token renewal runbook

Dhan JWT access tokens are documented as lasting about **24 hours**. A soak test or Task Scheduler job will fail mid-session if the token expires and nothing renews it.

## Before every trading day (or every 24h)

1. Log in at [web.dhan.co](https://web.dhan.co).
2. Open **Profile → DhanHQ Trading APIs** (or Trading & Data APIs).
3. Generate a **new access token**.
4. Update local `.env` only:
   - `DHAN_ACCESS_TOKEN=<new token>`
   - Confirm `DHAN_CLIENT_ID` unchanged.
5. Save `.env` as **UTF-8 without BOM**.
6. Smoke-check (no secrets printed):

```bash
python scripts/check_dhan_only.py
```

7. Restart the recorder process after updating the token.

## If a token may have been exposed

Rotate **immediately** (generate a new token; old one should stop working). Treat pasting tokens into chat/terminals as a leak.

## Later automation (not done yet)

- [ ] Record token `issued_at` / expected `expires_at` in a local non-secret file or DB row
- [ ] Warn when < 2 hours remain
- [ ] Document whether Dhan supports non-interactive refresh; do not invent a refresh flow

## Note

This product must keep using the **read-only adapter**. Renewing the token does not grant the app order APIs — those stay blocked in code.
