-- Unique fallback id so a replayed snapshot is identified independently of
-- received_at. Live inserts leave this NULL.
-- {{SCHEMA}} replaced at apply time.

ALTER TABLE {{SCHEMA}}.chain_snapshots
    ADD COLUMN IF NOT EXISTS fallback_id TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS chain_snapshots_fallback_id_uidx
    ON {{SCHEMA}}.chain_snapshots (fallback_id)
    WHERE fallback_id IS NOT NULL;
