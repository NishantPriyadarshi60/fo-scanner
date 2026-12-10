-- Persist Dhan previous_oi / previous_close_price / average_price.
-- oi_change is derived in the adapter as (oi - previous_oi).
-- {{SCHEMA}} replaced at apply time.

ALTER TABLE {{SCHEMA}}.chain_legs
    ADD COLUMN IF NOT EXISTS previous_oi BIGINT,
    ADD COLUMN IF NOT EXISTS previous_close_price DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS average_price DOUBLE PRECISION;
