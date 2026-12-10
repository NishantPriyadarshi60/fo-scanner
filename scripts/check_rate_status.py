"""Count option-chain successes/failures from Postgres (DB equivalent of Claude's gzip snippet)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import text

from fo_scanner.config import get_settings
from fo_scanner.db import connect, reset_engine


def main() -> int:
    reset_engine()
    s = get_settings()
    with connect(s) as conn:
        counts = conn.execute(
            text(
                f"""
                SELECT coalesce(http_status::text, 'null') AS status, count(*) AS n
                FROM {s.db_schema}.raw_events
                WHERE event_type IN ('option_chain', 'option_chain_error')
                GROUP BY 1
                ORDER BY 1
                """
            )
        ).fetchall()
        first_fail = conn.execute(
            text(
                f"""
                SELECT received_at, event_type, left(coalesce(error, ''), 200) AS err
                FROM {s.db_schema}.raw_events
                WHERE event_type = 'option_chain_error'
                   OR (http_status IS NOT NULL AND http_status <> 200)
                ORDER BY received_at
                LIMIT 1
                """
            )
        ).fetchone()
        spacing = conn.execute(
            text(
                f"""
                SELECT
                  count(*) AS n,
                  min(received_at) AS first_at,
                  max(received_at) AS last_at,
                  CASE WHEN count(*) > 1 THEN
                    EXTRACT(EPOCH FROM (max(received_at) - min(received_at))) / (count(*) - 1)
                  END AS avg_sec_between
                FROM {s.db_schema}.raw_events
                WHERE event_type = 'option_chain'
                """
            )
        ).one()

    print("status_counts:", {r.status: r.n for r in counts})
    print("first_fail:", dict(first_fail._mapping) if first_fail else None)
    print(
        "spacing:",
        {
            "n": spacing.n,
            "first_at": str(spacing.first_at),
            "last_at": str(spacing.last_at),
            "avg_sec_between": float(spacing.avg_sec_between)
            if spacing.avg_sec_between is not None
            else None,
        },
    )
    print(
        "config_spacing_sec:",
        s.chain_min_interval_sec,
        "cycle_target_sec:",
        s.chain_cycle_target_sec,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
