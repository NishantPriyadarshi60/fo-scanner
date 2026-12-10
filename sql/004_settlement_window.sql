-- Persist expiry-day settlement-window flag used for research samples.

ALTER TABLE {{SCHEMA}}.chain_snapshots
    ADD COLUMN IF NOT EXISTS in_settlement_window BOOLEAN;
