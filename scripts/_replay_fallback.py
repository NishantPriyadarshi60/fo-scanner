"""Replay queued fallback snapshots into Postgres and print the result."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text

from fo_scanner.config import get_settings
from fo_scanner.db import connect, ensure_schema
from fo_scanner.recorder.fallback import LocalFallback, record_to_snapshot
from fo_scanner.recorder.store import ChainStore

settings = get_settings()
ensure_schema(settings)
store = ChainStore(settings)
fallback = LocalFallback()

before = fallback.pending_count()
print("queued_before", before)

invalid = 0
for path in sorted(fallback.queue_dir.glob("*.json")):
    record = json.loads(path.read_text(encoding="utf-8"))
    snap = record_to_snapshot(record)
    if not snap.legs or not snap.fallback_id:
        invalid += 1
print("invalid_records", invalid)


def insert_fn(snap):
    with connect(settings) as conn:
        return store.insert_snapshot(conn, snap)


def already_stored(snap):
    with connect(settings) as conn:
        return store.snapshot_already_stored(conn, snap)


moved_total = 0
rounds = 0
while fallback.pending_count() > 0 and rounds < 80:
    rounds += 1
    moved = fallback.flush(insert_fn, already_stored=already_stored, limit=20)
    moved_total += moved
    print("round", rounds, "moved", moved, "remaining", fallback.pending_count(), flush=True)
    if moved == 0 and fallback.pending_count() > 0:
        print("stopped_with_remaining", fallback.pending_count())
        break

print("moved_total", moved_total)
print("queued_after", fallback.pending_count())

with connect(settings) as conn:
    today = conn.execute(
        text(
            f"""
            SELECT count(*) AS snapshots,
                   count(*) FILTER (WHERE fallback_id IS NOT NULL) AS with_fallback_id,
                   min(received_at AT TIME ZONE 'Asia/Kolkata') AS first_ist,
                   max(received_at AT TIME ZONE 'Asia/Kolkata') AS last_ist
            FROM {settings.db_schema}.chain_snapshots
            WHERE (received_at AT TIME ZONE 'Asia/Kolkata')::date = DATE '2026-12-11'
            """
        )
    ).one()
    print("today", dict(today._mapping))
    ids = conn.execute(
        text(
            f"""
            SELECT count(*) AS n
            FROM {settings.db_schema}.chain_snapshots
            WHERE fallback_id IS NOT NULL
            """
        )
    ).scalar()
    print("rows_with_fallback_id", ids)
