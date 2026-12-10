-- Snapshot analytics columns + facts table. {{SCHEMA}} replaced at apply time.

ALTER TABLE {{SCHEMA}}.chain_snapshots
    ADD COLUMN IF NOT EXISTS synthetic_f DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS atm_strike DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS basis DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS spot_stale BOOLEAN,
    ADD COLUMN IF NOT EXISTS pcr_full DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.chain_walls (
    id              BIGSERIAL PRIMARY KEY,
    snapshot_id     BIGINT NOT NULL REFERENCES {{SCHEMA}}.chain_snapshots(id) ON DELETE CASCADE,
    side            CHAR(2) NOT NULL CHECK (side IN ('CE', 'PE')),
    rank            INT NOT NULL,
    strike          DOUBLE PRECISION NOT NULL,
    oi              BIGINT
);

CREATE INDEX IF NOT EXISTS chain_walls_snapshot_idx
    ON {{SCHEMA}}.chain_walls (snapshot_id);
